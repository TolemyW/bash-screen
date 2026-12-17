#!/usr/bin/env python3
"""bash-screen remote helper.

Runs on the remote host, once per request, over SSH. It reads one JSON request
from stdin and writes one JSON response to stdout:

    request:  {"cmd": "<name>", ...arguments}
    response: {"ok": true, ...} or {"ok": false, "error": "<message>"}

It drives one GUI session (see session.sh) through agent-desktop, and adds
what agent-desktop alone does not give:

  * clicks go through "read the element bounds, click the centre", because
    agent-desktop's headed ref click is refused on web content and its semantic
    click can hang GTK3 apps that open a modal dialog;
  * refs are short ("e12") and stay with their element from one observation
    to the next, for as long as the element is in the window;
  * every action is followed by a short settle wait and a fresh observation,
    reported as what changed when little did;
  * several callers can share a session: requests that act take turns, an
    action by ref first brings the element's window forward and checks that
    its page is still the one in front, and each caller is told what the
    others did since its last request.
"""
import base64
import fcntl
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import time

VERSION = "0.5.3"
BASE = os.path.dirname(os.path.abspath(__file__))
SESSION_SH = os.path.join(BASE, "session.sh")
SESSIONS = os.path.join(BASE, "sessions")
DEFAULT_SESSION = "main"
SETTLE_SECONDS = 0.4
KEY_GAP_SECONDS = 0.15
# Between the presses of text typed by a person at a viewer, and how much of
# it one action may hold.
TYPE_GAP_SECONDS = 0.03
TYPE_MOST = 200
# The characters `agent-desktop press` does not take as they are: a plus joins
# the keys of a combo, and a space is not a name.
KEY_NAMES = {" ": "space", "+": "plus"}

# Set by use_session() for the session a request names.
SESSION = SDIR = RUN = ENVFILE = EVENTS = REFDIR = AGENTS = FF_PROFILE = None

# Who sends the request, as the client names it; see handle().
AGENT = "anonymous"
PERSON = "person"  # input from a person using a preview

# How long a request waits for its turn on a session before giving up.
TURN_SECONDS = 15.0

# A caller that acted this recently is shown as active, and one quiet for
# longer than FORGET_SECONDS is dropped from the board.
ACTIVE_SECONDS = 120
FORGET_SECONDS = 3600

# Said along with the reply: windows brought forward and the like.
NOTES = []

# What this caller did in this request, and the window it last saw.
DID = []
SAW = None

# Set once a step of this request has acted: the keyboard focus is then
# where that step left it, and is not moved to the caller's window.
ACTED = False

# What the clipboard held before this request pasted, to be put back.
CLIPBOARD = None

# Set while a batch of steps runs (see cmd_do): single steps do not observe.
IN_BATCH = False

# Set while a batch runs whose caller is shown the window when a step fails
# (see cmd_do): its errors then need no advice to observe.
SHOWN_ON_FAILURE = False

# Set when agent-desktop did not return in time: the app or the
# accessibility channel hangs, and reading the window again would wait too.
HUNG = False


def see_observe(advice):
    """Advice to observe, unless the window comes with the error anyway."""
    return "" if SHOWN_ON_FAILURE else f"; {advice}"

# Roles that carry no information for an agent unless they have a name.
NOISE_ROLES = {"group", "unknown", "separator", "scrollarea", "menu", "toolbar", "tablist"}


class Fail(Exception):
    """A failure to report. `reply` holds fields to send along with the error."""

    def __init__(self, message, reply=None):
        super().__init__(message)
        self.reply = reply or {}


# --- session -----------------------------------------------------------------

def session_dir(name):
    """Where a session keeps its state. The default session lives directly in
    BASE, which is where the only session lived before sessions had names."""
    return BASE if name == DEFAULT_SESSION else os.path.join(SESSIONS, name)


def use_session(name):
    """Point this request at one session. Sessions on a host share the
    installed tools and nothing else: each has its own display, session bus,
    browser profile and event log."""
    global SESSION, SDIR, RUN, ENVFILE, EVENTS, REFDIR, AGENTS, FF_PROFILE
    ok = 0 < len(name) <= 32 and name[0].isalnum() and all(c.isalnum() or c in "-_" for c in name)
    if not ok or not name.isascii() or name != name.lower():
        raise Fail("a session name is 1-32 characters: lower-case letters, digits, - and _")
    SESSION = name
    SDIR = session_dir(name)
    RUN = os.path.join(SDIR, "run")
    ENVFILE = os.path.join(RUN, "env.sh")
    EVENTS = os.path.join(RUN, "events.jsonl")
    REFDIR = os.path.join(RUN, "refs")
    AGENTS = os.path.join(RUN, "agents.json")
    FF_PROFILE = os.path.join(SDIR, "ffprofile")


def session_sh(*args):
    env = dict(os.environ, BSCREEN_BASE=BASE, BSCREEN_SESSION_DIR=SDIR, BSCREEN_MAXIMIZE="1")
    return subprocess.run([SESSION_SH, *args], capture_output=True, text=True, env=env)


def list_sessions():
    names = [DEFAULT_SESSION]
    if os.path.isdir(SESSIONS):
        names += sorted(n for n in os.listdir(SESSIONS) if os.path.isdir(os.path.join(SESSIONS, n)))
    found = []
    for name in names:
        use_session(name)
        if session_running():
            found.append({"name": name, "running": True, "display": session_env().get("DISPLAY")})
        elif name != DEFAULT_SESSION:
            found.append({"name": name, "running": False})
    return found


def session_running():
    if not os.path.isfile(ENVFILE):
        return False
    try:
        with open(os.path.join(RUN, "xvnc.pid")) as f:
            os.kill(int(f.read().strip()), 0)
        return True
    except (OSError, ValueError):
        return False


def session_env():
    """Environment of the GUI session, parsed from the env file session.sh wrote."""
    out = subprocess.run(
        ["bash", "-c", f". '{ENVFILE}' && env -0"], capture_output=True, check=True
    ).stdout
    env = {}
    for item in out.split(b"\0"):
        if b"=" in item:
            key, _, value = item.partition(b"=")
            env[key.decode()] = value.decode(errors="replace")
    return env


def ensure_session(geometry):
    if session_running():
        return False
    for tool in ("root/usr/bin/Xtigervnc", "root/usr/bin/openbox", "ad/node_modules/.bin/agent-desktop"):
        if not os.path.exists(os.path.join(BASE, tool)):
            raise Fail("the remote tools are not installed here; run `bash-screen setup` first")
    if os.path.isdir(RUN):
        session_sh("stop")
    done = session_sh("start", geometry)
    if done.returncode != 0 or not session_running():
        raise Fail("could not start the session: " + (done.stderr or done.stdout).strip()[-400:])
    return True


# --- turns -------------------------------------------------------------------

def lock_path(kind):
    """A lock file for this session on a local file system: locks on a home
    directory shared over NFS are not reliable."""
    folder = os.path.join(os.environ.get("XDG_RUNTIME_DIR") or "/tmp", f"bash-screen-{os.getuid()}")
    os.makedirs(folder, mode=0o700, exist_ok=True)
    key = hashlib.sha1(os.path.realpath(SDIR).encode()).hexdigest()[:16]
    return os.path.join(folder, f"{key}.{kind}.lock")


class Turn:
    """The right to act on the session, held by one request at a time.

    Focus, pointer, clipboard and the refs are shared by everyone on a
    session, so requests that change them take turns. Reading text or a
    picture needs no turn. The holder writes who it is into the lock file,
    so that a request kept waiting can say whom it waits for.
    """

    def __init__(self):
        self.fd = None
        self.what = ""

    def take(self, what):
        self.what = what
        fd = os.open(lock_path("turn"), os.O_RDWR | os.O_CREAT, 0o600)
        deadline = time.time() + TURN_SECONDS
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.time() >= deadline:
                    holder = self.holder(fd)
                    os.close(fd)
                    raise Fail(f"the session is busy: {holder}; try again, or use a session of your own")
                time.sleep(0.05)
        os.ftruncate(fd, 0)
        os.pwrite(fd, json.dumps({"agent": AGENT, "what": what, "since": time.time()}).encode(), 0)
        self.fd = fd

    @staticmethod
    def held(fd):
        """The holder as it wrote itself into the lock file: `agent`, `what`
        it runs, and `for` how many seconds. None values where unreadable."""
        try:
            held = json.loads(os.pread(fd, 4096, 0) or b"{}")
            return {"agent": held["agent"], "what": held["what"], "for": round(time.time() - held["since"])}
        except (OSError, ValueError, KeyError, TypeError):
            return {"agent": None, "what": None, "for": None}

    @staticmethod
    def describe(held):
        if held["agent"] is None:
            return "another request is running"
        return f'{held["agent"]} has been running `{held["what"]}` for {held["for"]} s'

    @staticmethod
    def holder(fd):
        return Turn.describe(Turn.held(fd))

    def give_up(self):
        if self.fd is not None:
            fcntl.flock(self.fd, fcntl.LOCK_UN)
            os.close(self.fd)
            self.fd = None

    def pause(self, seconds):
        """Let others act for a while, as `wait` does between its checks."""
        if self.fd is None:
            time.sleep(seconds)
            return
        self.give_up()
        time.sleep(seconds)
        self.take(self.what)


TURN = Turn()


def write_json(path, value):
    """Replace a JSON file in one step, so that readers never see half of it."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    temporary = f"{path}.{os.getpid()}"
    with open(temporary, "w", encoding="utf-8") as f:
        json.dump(value, f, ensure_ascii=False)
    os.replace(temporary, path)


def read_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


# --- agent-desktop -----------------------------------------------------------

def ad(env, *args, timeout=30):
    """Run one agent-desktop command and return its parsed JSON envelope."""
    try:
        done = subprocess.run(
            ["agent-desktop", *args], capture_output=True, text=True, env=env, timeout=timeout
        )
    except subprocess.TimeoutExpired:
        global HUNG
        HUNG = True
        return {"ok": False, "error": {"code": "TIMEOUT", "message": "agent-desktop did not return"}}
    try:
        return json.loads(done.stdout)
    except ValueError:
        return {"ok": False, "error": {"code": "INTERNAL", "message": (done.stderr or done.stdout)[-300:]}}


def ad_error(envelope):
    err = envelope.get("error", {})
    return f'{err.get("code", "ERROR")}: {err.get("message", "")}'


def list_windows(env):
    envelope = ad(env, "list-windows")
    return envelope.get("data", []) if envelope.get("ok") else []


def window_info(window):
    """A window as replies describe it. The id stays the same for as long as
    the window is open; the title changes with its page."""
    return {"title": window.get("title"), "app": window.get("app_name"), "focused": bool(window.get("is_focused")),
            "id": window.get("id"), "pid": window.get("pid"), "bounds": window.get("bounds")}


def current_window(env):
    windows = list_windows(env)
    for window in windows:
        if window.get("is_focused"):
            return window, windows
    return (windows[0] if windows else None), windows


# --- observation -------------------------------------------------------------

def visible_document(tree, title):
    """Name of the web document that belongs to the window title, if any.

    Browsers keep hidden documents in the tree (Firefox preloads a new-tab
    page). The visible one is the document the window is titled after.
    """
    names, selected_tabs = [], []

    def walk(node):
        if node.get("role") == "webarea" and node.get("name"):
            names.append(node["name"])
        if node.get("role") == "tab" and "selected" in (node.get("states") or []):
            selected_tabs.append(node.get("name"))
        for child in node.get("children", []):
            walk(child)

    walk(tree)
    matches = [n for n in names if title and title.startswith(n)]
    if matches:
        return max(matches, key=len)
    # Some pages do not give the window their title, such as a new tab in
    # Firefox: the selected tab tells which document is in front then.
    matches = [n for n in names if n in selected_tabs]
    return matches[0] if matches else None


def listed_elements(node, found, show_all, document=None):
    """Flatten the accessibility tree into one entry per useful element."""
    role = node.get("role") or "?"
    name = node.get("name")
    if role == "webarea" and document is not None and name != document:
        return  # a hidden document
    ref = node.get("ref_id")
    actions = [a for a in node.get("available_actions", []) if a not in ("SetFocus",)]
    interactive = bool(ref) and any(a != "Click" for a in actions) or role in (
        "button", "link", "menuitem", "checkbox", "radiobutton", "textfield", "combobox", "tab", "menubutton", "switch",
    )
    keep = (ref and interactive and not (role in NOISE_ROLES and not name)) or (show_all and name)
    if keep:
        parts = [role]
        if name:
            parts.append(json.dumps(name[:120], ensure_ascii=False))
        value = node.get("value")
        if value not in (None, ""):
            parts.append("= " + json.dumps(str(value)[:120], ensure_ascii=False))
        states = [s for s in node.get("states", []) if s in ("checked", "selected", "disabled", "expanded", "focused")]
        if states:
            parts.append("(" + ",".join(states) + ")")
        found.append({"ad": ref, "role": role, "name": name or "", "line": " ".join(parts),
                      "bounds": node.get("bounds")})
    for child in node.get("children", []):
        listed_elements(child, found, show_all, document)


# --- browsers, read through AT-SPI itself ------------------------------------
#
# agent-desktop walks the documents of every open tab and gives up after a few
# seconds, so with many tabs open the page in front is often left out. The
# browser window says which document it shows (the "embeds" relation, as
# screen readers use it), and each tab says which pane is its own, so these
# are read directly: only the page in front for `observe`, any tab for `tabs`
# and `text --tab`. Elements read this way carry "atspi" where others carry an
# agent-desktop ref, and are acted on by position.

BROWSERS = {"firefox", "firefox-bin", "firefox-esr"}
ATSPI_ROLES = {
    "push button": "button", "toggle button": "button", "link": "link", "entry": "textfield",
    "password text": "textfield", "spin button": "textfield", "combo box": "combobox", "check box": "checkbox",
    "radio button": "radiobutton", "menu item": "menuitem", "check menu item": "menuitem",
    "radio menu item": "menuitem", "page tab": "tab", "document web": "webarea", "tree item": "treeitem",
    "list item": "listitem", "slider": "slider", "switch": "switch",
}
ATSPI_ACTING = {"button", "link", "textfield", "combobox", "checkbox", "radiobutton", "menuitem", "tab",
                "treeitem", "slider", "switch"}
CLICKABLE = {"click", "press", "jump", "activate", "switch", "check", "uncheck", "open", "expand", "collapse",
             "select", "toggle"}
NOT_ACTING = NOISE_ROLES | {"webarea", "frame", "label", "menubar"}
ATSPI_LIMIT = (6000, 10.0)  # elements and seconds before a read stops and says it is partial


def atspi(env):
    """The AT-SPI bindings, connected to the session's bus, or None where the
    host lacks them."""
    os.environ.update(env)
    try:
        import gi
        gi.require_version("Atspi", "2.0")
        from gi.repository import Atspi
        return Atspi
    except (ImportError, ValueError):
        return None


def atspi_children(node):
    try:
        found = (node.get_child_at_index(i) for i in range(node.get_child_count()))
        return [child for child in found if child is not None]
    except Exception:
        return []


def browser_frame(env, window):
    """(Atspi, frame) of a browser window, or None for any other window or
    where AT-SPI cannot be used."""
    if (window or {}).get("app_name") not in BROWSERS:
        return None
    Atspi = atspi(env)
    if Atspi is None:
        return None
    title = window.get("title") or ""
    try:
        for app in atspi_children(Atspi.get_desktop(0)):
            for frame in atspi_children(app):
                if (frame.get_role() == Atspi.Role.FRAME and frame.get_name() == title
                        and frame.get_state_set().contains(Atspi.StateType.SHOWING)):
                    return Atspi, frame
    except Exception:
        return None
    return None


def address_of(document):
    try:
        return document.get_document_attribute_value("DocURL") or None
    except Exception:
        return None


def browser_tabs(Atspi, frame):
    """The tabs of a browser window in order: each with its title, whether
    it is the one shown, its document and that document's address."""
    found = []

    def walk(node, depth):
        if depth > 14:
            return
        role = node.get_role()
        if role == Atspi.Role.PAGE_TAB:
            found.append(node)
            return
        if role == Atspi.Role.DOCUMENT_WEB:
            return
        for child in atspi_children(node):
            walk(child, depth + 1)

    walk(frame, 0)
    tabs = []
    for tab in found:
        pane = next((r.get_target(0) for r in tab.get_relation_set()
                     if r.get_relation_type() == Atspi.RelationType.LABEL_FOR and r.get_n_targets()), None)
        document = None
        if pane is not None:
            stack = [(pane, 0)]
            while stack and document is None:
                node, depth = stack.pop()
                if node.get_role() == Atspi.Role.DOCUMENT_WEB:
                    document = node
                elif depth < 8:
                    stack += [(child, depth + 1) for child in atspi_children(node)]
        tabs.append({"node": tab, "title": tab.get_name() or "",
                     "selected": tab.get_state_set().contains(Atspi.StateType.SELECTED),
                     "document": document, "address": address_of(document) if document else None})
    return tabs


def atspi_value(Atspi, node, role_name):
    try:
        iface = node.get_text_iface()
        if iface is not None and role_name in ("entry", "password text", "spin button", "combo box"):
            text = Atspi.Text.get_text(iface, 0, Atspi.Text.get_character_count(iface))
            return "*" * len(text) if role_name == "password text" else text
        if role_name == "combo box":
            for child in atspi_children(node):
                if child.get_role_name() == "entry":
                    return atspi_value(Atspi, child, "entry")
        value = node.get_value_iface()
        if value is not None:
            return Atspi.Value.get_current_value(value)
    except Exception:
        pass
    return None


def clickable(node):
    try:
        action = node.get_action_iface()
        if action is None:
            return False
        return any(action.get_action_name(i) in CLICKABLE for i in range(action.get_n_actions()))
    except Exception:
        return False


def read_browser(env, window, show_all):
    """The elements of a browser window read through AT-SPI: its toolbars and
    tabs, and of the pages only the one in front. Returns (elements, partial,
    document, address), or None when the window cannot be read this way."""
    framed = browser_frame(env, window)
    if framed is None:
        return None
    Atspi, frame = framed
    S = Atspi.StateType
    document = next((r.get_target(0) for r in frame.get_relation_set()
                     if r.get_relation_type() == Atspi.RelationType.EMBEDS and r.get_n_targets()), None)
    found, started, cut = [], time.time(), [False]
    limit, seconds = ATSPI_LIMIT

    def walk(node, depth):
        if cut[0] or depth > 80:
            return
        if len(found) >= limit or time.time() - started > seconds:
            cut[0] = True
            return
        try:
            states = node.get_state_set()
            role_name = node.get_role_name()
        except Exception:
            return
        if not states.contains(S.VISIBLE):
            return  # closed menus and panels; scrolled out of view is still visible
        role = ATSPI_ROLES.get(role_name, role_name.replace(" ", ""))
        if role == "webarea" and not states.contains(S.SHOWING):
            return  # the page of a tab behind
        name = " ".join((node.get_name() or "").split())
        # Firefox lets labels and some containers be clicked too; listing
        # them would only repeat the field or the items they hold.
        acting = role in ATSPI_ACTING or (bool(name) and role not in NOT_ACTING and clickable(node))
        if (acting and not (role in NOISE_ROLES and not name)) or (show_all and name) or role == "webarea":
            parts = [role]
            if name:
                parts.append(json.dumps(name[:120], ensure_ascii=False))
            value = atspi_value(Atspi, node, role_name) if acting else None
            if value not in (None, ""):
                parts.append("= " + json.dumps(str(value)[:120], ensure_ascii=False))
            marks = [label for state, label in ((S.CHECKED, "checked"), (S.SELECTED, "selected"),
                                                (S.EXPANDED, "expanded"), (S.FOCUSED, "focused"))
                     if states.contains(state)]
            if acting and not states.contains(S.ENABLED):
                marks.insert(0, "disabled")
            if marks:
                parts.append("(" + ",".join(marks) + ")")
            try:
                box = Atspi.Component.get_extents(node, Atspi.CoordType.SCREEN)
                bounds = {"x": box.x, "y": box.y, "width": box.width, "height": box.height}
            except Exception:
                bounds = None
            found.append({"ad": "atspi", "role": role, "name": name, "line": " ".join(parts),
                          "bounds": bounds, "node": node})
        for child in atspi_children(node):
            walk(child, depth + 1)

    try:
        walk(frame, 0)
    except Exception:
        return None
    name = document.get_name() if document is not None else None
    return found, cut[0], name, address_of(document) if document is not None else None


def scroll_into_view(env, element, window):
    """Scroll an element read through AT-SPI into view when it is outside the
    window, and return its centre on the screen then."""
    bounds = element.get("bounds")
    area = (window or {}).get("bounds") or {}
    if bounds and area and element.get("node") is not None:
        x, y = centre(bounds)
        inside = (area["x"] <= x < area["x"] + area["width"]) and (area["y"] <= y < area["y"] + area["height"])
        if not inside:
            Atspi = atspi(env)
            try:
                Atspi.Component.scroll_to(element["node"], Atspi.ScrollType.ANYWHERE)
                time.sleep(SETTLE_SECONDS)
                box = Atspi.Component.get_extents(element["node"], Atspi.CoordType.SCREEN)
                bounds = {"x": box.x, "y": box.y, "width": box.width, "height": box.height}
            except Exception:
                pass
    return centre(bounds)


def read_window(env, show_all=False, bounds=False, window=None):
    """The current window, or the one given, and its elements, read now.
    Returns (window, windows, elements, partial, document); elements is a
    reason instead when the window cannot be read, and document is the name
    of the page in front, when there is one. A browser window also gets the
    address of that page, as window["address"]."""
    if window is None:
        window, windows = current_window(env)
    else:
        windows = list_windows(env)
    if window is None:
        return None, windows, "(no window is visible to the accessibility channel; use `look`)", False, None
    browser = read_browser(env, window, show_all)
    if browser is not None:
        found, partial, document, window["address"] = browser
        return window, windows, found, partial, document
    args = ["snapshot", "--window-id", window["id"]]
    if not show_all:
        args += ["-i", "--compact"]
    if bounds:
        args.append("--include-bounds")
    envelope = ad(env, *args, timeout=40)
    if not envelope.get("ok"):
        return window, windows, f"(accessibility channel failed: {ad_error(envelope)}; use `look`)", False, None
    data = envelope["data"]
    found = []
    document = visible_document(data["tree"], window.get("title") or "")
    listed_elements(data["tree"], found, show_all, document)
    return window, windows, found, not data.get("complete", True), document


def refs_path(window_id):
    return os.path.join(REFDIR, hashlib.sha1(window_id.encode()).hexdigest()[:16] + ".json")


def last_observation(window_id):
    """The latest observation of a window, by anyone, with the refs it gave."""
    return read_json(refs_path(window_id)) if window_id else None


def observations():
    """The latest observation of every window observed in this session."""
    found = []
    if os.path.isdir(REFDIR):
        for name in os.listdir(REFDIR):
            if name.endswith(".json"):
                seen = read_json(os.path.join(REFDIR, name))
                if seen:
                    found.append(seen)
    return found


def next_ref():
    """The number the next new ref gets. One count for the whole session, so
    that refs of different windows never look alike."""
    return read_json(os.path.join(REFDIR, "next"), 1)


def give_refs(elements, before, number=None):
    """Give each element that can be acted on a ref of our own.

    An element keeps its ref from the observation before when it is still
    there, which is judged by its role, its name and its place among the
    elements sharing both. A ref is never given to a second element, so one
    whose element has gone fails instead of landing somewhere else.
    """
    known = {tuple(e["key"]): e["id"] for e in (before or {}).get("elements", [])}
    if number is None:
        number = next_ref()
    seen = {}
    for element in elements:
        if not element["ad"]:
            continue
        nth = seen.get((element["role"], element["name"]), 0)
        seen[(element["role"], element["name"])] = nth + 1
        key = (element["role"], element["name"], nth)
        if key in known:
            element["id"] = known[key]
        else:
            element["id"] = f"e{number}"
            number += 1
        element["key"] = key
    return number


def changes_since(before, window, elements, show_all):
    """What differs from the observation before, as lines, or None when the
    two cannot be compared or differ so much that the whole list reads better."""
    if not before or before.get("all") != show_all:
        return None
    old = {e["id"]: e["line"] for e in before["elements"]}
    new = {e["id"]: e["line"] for e in elements if e.get("id")}
    lines = [f"+ [{i}] {line}" for i, line in new.items() if i not in old]
    lines += [f"~ [{i}] {line}" for i, line in new.items() if i in old and old[i] != line]
    lines += [f"- [{i}] {line}" for i, line in old.items() if i not in new]
    if len(lines) > max(12, len(new) // 2):
        return None
    return lines


def observe(env, show_all=False, brief=False, window=None):
    """Read the current window and remember it as the latest observation.
    With `brief`, also say what changed since the one before."""
    window, windows, elements, partial, document = read_window(env, show_all, window=window)
    result = {"windows": [window_info(w) for w in windows]}
    if not isinstance(elements, list):
        result.update(a11y=False, text=elements)
        return result
    before = last_observation(window["id"])
    number = give_refs(elements, before)
    title = window.get("title") or ""
    write_json(refs_path(window["id"]), {
        "window": window["id"], "all": show_all, "title": title, "document": document,
        "address": window.get("address"),
        "elements": [{k: e[k] for k in ("id", "key", "ad", "line")} for e in elements if e.get("id")]})
    write_json(os.path.join(REFDIR, "next"), number)
    forget_closed_windows(windows)
    note_if_not_mine(window, windows)
    note_window(window)
    header = f'window: {title} ({window.get("app_name")})'
    if partial:
        header += "  [partial]"
    lines = [(f'[{e["id"]}] ' if e.get("id") else "     ") + e["line"] for e in elements]
    address = window.get("address")
    shown = [header] + ([f"address: {address}"] if address else [])
    result.update(a11y=True, text="\n".join(shown + lines), elements=len(lines))
    if address:
        result["address"] = address
    changes = changes_since(before, window, elements, show_all) if brief else None
    if changes is not None:
        if before.get("title") != title:
            header += f'  [was: {before.get("title")}]'
        if address and address != before.get("address"):
            header += f"\naddress: {address}"
        if changes:
            same = len(lines) - sum(1 for line in changes if line[0] in "+~")
            summary = f"{len(changes)} changed (+ new, ~ different, - gone); the other {same} elements and their refs are as before"
        else:
            summary = f"nothing changed: the same {len(lines)} elements, and their refs, as before"
        result["brief"] = "\n".join([header, summary] + changes)
    return result


def note_if_not_mine(window, windows):
    """Say so when the window in front is not the one this caller used last:
    someone else may have brought theirs forward."""
    mine = None if ACTED else agent_entry().get("window")
    if mine and mine != window.get("id"):
        used = next((w for w in windows if w.get("id") == mine), None)
        if used is not None:
            NOTES.append(f'this is the window in front; the one you used last is '
                         f'{json.dumps(used.get("title"), ensure_ascii=False)}, behind it')


def forget_closed_windows(windows):
    """Drop the refs of windows that are no longer open."""
    if not windows:
        return  # the list could not be read; nothing is known to have closed
    open_ids = {w.get("id") for w in windows}
    for seen in observations():
        if seen.get("window") not in open_ids:
            try:
                os.remove(refs_path(seen["window"]))
            except OSError:
                pass


def centre(bounds):
    if not bounds:
        return None
    return int(bounds["x"] + bounds["width"] / 2), int(bounds["y"] + bounds["height"] / 2)


def target_of(env, req):
    """The element a request is aimed at, by ref or by name, as a dict:
    `ad` (its agent-desktop ref), `shown` (how the log names it) and, where
    already known, `centre`. A target by ref also has the observation it
    comes from, and has been checked to be on the page in front (see aim).
    None for a request aimed at no element."""
    if "ref" in req:
        short = req["ref"]
        if short.startswith("@"):
            return {"ad": short, "shown": short}
        seen_all = observations()
        if not seen_all:
            raise Fail("no observation yet" + see_observe("run `observe` before using a ref"))
        for seen in seen_all:
            for element in seen["elements"]:
                if element["id"] == short:
                    return aim(env, {"ad": element["ad"], "shown": short, "id": short,
                                     "all": seen.get("all", False), "seen": seen})
        raise Fail(f"{short} is not in the window any more" + see_observe("run `observe` for the current refs"))
    if req.get("name"):
        return find_by_name(env, req["name"])
    return None


def bring_forward(env, window_id):
    """Make this window the focused one, if it is still open. Returns its
    entry from the window list, or None when it has closed."""
    windows = list_windows(env)
    window = next((w for w in windows if w.get("id") == window_id), None)
    if window is None or window.get("is_focused"):
        return window
    envelope = ad(env, "--headed", "focus-window", "--window-id", window_id)
    if not envelope.get("ok"):
        raise Fail(f'cannot bring the window {json.dumps(window.get("title"), ensure_ascii=False)} '
                   f"forward: {ad_error(envelope)}")
    time.sleep(0.2)
    NOTES.append(f'brought the window {json.dumps(window.get("title"), ensure_ascii=False)} forward')
    return window


def aim(env, target):
    """Make sure a target by ref is where it was seen: its window in front,
    and the page that window shows the same one. Clicks go to a position,
    so without this one would land on whatever has come in front, such as
    a pop-up or a tab opened since."""
    seen = target["seen"]
    window = bring_forward(env, seen["window"])
    if window is None:
        raise Fail(f'{target["shown"]} was in the window {json.dumps(seen.get("title"), ensure_ascii=False)}, '
                   "which has closed" + see_observe("run `observe`"))
    title = window.get("title") or ""
    document = seen.get("document")
    if (title.startswith(document) if document else title == seen.get("title")):
        return target
    # The window shows something else now (another tab, another page, or a
    # new title): look for the element in what is shown.
    _, _, elements, _, now = read_window(env, show_all=target["all"], bounds=True, window=window)
    if isinstance(elements, list) and not (document and now is None):
        give_refs(elements, seen, number=10 ** 9)  # new ones get refs no one has
        for element in elements:
            if element.get("id") == target["id"] and element.get("bounds"):
                return dict(target, ad=element["ad"], centre=scroll_into_view(env, element, window))
    raise Fail(f'{target["shown"]} is not on the page in front: the window shows '
               f"{json.dumps(title, ensure_ascii=False)} now" + see_observe("run `observe` for its refs"))


def find_by_name(env, wanted):
    """The one element with this name, read now. The name must match whole,
    or failing that be contained, without regard to case."""
    window, _, elements, _, _ = read_window(env, bounds=True)
    quoted = json.dumps(wanted, ensure_ascii=False)
    if not isinstance(elements, list):
        raise Fail(f"cannot look for {quoted}: {elements}")
    elements = [e for e in elements if e["ad"]]
    low = wanted.lower()
    found = [e for e in elements if e["name"].lower() == low] or [e for e in elements if low in e["name"].lower()]
    if not found:
        raise Fail(f"no element is named {quoted}" + see_observe("run `observe` to see the names"))
    if len(found) > 1:
        some = "; ".join(e["line"] for e in found[:6]) + ("; ..." if len(found) > 6 else "")
        raise Fail(f"{len(found)} elements are named {quoted} ({some})" + see_observe("run `observe` and use a ref"))
    return {"ad": found[0]["ad"], "shown": quoted, "centre": scroll_into_view(env, found[0], window)}


def centre_of(env, target):
    """Where to click for this element: (x, y), or None when it has no
    known position."""
    if "centre" in target:
        return target["centre"]
    if target["ad"] == "atspi":
        envelope = {"error": {"code": "NOT_FOUND", "message": "not found when the window was read again"}}
    else:
        envelope = ad(env, "get", target["ad"], "--property", "bounds")
        if envelope.get("ok"):
            return centre(envelope["data"].get("value"))
    if target.get("id"):
        # agent-desktop will not find an element again that looks like its
        # neighbours (three "Delete" buttons), nor one from a snapshot it no
        # longer keeps, and an element read through AT-SPI has no handle
        # that lasts. Our own refs tell them apart by their order, so read
        # the window again and take that one.
        window, _, elements, _, _ = read_window(env, show_all=target["all"], bounds=True)
        if isinstance(elements, list):
            give_refs(elements, target["seen"], number=10 ** 9)
            for element in elements:
                if element.get("id") == target["id"]:
                    return scroll_into_view(env, element, window)
    raise Fail(f"{target['shown']}: {ad_error(envelope)} (the element may have gone"
               + see_observe("run `observe`") + ")")


def own_window(env):
    """Before a key press or a paste that names no element: bring forward the
    window this caller last saw, if someone else's window has come in front.
    Not once a step of the request has acted, since that step may have moved
    the focus on purpose."""
    if ACTED:
        return
    mine = agent_entry().get("window")
    if not mine:
        return
    # Only when another window is in front. For a moment, such as while a
    # page loads, no window may count as focused; trying then fails.
    if not any(w.get("is_focused") and w.get("id") != mine for w in list_windows(env)):
        return
    try:
        bring_forward(env, mine)
    except Fail as error:
        NOTES.append(f"{error}; the input went to the window in front")


# --- pixels ------------------------------------------------------------------

def screenshot_png(env):
    # Reading a picture needs no turn, so several requests may take one at
    # the same time: each writes its own file.
    path = os.path.join(RUN, f"shot-{os.getpid()}-{os.urandom(4).hex()}.png")
    try:
        envelope = ad(env, "screenshot", path)
        if not envelope.get("ok"):
            raise Fail("screenshot failed: " + ad_error(envelope))
        with open(path, "rb") as f:
            return f.read()
    finally:
        try:
            os.remove(path)
        except FileNotFoundError:
            pass


def load_image(png_bytes):
    try:
        from PIL import Image
    except ImportError:
        raise Fail("the remote host needs the Python Pillow package for image processing")
    return Image, Image.open(io.BytesIO(png_bytes)).convert("RGB")


# --- events ------------------------------------------------------------------

def log_event(summary, ok=True, who=None):
    """Add an action to the session's log, with who did it. Requests that
    act hold the turn, so two never number an event alike."""
    seq = 0
    try:
        with open(EVENTS, "rb") as f:
            seq = sum(1 for _ in f)
    except OSError:
        pass
    who = who or AGENT
    with open(EVENTS, "a", encoding="utf-8") as f:
        f.write(json.dumps({"seq": seq + 1, "t": time.time(), "ok": ok, "what": summary, "who": who},
                           ensure_ascii=False) + "\n")
    if who in (AGENT, PERSON):
        DID.append(summary)


def read_events(limit):
    try:
        with open(EVENTS, encoding="utf-8") as f:
            return [json.loads(line) for line in f.readlines()[-limit:]]
    except OSError:
        return []


# --- callers -----------------------------------------------------------------

def clean_name(name):
    """A caller's name as the client gave it, kept short and printable."""
    name = "".join(c for c in str(name or "") if c.isprintable()).strip()[:40]
    return name or "anonymous"


def update_agents(change):
    """Apply change(entries) to this session's callers, under a short lock of
    their own: requests that do not act still say who made them."""
    fd = os.open(lock_path("agents"), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        entries = read_json(AGENTS, {}) or {}
        change(entries)
        now = time.time()
        write_json(AGENTS, {k: v for k, v in entries.items() if now - v.get("at", 0) < FORGET_SECONDS})
    finally:
        os.close(fd)


def agent_entry(name=None):
    return (read_json(AGENTS, {}) or {}).get(name or AGENT, {})


def note_window(window):
    """Remember the window this request saw last, as the caller's window."""
    global SAW
    SAW = window


def news_for_caller(entry, events):
    """What others did on this session since this caller's last request, as
    lines. Nothing for a caller seen for the first time."""
    seen = entry.get("seen")
    if seen is None:
        return []
    lines = []
    for event in events:
        if event.get("seq", 0) > seen and event.get("who", "") != AGENT:
            what = event.get("what", "")
            who = event.get("who") or "someone"
            if who == PERSON and what.startswith("you: "):
                what = what[len("you: "):]
            lines.append(f"{who}: {what}")
    if len(lines) > 6:
        lines = lines[:2] + [f"... {len(lines) - 5} more ..."] + lines[-3:]
    return lines


def record_caller(events_before):
    """After a request: what the caller did, where, and how far it has read
    the log."""
    last_seq = max([e.get("seq", 0) for e in read_events(1)] + [events_before])

    def change(entries):
        entry = entries.setdefault(AGENT, {})
        entry.update(at=time.time(), seen=last_seq, waiting=None)
        if DID:
            entry["did"] = DID[-1] if len(DID) == 1 else f"{DID[-1]} (and {len(DID) - 1} before it)"
        if SAW is not None:
            entry.update(window=SAW.get("id"), title=SAW.get("title"), app=SAW.get("app_name"))

    update_agents(change)


def note_viewer():
    """A preview or viewer fetched a picture: show it on the board, at most
    once every few seconds."""
    name = f"{AGENT} (viewer)"
    if time.time() - agent_entry(name).get("at", 0) < 5:
        return
    update_agents(lambda entries: entries.setdefault(name, {}).update(at=time.time(), viewer=True))


def turn_held():
    """Who holds the turn on the current session right now, as Turn.held
    gives it, or None."""
    try:
        fd = os.open(lock_path("turn"), os.O_RDWR | os.O_CREAT, 0o600)
    except OSError:
        return None
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(fd, fcntl.LOCK_UN)
        return None
    except BlockingIOError:
        return Turn.held(fd)
    finally:
        os.close(fd)


def session_agents(events=None):
    """Everyone seen on the current session within FORGET_SECONDS, newest
    first, as `agents`, each with its latest action among the recent events
    as `last`; who holds the turn now, as `turn`, and the same in words, as
    `busy`."""
    entries = read_json(AGENTS, {}) or {}
    now = time.time()
    latest = {}
    for event in read_events(300) if events is None else events:
        if event.get("who"):
            latest[event["who"]] = {"what": event.get("what"), "ok": event.get("ok", True),
                                    "ago": round(now - event.get("t", now))}
    rows = [{"agent": name, "ago": round(now - entry.get("at", 0)), "last": latest.get(name),
             **{k: entry.get(k) for k in ("did", "title", "app", "window", "waiting", "task", "viewer")}}
            for name, entry in entries.items()]
    rows.sort(key=lambda row: row["ago"])
    held = turn_held()
    return {"agents": rows, "turn": held, "busy": Turn.describe(held) if held else None}


def board():
    """Everyone seen on the host's sessions within FORGET_SECONDS, newest first."""
    rows = []
    for session in list_sessions():
        use_session(session["name"])
        here = session_agents()
        holder = here["busy"] if session.get("running") else None
        for row in here["agents"]:
            rows.append(dict(row, session=session["name"], running=session.get("running", False), busy=holder))
    rows.sort(key=lambda row: row["ago"])
    return rows


# --- commands ----------------------------------------------------------------

def after_action(env, summary):
    """Settle, log, and return the fresh observation that every action reports."""
    global ACTED
    ACTED = True
    time.sleep(SETTLE_SECONDS)
    log_event(summary)
    return {} if IN_BATCH else observe(env, brief=True)


def paste(env, text):
    """Paste text at the keyboard focus. The clipboard is put back as it was
    when the request ends (see handle), so that callers do not find each
    other's text in it."""
    global CLIPBOARD
    if CLIPBOARD is None:
        before = ad(env, "clipboard-get")
        CLIPBOARD = (before.get("data") or {}).get("text") or "" if before.get("ok") else ""
    for args in paste_steps(text):
        envelope = ad(env, *args)
        if not envelope.get("ok"):
            raise Fail(ad_error(envelope))


def paste_steps(text):
    """The agent-desktop calls that paste `text` at the keyboard focus. The
    double dash keeps text that starts with a dash from being read as a flag."""
    return [["clipboard-set", "--", text], ["press", "ctrl+v"]]


def typing_steps(text):
    """The agent-desktop calls that type `text` at the keyboard focus the way
    a keyboard does: printable ASCII is pressed key by key, with a pause after
    each press. Anything else has no key here and is pasted."""
    steps, other = [], ""
    for char in text:
        if " " <= char <= "~":
            if other:
                steps += paste_steps(other)
                other = ""
            steps += [["press", "--", KEY_NAMES.get(char, char)], TYPE_GAP_SECONDS]
        else:
            other += char
    if other:
        steps += paste_steps(other)
    return steps


def restore_clipboard(env):
    global CLIPBOARD
    if CLIPBOARD is not None:
        ad(env, "clipboard-set", CLIPBOARD) if CLIPBOARD else ad(env, "clipboard-clear")
        CLIPBOARD = None


def cmd_click(env, req):
    target = target_of(env, req)
    shown = target["shown"] if target else ""
    if target:
        at = centre_of(env, target)
        if at is None:
            # No position known (for example GTK4 under some window managers):
            # fall back to the semantic click, without the actionability wait.
            envelope = ad(env, "click", target["ad"], "--timeout-ms", "0")
            if not envelope.get("ok"):
                raise Fail(ad_error(envelope))
            return after_action(env, f"click {shown} (semantic)")
        x, y = at
    else:
        x, y = int(req["x"]), int(req["y"])
    def press(x, y):
        args = ["--headed", "mouse-click", "--xy", f"{x},{y}"]
        if req.get("button"):
            args += ["--button", req["button"]]
        if req.get("count"):
            args += ["--count", str(req["count"])]
        return ad(env, *args)

    envelope = press(x, y)
    if not envelope.get("ok") and target and ad(env, "scroll-to", target["ad"]).get("ok"):
        # Most likely scrolled out of view: bring the element in and look
        # again for where it is now.
        time.sleep(SETTLE_SECONDS)
        if req.get("name"):
            target = find_by_name(env, req["name"])
        at = centre_of(env, target)
        if at is not None:
            x, y = at
            envelope = press(x, y)
    if not envelope.get("ok"):
        raise Fail(ad_error(envelope))
    return after_action(env, f"click {shown} at {x},{y}".replace("  ", " "))


def cmd_type(env, req):
    text = req["text"]
    replace = bool(req.get("replace"))
    target = target_of(env, req)
    shown_target = target["shown"] if target else ""

    def focus_by_click(failure):
        at = centre_of(env, target)
        click = ad(env, "--headed", "mouse-click", "--xy", f"{at[0]},{at[1]}") if at else failure
        if not click.get("ok"):
            raise Fail(ad_error(click))

    # agent-desktop types into an element it can find again by itself; an
    # element read through AT-SPI, or one to be emptied first, is clicked
    # to take the keyboard focus, and the text pasted there.
    by_agent_desktop = target is not None and target["ad"] != "atspi" and not replace
    envelope = ad(env, "--headed", "type", target["ad"], text) if by_agent_desktop else None
    if envelope is not None and not envelope.get("ok"):
        if envelope.get("error", {}).get("code") != "AMBIGUOUS_TARGET":
            raise Fail(ad_error(envelope))
        focus_by_click(envelope)  # one agent-desktop cannot tell from its neighbours
        envelope = None
    elif envelope is None and target is not None:
        focus_by_click({"error": {"code": "NOT_FOUND", "message": "the element has no known position"}})
    if envelope is None:
        if target is None:
            own_window(env)  # no element named: paste at the keyboard focus
        if replace:
            select = ad(env, "press", "ctrl+a")
            if not select.get("ok"):
                raise Fail(ad_error(select))
        paste(env, text)
    shown = text if len(text) <= 40 else text[:37] + "..."
    verb = "replace with" if replace else "type"
    return after_action(env, f"{verb} {shown_target} {json.dumps(shown, ensure_ascii=False)}".replace("  ", " "))


def cmd_key(env, req):
    own_window(env)
    for index, combo in enumerate(req["keys"]):
        if index:
            # Apps can drop or reorder presses that come too close together.
            time.sleep(KEY_GAP_SECONDS)
        envelope = ad(env, "press", combo)
        if not envelope.get("ok"):
            raise Fail(f"{combo}: {ad_error(envelope)}")
    return after_action(env, "key " + " ".join(req["keys"]))


def cmd_scroll(env, req):
    target = target_of(env, req)
    if target and target["ad"] == "atspi":
        centre_of(env, target)  # reads the element again and scrolls it into view
        envelope, summary = {"ok": True}, f"scroll to {target['shown']}"
    elif target:
        envelope = ad(env, "scroll-to", target["ad"])
        summary = f"scroll to {target['shown']}"
    else:
        args = ["--headed", "mouse-wheel", "--x", str(req.get("x", 640)), "--y", str(req.get("y", 400)),
                f'--dy={req.get("dy", -5)}']
        envelope = ad(env, *args)
        summary = f'scroll dy={req.get("dy", -5)}'
    if not envelope.get("ok"):
        raise Fail(ad_error(envelope))
    return after_action(env, summary)


def cmd_input(env, req):
    """Input from a person using the preview: inject it and return at once.

    Unlike the agent's actions this reads nothing back; the preview fetches
    the next frame itself. Each action is logged, marked as a person's.
    """
    done = []
    for action in req.get("actions", []):
        kind = action.get("kind")
        if kind == "click":
            x, y = int(action["x"]), int(action["y"])
            args = ["--headed", "mouse-click", "--xy", f"{x},{y}"]
            if action.get("button") and action["button"] != "left":
                args += ["--button", action["button"]]
            button = action.get("button") or "left"
            steps, summary = [args], ("click" if button == "left" else button + "-click") + f" at {x},{y}"
        elif kind == "wheel":
            x, y, dy = int(action["x"]), int(action["y"]), int(action["dy"])
            steps = [["--headed", "mouse-wheel", "--x", str(x), "--y", str(y), f"--dy={dy}"]]
            summary = f"scroll dy={dy}"
        elif kind in ("text", "type"):
            text = action["text"]
            if kind == "type" and len(text) > TYPE_MOST:
                raise Fail(f"type takes up to {TYPE_MOST} characters at a time; send longer text as text, which is pasted")
            steps = paste_steps(text) if kind == "text" else typing_steps(text)
            shown = text if len(text) <= 40 else text[:37] + "..."
            summary = ("paste " if kind == "text" else "type ") + json.dumps(shown, ensure_ascii=False)
        elif kind == "key":
            steps, summary = [["press", action["key"]]], "key " + action["key"]
        else:
            raise Fail(f"unknown input: {kind}")
        for args in steps:
            if not isinstance(args, list):
                time.sleep(args)  # a pause between two presses
                continue
            envelope = ad(env, *args)
            if not envelope.get("ok"):
                log_event(f"you: {summary} failed", ok=False, who=PERSON)
                raise Fail(f"{summary}: {ad_error(envelope)}")
        done.append(summary)
    # Runs of the same kind read better as one line.
    merged = []
    for summary in done:
        if merged and summary.startswith("key ") and merged[-1].startswith("key ") and len(merged[-1]) < 60:
            merged[-1] += summary[3:]
        else:
            merged.append(summary)
    for summary in merged:
        log_event("you: " + summary, who=PERSON)
    return {"done": len(done)}


def callers_window(env):
    """The window this caller used last, while it is open and nothing in this
    request has acted yet; otherwise the window in front."""
    window, windows = current_window(env)
    mine = None if ACTED else agent_entry().get("window")
    if mine and (window is None or window.get("id") != mine):
        window = next((w for w in windows if w.get("id") == mine), window)
    return window


def window_strings(env):
    """Title of the caller's window and every name and value in it, for `wait`."""
    window = callers_window(env)
    if window is None:
        return "", []
    title = window.get("title") or ""
    envelope = ad(env, "snapshot", "--window-id", window["id"], timeout=40)
    if not envelope.get("ok"):
        return title, []
    tree = envelope["data"]["tree"]
    document = visible_document(tree, title)
    found = []

    def walk(node):
        if node.get("role") == "webarea" and document is not None and node.get("name") != document:
            return  # a hidden document
        for key in ("name", "value"):
            if node.get(key) not in (None, ""):
                found.append(str(node[key]))
        for child in node.get("children", []):
            walk(child)

    walk(tree)
    # Running text, which the tree above does not carry.
    found += read_text(env, title) or []
    return title, found


# Elements whose content reads as one line of text.
ONE_LINE_ROLES = {"paragraph", "heading", "link", "button", "listitem", "cell", "label", "caption", "menuitem", "tab"}


def text_lines(node, document=None):
    """What a person would read in this part of the tree, top to bottom.

    A name is left out when the text under its element already says it, as
    with a link and the words inside it.
    """
    role = node.get("role") or ""
    if role == "webarea" and document is not None and node.get("name") != document:
        return []  # a hidden document
    below = []
    for child in node.get("children", []):
        below += text_lines(child, document)
    if role in ONE_LINE_ROLES and below:
        below = [" ".join(below)]
    squeeze = lambda text: "".join(str(text).split()).lower()
    name, value = node.get("name"), node.get("value")
    said = squeeze(" ".join(below))
    own = []
    if name and squeeze(name) not in said:
        own.append(" ".join(str(name).split()))
    if value not in (None, "") and squeeze(value) not in said and squeeze(value) != squeeze(name or ""):
        own.append(" ".join(str(value).split()))
    if own and role in ONE_LINE_ROLES and below:
        return [": ".join(own) + " " + below[0]]
    return ([": ".join(own)] if own else []) + below


EMBEDDED = chr(0xFFFC)  # stands for a child element inside a text
NO_TEXT_PACKAGES = "python3-gi gir1.2-atspi-2.0"


def read_text(env, title, document=None):
    """The text of the window with this title as a person reads it, read
    from the accessibility bus itself: agent-desktop reports elements, not
    the running text of paragraphs. With a document (of a browser tab, from
    browser_tabs), the text of that page instead, shown or not. Returns
    lines, or None where the host lacks the Python bindings for it."""
    Atspi = atspi(env)
    if Atspi is None:
        return None
    if document is not None:
        # The page of a tab behind is not visible, but is all there.
        visible = lambda node: True
    else:
        visible = lambda node: node.get_state_set().contains(Atspi.StateType.VISIBLE)

    def showing(node):
        return node.get_state_set().contains(Atspi.StateType.SHOWING)

    def children(node):
        found = (node.get_child_at_index(i) for i in range(node.get_child_count()))
        return [child for child in found if child is not None]

    def own_text(node):
        try:
            iface = node.get_text_iface()
            if iface is None:
                return None
            return Atspi.Text.get_text(iface, 0, Atspi.Text.get_character_count(iface))
        except Exception:
            return None

    def lines_of(node):
        # Visible, not showing: what is scrolled out of view belongs to the text.
        if not visible(node):
            return []
        role = node.get_role_name()
        text = own_text(node)
        kids = children(node)
        if role in ("entry", "password text", "spin button"):
            return ["[" + ("*" * len(text or "") if role == "password text" else (text or "")) + "]"]
        if text and text.replace(EMBEDDED, "").strip():
            # Running text with its children in place, as one line.
            pieces = text.split(EMBEDDED)
            parts = [pieces[0]]
            for index, piece in enumerate(pieces[1:]):
                if index < len(kids):
                    parts.append(" ".join(lines_of(kids[index])))
                parts.append(piece)
            return [" ".join("".join(parts).split())]
        below = []
        for child in kids:
            below += lines_of(child)
        if role in ("table row", "list item") and below:
            return [" | ".join(below) if role == "table row" else " ".join(below)]
        if not below and node.get_name():
            return [" ".join(node.get_name().split())]
        return below

    def find(node, wanted, depth):
        if wanted(node):
            return node
        if depth == 0:
            return None
        for child in children(node):
            hit = find(child, wanted, depth - 1)
            if hit is not None:
                return hit
        return None

    try:
        if document is not None:
            return [line for line in lines_of(document) if line]
        desktop = Atspi.get_desktop(0)
        window = find(desktop, lambda n: n.get_role_name() in ("frame", "dialog", "window")
                      and n.get_name() == title and showing(n), 2)
        if window is None:
            return None
        # In a browser, the page is what is wanted, not the toolbars around it.
        page = find(window, lambda n: n.get_role_name() == "document web" and showing(n), 12)
        return [line for line in lines_of(page or window) if line]
    except Exception:
        return None


def cmd_text(env, req):
    """The text of the current window, without refs: for reading a page."""
    window, windows = current_window(env)
    if window is None:
        raise Fail("no window is visible to the accessibility channel; use `look`")
    if req.get("tab") is not None:
        tab = pick_tab(env, window, req["tab"])
        result = {"title": tab["title"], "app": window.get("app_name"), "address": tab["address"]}
        lines = read_text(env, window.get("title") or "", document=tab["document"]) if tab["document"] else []
        result.update(text="\n".join(lines or []), lines=len(lines or []))
        return result
    note_if_not_mine(window, windows)
    title = window.get("title") or ""
    result = {"title": title, "app": window.get("app_name")}
    lines = read_text(env, title)
    if lines is None:
        envelope = ad(env, "snapshot", "--window-id", window["id"], timeout=40)
        if not envelope.get("ok"):
            raise Fail(f"accessibility channel failed: {ad_error(envelope)}; use `look`")
        tree = envelope["data"]["tree"]
        document = visible_document(tree, title)

        def page(node):
            if node.get("role") == "webarea" and node.get("name") == document:
                return node
            return next(filter(None, map(page, node.get("children", []))), None)

        # In a browser, the page only, as above.
        start = (page(tree) if document is not None else None) or tree
        lines = [line for line in text_lines(start, document) if line]
        result["note"] = ("only the names of elements: running text such as paragraphs is missing, "
                          f"because the host lacks the packages {NO_TEXT_PACKAGES}")
    result.update(text="\n".join(lines), lines=len(lines))
    return result


def window_tabs(env, window):
    framed = browser_frame(env, window)
    if framed is None:
        if (window or {}).get("app_name") in BROWSERS and atspi(env) is None:
            raise Fail(f"reading tabs needs the packages {NO_TEXT_PACKAGES} on the host")
        raise Fail("the window in front is not a Firefox window" + see_observe("run `windows`"))
    return browser_tabs(*framed)


def pick_tab(env, window, which):
    """One tab of the browser window: by its number from 1, or the only one
    whose title or address contains the text."""
    tabs = window_tabs(env, window)
    if isinstance(which, int) or str(which).isdigit():
        number = int(which)
        if not 1 <= number <= len(tabs):
            raise Fail(f"there is no tab {number}: the window has {len(tabs)}")
        return dict(tabs[number - 1], number=number)
    low = str(which).lower()
    found = [(n, t) for n, t in enumerate(tabs, 1)
             if low in t["title"].lower() or low in (t["address"] or "").lower()]
    if not found:
        raise Fail(f"no tab has {json.dumps(which, ensure_ascii=False)} in its title or address"
                   + see_observe("run `tabs`"))
    if len(found) > 1:
        listed = "; ".join(f'{n} {json.dumps(t["title"], ensure_ascii=False)}' for n, t in found[:6])
        raise Fail(f"{len(found)} tabs match {json.dumps(which, ensure_ascii=False)} ({listed}); give its number")
    number, tab = found[0]
    return dict(tab, number=number)


def cmd_tabs(env, req):
    """The tabs of the browser window in front, without switching to any."""
    window, _ = current_window(env)
    tabs = window_tabs(env, window)
    return {"window": window.get("title"),
            "tabs": [{"number": n, "title": t["title"], "address": t["address"], "selected": t["selected"]}
                     for n, t in enumerate(tabs, 1)]}


def cmd_tab(env, req):
    """Show one tab of the browser window in front."""
    window, _ = current_window(env)
    tab = pick_tab(env, window, req["tab"])
    if not tab["selected"]:
        Atspi = atspi(env)
        try:
            action = tab["node"].get_action_iface()
            names = [action.get_action_name(i) for i in range(action.get_n_actions())]
            done = Atspi.Action.do_action(action, names.index("switch"))
        except Exception as error:
            raise Fail(f"cannot switch to tab {tab['number']}: {error}")
        if not done:
            raise Fail(f"Firefox did not switch to tab {tab['number']}")
    return after_action(env, f'tab {tab["number"]} {json.dumps(tab["title"][:40], ensure_ascii=False)}')


def cmd_wait(env, req):
    """Wait until every given condition holds, then observe. Without a
    condition, wait until the picture on the screen stops changing."""
    text, gone, title = req.get("text"), req.get("gone"), req.get("title")
    stable = bool(req.get("stable")) or not (text or gone or title)
    timeout = min(float(req.get("timeout", 15)), 300.0)
    wanted = [f"{label} {json.dumps(value, ensure_ascii=False)}"
              for label, value in (("text", text), ("gone", gone), ("title", title)) if value]
    summary = "wait " + ", ".join(wanted + (["stable"] if stable else []))
    waiting = ", ".join(wanted) or "the screen to stop changing"
    update_agents(lambda entries: entries.setdefault(AGENT, {}).update(waiting=waiting, at=time.time()))
    started = time.time()
    last_picture, seen_title = None, ""
    while True:
        unmet = []
        if text or gone or title:
            seen_title, strings = window_strings(env)
            has = lambda needle: any(needle.lower() in s.lower() for s in strings)
            if text and not has(text):
                unmet.append(f"no element contains {json.dumps(text, ensure_ascii=False)}")
            if gone and has(gone):
                unmet.append(f"an element still contains {json.dumps(gone, ensure_ascii=False)}")
            if title and title.lower() not in seen_title.lower():
                unmet.append(f"the window title does not contain {json.dumps(title, ensure_ascii=False)}")
        if stable:
            picture = hashlib.sha1(screenshot_png(env)).hexdigest()
            if picture != last_picture:
                unmet.append("the screen was still changing")
            last_picture = picture
        waited = time.time() - started
        if not unmet:
            log_event(f"{summary} ({waited:.1f} s)")
            result = {} if IN_BATCH else observe(env, brief=True, window=callers_window(env))
            result["waited"] = round(waited, 1)
            return result
        if waited >= timeout:
            log_event(f"{summary} timed out", ok=False)
            where = f"; the window is titled {json.dumps(seen_title, ensure_ascii=False)}" if seen_title else ""
            raise Fail(f"waited {timeout:g} s but " + " and ".join(unmet) + where)
        TURN.pause(0.5)


def cmd_do(env, req):
    """Several steps in one request, with one observation at the end.

    Nothing observes while the steps run, so their refs are the ones of the
    observation the caller last saw, whatever the steps change. A step aimed
    at a name looks for it when its turn comes. With `show_on_failure`, a
    failed step's error comes with the window as it is then.
    """
    global IN_BATCH, SHOWN_ON_FAILURE, HUNG
    steps = req.get("steps") or []
    show = bool(req.get("show_on_failure"))
    IN_BATCH, SHOWN_ON_FAILURE, HUNG = True, show, False
    table = {"click": cmd_click, "type": cmd_type, "key": cmd_key, "scroll": cmd_scroll,
             "drag": cmd_drag, "wait": cmd_wait}
    failed = None
    try:
        for number, step in enumerate(steps, 1):
            if step.get("cmd") not in table:
                raise Fail(f'step {number}: {step.get("cmd")} cannot be used in `do`')
            try:
                table[step["cmd"]](env, step)
            except Fail as error:
                failed = (number, error)
                break
    finally:
        IN_BATCH = SHOWN_ON_FAILURE = False
    if failed:
        number, error = failed
        told = (f'step {number} of {len(steps)} ({steps[number - 1].get("cmd")}) failed: {error}. '
                f"{number - 1} step(s) before it were done")
        if not show:
            raise Fail(told + "; run `observe` to see where things stand")
        if HUNG:
            # Reading the window would wait on the same hang.
            raise Fail(told + "; the window was not read again, because the app did not answer",
                       {"steps": number - 1})
        # Where things stand, so that the caller need not observe again. A
        # step may have acted in part before it failed; let that settle.
        time.sleep(SETTLE_SECONDS)
        try:
            now = observe(env, brief=True)
        except Exception as trouble:
            raise Fail(told + f"; reading the window then failed too ({type(trouble).__name__}: {trouble})",
                       {"steps": number - 1})
        raise Fail(told + "; what changed in the window is below", {**now, "steps": number - 1})
    result = observe(env, brief=True)
    result["steps"] = len(steps)
    return result


def firefox_profile():
    """A throwaway profile, so the session never touches the user's real Firefox."""
    if not os.path.isdir(FF_PROFILE):
        os.makedirs(FF_PROFILE)
        prefs = {
            "browser.shell.checkDefaultBrowser": False,
            "browser.aboutwelcome.enabled": False,
            "startup.homepage_welcome_url": "",
            "startup.homepage_welcome_url.additional": "",
            "startup.homepage_override_url": "",
            "browser.startup.homepage_override.mstone": "ignore",
            "datareporting.policy.dataSubmissionEnabled": False,
            "datareporting.policy.firstRunURL": "",
            "browser.tabs.warnOnClose": False,
            "browser.sessionstore.resume_from_crash": False,
            "browser.sessionstore.max_resumed_crashes": 0,
            "browser.newtab.preload": False,
            "browser.startup.page": 0,
            "termsofuse.bypassNotification": True,
            "accessibility.force_disabled": -1,
        }
        with open(os.path.join(FF_PROFILE, "user.js"), "w") as f:
            for key, value in prefs.items():
                f.write(f"user_pref({json.dumps(key)}, {json.dumps(value)});\n")
    return FF_PROFILE


def cmd_drag(env, req):
    (x1, y1), (x2, y2) = [int(v) for v in req["from"]], [int(v) for v in req["to"]]
    envelope = ad(env, "--headed", "drag", f"--from-xy={x1},{y1}", f"--to-xy={x2},{y2}")
    if not envelope.get("ok"):
        raise Fail(ad_error(envelope))
    return after_action(env, f"drag {x1},{y1} to {x2},{y2}")


def cmd_launch(env, req):
    argv = list(req["argv"])
    if req.get("a11y") is False:
        # Keep the app off the accessibility bus: nothing can read its
        # elements, and it is spared the code paths that reading triggers.
        env = {k: v for k, v in env.items() if k not in ("ACCESSIBILITY_ENABLED", "QT_ACCESSIBILITY")}
        env.update(NO_AT_BRIDGE="1", GTK_A11Y="none", QT_LINUX_ACCESSIBILITY_ALWAYS_ON="0")
    elif os.path.basename(argv[0]) == "firefox":
        env = dict(env, GNOME_ACCESSIBILITY="1")
    if os.path.basename(argv[0]) == "firefox":
        argv = [argv[0], "--no-remote", "--profile", firefox_profile(), *argv[1:]]
    log = open(os.path.join(RUN, "launch.log"), "ab")
    try:
        subprocess.Popen(argv, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)
    except OSError as error:
        raise Fail(f"cannot launch {argv[0]}: {error}")
    time.sleep(float(req.get("wait", 4)))
    log_event("launch " + " ".join(req["argv"])[:80])
    return observe(env)


def cmd_look(env, req):
    Image, image = load_image(screenshot_png(env))
    width, height = image.size
    if req.get("region"):
        x, y, w, h = req["region"]
        image = image.crop((x, y, x + w, y + h))
        origin = [x, y]
    else:
        origin = [0, 0]
    scale = float(req.get("scale", 1.0))
    if scale != 1.0:
        image = image.resize((max(1, int(image.width * scale)), max(1, int(image.height * scale))), Image.LANCZOS)
    out = io.BytesIO()
    image.save(out, "WEBP", quality=int(req.get("quality", 60)))
    reply = {
        "image_webp": base64.b64encode(out.getvalue()).decode(),
        "screen": [width, height], "origin": origin, "scale": scale, "size": [image.width, image.height],
    }
    if req.get("events"):  # asked for by a pane that shows the screen to a person
        limit = int(req["events"])
        recent = read_events(max(limit, 300))  # also for each agent's latest action
        reply["events"] = recent[-limit:]
        reply.update(session_agents(recent))
    return reply


def cmd_frame(env, req):
    """One preview frame: recent events, plus the screen scaled to the pane's cell grid."""
    png = screenshot_png(env)
    cols, rows = int(req["cols"]), int(req["rows"])
    # Sub-pixels per terminal cell: 1x2 for half blocks, 2x3 for sextants.
    sx, sy = int(req.get("sx", 1)), int(req.get("sy", 2))
    # In image mode the client gives the pixel size of the area it can draw on.
    box = (int(req["px_w"]), int(req["px_h"])) if req.get("px_w") else None
    # Optional cap on the longest edge of the picture that is sent.
    max_px = int(req.get("max_px") or 0)
    digest = hashlib.sha1(png).hexdigest()[:16] + f":{cols}x{rows}:{sx}x{sy}:{box}:{max_px}"
    window, windows = current_window(env)
    result = {
        "hash": digest,
        "events": read_events(int(req.get("events", 6))),
        "title": window.get("title") if window else None,
        "windows": len(windows),
    }
    if digest != req.get("have") and box:
        Image, image = load_image(png)
        # Fit the screen into the box. The client scales the picture to the
        # display size, so never send more pixels than the screen has.
        screen = list(image.size)
        ratio = min(box[0] / image.width, box[1] / image.height)
        display = (max(1, int(image.width * ratio)), max(1, int(image.height * ratio)))
        send = min(1.0, ratio)
        if max_px:
            send = min(send, max_px / max(image.width, image.height))
        if send < 1:
            image = image.resize((max(1, int(image.width * send)), max(1, int(image.height * send))), Image.LANCZOS)
        out = io.BytesIO()
        image.save(out, "WEBP", quality=70)
        result.update(w=image.width, h=image.height, display_w=display[0], display_h=display[1], screen=screen,
                      webp=base64.b64encode(out.getvalue()).decode())
    elif digest != req.get("have"):
        Image, image = load_image(png)
        # A cell is about twice as tall as it is wide, so the picture keeps its
        # shape when it covers cells_w x cells_h cells with cells_w : 2*cells_h
        # equal to the screen's width : height.
        ratio = min(cols / image.width, (rows * 2) / image.height)
        cells_w = max(1, int(image.width * ratio))
        cells_h = max(1, int(image.height * ratio / 2))
        size = (cells_w * sx, cells_h * sy)
        small = image.resize(size, Image.LANCZOS)
        out = io.BytesIO()
        small.save(out, "PNG", optimize=True)
        result.update(w=size[0], h=size[1], png=base64.b64encode(out.getvalue()).decode(), screen=list(image.size))
    return result


# Requests that change what is on the screen, or the refs, take turns.
ACTING = {"start", "stop", "observe", "click", "type", "key", "scroll", "drag", "launch", "input", "wait", "do",
          "tab"}


def handle(req):
    global AGENT
    AGENT = clean_name(req.get("agent"))
    cmd = req.get("cmd")
    if cmd == "version":
        return {"version": VERSION}
    if cmd == "sessions":
        return {"sessions": list_sessions()}
    if cmd == "board":
        return {"board": board()}
    use_session(req.get("session") or DEFAULT_SESSION)
    if cmd == "task":
        task = (req.get("text") or "").strip()[:120] or None
        update_agents(lambda entries: entries.setdefault(AGENT, {}).update(task=task, at=time.time()))
        return {"task": task}
    viewer = cmd == "frame" or (cmd == "look" and bool(req.get("events")))
    caller = cmd not in ("status",) and not viewer and cmd != "input"
    if cmd in ACTING:
        TURN.take(cmd)
    others = []
    events = []

    def told():
        """What comes along with the reply, or with the error."""
        return {k: v for k, v in (("others", others), ("notes", list(NOTES))) if v}

    try:
        if caller:
            events = read_events(10 ** 6)
            others = news_for_caller(agent_entry(), events)
        try:
            reply = run_command(cmd, req)
        except Fail as error:
            error.reply.update({k: v for k, v in told().items() if k not in error.reply})
            raise
        return {**reply, **told()}
    finally:
        TURN.give_up()
        if viewer and os.path.isdir(RUN):
            note_viewer()
        elif caller and os.path.isdir(RUN):
            record_caller(max([e.get("seq", 0) for e in events] + [0]))
        elif cmd == "input" and os.path.isdir(RUN):
            update_agents(lambda entries: entries.setdefault(PERSON, {}).update(
                at=time.time(), did=(DID[-1] if DID else "input").removeprefix("you: ")))


def run_command(cmd, req):
    if cmd == "stop":
        session_sh("stop")
        if req.get("forget"):
            # Drop what the session saved: its browser profile and tool state.
            doomed = [FF_PROFILE, os.path.join(SDIR, "state")] if SESSION == DEFAULT_SESSION else [SDIR]
            for path in doomed:
                shutil.rmtree(path, ignore_errors=True)
        return {"stopped": True, "forgotten": bool(req.get("forget"))}
    if cmd == "status":
        if not session_running():
            return {"running": False}
        env = session_env()
        _, windows = current_window(env)
        return {"running": True, "display": env.get("DISPLAY"), "vnc_socket": os.path.join(RUN, "vnc.sock"),
                "windows": [window_info(w) for w in windows],
                "events": len(read_events(10 ** 6))}
    if cmd == "frame" and not session_running():
        return {"running": False}
    started = ensure_session(req.get("geometry", "1280x800"))
    env = session_env()
    if cmd == "start":
        if started:
            log_event("session started")
        return {"started": started, "display": env.get("DISPLAY")}
    if cmd == "observe":
        return observe(env, show_all=bool(req.get("all")))
    if cmd == "windows":
        return {"windows": [window_info(w) for w in list_windows(env)]}
    table = {"click": cmd_click, "type": cmd_type, "key": cmd_key, "scroll": cmd_scroll,
             "launch": cmd_launch, "drag": cmd_drag, "look": cmd_look, "frame": cmd_frame, "input": cmd_input,
             "wait": cmd_wait, "do": cmd_do, "text": cmd_text, "tabs": cmd_tabs, "tab": cmd_tab}
    if cmd not in table:
        raise Fail(f"unknown command: {cmd}")
    try:
        return table[cmd](env, req)
    finally:
        restore_clipboard(env)


def main():
    try:
        request = json.load(sys.stdin)
        response = {"ok": True, **handle(request)}
    except Fail as error:
        response = {"ok": False, "error": str(error), **error.reply}
    except Exception as error:  # report, never hang the client on a traceback
        response = {"ok": False, "error": f"{type(error).__name__}: {error}"}
    json.dump(response, sys.stdout, ensure_ascii=False)


if __name__ == "__main__":
    main()

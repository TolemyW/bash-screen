# bash-screen reference

Material to look up. For a first run, see the [README](../README.md).

## How it works

- The agent calls the `bash-screen` CLI. Each call is one SSH round trip to a
  helper on the remote host; one SSH connection is reused across calls.
- The helper is `bs_remote.py`, run by the host's Python. A second one, written
  in Rust, can be [chosen instead](#the-rust-helper).
- The remote host runs an isolated GUI session: an Xvnc virtual display, the
  openbox window manager, and a private session bus. Nothing listens on a
  network port.
- The helper reads the UI through
  [agent-desktop](https://github.com/vercel-labs/agent-desktop) (the
  accessibility tree) and falls back to screenshots and coordinates for
  anything the tree does not cover.

## Install

`herdr plugin install` downloads the binary for your system from the GitHub
release, checks it against the release's checksums, and links `bash-screen`
into `~/.local/bin`. The link is refreshed at every herdr start, so it follows
plugin updates. It never replaces a file that is not its own link.

Where there is no prebuilt binary the install builds from source instead,
which needs Rust. Set `BASH_SCREEN_BUILD_FROM_SOURCE=1` to force that.

## Remote host

Tested on Ubuntu 22.04, 24.04 and 26.04 and Debian 12 and 13. Older releases
do not work, because agent-desktop needs glibc 2.35.

The host must already have these packages:

- `dbus`, `at-spi2-core`, `x11-xkb-utils`
- Python 3 with Pillow
- `curl` or `wget`, to download agent-desktop
- on Ubuntu 22.04 also `xkb-data`, which any host with a desktop has
- optionally `python3-gi` and `gir1.2-atspi-2.0`, for [reading text](#reading-text)
  and [Firefox pages and tabs](#firefox)

`init` checks for them and prints the `apt-get install` command an
administrator should run if any are missing. Everything else (Xvnc, openbox,
agent-desktop and the helper) is put into the remote directory without root.

The first three packages cannot be put there instead: the accessibility bus launcher
starts `/usr/bin/dbus-daemon`, and the X server runs `/usr/bin/xkbcomp`, at
paths that cannot be changed.

`bash-screen init` runs three steps that are also available on their own:
`config`, `setup` and `start`. Finished steps are skipped when it runs again.
`--remote-dir` and `--geometry` change the defaults.

## Observations, refs and names

`observe` lists the elements of the current window that can be acted on, each
with a ref such as `e12`. `--all` adds named elements that cannot, such as
headings.

- A ref stays with its element from one observation to the next. Whether an
  element is still the same one is judged by its role, its name and its place
  among the elements that share both.
- A ref is never given to a second element. One whose element has gone fails
  with `e12 is not in the window any more`.
- Elements with the same role and name, such as a `Delete` button in every
  row, are told apart only by their order. When one goes, each one after it
  takes over the ref of the one before, and the last ref is reported gone.
- An element whose name changes, such as a button going from `Save` to
  `Saving…`, counts as one gone and one new.
- Refs are kept per window, and numbered across the session, so refs of two
  windows never look alike. Going back to a window that was observed before
  keeps the refs it had then. The refs of a window go when it closes.
- A ref can be used while its window is behind another one: an action by
  ref first brings that window forward. If the window now shows another page
  or tab than when the ref was seen, the action fails with `e12 is not on the
  page in front` instead of acting on whatever is there.

After an action, a `wait` or a `do`, the reply says what changed since the
observation before:

```
window: Orders — Mozilla Firefox (firefox-bin)
3 changed (+ new, ~ different, - gone); the other 28 elements and their refs are as before
+ [e31] button "Undo"
~ [e28] textfield "Name" = "Ada"
- [e27] button "Delete"
```

- The whole list is printed instead when the window was not observed
  before, when the observation before was made with `--all`, or when more
  than half of the elements (and more than 12) changed.
- `observe` always prints the whole list.
- With `--json`, `text` is always the whole list and `brief`, when present,
  is the report of changes.

`click`, `type` and `scroll` take `--name <text>` in place of a ref.

- The window is read at that moment, so no observation is needed first, and
  in a `do` a name can aim at an element that an earlier step brought up.
- An element matches when its name is the text, whatever the case. If none
  is, elements whose name contains the text match.
- It fails when no element matches, and when several do; the error lists
  them.

## Reading text

`bash-screen text` prints what the current window says, without refs. In a
browser it prints only the page, not the toolbars.

- A paragraph is one line, with the text of its links in place.
- A table row is one line, with ` | ` between cells.
- An input shows its content in `[ ]`; a password input shows `*` for each
  character.
- Parts that are not showing, such as other tabs, are left out. Text that is
  only scrolled out of view is included.

This reads the accessibility bus directly and needs two more packages on the
host, `python3-gi` and `gir1.2-atspi-2.0`. `init` works without them and
names them as optional when they are absent. Without them `text` prints the names of the elements only, says so, and
leaves out running text such as paragraphs; `wait --text` and `wait --gone`
then do not see that text either.

`text --tab <tab>` prints the page of another Firefox tab without switching
to it. The tab is given as for `tab` (see [Firefox](#firefox)).

## Firefox

With `python3-gi` and `gir1.2-atspi-2.0` on the host, Firefox windows are
read through the accessibility bus directly, page in front only, instead of
through agent-desktop. agent-desktop walks the pages of all open tabs and stops
after a few seconds, so with many tabs open it often leaves out the page in
front and marks the observation `[partial]`.

- `observe` lists the toolbars, the tabs and the page in front, and prints the
  page's address under the window title:

  ```
  window: Orders — Mozilla Firefox (firefox-bin)
  address: https://shop.example.org/orders
  ```

  After an action, the address line is printed again when it has changed.
- Elements read this way are acted on by position. One outside the window is
  scrolled into view first.
- `bash-screen tabs` lists the tabs of the Firefox window in front: number,
  title and address, with `*` at the one shown. A tab Firefox has not loaded
  yet has no address.
- `bash-screen tab <tab>` shows a tab, by its number or by text that only its
  title or address contains, and prints what changed like an action does.
- Without the two packages, Firefox is read through agent-desktop like any app,
  and `tabs`, `tab` and `text --tab` fail and name the packages.

## Typing

`type` with `--ref` or `--name` types into that element; without one it
pastes at the keyboard focus. `--replace` selects what the element holds and
types over it, for a field that is already filled in. `key` with several
combos presses them a moment apart, since apps can drop presses that come too
close together.

A field that refuses pasted text takes key presses, one for each character:
`bash-screen key a l l o w space p a s t i n g`. Firefox's developer console
asks for that phrase before it accepts a paste.

## Waiting and batches

`bash-screen wait` returns an observation once its conditions hold:

| Option | Holds when |
|---|---|
| `--text <text>` | The name or value of some element in the current window, or a line of its text, contains the text |
| `--gone <text>` | No element contains the text |
| `--title <text>` | The title of the current window contains the text |
| `--stable` | Two screenshots taken half a second apart are identical |
| `--timeout <seconds>` | Not a condition: how long to wait, 15 by default and 300 at most |

- Several conditions can be given; all must hold at the same check.
- Without a condition, `wait` behaves as `--stable`.
- Text is compared without regard to case, and as part of a longer string:
  `--gone Save` keeps waiting while an element reads `Saved`.
- The window is checked every half second. A check of a large window can
  take longer than that by itself.
- On a timeout the command fails and says which conditions were not met and
  what the window is titled.
- `--text` and `--gone` read the window's elements, so they are of no use
  with an app started with `launch --no-a11y`. `--stable` is. A page that never
  stops moving, such as one with a blinking caret or a clock, never becomes
  stable.

`bash-screen do` sends several actions as one request and observes once at
the end:

```sh
bash-screen do click e7 then type "Ada" then key tab return then wait --text Saved
```

- The steps are `click`, `type`, `key`, `scroll`, `drag` and `wait`, with
  their usual arguments. The last step can also be `text` or `look`, with
  their usual arguments: it reads the window in a second request once the
  other steps have run, and its output follows the observation. Other
  commands, and arguments that cannot be used, are rejected before anything
  is sent.
- Steps are separated by the word `then` on its own. The single word `then`
  can therefore not be typed in a batch; text that only contains it can.
- Nothing is observed between the steps, so refs mean what they meant in the
  observation made before the batch, for every step. A ref to an element
  that has since disappeared fails.
- A failing step ends the batch. The error names the step and says how many
  were done before it; nothing is undone. What changed in the window follows
  the error, so no `observe` is needed to see what the steps before it did.
  When the step failed because the app did not answer, the window is not
  read again, since that would wait as long.
- When the actions all ran but the last `text` or `look` fails, the
  observation is printed and the error says that every step was done.
- With `--json`, the reply has `steps`, the number of actions that ran;
  after a failure, the number done before the failing one, with `ok` false
  and `error`. The reading of a last `text` or `look` step is under `then`;
  if it failed, `then` has `ok` false and `error`. The reply of `wait` has
  `waited`, in seconds.

```sh
bash-screen do type --ref e7 "ada@example.org" then click --name Save then wait --text Saved then text
```

## Where the time goes

`bash-screen stats` sums up the recent calls to a session: how many there
were, how long they took inside bash-screen, and how much time passed
between them, which is time spent in the agent and the tools that run it.
It covers the latest stretch of calls without a pause of 10 minutes, or the
last minutes given with `--since <minutes>`.

```text
31 calls to my-host over 6m 40s, the last 2m 5s ago
  in bash-screen  24.1s, 0.8s a call
  between calls   6m 16s, 12.5s on average, the longest 48.0s
  failed          3
  commands        observe 9, click 8, text 6, do 4 (15 steps), look 3, launch 1
```

- Each call is recorded on this machine, in
  `~/.local/state/bash-screen/calls.jsonl`: the session, the command, when
  it started, how long it took, how many steps a batch had, and whether it
  worked. What was typed is not recorded. Past 1 MB the file moves aside to
  `calls.jsonl.1`, replacing the one before.
- Calls from a viewer, such as the preview, are not recorded, and neither are
  `init` and `setup`.
- When several agents use one session, their calls are counted together and
  the time between calls means less.

## Sharing a session

Several agents, and a person at a viewer, can use one session. Each request
says who sends it: `BASH_SCREEN_AGENT` when it is set, otherwise the program
that runs `bash-screen`, found above the shells that pass the command on,
such as `claude-4242`. A person's input from a viewer is shown as `person`.

- **Turns.** Requests that act or observe take turns; reading with `text`,
  `look` and `windows` does not wait. `wait` lets others act between its
  checks. A request that waits longer than 15 seconds for its turn fails with
  who holds it: `the session is busy: agent-a has been running launch for
  16 s`.
- **Your window.** The window a caller observed last is its own. `key`, and
  `type` without a ref, bring it forward first when another window has come
  in front, and say so: `(brought the window "Orders — Mozilla Firefox"
  forward)`. `wait` checks its own window, wherever it is. `observe` and
  `text` read the window in front, and say when that is not the caller's.
  Within one `do`, only the first step does this: after a step has acted, the
  focus is where that step left it.
- **What others did.** A reply ends with what others did on the session since
  the caller's last command:

  ```
  others on this session since your last command:
    agent-b: click e41 at 300,212
    person: type "hello"
  ```

  With `--json` the reply has `others`, and `notes` for lines such as the one
  above about a window brought forward.
- **The clipboard.** A paste puts back what the clipboard held before, once
  the request is done.
- **The board.** `bash-screen board` shows, for each session of the host,
  everyone seen in the last hour: the window they work in, what they did
  last and when, what they wait for, and their task. `bash-screen task
  "<what you are doing>"` sets the one-line task; `task --done` clears it.
  Viewers that show the screen are listed as watching. Task lines are stored
  on the host and shown to everyone, so keep account names and secrets out
  of them.

```sh
BASH_SCREEN_AGENT=agent-a bash-screen task filling the signup form
bash-screen board
```

Work that can run side by side still goes best in separate sessions: they do
not share focus, windows or turns.

## Input from a viewer

`bash-screen input` is for a program that shows the screen to a person, such
as the [Herdr app mod](../herdr-app/RECIPE.md). It is not listed by `--help`
and is not meant for an agent: it injects the actions and returns at once,
without the observation that `click`, `type` and `key` print.

```sh
bash-screen input '[{"kind":"click","x":640,"y":400},{"kind":"text","text":"hi"},{"kind":"key","key":"return"}]'
```

The argument is a JSON list. Each action has a `kind`:

| `kind` | Other fields | Effect |
|---|---|---|
| `click` | `x`, `y`, optional `button` (`left` by default) | A click at that screen position |
| `wheel` | `x`, `y`, `dy` | Turns the wheel at that position; negative is down |
| `type` | `text`, up to 200 characters | Types the text at the keyboard focus key by key, as a keyboard does. Characters outside printable ASCII have no key and are pasted |
| `text` | `text` | Pastes the text at the keyboard focus, replacing the remote clipboard |
| `key` | `key` | A key or combination, as for `bash-screen key` |

- The actions run in order in one round trip. The first one that fails ends
  the call; the ones before it stay done.
- The reply is the number of actions done, as `done` with `--json`.
- Each action appears in the action log marked `you:`, typed text as `type`
  and pasted text as `paste`.
- It does not open the preview pane.

A viewer takes its pictures with `bash-screen look --viewer`, which differs
from a plain `look` in four ways:

- With `--json`, the reply also has `events`, the last 60 entries of the
  action log (each with `seq`, `ok`, `what` and `who`), and the `host` and
  `session` the picture is of. It also has `agents`, everyone seen on the
  session in the last hour as on the `board` (each with `agent`, `ago` in
  seconds, `task`, `waiting`, `did`, `title`, `viewer`, and `last`, its
  latest action among the last 300 in the log, with `what`, `ok` and `ago`,
  or null). While someone acts, `turn` says who, with `agent`, `what` (the
  command) and `for` (seconds so far), and `busy` says the same in words;
  otherwise both are null.
- It records that a viewer of that session is open. For ten seconds after,
  commands in the Herdr app do not open a pane for that session.
- It does not open the preview pane.
- It shares its request with other viewers, as described under
  [Preview](#several-viewers).

With `BASH_SCREEN_FOLLOW=<key>` in its environment, a viewer that a command
opened beside a terminal acts on the session that terminal last used, whatever
`--host` and `--session` say. The key is given to the mod as the prop
`follow`.

## Preview

The preview pane follows the session its calling pane last used. In the Herdr
desktop app it needs no plugin, only `bash-screen`, `herdr-app` and `hc` on
the `PATH`. `bash-screen preview --host <host> --session <name>` chooses what
a preview of your own shows.

In the Herdr desktop app the pane is the [mod](../herdr-app/RECIPE.md) when
version 0.5.2 or later of it is installed, and the preview in a terminal
otherwise.

- No pane is opened while a mod pane shows the session, whether a command
  opened it or you did.
- A terminal preview that is already open beside the calling pane is kept.
  Close it to get the mod pane at the next command.
- The keyboard stays with the pane that had it.

It draws a real image when the terminal supports the Kitty graphics protocol,
and quadrant block characters otherwise. Its text goes wherever the pane has spare
room: a column beside the picture, or lines below it.

Character previews apply mild edge sharpening after downsampling and choose
the two colours in each cell by minimizing RGB error. `quad` uses 2x2 samples
per cell and widely supported block glyphs. `sextant` uses 2x3 samples but needs
a font with Unicode sextant glyphs; missing glyphs appear as empty boxes.
Set `BASH_SCREEN_PREVIEW_BLOCKS=quad` (or `sextant`, `half`, `image`, `auto`)
to override `preview_blocks` for one preview process. To increase character
detail, reduce terminal font size or enlarge the pane. `res full` and the
resolution keys change the image pixel cap, not the character grid.

Besides the keys in the preview pane, the resolution can be changed:

- from anywhere, with `bash-screen res up`, `res down`, `res 960` or
  `res full`;
- in herdr, by binding the plugin actions `bash-screen.sharper` and
  `bash-screen.coarser` to keys.

While you are in control of the screen:

- The picture is sent at 960 pixels or more.
- Typed text is pressed key by key on the remote screen. Text pasted into the
  terminal is pasted there, which replaces the remote clipboard.
- Dragging with the mouse is not supported, and keys that herdr or the
  terminal keep for themselves never reach the pane.
- Your actions appear in the action log marked `you:`. Nothing stops you and
  the agent from acting at the same time.

### Several viewers

The previews in terminals, the mod panes and the HTML viewers on one machine
take their pictures through one queue, so that they leave room for commands:
a host allows only so many sessions on one SSH connection, ten unless its
`sshd` is configured otherwise.

- Viewers of one session that ask for the same picture at the same time share
  one request to the host.
- At most three requests for pictures are on their way to a host at a time,
  whatever sessions they are for. The others wait.
- A viewer that has no picture after 15 seconds says so and asks again at its
  next refresh. A request that the host does not answer in that time is ended.

## HTML viewer

`bash-screen [--host HOST] [--session NAME] web [--port PORT] [--interval SECONDS] [--open]`
serves the current target in a browser. Python 3 must be available locally.
The default port is `0` (an available port); refreshes default to one second,
with `--interval` accepting 0.2–60 seconds. `--open` launches the default browser;
otherwise open the complete URL printed in the terminal. `--json` emits one
startup object with `event: "ready"` and `url`.

The server binds only to `127.0.0.1` and requires a per-run token carried in the
printed URL fragment. Copy the complete URL from the terminal to open another
browser tab. Keep it private for the lifetime of the viewer.
Input is off until **Take control** is selected. Click the picture to focus
keyboard input; `Ctrl+]` releases control. On macOS, Command combinations sent
to the picture map to Control on the remote Linux desktop. Browser-reserved
shortcuts may remain local. Keystrokes are pressed as keys on the remote
screen; pasted text, text from an input method and **Send text** are pasted.
Clicks, wheel events and keystrokes are sent in order; dragging is not supported.
Pausing releases control. Failed input is not retried, because part of it may
have already reached the remote app.

The picture is fetched at native resolution with WebP quality 90. Identical
images are not sent again from the local server to the browser. This is a
periodic screenshot viewer, not a video stream; latency includes an SSH round
trip. The existing terminal and native viewers remain available. Stop the local
server with `Ctrl+C`; the remote session is left running.

## Configuration

`bash-screen config` prints the file in use, normally
`~/.config/bash-screen/config.toml`.

| Key | Default | Meaning |
|---|---|---|
| `host` | | The default host: an SSH host as you would pass it to `ssh`, or `local` |
| `remote_dir` | `~/.bash-screen` | Directory on the default host holding the tools |
| `geometry` | `1280x800` | Size of the virtual screen, fixed per session |
| `preview_direction` | `auto` | Where the preview pane opens: `auto` (right of a wide pane, above a narrow one), `right`, `down` or `up` |
| `preview_blocks` | `auto` | How the preview draws: `auto`, `image`, `sextant`, `quad` or `half` |
| `preview_max_px` | `640` | Longest edge of the picture sent to the preview; `0` sends the full screen |

Another host can have its own `remote_dir` and `geometry`:

```toml
[hosts.other-host]
remote_dir = "~/tools/bash-screen"
```

## Environment variables

| Variable | Effect |
|---|---|
| `BASH_SCREEN_CONFIG` | Use this config file |
| `BASH_SCREEN_HOST` | Host to act on, as `--host` |
| `BASH_SCREEN_SESSION` | Session to act on, as `--session` |
| `BASH_SCREEN_AGENT` | The name this caller is known by to others on the session |
| `BASH_SCREEN_NO_PREVIEW` | Do not open the preview pane |
| `BASH_SCREEN_BUILD_FROM_SOURCE` | Build from source at install time instead of downloading a binary |
| `BASH_SCREEN_DEBUG` | Make the preview log the timing of each redraw to `~/.local/state/bash-screen/preview-timing.log` |
| `BASH_SCREEN_HELPER` | `rust` runs [the Rust helper](#the-rust-helper) on the host instead of `bs_remote.py` |
| `BASH_SCREEN_HELPER_FILE` | Copy this file to the host as the Rust helper instead of the released one; for a helper built from a checkout |

## The Rust helper

With `BASH_SCREEN_HELPER=rust`, requests are answered by `bs-helper`, a program
of its own built for Linux on x86_64 and arm64. The host then needs no Python,
Pillow or `python3-gi`. Set the variable for `init` too, so that it checks for
the right packages.

The CLI downloads the program for the host's processor from the release of its
own version, checks it against the release's checksums, and copies it over SSH,
so the host itself needs no access to GitHub. Where the release has none, build
it from a checkout and name it in `BASH_SCREEN_HELPER_FILE`.

It does less than `bs_remote.py`:

- It does not tell agents that share a session about each other, and does not
  keep their actions apart.
- It has no `tabs` and `tab`, ignores `text --tab`, and reads Firefox through
  agent-desktop like any app.
- It ignores `type --replace`: the text is added to what the field holds.
- Screenshots of one session taken at the same time can fail.

## Known limits

- Electron and Chromium apps can crash on a key press after their elements
  have been read. Start them with `launch --no-a11y`. Only one Electron app
  has been tried, and Chrome itself has not.
- When a dialog covers a page, `observe` still lists the covered elements,
  ahead of the dialog's own.
- An action by ref brings its window forward, but a smaller window kept on
  top of it, or a dialog drawn inside the page, can still take the click.
- Callers are told apart by name only. Two agents started from the same
  program process, or both given one `BASH_SCREEN_AGENT`, count as one.
- A dropped connection is not resumed, and a repeated request is not
  recognised as a repeat.
- A session shares the remote user's home directory; only the display and the
  session bus are isolated. Each session does get its own Firefox profile.

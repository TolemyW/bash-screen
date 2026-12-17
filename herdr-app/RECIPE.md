# bash-screen

A pane that shows the screen of a remote Linux machine, the one a coding agent is driving through the [bash-screen](https://github.com/TolemyW/bash-screen) CLI. The person watches what the agent does in the browser or desktop app over there, and can click, type and scroll on the picture to help.

![bash-screen](preview.png)

## What you see

- **Header**, 26 px high, `chrome` background, 12 px text, left to right:
  - `bash-screen` in `foreground`.
  - The host and session as the CLI reports them (`my-host · main`), in `muted`; before the first picture, what the block's props name, or `default host · main`. Followed by `· 2 agents` while agents other than the person have used the session in the last ten minutes.
  - What the last action did (`click 640,400`, `type 5 chars`, `key ctrl+l`), in `dim`, taking the free space and truncated.
  - The size of the picture in `dim`: `1280×800` at full size, `640×400 of 1280×800` at half size; `connecting …` before the first picture; `not connected` in `blocked` when the CLI fails before the first picture or twice in a row.
  - Two text buttons, `muted`, `raised` background on hover: `1:2` / `1:1` and `Take over`.
- **Header while taken over**: the same 26 px row, so the picture does not move. `selected` background, text in `foreground`; `Taken over` in semibold in place of `bash-screen`, the host and session followed by `· VNC on localhost:<port>, no password` while a tunnel is open, the last action, the size, `1:2` / `1:1`, then `VNC` (or `Open viewer` while a tunnel is open) and `Hand back` in place of `Take over`.
- **Picture**, under the header: the remote screen, as large as fits with its proportions kept, centred horizontally and aligned to the top. Before the first picture: `Waiting for the first picture …` in `dim`; on failure, the CLI's error text in `blocked`.
- **Log**: who uses the screen, then the most recent actions on it, the agents' and the person's, oldest first, 12 px text in rows of 18 px.
  - For a minute after a screenshot failed, a first row `look failed at 13:26:52: <the CLI's error>` in `blocked`.
  - One row for each agent seen on the session in the last ten minutes, newest first, at most six, viewers left out: its name (`you` for the person) in `foreground`, 96 px wide and truncated; then what it waits for, or its task, or its latest action in the log, in `muted`, truncated; then how long ago it was seen (`12s`, `4m`) in `dim`.
  - The agent whose turn it is, while it acts, has its row first if it had none, and the row says the command and for how long, then its latest action (`do 7s · click at 600,500`), with `now` in place of the time, both in `accent`. The person's input counts as theirs. Half a row of space follows these rows.
  - Each action row is the action's number in `dim`, 36 px wide, then who did it in `dim`, 96 px wide (left out when the helper names no one), then what it did in `muted`, truncated; a failed action is in `blocked`. The person's actions are named `you` and lose their `you:` prefix.
  - The agent rows come out of the room the log has; the action rows get the rest. The picture is sized first and the log takes what is left: under the picture and as wide as it when at least one row fits there, as many rows as fit; otherwise in a column to the right of the picture, which then sits at the left edge, when at least 200 px are free there, with as many rows as its height holds; otherwise not at all. At most 60 rows, the number the CLI sends.

## How it behaves

- Every 1.5 s the mod takes a screenshot. When the screen has not changed, nothing is redrawn.
- A changed picture replaces the old one without a blank moment in between.
- Until the person presses `Take over`, the pane only watches: a press on the picture gives the pane the keyboard and says `view only: press Take over to use the screen` in the header; keys and the wheel do nothing.
- `Take over` puts the header in its taken-over form. From then on a left press on the picture clicks that point on the remote screen and gives the pane the keyboard. `Hand back`, or Ctrl+] as in the terminal preview, ends it and closes any tunnel. A reload of the mod starts watching again, unless a tunnel is still open.
- The press leaves a 14 px ring at that point. It pulses in `accent` until the outcome is known, then stays for 0.9 s in `done` when the picture changed after the click, or in `blocked` when it did not or the click could not be sent.
- With the keyboard on the pane, typed characters are typed remotely; Enter, Backspace, Escape, Tab, Delete, the arrows, Home, End, Page Up and Page Down, and combinations with Ctrl and Alt are sent as keys. Combinations with Cmd are left to the app.
- The wheel over the picture turns the remote wheel, one notch per 40 px of travel.
- Actions go out in order, each batch in one call. Whatever is done while a call is on its way goes out together in the next. After a batch the mod looks again at once and three more times 0.3 s apart, so the answer shows without waiting for the timer.
- `1:2` / `1:1` switches between half-size and full-size screenshots; the choice is remembered per pane. While the pane is only watching and has the keyboard, `+` (or `=`) chooses full size and `-` half size, and the header says which; once taken over, those keys go to the remote screen.
- While taken over, `VNC` opens an SSH tunnel to the session's VNC socket and keeps it open until `Hand back`. A notification says so, the address goes to the clipboard, and `Hand back` closes the tunnel and says so in another notification. `Open viewer` opens `vnc://localhost:<port>` with the system's viewer. Closing the pane closes the tunnel; a reload of the mod keeps it.
- With the prop `follow`, the pane shows whichever session the terminal behind that key used last, and changes with it. The CLI sets this prop on the pane it opens beside a terminal.
- Each screenshot tells the CLI that the pane is open, so that a command in a terminal does not open a second pane for the same session.
- It does not follow agent statuses and has no key commands of its own.

## Built from

- `mods/bash-screen/` (`mod.json`: `{ "place": "none", "focusable": true }`): the pane. Props: `host`, `session`, both optional; they become the CLI's `--host` and `--session`. Prop `follow`, optional: a key that goes to every CLI call as `BASH_SCREEN_FOLLOW` in the environment and then takes the place of the other two.
- `mods/bash-screen-frame/` (`place: none`): a mod that draws an empty `div()`. Its folder holds the pictures.
- Open it with `pane.split {direction, mod: "bash-screen", props}` or as a layout block.
- `herdr`: `exec`, `theme`, `appHome`, `props`, `checking`, `nextCommand`; `cx.timer.every`, `cx.timer.after`, `cx.focus_handle`, `cx.write_to_clipboard`, `localStorage`.
- Programs it runs: `bash-screen` (`look --viewer --scale <s> -o <file> --json`, whose reply carries `screen`, `events`, `agents`, `turn`, `host` and `session`; `input <JSON list of actions>`; `vnc`), through `env` when following; `ssh` in the background for the take-over tunnel, with `kill` to end it; `open` or `xdg-open` for the viewer; and `sh`, `cmp`, `cp`, `mv`, `rm`, `mkdir`, `nohup`, `sleep` around them. `bash-screen` and the tunnel connect to the remote host over SSH. Nothing else reaches the network.
- Files it writes: `data/bash-screen/<id>-next.png` and `<id>-last.png`, `mods/bash-screen-frame/<id>-a.png` and `<id>-b.png`, all under the app's home; `<id>` is random per pane and the four files are removed when the pane closes.
- One `sh -c` script per screenshot: take it into `data/`, `cmp` it with the last published one, and only when different copy it to `-last` and `mv` it to the picture that is currently behind.
- The picture area is a `relative()` box holding two `image()` elements, both `absolute()` at 0,0 and the same size, the current one drawn last. 0.5 s after a change is saved to the one behind, the two swap order (the app shows a saved picture 0.2 to 0.45 s later; a shorter wait shows the picture from two changes ago for a moment).
- Press position: `event.local_position` of `on_mouse_down("left")` on the box, divided by the box's size, times the remote size from the CLI's reply (`screen`).

## Watch out

- `image()` caches by path. A picture saved under `data/` never updates on screen; a hidden file does not either.
- A file saved anywhere inside a mod's own folder, subfolders included, restarts that mod. Pictures saved in the pane's own folder leave it stuck on `Waiting for the first picture …`. That is why a second, empty mod owns them.
- Showing one picture file and overwriting it flashes on every change. Keep two and write to the hidden one.
- `mv` into place, never write the PNG in place: the app may read a half-written file.
- Without the screenshot comparison the whole window redraws every 1.5 s. A page with a blinking caret or a clock still changes every time.
- Use `bash-screen input`, not `click`, `type` and `key`: those read the whole window back after each action and take three times as long. `look --viewer` needs bash-screen 0.5.2 or later; with an older one the pane shows the CLI's complaint about the flag.
- Send typed characters as `type` actions, at most 200 characters in one: they are pressed key by key remotely, as a keyboard does, and some fields refuse text that is pasted. A bash-screen before the `type` action answers `unknown input: type`; from then on send them as `text`, which that version pastes, with leading dashes as `minus` key presses because its paste fails on text that starts with `-`. The actions before the first `type` of the failed batch are already done.
- The tunnel's process id is kept in `localStorage`, and checked with `kill -0` on start: a reload of the mod must not lose a running tunnel, nor show one that has died.
- Each batch is one SSH round trip, around half a second, and the picture follows about a second later: fine for helping out, too slow for working in; that is what the `VNC` button is for. Text composed with an input method does not arrive; only plain key presses do.
- `exec`, and so the screenshot, also runs during `herdr-app check`: return from `init` early when `checking()`.
- It assumes `bash-screen` is on `PATH` and a default host is configured (`bash-screen init <host>`).

## Done when

- `herdr-app check` passes for both mods.
- With a session running, the pane shows the remote screen within a few seconds and the header shows its host, session and size.
- An action by the agent (`bash-screen key ctrl+l` in a terminal) appears as a new row of the log within about two seconds, with the agent's name; so does a press on the picture, named `you`.
- An agent that runs `bash-screen task checking the pane` appears among the agent rows with that task, and the header counts it.
- While an agent runs a `do` of several steps, its row turns `accent`, says `do` with the seconds so far, and follows its steps as they are logged.
- With the network to the host cut for a moment, the log's first row says why the screenshot failed, and the header says `not connected` only once two have failed.
- A `bash-screen` command in a terminal of the app opens this pane beside it, a second command opens nothing, and after a command with `--session <other>` the pane shows that session.
- Opening a new tab in the remote browser shows up in the pane within about three seconds, with no blank frame.
- A press on a remote link opens it; the header says `click x,y`.
- Typing `hello` and Enter with the pane focused types into the remote field.
- With a static remote screen, `mods/bash-screen-frame/*.png` stop changing.
- Closing the pane removes its four files.
- Before `Take over`, a press on the picture changes nothing on the remote screen and adds no row named `you` to the log.
- `Take over` turns the header to its taken-over form and presses act; `VNC` shows a notification, a VNC client connects to the port; `Hand back` restores the header, presses stop acting, and the `ssh` process is gone.

# Working on bash-screen

The repository is public (`TolemyW/bash-screen`, Apache-2.0). Everything that is
committed, tagged, released or filed as an issue can be read by anyone, and all of
it is written in English. Layout and test commands are in
[CONTRIBUTING.md](CONTRIBUTING.md); this file holds the rules for maintaining it.

## What must not reach the repository

- A work email address, an employer's name, internal host names or addresses,
  paths under a home directory.
- Names of apps or services that were only used on a private machine, and
  screenshots that show internal pages.
- Notes about how the work went ("phase 0 showed", "planned", "for now"). Code
  comments and docs describe what is there now.
- AI attribution of any kind, in commits, issues, release notes or comments.

Before every push, read the outgoing diff and commit messages for these. They
cannot be taken back afterwards without rewriting history (see below).

Private notes, drafts, downloaded sources and scratch scripts go in `temp/`,
which is ignored. Delete one-off scripts and backups when the work is done.
`temp/` also holds files of other tasks: delete only what you put there, and ask
about the rest.

## Commits

- **Identity.** Commits carry the GitHub noreply address, set in this checkout
  only: `git config user.email` must print
  `14036534+TolemyW@users.noreply.github.com`. The global config has another
  address, so check this in a new clone or worktree before the first commit.
- **Message.** One sentence that says what changes for the person using the
  tool, starting with a verb, no prefix, no full stop: `Add the wait and do
  commands`, `Map clicks correctly in the Herdr app's preview pane`. Add a
  short body in plain sentences when the subject does not say enough.
- **Scope.** One topic per commit. Other sessions may be editing the same
  checkout: stage only the files or hunks of your own change, never
  `git add -A`, and leave their changes in the working tree.
- **When.** Commit and push only when asked. History on `main` is linear;
  a normal push is all that is ever needed outside a rewrite.

## Before pushing

```sh
cargo fmt --check
cargo test --release
cargo clippy -- -D warnings      # CI does not run it; keep it clean anyway
python3 -m py_compile remote/bs_remote.py
```

CI also checks the shell scripts with `sh -n` / `bash -n`, sets up the remote
side on five Debian and Ubuntu images, and runs `tests/local-e2e.sh`. That last
script cannot run on macOS, so new checks in it are first proven by CI: watch
the run after pushing and say so when reporting.

A change to a command is not finished until these agree with it:

- the help text in `src/main.rs`,
- `README.md` (the short command list),
- `docs/reference.md` (the details),
- `skills/bash-screen/SKILL.md` (what an agent is told; it is built into the
  binary, so rebuild after editing it).

`input` is hidden from `--help` on purpose and documented only in
`docs/reference.md`; it is for viewers such as the Herdr app mod.

## Trying a change on a real host

- Use a scratch session (`--session <name>`) and remove it afterwards with
  `bash-screen stop --forget --session <name>`. The session `main` is used by
  other agent sessions; do not restart it or drive it for tests.
- Stop test apps through the session or by a recorded PID, never by a name
  pattern: the host also runs the owner's own apps.
- Installing a new build on the host (`bash-screen init <host>`) changes what
  those other sessions see. Do it unasked only when the output format and the
  refs are unchanged; otherwise ask first.

## Releasing

A release is made only when asked, from a clean tree with CI green on `main`.

1. Set the same version in `Cargo.toml` (twice: the package and the workspace),
   `herdr-plugin.toml` and `VERSION` in `remote/bs_remote.py`; build once so
   `Cargo.lock` follows.
2. Commit as `Version X.Y.Z`, with a body that says what the version brings.
   Push and wait for CI.
3. `git tag vX.Y.Z && git push origin vX.Y.Z`. The Release workflow refuses a
   tag that differs from the version files, builds the four binaries and the
   Rust helper for Linux on two processors, and publishes them with
   `SHA256SUMS`. Check that the release has seven files.
4. Update this machine: build, `rm bin/bash-screen` then copy the new binary
   (copying over the old one breaks it on macOS), `bash-screen skill --install`,
   and `bash-screen init <host>` under the rule above. Agent sessions read the
   skill at start, so they need a restart to see a new one.

Commits that change no behaviour (comments, tidying) do not need a release.

## Issues

Issues are for findings and plans that outlast a session. They are public.

- Draft in `temp/issue-<topic>.md`, read the draft against the list at the top
  of this file, then file it with `gh issue create --title ... --body-file ...`.
- Findings from one stretch of use go into one tracking issue rather than many
  small ones. Open with one sentence on where they come from, then group them
  under headings by how much they hurt.
- Each finding is a checkbox: the problem in one bold sentence, what actually
  happened (with the command), then `Wanted:` and the behaviour asked for.
  Describe apps by kind ("an Electron app", "a web UI with long forms"), not
  by name.
- End with a suggested order and the reason for each step.
- Tick a box when a released version contains the fix, and close the issue
  when all are ticked or the rest is moved elsewhere.

## Rewriting published history

Only on an explicit decision of the owner, each time.

1. Back up first: `git bundle create temp/pre-rewrite-<YYMMDD>.bundle --all`.
2. Rewrite with `git filter-branch` (`--env-filter` for author and committer,
   `--tree-filter` or `--msg-filter` for content), with `--tag-name-filter cat`
   so the tags follow.
3. Check that nothing else moved: `git diff <old-head> <new-head>` is empty
   apart from the intended lines, and every tag points at its rewritten commit.
4. `gh workflow disable Release`, force-push `main` and the tags, then
   `gh workflow enable Release`. Without this every re-pushed tag builds and
   publishes again.
5. Delete `refs/original/*`, confirm CI on the new head, and delete the bundle
   once the owner has seen the result: it still contains what was removed.

A force push does not remove the old commits from GitHub: they stay readable by
hash, and old Actions runs keep showing those hashes. The two ways to remove
them are a request to GitHub Support, or deleting and recreating the
repository. The second loses stars, forks and watchers, and resets the dates of
releases and issues. In that case:

1. Save every release (binaries, `SHA256SUMS`, notes) and every issue under
   `temp/`, and verify the checksums of what was downloaded.
2. Delete the repository, create it again under the same name, and restore its
   description and topics (`herdr-plugin`, `herdr-mod`).
3. Disable the Release workflow, push `main` and the tags, and recreate each
   release from the saved binaries, not from a new build, so the checksums
   people already have stay valid. Enable the workflow again.
4. Recreate the issues, check that an old hash now answers "No commit found",
   and delete the saved copies.

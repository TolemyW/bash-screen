#!/usr/bin/env bash
# End-to-end check of the CLI against this machine as the host ("local"):
# install, two separate sessions, JSON output, stop. Needs a Debian or Ubuntu
# machine with the packages docs/reference.md lists.
# Usage: tests/local-e2e.sh <path to the bash-screen binary>
set -euo pipefail

bs="$(cd "$(dirname "$1")" && pwd)/$(basename "$1")"
work="$(mktemp -d)"
export BASH_SCREEN_CONFIG="$work/config.toml"
export BASH_SCREEN_NO_PREVIEW=1
dir="$HOME/bash-screen-e2e"
rm -rf "$dir"

cleanup() {
  "$bs" stop >/dev/null 2>&1 || true
  "$bs" --session second stop >/dev/null 2>&1 || true
  rm -rf "$work"
}
trap cleanup EXIT

echo "== init"
"$bs" init local --remote-dir "~/bash-screen-e2e"

echo "== a second session on the same host"
"$bs" --session second start
"$bs" sessions | tee "$work/sessions.txt"
grep -q '^main  running' "$work/sessions.txt"
grep -q '^second  running' "$work/sessions.txt"
first="$("$bs" --json status | python3 -c 'import json,sys; print(json.load(sys.stdin)["display"])')"
second="$("$bs" --json --session second status | python3 -c 'import json,sys; print(json.load(sys.stdin)["display"])')"
echo "displays: $first $second"
[ "$first" != "$second" ]

echo "== screenshot of each"
"$bs" look --scale 0.25 -o "$work/one.png"
BASH_SCREEN_SESSION=second "$bs" look --scale 0.25 -o "$work/two.png"
test -s "$work/one.png" && test -s "$work/two.png"

echo "== screenshots of one session taken at the same time"
# Straight to the remote helper, without SSH in between, so that the
# requests really overlap.
for worker in 1 2 3 4 5 6 7 8 9 10; do
  for i in 1 2 3 4 5 6 7 8 9 10; do
    echo '{"cmd":"look","scale":0.25}' | python3 "$dir/bs_remote.py"
    echo
  done >"$work/same-$worker.json" &
done
wait
if grep -h '"ok": *false' "$work"/same-*.json >&2; then
  echo "screenshots taken at the same time must not fail" >&2
  exit 1
fi
[ "$(cat "$work"/same-*.json | grep -c '"ok": *true')" = 100 ]
if ls "$dir"/run/shot-* >/dev/null 2>&1; then
  echo "a screenshot file was left behind" >&2
  exit 1
fi

echo "== viewers that ask at the same time each get their picture"
for viewer in 1 2 3 4 5 6; do
  "$bs" --json look --viewer --scale 0.25 -o "$work/viewer-$viewer.png" >"$work/viewer-$viewer.json" &
done
wait
for viewer in 1 2 3 4 5 6; do
  grep -q '"ok":true' "$work/viewer-$viewer.json"
  test -s "$work/viewer-$viewer.png"
done

echo "== a person's typing is pressed key by key, and a paste may start with a dash"
"$bs" input '[{"kind":"type","text":"-a b+"},{"kind":"text","text":"-pasted"}]' | tee "$work/input.txt"
grep -q '^done: 2' "$work/input.txt"
"$bs" --json look --viewer --scale 0.25 -o "$work/typed.png" >"$work/typed.json"
grep -q 'you: type \\"-a b+\\"' "$work/typed.json"
grep -q 'you: paste \\"-pasted\\"' "$work/typed.json"
long="$(printf 'x%.0s' $(seq 201))"
if "$bs" input "[{\"kind\":\"type\",\"text\":\"$long\"}]" 2>"$work/long.err"; then
  echo "more typed text than one action takes must be refused" >&2
  exit 1
fi
grep -q 'up to 200 characters' "$work/long.err"

echo "== waiting, alone and as steps of a batch"
"$bs" wait --timeout 10
"$bs" --json do wait then wait --stable --timeout 10 | tee "$work/do.json"
grep -q '"steps":2' "$work/do.json"
if "$bs" wait --text "no such text" --timeout 1 2>"$work/wait.err"; then
  echo "a wait for text that never appears must fail" >&2
  exit 1
fi
grep -q 'waited 1 s' "$work/wait.err"
if "$bs" do wait then launch -- true 2>"$work/do.err"; then
  echo "launch must not be accepted as a step" >&2
  exit 1
fi
grep -q 'step 2' "$work/do.err"

echo "== names and text need a window, and say so"
if "$bs" click --name "no such button" 2>"$work/name.err"; then
  echo "a click on a name must fail on an empty screen" >&2
  exit 1
fi
grep -q 'no such button' "$work/name.err"
if "$bs" text 2>"$work/text.err"; then
  echo "text must fail on an empty screen" >&2
  exit 1
fi
grep -q 'no window' "$work/text.err"
if "$bs" click e1 2>"$work/ref.err"; then
  echo "a ref must fail before any observation of a window" >&2
  exit 1
fi

echo "== stopping one leaves the other"
"$bs" --session second stop
"$bs" sessions | tee "$work/sessions.txt"
grep -q '^main  running' "$work/sessions.txt"
grep -q '^second  stopped' "$work/sessions.txt"
"$bs" stop
echo "local host works"

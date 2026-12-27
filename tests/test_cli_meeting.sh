#!/bin/bash
# bin/amd-npu's meeting-guard wiring, in a sandbox: temp HOME, XDG_CONFIG_HOME and XDG_RUNTIME_DIR,
# and stand-ins first in PATH (tests/fakebin: systemctl, notify-send; tests/clibin: curl, flm,
# voxtype, bwrap, sudo, pacman, hyprctl, omarchy-shell). No real unit, port, server or Voxtype is
# touched; the only real things read are /proc/net/tcp, ps and the journal (npu_health, last dictation).
# Run: bash tests/test_cli_meeting.sh
set -u
HERE=$(cd "$(dirname "$0")" && pwd)
ROOT=$(dirname "$HERE")
CLI=$ROOT/bin/amd-npu
T=$(mktemp -d)
trap '[[ -n ${KEEP:-} ]] && echo "kept $T" || rm -rf "$T"' EXIT
export HOME=$T/home XDG_CONFIG_HOME=$T/config XDG_RUNTIME_DIR=$T/run FAKE_LOG=$T/calls.log
export PATH=$HERE/clibin:$HERE/fakebin:/usr/bin
unset FAKE_ACTIVE FAKE_SYSTEMCTL_RC VOXTYPE_REMOTE_ENDPOINT
mkdir -p "$HOME/.local/share/amd-npu" "$XDG_CONFIG_HOME/systemd/user" "$XDG_CONFIG_HOME/voxtype" "$XDG_RUNTIME_DIR"
chmod 700 "$XDG_RUNTIME_DIR"
pass=0 fail=0
ok() { pass=$((pass + 1)); printf '  ok   %s\n' "$1"; }
no() { fail=$((fail + 1)); printf '  FAIL %s\n' "$1"; [[ -n ${2-} ]] && printf '%s\n' "$2" | sed 's/^/       /' | head -20; }
check() { local name=$1; shift; if "$@"; then ok "$name"; else no "$name"; fi; }

install_all() {
  local u
  for u in amd-npu.service amd-npu-proxy.service amd-npu-proxy.socket amd-npu-meeting-guard.path amd-npu-meeting-guard.service; do
    cp "$ROOT/systemd/$u" "$XDG_CONFIG_HOME/systemd/user/$u"
  done
  cp "$ROOT/lib/proxy.py" "$ROOT/lib/dictation-guard.py" "$ROOT/lib/meeting-guard.py" "$HOME/.local/share/amd-npu/"
}
config() {  # config <top-level lines> <meeting lines>
  cat >"$XDG_CONFIG_HOME/voxtype/config.toml" <<TOML
$1
[whisper]
mode = "remote"
remote_endpoint = "http://127.0.0.1:52625"
remote_model = "whisper-v3:turbo"

[output]
pre_recording_command = "python3 $HOME/.local/share/amd-npu/dictation-guard.py"

[meeting]
$2
TOML
}
json() { "$CLI" status --json 2>/dev/null; }
status_text() { "$CLI" status 2>&1 | sed 's/\x1b\[[0-9;]*m//g'; }

echo "syntax"
check "bash -n bin/amd-npu" bash -n "$CLI"

echo "install_stale"
install_all
config "" "enabled = false"
check "fresh copies are not stale" [ "$(json | jq -r .stale)" = false ]
echo "# changed" >>"$HOME/.local/share/amd-npu/meeting-guard.py"
check "an outdated meeting-guard.py is stale" [ "$(json | jq -r .stale)" = true ]
install_all; rm "$XDG_CONFIG_HOME/systemd/user/amd-npu-meeting-guard.path"
check "a missing path unit is stale (upgrade from 0.14)" [ "$(json | jq -r .stale)" = true ]
install_all; echo "# changed" >>"$XDG_CONFIG_HOME/systemd/user/amd-npu-meeting-guard.service"
check "an outdated guard service is stale" [ "$(json | jq -r .stale)" = true ]
install_all

echo "status --json meetingGuard"
check "meetings off: null" [ "$(json | jq -c .meetingGuard)" = null ]
config "" "enabled = true"
export FAKE_ACTIVE="amd-npu-meeting-guard.path=active"
check "meetings on, path unit active: active" [ "$(json | jq -r .meetingGuard)" = active ]
export FAKE_ACTIVE=""
check "meetings on, path unit inactive: off" [ "$(json | jq -r .meetingGuard)" = off ]
config 'state_file = "disabled"' "enabled = true"
check "state_file disabled: blind" [ "$(json | jq -r .meetingGuard)" = blind ]
config 'state_file = "Off"' "enabled = true"
check "state_file Off: blind" [ "$(json | jq -r .meetingGuard)" = blind ]
config 'state_file = false' "enabled = true"
check "state_file = false: blind" [ "$(json | jq -r .meetingGuard)" = blind ]
config 'state_file = "/run/user/x/state"' "enabled = true"
check "state_file path: not blind" [ "$(json | jq -r .meetingGuard)" = off ]
export FAKE_ACTIVE="amd-npu-proxy.service=active amd-npu-proxy.socket=active amd-npu.service=active amd-npu-meeting-guard.path=active"
j=$(json)
check "one is-active call still fills proxy, portHeld and service" [ "$(jq -r '[.proxy, .portHeld, .service] | join(" ")' <<<"$j")" = "active true active" ]
: >"$FAKE_LOG"; json >/dev/null
check "status --json calls is-active once" [ "$(grep -c 'is-active' "$FAKE_LOG")" = 1 ]

echo "status text (0.15.2: meetings aren't supported)"
UNSUP="Voxtype meetings aren't supported with the NPU plugin: any meeting is stopped at its start. Turn them off: set \[meeting\] enabled = false in Voxtype's config (or in its Settings panel)."
config "" "enabled = true"
out=$(status_text); rc=$("$CLI" status >/dev/null 2>&1; echo $?)
check "meetings on: the red 'not supported' line" bash -c 'grep -q "✗ $2" <<<"$1"' _ "$out" "$UNSUP"
check "and status fails" [ "$rc" != 0 ]
check "guard on line, no protection claim" grep -q "Meeting guard on (amd-npu-meeting-guard.path): a Voxtype meeting that would send here is stopped at its start" <<<"$out"
check "no claim that meetings are covered or protected" bash -c '! grep -iqE "guard covers|covers their start|meetings are protected|is never sent|Not covered: a start slower" <<<"$1"' _ "$out"
check "the old 0.15.1 warning is gone" bash -c '! grep -q "Voxtype meeting mode is on" <<<"$1"' _ "$out"
check "no chunk-length advice any more" bash -c '! grep -q "chunk_duration_secs is" <<<"$1"' _ "$out"
config 'state_file = "disabled"' "enabled = true"
check "state_file disabled: the guard may miss a start" grep -q "state_file is disabled, so it writes no meeting_state: the meeting guard may miss a meeting start" <<<"$(status_text)"
config "" $'enabled = true\nchunk_duration_secs = "x[$(touch '"$T"'/pwned)]"'
status_text >/dev/null
check "a hostile chunk value never reaches arithmetic" [ ! -e "$T/pwned" ]
config "" "enabled = false"
out=$(status_text)
check "meetings off: no 'not supported' line" bash -c '! grep -q "aren.t supported" <<<"$1"' _ "$out"
export FAKE_ACTIVE=""
config "" "enabled = true"
out=$(status_text)
check "meetings on and guard not running: red" grep -q "Meeting guard not running (amd-npu-meeting-guard.path inactive), so a meeting would not even be stopped: run 'amd-npu enable'" <<<"$out"
config "" "enabled = false"
check "meetings off and guard not running: a note" grep -q "Meeting guard not running (amd-npu-meeting-guard.path); Voxtype's meetings are off ('amd-npu enable' starts it)" <<<"$(status_text)"
check "enable says meetings aren't supported when they're on" bash -c 'sed -n "/^cmd_enable() {/,/^}/p" "$1" | grep -q "warn \"\$MEETINGS_UNSUPPORTED\""' _ "$CLI"
export FAKE_ACTIVE="amd-npu-meeting-guard.path=active amd-npu-meeting-guard.service=failed"
check "a failed guard run is red" grep -q "The meeting guard failed on its last run" <<<"$(status_text)"
export FAKE_ACTIVE="amd-npu-meeting-guard.path=active"

echo "last action (stamp file)"
config "" "enabled = true"
mkdir -p "$XDG_RUNTIME_DIR/amd-npu-meeting-guard"
S=$XDG_RUNTIME_DIR/amd-npu-meeting-guard/last
now=$(date +%s)
echo "$now stopped other 3f2a-11 $now" >"$S"
check "stopped: shown with the discard command" grep -q "the meeting guard stopped a Voxtype meeting (meetings aren't supported with the NPU plugin). If you haven't yet, delete the leftover: voxtype meeting recover --discard 3f2a-11 ('voxtype meeting recover' lists what's left; never --finish, and don't press Finish on Voxtype's notice: it would send the kept audio)" <<<"$(status_text)"
echo "$now failed none - $now" >"$S"
check "failed: red" grep -q "the meeting guard couldn't stop a Voxtype meeting (meetings aren't supported with the NPU plugin)" <<<"$(status_text)"
echo "$now halted other abc-2 $now" >"$S"
out=$(status_text)
check "halted, Voxtype still stopped: red, with how to start it" grep -q "the meeting guard stopped Voxtype (meetings aren't supported with the NPU plugin, and a meeting started again after its restart). Voxtype stays stopped, dictation too: turn meetings off, then run systemctl --user start voxtype. If you haven't yet, delete the leftovers" <<<"$out"
check "halted: says not to press Finish" grep -q "don't press Finish" <<<"$out"
FAKE_ACTIVE="$FAKE_ACTIVE voxtype.service=active" check "halted, Voxtype started again: only the warning" bash -c 'out=$("$1" status 2>&1); grep -q "meeting guard stopped a Voxtype meeting" <<<"$out" && ! grep -q "Voxtype stays stopped" <<<"$out"' _ "$CLI"
echo "$now halted other abc-2 $now" >"$S"
out=$(FAKE_ACTIVE="$FAKE_ACTIVE voxtype.service=failed" status_text)
check "halted, voxtype.service failed (its last exit was the SIGKILL): the red halted line" grep -q "Voxtype stays stopped, dictation too" <<<"$out"
check "halted: no contradicting green 'dictates on the NPU' line" bash -c '! grep -q "Voxtype dictates on the NPU" <<<"$1"' _ "$out"
check "halted: a note that Voxtype isn't running, pointing below" grep -q "Voxtype isn't running (the meeting guard stopped it; see below)" <<<"$out"
out=$(FAKE_ACTIVE="$FAKE_ACTIVE voxtype.service=inactive" status_text)
check "halted, voxtype.service inactive: also still stopped" grep -q "Voxtype stays stopped, dictation too" <<<"$out"
rm -f "$S"
out=$(FAKE_ACTIVE="$FAKE_ACTIVE voxtype.service=failed" status_text)
check "not halted, Voxtype down: red, with how to start it" grep -q "Voxtype isn't running (voxtype.service failed): systemctl --user start voxtype" <<<"$out"
check "and no green 'dictates on the NPU' line" bash -c '! grep -q "Voxtype dictates on the NPU" <<<"$1"' _ "$out"
out=$(FAKE_ACTIVE="$FAKE_ACTIVE voxtype.service=active" status_text)
check "Voxtype running: dictates on the NPU" grep -q "Voxtype dictates on the NPU" <<<"$out"
mkdir -p "$T/vbin" "$XDG_RUNTIME_DIR/voxtype"; ln -sf /usr/bin/sleep "$T/vbin/voxtype"
"$T/vbin/voxtype" 30 & vpid=$!   # our own stand-in daemon outside systemd (comm "voxtype")
echo "$vpid" >"$XDG_RUNTIME_DIR/voxtype/pid"
out=$(FAKE_ACTIVE="$FAKE_ACTIVE voxtype.service=inactive" status_text)
kill "$vpid"; wait "$vpid" 2>/dev/null; rm -f "$XDG_RUNTIME_DIR/voxtype/pid"
check "a daemon outside systemd (live pid file) counts as running" grep -q "Voxtype dictates on the NPU" <<<"$out"
: >"$FAKE_LOG"; FAKE_ACTIVE="$FAKE_ACTIVE voxtype.service=active" status_text >/dev/null
check "status asks systemd about Voxtype once (batched with the guard units)" [ "$(grep -c 'is-active voxtype.service amd-npu-meeting-guard.path amd-npu-meeting-guard.service' "$FAKE_LOG")" = 1 -a "$(grep -c 'voxtype.service' "$FAKE_LOG")" = 1 ]
check "status --json voxtypeRunning true" [ "$(FAKE_ACTIVE="$FAKE_ACTIVE voxtype.service=active" "$CLI" status --json | jq -r .voxtypeRunning)" = true ]
check "status --json voxtypeRunning false when failed" [ "$(FAKE_ACTIVE="$FAKE_ACTIVE voxtype.service=failed" "$CLI" status --json | jq -r .voxtypeRunning)" = false ]
: >"$FAKE_LOG"; "$CLI" status --json >/dev/null
check "status --json still one is-active call" [ "$(grep -c 'is-active' "$FAKE_LOG")" = 1 ]
echo "$now late none abc-3 $now" >"$S"
out=$(status_text)
check "late: says Voxtype restarted, plus the usual warning" bash -c 'grep -q "couldn.t be left stopped safely, so it restarted" <<<"$1" && grep -q "meeting guard stopped a Voxtype meeting" <<<"$1"' _ "$out"
echo "$now stopped closing abc-4 $now" >"$S"
check "socket-stop kill: says the port was being released" grep -q "meeting guard stopped a Voxtype meeting (port 52625 was being released while it recorded)" <<<"$(status_text)"
echo "$now stopped closing - $now dictation" >"$S"
out=$(status_text)
check "dictation kill: says mid-dictation, no meeting to discard" bash -c 'grep -q "meeting guard stopped Voxtype mid-dictation (port 52625 was being released while it recorded); that recording wasn.t sent" <<<"$1" && ! grep -q "recover --discard" <<<"$1"' _ "$out"
echo "$now halted closing abc-5 $now meeting" >"$S"
out=$(FAKE_ACTIVE="$FAKE_ACTIVE voxtype.service=failed" status_text)
check "mid-meeting release halt: the accurate reason" bash -c 'grep -q "port 52625 was released mid-meeting; the meeting guard stopped Voxtype first and left it stopped so it can.t carry the meeting on" <<<"$1" && ! grep -q "a meeting started again after its restart" <<<"$1"' _ "$out"
echo "$now stopped other abc-6 $now bogus" >"$S"
check "an unknown kind is ignored" bash -c '! grep -q "meeting guard stopped" <<<"$1"' _ "$(status_text)"
echo "$((now - 7200)) stopped other - $now" >"$S"
check "older than an hour: not shown" bash -c '! grep -q "meeting guard stopped" <<<"$1"' _ "$(status_text)"
echo "x[\$(touch $T/pwned2)] stopped other - 1" >"$S"
out=$(status_text)
check "garbage stamp: ignored, nothing run" bash -c '[ ! -e "$1" ] && ! grep -q "meeting guard stopped" <<<"$2"' _ "$T/pwned2" "$out"
echo "$now stopped other \$(id) $now" >"$S"
check "hostile meeting id: ignored" bash -c '! grep -q "meeting guard stopped" <<<"$1"' _ "$(status_text)"
rm "$S"; echo "$now stopped other abc $now" >"$T/real-stamp"; ln -s "$T/real-stamp" "$S"
check "symlinked stamp: ignored" bash -c '! grep -q "meeting guard stopped" <<<"$1"' _ "$(status_text)"
rm -f "$S"

echo "other server / engine with Voxtype down"
sed -i 's|^remote_endpoint = "http://127.0.0.1:52625"|remote_endpoint = "http://192.168.1.9:9000"|' "$XDG_CONFIG_HOME/voxtype/config.toml"
out=$(FAKE_ACTIVE="$FAKE_ACTIVE voxtype.service=failed" status_text)
check "another server, Voxtype down: says so too" bash -c 'grep -q "Voxtype uses another remote server" <<<"$1" && grep -q "Voxtype isn.t running (voxtype.service failed)" <<<"$1"' _ "$out"
config "" "enabled = false"

echo "guard-effective timeout cache"
rm -f "$XDG_RUNTIME_DIR"/amd-npu-guard-effective
: >"$FAKE_LOG"
t0=$(date +%s%N); FAKE_VOX_SLEEP=5 "$CLI" status --json >/dev/null; t1=$(date +%s%N)
check "a hanging voxtype config get is cut at 3 s" [ $(( (t1 - t0) / 1000000 )) -lt 4500 ]
check "and remembered as a timeout" grep -qE '^timeout@[0-9]+ ' "$XDG_RUNTIME_DIR/amd-npu-guard-effective"
: >"$FAKE_LOG"
t0=$(date +%s%N); FAKE_VOX_SLEEP=5 "$CLI" status --json >/dev/null; t1=$(date +%s%N)
check "the next status --json within 60 s doesn't ask again" bash -c '! grep -q "config get" "$1" && [ "$2" -lt 2000 ]' _ "$FAKE_LOG" $(( (t1 - t0) / 1000000 ))
read -r v k <"$XDG_RUNTIME_DIR/amd-npu-guard-effective"; echo "timeout@$(( $(date +%s) - 61 )) $k" >"$XDG_RUNTIME_DIR/amd-npu-guard-effective"
: >"$FAKE_LOG"; "$CLI" status --json >/dev/null
check "after 60 s it asks again" grep -q "config get" "$FAKE_LOG"
check "the timeout is never reported as yes/no" [ "$(FAKE_VOX_SLEEP=0 "$CLI" status --json | jq -r '.guardIgnored')" = false ]

echo "no XDG_RUNTIME_DIR"
check "the stamp paths are empty, so remove never touches /tmp" bash -c 'env -u XDG_RUNTIME_DIR bash -c '"'"'source <(sed "/^case \${1:-help} in/,\$d" "$1"); [[ -z $MEETING_STAMP_DIR && -z $MEETING_STAMP ]]'"'"' _ "$1"' _ "$CLI"
check "remove guards the rm" grep -q '\[\[ -n \$MEETING_STAMP_DIR \]\] && rm -rf "\$MEETING_STAMP_DIR"' "$CLI"

echo "meeting_guard_on (enable)"
: >"$FAKE_LOG"
out=$(bash -c 'source <(sed "/^case \${1:-help} in/,\$d" "$1"); ROOT=$2; meeting_guard_on' _ "$CLI" "$ROOT" 2>&1 | sed 's/\x1b\[[0-9;]*m//g')
calls=$(cat "$FAKE_LOG")
check "enables, restarts the path unit, runs the guard once" bash -c 'grep -qx "systemctl --user enable amd-npu-meeting-guard.path" <<<"$1" && grep -qx "systemctl --user restart amd-npu-meeting-guard.path" <<<"$1" && grep -qx "systemctl --user start amd-npu-meeting-guard.service" <<<"$1"' _ "$calls"
check "in that order" bash -c '[ "$(grep -n "" <<<"$1" | grep -E "enable|restart|start amd" | cut -d: -f1 | tr "\n" " ")" = "1 2 3 " ]' _ "$calls"
check "says plainly what it does" grep -q "Meeting guard on: a Voxtype meeting that would send here is stopped at its start" <<<"$out"
check "and explains it first: meetings aren't supported" grep -q "Voxtype meetings aren't supported with the NPU plugin (amd-npu can't verify who receives meeting" <<<"$out"
check "enable never restarts the socket" bash -c '! grep -nE "restart.*PROXY_SOCKET|restart \"\\\$PROXY_SOCKET" "$1"' _ "$CLI"

echo "disable"
install_all; config "" "enabled = true"
: >"$FAKE_LOG"
"$CLI" disable </dev/null >"$T/disable.out" 2>&1
calls=$(cat "$FAKE_LOG")
check "disable stops and disables both guard units" grep -qx "systemctl --user disable --now amd-npu-meeting-guard.path amd-npu-meeting-guard.service" <<<"$calls"
check "before the socket goes" bash -c '[ "$(grep -n "meeting-guard.path" <<<"$1" | head -1 | cut -d: -f1)" -lt "$(grep -n "amd-npu-proxy.socket" <<<"$1" | head -1 | cut -d: -f1)" ]' _ "$calls"

echo "remove"
install_all; config "" "enabled = true"
mkdir -p "$XDG_RUNTIME_DIR/amd-npu-meeting-guard"; echo "$now stopped other abc $now" >"$XDG_RUNTIME_DIR/amd-npu-meeting-guard/last"
touch "$XDG_CONFIG_HOME/systemd/user/amd-npu-meeting-guard.path.bak.1"
"$CLI" remove </dev/null >"$T/remove.out" 2>&1
check "remove deletes the guard units, backups, script and stamp" bash -c '! ls "$1"/amd-npu-meeting-guard* "$2"/meeting-guard.py "$3" 2>/dev/null | grep -q .' _ \
  "$XDG_CONFIG_HOME/systemd/user" "$HOME/.local/share/amd-npu" "$XDG_RUNTIME_DIR/amd-npu-meeting-guard"
check "remove never ran sudo for real" bash -c '! grep -q "Packages and memlock setting removed" "$1"' _ "$T/remove.out"

echo
echo "$pass passed, $fail failed"
((fail == 0))

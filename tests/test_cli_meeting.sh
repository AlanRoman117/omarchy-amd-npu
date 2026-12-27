#!/bin/bash
# bin/amd-npu's meeting-guard wiring, in a sandbox: temp HOME, XDG_CONFIG_HOME and XDG_RUNTIME_DIR,
# and stand-ins first in PATH (tests/fakebin: systemctl, notify-send; tests/clibin: curl, flm,
# voxtype, bwrap, sudo, pacman, hyprctl, omarchy-shell, omarchy-notification-send). No real unit, port, server or Voxtype is
# touched; the only real things read are /proc/net/tcp, ps and the journal (npu_health, last dictation).
# Run: bash tests/test_cli_meeting.sh
set -u
HERE=$(cd "$(dirname "$0")" && pwd)
ROOT=$(dirname "$HERE")
CLI=$ROOT/bin/amd-npu
T=$(mktemp -d)
# The stand-in daemons fakebin/systemctl starts are our own processes; stopped here by PID.
kill_stubs() { local p; [[ -f $T/run/fake-systemd/stubs ]] && while read -r p; do kill "$p" 2>/dev/null; done <"$T/run/fake-systemd/stubs"; return 0; }
trap 'kill_stubs; [[ -n ${KEEP:-} ]] && echo "kept $T" || rm -rf "$T"' EXIT
export HOME=$T/home XDG_CONFIG_HOME=$T/config XDG_RUNTIME_DIR=$T/run FAKE_LOG=$T/calls.log
export PATH=$HERE/clibin:$HERE/fakebin:/usr/bin
unset FAKE_ACTIVE FAKE_SYSTEMCTL_RC VOXTYPE_REMOTE_ENDPOINT FAKE_VOX_RESTART
mkdir -p "$HOME/.local/share/amd-npu" "$XDG_CONFIG_HOME/systemd/user" "$XDG_CONFIG_HOME/voxtype" "$XDG_RUNTIME_DIR" "$T/stubbin"
chmod 700 "$XDG_RUNTIME_DIR"
ln -s /usr/bin/sleep "$T/stubbin/voxtype"  # what a Voxtype restart starts (fakebin/systemctl)
export FAKE_VOX_STUB=$T/stubbin/voxtype
unset FAKE_VOX_MEETING_ENABLED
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
UNSUP="Voxtype meetings aren't supported with the NPU plugin: any meeting is stopped at its start. Turn them off: set \[meeting\] enabled = false in Voxtype's config (or in its Settings panel, or run 'amd-npu enable')."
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
check "meetings off: Voxtype refuses meetings itself" grep -q "Voxtype's meetings are off: Voxtype itself refuses any meeting start" <<<"$out"
export FAKE_ACTIVE=""
config "" "enabled = true"
out=$(status_text)
check "meetings on and guard not running: red" grep -q "Meeting guard not running (amd-npu-meeting-guard.path inactive), so a meeting would not even be stopped: run 'amd-npu enable'" <<<"$out"
config "" "enabled = false"
check "meetings off and guard not running: a note" grep -q "Meeting guard not running (amd-npu-meeting-guard.path); Voxtype's meetings are off ('amd-npu enable' starts it)" <<<"$(status_text)"
check "enable says meetings aren't supported when they're still on" bash -c 'sed -n "/^cmd_enable() {/,/^}/p" "$1" | grep -q "warn \"\$MEETINGS_UNSUPPORTED\""' _ "$CLI"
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
check "the stamp paths are empty, so remove never touches /tmp" bash -c 'env -u XDG_RUNTIME_DIR bash -c '"'"'source <(sed "/^case \${1:-help} in/,\$d" "$1"); set +e; [[ -z $MEETING_STAMP_DIR && -z $MEETING_STAMP ]]'"'"' _ "$1"' _ "$CLI"
check "remove guards the rm" grep -q '\[\[ -n \$MEETING_STAMP_DIR \]\] && rm -rf "\$MEETING_STAMP_DIR"' "$CLI"

echo "A1: Voxtype's own meeting switch"
# Runs one bin/amd-npu function with the sandbox's stand-ins; stdin answers the prompts.
fn() { local f=$1; shift; ( set -o pipefail; bash -c 'source <(sed "/^case \${1:-help} in/,\$d" "$1"); set +e; ROOT=$2; shift 2; "$@"' _ "$CLI" "$ROOT" "$f" "$@" 2>&1 | sed 's/\x1b\[[0-9;]*m//g' ); }
VC=$XDG_CONFIG_HOME/voxtype/config.toml
mget() { python3 -I -c 'import sys, tomllib; m = tomllib.load(open(sys.argv[1], "rb")).get("meeting", {}); print(m.get(sys.argv[2], "unset"))' "$VC" "$1"; }
local_config() {  # Voxtype on its CPU model, not yet pointed here; $1 = [meeting] lines
  cat >"$VC" <<TOML
[whisper]
mode = "local"
model = "base.en"

[meeting]
$1
TOML
}
reset_state() { rm -rf "$XDG_CONFIG_HOME/amd-npu"; mkdir -p "$XDG_CONFIG_HOME/amd-npu"; }

reset_state; local_config "enabled = true"
rm -f "$XDG_CONFIG_HOME"/systemd/user/amd-npu* "$HOME"/.local/share/amd-npu/*.py  # a first install
out=$(fn enable_plan)
check "plan, meetings on: the [meeting] change is listed before anything changes" grep -q "\[meeting\]: enabled = false, offer_enable = false" <<<"$out"
check "  and the meeting guard's effect" grep -q "the guard kills Voxtype at once, before its first chunk is" <<<"$out"
check "  and the socket stop hook" grep -q "hook stops Voxtype first if it is mid-dictation" <<<"$out"
check "  and what 'no' means" grep -q "If you answer no: nothing is changed." <<<"$out"
check "  and the plan changed nothing" bash -c '[ "$(sed -n "/^\[meeting\]/,\$p" "$1" | grep -c "enabled = true")" = 1 ] && ! [ -e "$2" ] && ! ls "$3"/amd-npu* >/dev/null 2>&1' _ "$VC" "$XDG_CONFIG_HOME/amd-npu/voxtype/original-meeting.json" "$XDG_CONFIG_HOME/systemd/user"
install_all
: >"$FAKE_LOG"
out=$(fn enable_voxtype)
check "apply (after yes), meetings on: meetings off and the offer off" [ "$(mget enabled) $(mget offer_enable)" = "False False" ]
check "and Voxtype points at the NPU" grep -q 'remote_endpoint = "http://127.0.0.1:52625"' "$VC"
check "Voxtype restarted after the change" grep -q "systemctl --user restart voxtype.service" "$FAKE_LOG"
check "originals saved" [ "$(jq -c . "$XDG_CONFIG_HOME/amd-npu/voxtype/original-meeting.json")" = '{"enabled":true,"offer_enable":null}' ]

reset_state; local_config "enabled = true"
out=$(fn enable_decline; echo "rc=$?")
check "no, meetings on, not on the NPU: nothing changed, rc 1" bash -c 'grep -q "Nothing changed" <<<"$1" && grep -q "rc=1" <<<"$1" && grep -q "mode = \"local\"" "$2" && ! grep -q 52625 "$2"' _ "$out" "$VC"
check "and meetings are left on" [ "$(mget enabled)" = True ]

reset_state; config "" "enabled = true"; : >"$FAKE_LOG"
out=$(fn enable_voxtype)
check "apply, already on the NPU (upgrade), meetings on: meetings off" [ "$(mget enabled) $(mget offer_enable)" = "False False" ]
check "and Voxtype restarted" grep -q "systemctl --user restart voxtype.service" "$FAKE_LOG"
reset_state; config "" "enabled = true"
check "plan, on the NPU with meetings on: says no moves Voxtype to its CPU model" grep -q "If you answer no: Voxtype is moved to its CPU model" <<<"$(fn enable_plan)"
out=$(fn enable_decline)
check "no, already on the NPU: Voxtype goes to its CPU model (gate M1)" bash -c 'grep -q "Voxtype moved to its CPU model while its meetings are on" <<<"$1" && grep -q "^mode = \"local\"" "$2"' _ "$out" "$VC"
check "meetings left on, as answered" [ "$(mget enabled)" = True ]
out=$(status_text)
check "status says why it's on the CPU model" grep -q "It stays on its CPU model while Voxtype's meetings are on" <<<"$out"

reset_state; config "" "enabled = false"
check "plan, meetings off but offered: lists the offer change" grep -q "offer_enable = false" <<<"$(fn enable_plan)"
fn enable_voxtype >/dev/null
check "apply: the offer off" [ "$(mget offer_enable)" = False ]
install_all
out=$(fn enable_plan)
check "and nothing left to change: no question at all" bash -c 'grep -q "Nothing to change" <<<"$1" && ! grep -q "If you answer no" <<<"$1"' _ "$out"

echo "A1: the automatic ways back to the NPU"
reset_state; local_config "enabled = true"; mkdir -p "$XDG_CONFIG_HOME/amd-npu/voxtype"; touch "$XDG_CONFIG_HOME/amd-npu/voxtype/exclusive"; : >"$FAKE_LOG"
out=$(fn voxtype_exclusive_off)
check "unload/resume (exclusive off) with meetings on: turned off and said so" bash -c 'grep -q "Voxtype meetings were on: turned off" <<<"$1" && [ "$2" = False ]' _ "$out" "$(mget enabled)"
check "then pointed at the NPU and restarted" bash -c 'grep -q 52625 "$1" && grep -q "restart voxtype.service" "$2"' _ "$VC" "$FAKE_LOG"
reset_state; local_config "enabled = true"
out=$(fn voxtype_use remote)
check "voxtype_use remote never leaves meetings on" [ "$(mget enabled)" = False ]
reset_state; local_config "enabled = true"
out=$(fn voxtype_use local)
check "voxtype_use local leaves meetings alone" [ "$(mget enabled)" = True ]

echo "M2: the editor never writes a config it can't verify"
shape_config() {  # $1 = how [meeting] is written (top-level keys first, as TOML requires); CPU model
  case $1 in
    meeting.*|"meeting = "*) printf '%s\n\n[whisper]\nmode = "local"\nmodel = "base.en"\n' "$1" >"$VC" ;;
    *) printf '[whisper]\nmode = "local"\nmodel = "base.en"\n\n%s\n' "$1" >"$VC" ;;
  esac
}
for shape in 'meeting.enabled = true' 'meeting = { enabled = true }' $'["meeting"]\nenabled = true'; do
  reset_state; shape_config "$shape"; before=$(sha256sum <"$VC")
  out=$(fn voxtype_meetings_off; echo "rc=$?")
  check "dotted/inline/quoted [meeting] ($(head -c 22 <<<"$shape" | tr '\n' ' ')): nothing written, rc 2" bash -c '[ "$(sha256sum <"$1")" = "$2" ] && grep -q "rc=2" <<<"$3" && grep -q "can.t be edited safely" <<<"$3"' _ "$VC" "$before" "$out"
  check "  and still valid TOML" python3 -I -c 'import sys, tomllib; tomllib.load(open(sys.argv[1], "rb"))' "$VC"
  out=$(fn voxtype_use remote; echo "rc=$?")
  check "  voxtype_use remote refuses and stays local" bash -c 'grep -q "rc=1" <<<"$1" && grep -q "stays on its CPU model" <<<"$1" && grep -q "^mode = \"local\"" "$2" && ! grep -q 52625 "$2"' _ "$out" "$VC"
done
for shape in "" "[meeting]" $'[meeting]\nenabled = true' $'[meeting.detect]\nauto = true' $'[meeting]\nenabled = true\n\n[meeting.detect]\nauto = true'; do
  reset_state; shape_config "$shape"
  out=$(fn voxtype_meetings_off; echo "rc=$?")
  check "standard shape ($(tr '\n' ' ' <<<"${shape:-none}")): turned off" bash -c 'grep -q "rc=0" <<<"$1" && python3 -I -c "import sys, tomllib; m = tomllib.load(open(sys.argv[1], \"rb\"))[\"meeting\"]; assert m[\"enabled\"] is False and m[\"offer_enable\"] is False" "$2"' _ "$out" "$VC"
done
reset_state; shape_config 'meeting = { enabled = true }'
out=$(fn enable_voxtype)
check "enable, inline [meeting], yes: not pointed at the NPU, says why" bash -c 'grep -q "couldn.t be edited safely to turn its meetings off" <<<"$1" && ! grep -q 52625 "$2"' _ "$out" "$VC"
reset_state; printf 'meeting = { enabled = true }\n\n[whisper]\nmode = "remote"\nremote_endpoint = "http://127.0.0.1:52625"\n' >"$VC"
out=$(fn enable_voxtype)
check "enable, on the NPU with an inline [meeting], yes: goes to its CPU model" bash -c 'grep -q "couldn.t be edited safely" <<<"$1" && grep -q "^mode = \"local\"" "$2"' _ "$out" "$VC"
check "other edits are verified too (a whisper edit on a sane file still works)" bash -c 'grep -q "^mode = \"local\"" "$1"' _ "$VC"
reset_state; local_config "enabled = true"; : >"$FAKE_LOG"
fn voxtype_use remote >/dev/null
check "L1: the automatic switch-off is also a desktop notification" grep -q "omarchy-notification-send Voxtype meetings turned off" "$FAKE_LOG"

echo "A1: disable puts the originals back"
reset_state; local_config $'enabled = true\noffer_enable = true'; fn enable_voxtype >/dev/null
check "(set up: both off)" [ "$(mget enabled) $(mget offer_enable)" = "False False" ]
: >"$FAKE_LOG"
out=$(fn voxtype_meetings_restore)
check "still ours: both put back" [ "$(mget enabled) $(mget offer_enable)" = "True True" ]
check "saved file removed" [ ! -e "$XDG_CONFIG_HOME/amd-npu/voxtype/original-meeting.json" ]
reset_state; local_config "enabled = true"; fn enable_voxtype >/dev/null
check "(set up: offer_enable was unset)" [ "$(mget offer_enable)" = False ]
out=$(fn voxtype_meetings_restore)
check "an unset original is removed again" [ "$(mget offer_enable)" = unset ]
reset_state; local_config "enabled = true"; fn enable_voxtype >/dev/null
sed -i 's/^enabled = false/enabled = true/' "$VC"   # the user turned meetings back on by hand
out=$(fn voxtype_meetings_restore)
check "changed by the user: left alone and said so" bash -c 'grep -q "\[meeting\] enabled=true: left as you set it" <<<"$1" && [ "$2" = True ]' _ "$out" "$(mget enabled)"
check "disable restores meetings (and restarts Voxtype once, below)" bash -c 'sed -n "/^cmd_disable() {/,/^}/p" "$1" | grep -q "voxtype_meetings_restore"' _ "$CLI"

echo "Blockers A and B: one Voxtype restart per command"
restarts() { grep -c "systemctl --user restart voxtype.service" "$FAKE_LOG"; }
check "only one place restarts Voxtype (voxtype_restart_flush)" [ "$(grep -c 'systemctl --user restart voxtype.service' "$CLI")" = 1 ]
reset_state; local_config "enabled = true"; : >"$FAKE_LOG"
fn enable_voxtype >/dev/null
check "enable_voxtype, fresh, meetings on: engine, meetings, [whisper] and guard edits, one restart" [ "$(restarts)" = 1 ]
check "  start limit cleared first" bash -c 'r=$(grep -n "reset-failed voxtype.service" "$1" | head -1 | cut -d: -f1); x=$(grep -n "restart voxtype.service" "$1" | head -1 | cut -d: -f1); [ -n "$r" ] && [ "$r" -lt "$x" ]' _ "$FAKE_LOG"
reset_state; config "" "enabled = true"; : >"$FAKE_LOG"
fn enable_voxtype >/dev/null
check "enable_voxtype, on the NPU, meetings on: one restart" [ "$(restarts)" = 1 ]
reset_state; config "" "enabled = true"; : >"$FAKE_LOG"
fn enable_decline >/dev/null
check "no, on the NPU with meetings on: one restart (to its CPU model)" [ "$(restarts)" = 1 ]
reset_state; config "" "enabled = false"; mget offer_enable >/dev/null
VOX_SECTION=meeting fn voxtype_cfg set offer_enable:=false >/dev/null; : >"$FAKE_LOG"
fn enable_voxtype </dev/null >/dev/null
check "enable_voxtype with nothing to change: no restart" [ "$(restarts)" = 0 ]
reset_state; config "" "enabled = false"; : >"$FAKE_LOG"
fn voxtype_exclusive_on >/dev/null
check "release / load --exclusive (to the CPU model): one restart" [ "$(restarts)" = 1 ]
: >"$FAKE_LOG"; fn voxtype_exclusive_off >/dev/null
check "resume / unload (back to the NPU): one restart" [ "$(restarts)" = 1 ]
for c in cmd_release cmd_resume cmd_load cmd_unload cmd_disable; do
  check "$c flushes the restart before refreshing the card" bash -c 'sed -n "/^$2() {/,/^}/p" "$1" | grep -q "voxtype_restart_flush"' _ "$CLI" "$c"
done
install_all; config "" "enabled = false"; fn enable_voxtype >/dev/null; : >"$FAKE_LOG"
"$CLI" disable </dev/null >"$T/disable2.out" 2>&1
check "disable: one Voxtype restart for the guard, [whisper] and meetings edits" [ "$(restarts)" = 1 ]
check "disable: the socket goes before Voxtype is restarted (its stop hook sees the old daemon)" bash -c 's=$(grep -n "disable --now amd-npu-proxy.socket" "$1" | cut -d: -f1); r=$(grep -n "restart voxtype.service" "$1" | cut -d: -f1); [ -n "$s" ] && [ -n "$r" ] && [ "$s" -lt "$r" ]' _ "$FAKE_LOG"
check "disable: the meeting guard goes only after the restart (gate D1)" bash -c 'r=$(grep -n "restart voxtype.service" "$1" | cut -d: -f1); m=$(grep -n "disable --now amd-npu-meeting-guard.path" "$1" | cut -d: -f1); [ -n "$m" ] && [ -n "$r" ] && [ "$r" -lt "$m" ]' _ "$FAKE_LOG"
reset_state; config "" "enabled = false"; : >"$FAKE_LOG"
out=$(FAKE_VOX_RESTART=failed fn voxtype_use local)
check "a restart that doesn't come up (start limit) is red, with the fix" bash -c 'grep -q "Voxtype.s restart couldn.t be verified: voxtype.service is failed" <<<"$1" && grep -q "systemctl --user reset-failed voxtype.service && systemctl --user start voxtype" <<<"$1"' _ "$out"
reset_state; config "" "enabled = false"

echo "0.15.3: enable defers while a Voxtype meeting runs (HANCORE on 02f4352)"
VD=$XDG_RUNTIME_DIR/voxtype; mkdir -p "$VD" "$T/vbin"; ln -sf /usr/bin/sleep "$T/vbin/voxtype"
start_daemon() { "$T/vbin/voxtype" 60 & DPID=$!; echo "$DPID" >"$VD/pid"; }  # our own stand-in daemon
stop_daemon() { kill "$DPID" 2>/dev/null; wait "$DPID" 2>/dev/null; rm -f "$VD/pid"; kill_stubs; rm -f "$XDG_RUNTIME_DIR"/fake-systemd/voxtype.*; }
clear_vd() { rm -rf "$VD/meeting_state" "$VD/meeting_start" "$VD/meeting-spool"; }
mip() { fn meeting_in_progress >/dev/null; echo $?; }
config "" "enabled = true"; start_daemon
clear_vd; check "no meeting files: no meeting" [ "$(mip)" = 1 ]
for w in recording paused finalizing; do
  clear_vd; printf '%s\nabc' "$w" >"$VD/meeting_state"
  check "meeting_state $w: a meeting" [ "$(mip)" = 0 ]
done
clear_vd; echo idle >"$VD/meeting_state"; check "meeting_state idle: none" [ "$(mip)" = 1 ]
clear_vd; printf '\xff\xfe' >"$VD/meeting_state"; check "unreadable meeting_state: treated as a meeting" [ "$(mip)" = 0 ]
clear_vd; : >"$VD/meeting_start"; check "start trigger: a meeting starting" [ "$(mip)" = 0 ]
clear_vd; mkdir -p "$VD/meeting-spool"; : >"$VD/meeting-spool/mic.f32"; check "spooled meeting audio: a meeting" [ "$(mip)" = 0 ]
clear_vd; config 'state_file = "disabled"' "enabled = true"; check "state_file disabled, meetings on: can't tell, so a meeting" [ "$(mip)" = 0 ]
config 'state_file = "disabled"' "enabled = false"; check "state_file disabled, meetings off: none" [ "$(mip)" = 1 ]
config "" "enabled = true"; stop_daemon
clear_vd; echo recording >"$VD/meeting_state"; check "a stale meeting_state with no daemon: none" [ "$(mip)" = 1 ]

# A 0.15.1-style install (older guard copy), a live meeting: enable must change nothing at all.
install_all; echo "# 0.15.1 guard" >>"$HOME/.local/share/amd-npu/meeting-guard.py"
config "" "enabled = true"; start_daemon; clear_vd; printf 'recording\nabc' >"$VD/meeting_state"
before=$( (cd "$XDG_CONFIG_HOME" && find systemd -type f -exec sha256sum {} +; sha256sum voxtype/config.toml "$HOME"/.local/share/amd-npu/*.py) | sort)
: >"$FAKE_LOG"
out=$("$CLI" enable </dev/null 2>&1); rc=$?; out=$(sed 's/\x1b\[[0-9;]*m//g' <<<"$out")
after=$( (cd "$XDG_CONFIG_HOME" && find systemd -type f -exec sha256sum {} +; sha256sum voxtype/config.toml "$HOME"/.local/share/amd-npu/*.py) | sort)
check "meeting active: enable exits 3" [ "$rc" = 3 ]
check "  and says why and what to do" bash -c 'grep -q "A Voxtype meeting may be in progress (Voxtype.s meeting state is \"recording\"), so .amd-npu enable. changed nothing" <<<"$1" && grep -q "once the meeting has ended" <<<"$1"' _ "$out"
check "  no unit, script or Voxtype config changed" [ "$before" = "$after" ]
check "  no daemon-reload, no unit started or restarted, no Voxtype restart, no guard run" bash -c '! grep -qE "daemon-reload|restart|start|enable|kill" "$1"' _ "$FAKE_LOG"
check "  so the update stays pending (install_stale)" [ "$(json | jq -r .stale)" = true ]
check "  nothing to install from the plan either: the check comes first in enable" bash -c 'f=$(sed -n "/^cmd_enable() {/,/^}/p" "$1"); d=$(grep -n "enable_defer_if_meeting" <<<"$f" | head -1 | cut -d: -f1); c=$(grep -n "cmd_check" <<<"$f" | head -1 | cut -d: -f1); [ "$d" -lt "$c" ]' _ "$CLI"
stop_daemon; clear_vd; install_all

echo "0.15.3 gate M1: 'no' with a meeting that started while the question waited"
reset_state; config "" "enabled = true"; start_daemon; clear_vd; printf 'recording\nabc' >"$VD/meeting_state"
before=$(sha256sum <"$VC"); : >"$FAKE_LOG"
out=$(fn enable_decline; echo "rc=$?")
check "no, meeting running: nothing changed, the move waits" bash -c 'grep -q "Nothing changed: a Voxtype meeting is in progress" <<<"$1" && grep -q "waits until it ends" <<<"$1" && grep -q "rc=1" <<<"$1"' _ "$out"
check "  config untouched, still on the NPU" bash -c '[ "$(sha256sum <"$1")" = "$2" ] && grep -q 52625 "$1"' _ "$VC" "$before"
check "  no Voxtype restart" bash -c '! grep -q "restart voxtype.service" "$1"' _ "$FAKE_LOG"

echo "0.15.3 gate L1: the automatic ways back to the NPU wait for a meeting"
reset_state; local_config "enabled = false"; mkdir -p "$XDG_CONFIG_HOME/amd-npu/voxtype"; touch "$XDG_CONFIG_HOME/amd-npu/voxtype/exclusive"
before=$(sha256sum <"$VC"); : >"$FAKE_LOG"
out=$(fn voxtype_exclusive_off; echo "rc=$?")
check "unload/resume with a meeting running: stays on its CPU model, rc 1" bash -c 'grep -q "Voxtype stays on its CPU model while a meeting is in progress" <<<"$1" && grep -q "rc=1" <<<"$1"' _ "$out"
check "  config untouched, no restart" bash -c '[ "$(sha256sum <"$1")" = "$2" ] && ! grep -q "restart voxtype.service" "$3"' _ "$VC" "$before" "$FAKE_LOG"
check "  the NPU-only marker stays (so a later enable moves it back)" [ -f "$XDG_CONFIG_HOME/amd-npu/voxtype/exclusive" ]
check "  a desktop notification says so" grep -q "omarchy-notification-send Voxtype stays on its CPU model for now" "$FAKE_LOG"
out=$(status_text)
check "  status says it's waiting to go back" grep -q "It's waiting to go back to the NPU" <<<"$out"
before=$(sha256sum <"$VC"); : >"$FAKE_LOG"
out=$(fn enable_voxtype; echo "rc=$?")
check "  enable's Voxtype step with a meeting that started meanwhile: changes nothing, rc 3" bash -c 'grep -q "A Voxtype meeting started while amd-npu was updating its services" <<<"$1" && grep -q "rc=3" <<<"$1" && [ "$(sha256sum <"$2")" = "$3" ] && ! grep -q "restart voxtype.service" "$4"' _ "$out" "$VC" "$before" "$FAKE_LOG"
stop_daemon; clear_vd
: >"$FAKE_LOG"; out=$(fn voxtype_exclusive_off; echo "rc=$?")
check "after the meeting: moves back, marker gone" bash -c 'grep -q "rc=0" <<<"$1" && grep -q 52625 "$2" && [ ! -e "$3" ]' _ "$out" "$VC" "$XDG_CONFIG_HOME/amd-npu/voxtype/exclusive"
install_all

echo "0.15.3: the whole effect is shown before one question; the guard starts last"
check "enable checks again after the question" bash -c '[ "$(sed -n "/^cmd_enable() {/,/^}/p" "$1" | grep -c "enable_defer_if_meeting")" = 2 ]' _ "$CLI"
check "no install_unit, copy or guard before 'Apply these changes?'" bash -c 'f=$(sed -n "/^cmd_enable() {/,/^}/p" "$1"); q=$(grep -n "Apply these changes" <<<"$f" | cut -d: -f1); i=$(grep -nE "install_unit|cp \"|meeting_guard_on|enable_voxtype" <<<"$f" | head -1 | cut -d: -f1); [ "$q" -lt "$i" ]' _ "$CLI"
check "meeting_guard_on runs after the Voxtype step and its restart" bash -c 'f=$(sed -n "/^cmd_enable() {/,/^}/p" "$1"); v=$(grep -n "^  enable_voxtype" <<<"$f" | cut -d: -f1); r=$(grep -n "voxtype_restart_flush" <<<"$f" | cut -d: -f1); m=$(grep -n "^  meeting_guard_on" <<<"$f" | cut -d: -f1); [ "$v" -lt "$r" ] && [ "$r" -lt "$m" ]' _ "$CLI"
if "$CLI" check >/dev/null 2>&1 || [ "${FORCE_ENABLE_TEST:-}" = 1 ]; then
  export FAKE_PACMAN_RC=0 FAKE_SYSTEMD_RUN=ok FAKE_FLM_WHISPER=1 FAKE_SERVER_UP=1
  rm -f "$XDG_RUNTIME_DIR"/amd-npu-flm-list.*.json  # the fake flm now lists Whisper
  rm -f "$XDG_CONFIG_HOME"/systemd/user/amd-npu* "$HOME"/.local/share/amd-npu/*.py; reset_state; local_config "enabled = true"; : >"$FAKE_LOG"
  out=$(printf 'n\n' | "$CLI" enable 2>&1); rc=$?; out=$(sed 's/\x1b\[[0-9;]*m//g' <<<"$out")
  check "full enable, no: the plan is shown, rc 1" bash -c 'grep -q "What this will do" <<<"$1" && grep -q "Install or update the meeting guard" <<<"$1" && [ "$2" = 1 ]' _ "$out" "$rc"
  check "  nothing installed, Voxtype untouched" bash -c '! ls "$1"/amd-npu* >/dev/null 2>&1 && ! grep -q 52625 "$2" && ! grep -qE "daemon-reload|restart" "$3"' _ "$XDG_CONFIG_HOME/systemd/user" "$VC" "$FAKE_LOG"
  : >"$FAKE_LOG"
  out=$(printf 'y\n' | "$CLI" enable 2>&1); rc=$?; out=$(sed 's/\x1b\[[0-9;]*m//g' <<<"$out")
  check "full enable, yes: rc 0, units and the guard installed" bash -c '[ "$1" = 0 ] && [ -f "$2/amd-npu-meeting-guard.path" ] && [ -f "$3/meeting-guard.py" ]' _ "$rc" "$XDG_CONFIG_HOME/systemd/user" "$HOME/.local/share/amd-npu"
  check "  meetings off, Voxtype on the NPU" bash -c '[ "$(python3 -I -c "import sys, tomllib; print(tomllib.load(open(sys.argv[1], \"rb\"))[\"meeting\"][\"enabled\"])" "$1")" = False ] && grep -q 52625 "$1"' _ "$VC"
  check "  the guard starts only after Voxtype restarted without meetings" bash -c 'v=$(grep -n "restart voxtype.service" "$1" | head -1 | cut -d: -f1); g=$(grep -n "restart amd-npu-meeting-guard.path" "$1" | head -1 | cut -d: -f1); [ -n "$v" ] && [ -n "$g" ] && [ "$v" -lt "$g" ]' _ "$FAKE_LOG"
  check "  the socket is never restarted" bash -c '! grep -q "restart amd-npu-proxy.socket" "$1"' _ "$FAKE_LOG"

  echo "0.15.4: the guard starts only after Voxtype's restart is verified (HANCORE on 4d00653)"
  older_install() {  # Voxtype on the NPU with meetings on, the meeting guard's files older
    install_all
    echo "# older guard" >>"$HOME/.local/share/amd-npu/meeting-guard.py"
    echo "# older guard" >>"$XDG_CONFIG_HOME/systemd/user/amd-npu-meeting-guard.path"
    reset_state; config "" "enabled = true"; rm -f "$XDG_RUNTIME_DIR"/amd-npu-flm-list.*.json; : >"$FAKE_LOG"
  }
  guard_untouched() {
    grep -q "# older guard" "$HOME/.local/share/amd-npu/meeting-guard.py" && grep -q "# older guard" "$XDG_CONFIG_HOME/systemd/user/amd-npu-meeting-guard.path" &&
      ! grep -qE "restart amd-npu-meeting-guard.path|start amd-npu-meeting-guard.service|enable amd-npu-meeting-guard" "$FAKE_LOG"
  }
  for mode in failed activating nostate stale keep; do
    older_install
    [[ $mode == keep ]] && { FAKE_VOX_RESTART= "$HERE/fakebin/systemctl" --user restart voxtype.service; sleep 0.3; : >"$FAKE_LOG"; }  # a daemon from before
    out=$(FAKE_VOX_RESTART=$mode "$CLI" enable --yes </dev/null 2>&1); rc=$?
    case $mode in
      failed) why="voxtype.service is failed" ;;
      activating) why="voxtype.service is activating" ;;
      nostate | stale) why="it hasn't finished starting (no fresh state file" ;;
      keep) why="started before the restart (it may run older settings)" ;;
    esac
    check "restart $mode: exit 4 with why ($why)" bash -c '[ "$1" = 4 ] && grep -q "restart couldn.t be verified" <<<"$2" && grep -qF -- "$3" <<<"$2"' _ "$rc" "$out" "$why"
    check "  the meeting guard wasn't installed or started" guard_untouched
    check "  says the settings stay and the guard didn't start" grep -q "The meeting guard wasn't installed or started" <<<"$out"
    check "  the update stays pending" [ "$(json | jq -r .stale)" = true ]
    check "  meetings off is kept (safe), with the original saved" bash -c '[ "$(python3 -I -c "import sys, tomllib; print(tomllib.load(open(sys.argv[1], \"rb\"))[\"meeting\"][\"enabled\"])" "$1")" = False ] && [ -f "$2" ]' _ "$VC" "$XDG_CONFIG_HOME/amd-npu/voxtype/original-meeting.json"
    check "  one Voxtype restart, not two (the EXIT trap doesn't repeat it)" [ "$(grep -c "restart voxtype.service" "$FAKE_LOG")" = 1 ]
    kill_stubs; rm -f "$XDG_RUNTIME_DIR"/fake-systemd/voxtype.*
  done
  # No Voxtype edit, a voxtype.service daemon older than its config (a hand edit, no restart): the
  # plan lists one restart (gate L2), and the verified path runs after yes.
  older_install; config "" $'enabled = false\noffer_enable = false'
  FAKE_VOX_RESTART= "$HERE/fakebin/systemctl" --user restart voxtype.service; sleep 0.4; touch "$VC"; : >"$FAKE_LOG"
  out=$("$CLI" enable --yes </dev/null 2>&1); rc=$?
  check "no edit, Voxtype older than its config: the plan lists a restart" grep -q "Restart Voxtype once: it's running settings older than its config file" <<<"$out"
  check "  exit 0 after one verified restart, guard installed after it" bash -c '[ "$1" = 0 ] && [ "$(grep -c "restart voxtype.service" "$3")" = 1 ] && ! grep -q "# older guard" "$2"' _ "$rc" "$HOME/.local/share/amd-npu/meeting-guard.py" "$FAKE_LOG"
  kill_stubs; rm -f "$XDG_RUNTIME_DIR"/fake-systemd/voxtype.*

  # Gate M1: a Voxtype outside voxtype.service is checked by its own start time.
  outside_daemon() {  # our own stand-in daemon, started outside the (fake) unit; its pid in the pid file
    mkdir -p "$XDG_RUNTIME_DIR/voxtype"
    setsid "$T/stubbin/voxtype" 300 </dev/null >/dev/null 2>&1 & echo $! >>"$XDG_RUNTIME_DIR/fake-systemd/stubs"
    echo $! >"$XDG_RUNTIME_DIR/voxtype/pid"; sleep 0.2
  }
  mkdir -p "$XDG_RUNTIME_DIR/fake-systemd"
  for unit in none inactive; do
    nu=""; [[ $unit == none ]] && nu=1
    older_install; outside_daemon; : >"$FAKE_LOG"  # the edit (meetings off) comes after its start
    out=$(FAKE_NO_VOX_UNIT=$nu "$CLI" enable --yes </dev/null 2>&1); rc=$?
    check "unit $unit, a live Voxtype outside it older than the edit: exit 4, restart it yourself" bash -c '[ "$1" = 4 ] && grep -q "runs outside voxtype.service and started before its config file.s last change" <<<"$2" && grep -q "Restart Voxtype yourself" <<<"$2"' _ "$rc" "$out"
    check "  the meeting guard wasn't installed or started" guard_untouched
    check "  voxtype.service wasn't started (it would only hit Voxtype's instance lock)" bash -c '! grep -q "restart voxtype.service" "$1"' _ "$FAKE_LOG"
    check "  the update stays pending" [ "$(json | jq -r .stale)" = true ]
    kill_stubs; rm -f "$XDG_RUNTIME_DIR"/fake-systemd/voxtype.* "$XDG_RUNTIME_DIR/voxtype/pid"
  done
  older_install; rm -f "$XDG_RUNTIME_DIR/voxtype/pid"; : >"$FAKE_LOG"
  out=$(FAKE_NO_VOX_UNIT=1 "$CLI" enable --yes </dev/null 2>&1); rc=$?
  check "no unit and no Voxtype running: exit 0, guard installed" bash -c '[ "$1" = 0 ] && ! grep -q "# older guard" "$2"' _ "$rc" "$HOME/.local/share/amd-npu/meeting-guard.py"
  older_install; config "" $'enabled = false\noffer_enable = false'; sleep 0.05; outside_daemon; : >"$FAKE_LOG"
  out=$(FAKE_NO_VOX_UNIT=1 "$CLI" enable --yes </dev/null 2>&1); rc=$?
  check "no unit, no edit, an outside Voxtype newer than its config: exit 0, guard installed" bash -c '[ "$1" = 0 ] && ! grep -q "# older guard" "$2"' _ "$rc" "$HOME/.local/share/amd-npu/meeting-guard.py"
  touch "$VC"; reset_state
  out=$(FAKE_NO_VOX_UNIT=1 fn voxtype_verify_unchanged 2>&1); rc=$?
  check "no unit, no edit, an outside Voxtype older than its config: refused" bash -c '[ "$1" != 0 ] && grep -q "runs outside voxtype.service" <<<"$2"' _ "$rc" "$out"
  local_config "enabled = true"; touch "$VC"
  out=$(FAKE_NO_VOX_UNIT=1 fn voxtype_verify_unchanged 2>&1); rc=$?
  check "  also when the file no longer points here (it may still send here)" bash -c '[ "$1" != 0 ] && grep -q "runs outside voxtype.service" <<<"$2"' _ "$rc" "$out"
  kill_stubs; rm -f "$XDG_RUNTIME_DIR"/fake-systemd/voxtype.* "$XDG_RUNTIME_DIR/voxtype/pid"

  # Gate L1: other commands warn (exit 0) when a new live Voxtype hasn't written its state yet;
  # a real failure is still an error; enable stays strict (above).
  reset_state; config "" $'enabled = false\noffer_enable = false'
  out=$(FAKE_VOX_RESTART=nostate bash -c 'source <(sed "/^case \${1:-help} in/,\$d" "$1"); set +e; voxtype_restart; voxtype_restart_flush; echo "rc=$?"' _ "$CLI" 2>&1)
  check "not finished starting, not enable: a warning, rc 0" bash -c 'grep -q "rc=0" <<<"$1" && grep -q "hasn.t finished starting after 10 s" <<<"$1" && ! grep -q "couldn.t be verified" <<<"$1"' _ "$out"
  kill_stubs; rm -f "$XDG_RUNTIME_DIR"/fake-systemd/voxtype.*
  out=$(FAKE_VOX_RESTART=nostate bash -c 'source <(sed "/^case \${1:-help} in/,\$d" "$1"); set +e; VERIFY_STRICT=1; voxtype_restart; voxtype_restart_flush; echo "rc=$?"' _ "$CLI" 2>&1)
  check "  strict (enable): an error, rc 1" bash -c 'grep -q "rc=1" <<<"$1" && grep -q "couldn.t be verified: it hasn.t finished starting" <<<"$1"' _ "$out"
  kill_stubs; rm -f "$XDG_RUNTIME_DIR"/fake-systemd/voxtype.*
  FAKE_VOX_RESTART= "$HERE/fakebin/systemctl" --user restart voxtype.service; sleep 0.4
  out=$(FAKE_VOX_RESTART=keep bash -c 'source <(sed "/^case \${1:-help} in/,\$d" "$1"); set +e; voxtype_restart; voxtype_restart_flush; echo "rc=$?"' _ "$CLI" 2>&1)
  check "  an old main process is still an error when not strict" bash -c 'grep -q "rc=1" <<<"$1" && grep -q "started before the restart" <<<"$1"' _ "$out"
  kill_stubs; rm -f "$XDG_RUNTIME_DIR"/fake-systemd/voxtype.*
  older_install; config "" $'enabled = false\noffer_enable = false'; sleep 0.05
  FAKE_VOX_RESTART= "$HERE/fakebin/systemctl" --user restart voxtype.service; sleep 0.4; : >"$FAKE_LOG"
  out=$("$CLI" enable --yes </dev/null 2>&1); rc=$?
  check "no edit, Voxtype started after its config: exit 0, guard installed, no restart" bash -c '[ "$1" = 0 ] && ! grep -q "# older guard" "$2" && ! grep -q "restart voxtype.service" "$3"' _ "$rc" "$HOME/.local/share/amd-npu/meeting-guard.py" "$FAKE_LOG"
  kill_stubs; rm -f "$XDG_RUNTIME_DIR"/fake-systemd/voxtype.*
  older_install
  out=$(FAKE_VOX_MEETING_ENABLED=true "$CLI" enable --yes </dev/null 2>&1); rc=$?
  check "Voxtype itself still reads meetings on: exit 4, no guard" bash -c '[ "$1" = 4 ] && grep -q "Voxtype reads meeting.enabled as \"true\"" <<<"$2"' _ "$rc" "$out"
  check "  the meeting guard wasn't installed or started" guard_untouched
  kill_stubs; rm -f "$XDG_RUNTIME_DIR"/fake-systemd/voxtype.*
  older_install
  out=$(FAKE_VOX_MEETING_ENABLED=false "$CLI" enable --yes </dev/null 2>&1); rc=$?
  check "verified restart: exit 0, the guard installed after it" bash -c '[ "$1" = 0 ] && ! grep -q "# older guard" "$2" && v=$(grep -n "restart voxtype.service" "$3" | head -1 | cut -d: -f1); g=$(grep -n "restart amd-npu-meeting-guard.path" "$3" | head -1 | cut -d: -f1); [ -n "$v" ] && [ -n "$g" ] && [ "$v" -lt "$g" ]' _ "$rc" "$HOME/.local/share/amd-npu/meeting-guard.py" "$FAKE_LOG"
  kill_stubs; rm -f "$XDG_RUNTIME_DIR"/fake-systemd/voxtype.*
  unset FAKE_PACMAN_RC FAKE_SYSTEMD_RUN FAKE_FLM_WHISPER FAKE_SERVER_UP
else
  echo "  skip full enable tests: 'amd-npu check' fails here (no XDNA2 NPU)"
fi
install_all; reset_state; config "" "enabled = false"

echo "meeting_guard_on (enable)"
: >"$FAKE_LOG"
out=$(bash -c 'source <(sed "/^case \${1:-help} in/,\$d" "$1"); set +e; ROOT=$2; meeting_guard_on' _ "$CLI" "$ROOT" 2>&1 | sed 's/\x1b\[[0-9;]*m//g')
calls=$(cat "$FAKE_LOG")
check "enables, restarts the path unit, runs the guard once" bash -c 'grep -qx "systemctl --user enable amd-npu-meeting-guard.path" <<<"$1" && grep -qx "systemctl --user restart amd-npu-meeting-guard.path" <<<"$1" && grep -qx "systemctl --user start amd-npu-meeting-guard.service" <<<"$1"' _ "$calls"
check "in that order, after its files are installed (daemon-reload first)" bash -c '[ "$(grep -nE "daemon-reload|enable amd|restart amd|start amd" <<<"$1" | cut -d: -f2 | cut -d" " -f3 | tr "\n" " ")" = "daemon-reload enable restart start " ]' _ "$calls"
check "says plainly what it does" grep -q "Meeting guard on: a Voxtype meeting that would send here is stopped at its start" <<<"$out"
check "it installs the new script itself (not earlier in enable)" cmp -s "$ROOT/lib/meeting-guard.py" "$HOME/.local/share/amd-npu/meeting-guard.py"
check "enable never restarts the socket" bash -c '! grep -nE "restart.*PROXY_SOCKET|restart \"\\\$PROXY_SOCKET" "$1"' _ "$CLI"

echo "disable"
install_all; config "" "enabled = true"
: >"$FAKE_LOG"
"$CLI" disable </dev/null >"$T/disable.out" 2>&1
calls=$(cat "$FAKE_LOG")
check "disable stops and disables both guard units" grep -qx "systemctl --user disable --now amd-npu-meeting-guard.path amd-npu-meeting-guard.service" <<<"$calls"
check "after the socket goes (0.15.2: the guard stays until Voxtype is restarted)" bash -c '[ "$(grep -n "meeting-guard.path" <<<"$1" | head -1 | cut -d: -f1)" -gt "$(grep -n "amd-npu-proxy.socket" <<<"$1" | head -1 | cut -d: -f1)" ]' _ "$calls"

echo "remove"
install_all; config "" "enabled = true"
mkdir -p "$XDG_RUNTIME_DIR/amd-npu-meeting-guard"; echo "$now stopped other abc $now" >"$XDG_RUNTIME_DIR/amd-npu-meeting-guard/last"
touch "$XDG_CONFIG_HOME/systemd/user/amd-npu-meeting-guard.path.bak.1"
"$CLI" remove </dev/null >"$T/remove.out" 2>&1
check "remove deletes the guard units, backups, script and stamp" bash -c '! ls "$1"/amd-npu-meeting-guard* "$2"/meeting-guard.py "$3" 2>/dev/null | grep -q .' _ \
  "$XDG_CONFIG_HOME/systemd/user" "$HOME/.local/share/amd-npu" "$XDG_RUNTIME_DIR/amd-npu-meeting-guard"
check "remove never ran sudo for real" bash -c '! grep -q "Packages and memlock setting removed" "$1"' _ "$T/remove.out"


echo "disable / remove when Voxtype's restart can't be verified (0.15.4)"
mkdir -p "$HOME/.local/share/amd-npu"  # remove above took it
install_all; config "" "enabled = true"; : >"$FAKE_LOG"
out=$(FAKE_VOX_RESTART=failed "$CLI" disable </dev/null 2>&1); rc=$?
check "disable: exit 4, red line naming 'amd-npu disable'" bash -c '[ "$1" = 4 ] && grep -q "restart couldn.t be verified: voxtype.service is failed" <<<"$2" && grep -q "run .amd-npu disable. again" <<<"$2"' _ "$rc" "$out"
check "  still turns the guard off" grep -qx "systemctl --user disable --now amd-npu-meeting-guard.path amd-npu-meeting-guard.service" "$FAKE_LOG"
kill_stubs; rm -f "$XDG_RUNTIME_DIR"/fake-systemd/voxtype.*
install_all; config "" "enabled = true"
out=$(FAKE_VOX_RESTART=failed "$CLI" remove </dev/null 2>&1); rc=$?
check "remove: goes on to the end, then exit 4" bash -c '[ "$1" = 4 ] && ! ls "$2"/amd-npu-meeting-guard* 2>/dev/null | grep -q .' _ "$rc" "$XDG_CONFIG_HOME/systemd/user"
kill_stubs; rm -f "$XDG_RUNTIME_DIR"/fake-systemd/voxtype.*
mkdir -p "$HOME/.local/share/amd-npu"
install_all; config "" "enabled = true"
out=$("$CLI" disable </dev/null 2>&1); rc=$?
check "disable with a verified restart: exit 0" [ "$rc" = 0 ]
kill_stubs; rm -f "$XDG_RUNTIME_DIR"/fake-systemd/voxtype.*
for c in resume release unload; do
  install_all; config "" "enabled = true"
  out=$(FAKE_VOX_RESTART=failed FAKE_SERVER_UP=1 "$CLI" "$c" </dev/null 2>&1); rc=$?
  if grep -q "restart couldn.t be verified" <<<"$out"; then
    check "$c: exit 4 when its Voxtype restart can't be verified" [ "$rc" = 4 ]
  else
    check "$c exits 4 when Voxtype's restart can't be verified (no restart in this setup; source check)" bash -c 'sed -n "/^cmd_$2() {/,/^}/p" "$1" | grep -q "(( VOX_RESTART_FAILED )) && exit 4"' _ "$CLI" "$c"
  fi
  kill_stubs; rm -f "$XDG_RUNTIME_DIR"/fake-systemd/voxtype.*
done
check "load exits 4 when Voxtype's restart can't be verified (source check)" bash -c 'sed -n "/^cmd_load() {/,/^}/p" "$1" | grep -q "(( VOX_RESTART_FAILED )) && exit 4"' _ "$CLI"

echo
echo "$pass passed, $fail failed"
((fail == 0))

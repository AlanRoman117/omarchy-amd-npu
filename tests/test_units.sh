#!/bin/bash
# Static checks of the meeting guard's systemd units (nothing is installed or started):
# systemd-analyze verify on the files, a broken copy as a negative control, the sandbox score,
# and the settings the guard depends on. Run: bash tests/test_units.sh
set -u
ROOT=$(cd "$(dirname "$0")/.." && pwd)
P=$ROOT/systemd/amd-npu-meeting-guard.path
S=$ROOT/systemd/amd-npu-meeting-guard.service
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
pass=0 fail=0
check() { local n=$1; shift; if "$@"; then pass=$((pass + 1)); echo "  ok   $n"; else fail=$((fail + 1)); echo "  FAIL $n"; fi; }

out=$(systemd-analyze verify --user "$P" "$S" 2>&1); rc=$?
check "systemd-analyze verify --user: clean" [ "$rc" = 0 -a -z "$out" ]
sed 's/^PathChanged=/PathChangd=/' "$P" >"$T/amd-npu-meeting-guard.path"; cp "$S" "$T/"
check "negative control: a typo is reported" bash -c '[ -n "$(systemd-analyze verify --user "$1" "$2" 2>&1)" ]' _ "$T/amd-npu-meeting-guard.path" "$T/amd-npu-meeting-guard.service"
score=$(systemd-analyze security --user --offline=true "$S" 2>/dev/null | grep -oP 'Overall exposure level for \S+: \K[0-9.]+')
echo "       exposure $score"
check "sandbox exposure at most 2.0 (the proxy is 1.6)" awk -v s="$score" 'BEGIN { exit !(s != "" && s <= 2.0) }'
check "watches %t/voxtype/meeting_state with PathChanged" grep -qx 'PathChanged=%t/voxtype/meeting_state' "$P"
check "and the meeting_start trigger (0.15.2: a start is caught before the meeting is built)" grep -qx 'PathChanged=%t/voxtype/meeting_start' "$P"
check "path unit starts with the user manager (paths.target)" grep -qx 'WantedBy=paths.target' "$P"
check "no start limit (a burst of meeting events would fail the path unit for good)" grep -qx 'StartLimitIntervalSec=0' "$S"
check "oneshot running python3 -I" grep -qx 'ExecStart=/usr/bin/python3 -I %h/.local/share/amd-npu/meeting-guard.py' "$S"
check "no PrivateNetwork (would hide /proc/net/tcp's listeners)" bash -c '! grep -q "^PrivateNetwork" "$1"' _ "$S"
check "no ProcSubset=pid (would hide /proc/net)" bash -c '! grep -q "^ProcSubset" "$1"' _ "$S"
check "AF_UNIX only" grep -qx 'RestrictAddressFamilies=AF_UNIX' "$S"
check "writes its own RuntimeDirectory (kept between runs) and Voxtype's runtime folder only" bash -c 'grep -qx "RuntimeDirectory=amd-npu-meeting-guard" "$1" && grep -qx "RuntimeDirectoryPreserve=yes" "$1" && [ "$(grep "^ReadWritePaths" "$1")" = "ReadWritePaths=-%t/voxtype" ]' _ "$S"
K=$ROOT/systemd/amd-npu-proxy.socket
out=$(systemd-analyze verify --user "$K" "$ROOT/systemd/amd-npu-proxy.service" 2>&1); rc=$?
check "proxy socket + service: systemd-analyze verify clean" [ "$rc" = 0 -a -z "$out" ]
check "socket: the guard runs before the port is released (ExecStopPre, failure ignored)" grep -qx 'ExecStopPre=-/usr/bin/python3 -I %h/.local/share/amd-npu/meeting-guard.py --socket-stop' "$K"
check "socket: and again after (ExecStopPost)" grep -qx 'ExecStopPost=-/usr/bin/python3 -I %h/.local/share/amd-npu/meeting-guard.py --socket-stopped' "$K"
check "pidfd_open and pidfd_send_signal are in @system-service" bash -c 'f=$(systemd-analyze syscall-filter @system-service @process 2>/dev/null); grep -qw pidfd_open <<<"$f" && grep -qw pidfd_send_signal <<<"$f"'
echo "$pass passed, $fail failed"
((fail == 0))

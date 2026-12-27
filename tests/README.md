# Tests

`tests/fakebin/` and `tests/clibin/` hold stand-in scripts named `systemctl`, `notify-send`, `sudo`, `pacman`, `systemd-run`, `curl`, `flm`, `voxtype`, `bwrap`, `hyprctl`, `omarchy-shell` and `omarchy-notification-send`. The tests put them first in `PATH` so they never reach the real programs, your services, sudo or port 52625; `guard_harness.py` also stops the meeting guard from signalling anything but the stub daemons the tests start.

Run: `python3 -I tests/test_chat.py`, `python3 -I tests/test_meeting_guard.py` (add `MG_SYSTEMD=1` for the opt-in transient path-unit tests, which start and remove `amd-npu-mg-test-*` units in your user manager), `bash tests/test_cli_meeting.sh` and `bash tests/test_units.sh`.

All are stdlib Python or Bash and need no NPU; the chat tests use a fake server on a free port above 47000.

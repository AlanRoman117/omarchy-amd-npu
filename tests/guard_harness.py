#!/usr/bin/env python3
"""Runs lib/meeting-guard.py's main() with test inputs and safety interlocks (used by the timing
and systemd tests; the unit tests apply the same interlocks in-process with `interlock()`).

Environment:
  MG_GUARD        path of meeting-guard.py (default: ../lib/meeting-guard.py)
  MG_PROC_NET     colon-separated files that replace /proc/net/tcp and /proc/net/tcp6
  MG_ALLOWED_PIDS comma-separated PIDs the guard may treat as Voxtype and signal: the stub daemons
  MG_ALLOWED_FILE or a file holding that list (read at start; the systemd test rewrites it per run)
  MG_TIMES        file to append "decide <CLOCK_MONOTONIC ns>" to when the guard decides to kill

Interlocks: os.kill and signal.pidfd_send_signal refuse every PID not in MG_ALLOWED_PIDS, only allowed PIDs can look like a
Voxtype daemon (so the /proc scan can never pick the real one), and the unit the guard asks
systemctl to kill is renamed to one that doesn't exist (fakebin/systemctl is first in PATH too)."""
import importlib.util
import os
import signal
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))


def load(path=None):
    path = path or os.environ.get("MG_GUARD") or os.path.join(os.path.dirname(HERE), "lib", "meeting-guard.py")
    spec = importlib.util.spec_from_file_location("meeting_guard", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


REAL_KILL = os.kill
REAL_PIDFD_SEND_SIGNAL = signal.pidfd_send_signal


def own_child(pid):
    try:
        with open(f"/proc/{pid}/stat", "rb") as f:
            stat = f.read()
        return int(stat[stat.rfind(b")") + 2:].split()[1]) == os.getpid()
    except (OSError, ValueError, IndexError):
        return False


def interlock(guard, allowed, proc_net=None, times=None, allow_children=False):
    """allowed is used live (add stub PIDs to it later). allow_children lets subprocess.run kill its
    own timed-out child (the harness process only: in-process tests share their children with the
    guard). Undo with `os.kill = REAL_KILL` and `signal.pidfd_send_signal = REAL_PIDFD_SEND_SIGNAL`."""
    real_alive = getattr(guard, "_real_proc_alive_voxtype", None) or guard.proc_alive_voxtype
    guard._real_proc_alive_voxtype = real_alive

    def safe_kill(pid, sig):
        if pid in allowed or (allow_children and own_child(pid)):
            return REAL_KILL(pid, sig)
        raise PermissionError(f"test interlock: refusing to signal pid {pid}")

    def safe_pidfd_send_signal(fd, sig, *args):
        try:
            with open(f"/proc/self/fdinfo/{fd}") as f:
                pid = int(next(line.split()[1] for line in f if line.startswith("Pid:")))
        except (OSError, StopIteration, ValueError, IndexError):
            raise PermissionError("test interlock: can't tell which process this pidfd is")
        if pid in allowed or (allow_children and own_child(pid)):
            if times:
                with open(times, "a") as f:
                    f.write(f"pidfd {pid}\n")
            return REAL_PIDFD_SEND_SIGNAL(fd, sig, *args)
        raise PermissionError(f"test interlock: refusing to signal pid {pid}")

    os.kill = safe_kill  # the guard calls os.kill and signal.pidfd_send_signal: this process only
    signal.pidfd_send_signal = safe_pidfd_send_signal
    guard.proc_alive_voxtype = lambda pid: pid in allowed and real_alive(pid)
    guard.UNIT = "amd-npu-meeting-guard-test-nonexistent.service"
    if proc_net is not None:
        guard.PROC_NET = tuple(proc_net)
    if times and not hasattr(guard, "_real_stop_daemon"):
        guard._real_stop_daemon = guard.stop_daemon

        def timed_stop(pids):
            with open(times, "a") as f:
                f.write(f"decide {time.monotonic_ns()}\n")
            return guard._real_stop_daemon(pids)
        guard.stop_daemon = timed_stop
    return guard


if __name__ == "__main__":
    g = load()
    text = os.environ.get("MG_ALLOWED_PIDS", "")
    if os.environ.get("MG_ALLOWED_FILE"):
        try:
            with open(os.environ["MG_ALLOWED_FILE"]) as f:
                text = f.read()
        except OSError:
            text = ""
    allowed = [int(p) for p in text.replace("\n", ",").split(",") if p.strip().isdigit()]
    net = os.environ.get("MG_PROC_NET")
    interlock(g, set(allowed), net.split(":") if net else ("/nonexistent/tcp", "/nonexistent/tcp6"),
              os.environ.get("MG_TIMES"), allow_children=True)
    sys.exit(g.main())

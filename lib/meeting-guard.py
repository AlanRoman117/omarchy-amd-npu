#!/usr/bin/env python3
"""The meeting guard: Voxtype meetings aren't supported with the NPU plugin, so it stops any meeting
that would send to our port, at its start (0.15.2, HANCORE's review of 0.15.1).

Why: Voxtype sends meeting audio over plain HTTP to 127.0.0.1:52625 and can't verify who answers.
Dictation is checked as each recording starts (the dictation guard) and the chat checks each request,
but Voxtype offers no hook for each meeting request, so a meeting's later requests could reach a
listener that changed after its start. Until a recipient-verifying transport exists (planned: a
privileged port handed over a Unix socket), meetings fail closed: whoever holds the port.

Run by amd-npu-meeting-guard.service, which amd-npu-meeting-guard.path starts whenever Voxtype
writes $XDG_RUNTIME_DIR/voxtype/meeting_start (the start trigger every route writes: CLI, tray,
panel, auto-detect; Voxtype 1.4 keeps it until the meeting is recording or refused) or
meeting_state (start, pause, resume, finish, end; also a meeting 1.4 carries on after a crash).
It kills the Voxtype daemon with SIGKILL (through a pidfd, after re-checking that the PID is still
the same voxtype process), removes Voxtype 1.4's meeting spool, then sends a critical notification.
Voxtype sends nothing for the first chunk_duration_secs (30 s by default, 5 s at least); the kill
lands about 50 ms after the write (measured through the path unit, tests/test_meeting_guard.py).
A second kill within 2 minutes (auto-record starting the meeting again after systemd's restart)
also stops voxtype.service, which then has no process, so the stop sends nothing; Voxtype stays
stopped until the user starts it again. SIGKILL is the only stop that sends nothing: `voxtype
meeting stop`, SIGTERM and `systemctl stop` all transcribe the buffered audio first.

Decision (fails closed; the port's owner is only reported, never a reason not to act):
  meeting       meeting_start present, or meeting_state "recording", "paused", "finalizing", or
                anything else but missing/"idle" (unreadable, empty, garbage, too long): a meeting.
  [whisper]     http(s) on port 52625 at a loopback or unspecified IP literal (127/8, ::1, 0.0.0.0,
                ::, ::ffff:127.x) or at any name (localhost, 127.1, a hosts alias): yes. Another IP
                literal: no. Unreadable or unparseable config, or a "no" that may not be what the
                running daemon uses (the file changed after it started, it runs with -c, its
                environment may set VOXTYPE_REMOTE_ENDPOINT or XDG_CONFIG_HOME, or that can't be
                checked): unknown, treated as yes.
A meeting that would (or might) send here is killed. An unexpected exception kills Voxtype too.

The socket-stop modes (--socket-stop, --socket-stopped; amd-npu-proxy.socket's ExecStopPre/Post) are
best-effort defence in depth for dictation: they stop Voxtype if it is mid-dictation (or, in a race,
mid-meeting) when the port is about to be released. They protect nothing on their own.

Events while this runs are lost by systemd (a path unit stops watching while its service runs), so
it re-reads both files before exiting and checks again if they changed. A meeting_state left over
from a killed daemon is harmless: with no live daemon there's nothing to stop, and it only logs
that. Notifications: at most one a minute, except "couldn't stop" and "Voxtype stopped".

Needs XDG_RUNTIME_DIR (the user manager sets it); without it, it exits rather than use /tmp.
Stdlib only, always exits 0 (the journal has the details).
"""

import ipaddress
import os
import re
import signal
import stat
import sys
import time
import tomllib
from urllib.parse import urlsplit

PORT = 52625
# Listeners that would receive 127.0.0.1:<port> traffic: 127.0.0.1, 0.0.0.0, ::, ::1, ::ffff:127.0.0.1
# (the same set as lib/dictation-guard.py and port_owner in bin/amd-npu).
ADDRESSES = {a + f":{PORT:04X}" for a in (
    "0100007F", "00000000", "0" * 32, "0" * 24 + "01000000", "0" * 16 + "FFFF0000" + "0100007F")}
PROC_NET = ("/proc/net/tcp", "/proc/net/tcp6")
ACTIVE = {"recording", "paused", "finalizing"}
STATE_MAX = 4096
MEETING_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
UNIT = "voxtype.service"
NOTIFY_EVERY = 60  # seconds; a failure to stop is always shown
ROUNDS = 20


def log(msg):
    print(f"amd-npu meeting guard: {msg}", file=sys.stderr, flush=True)


def runtime_dir():
    """$XDG_RUNTIME_DIR (main() exits when it's unset: never fall back to a shared /tmp, where
    another account could plant meeting_state and pid files)."""
    return os.environ["XDG_RUNTIME_DIR"]


def voxtype_dir():
    return os.path.join(runtime_dir(), "voxtype")  # Voxtype's Config::runtime_dir()


def config_path():
    home = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return os.path.join(home, "voxtype", "config.toml")


# --- meeting_state -----------------------------------------------------------------------------

def read_small(path):
    """(stat, up to STATE_MAX + 1 bytes) of a regular file. Non-blocking, so a FIFO put in its place
    can't hang the guard (it reads as an error: unknown)."""
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise IsADirectoryError(path)  # any OSError: "unknown"
        return st, os.read(fd, STATE_MAX + 1)
    finally:
        os.close(fd)


def read_state(path):
    """(kind, word, meeting_id): kind is "missing", "idle", "active" or "unknown"."""
    try:
        raw = read_small(path)[1]
    except FileNotFoundError:
        return "missing", "", None
    except OSError:
        return "unknown", "", None
    if len(raw) > STATE_MAX:
        return "unknown", "", None
    try:
        lines = raw.decode("utf-8").splitlines()
    except UnicodeDecodeError:
        return "unknown", "", None
    word = lines[0].strip().lower() if lines else ""
    mid = lines[1].strip() if len(lines) > 1 else ""
    mid = mid if MEETING_ID.match(mid) else None
    if word in ACTIVE:
        return "active", word, mid
    if word == "idle":
        return "idle", word, None
    return "unknown", word[:32], mid


def snapshot(path):
    """What meeting_state (and the start trigger beside it) look like now, to see whether either
    changed while we ran."""
    trigger = os.path.lexists(os.path.join(os.path.dirname(path), START_TRIGGER))
    try:
        st, data = read_small(path)
        return (st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns, data, trigger)
    except OSError as e:
        return ("error", e.errno, trigger)


# --- port 52625 ------------------------------------------------------------------------------

def port_owner():
    """"own", "other" or "none", for listeners on the addresses above (same rule as the dictation
    guard). Unreadable tables count as no listener, so they end up "none", which is unsafe."""
    own = other = False
    uid = str(os.getuid())
    for path in PROC_NET:
        try:
            with open(path) as f:
                next(f, None)
                for line in f:
                    fields = line.split()
                    if len(fields) > 7 and fields[1] in ADDRESSES and fields[3] == "0A":
                        if fields[7] == uid:
                            own = True
                        else:
                            other = True
        except (OSError, UnicodeDecodeError):
            pass
    return "other" if other else ("own" if own else "none")


# --- the Voxtype daemon ----------------------------------------------------------------------

def proc_stat(pid):
    """The fields after "(comm)" in /proc/<pid>/stat ([] if gone): [0] is the state letter, [19]
    the start time in clock ticks since boot."""
    try:
        with open(f"/proc/{pid}/stat", "rb") as f:
            stat = f.read(4096)
    except OSError:
        return []
    end = stat.rfind(b")")
    return stat[end + 2:].split() if end > 0 else []


def proc_state(pid):
    """The state letter from /proc/<pid>/stat (b"" if gone)."""
    fields = proc_stat(pid)
    return fields[0] if fields else b""


def proc_starttime(pid):
    """The process start time in clock ticks since boot (identifies it across PID reuse), or None."""
    fields = proc_stat(pid)
    return int(fields[19]) if len(fields) > 19 and fields[19].isdigit() else None


def proc_start_ns(pid):
    """When the process started, as wall-clock ns. Truncated to the tick, and computed with today's
    clock offset, so it errs early, which is the safe side for "config changed since the start"."""
    ticks = proc_starttime(pid)
    if ticks is None:
        return None
    boot_ns = time.time_ns() - time.clock_gettime_ns(time.CLOCK_BOOTTIME)
    return boot_ns + ticks * 1_000_000_000 // os.sysconf("SC_CLK_TCK")


def alive(pid):
    return proc_state(pid) not in (b"", b"Z", b"X")


def proc_alive_voxtype(pid):
    """True if pid is a live (not zombie) process of this UID named voxtype."""
    if not alive(pid):
        return False
    try:
        with open(f"/proc/{pid}/status") as f:
            status = f.read(8192)
    except (OSError, UnicodeDecodeError):
        return False
    fields = {}
    for line in status.splitlines():
        key, _, value = line.partition(":")
        fields[key] = value.split()
    return fields.get("Name") == ["voxtype"] and fields.get("Uid", [None])[0] == str(os.getuid())


def proc_argv(pid):
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as f:
            return [a.decode("utf-8", "replace") for a in f.read(65536).split(b"\0") if a]
    except OSError:
        return []


# pid -> start time (ticks) as read when find_daemon judged it to be Voxtype; the kill re-checks it.
SEEN = {}


def find_daemon():
    """(pids, start_ns): the running daemon's pid from Voxtype's pid file, or, if that is gone, any
    of this UID's voxtype processes run as `voxtype ... daemon`. start_ns, when the daemon started,
    is the earlier of the process start time (/proc/<pid>/stat, before it read its config) and the
    pid file's mtime (written at every start, after the config); None when not known."""
    pidfile = os.path.join(voxtype_dir(), "pid")
    try:
        with open(pidfile, "rb") as f:
            text = f.read(32).decode("ascii").strip()
        start_ns = os.stat(pidfile).st_mtime_ns
        pid = int(text) if text.isdigit() else 0
    except (OSError, UnicodeDecodeError, ValueError):
        pid, start_ns = 0, None
    if pid > 1 and proc_alive_voxtype(pid):
        SEEN[pid] = proc_starttime(pid)
        proc_ns = proc_start_ns(pid)
        if start_ns is not None and proc_ns is not None:
            start_ns = min(start_ns, proc_ns)
        return [pid], start_ns
    found = []
    try:
        entries = os.listdir("/proc")
    except OSError:
        entries = []
    for entry in entries:
        if entry.isdigit() and int(entry) > 1 and proc_alive_voxtype(int(entry)) and "daemon" in proc_argv(int(entry))[1:]:
            found.append(int(entry))
            SEEN[int(entry)] = proc_starttime(int(entry))
    return found, None


def daemon_environ(pid):
    try:
        with open(f"/proc/{pid}/environ", "rb") as f:
            data = f.read(1 << 20)
    except OSError:
        return None
    env = {}
    for item in data.split(b"\0"):
        k, sep, v = item.partition(b"=")
        if sep:
            env[k.decode("utf-8", "replace")] = v.decode("utf-8", "replace")
    return env


def endpoint_is_ours(endpoint):
    """An http(s) endpoint on port 52625 whose host is a loopback (127/8, ::1), unspecified (0.0.0.0,
    ::) or v4-mapped loopback (::ffff:127.x) literal, or isn't an IP literal at all (localhost, a
    hosts-file name, the 127.1 shorthand): a name may resolve to loopback, and the sandboxed guard
    can't resolve names. Any other IP literal is another machine. With or without a path."""
    try:
        u = urlsplit(endpoint.strip())
        if u.scheme.lower() not in ("http", "https") or u.port != PORT:
            return False
        host = u.hostname or ""
    except ValueError:
        return False
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return True  # a name (or a shorthand ipaddress doesn't take): may be loopback
    mapped = getattr(ip, "ipv4_mapped", None)
    if mapped is not None:
        ip = mapped
    return ip.is_loopback or ip.is_unspecified


def daemon_env(pid):
    """(VOXTYPE_REMOTE_ENDPOINT or None, same XDG_CONFIG_HOME as ours) for the daemon, or None if
    unknown. In the sandbox of amd-npu-meeting-guard.service /proc/<pid>/environ can't be read
    (EACCES, tested); a voxtype.service daemon's environment is then the service manager's (which
    is ours too) plus the unit's own Environment=, EnvironmentFile= and UnsetEnvironment=, asked
    from systemd. Only runs when the config file says Voxtype doesn't send here."""
    env = daemon_environ(pid)
    if env is not None:
        return env.get("VOXTYPE_REMOTE_ENDPOINT"), env.get("XDG_CONFIG_HOME") == os.environ.get("XDG_CONFIG_HOME")
    if not in_voxtype_service(pid):
        return None
    import subprocess
    try:
        out = subprocess.run(["systemctl", "--user", "show", UNIT, "-p", "Environment", "-p", "EnvironmentFiles",
                              "-p", "UnsetEnvironment"], stdin=subprocess.DEVNULL, capture_output=True,
                             text=True, timeout=3)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if out.returncode != 0:
        return None
    text = out.stdout
    for line in out.stdout.splitlines():
        if line.startswith("EnvironmentFiles=") and line[len("EnvironmentFiles="):].strip():
            path = line[len("EnvironmentFiles="):].rsplit(" (ignore_errors=", 1)[0].strip()
            try:
                with open(path, errors="replace") as f:
                    text += f.read(1 << 20)
            except FileNotFoundError:
                continue  # systemd skips a missing optional file; a required one would fail the unit
            except OSError:
                return None
    if "VOXTYPE_REMOTE_ENDPOINT" in text or "XDG_CONFIG_HOME" in text:
        return None
    return os.environ.get("VOXTYPE_REMOTE_ENDPOINT"), True


def points_here(pids, start_ns):
    """"yes", "no" or "unknown": does Voxtype's [whisper] send to our port? Engine-blind on purpose,
    like the dictation guard (`meeting start --engine whisper` would still send here)."""
    path = config_path()
    try:
        st = os.stat(path)
        with open(path, "rb") as f:
            config = tomllib.load(f)
    except (OSError, ValueError):  # missing (a meeting needs [meeting] enabled), unreadable, bad TOML
        return "unknown"
    whisper = config.get("whisper", {})
    if not isinstance(whisper, dict):
        return "unknown"
    mode = whisper.get("mode") or whisper.get("backend") or "local"
    endpoint = whisper.get("remote_endpoint", "")
    if not isinstance(mode, str) or not isinstance(endpoint, str):
        return "unknown"
    remote = mode.strip().lower() == "remote"
    if remote and endpoint_is_ours(endpoint):
        return "yes"
    if not pids:
        return "no"  # no daemon, so nothing is sending
    # VOXTYPE_REMOTE_ENDPOINT in the daemon's environment overrides the file (src/config/load.rs).
    facts = daemon_env(pids[0])
    if facts is None:
        return "unknown"
    override, same_home = facts
    if override is not None and remote and endpoint_is_ours(override):
        return "yes"
    # The daemon read its config when it started and never reloads it: a "no" from a file changed
    # since then, or from a daemon that reads another file, may not be what it really does.
    argv = proc_argv(pids[0])[1:]
    if not same_home or any(a in ("-c", "--config") or a.startswith("--config=") for a in argv):
        return "unknown"
    if start_ns is None or max(st.st_mtime_ns, st.st_ctime_ns) > start_ns:
        return "unknown"
    return "no"


# --- decision and action -----------------------------------------------------------------------

START_TRIGGER = "meeting_start"


def evaluate():
    """{"kill": bool, ...}: a meeting starting or running that would send here is killed, whoever
    holds the port (meetings aren't supported: their requests can't verify their recipient)."""
    kind, word, mid = read_state(os.path.join(voxtype_dir(), "meeting_state"))
    d = {"kill": False, "kind": kind, "word": word, "id": mid, "owner": None, "points": None, "pids": []}
    if kind in ("missing", "idle"):
        # Voxtype 1.4 keeps the start trigger until the meeting records or is refused, so a start is
        # caught before capture and the meeting are even built (1.3.2 removes it at once).
        if not os.path.lexists(os.path.join(voxtype_dir(), START_TRIGGER)):
            return d
        d["kind"], d["word"] = "starting", START_TRIGGER
    d["owner"] = port_owner()  # reported only
    d["pids"], start_ns = find_daemon()
    if d["kind"] == "starting" and daemon_refuses_meetings(d["pids"], start_ns):
        d["refused"] = True  # gate R1: Voxtype's daemon refuses the start itself
        return d
    d["points"] = points_here(d["pids"], start_ns)
    d["kill"] = d["points"] != "no"
    return d


def daemon_refuses_meetings(pids, start_ns):
    """True only if the running daemon surely has [meeting] enabled = false (or unset: Voxtype's
    default), so it refuses a start trigger itself (src/daemon.rs check before start_meeting): the
    config says so, is a plain bool, and hasn't changed since that daemon started, which reads its
    config only then; the daemon reads this file (no -c, same XDG_CONFIG_HOME). Anything unsure is
    False, and the guard kills (fails closed)."""
    if len(pids) != 1 or start_ns is None:
        return False
    try:
        st = os.stat(config_path())
        with open(config_path(), "rb") as f:
            meeting = tomllib.load(f).get("meeting", {})
    except (OSError, ValueError):
        return False
    if not isinstance(meeting, dict) or meeting.get("enabled", False) is not False:
        return False
    if max(st.st_mtime_ns, st.st_ctime_ns) > start_ns:
        return False
    argv = proc_argv(pids[0])[1:]
    if any(a in ("-c", "--config") or a.startswith("--config=") for a in argv):
        return False
    facts = daemon_env(pids[0])
    return facts is not None and facts[1]


def dictation_state():
    """(status, word): status "idle", "busy" or "unknown", from Voxtype's state file (top-level state_file: "auto" is
    voxtype/state; disabled, none, off or false means there is none). recording, transcribing and
    streaming (and any word but idle) count as busy."""
    sf = "auto"
    try:
        with open(config_path(), "rb") as f:
            sf = tomllib.load(f).get("state_file", "auto")
    except (OSError, ValueError):
        pass
    if isinstance(sf, bool):
        sf = str(sf).lower()
    if not isinstance(sf, str):
        return "unknown", "state_file unreadable"
    if sf.strip().lower() in ("disabled", "none", "off", "false"):
        return "unknown", "state_file disabled"
    auto = sf.strip().lower() == "auto"
    path = os.path.join(voxtype_dir(), "state") if auto else sf
    try:
        raw = read_small(path)[1]
        word = raw.decode("utf-8").split("\n", 1)[0].strip().lower()
    except FileNotFoundError:
        # Voxtype 1.4 deletes the state file at start and writes it at its first state change, and
        # every recording writes "recording" before capturing, so a daemon with no file in its own
        # runtime dir isn't dictating: it has just started (seen live 2026-12-27, when this killed a
        # Voxtype restarted a few ms earlier). A custom path may simply be unwritable: unknown.
        return ("idle", "no state file yet") if auto else ("unknown", "no state file")
    except (OSError, UnicodeDecodeError):
        return "unknown", "unreadable"
    if word == "idle":
        return "idle", word
    return ("busy", word[:32]) if word else ("unknown", "empty")


def evaluate_socket_stop():
    """For amd-npu-proxy.socket's ExecStopPre= (port 52625 still ours, about to be released) and
    ExecStopPost= (just released): kill Voxtype if it sends here and is in a meeting or a dictation,
    whatever the port's owner, so nothing more goes to the port once someone else could hold it.
    An unknown state counts as busy."""
    kind, word, mid = read_state(os.path.join(voxtype_dir(), "meeting_state"))
    d = {"kill": False, "kind": kind, "word": word, "id": mid, "owner": "closing", "points": None, "pids": []}
    meeting = kind in ("active", "unknown")
    dictation, dword = dictation_state()
    d["what"] = "a meeting" if meeting else "a dictation"
    if not meeting and dictation == "idle":
        return d
    d["pids"], start_ns = find_daemon()
    if not d["pids"] and not meeting:
        return d  # no daemon and no meeting: nothing is recording
    # No daemon but a meeting state: act() still removes the spool (a restart would resume it).
    d["points"] = points_here(d["pids"], start_ns)
    d["kill"] = d["points"] != "no"
    if d["kill"] and not meeting:
        d["kind"], d["word"] = "dictation", dword
    return d


def fail_closed():
    """After an unexpected error: kill Voxtype (meetings fail closed). The owner is only reported."""
    try:
        owner = port_owner()
    except Exception:  # noqa: BLE001 - nothing may stop the fallback
        owner = "none"
    try:
        pids = find_daemon()[0]
    except Exception:  # noqa: BLE001
        pids = []
    return {"kill": True, "kind": "unknown", "word": "", "id": None, "owner": owner,
            "points": "unknown", "pids": pids}


def in_voxtype_service(pid):
    try:
        with open(f"/proc/{pid}/cgroup") as f:
            return any(line.rstrip().endswith("/" + UNIT) for line in f)
    except (OSError, UnicodeDecodeError):
        return False


def still_voxtype(pid, ticks):
    """pid is still the process find_daemon saw: alive, this UID, named voxtype, same start time."""
    return ticks is not None and proc_alive_voxtype(pid) and proc_starttime(pid) == ticks


def kill_exact(pid):
    """SIGKILL the very process find_daemon judged to be Voxtype, never one that reused its PID: a
    pidfd pins the process, then /proc is checked again (start time, UID, name) before the signal.
    Falls back to os.kill after the same check only if pidfds aren't available."""
    ticks = SEEN.get(pid)
    if ticks is None:
        ticks = proc_starttime(pid)
    try:
        fd = os.pidfd_open(pid)
    except ProcessLookupError:
        return
    except (OSError, AttributeError):  # no pidfd (old kernel, seccomp): the check-then-kill window is µs
        if still_voxtype(pid, ticks):
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
        return
    try:
        if still_voxtype(pid, ticks):
            signal.pidfd_send_signal(fd, signal.SIGKILL)
    except OSError:
        pass
    finally:
        os.close(fd)


KILLED_AT = None  # time.monotonic() when the kill was sent (halt_service's deadline)


SPOOL_LOG = []  # what happened to the meeting spool during this run, for the log line


def stop_daemon(pids):
    """Stops the daemon, in this order (gate N1: Voxtype 1.4 restarts after 1 s and would read its
    meeting spool first, so the spool goes as soon as the daemon is dead, before anything slow):
      1. SIGKILL the daemon through its pidfd (no fork, fastest);
      2. wait until it is gone (up to 0.5 s);
      3. remove the meeting spool, if it's gone;
      4. `systemctl --user kill` the whole voxtype.service cgroup (the OSD children too; 3 s limit);
      5. remove the spool again (a process of the cgroup may have written it meanwhile).
    Returns ("stopped" | "failed" | "none", restarts): restarts is True when the daemon ran as
    voxtype.service, whose Restart=on-failure brings it back after RestartSec."""
    global KILLED_AT
    SPOOL_LOG.clear()
    restarts = any(in_voxtype_service(p) for p in pids)
    # No daemon found: only a main process systemd still knows about makes the cgroup kill a kill.
    # `systemctl kill` exits 0 for a unit waiting to restart with no process (seen live after the
    # socket-stop kill: the post-check then counted a kill that never happened).
    main_pid = 0 if pids else unit_main_pid()
    KILLED_AT = time.monotonic()
    for pid in pids:
        kill_exact(pid)
    deadline = time.monotonic() + 0.5
    while any(alive(p) for p in pids) and time.monotonic() < deadline:
        time.sleep(0.005)
    dead = not any(alive(p) for p in pids)
    if dead:
        SPOOL_LOG.append(discard_spool())
    import subprocess  # after the kill: nothing may delay or prevent it
    unit_killed = False
    try:
        unit_killed = subprocess.run(["systemctl", "--user", "kill", "--signal=SIGKILL", UNIT],
                                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL, timeout=3).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        pass
    watch = pids or ([main_pid] if main_pid > 1 else [])
    deadline = time.monotonic() + 0.5
    while any(alive(p) for p in watch) and time.monotonic() < deadline:
        time.sleep(0.01)
    killed_main = main_pid > 1 and unit_killed
    # With a daemon found, rc 0 means voxtype.service was active, so that daemon was its process.
    restarts = restarts or (unit_killed if pids else killed_main)
    if any(alive(p) for p in watch):
        return "failed", restarts
    SPOOL_LOG.append(discard_spool())
    return ("stopped" if pids or killed_main else "none"), restarts


def unit_main_pid():
    """voxtype.service's MainPID (0 when it has none, e.g. waiting to restart; 0 on any error)."""
    import subprocess
    try:
        r = subprocess.run(["systemctl", "--user", "show", UNIT, "-p", "MainPID", "--value"],
                           stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=3)
    except (OSError, subprocess.TimeoutExpired):
        return 0
    v = r.stdout.strip() if r.returncode == 0 else ""
    return int(v) if v.isdigit() else 0


def stamp_path():
    """In the service's own RuntimeDirectory= (its only writable place), else %t/amd-npu-meeting-guard/."""
    base = (os.environ.get("RUNTIME_DIRECTORY") or "").split(":")[0]
    if not base:
        base = os.path.join(runtime_dir(), "amd-npu-meeting-guard")
        os.makedirs(base, mode=0o700, exist_ok=True)
    return os.path.join(base, "last")


def read_stamp():
    """The last action, or {}: fields epoch, result, owner, id, notified (epoch of the last notice)."""
    try:
        path = stamp_path()
        st = os.lstat(path)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid():
            return {}
        with open(path) as f:
            parts = f.read(256).split()
    except (OSError, UnicodeDecodeError):
        return {}
    if len(parts) not in (5, 6) or not parts[0].isdigit() or not parts[4].isdigit():
        return {}
    return dict(zip(("epoch", "result", "owner", "id", "notified", "kind"), parts))


def write_stamp(result, d, notified):
    """Read by `amd-npu status`: "<epoch> <result> <owner> <meeting id or -> <notified epoch> <kind>"
    (kind meeting or dictation),
    result stopped, failed, halted (Voxtype's service stopped after a repeat) or late (a repeat, but
    too long after the kill to stop the service safely)."""
    tmp = None
    try:
        path = stamp_path()
        tmp = f"{path}.{os.getpid()}.tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            kind = "dictation" if d["kind"] == "dictation" else "meeting"
            f.write(f"{int(time.time())} {result} {d['owner'] or 'none'} {d['id'] or '-'} {notified} {kind}\n")
        os.replace(tmp, path)
    except OSError:
        try:
            if tmp:
                os.unlink(tmp)
        except OSError:
            pass


def notify(summary, body):
    import subprocess
    try:
        subprocess.run(["notify-send", "-u", "critical", "-a", "AMD NPU", summary, body],
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=2)
    except (OSError, subprocess.TimeoutExpired):
        pass


def halt_service():
    """Stops voxtype.service after a repeat kill, so a meeting that auto-record starts again isn't
    killed every 5 s for as long as the call lasts. Right after the SIGKILL the unit waits to
    restart with no process (activating/auto-restart, MainPID 0, tested), so `stop` only cancels
    the restart: it signals nothing and runs nothing. A live main process would get SIGTERM, which
    sends the meeting tail, so with MainPID not 0 it SIGKILLs the cgroup again first and gives up
    if the process stays. The stop is also skipped once HALT_DEADLINE seconds have passed since the
    kill (gate R1): a restart (RestartSec=5) that slipped in between the MainPID read and the stop
    would get that SIGTERM. Returns "halted", "late" (skipped for time) or "failed"."""
    import subprocess

    def systemctl(*args, timeout=5):
        try:
            return subprocess.run(["systemctl", "--user", *args], stdin=subprocess.DEVNULL, capture_output=True,
                                  text=True, timeout=timeout)
        except (OSError, subprocess.TimeoutExpired):
            return None

    deadline = HALT_DEADLINE
    r = systemctl("show", UNIT, "-p", "RestartUSec", "--value")
    restart = parse_timespan(r.stdout) if r is not None and r.returncode == 0 else None
    # Voxtype 1.4's own unit restarts after 1 s (Omarchy's 5 s): stop at most half way to the restart.
    deadline = min(deadline, restart / 2) if restart is not None else min(deadline, 0.5)
    for attempt in range(3):
        r = systemctl("show", UNIT, "-p", "MainPID", "--value")
        if r is None or r.returncode != 0 or not r.stdout.strip().isdigit():
            return "failed"
        if r.stdout.strip() == "0":
            break
        if attempt == 2:
            return "failed"
        systemctl("kill", "--signal=SIGKILL", UNIT)
        time.sleep(0.1)
    if KILLED_AT is None or time.monotonic() - KILLED_AT > deadline:
        return "late"
    r = systemctl("stop", UNIT, timeout=10)
    return "halted" if r is not None and r.returncode == 0 else "failed"


REPEAT_WINDOW = 120  # seconds: a second kill this soon after the last one stops Voxtype's service
HALT_DEADLINE = 2.0  # seconds after the kill at most; less when voxtype.service restarts sooner


def parse_timespan(text):
    """Seconds in a systemd timespan as `systemctl show` prints it ("5s", "1min 30s", "100ms"), or
    None for "infinity", empty or anything else."""
    text = (text or "").strip()
    units = {"us": 1e-6, "ms": 1e-3, "s": 1.0, "min": 60.0, "h": 3600.0}
    parts = re.findall(r"(\d+(?:\.\d+)?)(us|ms|min|s|h)", text)
    if not parts or re.sub(r"(\d+(?:\.\d+)?)(us|ms|min|s|h)|\s", "", text):
        return 0.0 if text == "0" else None
    return sum(float(n) * units[u] for n, u in parts)


SPOOL_DIR = "meeting-spool"


def discard_spool():
    """Voxtype 1.4 mirrors a meeting's untranscribed audio to $XDG_RUNTIME_DIR/voxtype/meeting-spool/
    (up to a chunk plus two pairs) and, when the daemon restarts within 2 minutes of dying, carries
    the meeting on and transcribes that audio FIRST (src/meeting/spool.rs, live.rs; daemon.rs
    start_meeting). After our kill that would hand the killed meeting's audio to whoever holds the
    port then, seconds later, possibly before the guard can react. So once the daemon is dead the
    spool goes, as Voxtype's own `spool::discard` does (remove the folder). Only a real folder of
    this account is removed (rmtree doesn't follow links inside). Returns what happened."""
    path = os.path.join(voxtype_dir(), SPOOL_DIR)
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return "none"
    except OSError:
        return "unreadable"
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
        return "skipped (not a folder of this account)"
    import shutil
    try:
        shutil.rmtree(path)
    except OSError as e:
        return f"failed ({e.strerror})"
    return "removed"


def act(d):
    prev = read_stamp()
    result, restarts = stop_daemon(d["pids"])
    released = "was released" if d.get("phase") == "post" else "is being released"
    why = (f"port {PORT} {released} (amd-npu-proxy.socket stopping)" if d["owner"] == "closing"
           else f"meetings aren't supported with the NPU plugin (port {PORT}: {d['owner'] or 'unknown'})")
    what = (f"dictation state {d['word']!r}" if d["kind"] == "dictation"
            else f"meeting_state {d['kind']} {d['word']!r}")
    log(f"{what}, [whisper] sends here: {d['points']}, {why}; daemon pids {d['pids'] or 'none found'}: {result}")
    if SPOOL_LOG:
        log(f"meeting spool (audio a restarted Voxtype 1.4 would send first): {', '.join(SPOOL_LOG)}")
    if result == "none":
        # The spool was removed too: a daemon that died by itself mid-meeting would otherwise be
        # carried on by its next start, spool first, while the port isn't ours.
        log("no Voxtype daemon is running, so nothing is recording (meeting_state was left by a stopped daemon)")
        return
    now = int(time.time())
    # A meeting cut off by the port's release: a restart within 2 minutes would carry it on (Voxtype
    # 1.4) while the port is gone, only to be killed again, or (1.4.1) fail and leave the meeting
    # stuck "in progress". Dictation can't work without the port anyway. So Voxtype is left stopped
    # until the user starts it, once the port is back. A dictation cut off this way just restarts.
    if result == "stopped" and restarts and d["owner"] == "closing" and d["kind"] != "dictation":
        halt = halt_service()
        if halt == "halted":
            log(f"port {PORT} was released mid-meeting: {UNIT} left stopped so it can't carry the meeting on")
            result = "halted"
        else:
            log(f"port {PORT} was released mid-meeting, but {UNIT} couldn't be left stopped ({halt}); it will restart")
    # The repeat rule is about meetings coming back (auto-record, 1.4's resume): dictation kills
    # neither trigger it nor count towards it.
    repeat = (result == "stopped" and restarts and d["kind"] != "dictation"
              and prev.get("result") in ("stopped", "halted", "late") and prev.get("kind", "meeting") == "meeting"
              and 0 <= now - int(prev["epoch"]) <= REPEAT_WINDOW)
    if repeat:
        halt = halt_service()
        if halt == "halted":
            result = "halted"
            log(f"second kill within {REPEAT_WINDOW} s (a meeting started again after the restart): "
                f"{UNIT} stopped until it's started by hand")
        elif halt == "late":
            result = "late"
            log(f"second kill within {REPEAT_WINDOW} s, but more than {HALT_DEADLINE:g} s had passed since the kill, "
                f"so {UNIT} wasn't stopped (a restarted daemon would get SIGTERM and send its tail); it will restart")
        else:
            log(f"second kill within {REPEAT_WINDOW} s, but {UNIT} couldn't be stopped; it will restart")
    last = int(prev.get("notified", 0))
    if result == "stopped" and 0 <= now - last < NOTIFY_EVERY:  # at most one notice a minute
        write_stamp(result, d, last)
        return
    write_stamp(result, d, now)
    if result == "failed":
        notify("Meeting audio at risk",
               "Voxtype started a meeting, which the NPU plugin can't support (it can't verify who receives "
               "meeting audio), and amd-npu couldn't stop it. Stop it now: "
               f"systemctl --user kill --signal=SIGKILL {UNIT} ('voxtype meeting stop' would send "
               "the rest). Then turn meetings off in Voxtype.")
        return
    mid = d["id"] or "<id>"
    finish = (f" If Voxtype then says a meeting didn't finish, don't press Finish (it would send any kept audio); "
              f"delete it instead: voxtype meeting recover --discard {mid}")
    if d["owner"] == "closing":
        if d["kind"] == "dictation":
            notify("Dictation stopped",
                   "amd-npu's port 52625 was being released (amd-npu-proxy.socket stopping) during a dictation, "
                   "so Voxtype was stopped first: the recording wasn't sent. It restarts in a few seconds; "
                   "run 'amd-npu enable' before you dictate again.")
        elif result == "halted":
            notify("Voxtype stopped",
                   "Port 52625 was released mid-meeting; Voxtype was stopped first (nothing more was sent) and "
                   "left stopped so it can't carry the meeting on. Voxtype meetings aren't supported with the NPU "
                   "plugin: turn them off in Voxtype, run 'amd-npu enable', then "
                   f"systemctl --user start voxtype.{finish}")
        else:
            notify("Voxtype stopped",
                   "Port 52625 was being released mid-meeting, so Voxtype was stopped first: nothing more was "
                   "sent. It restarts in a few seconds. Voxtype meetings aren't supported with the NPU plugin: "
                   f"turn them off in Voxtype.{finish}")
        return
    first = "Voxtype meetings aren't supported with the NPU plugin (it can't verify who receives meeting audio)."
    stopped = ("The meeting was stopped before its first chunk was due."
               if d["kind"] == "starting" or d["word"] == "recording" else "The meeting was stopped at once.")
    fix = "Turn meetings off in Voxtype (or run 'amd-npu enable'), or switch Voxtype to its CPU model first (amd-npu release)."
    if result == "halted":
        notify("Voxtype stopped",
               f"{first} A meeting started again after Voxtype's restart and was stopped a second time, so "
               f"Voxtype is now stopped (dictation too). {fix} Then start it again: systemctl --user start voxtype.{finish}")
        return
    restart = " Voxtype restarts in a few seconds." if restarts else ""
    if result == "late":
        restart = (" This was the second time in 2 minutes, but Voxtype couldn't be left stopped safely, so it "
                   "restarts in a few seconds and a meeting may start again (the guard stops it again): end the call or turn "
                   "auto-record off.")
    notify("Meeting stopped", f"{first} {stopped} {fix}{restart}{finish}")


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if not os.environ.get("XDG_RUNTIME_DIR"):
        log("XDG_RUNTIME_DIR isn't set (the user service manager always sets it); not checking /tmp")
        return 0
    if "--socket-stop" in argv or "--socket-stopped" in argv:
        # amd-npu-proxy.socket's ExecStopPre= / ExecStopPost=: one check, no port test.
        try:
            d = evaluate_socket_stop()
            d["phase"] = "post" if "--socket-stopped" in argv else "pre"
        except Exception as e:  # noqa: BLE001 - the port is going: when in doubt, stop Voxtype
            log(f"unexpected error ({type(e).__name__}: {e}); stopping Voxtype before the port goes")
            d = fail_closed()
            d.update(owner="closing", what="a recording", kill=bool(d["pids"]))
        if d["kill"]:
            act(d)
        else:
            log(f"port {PORT} {'being released' if '--socket-stop' in argv else 'released'}: Voxtype is "
                f"{'not running' if not d['pids'] and (d['kind'] in ('active', 'unknown')) else 'idle or not sending here'}; nothing to do")
        return 0
    path = os.path.join(voxtype_dir(), "meeting_state")
    for _ in range(ROUNDS):
        before = snapshot(path)
        try:
            d = evaluate()
        except Exception as e:  # noqa: BLE001 - a bug must not let a foreign listener get audio
            log(f"unexpected error ({type(e).__name__}: {e}); stopping Voxtype (meetings fail closed)")
            d = fail_closed()
        if d["kill"]:
            act(d)
            return 0
        if d.get("refused"):
            log("meeting start requested, but Voxtype's [meeting] enabled is false and unchanged since the "
                "daemon started, so Voxtype refuses it itself; nothing to do")
        elif d["kind"] not in ("missing", "idle"):
            log(f"meeting {d['word'] or d['kind']!r}: port {PORT} is {d['owner']}, [whisper] sends here: "
                f"{d['points'] or '-'}; nothing to do")
        if snapshot(path) == before:
            return 0
    log("meeting_state kept changing; checked it 20 times")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:  # noqa: BLE001 - act() itself failed: say so, never exit silently
        log(f"failed: {type(e).__name__}: {e}")
        sys.exit(0)

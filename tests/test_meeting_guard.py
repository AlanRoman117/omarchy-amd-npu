#!/usr/bin/env python3
"""Tests for lib/meeting-guard.py. Standard library only. Nothing here reads the real port table,
signals a process it didn't start, or calls the real systemctl or notify-send.

Run: python3 -I tests/test_meeting_guard.py        (add -v for names)
     MG_SYSTEMD=1 python3 -I tests/test_meeting_guard.py SystemdPath -v
The SystemdPath tests (opt-in) start a transient path unit + service in your user manager, named
amd-npu-mg-test-<pid>, watching a temp dir under $XDG_RUNTIME_DIR, sandboxed like the real service,
and remove them afterwards. They measure write -> kill decision through the real systemd path.

Safety interlocks (tests/guard_harness.py): os.kill refuses every PID except the stub daemons this
file starts, only those stubs can look like a Voxtype daemon (so the guard's /proc scan can't pick
the real one), the unit the guard kills is renamed to one that doesn't exist, and tests/fakebin
(fake systemctl and notify-send) comes first in PATH.
"""

import contextlib
import importlib.util
import io
import os
import random
import shutil
import signal
import statistics
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import guard_harness  # noqa: E402

GUARD_PATH = os.path.join(ROOT, "lib", "meeting-guard.py")
FAKEBIN = os.path.join(HERE, "fakebin")
STUB = os.path.join(HERE, "stub_daemon.py")
UID = os.getuid()
OURS = 'mode = "remote"\nremote_endpoint = "http://127.0.0.1:52625"\n'


def load_dictation_guard():
    spec = importlib.util.spec_from_file_location("dictation_guard", os.path.join(ROOT, "lib", "dictation-guard.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def tcp_line(addr, state, uid, n=0):
    return f"  {n:3d}: {addr} 00000000:0000 {state} 00000000:00000000 00:00000000 00000000 {uid:5d}        0 {9000 + n} 1 0000000000000000 100 0 0 10 0\n"


HEADER = "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n"
HEADER6 = "  sl  local_address                         remote_address                        st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n"
LOOP = "0100007F:CD91"   # 127.0.0.1:52625
ANY6 = "0" * 32 + ":CD91"  # [::]:52625


class Env:
    """Temp XDG dirs, fake PATH, the guard module with interlocks, and stub daemons."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="mg-test-")
        self.runtime = os.path.join(self.tmp, "run")
        self.vdir = os.path.join(self.runtime, "voxtype")
        self.cfg_home = os.path.join(self.tmp, "config")
        os.makedirs(self.vdir)
        os.makedirs(os.path.join(self.cfg_home, "voxtype"))
        self.tcp = os.path.join(self.tmp, "tcp")
        self.tcp6 = os.path.join(self.tmp, "tcp6")
        self.log = os.path.join(self.tmp, "calls.log")
        self.set_owner("none")
        self.env_patch = {"XDG_RUNTIME_DIR": self.runtime, "XDG_CONFIG_HOME": self.cfg_home,
                          "PATH": FAKEBIN + ":" + os.environ.get("PATH", "/usr/bin"), "FAKE_LOG": self.log,
                          "FAKE_SYSTEMCTL_RC": None, "FAKE_SHOW": None, "VOXTYPE_REMOTE_ENDPOINT": None,
                          "RUNTIME_DIRECTORY": None, "FAKE_MAINPID": None, "FAKE_STOP_RC": None,
                          "FAKE_CHECK_PATH": None, "FAKE_KILL_SLEEP": None, "FAKE_KILL_RECREATE": None,
                          "FAKE_RESTART_USEC": None, "FAKE_SHOW_RC": None}
        self.old_env = {k: os.environ.get(k) for k in self.env_patch}
        for k, v in self.env_patch.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.stubs = []
        self.allowed = set()
        self.guard = guard_harness.load(GUARD_PATH)
        guard_harness.interlock(self.guard, self.allowed, (self.tcp, self.tcp6))
        self.vbin = os.path.join(self.tmp, "vbin")
        os.makedirs(self.vbin)
        os.symlink(os.path.realpath(sys.executable), os.path.join(self.vbin, "voxtype"))
        self.err = io.StringIO()
        self.stamp = os.path.join(self.runtime, "amd-npu-meeting-guard", "last")

    def tearDown(self):
        os.kill = guard_harness.REAL_KILL
        signal.pidfd_send_signal = guard_harness.REAL_PIDFD_SEND_SIGNAL
        for p in self.stubs:
            if p.poll() is None:
                os.kill(p.pid, 9)  # our own stub
            p.wait()
            for pipe in (p.stdin, p.stdout):
                if pipe:
                    with contextlib.suppress(OSError):
                        pipe.close()
        for k, v in self.old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self.tmp, ignore_errors=True)

    # --- inputs
    def set_owner(self, owner, extra=""):
        lines = {"own": tcp_line(LOOP, "0A", UID), "other": tcp_line(LOOP, "0A", 1001), "none": "",
                 "both": tcp_line(LOOP, "0A", UID) + tcp_line(ANY6, "0A", 1001, 1)}[owner]
        with open(self.tcp, "w") as f:
            f.write(HEADER + (lines if owner != "both" else lines.splitlines(True)[0]) + extra)
        with open(self.tcp6, "w") as f:
            f.write(HEADER6 + (lines.splitlines(True)[1] if owner == "both" else ""))

    def write_state(self, data):
        with open(os.path.join(self.vdir, "meeting_state"), "wb") as f:
            f.write(data)

    def write_config(self, whisper_body, extra=""):
        with open(os.path.join(self.cfg_home, "voxtype", "config.toml"), "w") as f:
            f.write(f"{extra}[whisper]\n{whisper_body}\n[meeting]\nenabled = true\n")

    def start_stub(self, *args, pidfile=True, allow=True):
        argv = [os.path.join(self.vbin, "voxtype"), "-I", STUB, "daemon", *args]
        if not pidfile:
            argv.append("--no-pidfile")
        p = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                             env=dict(os.environ))
        assert p.stdout.readline().strip() == "ready"
        self.stubs.append(p)
        if allow:
            self.allow(p.pid)
        return p

    def allow(self, pid):
        self.allowed.add(pid)

    def calls(self):
        try:
            with open(self.log) as f:
                return f.read()
        except FileNotFoundError:
            return ""

    def run_main(self):
        with contextlib.redirect_stderr(self.err):
            return self.guard.main()


class Decisions(Env, unittest.TestCase):
    """Every combination of meeting state, points-here and port owner."""

    STATES = [
        ("missing", None, "missing"),
        ("idle", b"idle", "idle"),
        ("recording", b"recording\n3f2a-11", "active"),
        ("recording no id", b"recording", "active"),
        ("paused", b"paused\n3f2a-11", "active"),
        ("finalizing", b"finalizing\n3f2a-11", "active"),
        ("upper case", b"RECORDING\n3f2a", "active"),
        ("empty", b"", "unknown"),
        ("garbage", b"\x00\xff\xfe garbage", "unknown"),
        ("unknown word", b"stopped\n3f2a", "unknown"),
        ("json", b'{"state": "recording"}', "unknown"),
        ("too long", b"recording\n" + b"x" * 5000, "unknown"),
        ("not utf-8", b"recording\xff\n", "unknown"),
        ("a directory", "dir", "unknown"),
        ("a fifo (must not hang)", "fifo", "unknown"),
    ]

    def put(self, data):
        path = os.path.join(self.vdir, "meeting_state")
        if data is None:
            return
        if data == "dir":
            os.mkdir(path)
        elif data == "fifo":
            os.mkfifo(path)
        else:
            self.write_state(data)

    def test_read_state_kinds(self):
        for name, data, kind in self.STATES:
            with self.subTest(name):
                shutil.rmtree(self.vdir)
                os.makedirs(self.vdir)
                self.put(data)
                got = self.guard.read_state(os.path.join(self.vdir, "meeting_state"))
                self.assertEqual(got[0], kind)

    def test_matrix(self):
        n = 0
        for name, data, kind in self.STATES:
            for points in ("yes", "no", "unknown"):
                for owner in ("own", "other", "none"):
                    with self.subTest(state=name, points=points, owner=owner):
                        shutil.rmtree(self.vdir)
                        os.makedirs(self.vdir)
                        self.put(data)
                        self.guard.port_owner = lambda o=owner: o
                        self.guard.points_here = lambda pids, start, p=points: p
                        self.guard.find_daemon = lambda: ([], None)
                        d = self.guard.evaluate()
                        # 0.15.2: meetings fail closed, whoever holds the port
                        want = kind in ("active", "unknown") and points != "no"
                        self.assertEqual(d["kill"], want)
                        n += 1
        self.assertEqual(n, len(self.STATES) * 9)

    def test_meeting_id_is_sanitised(self):
        self.write_state(b"recording\n$(touch /tmp/x); rm -rf ~")
        self.assertIsNone(self.guard.read_state(os.path.join(self.vdir, "meeting_state"))[2])
        self.write_state(b"recording\n0193f2a1-7c3e-7d5b-9f00-1a2b3c4d5e6f")
        self.assertEqual(self.guard.read_state(os.path.join(self.vdir, "meeting_state"))[2],
                         "0193f2a1-7c3e-7d5b-9f00-1a2b3c4d5e6f")

    def test_fuzz_state_never_raises_and_only_idle_spares(self):
        rng = random.Random(1234)
        self.guard.port_owner = lambda: "own"
        self.guard.points_here = lambda pids, start: "yes"
        self.guard.find_daemon = lambda: ([], None)
        for _ in range(500):
            data = bytes(rng.randrange(256) for _ in range(rng.randrange(0, 64)))
            if rng.random() < 0.3:
                data = rng.choice([b"recording", b"paused", b"idle", b"finalizing"]) + data
            self.write_state(data)
            kind = self.guard.read_state(os.path.join(self.vdir, "meeting_state"))[0]
            self.assertIn(kind, ("idle", "active", "unknown"))
            self.assertEqual(self.guard.evaluate()["kill"], kind != "idle")


class PortOwner(Env, unittest.TestCase):
    def test_owners(self):
        for owner, want in (("own", "own"), ("other", "other"), ("none", "none"), ("both", "other")):
            with self.subTest(owner):
                self.set_owner(owner)
                self.assertEqual(self.guard.port_owner(), want)

    def test_ignores_other_ports_states_and_garbage(self):
        extra = (tcp_line("0100007F:CD92", "0A", 1001, 5)          # 52626
                 + tcp_line(LOOP, "01", 1001, 6)                    # established, not a listener
                 + tcp_line("0200007F:CD91", "0A", 1001, 7)         # 127.0.0.2 doesn't get our traffic
                 + "garbage line\n\n  9: short\n")
        self.set_owner("own", extra)
        self.assertEqual(self.guard.port_owner(), "own")

    def test_every_catching_address(self):
        for addr in ("00000000:CD91", "0" * 32 + ":CD91", "0" * 24 + "01000000:CD91",
                     "0" * 16 + "FFFF0000" + "0100007F:CD91"):
            with self.subTest(addr):
                with open(self.tcp, "w") as f:
                    f.write(HEADER)
                with open(self.tcp6, "w") as f:
                    f.write(HEADER6 + tcp_line(addr, "0A", 1001))
                self.assertEqual(self.guard.port_owner(), "other")

    def test_unreadable_tables_are_none(self):
        self.guard.PROC_NET = (os.path.join(self.tmp, "missing"), self.vdir)  # missing file, a directory
        self.assertEqual(self.guard.port_owner(), "none")

    def test_same_answers_as_the_dictation_guard(self):
        dg = load_dictation_guard()
        real_open = open

        def redirected(path, *a, **k):
            return real_open({"/proc/net/tcp": self.tcp, "/proc/net/tcp6": self.tcp6}.get(path, path), *a, **k)
        dg.open = redirected  # module global shadows the builtin for dictation-guard only
        for owner in ("own", "other", "none", "both"):
            for extra in ("", tcp_line("00000000:CD91", "0A", 1001, 4), tcp_line(LOOP, "01", 1001, 5)):
                with self.subTest(owner=owner, extra=extra[:20]):
                    self.set_owner(owner, extra)
                    self.assertEqual(self.guard.port_owner(), dg.port_owner())


class PointsHere(Env, unittest.TestCase):
    YES = [
        OURS,
        'mode = "remote"\nremote_endpoint = "http://127.0.0.1:52625/"',
        'mode = "remote"\nremote_endpoint = "http://localhost:52625"',
        'mode = "remote"\nremote_endpoint = "http://LOCALHOST:52625"',
        'mode = "remote"\nremote_endpoint = "http://[::1]:52625"',
        'mode = "remote"\nremote_endpoint = "https://127.0.0.1:52625"',
        'mode = "remote"\nremote_endpoint = "http://127.0.0.1:52625/v1"',
        'mode = "Remote"\nremote_endpoint = "http://127.0.0.1:52625"',
        'backend = "remote"\nremote_endpoint = "http://127.0.0.1:52625"',
        'mode = "remote"\nremote_endpoint = "http://127.0.0.2:52625"',
        'mode = "remote"\nremote_endpoint = "http://0.0.0.0:52625"',
        'mode = "remote"\nremote_endpoint = "http://127.1:52625"',
        'mode = "remote"\nremote_endpoint = "http://[::ffff:127.0.0.1]:52625"',
        'mode = "remote"\nremote_endpoint = "http://my-hosts-alias:52625/"',
        'mode = "remote"\nremote_endpoint = "http://[::]:52625"',
        'mode = "remote"\nremote_endpoint = "http://[::ffff:127.9.9.9]:52625"',
    ]
    NO = [
        'mode = "local"\nremote_endpoint = "http://127.0.0.1:52625"',
        "",
        'mode = "remote"\nremote_endpoint = "http://127.0.0.1:52626"',
        'mode = "remote"\nremote_endpoint = "https://api.example.com"',
        'mode = "remote"\nremote_endpoint = "http://127.0.0.1:5262"',
        'mode = "remote"\nremote_endpoint = "ftp://127.0.0.1:52625"',
        'mode = "remote"\nremote_endpoint = "http://127.0.0.1:99999"',
        'mode = "remote"\nremote_endpoint = "http://192.168.1.5:52625"',
        'mode = "remote"\nremote_endpoint = "http://[2001:db8::1]:52625"',
        'mode = "remote"\nremote_endpoint = "http://[::ffff:10.0.0.1]:52625"',
        'mode = "remote"\nremote_endpoint = "http://8.8.8.8:52625"',
        'mode = "remote"',
    ]

    def test_yes(self):
        for body in self.YES:
            with self.subTest(body):
                self.write_config(body)
                self.assertEqual(self.guard.points_here([], None), "yes")

    def test_no_without_a_daemon(self):
        for body in self.NO:
            with self.subTest(body):
                self.write_config(body)
                self.assertEqual(self.guard.points_here([], None), "no")

    def test_unknown_config(self):
        path = os.path.join(self.cfg_home, "voxtype", "config.toml")
        cases = {"bad toml": "[whisper\nmode = remote", "whisper not a table": "whisper = 3\n",
                 "mode not a string": "[whisper]\nmode = 1\n", "endpoint not a string": "[whisper]\nmode = \"remote\"\nremote_endpoint = 5\n"}
        for name, text in cases.items():
            with self.subTest(name):
                with open(path, "w") as f:
                    f.write(text)
                self.assertEqual(self.guard.points_here([], None), "unknown")
        os.unlink(path)
        self.assertEqual(self.guard.points_here([], None), "unknown")  # missing while a meeting runs

    def test_superset_of_the_dictation_guard(self):
        dg = load_dictation_guard()
        for body in self.YES + self.NO:
            with self.subTest(body):
                self.write_config(body)
                if dg.voxtype_sends_here():
                    self.assertEqual(self.guard.points_here([], None), "yes")

    def daemon_no(self, **env_facts):
        """A "no" config with a live stub daemon started after the config was written."""
        self.write_config('mode = "local"')
        time.sleep(0.02)
        stub = self.start_stub(*env_facts.pop("args", ()))
        start_ns = os.stat(os.path.join(self.vdir, "pid")).st_mtime_ns
        return stub, start_ns

    def test_no_with_daemon_started_after_the_config(self):
        stub, start_ns = self.daemon_no()
        self.guard.daemon_env = lambda pid: (None, True)
        self.assertEqual(self.guard.points_here([stub.pid], start_ns), "no")

    def test_unknown_when_config_changed_after_daemon_start(self):
        stub, start_ns = self.daemon_no()
        self.guard.daemon_env = lambda pid: (None, True)
        time.sleep(0.02)
        self.write_config('mode = "local"')
        self.assertEqual(self.guard.points_here([stub.pid], start_ns), "unknown")
        self.assertEqual(self.guard.points_here([stub.pid], None), "unknown")

    def test_unknown_when_daemon_runs_with_another_config(self):
        stub, start_ns = self.daemon_no(args=("-c", "/elsewhere.toml"))
        self.guard.daemon_env = lambda pid: (None, True)
        self.assertEqual(self.guard.points_here([stub.pid], start_ns), "unknown")

    def test_env_override(self):
        stub, start_ns = self.daemon_no()
        self.write_config('mode = "remote"\nremote_endpoint = "https://api.example.com"')
        os.utime(os.path.join(self.vdir, "pid"))  # daemon "started" after this config
        start_ns = os.stat(os.path.join(self.vdir, "pid")).st_mtime_ns
        self.guard.daemon_env = lambda pid: ("http://127.0.0.1:52625", True)
        self.assertEqual(self.guard.points_here([stub.pid], start_ns), "yes")
        self.guard.daemon_env = lambda pid: (None, False)  # another XDG_CONFIG_HOME
        self.assertEqual(self.guard.points_here([stub.pid], start_ns), "unknown")
        self.guard.daemon_env = lambda pid: None  # can't tell
        self.assertEqual(self.guard.points_here([stub.pid], start_ns), "unknown")

    def test_daemon_env_from_systemd_when_environ_is_unreadable(self):
        stub, _ = self.daemon_no()
        self.guard.daemon_environ = lambda pid: None
        self.guard.in_voxtype_service = lambda pid: False
        self.assertIsNone(self.guard.daemon_env(stub.pid))  # not a service: can't ask systemd
        self.guard.in_voxtype_service = lambda pid: True
        self.assertEqual(self.guard.daemon_env(stub.pid), (None, True))
        os.environ["FAKE_SHOW"] = "Environment=VOXTYPE_REMOTE_ENDPOINT=http://127.0.0.1:52625\nEnvironmentFiles=\nUnsetEnvironment="
        self.assertIsNone(self.guard.daemon_env(stub.pid))
        envfile = os.path.join(self.tmp, "vox.env")
        with open(envfile, "w") as f:
            f.write("XDG_CONFIG_HOME=/other\n")
        os.environ["FAKE_SHOW"] = f"Environment=\nEnvironmentFiles={envfile} (ignore_errors=yes)\nUnsetEnvironment="
        self.assertIsNone(self.guard.daemon_env(stub.pid))
        os.environ["FAKE_SHOW"] = f"Environment=\nEnvironmentFiles={envfile}.missing (ignore_errors=yes)\nUnsetEnvironment="
        self.assertEqual(self.guard.daemon_env(stub.pid), (None, True))
        os.environ["FAKE_SHOW_RC"] = "1"
        try:
            self.assertIsNone(self.guard.daemon_env(stub.pid))
        finally:
            os.environ.pop("FAKE_SHOW_RC")

    def test_daemon_environ_readable_directly(self):
        os.environ["VOXTYPE_REMOTE_ENDPOINT"] = "http://localhost:52625"
        try:
            stub = self.start_stub()
        finally:
            os.environ.pop("VOXTYPE_REMOTE_ENDPOINT")
        env = self.guard.daemon_environ(stub.pid)
        if env is None:
            self.skipTest("this sandbox can't read a child's /proc/<pid>/environ")
        self.assertEqual(self.guard.daemon_env(stub.pid), ("http://localhost:52625", True))


class Daemon(Env, unittest.TestCase):
    def test_pid_file(self):
        stub = self.start_stub()
        pids, start = self.guard.find_daemon()
        self.assertEqual(pids, [stub.pid])
        self.assertIsNotNone(start)

    def test_scan_when_pid_file_missing(self):
        stub = self.start_stub(pidfile=False)
        self.assertEqual(self.guard.find_daemon(), ([stub.pid], None))

    def test_scan_needs_daemon_argument(self):
        p = subprocess.Popen([os.path.join(self.vbin, "voxtype"), "-I", "-c", "import time; time.sleep(30)", "status"])
        self.stubs.append(p)
        self.allow(p.pid)
        time.sleep(0.1)
        self.assertEqual(self.guard.find_daemon(), ([], None))

    def test_stale_pid_file(self):
        stub = self.start_stub()
        stub.kill()
        stub.wait()
        self.assertEqual(self.guard.find_daemon(), ([], None))

    def test_pid_file_garbage(self):
        stub = self.start_stub(pidfile=False)
        for text in ("", "abc", "-1", "1", "999999999999", "12 34"):
            with self.subTest(text):
                with open(os.path.join(self.vdir, "pid"), "w") as f:
                    f.write(text)
                self.assertEqual(self.guard.find_daemon()[0], [stub.pid])  # falls back to the scan

    def test_not_voxtype(self):
        p = subprocess.Popen([sys.executable, "-I", "-c", "import time; time.sleep(30)", "daemon"])
        self.stubs.append(p)
        self.allow(p.pid)
        with open(os.path.join(self.vdir, "pid"), "w") as f:
            f.write(str(p.pid))
        time.sleep(0.1)
        self.assertEqual(self.guard.find_daemon(), ([], None))


class Actions(Env, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.write_config(OURS)

    def test_kills_and_notifies(self):
        stub = self.start_stub()
        self.write_state(b"recording\n3f2a-11")
        self.assertEqual(self.run_main(), 0)
        self.assertIsNotNone(stub.wait(timeout=2))
        calls = self.calls()
        self.assertIn("systemctl --user kill --signal=SIGKILL amd-npu-meeting-guard-test-nonexistent.service", calls)
        self.assertIn("Meeting stopped", calls)
        self.assertIn("voxtype meeting recover --discard 3f2a-11", calls)
        self.assertIn("Voxtype meetings aren't supported with the NPU plugin (it can't verify who receives meeting "
                      "audio). The meeting was stopped before its first chunk was due. Turn meetings off in Voxtype "
                      "(or run 'amd-npu enable'), or switch Voxtype to its CPU model first (amd-npu release).", calls)
        self.assertIn("don't press Finish", calls)
        self.assertNotIn("systemctl --user stop", calls)  # a first kill never stops the service
        with open(self.stamp) as f:
            parts = f.read().split()
        self.assertEqual(len(parts), 6)
        self.assertTrue(parts[0].isdigit() and parts[4].isdigit())
        self.assertEqual(parts[1:4], ["stopped", "none", "3f2a-11"])
        self.assertEqual(parts[5], "meeting")

    def test_other_account_wording(self):
        self.set_owner("other")
        stub = self.start_stub()
        self.write_state(b"paused\nabc")
        self.run_main()
        stub.wait(timeout=2)
        self.assertIn("Voxtype meetings aren't supported with the NPU plugin", self.calls())
        self.assertIn("The meeting was stopped at once.", self.calls())  # paused: not "before any audio"

    def test_own_port_still_kills(self):
        """0.15.2: meetings fail closed even with our own port held (HANCORE's review of 0.15.1)."""
        self.set_owner("own")
        stub = self.start_stub()
        self.write_state(b"recording\nabc")
        self.run_main()
        self.assertEqual(stub.wait(timeout=2), -9)
        self.assertIn("meetings aren't supported with the NPU plugin (port 52625: own)", self.err.getvalue())
        with open(self.stamp) as f:
            self.assertEqual(f.read().split()[2], "own")

    def test_start_trigger_kills_before_the_meeting_is_built(self):
        """Voxtype 1.4 keeps meeting_start until the meeting records: a start is caught on the trigger."""
        for owner in ("own", "other", "none"):
            with self.subTest(owner):
                self.set_owner(owner)
                stub = self.start_stub()
                with open(os.path.join(self.vdir, "meeting_start"), "w") as f:
                    f.write("Standup")
                self.run_main()
                self.assertEqual(stub.wait(timeout=2), -9)
                os.unlink(os.path.join(self.vdir, "meeting_start"))
        self.assertIn("meeting_state starting 'meeting_start'", self.err.getvalue())
        self.assertIn("The meeting was stopped before its first chunk was due.", self.calls())

    def r1_setup(self, meeting_lines):
        """A config with the given [meeting] lines, written before the stub daemon starts."""
        with open(os.path.join(self.cfg_home, "voxtype", "config.toml"), "w") as f:
            f.write("[whisper]\n" + OURS + "\n[meeting]\n" + meeting_lines)
        time.sleep(0.02)
        stub = self.start_stub()
        open(os.path.join(self.vdir, "meeting_start"), "w").close()
        self.guard.daemon_env = lambda pid: (None, True)
        return stub

    def test_r1_trigger_spared_when_the_daemon_refuses_meetings(self):
        for lines in ("enabled = false\n", ""):  # false, or unset (Voxtype's default)
            with self.subTest(lines=lines):
                stub = self.r1_setup(lines)
                self.run_main()
                time.sleep(0.1)
                self.assertIsNone(stub.poll())
                self.assertIn("Voxtype refuses it itself", self.err.getvalue())
                os.kill(stub.pid, 9)
                stub.wait()
                os.unlink(os.path.join(self.vdir, "meeting_start"))

    def test_r1_any_doubt_still_kills(self):
        cases = {
            "enabled = true": lambda: None,
            "config edited after the daemon started": lambda: os.utime(os.path.join(self.cfg_home, "voxtype", "config.toml")),
            "daemon on another config": "args",
            "daemon environment unknown": "env",
            "a non-bool value": "bad",
        }
        for name, how in cases.items():
            with self.subTest(name):
                lines = "enabled = true\n" if name == "enabled = true" else ('enabled = "no"\n' if how == "bad" else "enabled = false\n")
                if how == "args":
                    with open(os.path.join(self.cfg_home, "voxtype", "config.toml"), "w") as f:
                        f.write("[whisper]\n" + OURS + "\n[meeting]\n" + lines)
                    time.sleep(0.02)
                    stub = self.start_stub("-c", "/elsewhere.toml")
                    open(os.path.join(self.vdir, "meeting_start"), "w").close()
                    self.guard.daemon_env = lambda pid: (None, True)
                else:
                    stub = self.r1_setup(lines)
                    if callable(how):
                        time.sleep(0.02)
                        how()
                    if how == "env":
                        self.guard.daemon_env = lambda pid: None
                self.run_main()
                self.assertEqual(stub.wait(timeout=2), -9)
                os.unlink(os.path.join(self.vdir, "meeting_start"))

    def test_r1_never_spares_a_recording_meeting(self):
        stub = self.r1_setup("enabled = false\n")
        os.unlink(os.path.join(self.vdir, "meeting_start"))
        self.write_state(b"recording\nabc")  # it is recording: the daemon didn't refuse
        self.run_main()
        self.assertEqual(stub.wait(timeout=2), -9)

    def test_start_trigger_not_pointed_here_does_nothing(self):
        self.write_config('mode = "local"')
        time.sleep(0.02)
        stub = self.start_stub()
        open(os.path.join(self.vdir, "meeting_start"), "w").close()
        self.guard.daemon_env = lambda pid: (None, True)
        self.run_main()
        time.sleep(0.1)
        self.assertIsNone(stub.poll())

    def test_trigger_written_during_the_run_is_checked(self):
        stub = self.start_stub()
        self.write_state(b"idle")
        real = self.guard.evaluate
        rounds = []

        def evaluate_then_trigger():
            d = real()
            if not rounds:
                open(os.path.join(self.vdir, "meeting_start"), "w").close()  # lands after our check
            rounds.append(d["kill"])
            return d
        self.guard.evaluate = evaluate_then_trigger
        self.run_main()
        self.assertEqual(stub.wait(timeout=2), -9)
        self.assertEqual(rounds, [False, True])  # the re-read saw the trigger

    def test_not_pointed_here_does_nothing(self):
        self.write_config('mode = "local"')
        time.sleep(0.02)
        stub = self.start_stub()
        self.write_state(b"recording\nabc")
        self.guard.daemon_env = lambda pid: (None, True)
        self.run_main()
        time.sleep(0.1)
        self.assertIsNone(stub.poll())
        self.assertNotIn("kill", self.calls())

    def test_rate_limit(self):
        os.environ["FAKE_SYSTEMCTL_RC"] = "1"  # not run as voxtype.service: no restart, so no repeat stop
        for i in range(3):
            stub = self.start_stub()
            self.write_state(b"recording\nabc")
            self.run_main()
            stub.wait(timeout=2)
        self.assertEqual(self.calls().count("notify-send"), 1)
        self.assertEqual(self.calls().count("systemctl --user kill"), 3)
        # a minute later the next one is shown again
        path = self.stamp
        with open(path) as f:
            parts = f.read().split()
        parts[4] = str(int(parts[4]) - 61)
        with open(path, "w") as f:
            f.write(" ".join(parts) + "\n")
        stub = self.start_stub()
        self.write_state(b"recording\nabc")
        self.run_main()
        stub.wait(timeout=2)
        self.assertEqual(self.calls().count("notify-send"), 2)

    def test_pidfd_kill_rechecks_the_start_time(self):
        stub = self.start_stub()
        real = self.guard.proc_starttime(stub.pid)
        self.guard.SEEN[stub.pid] = real + 1  # as if the PID now belonged to another process
        self.guard.kill_exact(stub.pid)
        time.sleep(0.1)
        self.assertIsNone(stub.poll())
        self.guard.SEEN[stub.pid] = real
        self.guard.kill_exact(stub.pid)
        self.assertEqual(stub.wait(timeout=2), -9)

    def test_pidfd_kill_refuses_a_process_that_is_not_voxtype(self):
        p = subprocess.Popen([sys.executable, "-I", "-c", "import time; time.sleep(30)"])
        self.stubs.append(p)
        self.allow(p.pid)  # the interlock would allow it: kill_exact itself must refuse
        self.guard.SEEN[p.pid] = self.guard.proc_starttime(p.pid)
        self.guard.kill_exact(p.pid)
        time.sleep(0.1)
        self.assertIsNone(p.poll())

    def test_kill_without_pidfd_falls_back_to_checked_os_kill(self):
        stub = self.start_stub()
        self.guard.find_daemon()  # records the start time
        real_open = os.pidfd_open

        def no_pidfd(pid, flags=0):
            raise OSError(38, "Function not implemented")
        os.pidfd_open = no_pidfd
        try:
            self.guard.kill_exact(stub.pid)
        finally:
            os.pidfd_open = real_open
        self.assertEqual(stub.wait(timeout=2), -9)

    def test_start_time_from_proc(self):
        t0 = time.time_ns()
        stub = self.start_stub()
        t1 = time.time_ns()
        start = self.guard.proc_start_ns(stub.pid)
        self.assertLessEqual(start, t1)
        self.assertGreater(start, t0 - 50_000_000)  # truncated to the 10 ms tick, so it errs early
        pids, start_ns = self.guard.find_daemon()
        self.assertLessEqual(start_ns, os.stat(os.path.join(self.vdir, "pid")).st_mtime_ns)
        self.assertLessEqual(start_ns, start + 1_000_000)  # the boot offset is read anew each call

    def test_no_runtime_dir_does_nothing(self):
        stub = self.start_stub()
        self.write_state(b"recording\nabc")
        os.environ.pop("XDG_RUNTIME_DIR")
        try:
            self.assertEqual(self.run_main(), 0)
        finally:
            os.environ["XDG_RUNTIME_DIR"] = self.runtime
        time.sleep(0.1)
        self.assertIsNone(stub.poll())
        self.assertEqual(self.calls(), "")
        self.assertIn("XDG_RUNTIME_DIR isn't set", self.err.getvalue())

    def test_garbage_stamp_still_notifies(self):
        os.makedirs(os.path.dirname(self.stamp), exist_ok=True)
        with open(self.stamp, "w") as f:
            f.write("x[$(id)] stopped none - 9999999999\n")
        stub = self.start_stub()
        self.write_state(b"recording\nabc")
        self.run_main()
        stub.wait(timeout=2)
        self.assertEqual(self.calls().count("notify-send"), 1)

    def test_failed_kill_always_notifies(self):
        stub = self.start_stub(allow=False)  # the interlock refuses the signal: the stub survives
        self.guard.find_daemon = lambda: ([stub.pid], None)
        for _ in range(2):
            self.write_state(b"recording\nabc")
            self.run_main()
        self.assertIsNone(stub.poll())
        self.assertEqual(self.calls().count("Meeting audio at risk"), 2)

    def test_stale_state_without_daemon(self):
        stub = self.start_stub()
        self.write_state(b"recording\nabc")
        stub.kill()
        stub.wait()
        os.environ["FAKE_SYSTEMCTL_RC"] = "1"  # voxtype.service isn't running either
        self.run_main()
        self.assertNotIn("notify-send", self.calls())
        self.assertFalse(os.path.exists(self.stamp))
        self.assertIn("left by a stopped daemon", self.err.getvalue())

    def test_stale_finalizing_with_systemd_unit_active(self):
        # No daemon found in /proc, but systemd still has a main process: the cgroup kill counts.
        with open("/proc/sys/kernel/pid_max") as f:
            os.environ["FAKE_MAINPID"] = str(int(f.read()) + 1)  # never a live process
        self.write_state(b"finalizing\nabc")
        self.run_main()
        self.assertIn("Meeting stopped", self.calls())

    def test_exception_fails_closed(self):
        stub = self.start_stub()
        self.write_state(b"idle")

        def boom(path):
            raise RuntimeError("simulated bug")
        self.guard.read_state = boom
        self.run_main()
        stub.wait(timeout=2)
        self.assertIn("stopping Voxtype (meetings fail closed)", self.err.getvalue())

    def test_exception_with_own_port_kills_too(self):
        self.set_owner("own")
        stub = self.start_stub()

        def boom(path):
            raise RuntimeError("simulated bug")
        self.guard.read_state = boom
        self.run_main()
        self.assertEqual(stub.wait(timeout=2), -9)

    def test_change_during_the_run_is_checked(self):
        stub = self.start_stub()
        self.write_state(b"idle")
        real = self.guard.read_state
        calls = []

        def read_then_meeting_starts(path):
            r = real(path)
            if not calls:
                self.write_state(b"recording\nlate")  # lands while the guard runs: systemd won't see it
            calls.append(r[0])
            return r
        self.guard.read_state = read_then_meeting_starts
        self.run_main()
        stub.wait(timeout=2)
        self.assertEqual(calls, ["idle", "active"])

    def test_missing_state_does_nothing(self):
        stub = self.start_stub()
        self.run_main()
        time.sleep(0.1)
        self.assertIsNone(stub.poll())
        self.assertEqual(self.calls(), "")


class Repeat(Env, unittest.TestCase):
    """C1: a second kill within 2 minutes stops voxtype.service (auto-record restarting a meeting)."""

    def setUp(self):
        super().setUp()
        self.write_config(OURS)

    def kill_once(self, state=b"recording\nabc"):
        stub = self.start_stub()
        self.write_state(state)
        self.run_main()
        stub.wait(timeout=2)

    def stamp_fields(self):
        with open(self.stamp) as f:
            return f.read().split()

    def test_second_kill_stops_the_service(self):
        self.kill_once()
        self.assertNotIn("systemctl --user stop", self.calls())
        self.assertEqual(self.stamp_fields()[1], "stopped")
        self.kill_once()
        calls = self.calls()
        self.assertIn("systemctl --user show amd-npu-meeting-guard-test-nonexistent.service -p MainPID --value", calls)
        self.assertIn("systemctl --user stop amd-npu-meeting-guard-test-nonexistent.service", calls)
        # stop only after the kill: the last kill line comes before the stop
        self.assertLess(calls.rindex("systemctl --user kill"), calls.index("systemctl --user stop"))
        self.assertEqual(self.stamp_fields()[1], "halted")
        self.assertIn("notify-send -u critical -a AMD NPU Voxtype stopped", calls)  # not rate-limited
        self.assertIn("systemctl --user start voxtype", calls)
        self.assertIn("don't press Finish", calls)
        self.assertEqual(calls.count("notify-send"), 2)

    def test_a_kill_after_a_halt_halts_again(self):
        self.kill_once()
        self.kill_once()
        self.kill_once()  # the user started Voxtype again too soon
        self.assertEqual(self.calls().count("systemctl --user stop"), 2)
        self.assertEqual(self.stamp_fields()[1], "halted")

    def test_not_within_two_minutes(self):
        self.kill_once()
        f = self.stamp_fields()
        f[0] = str(int(f[0]) - 121)
        with open(self.stamp, "w") as fh:
            fh.write(" ".join(f) + "\n")
        self.kill_once()
        self.assertNotIn("systemctl --user stop", self.calls())
        self.assertEqual(self.stamp_fields()[1], "stopped")

    def test_never_stops_a_running_main_process(self):
        os.environ["FAKE_MAINPID"] = "4242"  # systemd says a daemon is running: stop would SIGTERM it
        self.kill_once()
        self.kill_once()
        calls = self.calls()
        self.assertNotIn("systemctl --user stop", calls)
        self.assertGreaterEqual(calls.count("systemctl --user kill"), 3)  # it tried the cgroup again first
        self.assertEqual(self.stamp_fields()[1], "stopped")
        self.assertIn("couldn't be stopped; it will restart", self.err.getvalue())

    def test_too_late_to_stop_safely(self):
        self.guard.HALT_DEADLINE = -1  # as if more than 2 s had passed since the kill
        self.kill_once()
        self.kill_once()
        calls = self.calls()
        self.assertIn("MainPID", calls)
        self.assertNotIn("systemctl --user stop", calls)
        self.assertEqual(self.stamp_fields()[1], "late")
        self.assertIn("wasn't stopped (a restarted daemon would get SIGTERM", self.err.getvalue())
        self.assertEqual(calls.count("notify-send"), 2)  # still notified, not rate-limited
        self.assertIn("couldn't be left stopped safely", calls)
        self.guard.HALT_DEADLINE = 2.0
        self.kill_once()  # a late one counts as a previous kill: the next repeat halts
        self.assertEqual(self.stamp_fields()[1], "halted")

    def test_stop_failing_keeps_stopped(self):
        os.environ["FAKE_STOP_RC"] = "1"
        self.kill_once()
        self.kill_once()
        self.assertEqual(self.stamp_fields()[1], "stopped")

    def test_not_a_service_never_stops(self):
        os.environ["FAKE_SYSTEMCTL_RC"] = "1"  # voxtype.service not active; the stub isn't in it
        self.kill_once()
        self.kill_once()
        self.assertNotIn("systemctl --user stop", self.calls())

    def test_a_failed_kill_does_not_count(self):
        stub = self.start_stub(allow=False)
        real_find = self.guard.find_daemon
        self.guard.find_daemon = lambda: ([stub.pid], None)
        self.write_state(b"recording\nabc")
        self.run_main()  # the interlock refuses the signal: "failed"
        self.assertEqual(self.stamp_fields()[1], "failed")
        os.kill = guard_harness.REAL_KILL
        os.kill(stub.pid, 9)
        stub.wait()
        guard_harness.interlock(self.guard, self.allowed, (self.tcp, self.tcp6))
        self.guard.find_daemon = real_find
        self.kill_once()  # a real kill after a failed one is a first kill
        self.assertNotIn("systemctl --user stop", self.calls())


class Voxtype14(Env, unittest.TestCase):
    """0.15.1: Voxtype 1.4's meeting spool and faster restarts."""

    def setUp(self):
        super().setUp()
        self.write_config(OURS)
        self.spool = os.path.join(self.vdir, "meeting-spool")

    def make_spool(self):
        os.makedirs(self.spool)
        for name in ("mic.f32", "loopback.f32", "meeting"):
            with open(os.path.join(self.spool, name), "wb") as f:
                f.write(b"\0" * 64)

    def test_kill_removes_the_spool(self):
        stub = self.start_stub()
        self.make_spool()
        self.write_state(b"recording\nabc")
        self.run_main()
        stub.wait(timeout=2)
        self.assertFalse(os.path.exists(self.spool))
        self.assertIn("meeting spool (audio a restarted Voxtype 1.4 would send first): removed", self.err.getvalue())

    def test_no_kill_keeps_the_spool(self):
        self.write_config('mode = "local"')  # not sending here: nothing to stop
        time.sleep(0.02)
        self.guard.daemon_env = lambda pid: (None, True)
        stub = self.start_stub()
        self.make_spool()
        self.write_state(b"recording\nabc")
        self.run_main()
        self.assertIsNone(stub.poll())
        self.assertTrue(os.path.isfile(os.path.join(self.spool, "mic.f32")))

    def test_a_failed_kill_keeps_the_spool(self):
        stub = self.start_stub(allow=False)
        self.guard.find_daemon = lambda: ([stub.pid], None)
        self.make_spool()
        self.write_state(b"recording\nabc")
        self.run_main()
        self.assertTrue(os.path.isdir(self.spool))  # the daemon still writes it: not ours to touch

    def test_a_symlinked_spool_is_left_alone(self):
        target = os.path.join(self.tmp, "elsewhere")
        os.makedirs(target)
        open(os.path.join(target, "keep"), "w").close()
        os.symlink(target, self.spool)
        self.assertEqual(self.guard.discard_spool(), "skipped (not a folder of this account)")
        self.assertTrue(os.path.exists(os.path.join(target, "keep")))

    def test_no_spool(self):
        self.assertEqual(self.guard.discard_spool(), "none")

    def test_parse_timespan(self):
        for text, want in (("5s", 5.0), ("1s", 1.0), ("100ms", 0.1), ("1min 30s", 90.0), ("500us", 0.0005),
                           ("0", 0.0), ("infinity", None), ("", None), ("5 parsecs", None), ("x[$(id)]", None)):
            with self.subTest(text):
                self.assertEqual(self.guard.parse_timespan(text), want)

    def halt_twice(self):
        for _ in range(2):
            stub = self.start_stub()
            self.write_state(b"recording\nabc")
            self.run_main()
            stub.wait(timeout=2)
        with open(self.stamp) as f:
            return f.read().split()[1]

    def test_restart_after_zero_seconds_is_never_stopped(self):
        os.environ["FAKE_RESTART_USEC"] = "0"
        self.assertEqual(self.halt_twice(), "late")
        self.assertNotIn("systemctl --user stop", self.calls())

    def test_restart_after_one_second_still_halts_in_time(self):
        os.environ["FAKE_RESTART_USEC"] = "1s"  # Voxtype 1.4's packaged unit: deadline 0.5 s
        self.assertEqual(self.halt_twice(), "halted")

    def test_unknown_restart_delay_uses_half_a_second(self):
        os.environ["FAKE_RESTART_USEC"] = "infinity"
        self.assertEqual(self.halt_twice(), "halted")


class SpoolOrder(Env, unittest.TestCase):
    """Gate N1: the spool goes as soon as the daemon is dead, before the (possibly slow) cgroup kill,
    and again after it."""

    def setUp(self):
        super().setUp()
        self.write_config(OURS)
        self.spool = os.path.join(self.vdir, "meeting-spool")
        os.makedirs(self.spool)
        open(os.path.join(self.spool, "mic.f32"), "wb").close()
        os.environ["FAKE_CHECK_PATH"] = self.spool

    def test_spool_gone_before_a_slow_systemctl_kill(self):
        os.environ["FAKE_KILL_SLEEP"] = "1.5"  # longer than Voxtype 1.4's RestartSec=1
        stub = self.start_stub()
        self.write_state(b"recording\nabc")
        t0 = time.monotonic()
        self.run_main()
        stub.wait(timeout=3)
        self.assertGreater(time.monotonic() - t0, 1.4)  # the fake really was slow
        self.assertIn("systemctl kill sees spool: gone", self.calls())
        self.assertFalse(os.path.exists(self.spool))

    def test_spool_written_during_the_cgroup_kill_is_removed_again(self):
        os.environ["FAKE_KILL_RECREATE"] = "1"  # another cgroup process writes it meanwhile
        stub = self.start_stub()
        self.write_state(b"recording\nabc")
        self.run_main()
        stub.wait(timeout=3)
        self.assertIn("systemctl kill sees spool: gone", self.calls())
        self.assertFalse(os.path.exists(self.spool))
        self.assertIn("removed, removed", self.err.getvalue())

    def test_no_daemon_found_still_removes_the_spool(self):
        os.environ["FAKE_SYSTEMCTL_RC"] = "1"
        self.write_state(b"recording\nabc")  # port "none" (setUp): not ours
        self.run_main()
        self.assertFalse(os.path.exists(self.spool))
        self.assertNotIn("notify-send", self.calls())

    def test_a_failed_kill_never_touches_the_spool(self):
        stub = self.start_stub(allow=False)
        self.guard.find_daemon = lambda: ([stub.pid], None)
        self.write_state(b"recording\nabc")
        self.run_main()
        self.assertTrue(os.path.isdir(self.spool))
        self.assertIn("systemctl kill sees spool: present", self.calls())


class SocketStopOrder(Env, unittest.TestCase):
    """Live 2026-12-26: ExecStopPre killed the meeting, then ExecStopPost found no daemon, but
    `systemctl kill` exits 0 for a unit waiting to restart, so it counted a second kill and halted
    with the wrong reason. Both orders, through main()."""

    def setUp(self):
        super().setUp()
        self.write_config(OURS)
        self.set_owner("own")
        with open(os.path.join(self.vdir, "state"), "w") as f:
            f.write("idle")

    def run_mode(self, mode):
        with contextlib.redirect_stderr(self.err):
            return self.guard.main([mode])

    def fields(self):
        with open(self.stamp) as f:
            return f.read().split()

    def test_pre_kills_then_post_finds_nothing(self):
        stub = self.start_stub()
        self.write_state(b"recording\nabc")
        self.run_mode("--socket-stop")
        stub.wait(timeout=2)
        first = self.fields()
        self.assertEqual(first[1], "halted")  # mid-meeting release: left stopped, once
        # the post-check: the state file still says recording, no daemon, unit waiting (MainPID 0)
        self.run_mode("--socket-stopped")
        self.assertEqual(self.fields(), first)  # nothing new stamped
        log = self.err.getvalue()
        self.assertNotIn("second kill", log)
        self.assertIn("daemon pids none found: none", log)
        self.assertIn("port 52625 was released (amd-npu-proxy.socket stopping)", log)
        self.assertEqual(self.calls().count("notify-send"), 1)
        self.assertEqual(self.calls().count("systemctl --user stop"), 1)

    def test_post_alone_finds_a_daemon_started_during_the_stop(self):
        stub = self.start_stub()
        self.write_state(b"recording\nabc")
        self.run_mode("--socket-stopped")
        self.assertEqual(stub.wait(timeout=2), -9)
        self.assertEqual(self.fields()[1:3], ["halted", "closing"])
        self.assertIn("port 52625 was released (amd-npu-proxy.socket stopping)", self.err.getvalue())

    def test_unit_with_no_process_is_never_a_kill(self):
        os.environ["FAKE_MAINPID"] = "0"  # what systemd says while the unit waits to restart
        self.write_state(b"recording\nabc")
        self.run_mode("--socket-stop")
        self.assertFalse(os.path.exists(self.stamp))
        self.assertNotIn("notify-send", self.calls())

    def test_dictation_kill_then_meeting_kill_is_not_a_repeat(self):
        stub = self.start_stub()
        with open(os.path.join(self.vdir, "state"), "w") as f:
            f.write("recording")
        self.run_mode("--socket-stop")
        stub.wait(timeout=2)
        self.assertEqual(self.fields()[5], "dictation")
        self.set_owner("none")
        with open(os.path.join(self.vdir, "state"), "w") as f:
            f.write("idle")
        stub = self.start_stub()
        self.write_state(b"recording\nxyz")
        with contextlib.redirect_stderr(self.err):
            self.guard.main([])
        stub.wait(timeout=2)
        self.assertEqual(self.fields()[1], "stopped")
        self.assertNotIn("second kill", self.err.getvalue())


class SocketStop(Env, unittest.TestCase):
    """HANCORE (0.15.1): amd-npu-proxy.socket's ExecStopPre=/ExecStopPost= stop Voxtype mid-meeting
    or mid-dictation, before the port can change hands. The port is still ours then: no port test."""

    def setUp(self):
        super().setUp()
        self.write_config(OURS)
        self.set_owner("own")
        self.dictation = os.path.join(self.vdir, "state")

    def run_mode(self, mode="--socket-stop"):
        with contextlib.redirect_stderr(self.err):
            return self.guard.main([mode])

    def write_dictation(self, word):
        with open(self.dictation, "w") as f:
            f.write(word)

    def test_meeting_recording_is_killed_while_the_port_is_ours(self):
        stub = self.start_stub()
        self.write_state(b"recording\nabc")
        self.write_dictation("idle")
        self.run_mode()
        self.assertEqual(stub.wait(timeout=2), -9)
        calls = self.calls()
        # A meeting cut off by the release: Voxtype is left stopped so 1.4 can't carry it on
        self.assertIn("systemctl --user stop amd-npu-meeting-guard-test-nonexistent.service", calls)
        self.assertIn("Port 52625 was released mid-meeting; Voxtype was stopped first (nothing more was sent) and "
                      "left stopped so it can't carry the meeting on", calls)
        self.assertIn("don't press Finish", calls)
        self.assertNotIn("second kill", self.err.getvalue())
        with open(self.stamp) as f:
            self.assertEqual(f.read().split()[1:3] + [None], ["halted", "closing", None])

    def test_dictation_busy_is_killed(self):
        for word in ("recording", "transcribing", "streaming", "something-new"):
            with self.subTest(word):
                stub = self.start_stub()
                self.write_dictation(word)
                self.run_mode()
                self.assertEqual(stub.wait(timeout=2), -9)
        calls = self.calls()
        self.assertEqual(calls.count("Dictation stopped"), 1)  # one notice a minute
        self.assertEqual(calls.count("systemctl --user kill"), 4)  # but killed every time, never halted
        self.assertNotIn("systemctl --user stop", calls)
        self.assertNotIn("recover --discard", calls)
        self.assertIn("dictation state 'something-new'", self.err.getvalue())
        with open(self.stamp) as f:
            self.assertEqual(f.read().split()[5], "dictation")

    def test_idle_is_left_alone(self):
        stub = self.start_stub()
        self.write_dictation("idle")
        for mode in ("--socket-stop", "--socket-stopped"):
            self.run_mode(mode)
        time.sleep(0.1)
        self.assertIsNone(stub.poll())
        self.assertEqual(self.calls(), "")

    def test_meeting_idle_state_file_and_dictation_idle(self):
        stub = self.start_stub()
        self.write_state(b"idle")
        self.write_dictation("idle\n")
        self.run_mode()
        time.sleep(0.1)
        self.assertIsNone(stub.poll())

    def test_unknown_dictation_state_counts_as_busy(self):
        for setup in ("custom path missing", "disabled", "garbage"):
            with self.subTest(setup):
                stub = self.start_stub()
                if os.path.exists(self.dictation):
                    os.unlink(self.dictation)
                if setup == "disabled":
                    self.write_config(OURS, extra='state_file = "disabled"\n')
                elif setup == "custom path missing":
                    self.write_config(OURS, extra=f'state_file = "{self.tmp}/nowhere/state"\n')
                else:
                    self.write_config(OURS)
                if setup == "garbage":
                    with open(self.dictation, "wb") as f:
                        f.write(b"\xff\xfe")
                self.run_mode()
                self.assertEqual(stub.wait(timeout=2), -9)

    def test_a_daemon_without_its_state_file_yet_is_idle(self):
        """Live 2026-12-27: disable restarted Voxtype, then the socket stop met a daemon a few ms old
        (1.4 deletes the state file at start) and killed it. No file in the runtime dir = not dictating."""
        stub = self.start_stub()
        if os.path.exists(self.dictation):
            os.unlink(self.dictation)
        self.run_mode()
        time.sleep(0.1)
        self.assertIsNone(stub.poll())

    def test_disable_order_config_local_fresh_daemon(self):
        """The disable case itself: config already local, written in the same instant the daemon
        started (points-here "unknown"), no state file: not killed."""
        self.write_config('mode = "local"')
        stub = self.start_stub()  # started right after the write: the start-time test can't order them
        os.utime(os.path.join(self.cfg_home, "voxtype", "config.toml"))
        if os.path.exists(self.dictation):
            os.unlink(self.dictation)
        self.run_mode()
        time.sleep(0.1)
        self.assertIsNone(stub.poll())

    def test_mid_dictation_pointing_here_is_still_killed(self):
        stub = self.start_stub()
        with open(self.dictation, "w") as f:
            f.write("recording")
        self.run_mode()
        self.assertEqual(stub.wait(timeout=2), -9)

    def test_custom_state_file_path(self):
        path = os.path.join(self.tmp, "my-state")
        self.write_config(OURS, extra=f'state_file = "{path}"\n')
        with open(path, "w") as f:
            f.write("recording")
        stub = self.start_stub()
        self.run_mode()
        self.assertEqual(stub.wait(timeout=2), -9)

    def test_not_sending_here_is_left_alone(self):
        self.write_config('mode = "local"')
        time.sleep(0.02)
        stub = self.start_stub()
        self.write_dictation("recording")
        self.guard.daemon_env = lambda pid: (None, True)
        self.run_mode()
        time.sleep(0.1)
        self.assertIsNone(stub.poll())

    def test_no_daemon_only_removes_the_spool(self):
        os.environ["FAKE_SYSTEMCTL_RC"] = "1"  # voxtype.service isn't running either
        os.makedirs(os.path.join(self.vdir, "meeting-spool"))
        self.write_dictation("recording")
        self.write_state(b"recording\nabc")
        self.run_mode()
        self.assertNotIn("notify-send", self.calls())
        self.assertFalse(os.path.exists(os.path.join(self.vdir, "meeting-spool")))

    def test_no_daemon_and_no_meeting_does_nothing(self):
        self.write_dictation("recording")
        self.run_mode()
        self.assertEqual(self.calls(), "")
        self.assertIn("nothing to do", self.err.getvalue())

    def test_after_the_port_is_free_too(self):
        self.set_owner("none")
        stub = self.start_stub()
        self.write_dictation("recording")
        self.run_mode("--socket-stopped")
        self.assertEqual(stub.wait(timeout=2), -9)

    def test_exception_stops_voxtype(self):
        stub = self.start_stub()
        self.write_dictation("idle")

        def boom(path):
            raise RuntimeError("simulated bug")
        self.guard.read_state = boom
        self.run_mode()
        self.assertEqual(stub.wait(timeout=2), -9)
        self.assertIn("stopping Voxtype before the port goes", self.err.getvalue())

    def test_spool_removed_after_a_socket_stop_kill(self):
        stub = self.start_stub()
        os.makedirs(os.path.join(self.vdir, "meeting-spool"))
        self.write_state(b"recording\nabc")
        self.run_mode()
        stub.wait(timeout=2)
        self.assertFalse(os.path.exists(os.path.join(self.vdir, "meeting-spool")))


def percentile(values, p):
    values = sorted(values)
    return values[min(len(values) - 1, int(round(p / 100 * (len(values) - 1))))]


class Timing(Env, unittest.TestCase):
    """Stub daemon writes meeting_state; the guard (a fresh python3 -I, as the service runs it) is
    started as soon as the write returns. 20 runs, write -> kill decision and write -> stub dead."""

    RUNS = 20

    def test_reaction_time(self):
        self.write_config(OURS)
        times = os.path.join(self.tmp, "times")
        decide, dead = [], []
        for i in range(self.RUNS):
            stub = self.start_stub()
            env = dict(os.environ, MG_ALLOWED_PIDS=str(stub.pid), MG_PROC_NET=f"{self.tcp}:{self.tcp6}",
                       MG_TIMES=times, MG_GUARD=GUARD_PATH)
            open(times, "w").close()
            stub.stdin.write(f"write recording\\nrun-{i}\n")
            stub.stdin.flush()
            t_write = int(stub.stdout.readline())
            g = subprocess.Popen(["/usr/bin/python3", "-I", os.path.join(HERE, "guard_harness.py")], env=env,
                                 stderr=subprocess.DEVNULL)
            stub.wait(timeout=3)
            t_dead = time.monotonic_ns()
            g.wait(timeout=5)
            with open(times) as f:
                t_decide = int(f.read().split()[1])
            decide.append((t_decide - t_write) / 1e6)
            dead.append((t_dead - t_write) / 1e6)
        Timing.result = (decide, dead)
        sys.stderr.write(f"\n  direct: write -> decision median {statistics.median(decide):.1f} ms, p95 "
                         f"{percentile(decide, 95):.1f}, max {max(decide):.1f}; write -> stub dead median "
                         f"{statistics.median(dead):.1f} ms, max {max(dead):.1f} ({self.RUNS} runs)\n")
        self.assertLess(max(decide), 300)


def service_properties(runtime_root, runtime_directory=None, voxtype_runtime=None):
    """The [Service] sandbox lines of the real unit, as systemd-run -p arguments (RuntimeDirectory=
    renamed to runtime_directory, so a test never writes the real stamp)."""
    props = []
    with open(os.path.join(ROOT, "systemd", "amd-npu-meeting-guard.service")) as f:
        section = ""
        for line in f:
            line = line.strip()
            if line.startswith("["):
                section = line
            elif section == "[Service]" and "=" in line and not line.startswith("#"):
                key = line.split("=", 1)[0]
                if key == "RuntimeDirectory" and runtime_directory:
                    line = f"RuntimeDirectory={runtime_directory}"
                if key == "ReadWritePaths" and voxtype_runtime:  # the test's Voxtype dir, never the real one
                    line = f"ReadWritePaths=-{voxtype_runtime}"
                if key not in ("Type", "ExecStart"):
                    props += ["-p", line.replace("%t", runtime_root).replace("%h", os.path.expanduser("~"))]
    return props


@unittest.skipUnless(os.environ.get("MG_SYSTEMD") == "1" and shutil.which("systemd-run"),
                     "opt-in: MG_SYSTEMD=1 (starts transient units in your user manager)")
class SystemdPath(unittest.TestCase):
    """The real systemd path unit, sandboxed like amd-npu-meeting-guard.service, on a temp dir."""

    RUNS = 20

    @classmethod
    def setUpClass(cls):
        real_rt = os.environ["XDG_RUNTIME_DIR"]
        cls.d = tempfile.mkdtemp(prefix="amd-npu-mg-test.", dir=real_rt)  # PrivateTmp hides /tmp
        cls.runtime = os.path.join(cls.d, "run")
        os.makedirs(cls.runtime)  # but not run/voxtype: the path unit must cope with it missing
        cls.cfg = os.path.join(cls.d, "config")
        os.makedirs(os.path.join(cls.cfg, "voxtype"))
        with open(os.path.join(cls.cfg, "voxtype", "config.toml"), "w") as f:
            f.write("[whisper]\n" + OURS + "[meeting]\nenabled = true\n")
        cls.tcp, cls.tcp6 = os.path.join(cls.d, "tcp"), os.path.join(cls.d, "tcp6")
        cls.allowed, cls.times, cls.log = (os.path.join(cls.d, n) for n in ("allowed", "times", "calls.log"))
        cls.set_owner("none")
        cls.vbin = os.path.join(cls.d, "vbin")
        os.makedirs(cls.vbin)
        os.symlink(os.path.realpath(sys.executable), os.path.join(cls.vbin, "voxtype"))
        cls.unit = f"amd-npu-mg-test-{os.getpid()}"
        env = {"XDG_RUNTIME_DIR": cls.runtime, "XDG_CONFIG_HOME": cls.cfg, "PATH": f"{FAKEBIN}:/usr/bin",
               "FAKE_LOG": cls.log, "MG_PROC_NET": f"{cls.tcp}:{cls.tcp6}", "MG_ALLOWED_FILE": cls.allowed,
               "MG_TIMES": cls.times, "MG_GUARD": GUARD_PATH}
        cmd = ["systemd-run", "--user", "--quiet", f"--unit={cls.unit}",
               # the real path unit's watches, on the test's runtime dir
               *[f"--path-property={line.strip().replace('%t', cls.runtime)}"
                 for line in open(os.path.join(ROOT, "systemd", "amd-npu-meeting-guard.path"))
                 if line.startswith("PathChanged=")],
               "-p", "StartLimitIntervalSec=0", "--service-type=oneshot"]
        cls.rtdir = f"amd-npu-mg-test-{os.getpid()}"
        cls.stamp = os.path.join(real_rt, cls.rtdir, "last")
        cmd += service_properties(real_rt, cls.rtdir, os.path.join(cls.runtime, "voxtype"))
        # Test scaffolding only (the times and calls logs): the real unit can write nothing but its
        # RuntimeDirectory=, which this also confirms (without it these writes fail with EROFS).
        cmd += ["-p", f"ReadWritePaths={cls.d}"]
        for k, v in env.items():
            cmd += ["-p", f"Environment={k}={v}"]
        cmd += ["/usr/bin/python3", "-I", os.path.join(HERE, "guard_harness.py")]
        subprocess.run(cmd, check=True)
        time.sleep(0.3)

    @classmethod
    def tearDownClass(cls):
        subprocess.run(["systemctl", "--user", "stop", f"{cls.unit}.path", f"{cls.unit}.service"],
                       stderr=subprocess.DEVNULL)
        subprocess.run(["systemctl", "--user", "reset-failed", f"{cls.unit}.path", f"{cls.unit}.service"],
                       stderr=subprocess.DEVNULL)
        shutil.rmtree(cls.d, ignore_errors=True)
        shutil.rmtree(os.path.join(os.environ["XDG_RUNTIME_DIR"], cls.rtdir), ignore_errors=True)

    @classmethod
    def set_owner(cls, owner):
        with open(cls.tcp, "w") as f:
            f.write(HEADER + {"own": tcp_line(LOOP, "0A", UID), "other": tcp_line(LOOP, "0A", 1001), "none": ""}[owner])
        with open(cls.tcp6, "w") as f:
            f.write(HEADER6)

    def stub(self):
        env = dict(os.environ, XDG_RUNTIME_DIR=self.runtime, XDG_CONFIG_HOME=self.cfg)
        p = subprocess.Popen([os.path.join(self.vbin, "voxtype"), "-I", STUB, "daemon"], stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, text=True, env=env)
        self.assertEqual(p.stdout.readline().strip(), "ready")
        with open(self.allowed, "w") as f:
            f.write(str(p.pid))
        self.addCleanup(lambda: (p.poll() is None and guard_harness.REAL_KILL(p.pid, 9), p.wait(),
                                 p.stdin.close(), p.stdout.close()))
        return p

    def write(self, p, text):
        p.stdin.write(f"write {text}\n")
        p.stdin.flush()
        return int(p.stdout.readline())

    def wait_idle(self):
        for _ in range(200):
            r = subprocess.run(["systemctl", "--user", "is-active", f"{self.unit}.service"], capture_output=True, text=True)
            if r.stdout.strip() in ("inactive", "failed"):
                return
            time.sleep(0.02)

    def path_state(self):
        return subprocess.run(["systemctl", "--user", "is-active", f"{self.unit}.path"], capture_output=True,
                              text=True).stdout.strip()

    def test_1_reaction_time(self):
        self.set_owner("none")
        decide, dead = [], []
        for i in range(self.RUNS):
            p = self.stub()
            open(self.times, "w").close()
            t_write = self.write(p, f"recording\\nrun-{i}")
            p.wait(timeout=3)
            t_dead = time.monotonic_ns()
            self.wait_idle()
            with open(self.times) as f:
                times = f.read()
            self.assertIn("pidfd", times)  # pidfd_open and pidfd_send_signal pass SystemCallFilter=
            t_decide = int(times.split()[1])
            decide.append((t_decide - t_write) / 1e6)
            dead.append((t_dead - t_write) / 1e6)
            time.sleep(0.1)
        sys.stderr.write(f"\n  systemd path unit: write -> decision median {statistics.median(decide):.1f} ms, p95 "
                         f"{percentile(decide, 95):.1f}, max {max(decide):.1f}; write -> stub dead median "
                         f"{statistics.median(dead):.1f} ms, max {max(dead):.1f} ({self.RUNS} runs)\n")
        self.assertLess(max(decide), 300)
        self.assertEqual(self.path_state(), "active")

    def test_2_a_burst_then_a_meeting_with_our_own_port(self):
        self.set_owner("own")
        p = self.stub()
        for i in range(15):  # more than the default start limit of 5 in 10 s
            self.write(p, "idle" if i % 2 else "idle\\n")  # each a change, none a meeting
            time.sleep(0.12)
        self.wait_idle()
        self.assertIsNone(p.poll())
        self.assertEqual(self.path_state(), "active")
        with contextlib.suppress(FileNotFoundError):
            os.unlink(self.stamp)  # test 1's notice rate-limits
        self.write(p, "recording\\nb")  # our port, still killed: meetings fail closed
        p.wait(timeout=3)
        self.wait_idle()
        with open(self.log) as f:
            self.assertIn("Voxtype meetings aren't supported with the NPU plugin", f.read())

    def test_5_start_trigger_through_the_path_unit(self):
        self.set_owner("own")
        p = self.stub()
        open(self.times, "w").close()
        t0 = time.monotonic_ns()
        with open(os.path.join(self.runtime, "voxtype", "meeting_start"), "w") as f:
            f.write("Standup")
        p.wait(timeout=3)
        self.wait_idle()
        with open(self.times) as f:
            decide = [int(line.split()[1]) for line in f if line.startswith("decide")]
        self.assertTrue(decide)
        sys.stderr.write(f"\n  start trigger: kill decided {(decide[0] - t0) / 1e6:.1f} ms after meeting_start was written\n")
        self.assertLess(decide[0] - t0, 300_000_000)
        os.unlink(os.path.join(self.runtime, "voxtype", "meeting_start"))

    def test_4_socket_stop_kills_before_the_port_is_released(self):
        """A runtime test socket (in $XDG_RUNTIME_DIR/systemd/user, removed afterwards) with the real
        unit's ExecStopPre=/ExecStopPost= pointed at the harness: stopping it kills a stub daemon that
        is mid-dictation while the port is still bound."""
        port = 47000 + os.getpid() % 1500 + 300
        self.assertTrue(47000 <= port <= 49000)
        name = f"amd-npu-mg-socktest-{os.getpid()}"
        unit_dir = os.path.join(os.environ["XDG_RUNTIME_DIR"], "systemd", "user")
        os.makedirs(unit_dir, exist_ok=True)
        probe = os.path.join(self.d, "probe.sh")
        with open(probe, "w") as f:
            f.write("#!/bin/sh\n"
                    f"if ss -ltnH 'sport = :{port}' | grep -q .; then b=bound; else b=free; fi\n"
                    f"echo \"$1 $(python3 -c 'import time; print(time.monotonic_ns())') $b\" >> {self.d}/sock.log\n")
        os.chmod(probe, 0o755)
        env = {"XDG_RUNTIME_DIR": self.runtime, "XDG_CONFIG_HOME": self.cfg, "PATH": f"{FAKEBIN}:/usr/bin",
               "FAKE_LOG": self.log, "MG_PROC_NET": f"{self.tcp}:{self.tcp6}", "MG_ALLOWED_FILE": self.allowed,
               "MG_TIMES": self.times, "MG_GUARD": GUARD_PATH}
        envlines = "".join(f"Environment={k}={v}\n" for k, v in env.items())
        harness = f"/usr/bin/python3 -I {os.path.join(HERE, 'guard_harness.py')}"
        with open(os.path.join(ROOT, "systemd", "amd-npu-proxy.socket")) as f:
            real = f.read()
        self.assertIn("ExecStopPre=-/usr/bin/python3 -I %h/.local/share/amd-npu/meeting-guard.py --socket-stop", real)
        with open(os.path.join(unit_dir, name + ".socket"), "w") as f:
            f.write(f"[Socket]\nListenStream=127.0.0.1:{port}\nService={name}.service\n{envlines}"
                    f"ExecStopPre={probe} pre\nExecStopPre=-{harness} --socket-stop\n"
                    f"ExecStopPost={probe} post\nExecStopPost=-{harness} --socket-stopped\n")
        with open(os.path.join(unit_dir, name + ".service"), "w") as f:
            f.write("[Service]\nExecStart=/bin/true\n")

        def cleanup():
            subprocess.run(["systemctl", "--user", "stop", f"{name}.socket"], stderr=subprocess.DEVNULL)
            for ext in (".socket", ".service"):
                with contextlib.suppress(FileNotFoundError):
                    os.unlink(os.path.join(unit_dir, name + ext))
            subprocess.run(["systemctl", "--user", "daemon-reload"])
            subprocess.run(["systemctl", "--user", "reset-failed", f"{name}.socket", f"{name}.service"],
                           stderr=subprocess.DEVNULL)
        self.addCleanup(cleanup)
        subprocess.run(["systemctl", "--user", "daemon-reload"], check=True)
        subprocess.run(["systemctl", "--user", "start", f"{name}.socket"], check=True)
        self.set_owner("own")  # the port is ours until the socket goes: the guard must not need "other"
        p = self.stub()
        # Mid-dictation (the hooks' remaining job; a meeting is stopped at its start anyway).
        with open(os.path.join(self.runtime, "voxtype", "state"), "w") as f:
            f.write("recording")
        time.sleep(0.2)
        self.assertIsNone(p.poll())
        open(self.times, "w").close()
        subprocess.run(["systemctl", "--user", "stop", f"{name}.socket"], check=True)
        self.assertIsNotNone(p.wait(timeout=3))
        with open(os.path.join(self.d, "sock.log")) as f:
            log = dict((line.split()[0], line.split()[1:]) for line in f)
        with open(self.times) as f:
            decide = [int(line.split()[1]) for line in f if line.startswith("decide")]
        self.assertEqual(log["pre"][1], "bound")
        self.assertEqual(log["post"][1], "free")
        self.assertTrue(decide, "the socket-stop guard never decided to kill")
        self.assertLess(decide[0], int(log["post"][0]))  # killed before the port was free
        sys.stderr.write(f"\n  socket stop: kill decided {(decide[0] - int(log['pre'][0])) / 1e6:.1f} ms after "
                         f"ExecStopPre began, port released {(int(log['post'][0]) - decide[0]) / 1e6:.1f} ms later\n")

    def test_3_rename_and_recreated_folder(self):
        self.set_owner("none")
        self.wait_idle()
        shutil.rmtree(os.path.join(self.runtime, "voxtype"))
        time.sleep(0.3)
        p = self.stub()  # recreates run/voxtype
        state = os.path.join(self.runtime, "voxtype", "meeting_state")
        with open(state + ".tmp", "w") as f:
            f.write("recording\nrenamed")
        os.replace(state + ".tmp", state)
        p.wait(timeout=3)
        self.assertEqual(self.path_state(), "active")


if __name__ == "__main__":
    unittest.main()

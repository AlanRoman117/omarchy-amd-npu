#!/usr/bin/env python3
"""Run lib/chat.py under a pseudo-terminal against tests/fake_server.py and show the screen.

Usage: pty_chat.py [--cols N] [--rows N] [--rate TOK_PER_S] [--tokens N] [--resize COLS@SECONDS]
                   [--interrupt SECONDS] [--env K=V ...] [--chat PATH] [--raw] [prompt ...]

Starts the fake server on a free port above 40000 (never 52625), types each prompt into the chat,
waits for the answer, then sends /exit. Prints the rendered screen (tests/vt.py), the exit code,
the number of soft wraps the terminal had to do (0 means every line was broken by the chat), and
the chat's CPU time and write() calls. --raw prints the bytes instead. Standard library only.
"""

import argparse
import fcntl
import os
import pty
import re
import select
import signal
import socket
import struct
import subprocess
import sys
import termios
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import vt  # noqa: E402

PROMPT_RX = rb"you(?:\x1b\[[0-9;]*m)* \xe2\x80\xba"
CHAT = os.path.join(os.path.dirname(HERE), "lib", "chat.py")


def start_server(rate, tokens):
    """The fake server on a free port above 47000; returns (process, port)."""
    proc = subprocess.Popen([sys.executable, "-I", os.path.join(HERE, "fake_server.py"), "auto", str(rate),
                             str(tokens)], stdout=subprocess.PIPE)
    line = proc.stdout.readline()
    if not line.strip().isdigit():
        proc.kill()
        raise SystemExit("fake server didn't start")
    return proc, int(line)


def set_size(fd, cols, rows):
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))


def proc_usage(pid, threads):
    """CPU seconds and write() calls so far.

    CPU is the sum of each thread's run time from /proc/<pid>/task/<tid>/schedstat (nanoseconds).
    `threads` keeps the last value seen per thread, so a thread that has ended still counts;
    Session.read refreshes it every 50 ms at most.
    """
    sample_threads(pid, threads)
    syscw = 0
    with open(f"/proc/{pid}/io") as f:
        for line in f:
            if line.startswith("syscw:"):
                syscw = int(line.split()[1])
    return sum(threads.values()) / 1e9, syscw


def sample_threads(pid, threads):
    try:
        tids = os.listdir(f"/proc/{pid}/task")
    except OSError:
        return
    for tid in tids:
        try:
            with open(f"/proc/{pid}/task/{tid}/schedstat") as f:
                threads[tid] = int(f.read().split()[0])
        except OSError:
            pass


class Session:
    def __init__(self, argv, cols, rows, env):
        self.out = bytearray()
        pid, fd = pty.fork()
        if pid == 0:
            os.execve(argv[0], argv, env)
        self.pid, self.fd = pid, fd
        self.threads = {}
        set_size(fd, cols, rows)

    def read(self, timeout):
        sample_threads(self.pid, self.threads)
        r, _, _ = select.select([self.fd], [], [], timeout)
        if r:
            try:
                data = os.read(self.fd, 65536)
            except OSError:
                return False
            if not data:
                return False
            self.out += data
        return True

    def wait_for(self, pattern, timeout, since=0):
        end = time.monotonic() + timeout
        rx = re.compile(pattern)
        while time.monotonic() < end:
            if rx.search(self.out, since):
                return True
            if not self.read(0.05):
                break
        return bool(rx.search(self.out, since))

    def pump(self, seconds):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            self.read(min(0.05, max(0.0, end - time.monotonic())))

    def send(self, data):
        os.write(self.fd, data)

    def finish(self, timeout=5):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            done, status = os.waitpid(self.pid, os.WNOHANG)
            if done:
                while self.read(0.05):
                    pass
                return os.waitstatus_to_exitcode(status)
            self.read(0.05)
        os.kill(self.pid, signal.SIGKILL)
        os.waitpid(self.pid, 0)
        return None


def run(prompts, cols=80, rows=24, rate=25.0, tokens=120, env_extra=None, chat=CHAT, resize=None,
        interrupt=None, model="fake-model:1b", think=False, during=None, url=None):
    """Type each prompt and wait for its answer; `during(session)` runs after each prompt is sent.
    With `url`, talk to that server instead of starting the fake one."""
    server, port = (None, None) if url else start_server(rate, tokens)
    env = {"PATH": "/usr/bin:/bin", "HOME": os.environ.get("HOME", "/tmp"), "TERM": "xterm-256color",
           "COLORTERM": "truecolor", "LANG": "C.UTF-8"}
    if "XDG_STATE_HOME" in os.environ:
        env["XDG_STATE_HOME"] = os.environ["XDG_STATE_HOME"]
    env.update(env_extra or {})
    argv = [sys.executable, "-I", chat, url or f"http://127.0.0.1:{port}", model, "1" if think else "0"]
    result = {"port": port, "answers": []}
    try:
        s = Session(argv, cols, rows, env)
        if not s.wait_for(PROMPT_RX, 10):
            raise SystemExit("no prompt: " + s.out.decode(errors="replace"))
        for prompt in prompts:
            s.pump(0.2)
            start = len(s.out)
            before = proc_usage(s.pid, s.threads)
            t0 = time.monotonic()
            s.send(prompt.encode() + b"\r")
            if resize:
                s.pump(resize[1])
                set_size(s.fd, resize[0], rows)
            if interrupt is not None:
                s.pump(interrupt)
                s.send(b"\x03")
            if during is not None:
                during(s)
            ok = s.wait_for(PROMPT_RX, 300, start)  # the next prompt: the answer is over
            after = proc_usage(s.pid, s.threads)
            result["answers"].append({"ok": ok, "seconds": time.monotonic() - t0, "bytes": len(s.out) - start,
                                      "cpu": after[0] - before[0], "writes": after[1] - before[1]})
        s.send(b"/exit\r")
        result["exit"] = s.finish()
        result["output"] = bytes(s.out)
    finally:
        if server:
            server.terminate()
            server.wait()
            server.stdout.close()
    return result


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cols", type=int, default=80)
    ap.add_argument("--rows", type=int, default=24)
    ap.add_argument("--rate", type=float, default=25.0)
    ap.add_argument("--tokens", type=int, default=120)
    ap.add_argument("--resize", help="COLS@SECONDS after sending the prompt")
    ap.add_argument("--interrupt", type=float, help="send Ctrl+C this many seconds after the prompt")
    ap.add_argument("--env", action="append", default=[])
    ap.add_argument("--chat", default=CHAT)
    ap.add_argument("--think", action="store_true")
    ap.add_argument("--raw", action="store_true")
    ap.add_argument("prompts", nargs="*", default=["hello"])
    a = ap.parse_args()
    resize = None
    if a.resize:
        c, sec = a.resize.split("@")
        resize = (int(c), float(sec))
    env = dict(e.split("=", 1) for e in a.env)
    r = run(a.prompts, a.cols, a.rows, a.rate, a.tokens, env, a.chat, resize, a.interrupt, think=a.think)
    out = r["output"].decode("utf-8", "replace")
    if a.raw:
        print(repr(out))
    else:
        screen = vt.Screen(resize[0] if resize else a.cols)
        if resize:
            # Render with the size the text was written for (the screen can't re-flow).
            screen = vt.Screen(max(a.cols, resize[0]))
        screen.feed(out)
        print(screen.text())
        print(f"--- soft wraps: {screen.soft_wraps}")
    print(f"--- exit code: {r['exit']}")
    for i, ans in enumerate(r["answers"]):
        print(f"--- answer {i + 1}: ok={ans['ok']} {ans['seconds']:.1f} s, CPU {ans['cpu']:.2f} s, "
              f"{ans['writes']} write() calls")


if __name__ == "__main__":
    main()

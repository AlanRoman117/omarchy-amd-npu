#!/usr/bin/env python3
"""Watch the chat in your own terminal, answering from tests/fake_server.py (no NPU needed).

Usage: demo.py [--rate TOK_PER_S] [--prefill SECONDS] [--tokens N] [--keep] [prompt ...]
Runs lib/chat.py in a pseudo-terminal the size of this one (resizes are passed on), types each
prompt as if you did, and quits after the last answer unless --keep is given (then it's yours:
type, Ctrl+C, /exit). Extra chat flags and environment pass through: AMD_NPU_CHAT_ANIM=0,
NO_COLOR=1, TERM=dumb. Standard library only.
"""

import argparse
import fcntl
import os
import pty
import re
import select
import signal
import struct
import subprocess
import sys
import termios
import time
import tty

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import pty_chat  # noqa: E402


def size():
    try:
        s = os.get_terminal_size(sys.stdout.fileno())
        return s.columns, s.lines
    except OSError:
        return 80, 24


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--rate", type=float, default=12)
    ap.add_argument("--prefill", type=float, default=2.5)
    ap.add_argument("--tokens", type=int, default=160)
    ap.add_argument("--keep", action="store_true")
    ap.add_argument("--model", default="gemma4-it:12b")
    ap.add_argument("prompts", nargs="*",
                    default=["What is an NPU, in a few sentences?", "wide: show me a list and some code"])
    a = ap.parse_args()
    server = subprocess.Popen(
        [sys.executable, "-I", os.path.join(HERE, "fake_server.py"), "auto", str(a.rate), str(a.tokens),
         str(a.prefill)], stdout=subprocess.PIPE)
    port = int(server.stdout.readline())
    pid, fd = pty.fork()
    if pid == 0:
        os.execv(sys.executable, [sys.executable, "-I", pty_chat.CHAT, f"http://127.0.0.1:{port}", a.model, "0"])

    def resize(*_):
        cols, rows = size()
        fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
    resize()
    signal.signal(signal.SIGWINCH, resize)
    saved = termios.tcgetattr(sys.stdin) if sys.stdin.isatty() else None
    if saved:
        tty.setraw(sys.stdin)
    out = bytearray()
    script = [p.encode() + b"\r" for p in a.prompts] + ([] if a.keep else [b"/exit\r"])
    prompt_rx = re.compile(pty_chat.PROMPT_RX)
    search_from = 0
    typing, next_key = b"", 0.0
    try:
        while True:
            try:
                r, _, _ = select.select([fd] + ([sys.stdin] if saved else []), [], [], 0.03)
            except InterruptedError:
                continue
            if fd in r:
                try:
                    data = os.read(fd, 65536)
                except OSError:
                    break
                if not data:
                    break
                os.write(sys.stdout.fileno(), data)
                out += data
            if saved and sys.stdin in r:
                os.write(fd, os.read(sys.stdin.fileno(), 1024))
            # A new prompt has appeared: type the next line of the script, one key at a time.
            m = prompt_rx.search(out, search_from)
            if m and not typing and script:
                search_from = m.end()
                typing, next_key = script.pop(0), time.monotonic() + 0.8
            if typing and time.monotonic() >= next_key:
                os.write(fd, typing[:1])
                typing = typing[1:]
                next_key = time.monotonic() + (0.6 if not typing[:1].strip() and typing else 0.04)
    finally:
        if saved:
            termios.tcsetattr(sys.stdin, termios.TCSADRAIN, saved)
        try:
            os.waitpid(pid, 0)
        except ChildProcessError:
            pass
        server.terminate()
        server.wait()


if __name__ == "__main__":
    main()

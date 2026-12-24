#!/usr/bin/env python3
"""A stand-in Voxtype daemon for the meeting guard tests. Run through a symlink named `voxtype`
(so /proc/<pid>/comm is "voxtype") with the argument `daemon`, and XDG_RUNTIME_DIR pointing at a
temp dir. Writes voxtype/pid like Voxtype does, then for each line on stdin:
  write <text>   writes meeting_state the way Voxtype 1.3.2 does (std::fs::write: open with
                 O_TRUNC, write, close), after printing CLOCK_MONOTONIC in ns on stdout
  exit           exits
Never writes anywhere but $XDG_RUNTIME_DIR/voxtype."""
import os
import sys
import time

vdir = os.path.join(os.environ["XDG_RUNTIME_DIR"], "voxtype")
os.makedirs(vdir, exist_ok=True)
if "--no-pidfile" not in sys.argv:
    with open(os.path.join(vdir, "pid"), "w") as f:
        f.write(str(os.getpid()))
print("ready", flush=True)
for line in sys.stdin:
    cmd, _, arg = line.rstrip("\n").partition(" ")
    if cmd == "write":
        text = arg.replace("\\n", "\n").encode()
        t = time.monotonic_ns()
        fd = os.open(os.path.join(vdir, "meeting_state"), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
        os.write(fd, text)
        os.close(fd)
        print(t, flush=True)
    elif cmd == "exit":
        break

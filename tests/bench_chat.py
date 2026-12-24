#!/usr/bin/env python3
"""Measure the chat's own cost per streamed token against tests/fake_server.py, in a pty.

Usage: bench_chat.py [--old PATH] [--seconds N]
Runs each variant (the given old chat.py, the new one with and without animations) at 7 and
25 tok/s in parallel, and prints CPU time per 1000 tokens, write() calls per token and bytes per
token. CPU is the chat's run time from /proc/<pid>/task/*/schedstat (nanoseconds); each run lasts
about 40 s. Standard library only.
"""

import argparse
import concurrent.futures
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import pty_chat  # noqa: E402


def one(name, chat, rate, tokens, env):
    r = pty_chat.run(["hello"], cols=100, rows=40, rate=rate, tokens=tokens, env_extra=env, chat=chat)
    a = r["answers"][0]
    return name, rate, tokens, a


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--old", help="an older chat.py to compare with")
    ap.add_argument("--seconds", type=float, default=40)
    a = ap.parse_args()
    variants = [("new, animations on", pty_chat.CHAT, {}),
                ("new, AMD_NPU_CHAT_ANIM=0", pty_chat.CHAT, {"AMD_NPU_CHAT_ANIM": "0"})]
    if a.old:
        variants.insert(0, ("old", a.old, {}))
    jobs = []
    with concurrent.futures.ThreadPoolExecutor(len(variants) * 2) as ex:
        for name, chat, env in variants:
            for rate in (7, 25):
                jobs.append(ex.submit(one, name, chat, rate, int(rate * a.seconds), env))
        rows = [j.result() for j in jobs]
    print(f"{'variant':28} {'tok/s':>5} {'tokens':>6} {'CPU s/1000 tok':>15} {'writes/tok':>10} {'bytes/tok':>9}")
    for name, rate, tokens, r in rows:
        print(f"{name:28} {rate:>5} {tokens:>6} {r['cpu'] / tokens * 1000:>15.2f} {r['writes'] / tokens:>10.2f} "
              f"{r['bytes'] / tokens:>9.1f}")


if __name__ == "__main__":
    main()

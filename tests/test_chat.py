#!/usr/bin/env python3
"""Tests for lib/chat.py. Standard library only; no NPU, no network beyond 127.0.0.1 test ports.

Run: python3 -I tests/test_chat.py        (add -v for names)
The pty tests start tests/fake_server.py on a free port above 47000 and run the real chat.
"""

import importlib.util
import json
import os
import random
import re
import signal
import socket
import sys
import tempfile
import termios
import threading
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import vt  # noqa: E402
import pty_chat  # noqa: E402

spec = importlib.util.spec_from_file_location("chat", os.path.join(os.path.dirname(HERE), "lib", "chat.py"))
chat = importlib.util.module_from_spec(spec)
spec.loader.exec_module(chat)

THEME = {"accent": "#8bcbb1", "background": "#142620", "muted": "#64887b", "red": "#d88d91",
         "green": "#8bcbb1", "blue": "#96b7d0", "cyan": "#86c7c5"}

PARAGRAPH = ("A neural processing unit is a small accelerator built for the matrix arithmetic that "
             "neural networks spend most of their time on. Instead of running every multiply on the "
             "CPU, the work goes to an array of tiles.\n")
MIXED = ("Lists:\n"
         "- First item in a list that is long enough to wrap.\n"
         "  12. nested numbered item that also wraps around once or twice.\n"
         "*   Wide marker: the wrapped text lines up with the item text.\n"
         "日本語のテキストも正しく折り返されるべきです。\n"
         "Accents café naïve and an emoji 🚀 here.\n"
         "Link https://example.com/a/very/long/path/that/does/not/fit?q=1 end.\n"
         "```\n"
         "    if x:  return  'spaces   kept'  # and this code line is long\n"
         "```\n"
         "\tTabbed line.\n")

GOLDEN = {
    20: """\
A neural processing
unit is a small
accelerator built
for the matrix
arithmetic that
neural networks
spend most of their
time on. Instead of
running every
multiply on the
CPU, the work goes
to an array of
tiles.
Lists:
- First item in a
  list that is long
  enough to wrap.
  12. nested
      numbered item
      that also
      wraps around
      once or
      twice.
*   Wide marker:
    the wrapped
    text lines up
    with the item
    text.
日本語のテキストも
正しく折り返される
べきです。
Accents café naïve
and an emoji 🚀
here.
Link
https://example.com
/a/very/long/path/t
hat/does/not/fit?q=
1 end.
```
    if x:  return
'spaces   kept'  #
and this code line
is long
```
    Tabbed line.""",
    40: """\
A neural processing unit is a small
accelerator built for the matrix
arithmetic that neural networks spend
most of their time on. Instead of
running every multiply on the CPU, the
work goes to an array of tiles.
Lists:
- First item in a list that is long
  enough to wrap.
  12. nested numbered item that also
      wraps around once or twice.
*   Wide marker: the wrapped text lines
    up with the item text.
日本語のテキストも正しく折り返されるべ
きです。
Accents café naïve and an emoji 🚀
here.
Link
https://example.com/a/very/long/path/th
at/does/not/fit?q=1 end.
```
    if x:  return  'spaces   kept'  # a
nd this code line is long
```
    Tabbed line.""",
    80: """\
A neural processing unit is a small accelerator built for the matrix arithmetic
that neural networks spend most of their time on. Instead of running every
multiply on the CPU, the work goes to an array of tiles.
Lists:
- First item in a list that is long enough to wrap.
  12. nested numbered item that also wraps around once or twice.
*   Wide marker: the wrapped text lines up with the item text.
日本語のテキストも正しく折り返されるべきです。
Accents café naïve and an emoji 🚀 here.
Link https://example.com/a/very/long/path/that/does/not/fit?q=1 end.
```
    if x:  return  'spaces   kept'  # and this code line is long
```
    Tabbed line.""",
}


class FakeOut:
    def __init__(self, tty=True):
        self.tty = tty
        self.data = []

    def isatty(self):
        return self.tty

    def fileno(self):
        return 1

    def write(self, s):
        self.data.append(s)


def make_view(cols, env=None, anim=True, tty=True, theme=THEME):
    env = {"TERM": "xterm-256color", "COLORTERM": "truecolor"} if env is None else env
    out = FakeOut(tty)
    term = chat.Term(out, env, anim=anim)
    if tty:
        term.fixed_width = cols - 1  # what Term.width() gives for a terminal this wide
    pal = chat.Palette(term, theme if term.color else {})
    return chat.View(term, pal, write=out.data.append), out


def chunks(text, rng, max_len=5):
    out, i = [], 0
    while i < len(text):
        n = rng.randint(1, max_len)
        out.append(text[i:i + n])
        i += n
    return out


def render(text, cols, pieces=None, **kw):
    view, out = make_view(cols, **kw)
    view.active = True
    t = 1.0
    for piece in (pieces or [text]):
        view.feed(piece, "text", t)
        view.flush(t)
        t += 0.04
    view.end()
    raw = "".join(out.data)
    screen = vt.Screen(cols)
    screen.feed(raw)
    return screen, raw


class Wrap(unittest.TestCase):
    def check(self, cols, **kw):
        text = PARAGRAPH + MIXED
        screen, _ = render(text, cols, **kw)
        self.assertEqual(screen.text(), GOLDEN[cols])
        self.assertEqual(screen.soft_wraps, 0, "the terminal had to wrap a line itself")
        # Streamed in awkward pieces (inside words, between a character and its accent), the
        # screen must come out the same.
        for seed in range(25):
            rng = random.Random(seed)
            s2, _ = render(text, cols, chunks(text, rng, rng.choice([1, 2, 3, 7])), **kw)
            self.assertEqual(s2.text(), GOLDEN[cols], f"seed {seed}")
            self.assertEqual(s2.soft_wraps, 0)

    def test_20(self):
        self.check(20)

    def test_40(self):
        self.check(40)

    def test_80(self):
        self.check(80)

    def test_no_anim_same_text(self):
        for cols in GOLDEN:
            self.check(cols, anim=False)

    def test_dumb_terminal_same_text_no_escapes(self):
        for cols in GOLDEN:
            self.check(cols, env={"TERM": "dumb"})
            _, raw = render(PARAGRAPH + MIXED, cols, env={"TERM": "dumb"})
            self.assertNotIn("\033", raw)
            self.assertNotIn("\b", raw)

    def test_words_never_split(self):
        rng = random.Random(7)
        words = [w for w in PARAGRAPH.split() if len(w) < 15]
        for cols in (12, 17, 23, 31, 47):
            text = " ".join(rng.choice(words) for _ in range(200))
            screen, _ = render(text, cols, chunks(text, rng))
            got = screen.text().split()
            self.assertEqual(got, text.split())  # every word whole, in order
            self.assertTrue(all(vt_width(line) <= cols - 1 for line in screen.text().splitlines()))

    def test_wide_characters_count_two(self):
        self.assertEqual(chat.char_width("日"), 2)
        self.assertEqual(chat.char_width("🚀"), 2)
        self.assertEqual(chat.char_width("\u0301"), 0)  # combining acute
        self.assertEqual(chat.char_width("é"), 1)
        self.assertEqual(chat.text_width("e\u0301日a"), 4)


def vt_width(line):
    return sum(vt.width(c) for c in line)


class Styles(unittest.TestCase):
    def test_theme_colours_used(self):
        _, raw = render("hello world", 40)
        self.assertIn("\033[38;2;139;203;177m", raw)  # the accent, for new text and the cursor

    def test_no_color(self):
        _, raw = render(PARAGRAPH, 40, env={"TERM": "xterm-256color", "COLORTERM": "truecolor", "NO_COLOR": "1"})
        self.assertNotRegex(raw, r"\033\[(3|9)\d|38;")  # no foreground colour at all
        view, _ = make_view(40, env={"TERM": "xterm", "NO_COLOR": "1"})
        self.assertFalse(view.pal.fade)

    def test_not_a_tty_is_plain(self):
        view, out = make_view(40, tty=False)
        view.begin("m ›")
        for piece in chunks(PARAGRAPH + MIXED, random.Random(1)):
            view.feed(piece, "text", 1.0)
            view.flush(1.0)
        view.end()
        self.assertEqual("".join(out.data), "m › " + PARAGRAPH + MIXED + "\n")
        self.assertFalse(view.term.anim)

    def test_256_and_16_colours(self):
        view, _ = make_view(40, env={"TERM": "xterm-256color"})
        self.assertRegex(view.pal.sgr["accent"], r"38;5;\d+m")
        view, _ = make_view(40, env={"TERM": "xterm"})
        self.assertIn("\033[32m", view.pal.sgr["accent"])  # the jade accent is the theme's green
        view, _ = make_view(40, env={"TERM": "xterm", "COLORTERM": "truecolor"}, theme={})
        self.assertIn("\033[36m", view.pal.sgr["accent"])  # no theme: plain cyan

    def test_anim_off(self):
        for env in ({"TERM": "xterm", "AMD_NPU_CHAT_ANIM": "0"}, {"TERM": "dumb"}):
            self.assertFalse(chat.Term(FakeOut(), env, anim=chat.anim_wanted(env, [])).anim)
        self.assertFalse(chat.anim_wanted({}, ["--no-anim"]))
        self.assertTrue(chat.anim_wanted({}, []))
        _, raw = render(PARAGRAPH, 40, anim=False)
        self.assertNotIn(chat.CURSOR, raw)
        self.assertNotIn("\033[?25l", raw)

    def test_read_theme(self):
        with tempfile.NamedTemporaryFile("w", suffix=".toml", delete=False) as f:
            f.write('accent = "#8bcbb1"\nbackground = "#142620"\nmuted = "#64887b"\n'
                    'red = "\\u001b]52;c;evil"\ncolor8 = "#111111"\nforeground = "red"\n')
        try:
            theme = chat.read_theme(f.name)
        finally:
            os.unlink(f.name)
        self.assertEqual(theme["accent"], "#8bcbb1")
        self.assertNotIn("red", theme)  # not a #rrggbb value: never reaches the terminal
        self.assertEqual(chat.read_theme("/nonexistent/colors.toml"), {})
        with tempfile.NamedTemporaryFile("w", suffix=".toml", delete=False) as f:
            f.write("not = toml = at all")
        try:
            self.assertEqual(chat.read_theme(f.name), {})
        finally:
            os.unlink(f.name)

    def test_accent_fades_to_text(self):
        view, out = make_view(40)
        view.active = True
        view.feed("hello world", "text", 1.0)
        view.flush(1.0)
        self.assertIn("\033[38;2;139;203;177mhello", "".join(out.data))
        screen = vt.Screen(40)
        screen.feed("".join(out.data))
        letters = [st for st, ch in zip(screen.styles(0), "hello world") if ch != " "]
        self.assertTrue(all("38;2;139;203;177" in st for st in letters))  # in the accent colour
        n = len(out.data)
        view.tick(1.0 + chat.FADE + 0.01)  # "hello" settles in place; "world" may still go on
        screen.feed("".join(out.data[n:]))
        self.assertEqual(screen.styles(0)[:5], [""] * 5)
        self.assertTrue(all("38;2;139;203;177" in st for st in screen.styles(0)[6:11]))
        n = len(out.data)
        view.tick(1.0 + chat.STALL + 0.01)  # the text has stalled: the last word settles too
        screen.feed("".join(out.data[n:]))
        self.assertEqual(screen.text(), "hello world" + chat.CURSOR)
        letters = [st for st, ch in zip(screen.styles(0), "hello world") if ch != " "]
        self.assertEqual(letters, [""] * 10)  # (a space's colour doesn't show)
        self.assertEqual(view.fresh, 0)

    def test_timeouts_sleep_when_idle(self):
        view, _ = make_view(40, anim=False)
        self.assertIsNone(view.timeout(1.0))  # no animation: block until text arrives
        view, _ = make_view(40)
        self.assertIsNone(view.timeout(1.0))  # nothing on screen to animate


def pty_chat_prose():
    import fake_server
    return fake_server.PROSE * 3


class PtyHelpers:
    def assertCursorRestored(self, raw):
        # Each answer hides the terminal's cursor and shows it again; the chat ends showing it.
        self.assertGreaterEqual(raw.count("\033[?25h"), raw.count("\033[?25l"))
        self.assertGreater(raw.rfind("\033[?25h"), raw.rfind("\033[?25l"))

    def screen(self, result, cols):
        s = vt.Screen(cols)
        s.feed(result["output"].decode())
        return s


class Pty(PtyHelpers, unittest.TestCase):
    """The whole chat in a pseudo-terminal against the fake server."""

    def test_chat_wraps_and_stats(self):
        r = pty_chat.run(["hello", "wide"], cols=50, rate=150, tokens=80)
        self.assertEqual(r["exit"], 0)
        self.assertTrue(all(a["ok"] for a in r["answers"]))
        s = self.screen(r, 50)
        self.assertEqual(s.soft_wraps, 0)
        self.assertRegex(s.text(), r"\d+\.\d tok/s · 80 tokens")
        self.assertCursorRestored(r["output"].decode())

    def test_ctrl_c_stops_and_restores(self):
        r = pty_chat.run(["hello", "hello"], cols=60, rate=20, tokens=400, interrupt=1.5)
        raw = r["output"].decode()
        self.assertEqual(r["exit"], 0)
        self.assertEqual(raw.count("(stopped)"), 2)
        # Every hidden cursor is shown again, and the chat took the next message.
        self.assertEqual(raw.count("\033[?25l"), 2)
        self.assertCursorRestored(raw)
        # With the echo off, Ctrl+C prints nothing in the text: what's on screen is the start of
        # the answer, word for word, and the next prompt follows (stopped) with no blank row.
        self.assertNotIn("^C", raw)
        text = self.screen(r, 60).text()
        self.assertEqual(text.count("(stopped)\nyou ›"), 2)
        lines = text.split("\n")
        stop = lines.index("(stopped)")
        start = max(i for i in range(stop) if lines[i].startswith("fake-model:1b ›"))
        shown = " ".join(lines[start:stop]).split(" ›", 1)[1].split()
        prose = pty_chat_prose().split()
        self.assertEqual(shown[:-1], prose[:len(shown) - 1])
        self.assertTrue(prose[len(shown) - 1].startswith(shown[-1]))

    def test_errors(self):
        r = pty_chat.run(["error", "jsonerr", "midfail", "hello"], cols=80, rate=200, tokens=30)
        text = self.screen(r, 80).text()
        self.assertIn("request failed: HTTP 500: Failed to load model!", text)
        self.assertIn("request failed: Max length reached!", text)
        self.assertIn("request failed: Model request failed", text)
        self.assertEqual(text.count("request failed: "), 3)
        self.assertRegex(text, r"request failed: HTTP 500: Failed to load model!\nyou ›")  # no blank row
        self.assertRegex(text, r"tok/s · 30 tokens")
        self.assertEqual(r["exit"], 0)

    def test_no_color_and_no_anim(self):
        r = pty_chat.run(["hello"], cols=40, rate=200, tokens=40, env_extra={"NO_COLOR": "1", "AMD_NPU_CHAT_ANIM": "0"})
        raw = r["output"].decode()
        self.assertNotRegex(raw, r"\033\[(3|9)\d|38;")
        self.assertNotIn(chat.CURSOR, raw)
        self.assertNotIn("\033[?25l", raw)
        self.assertEqual(self.screen(r, 40).soft_wraps, 0)

    def test_resize_mid_stream(self):
        r = pty_chat.run(["hello"], cols=80, rate=40, tokens=300, resize=(40, 2.5))
        s = vt.Screen(80)
        s.feed(r["output"].decode())
        lines = s.text().splitlines()
        stats = next(i for i, line in enumerate(lines) if "tok/s" in line)
        # The last answer lines were written after the resize: they fit 40 columns.
        tail = lines[stats - 5:stats]
        self.assertTrue(all(vt_width(line) <= 39 for line in tail), tail)
        self.assertEqual(r["exit"], 0)

    def test_thinking(self):
        r = pty_chat.run(["think about it"], cols=60, rate=200, tokens=20, think=True)
        text = self.screen(r, 60).text()
        self.assertIn("fake-model:1b › The user asks a question.", text)
        self.assertRegex(text, r"clearly\.\nA neural")

    def test_flash_single_turn(self):
        r = pty_chat.run(["hello", "hello"], cols=80, rate=200, tokens=10, model="gemma4e-flash:e2b")
        text = self.screen(r, 80).text()
        self.assertIn("A flash model: each message is answered on its own", text)
        self.assertEqual(text.count("tok/s · 10 tokens"), 2)  # the fake refuses a second turn

    def test_pipe(self):
        import subprocess
        server, port = pty_chat.start_server(300, 25)
        server.stdout.close()
        try:
            p = subprocess.run([sys.executable, "-I", pty_chat.CHAT, f"http://127.0.0.1:{port}", "m:1b", "0"],
                               input=b"hello\n", capture_output=True, timeout=30,
                               env={"PATH": "/usr/bin", "TERM": "xterm-256color", "COLORTERM": "truecolor"})
        finally:
            server.terminate()
            server.wait()
        self.assertEqual(p.returncode, 0)
        out = p.stdout.decode()
        self.assertNotIn("\033", out)
        self.assertNotIn("\001", out)
        self.assertRegex(out, r"m:1b › A neural processing unit is a small accelerator built for the matrix")
        self.assertRegex(out, r"tok/s · 25 tokens\n")


# --- hostile and broken servers --------------------------------------------------------------

H = b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nTransfer-Encoding: chunked\r\n\r\n"


def ev(obj):
    data = b"data: " + (obj if isinstance(obj, bytes) else json.dumps(obj).encode()) + b"\n\n"
    return b"%x\r\n" % len(data) + data + b"\r\n"


def tok(text):
    return ev({"choices": [{"delta": {"content": text}}]})


END = ev(b"[DONE]") + b"0\r\n\r\n"
OK = ("chunk", {"choices": [{"delta": {"content": "hi"}}]})
DONE = ("done", None)
BAD = ("error", "bad answer from the server")
EARLY = ("error", "the connection closed early")

# (name, bytes the server sends then closes, the events expected)
REPLIES = [
    ("ok", H + tok("hi") + END, [OK, DONE]),
    ("negative chunk size", H + b"-5\r\nabc", [BAD]),
    ("0x chunk size", H + b"0x10\r\n" + b"data: [DONE]\n\n  \r\n0\r\n\r\n", [BAD]),
    ("garbage chunk size", H + b"zz\r\nabc", [BAD]),
    ("chunk size too long", H + b"123456789\r\nabc", [BAD]),
    ("chunk extension", H + b"5;name=x\r\nhello\r\n0\r\n\r\n", [DONE]),
    ("no CRLF after a chunk", H + b"5\r\nhelloXX5\r\nworld\r\n0\r\n\r\n", [BAD]),
    ("not HTTP", b"SSH-2.0-OpenSSH_9\r\n\r\n", [("error", "not an HTTP answer")]),
    ("closed before anything", b"", [EARLY]),
    ("junk status", b"HTTP/1.1 abc\r\n\r\n", [("error", "not an HTTP answer")]),
    ("closed mid-stream", H + tok("hi"), [OK, EARLY]),
    ("short Content-Length body", b"HTTP/1.1 500 X\r\nContent-Length: 50\r\n\r\n{}", [EARLY]),
    ("event is a list", H + ev([1, 2]) + tok("hi") + END, [OK, DONE]),
    ("event nested too deep", H + ev(b"[" * 200000) + tok("hi") + END, [OK, DONE]),
    ("error body nested too deep", b"HTTP/1.1 500 X\r\nContent-Length: 200000\r\n\r\n" + b"[" * 200000,
     [("error", "HTTP 500: no answer")]),
    ("non-ASCII digit in Content-Length", b"HTTP/1.1 200 OK\r\nContent-Length: \xb2\r\n\r\ndata: [DONE]\n\n", [BAD]),
    ("100 Continue first", b"HTTP/1.1 100 Continue\r\n\r\n" + H + tok("hi") + END, [OK, DONE]),
    ("Content-Length and chunked", b"HTTP/1.1 200 OK\r\nContent-Length: 3\r\nTransfer-Encoding: chunked\r\n"
     b"Content-Type: text/event-stream\r\n\r\n" + tok("hi") + END, [OK, DONE]),
    ("last line without newline", b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n\r\n"
     b'data: {"choices": [{"delta": {"content": "hi"}}]}', [OK, DONE]),
    ("error chunk mid-stream", H + tok("hi") + ev({"error": {"message": "Model request failed"}}) + END,
     [OK, ("error", "Model request failed")]),
    ("JSON error with 200", b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 39\r\n\r\n"
     b'{"error": {"message": "Max length r!"}}', [("error", "Max length r!")]),
    ("JSON error with 500", b"HTTP/1.1 500 Internal\r\nContent-Type: application/json\r\nContent-Length: 14\r\n\r\n"
     b'{"error": "x"}', [("error", "HTTP 500: x")]),
    ("JSON error cut short", b"HTTP/1.1 500 Internal\r\nContent-Length: 13\r\n\r\n{\"error\": \"x\"}",
     [("error", "HTTP 500: no answer")]),
    ("nothing after done", H + tok("hi") + END + b"garbage", [OK, DONE]),
]


class ReplyBadAfterGood(unittest.TestCase):
    def test_good_text_before_a_bad_chunk_in_the_same_read(self):
        reply = chat.Reply()
        self.assertEqual(reply.feed(H + tok("hi") + b"-5\r\nabc"), [OK, BAD])


def parse(data, step=None):
    reply, events = chat.Reply(), []
    pieces = [data] if step is None else [data[i:i + step] for i in range(0, len(data), step)]
    for piece in pieces:
        events += reply.feed(piece)
    return events + reply.feed(b"")


class Reply(unittest.TestCase):
    """The answer parser, fed whole and a byte (or a few) at a time."""

    def test_table(self):
        for name, data, want in REPLIES:
            for step in (None, 1, 7):
                if step == 1 and len(data) > 5000:
                    continue
                with self.subTest(name=name, step=step):
                    self.assertEqual(parse(data, step), want)

    def test_limits(self):
        blob = b"a" * (64 << 10)
        start = time.monotonic()
        self.assertEqual(parse(b"HTTP/1.1 200 OK\r\nX: " + blob * 2, 4096)[0][1],
                         "bad answer from the server (headers too long)")
        line = b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n\r\ndata: " + b"a" * (1 << 20) + b"aa"
        self.assertEqual(parse(line, 65536)[0][1], "bad answer from the server (line too long)")
        body = b"HTTP/1.1 500 X\r\n\r\n" + b"a" * ((1 << 20) + 2)
        self.assertEqual(parse(body, 65536)[0][1], "bad answer from the server (too long)")
        # Byte-at-a-time headers are searched only where new bytes arrived (no quadratic search).
        self.assertEqual(parse(b"HTTP/1.1 200 OK\r\nX: " + b"a" * 60000 + b"\r\n\r\n", 1), [DONE])
        self.assertLess(time.monotonic() - start, 10)

    def test_control_characters_dropped(self):
        self.assertEqual(chat.clean("a\x1b]52;c;QUJD\x07b\x9b31m\u202ee\ud83d\u2028\u2066f\x08"),
                         "a]52;c;QUJDb31mef")


class RawServer:
    """A server on 127.0.0.1 (47000-49000) that answers each connection with the next payload."""

    def __init__(self, payloads):
        self.sock = socket.socket()
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        while True:
            try:
                self.sock.bind(("127.0.0.1", random.randrange(47000, 49000)))
                break
            except OSError:
                pass
        self.sock.listen(4)
        self.port = self.sock.getsockname()[1]
        self.payloads = list(payloads)
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        for payload in self.payloads:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            conn.settimeout(2)
            try:
                conn.recv(65536)
                conn.sendall(payload)
            except OSError:
                pass
            conn.close()

    def close(self):
        self.sock.close()


class Hostile(unittest.TestCase):
    """Whatever the server sends, the whole chat stays up and says what went wrong."""

    def test_chat_survives(self):
        cases = [
            (H + ev([1]) + tok("one") + END, "fake-model:1b › one"),
            (H + ev({"choices": "abc"}) + tok("two") + END, "fake-model:1b › two"),
            (H + ev({"choices": [{"delta": "abc"}]}) + tok("three") + END, "fake-model:1b › three"),
            (H + ev({"choices": [{"delta": {"content": 5}}]}) + tok("four") + END, "fake-model:1b › four"),
            (H + ev({"usage": {"decoding_speed_tps": "fast", "completion_tokens": []}, "choices": []})
             + tok("five") + END, "fake-model:1b › five"),
            (H + ev(b"[" * 200000) + tok("six") + END, "fake-model:1b › six"),
            (H + ev(b'{"choices":[{"delta":{"content":"a\\ud83d b \\u202eseven"}}]}') + END,
             "fake-model:1b › a b seven"),
            (H + tok("x") + ev(b'{"choices": [], "usage": {"decoding_speed_tps": NaN, "completion_tokens": 3}}')
             + END, "fake-model:1b › x"),
            (H + tok("y") + ev({"choices": [], "usage": {"decoding_speed_tps": 1e308, "completion_tokens": 3}})
             + END, "fake-model:1b › y"),
            (H + tok("z") + ev({"choices": [], "usage": {"decoding_speed_tps": 7.0, "completion_tokens": 10 ** 30}})
             + END, "fake-model:1b › z"),
            (H + b"-5\r\nabc", "request failed: bad answer from the server"),
            (b"HTTP/1.1 200 OK\r\nX: " + b"a" * (70 << 10), "request failed: bad answer from the server"),
        ]
        server = RawServer([c[0] for c in cases])
        try:
            r = pty_chat.run([f"q{i}" for i in range(len(cases))], cols=100,
                             url=f"http://127.0.0.1:{server.port}")
        finally:
            server.close()
        self.assertTrue(all(a["ok"] for a in r["answers"]), r["answers"])
        self.assertEqual(r["exit"], 0)
        screen = vt.Screen(100)
        screen.feed(r["output"].decode())
        text = screen.text()
        for _, want in cases:
            self.assertIn(want, text)
        self.assertNotIn("tok/s", text)  # the bad usage block isn't shown


# --- the keyboard and signals during an answer -----------------------------------------------

def echo_on(fd):
    return bool(termios.tcgetattr(fd)[3] & termios.ECHO)


class Keys(PtyHelpers, unittest.TestCase):
    def test_typing_during_an_answer(self):
        state = {}

        def during(s):
            if "typed" in state:
                return
            s.pump(1.0)
            state["echo"] = echo_on(s.fd)
            s.send(b"next que")  # typed while the answer streams
            s.pump(0.3)
            state["typed"] = len(s.out)

        r = pty_chat.run(["hello", "stion"], cols=60, rate=40, tokens=80, during=during)
        self.assertFalse(state["echo"], "typed keys are echoed during an answer")
        text = self.screen(r, 60).text()
        # Nothing typed landed in the answer; it waited for the next prompt, then went out whole.
        answer = text.split("you › hello", 1)[1].split("tok/s", 1)[0]
        self.assertNotIn("que", answer)
        self.assertIn("you › next question", text)
        self.assertEqual(text.count("tok/s"), 2)
        self.assertCursorRestored(r["output"].decode())

    def test_echo_comes_back(self):
        # (At the prompt readline runs the terminal without echo itself; after the chat quits
        # the echo must be on again.)
        server, port = pty_chat.start_server(200, 20)
        try:
            s = pty_chat.Session([sys.executable, "-I", pty_chat.CHAT, f"http://127.0.0.1:{port}", "m:1b", "0"],
                                 60, 24, {"PATH": "/usr/bin", "TERM": "xterm-256color", "LANG": "C.UTF-8"})
            self.assertTrue(s.wait_for(pty_chat.PROMPT_RX, 10))
            s.send(b"hello\r")
            self.assertTrue(s.wait_for(rb"tok/s", 30))
            s.pump(0.3)
            s.send(b"/exit\r")
            self.assertEqual(s.finish(), 0)
            self.assertTrue(echo_on(s.fd))
            os.close(s.fd)
        finally:
            server.terminate()
            server.wait()
            server.stdout.close()

    def test_ctrl_z_is_ignored(self):
        state = {}

        def during(s):
            s.pump(1.0)
            s.send(b"\x1a")
            s.pump(0.5)
            with open(f"/proc/{s.pid}/stat") as f:
                state["state"] = f.read().rsplit(")", 1)[1].split()[0]

        r = pty_chat.run(["hello"], cols=60, rate=40, tokens=80, during=during)
        self.assertNotEqual(state["state"], "T", "Ctrl+Z stopped the chat mid-answer")
        self.assertTrue(r["answers"][0]["ok"])
        self.assertEqual(r["exit"], 0)

    def test_signals_restore_the_terminal(self):
        server, port = pty_chat.start_server(30, 400)
        try:
            for sig in (signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT):
                with self.subTest(signal=sig.name):
                    s = pty_chat.Session([sys.executable, "-I", pty_chat.CHAT, f"http://127.0.0.1:{port}", "m:1b",
                                          "0"], 60, 24, {"PATH": "/usr/bin", "TERM": "xterm-256color",
                                                         "COLORTERM": "truecolor", "LANG": "C.UTF-8"})
                    self.assertTrue(s.wait_for(pty_chat.PROMPT_RX, 10))
                    s.send(b"hello\r")
                    s.pump(1.5)
                    self.assertFalse(echo_on(s.fd))
                    os.kill(s.pid, sig)
                    self.assertEqual(s.finish(), 128 + sig)
                    self.assertTrue(echo_on(s.fd))
                    raw = bytes(s.out).decode("utf-8", "replace")
                    self.assertGreater(raw.rfind("\033[?25h"), raw.rfind("\033[?25l"))
                    os.close(s.fd)
        finally:
            server.terminate()
            server.wait()
            server.stdout.close()


# --- odd input at odd widths (from the review's fuzzer) --------------------------------------

ATOMS = ["word", "a", "supercalifragilisticexpialidocious", " ", "  ", "\n", "\n\n", "\t", "- ", "12. ",
         "* ", "> ", "```\n", "~~~\n", "日本語", "한글", "🚀", "👨\u200d👩\u200d👧", "e\u0301", "\u0301",
         "❤\ufe0f", "🇯🇵", "\u200b", "\u00ad", "ｆｕｌｌ", "https://example.com/a/b/c/d/e/f/g?x=1&y=2",
         "    indented", "x" * 50, ".", ",", "\u202e", "\u2028", "َ", "ก็", "🏽", "\ufeff"]
ACCENT = "38;2;139;203;177"


def fuzz(seed, width, anim, resize=()):
    rng = random.Random(seed)
    text = "".join(rng.choice(ATOMS) for _ in range(rng.randint(5, 80)))
    view, out = make_view(width + 1, anim=anim)
    view.begin("m ›")
    view.waiting = None
    rs, t = random.Random(seed + 1), 100.0
    for piece in chunks(text, rng, 6):
        if resize and rs.random() < 0.1:
            view.term.fixed_width = rs.choice(resize)
            view.check_size()
        view.feed(chat.clean(piece), "text", t)
        view.flush(t)
        dt = rs.choice([0.01, 0.04, 0.2, 1.0])
        if anim and dt >= 0.2:
            view.tick(t + dt / 2)
        t += dt
    view.end()
    screen = vt.Screen(max((width,) + tuple(resize)) + 1)
    screen.feed("".join(out.data))
    return text, screen


def visible(s):
    return "".join(c for c in s if not c.isspace())


class Fuzz(unittest.TestCase):
    def test_invariants(self):
        for width in (3, 10, 20, 39, 79):
            for seed in range(40):
                with self.subTest(width=width, seed=seed):
                    text, a = fuzz(seed, width, True)
                    _, b = fuzz(seed, width, False)
                    self.assertEqual(a.soft_wraps, 0)
                    self.assertEqual(visible(a.text()), visible("m›" + chat.clean(text)))
                    self.assertEqual(a.text(), b.text())  # animations change colours, never text
                    for line in a.text().split("\n"):
                        self.assertLessEqual(sum(vt.width(c) for c in line), width)
                    left = [c[0] for line in a.lines for c in line if c[0].strip() and ACCENT in c[1]
                            and "1;" not in c[1]]
                    self.assertEqual(left, [], "text left in the accent colour")

    def test_resizes(self):
        for seed in range(40):
            with self.subTest(seed=seed):
                text, a = fuzz(seed, 40, True, resize=(20, 40, 10, 60))
                self.assertEqual(a.soft_wraps, 0)
                self.assertEqual(visible(a.text()).replace("\ufe0f", ""),
                                 visible("m›" + chat.clean(text)).replace("\ufe0f", ""))

    def test_review_cases(self):
        cases = [(10, "12. \t    indented text that goes on"), (10, "\t\t  > quoted text that wraps"),
                 (79, "intro\n" + " " * 90 + "word more text here"), (79, "- " + " " * 85 + "item text")]
        for width, text in cases:
            for anim in (True, False):
                with self.subTest(width=width, text=text[:12], anim=anim):
                    view, out = make_view(width + 1, anim=anim)
                    view.begin("m ›")
                    view.waiting = None
                    view.feed(text, "text", 1.0)
                    view.end()
                    screen = vt.Screen(width + 1)
                    screen.feed("".join(out.data))
                    self.assertEqual(screen.soft_wraps, 0)
                    self.assertTrue(all(sum(vt.width(c) for c in line) <= width
                                        for line in screen.text().split("\n")), screen.text())

    def test_tiny_terminals(self):
        for width in (1, 2, 3, 5):
            for anim in (True, False):
                with self.subTest(width=width, anim=anim):
                    view, out = make_view(width + 1, anim=anim)
                    view.begin("fake-model:1b ›")
                    view.waiting = None
                    view.feed(PARAGRAPH + MIXED, "text", 1.0)
                    view.end()
                    screen = vt.Screen(width + 1)
                    screen.feed("".join(out.data))
                    self.assertEqual(screen.soft_wraps, 0)

    def test_words_settle_whole_at_npu_speed(self):
        # 6.4 tok/s: 156 ms between pieces, longer than FADE. A word split across two pieces
        # must not settle its first half while the second is on its way.
        view, out = make_view(60)
        view.begin("m ›")
        view.waiting = None
        t = 100.0
        for piece in ["On this la", "ptop the N", "PU sits"]:
            view.feed(piece, "text", t)
            view.flush(t)
            wait = view.timeout(t)
            self.assertGreaterEqual(wait, chat.FADE - 0.001)  # no 10 ms wake-ups
            view.tick(t + min(wait, 0.155))
            screen = vt.Screen(61)
            screen.feed("".join(out.data))
            for word in screen.text().split("m ›", 1)[1].split():
                start = screen.text().split("\n")[0].index(word)
                styles = {screen.lines[0][k][1] for k in range(start, start + len(word))}
                self.assertEqual(len(styles), 1, (piece, word, styles))
            t += 0.156
        # Once the text stalls, the last word settles too.
        view.tick(t + chat.STALL)
        screen = vt.Screen(61)
        screen.feed("".join(out.data))
        self.assertFalse([c for c in screen.lines[0] if c[0].strip() and ACCENT in c[1] and "1;" not in c[1]])

    def test_words_settle_whole(self):
        view, out = make_view(40)
        view.begin("m ›")
        view.waiting = None
        view.feed("hel", "text", 1.0)
        view.flush(1.0)
        view.feed("lo wo", "text", 1.1)
        view.flush(1.2)  # "hel" is old enough, but "lo" isn't: the word stays new as a whole
        screen = vt.Screen(41)
        screen.feed("".join(out.data))
        word = [c[1] for c in screen.lines[0][4:9]]
        self.assertEqual(len(set(word)), 1, word)
        self.assertIn(ACCENT, word[0])


class ThemeFiles(unittest.TestCase):
    def test_refuses_odd_files(self):
        with tempfile.TemporaryDirectory() as d:
            fifo = os.path.join(d, "fifo")
            os.mkfifo(fifo)
            zero = os.path.join(d, "zero")
            os.symlink("/dev/zero", zero)
            deep = os.path.join(d, "deep.toml")
            with open(deep, "w") as f:
                f.write("a = " + "[" * 100000 + "]" * 100000)
            big = os.path.join(d, "big.toml")
            with open(big, "w") as f:
                f.write('accent = "#8bcbb1"\n' + "# padding\n" * 10000)
            start = time.monotonic()
            for path in (fifo, zero, deep, big, d):
                with self.subTest(path=os.path.basename(path)):
                    self.assertEqual(chat.read_theme(path), {})
            self.assertLess(time.monotonic() - start, 5)


class Recipient(unittest.TestCase):
    """HANCORE (0.15.1): every request checks the server end of its own connection before sending.
    A real listener of ours on a test port passes; another account's is simulated by injecting
    /proc/net/tcp content (no second UID without root)."""

    def setUp(self):
        self.srv = socket.socket()
        self.srv.bind(("127.0.0.1", 0))
        port = self.srv.getsockname()[1]
        if not 47000 <= port <= 49000:  # keep to the agreed test range
            self.srv.close()
            self.srv = socket.socket()
            for port in range(47000 + os.getpid() % 1000, 49000):
                try:
                    self.srv.bind(("127.0.0.1", port))
                    break
                except OSError:
                    continue
        self.port = self.srv.getsockname()[1]
        self.assertNotIn(self.port, (52625, 6669))
        self.srv.listen(4)
        self.received = []
        self.stop = False
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()
        self.real_tcp = chat.PROC_NET_TCP
        self.tmp = tempfile.mkdtemp(prefix="chat-recipient-")

    def serve(self):
        self.srv.settimeout(0.2)
        while not self.stop:
            try:
                conn, _ = self.srv.accept()
            except OSError:
                continue
            conn.settimeout(0.5)
            data = b""
            try:
                while True:
                    b = conn.recv(65536)
                    if not b:
                        break
                    data += b
            except OSError:
                pass
            self.received.append(data)
            conn.close()

    def tearDown(self):
        chat.PROC_NET_TCP = self.real_tcp
        self.stop = True
        self.thread.join(2)
        self.srv.close()
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def fake_table(self, sock, uid, copies=1, state="01"):
        """A /proc/net/tcp holding the server end of `sock`'s connection, owned by `uid`."""
        ours, theirs = sock.getsockname(), sock.getpeername()
        line = (f"   0: {chat.proc_net_addr(*theirs)} {chat.proc_net_addr(*ours)} {state} 00000000:00000000 "
                f"00:00000000 00000000 {uid:5d}        0 123 1 0000000000000000 20 4 0 10 -1\n")
        path = os.path.join(self.tmp, "tcp")
        with open(path, "w") as f:
            f.write("  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n")
            f.write(line * copies)
        chat.PROC_NET_TCP = path

    def connect(self):
        s = socket.create_connection(("127.0.0.1", self.port), timeout=2)
        self.addCleanup(s.close)
        return s

    def test_our_own_listener_passes(self):
        self.assertTrue(chat.connection_owned(self.connect()))

    def test_another_accounts_listener_fails(self):
        s = self.connect()
        self.fake_table(s, os.getuid() + 1)
        self.assertFalse(chat.connection_owned(s))

    def test_no_match_two_matches_or_wrong_state_fail(self):
        s = self.connect()
        for kw in ({"copies": 0}, {"copies": 2}, {"state": "0A"}, {"state": "06"}):
            with self.subTest(**kw):
                self.fake_table(s, os.getuid(), **kw)
                self.assertFalse(chat.connection_owned(s, wait=0.002))

    def test_uid_0_before_accept_then_ours_passes(self):
        """Gate N4: older kernels show UID 0 until the server accepts; keep retrying."""
        s = self.connect()
        self.fake_table(s, 0)
        path = chat.PROC_NET_TCP

        def later():
            time.sleep(0.01)
            ours, theirs = s.getsockname(), s.getpeername()
            line = (f"   0: {chat.proc_net_addr(*theirs)} {chat.proc_net_addr(*ours)} 01 00000000:00000000 "
                    f"00:00000000 00000000 {os.getuid():5d}        0 123 1 0000000000000000 20 4 0 10 -1\n")
            tmp = path + ".new"
            with open(tmp, "w") as f:
                f.write("  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n" + line)
            os.replace(tmp, path)
        t = threading.Thread(target=later)
        t.start()
        self.assertTrue(chat.connection_owned(s))
        t.join()

    def test_foreign_until_the_deadline_fails_closed(self):
        s = self.connect()
        self.fake_table(s, os.getuid() + 1)
        t0 = time.monotonic()
        self.assertFalse(chat.connection_owned(s))
        self.assertGreaterEqual(time.monotonic() - t0, 0.05)

    def test_unreadable_table_fails(self):
        chat.PROC_NET_TCP = os.path.join(self.tmp, "missing")
        self.assertFalse(chat.connection_owned(self.connect(), wait=0.002))

    def test_not_ipv4_fails(self):
        s6 = socket.socket(socket.AF_INET6)
        self.addCleanup(s6.close)
        self.assertFalse(chat.connection_owned(s6))

    def test_stream_sends_nothing_to_a_foreign_listener(self):
        real_create = socket.create_connection

        def create_then_fake(addr, timeout=None):
            s = real_create(addr, timeout=timeout)
            self.fake_table(s, os.getuid() + 1)
            return s
        chat.socket.create_connection = create_then_fake
        try:
            with self.assertRaises(ConnectionRefusedError) as cm:
                chat.Stream(f"http://127.0.0.1:{self.port}", {"model": "m", "messages": [{"role": "user", "content": "secret history"}]})
        finally:
            chat.socket.create_connection = real_create
        self.assertIn(f"port {self.port} isn't held by your account; stopped before sending", str(cm.exception))
        deadline = time.monotonic() + 2
        while not self.received and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertEqual(self.received, [b""])  # the listener got the connection but not one byte

    def test_stream_sends_to_our_listener(self):
        st = chat.Stream(f"http://127.0.0.1:{self.port}", {"model": "m", "messages": []})
        st.close()
        deadline = time.monotonic() + 2
        while not self.received and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertTrue(self.received and self.received[0].startswith(b"POST /v1/chat/completions"))

    def test_same_rule_as_the_proxy(self):
        spec = importlib.util.spec_from_file_location("proxy", os.path.join(os.path.dirname(HERE), "lib", "proxy.py"))
        proxy = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(proxy)
        rng = random.Random(7)
        client, server = ("127.0.0.1", 47123), ("127.0.0.1", 52625)
        for _ in range(200):
            lines = []
            for _ in range(rng.randrange(0, 4)):
                local = rng.choice([server, ("127.0.0.1", 47124), ("127.0.0.2", 52625)])
                remote = rng.choice([client, ("127.0.0.1", 47999)])
                lines.append(f" 0: {proxy.proc_net_addr(*local)} {proxy.proc_net_addr(*remote)} "
                             f"{rng.choice(['01', '0A', '06'])} 0:0 0:0 0 {rng.choice([1000, 1001, 0])} 0 1\n")
            self.assertEqual(chat.match_peer_uid(lines, server, client), proxy.match_peer_uid(lines, server, client))


if __name__ == "__main__":
    if "--print" in sys.argv:  # show what the wrapper does, to check goldens by eye
        for cols in (20, 40, 80):
            screen, _ = render(PARAGRAPH + MIXED, cols)
            print(f"--- {cols}\n{screen.text()}\n--- soft wraps {screen.soft_wraps}")
        sys.exit()
    unittest.main()

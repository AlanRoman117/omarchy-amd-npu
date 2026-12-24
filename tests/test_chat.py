#!/usr/bin/env python3
"""Tests for lib/chat.py. Standard library only; no NPU, no network beyond 127.0.0.1 test ports.

Run: python3 -I tests/test_chat.py        (add -v for names)
The pty tests start tests/fake_server.py on a free port above 47000 and run the real chat.
"""

import importlib.util
import os
import random
import re
import sys
import tempfile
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
        view.tick(1.0 + chat.FADE + 0.01)  # the text pauses: it settles in place
        screen.feed("".join(out.data[-1:]))
        self.assertEqual(screen.text(), "hello world" + chat.CURSOR)
        self.assertEqual(screen.styles(0)[:11], [""] * 11)
        self.assertEqual(view.fresh, 0)

    def test_timeouts_sleep_when_idle(self):
        view, _ = make_view(40, anim=False)
        self.assertIsNone(view.timeout(1.0))  # no animation: block until text arrives
        view, _ = make_view(40)
        self.assertIsNone(view.timeout(1.0))  # nothing on screen to animate


def pty_chat_prose():
    import fake_server
    return fake_server.PROSE * 3


class Pty(unittest.TestCase):
    """The whole chat in a pseudo-terminal against the fake server."""

    def screen(self, result, cols):
        s = vt.Screen(cols)
        s.feed(result["output"].decode())
        return s

    def test_chat_wraps_and_stats(self):
        r = pty_chat.run(["hello", "wide"], cols=50, rate=150, tokens=80)
        self.assertEqual(r["exit"], 0)
        self.assertTrue(all(a["ok"] for a in r["answers"]))
        s = self.screen(r, 50)
        self.assertEqual(s.soft_wraps, 0)
        self.assertRegex(s.text(), r"\d+\.\d tok/s · 80 tokens")
        raw = r["output"].decode()
        self.assertEqual(raw.count("\033[?25l"), raw.count("\033[?25h") - raw.count("\033[?2004h") * 0)

    def test_ctrl_c_stops_and_restores(self):
        r = pty_chat.run(["hello", "hello"], cols=60, rate=20, tokens=400, interrupt=1.5)
        raw = r["output"].decode()
        self.assertEqual(r["exit"], 0)
        self.assertEqual(raw.count("(stopped)"), 2)
        # Every hidden cursor is shown again, and the chat took the next message.
        self.assertEqual(raw.count("\033[?25l"), 2)
        self.assertEqual(raw.count("\033[?25h"), 2)
        self.assertTrue(raw.rfind("\033[?25h") > raw.rfind("\033[?25l"))
        # The terminal echoes ^C where the cursor is; the row is redrawn, so no text is doubled
        # or shifted: what's on screen is the start of the answer, word for word.
        lines = self.screen(r, 60).text().split("\n")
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


if __name__ == "__main__":
    if "--print" in sys.argv:  # show what the wrapper does, to check goldens by eye
        for cols in (20, 40, 80):
            screen, _ = render(PARAGRAPH + MIXED, cols)
            print(f"--- {cols}\n{screen.text()}\n--- soft wraps {screen.soft_wraps}")
        sys.exit()
    unittest.main()

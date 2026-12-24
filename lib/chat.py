#!/usr/bin/env python3
"""Terminal chat with the LLM loaded on the AMD NPU server (FastFlowLM, OpenAI API).

Usage: chat.py <server url> <model> <think 0|1> [--no-anim]
Commands: /reset clears the conversation, /exit (or Ctrl+D) quits, Ctrl+C stops an answer.
Pasted text, newlines included, is sent as one message when you press Enter.

On a terminal, answers are word-wrapped to its width (and follow a resize), in the current
Omarchy theme's colours. While the model works there is a small pulse, a cursor trails the text,
and new words arrive in the accent colour and settle to the text colour. AMD_NPU_CHAT_ANIM=0 or
--no-anim turns the animations off; NO_COLOR drops the colours; TERM=dumb gets plain wrapped text;
piped output is the plain answer, unchanged. Standard library only.
"""

import functools
import json
import math
import os
import re
import select
import signal
import socket
import sys
import time
import tomllib
import unicodedata
import urllib.parse

# Resizes are noticed through SIGWINCH rather than asking the terminal its size for every token.
# The handler goes in before readline is imported: readline then chains to it and still redraws
# the input line on a resize itself.
_resized = [True]


def _on_resize(signum, frame):
    _resized[0] = True


try:
    signal.signal(signal.SIGWINCH, _on_resize)
except (ValueError, OSError, AttributeError):  # not the main thread: ask every time
    _resized = None

try:
    import readline  # line editing and history for input()

    # Python turns bracketed paste off, which makes each line of a multi-line paste its own
    # message. With it on, a paste stays in the input line until Enter.
    readline.parse_and_bind("set enable-bracketed-paste on")
except ImportError:
    readline = None

# Model output is printed as text only: terminal control codes (cursor moves, OSC 52 clipboard
# writes, title changes) that pasted text might coax out of a model are dropped.
CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")

FRAME = 0.125  # seconds between animation frames (only while waiting, never while text arrives)
FADE = 0.15  # how long new text keeps the accent colour
STALL = 0.8  # no text for this long: the cursor starts to pulse
CURSOR = "▌"
LIST_MARKER = re.compile(r"[-*+•]|\d{1,3}[.)]")
HEX = re.compile(r"#[0-9a-fA-F]{6}")
THEME_FILE = os.path.join(os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state"),
                          "omarchy", "current", "theme", "colors.toml")
RESET = "\033[0m"


def clean(text):
    return CONTROL.sub("", text)


@functools.lru_cache(maxsize=4096)
def _wide_width(ch):
    if unicodedata.combining(ch) or unicodedata.category(ch) in ("Mn", "Me", "Cf"):
        return 0
    return 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1


def char_width(ch):
    """Terminal columns of one character (control characters are already gone)."""
    return 1 if ch < "\u0300" else _wide_width(ch)


def _width_safe(ch):
    """Characters whose width all terminals agree on (ASCII to Latin Extended, CJK, Hangul)."""
    return ch < "\u0300" or "\u3000" <= ch <= "\u9fff" or "\uac00" <= ch <= "\ud7a3" \
        or "\uff01" <= ch <= "\uff60"


def text_width(text):
    return len(text) if text.isascii() else sum(char_width(c) for c in text)


# --- terminal and theme ------------------------------------------------------------------------

def anim_wanted(env, argv):
    return "--no-anim" not in argv and env.get("AMD_NPU_CHAT_ANIM", "1").strip().lower() not in (
        "0", "off", "no", "false")


class Term:
    """What the output can do: plain (pipe), dumb (wrap only), or ANSI with a colour depth."""

    def __init__(self, out, env, anim=True):
        self.out = out
        try:
            self.tty = out.isatty()
            self.fd = out.fileno()
        except (AttributeError, ValueError, OSError):
            self.tty, self.fd = False, None
        term = env.get("TERM", "")
        self.ansi = self.tty and term not in ("", "dumb")
        if not self.ansi or env.get("NO_COLOR"):
            self.color = None
        elif env.get("COLORTERM", "").lower() in ("truecolor", "24bit"):
            self.color = "true"
        elif "256" in term:
            self.color = "256"
        else:
            self.color = "16"
        self.anim = self.ansi and anim
        self.fixed_width = None  # tests set this

    def width(self):
        """Columns to wrap at, or None for no wrapping (not a terminal)."""
        if self.fixed_width:
            return self.fixed_width
        if not self.tty:
            return None
        try:
            cols = os.get_terminal_size(self.fd).columns
        except OSError:
            cols = 80
        # The last column stays free: the terminal never sits in its "pending wrap" state, so the
        # column we count is always the one it's at, and the trailing cursor always fits.
        return max(cols - 1, 10)


def read_theme(path=THEME_FILE):
    """The palette keys used here from Omarchy's colors.toml, with omarchy-theme-color's fallbacks."""
    try:
        with open(path, "rb") as f:
            data = tomllib.load(f)
    except (OSError, ValueError):
        return {}
    # Only plain #rrggbb values reach an escape sequence (themes can come from anyone).
    colours = {k: v for k, v in data.items() if isinstance(v, str) and HEX.fullmatch(v)}

    def pick(*keys):
        return next((colours[k] for k in keys if k in colours), None)

    return {k: v for k, v in {
        "accent": pick("accent", "color4", "blue"),
        "background": pick("background", "bg", "color0"),
        "muted": pick("muted", "color8", "dark_foreground", "dark_fg"),
        "red": pick("red", "color1"),
        "green": pick("green", "color2"),
        "yellow": pick("yellow", "color3"),
        "blue": pick("blue", "color4"),
        "magenta": pick("magenta", "purple", "color5"),
        "cyan": pick("cyan", "color6"),
    }.items() if v}


def theme_stamp(path=THEME_FILE):
    try:
        st = os.stat(path)
        return (st.st_ino, st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def _rgb(hexcol):
    return int(hexcol[1:3], 16), int(hexcol[3:5], 16), int(hexcol[5:7], 16)


def _mix(a, b, f):
    return tuple(round(x + (y - x) * f) for x, y in zip(a, b))


def _xterm256(r, g, b):
    def level(v):
        return 0 if v < 48 else 1 if v < 115 else (v - 35) // 40
    cube = 16 + 36 * level(r) + 6 * level(g) + level(b)
    grey = 232 + min(23, max(0, (r + g + b) // 3 - 3) // 10)
    steps = [0, 95, 135, 175, 215, 255]
    cr = (steps[level(r)], steps[level(g)], steps[level(b)])
    gv = 8 + (grey - 232) * 10

    def dist(c):
        return sum((x - y) ** 2 for x, y in zip(c, (r, g, b)))
    return cube if dist(cr) <= dist((gv, gv, gv)) else grey


ANSI16 = {"red": 31, "green": 32, "yellow": 33, "blue": 34, "magenta": 35, "cyan": 36}


class Palette:
    """SGR strings for each style. Every one starts from a reset, so styles never leak."""

    def __init__(self, term, theme):
        self.ansi = term.ansi
        mode = term.color

        def fg(key, fallback):
            if mode is None:
                return ""
            col = theme.get(key)
            if col is None:
                return fallback
            r, g, b = _rgb(col)
            if mode == "true":
                return f"\033[38;2;{r};{g};{b}m"
            if mode == "256":
                return f"\033[38;5;{_xterm256(r, g, b)}m"
            # 16 colours: the ANSI colour whose theme value is nearest (Omarchy themes the
            # terminal's 16 colours, so this is the theme's own shade).
            best = min((k for k in ANSI16 if k in theme),
                       key=lambda k: sum((x - y) ** 2 for x, y in zip(_rgb(theme[k]), (r, g, b))),
                       default=None)
            return f"\033[{ANSI16[best]}m" if best else fallback

        if not self.ansi:
            self.sgr = dict.fromkeys(("text", "label", "you", "accent", "muted", "think", "error",
                                      "fresh", "cursor"), "")
            self.pulse = [""]
            self.fade = False
            return
        accent = fg("accent", "\033[36m")
        muted = fg("muted", "") if mode == "true" else ""
        dim = muted or "\033[2m"
        self.sgr = {
            "text": RESET,
            "label": RESET + "\033[1m" + accent,
            "you": RESET + "\033[1m",
            "accent": RESET + accent,
            "muted": RESET + dim,
            "think": RESET + dim,
            "error": RESET + fg("red", "\033[31m"),
            "fresh": RESET + accent,
            "cursor": RESET + accent,
        }
        # New text fades from the accent colour only when there is a colour to fade from.
        self.fade = bool(accent) and mode is not None
        if mode == "true" and "accent" in theme and "background" in theme:
            a, bg = _rgb(theme["accent"]), _rgb(theme["background"])
            self.pulse = [RESET + "\033[38;2;%d;%d;%dm" % _mix(bg, a, 0.25 + 0.75 * i / 7) for i in range(8)]
        else:
            self.pulse = [RESET + "\033[2m" + accent, RESET + accent, RESET + "\033[1m" + accent]


# --- the view: wrapped, styled, animated output -------------------------------------------------

class View:
    """Puts streamed text on the terminal.

    Words are never split at the edge: a word is printed as it arrives, and if it reaches the edge
    it is taken back and printed again on the next line. Only the current row is ever redrawn,
    and everything a batch of tokens changes goes out in one write.
    """

    def __init__(self, term, pal, write=None):
        self.term, self.pal = term, pal
        self._write = write or self._stdout
        self.buf = []
        self.width = term.width()
        self.eager = term.ansi  # can take a word back (needs \r); dumb terminals hold it instead
        self.style = "text"
        self.fence = False
        self._new_row()
        self._new_line()
        self.overlay = 0  # columns drawn after the text (cursor or pulse), erased before more text
        self.waiting = None  # start time while waiting for the first token
        self.last_text = 0.0
        self.fresh = 0  # entries still in the accent colour
        self.active = False  # an answer is streaming (the cursor and pulse only show then)
        self.sgr_now = ""  # the colour the terminal is in ("" = reset)

    @staticmethod
    def _stdout(s):
        sys.stdout.write(s)
        sys.stdout.flush()

    def _new_row(self):
        self.row = []  # [char, width, style, time printed fresh or 0]
        self.col = 0
        self.shown = 0  # entries of row already on screen
        self.dirty = False  # what's on screen differs from row: redraw it from column 0
        self.repaint = None  # or recolour the shown entries from this index on
        self.fresh_at = 0  # no entry before this index is fresh
        self.word = 0  # entries at the end of row that are the word in progress
        self.word_lead = 0  # spaces put just before that word (dropped if it moves)

    def _new_line(self):
        self.spaces = 0  # spaces seen after the last word, not placed yet
        self.hang = 0  # indent of wrapped lines in this paragraph (list items, indented text)
        self.line_start = True  # the first word of this source line hasn't ended yet
        self.lead = 0  # spaces before that first word
        self.marker = None  # width up to the end of a list marker, until the item's text starts
        self.src = ""  # start of the source line, for code fences
        self.src_col = 0

    # -- feeding text

    def feed(self, text, style="text", now=0.0):
        if not text:
            return
        self.style = style
        if self.width is None:  # not a terminal: the text as it came
            self.buf.append(text)
            return
        t = now if (style == "text" and self.term.anim and self.pal.fade) else 0
        if now:
            self.last_text = now
        for ch in text:
            if len(self.src) < 8:
                self.src += ch
            if ch == "\n":
                self.newline()
            elif ch == "\t":
                for _ in range(4 - self.src_col % 4):
                    self._space(t)
            elif ch == " ":
                self._space(t)
            else:
                w = char_width(ch)
                self.src_col += w
                if w == 2 and not self.fence:  # CJK can break between any two characters
                    self._end_word()
                    self._add(ch, w, t)
                    self._end_word()
                else:
                    self._add(ch, w, t)

    def _space(self, t):
        self.src_col += 1
        if self.fence:
            self._add(" ", 1, t)
        else:
            self._end_word()
            self.spaces += 1

    def _put(self, ch, w, style, t):
        self.row.append([ch, w, style, t])
        self.col += w
        if t:
            if not self.fresh:
                self.fresh_at = len(self.row) - 1
            self.fresh += 1

    def _add(self, ch, w, t):
        W = self.width
        if w == 0:  # combining marks ride on the character before them
            self._put(ch, 0, self.style, t)
            if self.word:
                self.word += 1
            return
        if self.fence:  # code: whitespace matters, so break at the edge instead of between words
            if self.col + w > W and self.col > self.hang:
                self._wrap()
            self._put(ch, w, self.style, t)
            return
        if not self.word:  # the first character of a word
            if self.line_start:
                self.lead = self.spaces
            if self.marker is not None:  # wrapped lines of a list item line up with its text
                self.hang = min(self.marker + self.spaces, W // 2)
                self.marker = None
            if self.col + self.spaces + w > W and self.col > self.hang:
                self._wrap()
            else:
                for _ in range(self.spaces):
                    self._put(" ", 1, self.style, 0)
                self.word_lead = self.spaces
            self.spaces = 0
        elif self.col + w > W:  # the word in progress has reached the edge
            word_w = sum(e[1] for e in self.row[-self.word:])
            start = self.col - word_w
            if start > self.hang and word_w + w <= W - self.hang:
                n = self.word
                moved = self._retract(n + self.word_lead)[-n:]
                self._wrap()
                for e in moved:
                    self._put(*e)
                self.word = n
            else:  # longer than a whole line (a URL, a hash): break it at the edge
                self._wrap()
        self._put(ch, w, self.style, t)
        self.word += 1

    def _retract(self, n):
        removed = self.row[len(self.row) - n:]
        del self.row[len(self.row) - n:]
        self.col -= sum(e[1] for e in removed)
        self.fresh -= sum(1 for e in removed if e[3])
        if len(self.row) < self.shown:
            self.shown = len(self.row)
            self.dirty = True
        return removed

    def _end_word(self):
        if self.word and self.line_start:
            first = "".join(e[0] for e in self.row[-self.word:])
            if LIST_MARKER.fullmatch(first):
                self.marker = self.lead + text_width(first)
                self.hang = self.marker + 1
            elif first == ">":
                self.hang = self.lead + 2
            else:
                self.hang = self.lead
            self.hang = min(self.hang, self.width // 2)
            self.line_start = False
        self.word = 0
        self.word_lead = 0

    def _wrap(self):
        """A line break the model didn't write: the paragraph goes on at its indent."""
        hang = self.hang
        self._finish_row()
        self.buf.append("\n")
        self._new_row()
        for _ in range(hang):
            self._put(" ", 1, "text", 0)

    def newline(self):
        """A line break in the text itself."""
        self._end_word()
        self._finish_row()
        self.buf.append("\n")
        src = self.src.lstrip()
        if src.startswith(("```", "~~~")):
            self.fence = not self.fence
        self._new_row()
        self._new_line()

    def line(self, *parts):
        """A whole line of (text, style) parts, wrapped like an answer but never animated."""
        for text, style in parts:
            self.feed(text, style)
        self.newline()
        self.flush()

    # -- drawing

    def _render(self, entries):
        # Colour codes go out only when the colour changes; the terminal keeps the last one
        # between writes, and every answer and line ends with a reset.
        sgr, out, cur = self.pal.sgr, [], self.sgr_now
        for ch, _, style, t in entries:
            if ch == " ":  # a space looks the same in any foreground colour
                out.append(ch)
                continue
            s = sgr["fresh"] if t else sgr[style]
            if s == RESET:
                s = ""
            if s != cur:
                # Every style starts with a reset, which isn't needed when the terminal is reset.
                out.append(s[len(RESET):] if not cur and s.startswith(RESET) else s or RESET)
                cur = s
            out.append(ch)
        self.sgr_now = cur
        return "".join(out)

    def _colour(self, s):
        if s != self.sgr_now:
            self.buf.append(s or RESET)
            self.sgr_now = s

    def _draw_row(self):
        if self.width is None:
            return
        n = len(self.row)
        if not self.eager:  # dumb terminal: hold back the word in progress until it ends
            n -= self.word + self.word_lead
        start = self.shown
        if not self.dirty and self.repaint is not None and self.repaint < self.shown:
            # Recolour the last few characters in place: step back over them, if their widths
            # are ones every terminal agrees on, else redraw the row.
            seg = self.row[self.repaint:self.shown]
            if all(_width_safe(e[0]) for e in seg):
                if self.overlay:
                    self.buf.append("\033[K")
                    self.overlay = 0
                back = sum(e[1] for e in seg)
                # Repaint up to the last settled character, then step over what is still fresh.
                k = len(seg)
                while k and (seg[k - 1][3] or seg[k - 1][0] == " "):
                    k -= 1
                skip = sum(e[1] for e in seg[k:])
                self.buf.append(f"\033[{back}D" + self._render(seg[:k]) + (f"\033[{skip}C" if skip else ""))
                start = self.shown
            else:
                self.dirty = True
        self.repaint = None
        if self.dirty:
            self.buf.append("\r" + self._render(self.row[:n]) + "\033[K")
            self.dirty = False
            self.overlay = 0
        elif n > start:
            if self.overlay:
                self.buf.append("\033[K")
                self.overlay = 0
            self.buf.append(self._render(self.row[start:n]))
        self.shown = max(n, 0)

    def _finish_row(self):
        self._settle(None)
        if self.word and not self.eager:
            self.word = self.word_lead = 0
        self._draw_row()
        if self.overlay:
            self.buf.append("\033[K")
            self.overlay = 0

    def _settle(self, now):
        """Text older than FADE (all of it when now is None) takes its own colour."""
        if not self.fresh:
            return
        cutoff = None if now is None else now - FADE
        row, first, keep = self.row, None, None
        for i in range(min(self.fresh_at, len(row)), len(row)):
            e = row[i]
            if not e[3]:
                continue
            if cutoff is None or e[3] <= cutoff:
                e[3] = 0
                self.fresh -= 1
                if first is None and i < self.shown:
                    first = i
            elif keep is None:
                keep = i
        self.fresh_at = len(row) if keep is None else keep
        if first is not None and (self.repaint is None or first < self.repaint):
            self.repaint = first
        if cutoff is None:
            self.fresh = 0

    def check_size(self):
        """Follow a resize: new text uses the new width; a row that no longer fits is ended."""
        if _resized is not None and self.term.fixed_width is None:
            if not _resized[0]:
                return
            _resized[0] = False
        w = self.term.width()
        if w is None or w == self.width:
            return
        self.width = w
        if self.col > w and self.row:
            # The terminal has re-flowed (or cut) this row, so it can't be redrawn: keep what's on
            # screen and go on below it.
            carry = self.row[self.shown:]
            if self.overlay:
                self.buf.append("\033[K")
                self.overlay = 0
            self.buf.append("\n")
            word = min(self.word, len(carry))
            self._new_row()
            self.row = carry
            self.col = sum(e[1] for e in carry)
            self.fresh = sum(1 for e in carry if e[3])
            self.word = word
        self.hang = min(self.hang, w // 2)

    def flush(self, now=None):
        if now is not None:
            self._settle(now)
        self._draw_row()
        self._cursor(self.pal.sgr["cursor"])
        if not self.active:
            self._colour("")
        if self.buf:
            self._write("".join(self.buf))
            self.buf = []

    # -- animation (only between tokens)

    def timeout(self, now):
        """Seconds until the next frame is due, or None to wait for text without waking up."""
        if not self.term.anim:
            return None
        if self.waiting is not None:
            return FRAME
        due = []
        if self.fresh:  # settle the last words once the text pauses (batches settle the rest)
            due.append(self.last_text + FADE)
        if self.style == "text" and self.last_text:
            due.append(self.last_text + STALL if now < self.last_text + STALL else now + FRAME)
        return max(0.01, min(due) - now) if due else None

    def _cursor(self, sgr, redraw=False):
        """The block that trails the text, drawn just after it (the terminal's cursor sits on it)."""
        if not (self.active and self.term.anim and self.waiting is None and self.width is not None
                and self.style != "think" and self.col < self.width):
            return
        if self.overlay and not redraw:
            return
        if self.overlay:
            self.buf.append("\033[K")
        self._colour(sgr)
        self.buf.append(CURSOR + "\b")
        self.overlay = 1

    def tick(self, now):
        if self.waiting is not None:
            self._pulse_dots(now)
        else:
            self._settle(now)
            self._draw_row()
            if self.last_text and now - self.last_text >= STALL:  # the text has paused: pulse
                self._cursor(self.pal.pulse[self._level(now, 0)], redraw=True)
            else:
                self._cursor(self.pal.sgr["cursor"])
        if self.buf:
            self._write("".join(self.buf))
            self.buf = []

    def _level(self, now, offset):
        phase = (now - (self.waiting or 0)) / 1.2 - offset
        n = len(self.pal.pulse)
        tri = abs((phase % 1.0) * 2 - 1)  # 1 -> 0 -> 1 over a period
        return min(n - 1, int((1 - tri) * n))

    def _pulse_dots(self, now):
        self._draw_row()
        room = self.width - self.col
        if room < 1:
            return
        frame = []
        dots = 3 if room >= 5 else 1
        for i in range(dots):
            frame.append(self.pal.pulse[self._level(now, i / 6)] + "•")
            if i < dots - 1:
                frame.append(" ")
        cols = dots * 2 - 1
        elapsed = int(now - self.waiting)
        if elapsed >= 2 and room >= cols + 6:
            label = f"  {elapsed}s"
            frame.append(self.pal.sgr["muted"] + label)
            cols += len(label)
        frame.append(RESET + "\033[K" + f"\033[{cols}D")
        self.buf.append("".join(frame))
        self.sgr_now = ""
        self.overlay = cols

    def begin(self, label):
        """Start an answer row with the model's name; the pulse runs until the first token."""
        self.check_size()
        if self.width is None:
            self.buf.append(label + " ")
        else:
            for ch in label:
                self._put(ch, char_width(ch), "label", 0)
            self._put(" ", 1, "text", 0)
            self.line_start = True
        self.active = True
        self.waiting = time.monotonic()
        if self.term.anim:
            self.buf.append("\033[?25l")  # the drawn cursor stands in for the terminal's
        self.flush()

    def end(self):
        """Close the answer: everything settled, cursor and pulse gone, styles reset."""
        self.active = False
        self.waiting = None
        if self.width is None:
            self.buf.append("\n")
        else:
            self._settle(None)
            self._end_word()
            blank = all(e[0] == " " for e in self.row)  # the answer ended with a line break
            self._finish_row()
            self._colour("")
            if blank:
                self.buf.append("\r\033[K" if self.eager else "\r" if self.row else "")
            else:
                self.buf.append("\n")
            self._new_row()
            self._new_line()
            self.fence = False
        self.style = "text"
        self.last_text = 0.0
        if self.term.anim:
            self.buf.append("\033[?25h")
        self.flush()


# --- talking to the server ----------------------------------------------------------------------

def error_text(obj):
    err = obj.get("error") if isinstance(obj, dict) else None
    if isinstance(err, dict):
        err = err.get("message") or err.get("code")
    return clean(str(err)) if err else None


class Stream:
    """One streamed answer, read from a plain socket in the main thread.

    poll() waits for the next token or the next animation frame, whichever comes first (with no
    animation due, recv() just waits), so a token costs one wake-up and nothing is buffered out
    of sight. The server is local: no proxy
    from the environment is ever used. Handles what the proxy and FastFlowLM send: a chunked
    event stream, or a JSON error with a Content-Length.
    """

    IDLE = 600  # seconds without a byte before giving up, as the old urllib timeout did

    def __init__(self, url, body):
        parts = urllib.parse.urlsplit(url)
        if parts.scheme != "http" or not parts.hostname:
            raise ValueError(f"not an http:// URL: {url}")
        port = parts.port or 80
        data = json.dumps(body).encode()
        self.sock = socket.create_connection((parts.hostname, port), timeout=10)
        self.sock.settimeout(self.IDLE)
        self.poll = select.poll()
        self.poll.register(self.sock, select.POLLIN)
        self.sock.sendall(
            f"POST {parts.path.rstrip('/')}/v1/chat/completions HTTP/1.1\r\nHost: {parts.hostname}:{port}\r\n"
            f"Content-Type: application/json\r\nContent-Length: {len(data)}\r\nConnection: close\r\n\r\n"
            .encode() + data)
        self.last = time.monotonic()
        self.raw = b""  # bytes not decoded yet
        self.status = None
        self.chunked = False
        self.length = None  # Content-Length, when not chunked
        self.left = 0  # bytes left in the current chunk
        self.crlf = False  # the CRLF after a chunk is still to come
        self.body = b""  # decoded body not parsed yet
        self.json = False
        self.eof = False

    def close(self):
        """Closing the connection is what tells the server to stop generating."""
        try:
            self.sock.close()
        except OSError:
            pass

    def read(self):
        """Read what has arrived (waiting for it if nothing has); returns [(kind, value)] with kind
        chunk, error or done."""
        data = self.sock.recv(65536)
        self.last = time.monotonic()
        if not data:
            self.eof = True
        self.raw += data
        if self.status is None:
            head, sep, rest = self.raw.partition(b"\r\n\r\n")
            if not sep:
                return [("error", "the connection closed early")] if self.eof else []
            self.raw = rest
            lines = head.decode("latin-1").split("\r\n")
            try:
                self.status = int(lines[0].split()[1])
            except (IndexError, ValueError):
                return [("error", "not an HTTP answer")]
            headers = {}
            for line in lines[1:]:
                key, _, value = line.partition(":")
                headers[key.strip().lower()] = value.strip()
            self.chunked = "chunked" in headers.get("transfer-encoding", "").lower()
            length = headers.get("content-length", "")
            self.length = int(length) if length.isdigit() else None
            self.json = "json" in headers.get("content-type", "") or self.status != 200
        self._decode()
        return self._events()

    def _decode(self):
        if not self.chunked:
            self.body += self.raw
            self.raw = b""
            if self.length is not None and len(self.body) >= self.length:
                self.eof = True
            return
        while self.raw:
            if self.crlf:
                if len(self.raw) < 2:
                    return
                self.raw, self.crlf = self.raw[2:], False
            if self.left == 0:
                line, sep, rest = self.raw.partition(b"\r\n")
                if not sep:
                    return
                try:
                    size = int(line.split(b";")[0], 16)
                except ValueError:
                    self.eof = True
                    return
                self.raw = rest
                if size == 0:
                    self.eof = True
                    return
                self.left = size
            piece = self.raw[:self.left]
            self.body += piece
            self.raw = self.raw[len(piece):]
            self.left -= len(piece)
            if self.left == 0:
                self.crlf = True

    def _events(self):
        if self.json:  # an error (FastFlowLM 1.0.9 sends some as JSON with HTTP 200 or 500)
            if not self.eof:
                return []
            try:
                message = error_text(json.loads(self.body))
            except ValueError:
                message = None
            status = "" if self.status == 200 else f"HTTP {self.status}: "
            return [("error", status + (message or "no answer"))]
        events = []
        *lines, self.body = self.body.split(b"\n")
        for line in lines:
            line = line.strip()
            if not line.startswith(b"data:"):
                continue
            data = line[5:].strip()
            if data == b"[DONE]":
                return events + [("done", None)]
            try:
                chunk = json.loads(data)
            except ValueError:
                continue
            if isinstance(chunk, dict) and chunk.get("error"):
                return events + [("error", error_text(chunk))]
            events.append(("chunk", chunk))
        if self.eof:
            events.append(("done", None))
        return events


def ask(view, url, model, messages, think):
    """Stream one answer into the view. Returns (answer text, usage, outcome)."""
    body = {
        "model": model,
        "messages": messages,
        "stream": True,
        "chat_template_kwargs": {"enable_thinking": bool(think)},
    }
    answer, usage, outcome, stream = [], None, "ok", None
    view.begin(f"{model} ›")
    try:
        stream = Stream(url, body)
        finished = False
        while not finished:
            now = time.monotonic()
            wait = view.timeout(now)
            if wait is not None and not stream.poll.poll(math.ceil(wait * 1000)):
                if time.monotonic() - stream.last >= Stream.IDLE:
                    outcome = "timed out"
                    break
                view.check_size()
                view.tick(time.monotonic())
                continue
            view.check_size()
            now = time.monotonic()
            for kind, value in stream.read():  # everything that has arrived goes out in one write
                if kind == "chunk":
                    usage = value.get("usage") or usage
                    for choice in value.get("choices") or []:
                        delta = choice.get("delta") or {}
                        thought, text = delta.get("reasoning_content"), delta.get("content")
                        if thought:
                            view.waiting = None
                            view.feed(clean(thought), "think", now)
                        if text:
                            if view.style == "think":
                                view.newline()
                            view.waiting = None
                            answer.append(text)
                            view.feed(clean(text), "text", now)
                elif kind == "done":
                    finished = True
                else:
                    outcome = value or "the request failed"
                    finished = True
                if finished:
                    break
            view.flush(now)
    except KeyboardInterrupt:
        # The terminal echoed ^C where the cursor was, so the row is redrawn from column 0
        # rather than recoloured in place.
        view.dirty = view.eager
        outcome = "stopped"
    except (OSError, ValueError) as error:
        outcome = str(error) or type(error).__name__
    finally:
        if stream is not None:
            stream.close()
        view.end()
    return "".join(answer), usage, outcome


# --- the chat -----------------------------------------------------------------------------------

def prompt_text(pal, use_readline):
    # With readline, colour codes are marked invisible (\001...\002). Otherwise readline counts
    # them as text and wraps a long line in the wrong place, redrawing it over itself.
    def inv(s):
        return f"\001{s}\002" if (s and use_readline) else s
    return f"{inv(pal.sgr['you'])}you{inv(pal.sgr['accent'])} ›{inv(RESET if pal.ansi else '')} "


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    args = [a for a in argv if not a.startswith("--")]
    url, model, think = args[0], args[1], args[2] == "1"
    signal.signal(signal.SIGTERM, lambda signum, frame: sys.exit(128 + signum))
    term = Term(sys.stdout, os.environ, anim=anim_wanted(os.environ, argv))
    stamp = theme_stamp()
    pal = Palette(term, read_theme() if term.color else {})
    view = View(term, pal)
    use_readline = readline is not None and sys.stdin.isatty() and sys.stdout.isatty()

    # FastFlowLM's flash models (gemma4e-flash:e2b, ...) refuse any request with an earlier answer
    # in it, so each message goes on its own.
    single_turn = model.split(":")[0].endswith("-flash")
    view.line((model, "label"), (" on the AMD NPU  ", "text"),
              ("(paste text to summarize, /reset, /exit, Ctrl+C stops an answer)", "muted"))
    if single_turn:
        view.line(("A flash model: each message is answered on its own, without the earlier ones.", "muted"))
    view.line()
    messages = []
    while True:
        # Follow a theme change between messages (one stat per message).
        if term.color and theme_stamp() != stamp:
            stamp = theme_stamp()
            view.pal = pal = Palette(term, read_theme())
        try:
            prompt = input(prompt_text(pal, use_readline)).strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return
        if not prompt:
            continue
        if prompt in ("/exit", "/quit"):
            return
        if prompt == "/reset":
            messages = []
            view.line(("conversation cleared", "muted"))
            view.line()
            continue

        if single_turn:
            messages = []
        messages.append({"role": "user", "content": prompt})
        answer, usage, outcome = ask(view, url, model, messages, think)
        if outcome == "stopped":
            view.line(("(stopped)", "muted"))
        elif outcome != "ok":
            view.line((f"request failed: {outcome}", "error"))
            messages.pop()
            view.line()
            continue
        messages.append({"role": "assistant", "content": answer})
        if usage and usage.get("decoding_speed_tps"):
            view.line((f"{usage['decoding_speed_tps']:.1f} tok/s · {usage.get('completion_tokens', '?')} tokens",
                       "muted"))
        view.line()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:  # Ctrl+C between answers quits, like Ctrl+C at the prompt
        print()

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

Every request checks who answers before a byte is sent: the server end of that exact TCP
connection must belong to this account (connection_owned), the same check lib/proxy.py makes on
its own upstream connections. So if port 52625 changes hands while the chat is open, the next
message and the conversation so far are never sent to the new listener.
"""

import functools
import json
import math
import os
import re
import select
import signal
import socket
import stat
import struct
import sys
import termios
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
# writes, title changes) that pasted text might coax out of a model are dropped, and so are lone
# surrogates (from JSON \ud83d escapes; they can't be written out), the Unicode line and
# paragraph separators, and bidi overrides, which would reorder the text around them.
CONTROL = re.compile("[\x00-\x08\x0b-\x1f\x7f-\x9f\ud800-\udfff\u2028\u2029\u202a-\u202e\u2066-\u2069]")

FRAME = 0.25  # seconds between animation frames (only while waiting, never while text arrives)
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
    if ch == "\ufe0f":
        # Emoji presentation: terminals that know graphemes (foot, kitty, ghostty) draw the
        # character before it two columns wide. Counting one more column is harmless where they
        # don't; counting none would make the line too long where they do.
        return 1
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
    """What the output can do: plain (pipe), dumb (wrap only), or ANSI with a colour depth.

    `keys` is the terminal the user types into (stdin), when it is one: during an answer its echo
    is off, so keys typed meanwhile don't land in the middle of the text (they still reach the
    next prompt), and Ctrl+Z is ignored, so the answer can't be stopped with the cursor hidden.
    """

    def __init__(self, out, env, anim=True, keys=None):
        self.out = out
        self.keys = keys
        self._saved = None  # termios of `keys` while its echo is off
        self._tstp = None  # SIGTSTP handler to put back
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
        return max(cols - 1, 1)

    def quiet(self):
        """An answer starts: no echo of typed keys (ISIG stays, so Ctrl+C works), no Ctrl+Z."""
        if self.keys is not None and self._saved is None:
            try:
                self._saved = termios.tcgetattr(self.keys)
                attrs = list(self._saved)
                attrs[3] &= ~termios.ECHO
                termios.tcsetattr(self.keys, termios.TCSANOW, attrs)
            except (termios.error, OSError):
                self._saved = None
        if self.tty and self._tstp is None and hasattr(signal, "SIGTSTP"):
            try:
                self._tstp = signal.signal(signal.SIGTSTP, signal.SIG_IGN)
            except (ValueError, OSError):  # not the main thread
                self._tstp = None

    def loud(self):
        """The answer is over (or the chat is quitting): echo and Ctrl+Z as they were."""
        if self._saved is not None:
            saved, self._saved = self._saved, None
            try:
                termios.tcsetattr(self.keys, termios.TCSANOW, saved)
            except (termios.error, OSError):
                pass
        if self._tstp is not None:
            tstp, self._tstp = self._tstp, None
            try:
                signal.signal(signal.SIGTSTP, tstp)
            except (ValueError, OSError, TypeError):
                pass


THEME_MAX = 64 << 10  # a colors.toml is under 1 KiB; anything over this isn't one


def read_theme(path=THEME_FILE):
    """The palette keys used here from Omarchy's colors.toml, with omarchy-theme-color's fallbacks.

    Only a regular file of at most THEME_MAX bytes is read (never a FIFO, a device or a huge
    file), and anything wrong with it, deep nesting included, means no theme.
    """
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError:
        return {}
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > THEME_MAX:
            return {}
        raw = os.read(fd, THEME_MAX + 1)
        if len(raw) > THEME_MAX:
            return {}
        data = tomllib.loads(raw.decode("utf-8"))
    except Exception:  # OSError, UnicodeDecodeError, TOMLDecodeError, RecursionError, ...
        return {}
    finally:
        os.close(fd)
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
            elif ch == "\ufe0f" and (self.spaces or not self.row or self.row[-1][0] == " "
                                     or (not self.word and not self.fence)):
                continue  # emoji presentation after a space (or a wide character): nothing to change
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
        if ch == " ":
            t = 0  # spaces are never "new": they settle with nothing (see _settle)
        self.row.append([ch, w, style, t])
        self.col += w
        if t:
            if not self.fresh:
                self.fresh_at = len(self.row) - 1
            self.fresh += 1

    def _add(self, ch, w, t):
        W = self.width
        if w == 0:  # combining marks ride on the character before them
            if self.spaces and not self.word:  # ... a space, if that came last
                for _ in range(min(self.spaces, max(0, W - self.col))):
                    self._put(" ", 1, self.style, 0)
                self.spaces = 0
            self._put(ch, 0, self.style, t)
            if self.word:
                self.word += 1
            return
        if self.fence:  # code: whitespace matters, so break at the edge instead of between words
            if self.col + w > W and self.col > self.hang:
                self._break(ch)
            self._put(ch, w, self.style, t)
            return
        if not self.word:  # the first character of a word
            if self.line_start:
                self.lead = self.spaces
            if self.marker is not None:  # wrapped lines of a list item line up with its text
                self.hang = self._cap(self.marker + self.spaces)
                self.marker = None
            if self.col + self.spaces + w > W and self.col > self.hang:
                self._wrap()
            else:
                # At the start of a line there may be more spaces than room: keep what fits.
                n = min(self.spaces, max(0, W - self.col - w))
                for _ in range(n):
                    self._put(" ", 1, self.style, 0)
                self.word_lead = n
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
                self.word += self._break(ch)
        self._put(ch, w, self.style, t)
        self.word += 1

    def _break(self, ch):
        """Break at the edge; U+FE0F takes the character it widens (and its marks) along."""
        moved = []
        if ch == "\ufe0f" and self.row and self.row[-1][0] != " ":
            k = 1
            while k < len(self.row) and self.row[-k][1] == 0:
                k += 1
            moved = self._retract(k)
        self._wrap()
        for e in moved:
            self._put(*e)
        return len(moved)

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
            self.hang = self._cap(self.hang)
            self.line_start = False
        self.word = 0
        self.word_lead = 0

    def _cap(self, hang):
        """An indent leaves at least half the line, and room for a wide character."""
        return max(0, min(hang, self.width // 2, self.width - 2))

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
        last = len(entries) - 1
        for i, (ch, _, style, t) in enumerate(entries):
            # A space looks the same in any foreground colour, unless a mark sits on it (one may
            # still come when it is the last thing written).
            if ch == " " and i < last and entries[i + 1][1]:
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
        if self.repaint is not None:  # a mark can't be redrawn without the character it sits on
            while self.repaint > 0 and self.row[self.repaint][1] == 0:
                self.repaint -= 1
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
        # Whole words settle together: a word's colour never changes in its middle. A word is a
        # run of characters between spaces; a wide (CJK) character is a word of its own.
        cutoff = None if now is None else now - FADE
        row, first, keep = self.row, None, None
        n = len(row)
        # The word still arriving stays new as a whole until the text stalls: at the NPU's 6 to 7
        # tokens a second the gap between two pieces of one word is longer than FADE.
        open_at = self._open_word()
        if open_at is not None and cutoff is not None and now - self.last_text < STALL:
            n = open_at
            if any(e[3] for e in row[open_at:]):
                keep = open_at
        i = min(self.fresh_at, n)
        while i < n:
            if row[i][0] == " ":
                i += 1
                continue
            j = i + 1
            if row[i][1] != 2:
                while j < n and row[j][0] != " " and row[j][1] != 2:
                    j += 1
            newest = max(e[3] for e in row[i:j])
            if newest and (cutoff is None or newest <= cutoff):
                for k in range(i, j):
                    if row[k][3]:
                        row[k][3] = 0
                        self.fresh -= 1
                        if first is None and k < self.shown:
                            first = k
            elif newest and (keep is None or i < keep):
                keep = i
            i = j
        self.fresh_at = len(row) if keep is None else keep
        if first is not None and (self.repaint is None or first < self.repaint):
            self.repaint = first
        if cutoff is None:
            self.fresh = 0

    def _open_word(self):
        """Where the word that may still be arriving starts in the row, or None."""
        row = self.row
        if self.spaces or not row or row[-1][0] == " " or row[-1][1] == 2:
            return None  # a space came after it, or it is a wide character: it is complete
        i = len(row)
        while i > 0 and row[i - 1][0] != " " and row[i - 1][1] != 2:
            i -= 1
        return i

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
            # (Its newest word may keep the accent colour: recolouring it would need its position.)
            carry = self.row[self.shown:]
            if self.overlay:
                self.buf.append("\033[K")
                self.overlay = 0
            self.buf.append("\n")
            word = min(self.word, len(carry))
            self.hang = self._cap(self.hang)
            self._new_row()
            for _ in range(self.hang):
                self._put(" ", 1, "text", 0)
            while carry and carry[0][0] == " ":
                carry.pop(0)
            for e in carry:
                self._put(*e)
            self.word = min(word, len(carry))
            self.spaces = 0  # no stray space before the next word
        self.hang = self._cap(self.hang)

    def flush(self, now=None):
        if now is not None:
            self._settle(now)
        self._draw_row()
        self._cursor(self.pal.sgr["cursor"])
        if not self.active:
            self._colour("")
        self._emit()

    def _emit(self):
        # The buffer is emptied before writing, so a failed write is never sent again.
        if self.buf:
            data, self.buf = "".join(self.buf), []
            self._write(data)

    # -- animation (only between tokens)

    def timeout(self, now):
        """Seconds until the next frame is due, or None to wait for text without waking up."""
        if not self.term.anim:
            return None
        if self.waiting is not None:
            return FRAME
        due = []
        if self.fresh:  # settle the last words once the text pauses (batches settle the rest)
            open_at = self._open_word()
            if open_at is None or any(e[3] for e in self.row[min(self.fresh_at, open_at):open_at]):
                due.append(self.last_text + FADE)
            # (a word still arriving waits for the stall, which is due below anyway)
        if self.last_text:  # answer or thinking text: pulse the cursor once it stalls
            due.append(self.last_text + STALL if now < self.last_text + STALL else now + FRAME)
        return max(0.01, min(due) - now) if due else None

    def _cursor(self, sgr, redraw=False):
        """The block that trails the text, drawn just after it (the terminal's cursor sits on it)."""
        if not (self.active and self.term.anim and self.waiting is None and self.width is not None
                and self.col < self.width):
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
        self._emit()

    def _level(self, now, offset):
        phase = (now - (self.waiting or 0)) / 1.6 - offset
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
        self.term.quiet()
        self.active = True
        self.waiting = time.monotonic()
        if self.term.anim:
            self.buf.append("\033[?25l")  # the drawn cursor stands in for the terminal's
        self.check_size()
        if self.width is None:
            self.buf.append(label + " ")
        else:
            for ch in label:  # (only a very narrow terminal breaks the name)
                w = char_width(ch)
                if self.col + w > self.width and self.col:
                    self._wrap()
                self._put(ch, w, "label", 0)
            if self.col < self.width:
                self._put(" ", 1, "text", 0)
            self.line_start = True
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
        try:
            self.flush()
        finally:
            self.term.loud()


# --- talking to the server ----------------------------------------------------------------------

def error_text(obj):
    err = obj.get("error") if isinstance(obj, dict) else None
    if isinstance(err, dict):
        err = err.get("message") or err.get("code")
    return clean(str(err))[:300] if err else None


def _loads(data):
    """json.loads, or None for anything that isn't JSON (deep nesting included)."""
    try:
        return json.loads(data)
    except (ValueError, RecursionError):
        return None


class BadReply(Exception):
    pass


CHUNK_SIZE = re.compile(rb"[0-9A-Fa-f]{1,8}")
STATUS_LINE = re.compile(r"HTTP/1\.[01] ([1-5][0-9][0-9])(?: .*)?")
DIGITS = re.compile(r"[0-9]{1,15}")


class Reply:
    """One HTTP answer from the server, parsed as its bytes arrive (no socket here, so it's testable).

    Knows what the proxy and FastFlowLM send: a chunked event stream, or a JSON error with a
    Content-Length (a body that runs to the close also works). Anything else, or anything too big,
    ends the answer with an error, never silently as a normal end. feed() returns a list of
    (kind, value) with kind chunk (a parsed event, a dict), error (a message) or done.
    """

    MAX_HEAD = 64 << 10  # response headers
    MAX_LINE = 1 << 20  # an event line still without its newline
    MAX_JSON = 1 << 20  # a JSON error body

    def __init__(self):
        self.raw = bytearray()  # bytes not decoded yet
        self.scan = 0  # where to look for the end of the headers next
        self.status = None
        self.chunked = False
        self.length = None  # Content-Length, when not chunked
        self.left = 0  # bytes left in the current chunk
        self.crlf = False  # the CRLF after a chunk is still to come
        self.body = bytearray()  # decoded body not parsed yet
        self.line_scan = 0  # where to look for the next newline in body
        self.got = 0  # body bytes so far (for Content-Length)
        self.json = False
        self.eof = False  # the connection closed
        self.ended = False  # the body is complete
        self.over = False  # an error or the end was reported: nothing more

    def feed(self, data):
        """Bytes as they arrive; b"" when the connection has closed."""
        if self.over:
            return []
        if not data:
            self.eof = True
        self.raw += data
        try:
            events = self._parse()
        except BadReply as error:
            events = [("error", str(error))]
        if any(kind != "chunk" for kind, _ in events):
            self.over = True
        return events

    def _parse(self):
        while self.status is None:
            end = self.raw.find(b"\r\n\r\n", self.scan)
            if end < 0:
                if len(self.raw) > self.MAX_HEAD:
                    raise BadReply("bad answer from the server (headers too long)")
                if self.eof:
                    raise BadReply("the connection closed early")
                self.scan = max(0, len(self.raw) - 3)  # only new bytes are searched next time
                return []
            head = bytes(self.raw[:end])
            del self.raw[:end + 4]
            self.scan = 0
            lines = head.decode("latin-1").split("\r\n")
            m = STATUS_LINE.fullmatch(lines[0])
            if not m:
                raise BadReply("not an HTTP answer")
            status = int(m.group(1))
            if status < 200:  # an interim answer (100 Continue): the real one follows
                continue
            headers = {}
            for line in lines[1:]:
                key, _, value = line.partition(":")
                headers[key.strip().lower()] = value.strip()
            self.status = status
            self.chunked = "chunked" in headers.get("transfer-encoding", "").lower()
            length = headers.get("content-length")
            if length is not None and not self.chunked:
                if not DIGITS.fullmatch(length):
                    raise BadReply("bad answer from the server")
                self.length = int(length)
            self.json = "json" in headers.get("content-type", "") or status != 200
        try:
            self._decode()
        except BadReply as error:
            # Text that arrived whole before the bad part (in the same read) is still shown.
            try:
                events = self._events()
            except BadReply:
                events = []
            if any(kind != "chunk" for kind, _ in events):
                return events
            return events + [("error", str(error))]
        return self._events()

    def _decode(self):
        if not self.chunked:
            data, self.raw = self.raw, bytearray()
            if self.length is not None:
                data = data[:max(0, self.length - self.got)]
            self.got += len(data)
            self.body += data
            if self.length is not None and self.got >= self.length:
                self.ended = True
            elif self.eof:
                if self.length is not None:
                    raise BadReply("the connection closed early")
                self.ended = True
            return
        while not self.ended:
            if self.crlf:
                if len(self.raw) < 2:
                    break
                if self.raw[:2] != b"\r\n":
                    raise BadReply("bad answer from the server")
                del self.raw[:2]
                self.crlf = False
            if self.left == 0:
                line, sep, _ = self.raw.partition(b"\r\n")
                if not sep:
                    if len(self.raw) > 1024:
                        raise BadReply("bad answer from the server")
                    break
                size = line.split(b";", 1)[0].rstrip(b" \t")
                if not CHUNK_SIZE.fullmatch(size):
                    raise BadReply("bad answer from the server")
                del self.raw[:len(line) + 2]
                if int(size, 16) == 0:
                    self.ended = True  # (trailers, if any, are ignored)
                    break
                self.left = int(size, 16)
            if not self.raw:
                break
            piece = self.raw[:self.left]
            self.body += piece
            del self.raw[:len(piece)]
            self.left -= len(piece)
            if self.left == 0:
                self.crlf = True
        if self.eof and not self.ended:
            raise BadReply("the connection closed early")

    def _events(self):
        if self.json:  # an error (FastFlowLM 1.0.9 sends some as JSON with HTTP 200 or 500)
            if len(self.body) > self.MAX_JSON:
                raise BadReply("bad answer from the server (too long)")
            if not self.ended:
                return []
            message = error_text(_loads(bytes(self.body)))
            status = "" if self.status == 200 else f"HTTP {self.status}: "
            return [("error", status + (message or "no answer"))]
        events, lines = [], []
        if self.body.find(b"\n", self.line_scan) >= 0:  # only new bytes are searched
            *lines, self.body = self.body.split(b"\n")
        self.line_scan = len(self.body)
        if self.ended and self.body:  # a last line without its newline
            lines.append(self.body)
            self.body = bytearray()
        if len(self.body) > self.MAX_LINE:
            raise BadReply("bad answer from the server (line too long)")
        for line in lines:
            line = line.strip()
            if not line.startswith(b"data:"):
                continue
            data = line[5:].strip()
            if data == b"[DONE]":
                return events + [("done", None)]
            chunk = _loads(bytes(data))
            if not isinstance(chunk, dict):
                continue
            if chunk.get("error"):
                return events + [("error", error_text(chunk))]
            events.append(("chunk", chunk))
        if self.ended:
            events.append(("done", None))
        return events


# --- who answers -------------------------------------------------------------------------------
# The chat connects to 127.0.0.1:52625, which is plain TCP: anything listening there gets the
# whole conversation. Checked per connection, after connect() and before sending, on the
# connection's full 4-tuple, which can't change while the connection lives (no window between
# check and use). Same logic as lib/proxy.py's upstream_connection_owned (tests/test_chat.py
# checks they agree). PROC_NET_TCP is replaced by the tests.

PROC_NET_TCP = "/proc/net/tcp"
NOT_OURS = "port {port} isn't held by your account; stopped before sending"


def proc_net_addr(ip, port):
    """An IPv4 address and port as /proc/net/tcp prints them (host-order hex, 127.0.0.1 is 0100007F)."""
    return "%08X:%04X" % (struct.unpack("=I", socket.inet_aton(ip))[0], port)


def match_peer_uid(lines, local, remote):
    """The UID of the one ESTABLISHED socket whose local end is `local` and remote end is `remote`,
    or None if there isn't exactly one."""
    want_local, want_remote = proc_net_addr(*local), proc_net_addr(*remote)
    uids = []
    for line in lines:
        fields = line.split()
        if len(fields) > 7 and fields[1] == want_local and fields[2] == want_remote and fields[3] == "01":
            uids.append(fields[7])
    return int(uids[0]) if len(uids) == 1 and uids[0].isdigit() else None


def connection_owned(sock, wait=0.05):
    """True if the server end of this connected socket belongs to this account. Retries until that
    end shows our UID or `wait` seconds pass (older kernels show UID 0 for a connection not accepted
    yet, so a first foreign answer isn't final), then fails closed. IPv4 only (the server is
    127.0.0.1); anything else is False."""
    try:
        if sock.family != socket.AF_INET:
            return False
        ours, theirs = sock.getsockname()[:2], sock.getpeername()[:2]
    except OSError:
        return False
    deadline = time.monotonic() + wait
    while True:
        try:
            with open(PROC_NET_TCP) as f:
                next(f)
                uid = match_peer_uid(f, theirs, ours)  # the server's socket: local = them, remote = us
        except (OSError, ValueError, StopIteration, UnicodeDecodeError):
            uid = None
        if uid == os.getuid():
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.001)


class Stream:
    """One streamed answer, read from a plain socket in the main thread.

    poll() waits for the next token or the next animation frame, whichever comes first (with no
    animation due, recv() just waits), so a token costs one wake-up and nothing is buffered out
    of sight. The server is local: no proxy from the environment is ever used.
    """

    IDLE = 600  # seconds without a byte before giving up, as the old urllib timeout did

    def __init__(self, url, body):
        parts = urllib.parse.urlsplit(url)
        if parts.scheme != "http" or not parts.hostname:
            raise ValueError(f"not an http:// URL: {url}")
        port = parts.port or 80
        data = json.dumps(body).encode()
        self.reply = Reply()
        self.sock = socket.create_connection((parts.hostname, port), timeout=10)
        if not connection_owned(self.sock):
            self.sock.close()
            raise ConnectionRefusedError(NOT_OURS.format(port=port))
        self.sock.settimeout(self.IDLE)
        self.poll = select.poll()
        self.poll.register(self.sock, select.POLLIN)
        self.sock.sendall(
            f"POST {parts.path.rstrip('/')}/v1/chat/completions HTTP/1.1\r\nHost: {parts.hostname}:{port}\r\n"
            f"Content-Type: application/json\r\nContent-Length: {len(data)}\r\nConnection: close\r\n\r\n"
            .encode() + data)
        self.last = time.monotonic()

    def close(self):
        """Closing the connection is what tells the server to stop generating."""
        try:
            self.sock.close()
        except OSError:
            pass

    def read(self):
        """Read what has arrived (waiting for it if nothing has); returns Reply.feed's events."""
        data = self.sock.recv(65536)
        self.last = time.monotonic()
        return self.reply.feed(data)


def _number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def ask(view, url, model, messages, think):
    """Stream one answer into the view. Returns (answer text, usage, outcome)."""
    body = {
        "model": model,
        "messages": messages,
        "stream": True,
        "chat_template_kwargs": {"enable_thinking": bool(think)},
    }
    answer, usage, outcome, stream = [], None, "ok", None
    try:
        view.begin(f"{clean(model)} ›")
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
                    if isinstance(value.get("usage"), dict):
                        usage = value["usage"]
                    choices = value.get("choices")
                    for choice in choices if isinstance(choices, list) else ():
                        delta = choice.get("delta") if isinstance(choice, dict) else None
                        if not isinstance(delta, dict):
                            continue
                        thought, text = delta.get("reasoning_content"), delta.get("content")
                        if isinstance(thought, str) and thought:
                            view.waiting = None
                            view.feed(clean(thought), "think", now)
                        if isinstance(text, str) and text:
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
        # With the echo off (stdin is the terminal) Ctrl+C prints nothing. Otherwise the terminal
        # echoed ^C where the cursor was, so the row is redrawn from column 0.
        view.dirty = view.eager and view.term.keys is None
        outcome = "stopped"
    except Exception as error:  # whatever the server sends, the chat stays up
        outcome = clean(str(error))[:300] or type(error).__name__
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


def _quit(signum, frame):
    sys.exit(128 + signum)  # unwinds through the finally blocks that restore the terminal


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    args = [a for a in argv if not a.startswith("--")]
    url, model, think = args[0], args[1], args[2] == "1"
    for name in ("SIGTERM", "SIGHUP", "SIGQUIT"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), _quit)
    keys = sys.stdin.fileno() if sys.stdin.isatty() and sys.stdout.isatty() else None
    term = Term(sys.stdout, os.environ, anim=anim_wanted(os.environ, argv), keys=keys)
    try:
        chat(term, url, model, think)
    finally:
        # Last resort, whatever happened: typed keys echo again, the cursor shows, colours reset.
        term.loud()
        if term.ansi:
            try:
                sys.stdout.write("\033[?25h\033[0m")
                sys.stdout.flush()
            except (OSError, ValueError):
                pass


def chat(term, url, model, think):
    stamp = theme_stamp()
    pal = Palette(term, read_theme() if term.color else {})
    view = View(term, pal)
    use_readline = readline is not None and sys.stdin.isatty() and sys.stdout.isatty()
    model_shown = clean(model)

    # FastFlowLM's flash models (gemma4e-flash:e2b, ...) refuse any request with an earlier answer
    # in it, so each message goes on its own.
    single_turn = model.split(":")[0].endswith("-flash")
    view.line((model_shown, "label"), (" on the AMD NPU  ", "text"),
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
            messages.append({"role": "assistant", "content": answer})
            continue
        if outcome != "ok":
            view.line((f"request failed: {outcome}", "error"))
            messages.pop()
            continue
        messages.append({"role": "assistant", "content": answer})
        speed = usage.get("decoding_speed_tps") if usage else None
        tokens = usage.get("completion_tokens") if usage else None
        tokens = tokens if isinstance(tokens, int) and not isinstance(tokens, bool) else "?"
        if _number(speed) and 0 < speed < 1e6 and (tokens == "?" or 0 <= tokens < 1e9):
            view.line((f"{speed:.1f} tok/s · {tokens} tokens", "muted"))
        view.line()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:  # Ctrl+C between answers quits, like Ctrl+C at the prompt
        print()

"""A tiny terminal emulator for the chat tests: just what lib/chat.py writes.

Handles printable text (wide characters take two cells, from its own width table; U+FE0F
makes the character before it two cells wide, as foot draws it), CR, LF, BS, CSI K, CSI n C/D,
SGR and ?25 h/l (ignored, but the last colour of each cell is kept). A character written at
the last column wraps like a real terminal (deferred wrap); every such soft wrap is counted, and
the chat should never cause one. Standard library only.
"""

import bisect
import re

CSI = re.compile(r"\x1b\[([?0-9;]*)([A-Za-z])")

# Widths from a hand-written table, not unicodedata, so a width bug in lib/chat.py shows up as a
# line that is too long. Roughly what foot (with grapheme support) draws.
ZERO = [  # (first, last) code points drawn in no column
    (0x0300, 0x036F), (0x0483, 0x0489), (0x0591, 0x05BD), (0x0610, 0x061A), (0x064B, 0x065F),
    (0x0670, 0x0670), (0x06D6, 0x06DC), (0x0E31, 0x0E31), (0x0E34, 0x0E3A), (0x0E47, 0x0E4E),
    (0x1AB0, 0x1AFF), (0x1DC0, 0x1DFF), (0x200B, 0x200F), (0x2028, 0x202E), (0x2060, 0x2064),
    (0x20D0, 0x20FF), (0xFE00, 0xFE0E), (0xFE20, 0xFE2F), (0xFEFF, 0xFEFF),
    (0xE0000, 0xE0FFF),
]
WIDE = [  # (first, last) code points drawn in two columns
    (0x1100, 0x115F), (0x231A, 0x231B), (0x2329, 0x232A), (0x23E9, 0x23EC), (0x23F0, 0x23F0),
    (0x23F3, 0x23F3), (0x25FD, 0x25FE), (0x2614, 0x2615), (0x2648, 0x2653), (0x267F, 0x267F),
    (0x2693, 0x2693), (0x26A1, 0x26A1), (0x26AA, 0x26AB), (0x26BD, 0x26BE), (0x26C4, 0x26C5),
    (0x26CE, 0x26CE), (0x26D4, 0x26D4), (0x26EA, 0x26EA), (0x26F2, 0x26F3), (0x26F5, 0x26F5),
    (0x26FA, 0x26FA), (0x26FD, 0x26FD), (0x2705, 0x2705), (0x270A, 0x270B), (0x2728, 0x2728),
    (0x274C, 0x274C), (0x274E, 0x274E), (0x2753, 0x2755), (0x2757, 0x2757), (0x2795, 0x2797),
    (0x27B0, 0x27B0), (0x27BF, 0x27BF), (0x2B1B, 0x2B1C), (0x2B50, 0x2B50), (0x2B55, 0x2B55),
    (0x2E80, 0x303E), (0x3041, 0x33FF), (0x3400, 0x4DBF), (0x4E00, 0x9FFF), (0xA000, 0xA4CF),
    (0xA960, 0xA97F), (0xAC00, 0xD7A3), (0xF900, 0xFAFF), (0xFE10, 0xFE19), (0xFE30, 0xFE6F),
    (0xFF00, 0xFF60), (0xFFE0, 0xFFE6), (0x16FE0, 0x16FE4), (0x17000, 0x18AFF), (0x1B000, 0x1B2FF),
    (0x1F004, 0x1F004), (0x1F0CF, 0x1F0CF), (0x1F18E, 0x1F18E), (0x1F191, 0x1F19A),
    (0x1F200, 0x1F202), (0x1F210, 0x1F23B), (0x1F240, 0x1F248), (0x1F250, 0x1F251),
    (0x1F260, 0x1F265), (0x1F300, 0x1F320), (0x1F32D, 0x1F335), (0x1F337, 0x1F37C),
    (0x1F37E, 0x1F393), (0x1F3A0, 0x1F3CA), (0x1F3CF, 0x1F3D3), (0x1F3E0, 0x1F3F0),
    (0x1F3F4, 0x1F3F4), (0x1F3F8, 0x1F43E), (0x1F440, 0x1F440), (0x1F442, 0x1F4FC),
    (0x1F4FF, 0x1F53D), (0x1F54B, 0x1F54E), (0x1F550, 0x1F567), (0x1F57A, 0x1F57A),
    (0x1F595, 0x1F596), (0x1F5A4, 0x1F5A4), (0x1F5FB, 0x1F64F), (0x1F680, 0x1F6C5),
    (0x1F6CC, 0x1F6CC), (0x1F6D0, 0x1F6D2), (0x1F6D5, 0x1F6D7), (0x1F6DC, 0x1F6DF),
    (0x1F6EB, 0x1F6EC), (0x1F6F4, 0x1F6FC), (0x1F7E0, 0x1F7EB), (0x1F7F0, 0x1F7F0),
    (0x1F90C, 0x1F93A), (0x1F93C, 0x1F945), (0x1F947, 0x1F9FF), (0x1FA70, 0x1FAFF),
    (0x20000, 0x3FFFD),
]
_ZERO_START = [a for a, _ in ZERO]
_WIDE_START = [a for a, _ in WIDE]


def _in(table, starts, cp):
    i = bisect.bisect_right(starts, cp) - 1
    return i >= 0 and cp <= table[i][1]


def width(ch):
    cp = ord(ch)
    if cp < 0x300:  # (the soft hyphen U+00AD takes a column, as in glibc's wcwidth)
        return 1
    if _in(ZERO, _ZERO_START, cp):
        return 0
    return 2 if _in(WIDE, _WIDE_START, cp) else 1


class Screen:
    def __init__(self, cols):
        self.cols = cols
        self.lines = [[]]  # each line: list of [char, sgr]; scrollback is kept
        self.x = 0
        self.y = 0
        self.pending = False  # deferred wrap after writing the last column
        self.sgr = ""
        self.soft_wraps = 0
        self.orphans = {}  # line -> zero-width characters written at column 0
        self.line_redrawn = False  # a \r came: the line's orphans are being written again

    def _cell(self, x):
        line = self.lines[self.y]
        while len(line) <= x:
            line.append([" ", ""])
        return line

    def _down(self):
        self.y += 1
        if self.y == len(self.lines):
            self.lines.append([])

    def feed(self, data):
        i = 0
        while i < len(data):
            ch = data[i]
            if ch == "\x1b":
                m = CSI.match(data, i)
                if m:
                    params, final = m.groups()
                    n = int(params) if params.isdigit() else 1
                    if final == "m":
                        self.sgr = "" if params in ("", "0") else self.sgr + params + ";"
                    elif final == "K":
                        del self.lines[self.y][self.x:]
                        self.pending = False
                    elif final == "C":
                        self.x = min(self.cols - 1, self.x + n)
                        self.pending = False
                    elif final == "D":
                        self.x = max(0, self.x - n)
                        self.pending = False
                    i = m.end()
                    continue
                if data[i + 1:i + 2] in ("7", "8"):
                    i += 2
                    continue
                raise ValueError(f"unexpected escape at {data[i:i + 12]!r}")
            if ch == "\r":
                self.x = 0
                self.pending = False
                self.line_redrawn = True
            elif ch == "\n":  # a tty with onlcr turns \n into \r\n
                self.x = 0
                self.pending = False
                self._down()
            elif ch == "\b":
                self.pending = False
                self.x = max(0, self.x - 1)
            else:
                w = width(ch)
                glyph = ch
                if ch == "\ufe0f":  # emoji presentation: a narrow character before it widens
                    at = self.x if self.pending else self.x - 1
                    prev = self.lines[self.y][at] if 0 <= at < len(self.lines[self.y]) else None
                    if prev and prev[0] and width(prev[0][0]) == 1:
                        prev[0] += ch
                        w, glyph = 1, ""  # the second cell of the widened character
                if w == 0:
                    if self.x > 0:
                        cell = self._cell(self.x - 1)[self.x - 1]
                        cell[0] += ch
                    else:  # nothing to attach to; kept aside so no text goes missing
                        keep = "" if self.line_redrawn else self.orphans.get(self.y, "")
                        self.orphans[self.y] = keep + ch
                        self.line_redrawn = False
                    i += 1
                    continue
                if self.pending or self.x + w > self.cols:
                    self.soft_wraps += 1
                    self.x = 0
                    self._down()
                    self.pending = False
                line = self._cell(self.x + w - 1)
                line[self.x] = [glyph, self.sgr]
                if w == 2:
                    line[self.x + 1] = ["", self.sgr]
                self.x += w
                if self.x >= self.cols:
                    self.x = self.cols - 1
                    self.pending = True
            i += 1

    def text(self):
        return "\n".join((self.orphans.get(y, "") + "".join(c[0] for c in line)).rstrip()
                         for y, line in enumerate(self.lines)).rstrip("\n")

    def styles(self, y):
        return [c[1] for c in self.lines[y]]

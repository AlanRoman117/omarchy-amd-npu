"""A tiny terminal emulator for the chat tests: just what lib/chat.py writes.

Handles printable text (wide characters take two cells), CR, LF, BS, CSI K, CSI n C/D,
SGR and ?25 h/l (ignored, but the last colour of each cell is kept). A character written at
the last column wraps like a real terminal (deferred wrap); every such soft wrap is counted, and
the chat should never cause one. Standard library only.
"""

import re
import unicodedata

CSI = re.compile(r"\x1b\[([?0-9;]*)([A-Za-z])")


def width(ch):
    if ch < "\u0300":
        return 1
    if unicodedata.combining(ch) or unicodedata.category(ch) in ("Mn", "Me", "Cf"):
        return 0
    return 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1


class Screen:
    def __init__(self, cols):
        self.cols = cols
        self.lines = [[]]  # each line: list of [char, sgr]; scrollback is kept
        self.x = 0
        self.y = 0
        self.pending = False  # deferred wrap after writing the last column
        self.sgr = ""
        self.soft_wraps = 0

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
            elif ch == "\n":  # a tty with onlcr turns \n into \r\n
                self.x = 0
                self.pending = False
                self._down()
            elif ch == "\b":
                self.pending = False
                self.x = max(0, self.x - 1)
            else:
                w = width(ch)
                if w == 0:
                    if self.x > 0:
                        cell = self._cell(self.x - 1)[self.x - 1]
                        cell[0] += ch
                    i += 1
                    continue
                if self.pending or self.x + w > self.cols:
                    self.soft_wraps += 1
                    self.x = 0
                    self._down()
                    self.pending = False
                line = self._cell(self.x + w - 1)
                line[self.x] = [ch, self.sgr]
                if w == 2:
                    line[self.x + 1] = ["", self.sgr]
                self.x += w
                if self.x >= self.cols:
                    self.x = self.cols - 1
                    self.pending = True
            i += 1

    def text(self):
        return "\n".join("".join(c[0] for c in line).rstrip() for line in self.lines).rstrip("\n")

    def styles(self, y):
        return [c[1] for c in self.lines[y]]

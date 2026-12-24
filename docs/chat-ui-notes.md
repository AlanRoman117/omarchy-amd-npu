# Terminal chat: wrapping, theme colours, animations

Notes on the `lib/chat.py` rewrite (branch `chat-ui`, December 2026), for review. The Fable
review gate passed it with changes; the last section lists what changed after that review.

## What was wrong

- **Words were cut at the right edge.** The chat printed each token as it came and left line
  breaking to the terminal, which breaks at the last column, in the middle of a word. The header
  line had the same problem in a narrow window.
- **No colours beyond bold and dim**, and those went into pipes too (`amd-npu chat | tee` saved
  escape codes).
- **Some errors were silent.** FastFlowLM 1.0.9 answers some failures with a plain JSON body
  (HTTP 200 or 500) instead of a stream, or an error chunk in the middle of one. The old loop
  skipped anything that wasn't a `data:` line, so the answer was just empty.
- Performance was already fine: one `write()` per token. The rewrite had to keep that while adding
  wrapping and animations.

## What changed

**Wrapping (`View`).** Each character is placed by the chat, which counts columns itself
(`unicodedata`: East Asian wide and full-width characters count 2, combining marks 0). A word is
printed as soon as it arrives, so wrapping never delays text. If the word then reaches the edge, it
is taken back and printed again on the next line. Other rules:

- The last column stays empty. The terminal never wraps a line by itself, and the trailing cursor
  always fits.
- List items (`-`, `*`, `+`, `1.`, `1)`) and indented lines get a hanging indent, so wrapped lines
  line up with the item's text.
- Inside ``` or ~~~ fences, spaces are kept and lines break at the edge.
- CJK text can break between any two characters.
- A word longer than the line (a URL, a hash) breaks at the edge.
- Tabs become spaces to the next multiple of 4.

**Resizes.** A SIGWINCH handler sets a flag, and the width is read again at the next batch. The
handler is installed before `import readline`; readline chains to it and still redraws the input
line itself. New text uses the new width. If the current row no longer fits, the chat starts a new
line below it, because the terminal has already re-flowed or cut that row and it can't be redrawn.
Lines printed before the resize keep their breaks.

**Output modes (`Term`).**

| Output | Escape codes | Wrapping | Animations |
|---|---|---|---|
| Terminal (`TERM` set, not `dumb`) | yes | yes (a word moves when it hits the edge) | unless `AMD_NPU_CHAT_ANIM=0` or `--no-anim` |
| `TERM=dumb` | none | yes (the word in progress is held until it ends) | no |
| Not a terminal (pipe, file) | none | no (the text as it came) | no |

**Colours (`Palette`).** They are read from
`${XDG_STATE_HOME:-~/.local/state}/omarchy/current/theme/colors.toml`, the file Omarchy's shell
(`Commons/Color.qml`) and `omarchy-theme-color` read. The chat uses `accent` (the model name, the
cursor, new words, the pulse), `muted` (hints, thinking text, the speed line), `red` (errors) and
`background` (to fade the pulse). The fallbacks are the same as `omarchy-theme-color`'s
(`accent` → `color4` → `blue`, and so on).

- Only plain `#rrggbb` values are used, because a theme can come from anyone and its values end up
  in escape sequences.
- The file is checked once per message (one `stat`), so a theme switch shows from the next answer.
- With `COLORTERM=truecolor` (Omarchy's terminals set it) the theme's exact colours are used. With
  256 colours, the nearest xterm colours. With 16, the ANSI colour whose theme value is nearest to
  the accent (Omarchy themes the terminal's 16 colours, so that's the theme's own shade).
- With no theme file the accent is cyan. `NO_COLOR` drops every colour but keeps bold and dim.

**Animations.** They only run between tokens and never hold text back.

- **Pulse:** three dots after the model's name breathe in the accent colour while the model reads
  the message. After 2 s they show the seconds waited. 4 frames a second.
- **Trailing cursor:** an accent `▌` sits after the last character, of the answer or of the
  thinking text. The terminal's own cursor is hidden during an answer and shown again afterwards,
  also after Ctrl+C, an error or a signal. If no text arrives for 0.8 s (for example while
  dictation has the NPU), the cursor breathes.
- **Settling words:** new text is drawn in the accent colour and turns to the normal text colour
  0.15 s after the newest character of its word, once the word is complete (a space came after
  it). The word still arriving keeps the accent until the text stalls (0.8 s): at the NPU's 6 to
  7 tokens a second, two pieces of one word are about 156 ms apart, longer than 0.15 s. So whole
  words settle, never part of a word (a CJK character counts as a word), and the loop doesn't
  wake up while it waits for the rest of a word. Only the characters that settle are redrawn: the chat steps back
  with `CSI n D` and moves forward over what is still new. If those characters include any whose
  width terminals disagree on (emoji with variation selectors and similar), the whole row is
  redrawn from column 0 instead.

**The keyboard during an answer.** Echo is off on the input terminal from the first token request
to the end of the answer (ISIG stays on, so Ctrl+C still stops it), and SIGTSTP is ignored. Keys
typed meanwhile used to land in the middle of the text; now they wait in the terminal and reach
readline at the next prompt (an Enter typed meanwhile sends them as the next message). With echo
off, Ctrl+C no longer prints `^C` over the text. SIGTERM, SIGHUP and SIGQUIT exit through
`sys.exit`, so echo, cursor and colours are put back on every way out.

**Streaming (`Stream`, parsed by `Reply`).** It replaces urllib with a plain socket read in the main thread. The
socket's `poll()` waits for the next token or the next animation frame, whichever comes first.
With nothing to animate, `recv()` just waits. So a token still costs one wake-up and one `write()`,
and nothing sits in a buffer out of sight. The chat parses chunked encoding and Content-Length
bodies itself; they are the only two shapes the proxy and FastFlowLM send.

- Errors are now shown: HTTP status plus FastFlowLM's `error.message`, a plain JSON error with HTTP
  200, and an error chunk in the middle of a stream. The message is removed from the history, as
  for a failed connection.
- The parser has no socket, so it is tested byte by byte. Chunk sizes must be 1 to 8 hex digits
  and each chunk must end in CRLF; Content-Length must be ASCII digits; 1xx answers are skipped.
  Headers over 64 KiB, an event line over 1 MiB without its newline, or a JSON error body over
  1 MiB end the answer. Malformed, cut-short or oversized answers say "request failed: bad answer
  from the server" or "the connection closed early"; none ends silently as a normal answer.
- Events of the wrong shape (a list, a string for `choices` or `delta`, a number as text, a
  non-dict `usage`, JSON nested deep enough to overflow the parser) are skipped, and any other
  exception ends that answer with a message instead of the chat.
- Ctrl+C closes the socket, which tells the proxy and FastFlowLM to stop generating. The current
  row is then redrawn from column 0, because the terminal has echoed `^C` where the cursor was.
- The request is unchanged. The proxy's `Host` check passes, and no proxy from the environment is
  ever used, as before. The 600 s idle timeout stays.

**Unchanged:** history and `/reset`, flash models sent one message at a time, the `tok/s · N
tokens` line (from the final chunk's `usage`; FastFlowLM sends it without `stream_options`),
thinking text dimmed before the answer, bracketed paste, `/exit`, Ctrl+D, Ctrl+C at the prompt,
and exit code 0. Model output is still stripped of control characters before printing.

## Numbers

These were measured with `tests/bench_chat.py`: the chat in a 100-column pty against
`tests/fake_server.py`, which sends one SSE chunk per token, shaped like FastFlowLM's. CPU is the
chat process's own time, from `/proc/<pid>/task/*/schedstat`. Write calls come from
`/proc/<pid>/io`. Runs were on AC power, with 6 chats running in parallel.

| | tok/s | CPU per 1000 tokens | writes per token | bytes per token |
|---|---|---|---|---|
| old | 7 | 0.21 s | 1.03 | 4.4 |
| old | 25 | 0.18 s | 1.01 | 4.1 |
| new, animations on | 7 | 0.27 s | 1.04 | 38.0 |
| new, animations on | 25 | 0.26 s | 1.01 | 36.7 |
| new, `AMD_NPU_CHAT_ANIM=0` | 7 | 0.29 s | 1.03 | 6.4 |
| new, `AMD_NPU_CHAT_ANIM=0` | 25 | 0.28 s | 1.01 | 6.4 |

Run-to-run noise is about ±0.05 s. Most of the CPU goes on reading the stream (HTTP chunks plus
one `json.loads` per token), the same for old and new. At 25 tok/s, 0.25 s per 1000 tokens is
about 0.6% of one core.

- **While waiting** (a 10 s prefill): the pulse costs 12 ms of CPU, 53 writes and 4.6 KB (it was
  21 ms, 93 writes and 8.9 KB at 8 frames a second). Without animations it's 3 ms and 14 writes.
- **Real NPU** (gemma4-it:12b next to Whisper, 6.4 to 6.8 tok/s): 0.22 s per 1000 tokens, 1.2
  writes and about 50 bytes per token, animations on.

How the costs came down during the work:

- A reader thread with a queue cost a second wake-up per token. It became a single-threaded
  `poll()` loop.
- Asking the terminal its size for every token cost about 29 µs each time. That became the
  SIGWINCH flag.
- Bytes per token with animations went from 200 to 45. Colour codes are only sent when the colour
  changes (spaces never change it), and the still-new text is stepped over instead of re-sent.
- Settling waits for a pause in the text instead of waking up for every token.

## Tests

- `python3 -I tests/test_chat.py`: 39 tests, about 40 s. They check:
  - golden wraps at 20, 40 and 80 columns, also with 25 random chunkings each (inside words,
    between a letter and its accent);
  - words never split, at 5 more widths;
  - wide characters;
  - truecolor, 256 and 16 colours, `NO_COLOR`, `TERM=dumb` and pipes;
  - theme parsing (non-hex values are refused);
  - settling and idle wake-ups;
  - the whole chat in a pty: wrapping and stats, Ctrl+C (cursor restored, nothing doubled, no
    blank row), errors, `NO_COLOR` with animations off, a resize mid-stream, thinking text, and
    flash models;
  - the parser on a table of 24 good and broken answers, whole, a byte at a time and 7 bytes at a
    time, plus the size limits;
  - the whole chat against a raw server sending broken events and answers;
  - typing during an answer (nothing shows, the text reaches the next prompt), Ctrl+Z ignored,
    echo back after quitting, and SIGTERM, SIGHUP and SIGQUIT restoring echo and cursor;
  - a fuzzer (from the review): random text from odd pieces (ZWJ emoji, flags, combining marks,
    bidi controls, tabs, list markers, fences) at widths 3 to 79 and through resizes: no soft
    wraps, no line too wide, no text lost, the same text with and without animations, nothing
    left in the accent colour; the review's cases at width 10 and 79; terminals 2 to 6 columns
    wide;
  - theme files that are a FIFO, `/dev/zero`, a directory, deeply nested or too big.
- `python3 -I tests/pty_chat.py --cols 60 hello wide` shows the screen a run leaves.
- `python3 -I tests/demo.py` plays a scripted chat in your own terminal, so you can watch the
  animations. Add `--keep` to take over afterwards.
- `python3 -I tests/bench_chat.py --old <old chat.py>` runs the numbers above.

The tests use only the standard library, need no NPU, and only open 127.0.0.1 ports between 47000
and 49000. They're small, so they ship with the plugin.

## Known limits

- After `kill -9` in the middle of an answer nothing can restore the terminal: typed keys stay
  hidden and so does the cursor. `stty sane` (or `reset`) brings both back.
- Text printed before a resize keeps its line breaks. On a shrink, the row being written ends where
  it was and the answer goes on below it, at its indent. Its newest word can keep the accent
  colour: the terminal has re-flowed (or cut) that row, so the chat no longer knows where it is.
- Markdown isn't rendered: `**bold**` shows as typed, as before.
- Terminals don't agree on the width of some emoji sequences. Wrapping counts them as Python's
  `unicodedata` does, so a row holding one can end a column early or late; the row is then
  redrawn whole rather than recoloured in place.
- The input line is still readline's own, so a long prompt wraps mid-word.
- Keys typed during an answer, Enter included, go to the next prompt, as in a shell.

## After the review gate (PASS WITH CHANGES)

| Finding | Change |
|---|---|
| B1 typing garbles the stream | `Term.quiet`/`loud`: echo off and SIGTSTP ignored during an answer, restored in `View.end`, `main()` and on signals |
| B2 server-controlled crashes | lone surrogates and bidi overrides stripped; the write buffer emptied before writing; `main()` restores the terminal on any exit; strict chunk sizes and CRLFs; `except Exception` in `ask`; wrong-shaped events skipped; usage type-checked; deep JSON caught |
| S1 unbounded memory | 64 KiB headers, 1 MiB line, 1 MiB JSON body; headers and lines searched only in new bytes |
| S2 signals | SIGTSTP ignored during answers; SIGHUP and SIGQUIT handled like SIGTERM; `begin()` inside the `try` |
| S3 theme file | regular file, at most 64 KiB, `O_NONBLOCK`, `tomllib.loads`, `except Exception` |
| S4 parser tests | `Reply` split out of `Stream`, table tests whole and byte by byte |
| S5 leading spaces | spaces placed at a line start are capped to the room left |
| N2-N9 | indent kept after a shrink; any terminal width; last line without newline; 1xx skipped; bidi stripped; docs fixed; `tests/vt.py` has its own width table |
| Look and feel | whole-word settling (round 2: also at the NPU's speed), pulse at 4 frames a second, stall pulse during thinking, no blank row after `(stopped)` and `request failed` |

The fuzzer also found, and these were fixed: a combining mark after pending spaces was printed
before them; spaces inside code blocks stayed "new" forever (keeping a timer alive); a
combining mark on a space could be left in the accent colour; a stray U+FE0F after a space.

Round 2 (PASS WITH CHANGES, no further gate): R1 the word still arriving stays new until the text
stalls (test at 156 ms gaps); R2 text that arrived whole before a malformed chunk in the same read
is still shown, then the error (test); R3 the speed line only for 0 < tok/s < 1e6 and fewer than
1e9 tokens (hostile-server test with NaN, 1e308 and 10^30); R4 these doc fixes.

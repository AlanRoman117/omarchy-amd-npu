# AMD NPU for Omarchy: dictation and local models

Put the **AMD XDNA2 NPU** in Ryzen AI laptops to work on Omarchy:

- **Dictation.** Omarchy's Voxtype sends your voice to Whisper large-v3-turbo running on the NPU,
  instead of a small model on the CPU.
- **Small local LLMs.** Load models like Qwen3.5 or Gemma 4 on the NPU, either next to Whisper or with
  the NPU to themselves. Use them from other apps (OpenAI and Ollama APIs) or a terminal chat.
- **A bar card** in the style of Omarchy's own panels shows what's running and lets you switch.

<p align="center"><img src="preview.png" width="900" alt="The AMD NPU card open from the bar: the NPU switch on for dictation, the local model picker, dictation details with the microphone list, F9 set to tap to toggle, the silence warning setting and the Embeddings switch; at the bottom, the dictation countdown naming the built-in mic, above Voxtype's live waveform; in the bar, the chip showing 4:58"></p>

Everything runs on [FastFlowLM](https://github.com/FastFlowLM/FastFlowLM). The CPU and iGPU stay free,
so a big model in LM Studio on the GPU keeps its speed while the NPU works.

## Measured on a ROG Flow Z13 (Ryzen AI MAX+ 395, Omarchy 4)

**Dictation**

| | |
|---|---|
| Dictation (hold F9, speak, release) | ~2.7 s from release to typed text |
| 3 min 19 s recording | transcribed in 34.9 s (**5.7× faster than real time**) |
| CPU / GPU while transcribing | 1–2% / 1% |
| LLM on the GPU (Gemma 4 26B-A4B) while the NPU transcribes | 57.2 → 56.1 tok/s (−2%) |

**Local models on the NPU**

| Model | Generation | Reading a prompt | Load | Memory (NPU + process) | Next to Whisper |
|---|---|---|---|---|---|
| `gemma4-it:e4b` (Gemma 4 E4B: text, images, audio) | **13.7 tok/s** | ~570 tok/s | 12 s | ~10.8 GB | ✓ |
| `gemma4-it:12b` (Gemma 4 12B: text, images, audio) | **6.8 tok/s** | ~310 tok/s | 15 s | ~12.3 GB | ✓ |
| `qwen3.5:4b` | **15.2 tok/s** | ~600 tok/s | 3.3 s | ~6.1 GB | ✓ |
| `qwen3.5:0.8b` | **44.7 tok/s** | ~2,000 tok/s | 1.9 s | ~2.0 GB | ✓ |
| Whisper alone | — | — | — | ~1.0 GB | |

Every model above shares the NPU with dictation; what doesn't fit is Whisper, embeddings and a
model all at once (loading a model pauses embeddings). Gemma 4 measured with FastFlowLM 1.0.9,
generation with ~150-token answers, prompt reading at 2,000-9,000 tokens. For comparison, Gemma 4
E2B ran ~3x faster on the GPU (llama.cpp, Vulkan) but took about twice the energy per answer: use
the NPU to keep the GPU free and the battery happy, the GPU when you're waiting on the answer.

<p align="center"><a href="docs/screenshots/desktop-models.png"><img src="docs/screenshots/card-models.png" width="260" alt="The card's model list with seven downloaded models: Gemma 4 12B, E2B and E4B, the two Gemma 4 flash variants, Qwen 3.5 0.8B and 4B, with Share with Whisper / NPU only and Load gemma4-it:12b"></a></p>
<p align="center"><sub>Everything downloaded during testing, in the card (click for the full screen). The flash variants
come with the regular Gemma 4 E2B and E4B: they reuse the same files. Taken in an earlier theme;
all of these models are still supported.</sub></p>

## Requirements

- **An AMD XDNA2 NPU:** Ryzen AI 300 (Strix Point), Ryzen AI MAX (Strix Halo), Krackan Point or
  Gorgon Point. Older XDNA1 NPUs (Phoenix, Hawk Point) aren't supported by FastFlowLM, and
  `amd-npu check` says so.
- **Omarchy (Arch)** with a kernel that has the in-tree `amdxdna` driver (6.14+) and NPU firmware
  ≥ 1.1.0.0 (from `linux-firmware-other`).
- **Voxtype**, for dictation: `omarchy voxtype install`.

**Tested so far on one machine only: ROG Flow Z13 GZ302EA.** Reports from other XDNA2 laptops are
welcome.

## Install

```bash
omarchy plugin add https://github.com/AlanRoman117/omarchy-amd-npu.git --enable
```

Then click the dimmed chip in the bar. The card walks you through setup:

<img src="docs/screenshots/card-setup.png" width="300" alt="Card before setup: NOT SET UP, what setup installs, Set up and Check buttons">

1. **Set up** opens a terminal that installs the NPU runtime (it asks for your password).
2. **Restart** the computer.
3. **Finish setup** downloads Whisper, starts the NPU server and points Voxtype at it. It shows the
   exact Voxtype settings it will change and asks first; `amd-npu disable` puts your own back.

> **What it changes in Voxtype's config** (`~/.config/voxtype/config.toml`, only after you agree):
> - `[whisper]`: `mode = "remote"`, `remote_endpoint = "http://127.0.0.1:52625"`, `remote_model`, and
>   `remote_timeout_secs = 180` if yours is lower. Dictation audio goes to the NPU instead of the CPU model.
> - The top-level `engine`, only if another engine (Parakeet, Moonshine, ...) is selected: it becomes
>   `whisper` so the NPU is used. The previous engine is saved and put back by `disable`.
> - `[output]`: `pre_recording_command`, the **dictation guard**. As each recording starts it checks that
>   port 52625 belongs to your account, and if it doesn't (another account on the machine took it), it
>   cancels the recording before any audio is sent and tells you why. A `pre_recording_command` you
>   already have keeps running after it.
>
> - `[meeting]`: `enabled = false` and `offer_enable = false`. Voxtype meetings aren't supported with
>   this plugin (see [Meetings aren't supported](#meetings-arent-supported)); Voxtype then refuses
>   every meeting start itself.
>
> It also installs the **meeting guard**, a backstop that changes nothing in Voxtype's config: it
> stops Voxtype if a meeting is turned back on by hand and started.
>
> `amd-npu disable` or `remove` puts all of it back and removes both guards. See [What it changes on your system](#what-it-changes-on-your-system).

On a machine without an XDNA2 NPU the chip stays hidden. Prefer the terminal? The same steps are
`amd-npu install`, a reboot, then `amd-npu enable`, run from
`~/.config/omarchy/plugins/alanroman117.amd-npu/bin/`.

Then **hold F9** (or **Super + Ctrl + X**) to dictate, as usual. Voxtype stops recording after 60 s by
default (Omarchy's setting). For longer dictation, raise `max_duration_secs` in
`~/.config/voxtype/config.toml` (e.g. `300`) and run `systemctl --user restart voxtype`. The NPU
transcribes a minute of speech in about 9 s, and `amd-npu` gives Voxtype a 180 s timeout. Tip: add the CLI to your path with
`ln -s ~/.config/omarchy/plugins/alanroman117.amd-npu/bin/amd-npu ~/.local/bin/`.

Omarchy's plugin installer never runs code or sudo, which is why setup is a separate step you
start yourself.

To update: `omarchy plugin update alanroman117.amd-npu`, then run `amd-npu enable` again so the
service files and the API proxy are refreshed (a changed unit's previous version is kept as one
backup). The card shows **Apply plugin update** when that's needed. Updating to 0.12 from an earlier
version also asks to add the dictation guard to Voxtype (above). Updating from 0.14 or earlier
installs the meeting guard; `enable` explains it.

`enable` first shows everything it will change (services, the meeting guard, each Voxtype setting)
and asks once; nothing changes before you answer. **While a Voxtype meeting is in progress it changes
nothing at all** (no service, guard or setting) and asks you to run it again after the meeting; the
card keeps showing **Apply plugin update** until then. Unload, resume and Share also leave Voxtype on
its CPU model while a meeting runs (moving it would restart it); run `amd-npu enable` after.

After changing Voxtype's settings, `enable` restarts Voxtype once and waits (up to about 10 s) until
the restarted Voxtype is up and has loaded them: its service is active, its process is new, it has
written its state file, and it reads its meetings as off. Only then does it start the meeting guard.
If nothing in Voxtype's settings needed changing, it checks instead that the running Voxtype started
after its config file last changed; if you edited the file since, it lists one Voxtype restart in its
summary. A Voxtype you run yourself (outside `voxtype.service`) is checked by its start time too; if
it's older than the change, `enable` asks you to restart it. If that can't be confirmed it stops there with a red line saying why (exit code 4): the meetings-off
setting stays (your values are kept for `amd-npu disable`), the guard isn't installed or started, and
the card keeps **Apply plugin update**. Check `systemctl --user status voxtype`, then run
`amd-npu enable` again. `disable`, `remove`, `unload`, `resume`, `release` and `load` check the same
way after their Voxtype restart and exit 4 if it fails (`remove` finishes first); a Voxtype that is
up but still loading its model after 30 s is only a warning there.

## Local models

```bash
amd-npu models                 # NPU models FastFlowLM offers, and which you've downloaded
amd-npu pull qwen3.5:4b        # download one (asks first; ~3 GB on disk for 4B)
amd-npu load qwen3.5:4b        # load it next to Whisper
amd-npu chat                   # talk to it in the terminal
amd-npu unload                 # back to Whisper only
```

**Two ways to load:**

| | Share with Whisper (default) | NPU only (`--exclusive`) |
|---|---|---|
| Dictation | Keeps working on the NPU | Falls back to Voxtype's CPU model (lower accuracy) |
| Catch | **Dictation waits while the model is answering.** The server runs one request at a time. | You're asked to confirm, and notified when dictation moves to the CPU and back |
| Unload | Back to Whisper only | Whisper returns and dictation moves back to the NPU |

While a model is loaded, other apps can use it at `http://127.0.0.1:52625/v1` (OpenAI API, model name
as shown by `amd-npu models`) or `http://127.0.0.1:52625/api` (Ollama API). In share mode the model
and dictation take the NPU turn by turn (one request at a time), so a long answer holds up dictation
until it finishes; keep heavy API use to NPU-only sessions.

Downloads are always a deliberate `amd-npu pull`. The card and `load` only offer models you've already
downloaded; the card's Embeddings **On** opens a terminal for the embedding model's download, which asks
first. (FastFlowLM's server downloads any model a request names, so arbitrary names are refused.)

**Embeddings.** `amd-npu pull embed-gemma:300m`, then `amd-npu embed on`, loads EmbeddingGemma 300M
(about 0.6 GB) next to Whisper, or next to an LLM that has the NPU alone. The card's **Embeddings**
Off / On does the same. The NPU can't hold Whisper,
embeddings and an LLM at once, so loading a model next to Whisper pauses embeddings (the card says
so) and unloading it brings them back. `POST http://127.0.0.1:52625/v1/embeddings` with
`{"model": "embed-gemma:300m", "input": ["..."]}` returns 768-dimensional vectors (inputs up to 2,048 tokens). It shares
the one-request-at-a-time server, so a large batch delays a dictation that lands at the same moment;
keep batches small. `amd-npu embed off` unloads it. The setting survives `unload`, `release`/`resume`
and plugin updates. Apps use it to search notes or documents by meaning rather than exact words; turn
it off when nothing uses it to free the memory.

## The bar card

A chip icon on the right of the bar: bright when the NPU server is up, dimmed when it's stopped,
hidden when it isn't set up. Click it for a card in the style of Omarchy's Wi-Fi, Bluetooth and
power panels:

| Whisper only | Sharing with an LLM | LLM on the NPU alone | Released |
|:---:|:---:|:---:|:---:|
| <img src="docs/screenshots/card-whisper.png" width="200" alt="Card with Whisper only: NPU switch on showing what it holds, the downloaded model (Gemma 4 12B) with Share / NPU only, the Context sizes and Load, dictation details, microphone, F9 mode, silence warning and the Embeddings switch"> | <img src="docs/screenshots/card-share.png" width="200" alt="Card with Gemma 4 12B loaded next to Whisper at 128k context: model details, context, memory, API address, Test LLM, Chat and Unload; embeddings paused"> | <img src="docs/screenshots/card-exclusive.png" width="200" alt="Card with Gemma 4 12B on the NPU alone at its default 32k context: Share the NPU with dictation button, Voxtype on its CPU model, embeddings still paused"> | <img src="docs/screenshots/card-released.png" width="200" alt="Card with the NPU released: switch off, NPU and memory free, dictation on the CPU model, settings that need the NPU dimmed"> |

- **Header:** READY, READY + LLM, LLM ONLY, RELEASED, CPU MODEL (Voxtype on its CPU model), the other engine's name, OTHER SERVER, GUARD OFF or STOPPED, plus
  your last dictation time.
- **NPU:** the on/off switch, showing what the NPU holds (e.g. "On: dictation + gemma4-it:e4b (5.7 GB
  NPU + 4.3 GB)"). Off **releases** the NPU: the server and any model stop, their memory is freed at
  once, dictation moves to Voxtype's CPU model, and it stays off across reboots. On brings Whisper
  back (`amd-npu release` / `resume` do the same). In NPU-only mode, **Share the NPU with dictation**
  brings Whisper back next to the model.
- **Local model:** when loaded, its name, size, mode, memory (NPU buffers + process) and API address,
  with **Test LLM** (generation speed), **Chat** and **Unload**. When nothing is loaded and the NPU is on, your downloaded models,
  a Share / NPU only choice, a **Context** size, and **Load** (NPU only asks you to confirm first).
  Context starts at the model's own default (32k for Gemma 4 and Qwen 3.5) and offers 64k, 128k and
  256k up to what the model supports (Gemma 4 E4B: 128k; Gemma 4 12B and Qwen 3.5: 256k; flash models
  stay at 1k). More context holds longer chats and documents, but the NPU memory for it is reserved
  when the model loads: Gemma 4 E4B 5.9 GB at 32k, 6.6 at 64k, 8.0 at 128k; Gemma 4 12B 8.6, 9.2,
  10.2 and 12.2 at 256k, all still next to Whisper. Answers also slow as a long chat fills it. The
  loaded model's details show the context in use.
- **Dictation:** Whisper model, NPU firmware, where Voxtype sends audio, **which microphone** it's
  recording from (red with "(muted)" if that input is muted), **Test dictation** and **Full status**.
  With more than one input, pick one from the list. That sets the system default input, the same as
  Omarchy's audio panel, and Voxtype uses it from the next dictation. The laptop's own mic is labelled
  "Built-in mic". If Voxtype's config locks dictation to one device (`[audio] device`), the card shows
  that device instead of the list.
  **F9** switches between **Hold to talk** (Omarchy's push-to-talk) and **Tap to toggle** (tap once to
  start, again to stop; the recording limit and the countdown still apply).
- **Embeddings:** Off / On loads or unloads the embedding model (see above), with a line saying what it's
  doing. Loading a model next to Whisper pauses embeddings (On stays lit, and they come back when you
  unload it, even after switching it to NPU only); with a shared model already loaded, On waits until
  it's unloaded. Turning it on or off restarts the
  NPU server, so dictation pauses for a few seconds.
- **On smaller or scaled screens** the card scrolls (mouse wheel, touch drag, Up/Down or j/k) when it's
  taller than the space under the bar, and a scrollbar flashes when it opens to say there's more.

**Chat** opens a floating terminal with `amd-npu chat` for a quick question or a short summary:
paste the text (newlines and all, it goes as one message) and ask. `/exit` or Ctrl+D closes the
window. Answers wrap at word boundaries (also after you resize the window) in your Omarchy theme's
colours. While the model reads your message, three dots pulse; then a cursor follows the text, and
new words appear in the accent colour and settle. To turn the animations off, run
`amd-npu chat --no-anim` or set `AMD_NPU_CHAT_ANIM=0` (on Omarchy, `hl.env("AMD_NPU_CHAT_ANIM", "0")`
in `~/.config/hypr/hyprland.lua`, for windows opened after your next login). `NO_COLOR=1` drops the
colours. Piped output is plain text: the header, the `you ›` prompts, the answers and the speed
lines, with no colour codes. Keys you type during an answer don't show; they wait for the next
prompt (Enter sends them then). Ctrl+Z is ignored while an answer streams. (If the chat is killed outright mid-answer, with
`kill -9`, the terminal keeps typing hidden: `stty sane` or `reset` fixes it.) It's a local terminal client, so the browser protection
below stays as it is. To open it from a key, bind `omarchy-shell alanroman117.amd-npu chat`.

**While you hold F9**, a countdown shows how long you can keep talking before Voxtype's recording
limit (`max_duration_secs`):
- **On-screen overlay:** the microphone's name on top, then a mic icon, a bar that drains, and
  "4:37 left". The name follows the mic live: unplug a headset mid-sentence and it switches to the
  mic PipeWire moved the recording to. If the mic sends no sound for 3 seconds (switched off, boom
  muted, or a headset still reconnecting after you plug it in), the name turns red and adds
  "- no sound", clearing as soon as sound arrives. Change the delay, or turn it off, under
  **Warn on silence** on the card (Off / 3 s / 5 s / 10 s; kept in `~/.config/amd-npu/card.json`).
  It's only a hint: the recording keeps going. In the last 15 seconds it reads "0:12 left - finishing soon".
- **The chip in the bar** turns into the time, and switches to the warning colour near the end.
- **After you let go,** the overlay says "Transcribing..." until the text arrives. With a model loaded
  next to Whisper, the model and dictation take the NPU **turn by turn**: a dictation sent while the
  model is writing an answer waits for that answer to finish, and the overlay says **"Waiting for the
  model response to finish on the NPU..."** until it's dictation's turn. Nothing is lost. To dictate during long answers, load the model **NPU only**
  (dictation moves to the CPU model).

The countdown places itself just above Voxtype's waveform, wherever Voxtype's `[osd]` settings put
it (below it if the waveform is near the top, Omarchy's usual overlay spot if it's in a corner), so
nothing needs moving. With more than one monitor it shows on the focused one, like the waveform.

Voxtype 1.2.2 and later draws its waveform with Quickshell, which follows your monitors by itself, so
nothing needs fixing there. Older Voxtype (or its GTK4 overlay) works out where to draw once, from the
screen it started on, so after you plug in or unplug a monitor it can end up off-screen. For that the
card notices screen changes and restarts the waveform overlay (only while you're not dictating;
Voxtype brings it back within a second or two). To do it by hand:
`omarchy-shell alanroman117.amd-npu fixWaveform`.

Voxtype's overlay shows a chip like "whisper · base.en" for a moment when you start. That's the name of
its CPU fallback model; the NPU runs whisper-v3:turbo.

Recording and transcribing states are also shown by Omarchy's built-in dictation indicator.

## Commands

| Command | What it does |
|---|---|
| `amd-npu check` | Is this machine supported, and what's installed? |
| `amd-npu setup-state` | One word for the bar card: `unsupported`, `driver`, `install`, `reboot`, `enable` or `installed` |
| `amd-npu install` | Installs `xrt`, `xrt-plugin-amdxdna` and `fastflowlm`, and lifts the memlock limit for your account only (sudo; reboot after) |
| `amd-npu enable [--yes]` | Downloads Whisper (620 MB, asks first), starts `amd-npu.service`, and, after showing the change and asking, points Voxtype at it, switching its engine to Whisper if another one is selected. Your previous Voxtype values are saved. Installs both guards (the dictation guard asks first; the meeting guard changes no Voxtype setting and is explained as it's turned on). Also applies a plugin update's new proxy and service files. It shows all of this first and asks once (`--yes` skips the question), and changes nothing while a Voxtype meeting is in progress. Safe to re-run. |
| `amd-npu status [--json]` | Server, Whisper, firmware, Voxtype backend, last dictation, loaded model, memory |
| `amd-npu doctor` | `status`, browser-protection checks, and a live transcription request |
| `amd-npu ping` | Quiet Whisper check: `ok <seconds>` or `fail <reason>` |
| `amd-npu models [--json]` | NPU LLMs FastFlowLM offers, with size, memory and download state |
| `amd-npu pull <model>` | Download a model (asks first) |
| `amd-npu load <model> [--exclusive] [--ctx N]` | Load next to Whisper, or alone with dictation on the CPU. `--ctx` is `-1` (model default) or 512 up to the model's own limit (the card's **Context** row); if the server won't start, the previous settings are restored |
| `amd-npu unload` | Drop the model; Whisper only, dictation back on the NPU |
| `amd-npu chat [model] [--think] [--no-anim]` | Streaming terminal chat; a multi-line paste is one message (`/reset`, `/exit`, Ctrl+C stops an answer). FastFlowLM's flash models (`*-flash`) answer each message on its own. Answers wrap at word boundaries in your theme's colours; `--no-anim` (or `AMD_NPU_CHAT_ANIM=0`) turns the animations off, `NO_COLOR=1` the colours |
| `amd-npu bench-llm [--raw]` | Measure the loaded model's generation speed |
| `amd-npu embed on\|off\|status` | Load or drop the embedding model (`embed-gemma:300m`) next to Whisper; `/v1/embeddings` through the proxy. If the server won't start with it, the previous settings are restored |
| `amd-npu release` | Frees the NPU and its memory (Whisper and any LLM); dictation uses Voxtype's CPU model; stays off across reboots |
| `amd-npu resume` | Brings Whisper back on the NPU and dictation with it |
| `amd-npu hide-npu <command>` | Runs a program with the NPU hidden from it, e.g. a ROCm app (see below) |
| `amd-npu f9 toggle` / `hold` | Tap F9 to start and tap again to stop, or back to holding it (Omarchy's default); the card's **F9** row does the same |
| `amd-npu disable` | Puts Voxtype's `[whisper]` settings (and engine) back as long as `[whisper]` still points at the NPU (changed keys are named), removes the dictation guard and the meeting guard and stops the server (frees the NPU and port 52625) |
| `amd-npu remove` | `disable` + delete the services; asks before deleting models, settings, old backups, packages and the memlock setting |

## What it changes on your system

- **Packages:** `xrt`, `xrt-plugin-amdxdna`, `fastflowlm` (all from Arch `extra`).
- **Memlock:** the NPU runtime needs unlimited locked memory. One file, naming only your account:
  `/etc/security/limits.d/90-amd-npu-memlock.conf`. (Versions before 0.8 also wrote two systemd
  drop-ins that applied to every account; `amd-npu install` and `remove` delete them.)
- **Services:** `~/.config/systemd/user/amd-npu.service` (FastFlowLM on `127.0.0.1:6669`),
  `amd-npu-proxy.service` (the API on `127.0.0.1:52625`, running `~/.local/share/amd-npu/proxy.py`) and
  `amd-npu-proxy.socket`, which keeps port 52625 bound for your account through every restart and
  while the NPU is released (systemd hands it to the proxy), plus the meeting guard:
  `amd-npu-meeting-guard.path` (watches Voxtype's meeting start and state, no polling) and
  `amd-npu-meeting-guard.service` (runs `~/.local/share/amd-npu/meeting-guard.py`).
  All are sandboxed: read-only system and home (FastFlowLM can't write its models folder), private
  `/tmp`, no extra privileges or capabilities, and a system-call filter; `systemd-analyze --user
  security amd-npu` rates them 1.8 or better ("OK"). Settings live in `~/.config/amd-npu/server.env` (which
  model, Whisper on or off, context length, allowed browser origins) and `card.json` (the silence
  warning).
- **Models:** `~/.config/flm/models/`.
- **Voxtype config,** only after you agree: in `~/.config/voxtype/config.toml`, `[whisper]` gets
  `mode = "remote"`, `remote_endpoint = "http://127.0.0.1:52625"` and `remote_model`, plus
  `remote_timeout_secs = 180` if yours is lower. The endpoint has no `/v1`; Voxtype adds it.
  NPU-only mode sets `mode = "local"` until you unload. (Voxtype 1.1 renamed the old `backend` key to
  `mode`; `mode` wins when both are present. amd-npu writes `mode`, removes `backend`, and renames
  it on `enable` if your config still has it.) Your original values and the first and
  latest copies of the file are kept in `~/.config/amd-npu/voxtype/`, and `disable`/`remove` put
  the originals back, as long as `[whisper]` still points at the NPU. If you've pointed Voxtype
  somewhere else since, `[whisper]` is left as you set it; if you changed some values after `enable`,
  they go back to your earlier ones and the command names them (a copy of the file from just
  before is in `config.toml.latest` until amd-npu next edits the config). Every other key is kept. Edits are atomic and follow a symlinked config (dotfile managers keep working).
  `[output]` gets `pre_recording_command = "python3 ~/.local/share/amd-npu/dictation-guard.py"` (the
  dictation guard, see [Good to know](#good-to-know)); if you already had a command there, it's kept and
  runs after the guard, and `disable`/`remove` take only the guard out.
  If your config selects another speech engine (`engine = "parakeet"`, say), Voxtype ignores
  `[whisper]` entirely, so `enable` shows `engine = "whisper"` as part of the change, and `disable`
  puts your engine back if it's still Whisper.
  `[meeting]` gets `enabled = false` and `offer_enable = false` (meetings aren't supported with the
  plugin); `disable` puts your values back if they're still `false`, and says so if you changed them.
- **F9 mode,** only when you pick **Tap to toggle**: one file,
  `~/.local/state/omarchy/toggles/hypr/amd-npu-f9-toggle.lua`, which unbinds Omarchy's two F9
  push-to-talk bindings and binds F9 to `voxtype record toggle`. Omarchy loads that folder after your
  own bindings, the same way its own toggles work; your `bindings.lua` isn't touched. **Hold to talk**
  (or `amd-npu remove`) deletes the file and reloads Hyprland.
- **Microphone:** the card's mic picker changes the system default input for all apps, like
  Omarchy's audio panel; nothing changes unless you pick one.

### What it does to other programs

- **Your account only.** Everything runs as user services of your account; root (sudo) is used only
  by `amd-npu install` and `remove`, for the packages and the memlock file.
- **It signals one program: Voxtype, and only yours.** The meeting guard sends SIGKILL to this
  account's `voxtype` daemon (through a pidfd, after re-checking its name, UID and start time, so a
  reused process ID is never hit) and to `voxtype.service`'s processes, and may stop
  `voxtype.service` after a repeat. Nothing else is ever signalled.
- **Only when it matters:** a Voxtype meeting starts that would send to port 52625 (meetings aren't
  supported, see below); or, as best-effort extra defence, `amd-npu-proxy.socket` is about to let the
  port go (stopped, disabled, removed, or failed) while Voxtype is mid-dictation. It kills rather
  than stops because every graceful stop in Voxtype sends the buffered audio first.
  After a kill it deletes Voxtype 1.4's meeting spool (`$XDG_RUNTIME_DIR/voxtype/meeting-spool/`,
  audio not yet transcribed), because a restarted Voxtype would send that audio first.
- **Sandboxed:** the guard's service has no network (local sockets only), a read-only system and home,
  and can write only its own folder and Voxtype's runtime folder (for the spool); `systemd-analyze --user security amd-npu-meeting-guard` rates it 1.3.
- **To turn it off:** `amd-npu disable` (or `remove`) takes both guards away.
- **What doesn't check who answers.** `amd-npu`'s own test requests (`ping`, `doctor`, `bench-llm`,
  the model warm-up) carry fixed data only (a second of silence, "hi", a benchmark prompt). Voxtype's
  optional local API (`[api]`, off by default) relays its callers' audio to port 52625 without the
  guards. The socket's stop hook runs the guard unsandboxed (as you, with no outside input), so it
  can't fail to run because of its sandbox. With Voxtype's `state_file` disabled, stopping the socket
  stops an idle Voxtype too (the guard can't tell it's idle). Removing the meeting spool after a kill
  is what Voxtype's own `spool::discard` does.
- **The terminal chat** (`amd-npu chat`) only speaks plain `http://` to `127.0.0.1:52625` over a direct
  socket, so proxy settings in your environment never apply to it. For every message it checks that
  the server end of its own connection belongs to your account before it sends anything, so if the
  port changes hands while the chat is open, it says so and sends nothing.

## Good to know

- **Battery:** with the card closed, everything this plugin runs costs well under 0.1 W (a status
  check every 15 s, the proxy and FastFlowLM idle), and the NPU sleeps when it isn't transcribing or
  answering. The card's status checks don't wake the NPU: the firmware version comes from the
  driver's sysfs file, and `flm list` runs with the NPU hidden from it (FastFlowLM 1.0.9 opens the NPU
  for almost every command, even listing models). The proxy has no device access at all.

- **The NPU server holds the NPU exclusively.** Other NPU tools (`flm run`, Lemonade) need the NPU
  released first (switch it off, or `amd-npu release`).
- **Two programs on the NPU can crash its driver** (amdxdna in Linux 7.2). ROCm programs open the NPU
  too, not just the GPU: LM Studio's ROCm engine, llama.cpp HIP builds, anything using ROCm's runtime.
  If one is stopped at the wrong moment while the NPU server holds the NPU, the driver can oops. After
  that, any program touching the NPU hangs and can't be killed, and **shutdown hangs** on it. See
  "Running ROCm apps next to the NPU server" below. If it happens anyway:
  - the card shows **NPU STUCK**;
  - every amd-npu command that would start, stop or load on the NPU refuses (it would hang too);
  - the only fix is a reboot. Save your work first. If shutdown sits on the logo for more than a few
    minutes, hold the power button.

  amd-npu also refuses to start, stop or load while another of your programs has the NPU open
  (`--force` overrides), and the card warns about it.
- **If the server is stopped, dictation fails** until it's started again, or you release the NPU
  (dictation then uses Voxtype's CPU model).
- **Some Voxtype settings bypass the NPU.** `enable` makes Whisper the engine, but these still run
  somewhere else: `voxtype record start --model <another engine's model>`, `whisper.secondary_model`
  with Voxtype's own hotkey, `voxtype meeting start --engine/--model`, and the `VOXTYPE_ENGINE`
  environment variable. `amd-npu doctor` says "dictation doesn't use the NPU" when the engine
  isn't Whisper, and the card shows the engine name (for example "Parakeet").
- **Voxtype's meeting mode isn't supported** (`[meeting] enabled`): see
  [Meetings aren't supported](#meetings-arent-supported).
- **Leave these Voxtype settings as they are.**
  - `eager_processing` (off): about one extra NPU request per 5 seconds while you talk, and a failed
    chunk silently drops that part of your text. `amd-npu doctor` says so if it's on.
  - `streaming`: no effect on the NPU; in CPU-model mode it types as you speak.
  - `vad.enabled`: without `voxtype setup vad` it's a loudness gate. It skips silence, not noise, and
    `voxtype doctor` shows a misleading VAD error.
- **One bad value can switch the guard off (Voxtype 1.3).** Voxtype reads each top-level table of its
  config on its own, and a single value that doesn't fit its schema (also inside
  `[output.notification]`) turns the whole `[output]` section back to its defaults, including the
  guard, while `[whisper]` keeps sending to the NPU. A running Voxtype keeps the `[output]` it
  started with, so the guard goes off at its next restart. `amd-npu doctor` and the card say so in red
  right away ("Guard off"). Find the value with `voxtype config get output.pre_recording_command --json`
  and `journalctl --user -u voxtype`.
- **Plugging a mic in mid-dictation can leave that dictation silent.** Unplugging is fine: PipeWire
  moves the recording to the next mic and it carries on. But when a mic is plugged in (or a wireless
  headset's receiver goes back in), PipeWire makes it the default and moves the live recording onto
  it, and on that moved recording some devices send only silence. The countdown shows
  "- no sound"; let go of F9 and press it again, and the new dictation uses the mic normally. This
  plugin leaves PipeWire's device switching alone rather than change system behaviour.
- **Don't force NPU firmware versions or install `amdxdna-dkms`** on a current kernel. A mismatch can
  make the NPU disappear.
- **The API on `127.0.0.1:52625` has no password, but only your account can use it.** The proxy looks
  up who owns each incoming connection and closes other accounts' connections immediately; your own
  are capped at 32 at once. (FastFlowLM's internal port 6669 has no such check; browsers can't
  reach it, but other local accounts can.) Each connection the proxy opens to FastFlowLM is checked
  before anything is sent on it: the server end of that exact connection must belong to your account,
  so if FastFlowLM exits and another account takes its port, requests are refused, not handed over.
- **Dictation only goes to your own account's port.** Voxtype talks plain HTTP and can't check who
  answers on 52625, so on a shared machine another account holding that port would get your audio and
  choose the text that gets typed. Two things stop that:
  - **The port is never free.** `amd-npu-proxy.socket` keeps it bound for your account while your
    session runs (from boot if lingering is on, `loginctl enable-linger`), including during server
    restarts, plugin updates and while the NPU is released, so there's no gap to take it in.
  - **The dictation guard** (Voxtype's `pre_recording_command`) checks the port's owner as each recording
    starts and cancels the recording, before any audio is sent, if it isn't you: for example if another
    account bound the port before you logged in. You get a notification, the card shows **PORT TAKEN**
    and `amd-npu doctor` says what's wrong.
  - **Write the endpoint as `http://127.0.0.1:52625`.** `amd-npu status` and the dictation guard see a
    hand-written `http://localhost:52625` as "another remote server", so the dictation guard doesn't run
    for it.
  - **Stopping the port's socket (best-effort extra defence).** When `amd-npu-proxy.socket` stops (a
    stop, `amd-npu disable` or `remove`, a failure, or your session's service manager shutting down),
    a hook stops Voxtype first if it is mid-dictation. It narrows that window; it isn't a guarantee: a
    recording that starts in the last instant of the stop is caught only just after the port is free,
    the service manager killed outright runs no hook, and a missing or broken guard script does nothing.
  - **Another account can make the dictation guard refuse.** By listening on port 52625 over IPv6
    (`[::1]`) it makes the guard treat the port as taken, so every dictation is cancelled. It gets no
    audio, only stops you working; the card shows PORT TAKEN.
- **Web pages can't use it.** FastFlowLM itself listens on `127.0.0.1:6669`, a port browsers refuse
  to connect to. The proxy on 52625 forwards only the API routes clients need (chat, completions,
  embeddings, transcription, model listing). It refuses requests from web pages (any origin not on
  your allowlist), plain-text tricks, unexpected `Host` headers (DNS rebinding), malformed or
  duplicated lengths, models that aren't downloaded and a `backend` override (FastFlowLM 1.0.9 would
  reload the model on whatever runtime it names). It also strips FastFlowLM's "readable by any
  site" CORS header. `amd-npu doctor` checks this. To let a browser-based chat UI in, list its
  origin in `~/.config/amd-npu/server.env`, e.g. `AMD_NPU_ALLOWED_ORIGINS=http://localhost:8080`,
  then run `systemctl --user restart amd-npu` (`*` is ignored on purpose).
- **Requests can't download models.** `/api/pull` and FastFlowLM's other management routes aren't
  forwarded, and the server can read the models folder but not write it, so downloads only happen
  through `amd-npu pull` (or `enable` for Whisper), after asking. A program that calls FastFlowLM's
  port directly with a missing model makes it hang instead (seen with FastFlowLM 1.0.4); `systemctl
  --user restart amd-npu` recovers.
- **Where models come from:** FastFlowLM downloads them from Hugging Face (with a ModelScope
  mirror), following each repository's current files. There are no pinned versions or checksums, so
  you're trusting those upstream repositories; amd-npu never downloads without asking.
- **After `omarchy plugin update`,** the card shows **Apply plugin update** if the update changed the
  proxy or service files; it runs `amd-npu enable`.

## Meetings aren't supported

Voxtype's meeting mode doesn't work with this plugin, on purpose. Voxtype sends meeting audio over
plain HTTP and can't check who receives it. Dictation is checked as each recording starts and the
chat checks every request, but a meeting sends a request every 30 seconds with no hook in between,
so its audio could reach a listener that took the port after the meeting started.

- **The plugin turns Voxtype's meeting mode off, and won't point Voxtype at the NPU while it's on.**
  `amd-npu enable` asks first and shows the change: `[meeting] enabled = false` and
  `offer_enable = false`, so Voxtype stops offering to turn meetings on. Answering no leaves Voxtype
  on its CPU model (an install already on the NPU is moved to it). If your config writes `[meeting]`
  in a form amd-npu can't edit safely (dotted keys, an inline table, a quoted header), it changes
  nothing and Voxtype stays on its CPU model; turn meetings off in Voxtype's Settings panel. When amd-npu moves Voxtype back to the NPU by itself (after an NPU-only
  model, or `resume`), it turns meetings off again and says so. Voxtype's own daemon then refuses
  every live meeting start. `amd-npu disable` puts your settings back, unless you changed them
  since.
- **Backstop: if you turn meetings back on by hand,** `amd-npu status`, `doctor` and the card show a
  red line, and the meeting guard stops Voxtype as soon as a meeting starts that would send to the
  NPU, whoever holds the port. It acts within about 50-100 ms, before the first chunk is due (30 s,
  5 s at the least). A second start within 2 minutes leaves Voxtype stopped, dictation too, until you
  run `systemctl --user start voxtype`. The guard is a watcher: if it isn't running, status is red
  but nothing stops the meeting.

If Voxtype says a meeting didn't finish, don't press Finish (it would send the audio it kept); delete
it with `voxtype meeting recover --discard <id>`. File commands (`voxtype meeting import`,
`retranscribe`, `recover --finish`, `voxtype transcribe <file>`) go through neither Voxtype's switch
nor the guard: don't point them at the NPU.

A later version plans a transport that verifies every request: a privileged loopback port held by
the system, handed to your account over a private socket. It would cover dictation too, and
meetings could come back then.

## Running ROCm apps next to the NPU server

ROCm's runtime opens every AMD AI Engine device it finds, so a GPU app like LM Studio or a llama.cpp
HIP build also opens the NPU. Two ways to keep them apart:

1. **Release the NPU first:** switch it off in the card (or `amd-npu release`), run your GPU work, then
   switch it back on. Dictation keeps working on Voxtype's CPU model meanwhile.
2. **Start the app with the NPU hidden:** `amd-npu hide-npu <command>` runs it in a bubblewrap
   sandbox where `/dev/accel` and `/sys/class/accel` are empty, so ROCm sees only the GPU. Everything
   else stays as it is. For example:

   ```bash
   ~/.config/omarchy/plugins/alanroman117.amd-npu/bin/amd-npu hide-npu ~/Applications/llama.cpp/build/bin/llama-server -m model.gguf
   ```

   For a desktop launcher, put the same prefix in front of the app's `Exec=` line in your own copy of
   its `.desktop` file (`~/.local/share/applications/`). amd-npu never edits launchers. This needs
   `bubblewrap` (`omarchy pkg add bubblewrap`). It has been tested to hide the device; whether a
   particular app (for example an AppImage that mounts itself with FUSE) runs inside the sandbox
   depends on the app.

## Uninstall

```bash
~/.config/omarchy/plugins/alanroman117.amd-npu/bin/amd-npu remove
omarchy plugin remove alanroman117.amd-npu
```

## Licences

This repo is MIT. FastFlowLM's orchestration code is MIT, and its NPU kernels ship under
FastFlowLM's own free-to-use binary licence (installed from Arch's `extra` repo, not bundled here).
Models keep their own licences (Whisper: MIT; Qwen, Gemma and others: see each model card).

# CLAUDE.md

Context for working on this repository. Read this before changing anything.

## What this is

An Omarchy shell plugin (bar card) plus a CLI that put the AMD XDNA2 NPU to work through
FastFlowLM: Whisper large-v3-turbo for Voxtype dictation, and optional small local LLMs next to it
or on their own. **Public since 2026-09-30.** Pitching it upstream to Omarchy is a later decision;
see `to-do.md`. Renamed from `omarchy-npu-dictation` in 0.2.0.

| Path | Role |
|---|---|
| `manifest.json` | Plugin manifest (`alanroman117.amd-npu`, `bar-widget`) |
| `CountdownOverlay.qml` | The dictation countdown: its own layer-shell window (namespace `amd-npu-countdown`) in Omarchy's OSD style, placed above Voxtype's waveform |
| `Widget.qml` | Bar icon + popup card, built on Omarchy's `Panel` + `KeyboardPanel` (same pattern as `plugins/panels/power/Panel.qml`). IPC target `alanroman117.amd-npu`: `open`, `close`, `toggle`, `refresh`, `chat`. Chat opens a plain floating terminal (`xdg-terminal-exec --app-id=org.omarchy.terminal`), not `omarchy-launch-floating-terminal-with-presentation`, whose logo and "press any key" don't suit a chat |
| `bin/amd-npu` | Setup, dictation and model commands (`amd-npu help`) |
| `lib/chat.py` | Terminal chat, stdlib only (its own file because an interactive script can't read the terminal if its code comes in on stdin). Turns readline's bracketed paste back on (Python disables it), so a multi-line paste is one message; test with a pty sending `ESC[200~...ESC[201~`. Word wrap, theme colours and animations: see "Terminal chat" below and `docs/chat-ui-notes.md`. Every request (0.15.1, HANCORE's first Medium on ff756c7) checks its own connection before sending a byte: `connection_owned()` finds the server end of that exact 4-tuple (ESTABLISHED, exactly one) in `/proc/net/tcp` and requires this UID, retrying ~50 ms, the proxy's `upstream_connection_owned` logic duplicated so the script stays standalone (`tests/test_chat.py Recipient` checks both agree); otherwise "port 52625 isn't held by your account; stopped before sending" and the turn isn't kept. IPv4 only, so a non-127.0.0.1 host is refused |
| `tests/` | Stdlib only, no NPU (`tests/README.md` says how to run them). Chat: `test_chat.py`, `fake_server.py` (FastFlowLM-shaped SSE on 127.0.0.1:47000-49000), `pty_chat.py` (the chat in a pty, rendered by `vt.py`), `bench_chat.py` (CPU, writes and bytes per token), `demo.py` (a scripted chat in your own terminal). Meeting guard: `test_meeting_guard.py` (unit + stub-daemon timing; `MG_SYSTEMD=1` adds transient path-unit tests), `test_cli_meeting.sh` (bin/amd-npu wiring in a sandbox), `test_units.sh` (systemd-analyze); stand-ins in `tests/fakebin` and `tests/clibin`, safety interlocks in `guard_harness.py` |
| `systemd/amd-npu.service` | FastFlowLM on `127.0.0.1:6669` (a browser "bad port"), `--cors 0`. Reads `%E/amd-npu/server.env` (`FLM_LLM`, `FLM_ASR`, `FLM_CTX`, `FLM_EMBED`); `%E` = `$XDG_CONFIG_HOME`, which FastFlowLM also uses. Sandboxed (0.8.0): `PrivateUsers`, read-only models dir, `ProtectSystem=strict`, `ProtectHome=read-only`, `PrivateTmp`, `SystemCallFilter=@system-service`, empty capability set, `RestrictAddressFamilies`, `ProtectProc=invisible` and more; the server scores 1.8 and the proxy 1.6 (0.14.0 added `PrivateDevices=yes`) in `systemd-analyze --user security`. FastFlowLM writes nothing in `$HOME` at runtime. `Wants=` the proxy |
| `lib/proxy.py` + `systemd/amd-npu-proxy.service` | The public API on `127.0.0.1:52625`. `enable` copies `proxy.py` to `~/.local/share/amd-npu/`. Default-deny: only the exact method+path pairs in `ROUTES` are forwarded (`/api/pull`, `/load`, `/api/cancel`, `/api/npu/status` are refused); non-plain targets (`%`, trailing `/`, absolute form) get 400 (Python itself collapses a leading `//`). Refuses foreign `Origin`/`Sec-Fetch-Site` (allowlist `AMD_NPU_ALLOWED_ORIGINS`, `*` ignored), bad `Host`, non-JSON bodies on JSON endpoints, models that aren't downloaded (JSON `model` and `name`; multipart must have at most one real `model` field), duplicate/negative/CL+TE lengths. Sets Content-Length itself, 60 s per whole request, 16 concurrent requests (taken after the request arrives), and authenticates every connection it opens to 6669 (0.12.1, HANCORE's second note on 3a5bff5): it connects first, then requires the server end of that exact TCP 4-tuple (local 127.0.0.1:6669, remote our ephemeral port, ESTABLISHED, exactly one) to be this UID in `/proc/net/tcp`, retrying ~50 ms while the accepted socket settles, and only then sends the request (`upstream_connection_owned`). The old 5 s cached listener check left a window where FastFlowLM could exit and another account bind 6669. No cache: ~1 ms per request. Refuses a JSON `backend` key (FastFlowLM 1.0.9). `PartOf=amd-npu.service`; since 0.12.0 it takes its listening socket from `amd-npu-proxy.socket` (fd 3) and binds itself only when started without it |
| `systemd/amd-npu-proxy.socket` | Holds 127.0.0.1:52625 for this account (`WantedBy=sockets.target`) so the port is never free between proxy/server restarts or while released. `enable` migrates (stops the old proxy, `enable --now` the socket); `disable` lets it go |
| `lib/dictation-guard.py` | Voxtype's `[output] pre_recording_command`, copied to `~/.local/share/amd-npu/`: cancels the recording (`voxtype record cancel`) and notifies when Voxtype is in remote mode at our URL and 52625's listener isn't this UID. Stdlib only |
| `lib/meeting-guard.py` + `systemd/amd-npu-meeting-guard.{path,service}` | The meeting guard (see "Meeting guard" below): the path unit watches `%t/voxtype/meeting_start` and `meeting_state`, the oneshot runs the script (copied to `~/.local/share/amd-npu/`), which SIGKILLs the Voxtype daemon when a meeting starts that would send here (meetings aren't supported since 0.15.2; the path unit also watches the `meeting_start` trigger). Stdlib only |

Modes, all driven by `server.env`: **whisper** (`FLM_LLM=` empty), **share** (LLM + `FLM_ASR=1`),
**exclusive** (LLM + `FLM_ASR=0`, Voxtype switched to `mode = "local"`, notifications both ways).
`FLM_EMBED=1` (`amd-npu embed on`, 0.10.0) adds the embedding model in any mode; `env_write` keeps it
unless told otherwise, so `unload`, `resume` and `enable` don't drop it.

## Current state (2026-12-27)

- 0.15.4: the meeting guard starts only after Voxtype's restart is verified (HANCORE's Medium on
  4d00653; see "Restart verification" below).
- 0.15.3: `enable` defers while a Voxtype meeting runs and shows its whole effect before one question
  (HANCORE's Medium on 02f4352; see "Upgrade order" below).
- 0.15.2: Voxtype meetings aren't supported on the NPU; they fail closed (HANCORE's Medium on 335e6fb,
  see "Meetings aren't supported" below). 0.16 plans a recipient-verifying transport (to-do.md).
- 0.15.1: HANCORE's two Mediums on ff756c7 (marketplace review omacom/omarchy-plugin-marketplace#19624):
  the chat checks the recipient of every request, and the socket's ExecStopPre/Post stop Voxtype before
  the port is released; plus Voxtype 1.4.1 compatibility (meeting spool, restart delay, new engines).
- Version 0.15.0: the Voxtype 1.3 round, the terminal chat's word wrap, theme colours and
  animations, and the meeting guard (Fable gates passed, live-tested with the owner on 2026-12-24).
  Public on GitHub since 2026-09-30 and listed on the **Omarchy plugin marketplace** (a reviewer's
  notes there led to 0.11.1 and 0.11.2). A plugin is still a git repo with `manifest.json`,
  installed with `omarchy plugin add <git url>`. Omarchy never runs plugin install hooks or sudo,
  and plugins land disabled, so the card guides setup instead (see the setup states below).
- Embeddings (0.10.0, live-checked 2026-10-15 on the Z13): 0.26 s per embedding next to Whisper,
  dictation 3.3 s alone and +0.3 s behind one embedding call (+9 s behind a batch of 32: callers
  keep batches at 1 to 2 texts).
- The maintainer's Voxtype config has **no `[osd]` section** (default `top_margin` 0.85) since
  0.6.0; the countdown positions itself.
- The maintainer's Z13 normally runs **Whisper only** (`FLM_LLM=` empty), with Voxtype on the NPU.
  Only `gemma4-it:12b` is downloaded for testing (the others, last `qwen3.5:4b` and `gemma4-it:e4b`, were removed by 2026-11-12; `~/Work/npu-lab/battery/session.sh` still loads `qwen3.5:0.8b`, so re-pull it before rerunning Test A).
- The installed plugin (`~/.config/omarchy/plugins/alanroman117.amd-npu/`) is a git clone of the
  public `main`. Keep it in sync after a merge with `omarchy plugin update alanroman117.amd-npu`.
  If `Widget.qml` changed, also run `omarchy restart shell`.
- `/security-review` ran on 2026-09-30 (no HIGH or MEDIUM). 0.2.1's `--cors 0` turned out to be
  partial in FastFlowLM 1.0.4, so 0.3.0 put FastFlowLM on browser-blocked port 6669 behind
  `lib/proxy.py`, and made its models dir read-only. `FLM_CORS` is retired: `enable` drops it and
  points at `AMD_NPU_ALLOWED_ORIGINS`. What's still upstream's job (an API token, the CORS/plain-text
  and hang bugs) is in `to-do.md`.
- Next up: the open items in `to-do.md` (test on another XDNA2 machine, a clean-install test, the
  Omarchy Discussions pitch).

## FastFlowLM behaviour this relies on (1.0.4, re-read for 1.0.9 on 2026-10-19 in `src/server/`)

Omarchy's 2026-10-19 update moved FastFlowLM 1.0.4 -> 1.0.9 without anyone noticing; check
`pacman -Q fastflowlm` after OS updates and diff `src/server/rest_handler.cpp`/`server.cpp`
(`gh api repos/ROCm/FastFlowLM/contents/src/server/<file>?ref=vX -H 'Accept: application/vnd.github.raw'`).


- One model per type (ASR, LLM, embedding) loaded at once; types coexist, so Whisper stays while
  LLMs swap.
- A request naming another LLM swaps it live (`ensure_model_loaded`), and **auto-downloads it if
  missing**. Never send a model name that isn't downloaded (`require_downloaded_llm`).
- A failed LLM load reset the NPU device in 1.0.4, which could take Whisper with it; 1.0.9 leaves the
  shared device alone and only drops the failed engine. `load` still pings Whisper afterwards and
  restarts the service if needed.
- 1.0.9: an unknown model name is refused (no substitute model), but a catalog model that isn't
  downloaded is **still pulled** on request, so the proxy's downloaded-only check stays.
- 1.0.9: a request's `"backend"` field reloads the model on that runtime (and "on aie_next could end
  the process"); the proxy refuses any JSON body with a `backend` key.
- 1.0.9: errors come back as `{"error": {"message", "type": "model_error", "code", ...}}`, some with
  HTTP 500 instead of 200. `warm_llm` checks `.choices`, so either shape counts as a failure.
- 1.0.6+: flash models (`*-flash:*`) are single-turn (any assistant message is refused, 1k context);
  `lib/chat.py` sends them one message at a time.
- **The server runs one request at a time** (1.0.9 moved the queue into an `NPURequestCoordinator`,
  same behaviour). In share mode, dictation queues behind a running LLM
  answer (measured: a 2 s clip waited 44 s). `--preemption 1` does not change this.
- No unload endpoint: unloading restarts the server Whisper-only.
- **With Whisper off, `/v1/audio/transcriptions` answers HTTP 200 with a body of `null`.** Check
  the body (`ping` does), not just the status.
- **CORS is `*` and any `Host` header is accepted, even with `--cors 0`** (which only drops the
  OPTIONS handler). Every response carries `Access-Control-Allow-Origin: *`, and a `text/plain` POST
  is parsed as JSON. Never expose FastFlowLM's own port to browsers: it stays on 6669, and the proxy
  handles everything on 52625.
- **With the models dir read-only, a request for a missing model hangs the whole server** (download
  fails with "Read-only file system", then nothing answers, Whisper included; the unit stays
  "active"). The proxy refuses such requests on 52625; `enable` and `load` run `flm pull` first
  (20 ms when up to date) so an outdated model is refreshed outside the sandbox.
- `/api/ps` returns an error JSON when no LLM is loaded (internal placeholder `model-faker`).
- Speeds (`prefill_speed_tps`, `decoding_speed_tps`) come back in each response's `usage`, only to
  the caller.
- Memory: the process RSS excludes NPU buffers. Those show as `drm-total-memory` in
  `/proc/<pid>/fdinfo/*`. FastFlowLM's `footprint` understates real use (4B: 5.0 listed vs ~6.1 GB
  measured system-wide).

## How it's tested (on the ROG Flow Z13, the only verified machine)

- `bin/amd-npu check`, `status` and `doctor` must pass.
- Dictation round trip: `disable` then `enable`. The Voxtype config must come back byte-identical,
  and a second `enable` must create no files or backups.
- Models: `load` (share) swaps live and Whisper still pings. `load --exclusive --yes` →
  `voxtype transcribe` logs **no** request in `journalctl --user -u amd-npu`. `unload` → Whisper pings
  and the Voxtype config is byte-identical again. `bench-llm` and piped `chat` answer.
- Safety: `load` of a model that isn't downloaded, an unknown name, or `whisper-v3:turbo` must be
  refused before any request is sent. `load --ctx 100` is refused. A load whose restart fails
  restores the previous `server.env` (tested by hiding `~/.local/share/amd-npu/proxy.py`).
- Proxy: `amd-npu doctor` covers foreign `Origin` → 403, `text/plain` → 415, no CORS header. The full
  curl list: `Origin: null` and `Sec-Fetch-Site: cross-site` → 403; missing model in JSON, the Ollama
  API or an audio upload → 404 with the models dir unchanged; bad `Host` → 421; foreign preflight →
  403; an allow-listed origin gets 204/200 naming that origin. Browser check: serve a test page with
  `python3 -m http.server` and load it in headless Chrome with a throwaway `--user-data-dir`. Fetches
  to `:6669` fail in Chrome (unsafe port), and those to `:52625` show up as 403s in
  `journalctl --user -u amd-npu-proxy`.
- Card: `omarchy plugin validate <dir>`, then **`omarchy restart shell`**. The shell logs "reloading"
  when a plugin file changes but can keep running the old compiled QML. Open the card with
  `omarchy-shell alanroman117.amd-npu open` and screenshot each state (`grim -g`): Whisper only,
  share, exclusive.
- Needs a human: live F9 dictation in each mode, and clicking through the card (the NPU-only
  confirmation row only appears on click).

The installed plugin is a separate copy at `~/.config/omarchy/plugins/alanroman117.amd-npu/` (a git
clone once installed with `omarchy plugin add`). Edits here don't reach it until you update it.

## README screenshots (`docs/screenshots/`)

**Theme for new shots: Jade Horse** (it replaced Osaka Jade in Omarchy, 2026-11-21), for the card and for Voxtype's waveform, which follows the theme. The card states and `preview.png` are Jade Horse, retaken 2026-12-24 on the 1920x1080 external monitor at scale 1 (embeddings on for the four state shots, off in `preview.png`; share: gemma4-it:12b with `--ctx 131072`; NPU only: the same model at its default). `card-models.png` and `desktop-models.png` are still Osaka Jade: they show seven downloaded models, and only one was downloaded at the retake.

`preview.png` at the repo root (README top and the marketplace's card image) is a real shot (1920x1080 from the external monitor for 0.12.0, 2560x1600 from the laptop for 0.11.4; either works, the marketplace resizes it): card open, countdown with live waveform, bar chip timer. Retake it on an empty workspace (`hyprctl dispatch 'hl.dsp.focus({ workspace = "9" })'`), open the card, `voxtype record start`, someone talking, capture within ~3 s (before the silence warning), `record cancel`, switch back. If you prompt the talker with a notification, dismiss it before capturing (`omarchy notification dismiss "<summary>"`) or it covers the card's header; strip metadata with `magick -strip -define png:exclude-chunks=date,time`.

Card states: `card-whisper.png`, `card-share.png`, `card-exclusive.png`, `card-released.png` (qwen3.5:0.8b)
and `card-setup.png` (the forced `install` state), retaken 2026-10-16 in Osaka Jade on the Z13 screen
(1600x1000 logical, `grim -s 1`); the four state shots again 2026-10-19 for 0.12.0's Embeddings row, and 2026-10-21 featuring Gemma 4 (share: gemma4-it:e4b, NPU only: gemma4-it:12b) on the external 1920x1080 monitor at scale 1 (same logical size), on an empty workspace there (`hl.dsp.focus({ workspace = "8" })`; 9 lives on the laptop), `grim -g "1400,0 520x1080"`. Flash variants (`gemma4e-flash:*`) share the regular model's files, so they show as downloaded with it and go when it's removed (`flm remove`). The
Z13 runs at 2x now: set 1.6 for the shots with `hyprctl eval 'hl.monitor({ output = "eDP-1", mode =
"2560x1600@180", position = "320x1080", scale = 1.6 })'` and back with `scale = "auto"`. `grim -g` takes
layout coordinates, so add the screen's position (320,1080): the right side is `-g "1320,1080 600x1000"`. Give the card about 4 s after opening: its `status --json` refresh lands
later than the old 1.5 s wait, and a stale card looks like the previous state. To retake them:

1. Put the server in the state (`amd-npu load qwen3.5:4b [--exclusive --yes]`). After an
   exclusive switch, wait ~10 s for the desktop notification to clear before capturing.
2. `omarchy-shell alanroman117.amd-npu open`, wait ~3 s, then `grim -g "<x>,0 600x<h>"` over the
   right side of the screen, then `omarchy-shell alanroman117.amd-npu close`.
3. Crop exactly to the card so nothing behind it shows. The card has a 2 px border in the theme's
   accent colour (RGB 80,148,117 in the theme used for the current shots). Find the first column and
   row with a long straight run of that colour, which is the card's top-left corner, then follow the top
   edge right and the left edge down. Don't just take the colour's bounding box: terminal frames behind
   the card share the colour.
4. Check for privacy (only the card in frame, no PNG metadata) and keep the files small.

The current shots are 1x (376 px wide), taken with `grim -s 1` (logical pixels) and cropped
just inside the card's border. Never put a countdown screenshot in the README without checking what's
behind it: the overlay is transparent around the card, and terminal text shows through. The Z13's own screen
(scale 2) gives sharper ones. In exclusive mode, LAST DICTATION reads "-" right after the switch,
because only NPU dictations are counted.

## Rules learned the hard way

- **Voxtype's `remote_endpoint` has no `/v1`**, because Voxtype appends it.
- **`mkdir -p` before writing into `/etc/security/limits.d`**: it doesn't exist on a fresh Omarchy.
- **Memlock must be unlimited for the user manager** (`user@.service`), not just in `limits.conf`.
  Hyprland runs under systemd, so PAM limits alone don't reach the service.
- **Never force NPU firmware or suggest `amdxdna-dkms`** on current kernels.
- **Only XDNA2 (PCI `1022:17f0`)** is supported; `check` must refuse XDNA1 (`1022:1502`).
- **Third-party widgets get a restricted bar API** (`PluginBarApi`: `run`, tooltips, popouts,
  `moduleWidgets`), with **no `shellQuote`**. Quote shell arguments locally (`quote()` in
  `Widget.qml`). Check `journalctl --user | grep omarchy-shell` for `TypeError` after any widget change.
- **Bar text goes in `labelText` (Omarchy 4.6+).** `BarIconButton` fits whatever is in `text` to
  the icon size, so a `text: "4:58"` countdown rendered at about 5 px. The chip keeps its icon in
  `text` and puts the countdown in `labelText` (the built-in battery widget does the same), empty on
  vertical bars, which can't fit a label.
- **Keep `Widget.qml` ASCII.** Some editors and tools turn `\uXXXX` escapes into literal glyphs;
  convert them back before committing (`grep -P '[^\x00-\x7F]' Widget.qml` must find nothing). The
  chip icon is `\udb81\ude1a` (U+F061A, nf-md-chip); the buttons use BMP Font Awesome glyphs.
- **Port 52625 and the dictation guard (0.12.0, HANCORE's Medium on ab6f2c1).** Voxtype (1.1.1: plain
  `http://`/`https://` via ureq, public CAs, no Unix sockets) can't authenticate the server, and the
  proxy unit was `PartOf=amd-npu.service`, so the port was free on every server restart and while
  released. Now `amd-npu-proxy.socket` (user unit, `WantedBy=sockets.target`) holds 127.0.0.1:52625
  and hands fd 3 to the proxy (`systemd_socket()` in proxy.py); restarting or stopping the proxy never
  frees the port (tested: 560 samples at 20 ms across restart + stop, all "own"). Never restart the
  socket itself on an update: that's the gap. `lib/dictation-guard.py` (installed to
  `~/.local/share/amd-npu/`) is Voxtype's `[output] pre_recording_command`: Voxtype awaits hooks but
  only logs their failure, so the guard runs `voxtype record cancel` itself when the listener isn't
  this uid ("none" counts too: nothing stops another account binding it next). It does nothing unless
  Voxtype is in remote mode at our URL. `voxtype_guard_on/off` prepend/strip
  `python3 <path>/dictation-guard.py; ` so a user's own hook survives. Test the cancel path by
  stopping the socket (`systemctl --user stop amd-npu-proxy.socket amd-npu-proxy.service`), then
  `voxtype record start`: the log shows "pre_recording hook failed ... nothing holds port 52625 for this account" and the
  state is idle ~50 ms after the hook (0.15.0; it was 2 s before, see Voxtype 1.3.0). Restart the socket after.
- **Upgrade order (0.15.3, HANCORE's Medium on 02f4352):** "Applying the update starts the new guard
  before the meeting prompt … the guard can stop the meeting and delete its untranscribed spool before
  the user makes a choice." Now `cmd_enable`:
  1. `enable_defer_if_meeting` first, read-only: `meeting_in_progress` says yes when a Voxtype daemon
     is alive (pid file, or `voxtype.service` active) and the start trigger exists, `meeting_state` is
     recording/paused/finalizing or unreadable, the meeting spool holds audio, or `state_file` is
     disabled with meetings on (can't tell). A stale state with no daemon is no meeting. Yes means:
     nothing installed, copied, reloaded, started, run or edited, exit 3, `install_stale` stays true
     (the card keeps Apply plugin update). An older 0.15.0/0.15.1 guard keeps running as it was (it
     only kills when the port isn't ours). The message names the stale-state case (1.4.1 after a
     failed resume): restart Voxtype only if no meeting runs.
  2. Read-only checks, the Whisper download (its own question), then `enable_plan`: services and the
     socket's stop hook, the meeting guard and what it does, each Voxtype change, and what "no" means.
  3. One `confirm "Apply these changes?"` (`--yes` accepts; the card opens enable in a terminal
     without it). No = `enable_decline`: nothing changes, except Voxtype on the NPU with meetings on
     goes to its CPU model (M1); no guard units are installed (with Voxtype off the NPU they'd do
     nothing, and "no" should mean no change). Then the meeting check again (a meeting may have
     started while the question waited).
  4. Server units, proxy, dictation guard, server restart; then `enable_voxtype` (no questions: meetings
     off first, then [whisper]/engine, the dictation guard); then one Voxtype restart, verified (0.15.4); then
     `meeting_guard_on` installs its own units and script and starts the path unit, last. The script is
     copied only there: an older guard's running path unit would otherwise run the new file at once.
     A daemon-reload with a changed socket file doesn't restart the socket (tested in 0.15.1).
  **Gate M1/L1 of 0.15.3:** `enable_decline` checks for a meeting first (one may have started while
  the question waited; moving Voxtype to its CPU model would restart it and end the meeting): with one,
  nothing changes. `enable_voxtype` checks again (after the server restart) and exits 3 without
  touching Voxtype or starting the guard. `voxtype_use remote` (unload, resume, Share from the card)
  leaves Voxtype on its CPU model while a meeting runs, notifies, and returns 1, so
  `voxtype_exclusive_off` keeps the NPU-only marker; status then says it's waiting to go back, and the
  next `enable` moves it.
  The single question replaces the old per-item questions (engine, point at the NPU, meetings, the
  dictation guard): it's all or nothing now. Tests run a full `enable` with stand-ins
  (`systemd-run`, `pacman`, `flm`, `curl`) where `amd-npu check` passes.
- **Restart verification (0.15.4, HANCORE's Medium on 4d00653):** "ignores the Voxtype restart failure
  and activates the destructive guard without confirming the daemon loaded the disabled-meeting
  setting." `voxtype_restart_flush` now takes the wall clock just before `systemctl restart`, then
  `voxtype_verify_restart` polls 50 x 0.2 s (150 when Voxtype isn't pointed here: with
  `on_demand_loading` off it loads its local CPU model before writing its first state) until: `is-active` is exactly `active`; MainPID > 1, equal
  to the pid file when there is one, alive (not Z/X), Name voxtype, our UID; its start time (stat
  field 22 + boot time from CLOCK_BOOTTIME, 20 ms slack for the 10 ms tick) is after that clock; the
  state file (top-level `state_file`, auto = `$XDG_RUNTIME_DIR/voxtype/state`) is non-empty with an
  mtime after the process start. Both 1.3.2 and 1.4.1 write `idle` just before their main loop
  ("Write initial state" in src/daemon.rs), after reading the config, so this is "config loaded";
  1.4.1 also deletes the file at start, 1.3.2 leaves the old one (hence mtime, not existence). Live on
  1.4.1 (Type=simple) the state file came ~1.6 s after the process start. `failed`/`inactive` past 1 s
  ends the wait early (start limit). With `state_file` disabled the state check is skipped with a note.
  Then, when Voxtype points here, `voxtype -q -c <config> config get meeting.enabled` must not print
  anything but `false` (no output: the file's value). Failure sets `VOX_RESTART_FAILED`, prints a red
  line (why, `systemctl --user status voxtype`, journalctl, reset-failed, rerun the command) and a
  short stderr line for the card. `cmd_enable` then stops before `meeting_guard_on`: no guard file
  copied, no unit installed, enabled or started; the meetings-off edit stays (safe; the original is
  saved for `disable`); exit 4; `install_stale` stays true. The flag `VOX_RESTART` is cleared before
  the restart, so the EXIT trap never restarts again (tests count one restart).
  **Gate fixes (Fable, PASS WITH CHANGES):**
  - **M1: decided by the live daemon, not the unit.** With no `voxtype.service`, or the unit down
    while `voxtype_pidfile_pid` (the pid file's live voxtype of ours) runs outside it (terminal,
    compositor autostart), the flush doesn't start the unit (Voxtype's instance lock would only fail
    it) and `voxtype_verify_outside` requires that process to have started after the config's mtime
    (`voxtype_proc_check`, no state check); older = exit 4, "Restart Voxtype yourself". No daemon at
    all passes (nothing can record; the next start reads the new file).
  - **No edit:** `voxtype_verify_unchanged` checks the same way against the config's mtime (the unit's
    MainPID when active, else the outside daemon), whether or not the file points here (a daemon on
    an older config may still send here).
  - **L2:** `enable_plan` lists "Restart Voxtype once" (`PLAN_VOX_RESTART`) when nothing else in
    Voxtype needs editing but the unit's daemon is older than its config (a hand edit with no
    restart); after yes that restart takes the verified path. An outside daemon still gets the refusal.
  - **L1:** `VERIFY_STRICT` is set only by `enable`. For the other commands a new, live, ours MainPID
    that started after the restart but wrote no state within the wait is a yellow warning and rc 0
    (a large local model may still be loading; the command's work is done). Inactive, failed, old,
    gone or not-ours stays an error: `disable`, `remove` (finishes, then 4), `release`, `resume`,
    `load`, `unload` exit 4; `enable_decline` exits 1 either way. Tests: fakebin/systemctl's `FAKE_VOX_STUB` (a symlink named voxtype to sleep)
  starts a stand-in daemon on `restart voxtype.service`, writes pid and state; `FAKE_VOX_RESTART=failed
  | activating | nostate | stale | keep` are the failure modes, `FAKE_NO_VOX_UNIT=1` removes the unit
  (outside daemons are our own stubs with their pid in the pid file); clibin/voxtype's
  `FAKE_VOX_MEETING_ENABLED` answers `config get meeting.enabled`.
- **Meetings aren't supported (0.15.2, 2026-12-27; HANCORE's Medium on 335e6fb, #19624).** HANCORE:
  "Keep the meeting service change blocked until each recording request verifies its recipient or the
  recording path fails closed." Voxtype sends every meeting chunk over plain HTTP with no hook per
  request, so no check of ours can verify the recipient of a meeting's later requests (the socket-stop
  hooks were best-effort and allowed release if the guard failed). So meetings fail closed:
  - **Voxtype's own switch first (gate A1).** Voxtype's daemon refuses every live meeting start when
    `[meeting] enabled` is false: the start trigger (`src/daemon.rs:6016`) and crash resume (`:5028`),
    the only callers of `start_meeting`; the CLI refuses even earlier (`src/app/meeting.rs:58`). False
    is Voxtype's default, and the daemon reads its config only at start (no reload), so every write
    is followed by a restart. So `meeting.enabled` and `meeting.offer_enable` (the tray's "turn
    meetings on?" offer, default true) are managed keys: `voxtype_meetings_off` saves them once to
    `$VOX_STATE/original-meeting.json` (`voxtype_cfg dump-keys`, null = absent) and writes both
    false; `voxtype_meetings_restore` (disable/remove) puts each back only if the file still says
    false (ours), removes a key that was absent, names one the user changed, and the caller restarts
    Voxtype. **Never `mode = remote` at our endpoint with meetings on:** enable's fresh path lists the
    change and asks once ("Point Voxtype at the NPU, turning its meetings off?"; no = not pointed);
    an install already on the NPU (or coming back from NPU-only) gets "Turn Voxtype's meetings
    off?" (no = red line, the guard is the only backstop; from NPU-only it stays on its CPU model);
    meetings off but offered gets "Stop Voxtype offering…". The automatic ways back
    (`voxtype_use remote`: unload, resume, Share after NPU-only) turn meetings off and print a line,
    which is what the user agreed to at enable (refusing and leaving dictation on the CPU model
    would be a surprise with nothing gained), and also send a desktop notification (gate L1: from
    the card the terminal line isn't seen). **"No" takes Voxtype off the NPU (gate M1):** an install
    already on it goes to its CPU model (`voxtype_use local`), status then says why.
    **The editor verifies every write (gate M2):** `voxtype_cfg set` parses the new text and requires
    it to equal the old config with exactly the wanted keys set and dropped, else it writes nothing
    and exits non-zero. Its line editor can't see a table written as top-level dotted keys
    (`meeting.enabled = true`), an inline table (`meeting = { … }`) or a quoted header (`["meeting"]`)
    and would declare the table twice (a TOML syntax error, fatal to Voxtype). A failed switch-off
    counts as "meetings still on" (`voxtype_meetings_off` returns 2; the value is read back):
    enable leaves or puts Voxtype on its CPU model with `MEETINGS_EDIT_FAILED`, and
    `voxtype_use remote` refuses (returns 1, the exclusive marker stays). **Paths that edit Voxtype's
    config without a prompt:** `voxtype_use remote` (unload, resume, Share after NPU-only: back to
    the NPU, turning meetings off if they were switched back on) and `release`/`load --exclusive`
    (to its CPU model; the card's button click or `--yes` is the consent); everything else asks. Status prints an ok line while meetings are off. The
    enable Voxtype step is its own function (`enable_voxtype`) so the CLI tests run it with stand-ins.
  - **One Voxtype restart per command; disable releases the port first (live 2026-12-27).** `disable`
    restarted Voxtype three times in 160 ms (guard off, [whisper] restore, meetings restore), then the
    socket's ExecStopPre met the newest daemon a few ms old: Voxtype 1.4 deletes its state file at
    start and writes it at its first state change ("no state file"), and the restored config's mtime
    fell in the same 10 ms tick as that daemon's start, so the "config changed since the daemon
    started" test said `unknown`; failing closed, it killed an idle Voxtype. Then the burst (plus
    `enable`'s restarts) hit `voxtype.service`'s start limit (5 in 10 s): `start-limit-hit`, dictation
    down. Fixes: helpers call `voxtype_restart` (deferred) and every command calls
    `voxtype_restart_flush` once (also on exit), which runs `reset-failed`, restarts, and prints a red
    line with the fix if Voxtype isn't active after (0.15.4: verified, see "Restart verification"); `disable` now stops the server and the socket
    first (the hook sees the old daemon: idle = left alone, mid-dictation = stopped), then edits and
    restarts once, and stops the meeting guard's units only after that restart (gate D1: a meeting
    started by hand just before it stays watched); the flush's "is it up" check isn't a health check
    (gate D2 then: `activating` passed; 0.15.4 verifies, see "Restart verification"); in the guard, a missing state file in Voxtype's own runtime dir means idle
    (every recording writes `recording` before capturing; a custom `state_file` path still counts as
    unknown). Mid-dictation pointing here is still killed (tests).
  - **The guard is the backstop** for meetings turned back on by hand (a watcher: if it isn't
    running, status is red but nothing stops the meeting).
  - `evaluate()` kills whenever a meeting is starting or active and `[whisper]` points here (yes or
    unknown), **whoever holds the port** (the owner is only logged and stamped, `own` included). An
    unexpected exception kills too.
  - **Start trigger.** Every start route (CLI, tray, panel, auto-detect, which runs `voxtype meeting
    start`) writes `$XDG_RUNTIME_DIR/voxtype/meeting_start`; Voxtype 1.4 keeps it until the meeting
    records or is refused (`check_meeting_start`, `ack_meeting_start`). The path unit now also watches
    it, and the guard treats its presence as a meeting starting (`kind = "starting"`), so on 1.4 the kill
    lands while capture and the meeting are still being built: nothing can be sent before the first
    chunk (≥ 5 s of audio). This removes the old "slow start" race for trigger starts. On 1.3.2 the
    trigger is removed at pickup, so the `recording` write is the signal, as before. systemd's
    `TRIGGER_PATH` isn't usable with two specs (it reported the wrong file in a test), so the guard
    looks at both files every time.
  - **Crash resume (1.4)** starts without a trigger, only after a kill within 120 s; the spool is
    removed by then, and its `recording` write gets the kill (a second kill halts). On 1.4.1 resume
    fails anyway with a remote model (upstream draft in to-do.md).
  - **Measured (stub daemon, real path unit with the service's sandbox):** on AC ~45 ms from the
    write to the kill decision; on battery with power-saver 90-100 ms; trigger start 91 ms (battery).
    The first chunk needs `chunk_duration_secs` of audio (30 s default, 5 s minimum).
  - **Status/doctor/card:** with `[meeting] enabled = true` and Voxtype pointing here, a red line
    (`MEETINGS_UNSUPPORTED` in bin/amd-npu, ready=1) and a red card line (`meetingsOn`); the old
    "covers their start" warning and the chunk-length advice are gone. `enable` warns with the same
    text and doesn't offer to switch meetings off: nothing leaks if they stay on, Voxtype's Settings
    panel turns them off in one click, and a switch would add another saved-and-restored setting to
    `disable`.
  - **R1:** a start trigger is left alone when the config says `[meeting] enabled` is false (or
    unset) as a plain bool, the file hasn't changed since the daemon started, and the daemon reads it
    (no `-c`, same `XDG_CONFIG_HOME`): the daemon refuses the start itself. Any doubt kills
    (`daemon_refuses_meetings`). A `recording` state is never spared. `meeting import` forces
    `enabled = true` in its own copy of the config (`src/meeting/import.rs:823`): file commands are
    outside both mechanisms.
  - Notice wording: "stopped before its first chunk was due" (not "before any audio was sent": on
    1.3.2 with a slow start, or a resumed meeting, that could be untrue); the fix offered is "turn
    meetings off in Voxtype (or run 'amd-npu enable'), or switch Voxtype to its CPU model first
    (amd-npu release)" (there is no setting to point meetings elsewhere; the guard is engine-blind).
  - **Socket-stop hooks** stay as best-effort extra defence for dictation (and the meeting branch for
    the short instant a meeting is being stopped anyway, or a stale state); nothing relies on them.
  - The rest of the meeting-guard notes below describe 0.15.0-0.15.1, when the port's owner decided; the
    mechanics (pidfd kill, spool, halt rules, path-unit facts, sandbox) are unchanged.
- **Meeting guard (Voxtype 1.3.2 source read 2026-12-24; review in the lab's `voxtype13/meeting-guard/REVIEW.md`).**
  - **Why a kill.** Voxtype has no pre-meeting hook. Every graceful stop sends the buffered audio:
    `meeting stop` writes `finalizing` and transcribes the tail; SIGTERM / `systemctl stop` run
    `stop_meeting` too; `BindsTo=` the socket is a SIGTERM. Pause-then-stop happens to discard in 1.3.2
    (`transcribe_track` returns early when not active) but is an accident, and triggers are only read
    between chunks. SIGKILL sends nothing (buffers are in RAM with `retain_audio = false`) and isn't
    queued. Cost: `Restart=on-failure` brings the daemon back after 5 s, the next start marks the
    meeting interrupted (`voxtype meeting recover --discard <id>`). With auto-record and the call still
    open the restarted daemon starts a meeting again every ~5 s; so a **second kill within 2 minutes
    also stops `voxtype.service`** (gate C1, `halt_service()`): right after the SIGKILL the unit waits in
    `activating/auto-restart` with `MainPID=0`, and `stop` then just cancels the restart (tested with a
    transient unit that logs SIGTERM: nothing received, no restart). `stop` runs only with `MainPID`
    0, since a live daemon would get SIGTERM and send the tail; otherwise it SIGKILLs the cgroup again
    and gives up. It's also skipped once 2 s have passed since the kill (gate R1, monotonic clock,
    `HALT_DEADLINE`): a restart slipping in between the MainPID read and the stop would get that
    SIGTERM. A skip is logged, stamped `late` and notified ("couldn't be left stopped safely").
    Voxtype then stays stopped (dictation too) until `systemctl --user start voxtype`. **The real
    `voxtype.service` then reads `failed`** (ActiveState=failed, Result=signal: its last exit was the
    SIGKILL), not `inactive` as the transient test unit did; it doesn't auto-restart and `start` works
    (live test 2026-12-24). `voxtype_running` (bin/amd-npu) treats anything but active/activating/
    reloading as stopped, unless the pid file names a live voxtype of this account (a daemon outside
    systemd). While stopped, status replaces "Voxtype dictates on the NPU" (or "on its CPU model")
    with a note pointing at the halted line, or a red "Voxtype isn't running" when the guard didn't
    stop it. Voxtype's state comes from one `is-active` batch with the two guard units in `status`,
    and from the existing batch in `status --json` (`voxtypeRunning`).
  - **Voxtype's "A meeting didn't finish" notice has a Finish button** (`meeting recover --finish`,
    `src/meeting/recover/notify.rs`). After a kill before the first chunk there's nothing to send; with
    `retain_audio = true` and a mid-meeting kill, Finish sends the kept chunk to whoever holds the port,
    unguarded. The guard's notices, doctor and the README say: don't press Finish until doctor is
    green; `voxtype meeting recover --discard <id>` instead.
  - **Timing.** Capture opens, then `MeetingDaemon::new`, then `meeting_state` = `recording\n<id>`
    (`src/daemon.rs` ~4366); the first chunk goes when the buffer reaches `chunk_duration_secs` (30 by
    default, 5 minimum). Measured with the stub daemon: write -> kill decision median 45 ms, max 53 ms
    through the real path unit with the service's sandbox (3 x 20 runs, AC power), 14 ms when the
    guard is started directly; stub dead about 64 ms after the write (upper bound, polled).
  - **Decision** (`evaluate()`): state missing/`idle` -> nothing; `recording`, `paused`, `finalizing`
    -> active (finalizing is a send phase, but the send follows the state write at once,
    `src/daemon.rs:4693` then `:4696`, so a kill ~45 ms later only races the tail: it may stop the
    second request, rarely the first); anything else (empty, garbage,
    >4 KB, not UTF-8, FIFO, unreadable) -> unknown, treated as active. Then the port (same rule as the
    dictation guard, `/proc/net/tcp{,6}` unreadable -> `none`): `own` -> nothing. Then points-here:
    `yes` for an http(s) endpoint on port 52625 whose host is a loopback (127/8, ::1), unspecified
    (0.0.0.0, ::) or v4-mapped loopback (::ffff:127.x) literal, or not an IP literal at all
    (localhost, a hosts-file name, the `127.1` shorthand, which `ipaddress` doesn't parse): a name
    may resolve to loopback, and the sandboxed guard can't resolve names (gates F6 and R2). Any other
    IP literal is another machine: `no`. A superset of the dictation guard's exact-URL rule (tested). `unknown` (treated
    as yes) for missing/bad TOML or wrong types, and for a "no" that may not be the running daemon's
    view: config mtime/ctime newer than the daemon's start (the earlier of its `/proc/<pid>/stat`
    start time, taken before it read the config, and the `voxtype/pid` mtime; gate F7), daemon argv with
    `-c`/`--config`, or an environment that sets `VOXTYPE_REMOTE_ENDPOINT` (overrides the file in
    `src/config/load.rs`) or `XDG_CONFIG_HOME`, or that can't be checked. Kill iff state active/unknown,
    owner `other`/`none`, points not `no` (0.15.1; since 0.15.2 the owner doesn't matter). Parse noise
    alone never killed with our port held (0.15.1); unknowns never open the port. An unexpected exception
    -> `fail_closed()`: kill unless the port was `own` (0.15.1; since 0.15.2 always kill).
  - **Daemon and kill.** PID from `voxtype/pid`, checked live, not a zombie, this UID, `Name: voxtype`;
    if that fails, a `/proc` scan for this UID's `voxtype` processes with `daemon` in argv; the start
    time (stat field 22) is recorded for each. `kill_exact()` (gate C2) opens a pidfd, re-checks
    start time, UID and name, then `signal.pidfd_send_signal(SIGKILL)`, so a reused PID is never
    signalled (checked `os.kill` only if pidfds are unavailable). Then `systemctl --user kill
    --signal=SIGKILL voxtype.service` (whole cgroup: the OSD children too). `pidfd_open` and
    `pidfd_send_signal` are in `@system-service` (`@process`); the `MG_SYSTEMD` test asserts the pidfd
    path ran inside the sandbox. `systemctl kill` exits 0 for an active unit even with no processes
    and 1 for a missing unit, so death is checked in `/proc` (0.5 s). No daemon and the unit not active
    -> "nothing recording" (a leftover state from a dead daemon), logged, no notice. The guard never
    writes Voxtype's files: the daemon's own stale-meeting cleanup resets `meeting_state` on start.
  - **Sandbox.** `/proc/<pid>/environ` of the daemon is EACCES inside the service's sandbox (tested,
    also without `PrivateUsers=`: user units get an implicit user namespace), so `daemon_env()` asks
    `systemctl --user show voxtype.service -p Environment -p EnvironmentFiles -p UnsetEnvironment`
    (plus the manager environment, which the guard shares) and only on the rare "file says no" path.
    Tested in a transient unit with the same settings: `/proc/net/tcp` shows our UID, `status`,
    `cmdline`, `cgroup` readable, `os.kill` and `systemctl --user kill` work, session bus reachable.
    The only writable place is its own `RuntimeDirectory=amd-npu-meeting-guard` (mode 0700,
    `RuntimeDirectoryPreserve=yes` so the stamp survives between runs; gate F8: `ReadWritePaths=` can't
    name a file that may not exist yet); `%t` and home are read-only (tested). Without
    `XDG_RUNTIME_DIR` the guard exits instead of using `/tmp` (gate F4). `systemd-analyze security
    --offline` 1.3. Never `PrivateNetwork=` or `ProcSubset=pid` (they hide the listeners).
  - **systemd path-unit facts (systemd 262, tested with transient units on temp paths).** `PathChanged`
    fires on Voxtype's in-place `std::fs::write` (once, content complete), on a rename-replace, on
    delete, and on first creation even when the folder appears in the same instant (it watches the
    nearest existing parent). `PathModified` fires at the truncate too and the guard would read an empty
    file: not used. **While the service runs, the path unit doesn't watch**: a second write 100 ms
    into a 300 ms run was lost, so the guard re-reads `meeting_state` before exiting and checks again if
    it changed (a few ms window remains between that read and systemd's re-watch). **The default start
    limit (5 in 10 s) failed the path unit for good** on the sixth write: `StartLimitIntervalSec=0`.
  - **Rolling back** to 0.14.0 or earlier leaves the meeting-guard units enabled: harmless (the
    script is still in `~/.local/share/amd-npu/` and only acts in a meeting with the port unsafe, and
    0.14's `remove` deletes that folder, after which the oneshot just fails). To clean up:
    `systemctl --user disable --now amd-npu-meeting-guard.path`, then delete
    `~/.config/systemd/user/amd-npu-meeting-guard.{path,service}` and `systemctl --user daemon-reload`.
  - **Wiring.** `enable` installs both units and the script, `restart`s the path unit (a fresh watch
    for an updated unit) and starts the service once (a meeting may already be running); `disable`
    stops them before letting the socket go; `remove` deletes units, backups and the stamp.
    `install_stale` compares the three files. The guard writes `%t/amd-npu-meeting-guard/last` ("<epoch>
    <stopped|failed|halted|late> <other|none> <id or -> <notified epoch>"), used for the 60 s notice limit,
    the 2-minute repeat rule and by `status` (shown for an hour, red while `halted` and Voxtype is still
    stopped; every field regex-checked before arithmetic). `enable` prints what the guard does (gate C4). `status --json`:
    `meetingGuard` = null (meetings off or Voxtype not pointing here), `active`, `off` or `blind`
    (`state_file` disabled/none/off/false); one `systemctl is-active` call now covers the proxy,
    socket, server and path unit. Doctor warns on `state_file` disabled and on `chunk_duration_secs`
    under 15. Notices: at most one a minute, except "couldn't stop" and "Voxtype stopped", always shown.
  - **Another account can make both guards refuse (gate F3, accepted).** It can bind `[::1]:52625` or a
    v6-only `[::]:52625` while our socket holds `127.0.0.1:52625`; both guards then read "other": every
    dictation is cancelled and every meeting start kills Voxtype. Denial of service only, fails
    closed, and the bar shows PORT TAKEN.
  - **Socket stop (0.15.1, HANCORE's second Medium on ff756c7).** The only way 52625 changes hands
    while Voxtype records is `amd-npu-proxy.socket` stopping: systemd holds the listening fd for as
    long as the unit runs (proxy restarts, release, daemon-reload and reloads with a changed unit file
    keep it, tested). So the socket has `ExecStopPre=-… meeting-guard.py --socket-stop` and
    `ExecStopPost=-… --socket-stopped` (`evaluate_socket_stop()`): Voxtype is SIGKILLed (same pidfd path)
    if it sends here and `meeting_state` is active/unknown or the dictation state file (top-level
    `state_file`, "auto" = `voxtype/state`) is anything but `idle` (recording, transcribing, streaming,
    unknown, missing, disabled), with no port test since the port is still ours. Tested on systemd 262
    with runtime test sockets on 47611: ExecStopPre sees the port bound and ExecStopPost sees it free, on
    a manual stop and on `service-start-limit-hit`; a failing ExecStopPre doesn't block the release
    (hence `-` and the guard always exiting 0); a daemon-reload with a changed unit file keeps the
    socket running. `tests/test_meeting_guard.py SystemdPath.test_4` (opt-in) runs the real lines'
    shape against a stub: kill decided 17-33 ms into ExecStopPre, the port released 32-41 ms after that (two runs). Every way the
    socket stops: `disable`/`remove` (Voxtype was already restarted off our port by `voxtype_restore`,
    so nothing to kill), `systemctl --user stop`, a failure, user-manager shutdown; `enable`/update never
    restarts it (keep that). This narrowed the old residual (1) "port lost mid-meeting" and the older
    mid-dictation gap for orderly releases only (Voxtype has no per-request hook, so it isn't a
    per-request check; HANCORE didn't accept it as closing anything, hence 0.15.2). Best-effort only. **Not covered (gate N2, N3):** a recording that
    starts after ExecStopPre read the state, and whose start check still saw our port, is only caught
    by ExecStopPost, ~30-50 ms after the release; the user manager killed outright (no hook runs, its
    services die with it); a missing or failing guard script (the `-` prefix never blocks the stop).
    **A meeting cut off by the release halts Voxtype** (live 2026-12-26): after the socket-stop kill
    of a meeting, `voxtype.service` is stopped right away (the usual MainPID-0 and deadline checks),
    stamped `halted`/`closing`, notice "Port 52625 was released mid-meeting; … left stopped so it
    can't carry the meeting on". Why: a restart within 120 s carries the meeting on (1.4) while the
    port is gone, only for the guard to kill it again, or (1.4.1 bug) fails and leaves the meeting stuck
    "in progress"; dictation can't work without the port anyway. A dictation kill just restarts, and
    dictation kills neither trigger nor count towards the 2-minute repeat rule (stamp field 6 = kind,
    meeting or dictation; 0.15.0 stamps without it read as meeting). **Live bug fixed:** with no
    daemon found, `systemctl kill` exits 0 for a unit waiting to restart, so the post-check counted a
    kill that never happened and halted "after a repeat"; now, with no daemon found, only a non-zero
    `MainPID` that then dies makes it a kill (`unit_main_pid()`). A stale `recording` state (1.4.1's
    failed resume above) makes a later socket stop kill an idle Voxtype: fails closed, accepted.
    **Kill order (gate N1):** pidfd kill, wait for the process to go, remove the spool, then the slow
    `systemctl kill` of the cgroup, then remove the spool again (Voxtype 1.4 restarts after 1 s and
    reads the spool first). A "none" result (no daemon) with the port not ours removes it too.
    **Documented, not fixed:** bin/amd-npu's own curl requests (ping, doctor, warm-up, bench-llm) carry
    fixed data only; the stop hook runs unsandboxed (sandboxing it risks it not running); with
    `state_file` disabled a socket stop kills an idle Voxtype (fails closed, doctor warns); the `[api]`
    relay doesn't check the recipient. Chat: `connection_owned` retries until our UID or 50 ms (gate
    N4: older kernels show UID 0 before accept), then fails closed. What could still move traffic without a socket
    stop: an endpoint spelt `localhost` (may resolve to ::1, where another account can listen; we
    write 127.0.0.1) or another hand-written host.
  - **Residual risks (0.15.1; since 0.15.2 meetings are stopped at their start, so 1, 2 and 5 are moot for
    trigger starts).** (1) Narrowed in 0.15.1 for socket stops (above). (2) Slow start: building
    the meeting (an `ml` diarizer) longer than `chunk_duration_secs` means the first chunk follows the
    state write by ~50 ms, a race with the guard. (3) CLI file paths (`meeting import`, `retranscribe`,
    `recover --finish`, `voxtype transcribe <file>`) write no `meeting_state`. (4) `state_file`
    disabled: no `meeting_state` at all. (5) A queued `meeting stop` processed with the start. (6) The
    few-ms re-watch gap above, and a "file says no" check that trusts realtime clocks (a forward clock
    step after the daemon started could hide a config edit made before the step). (7) Finish on
    Voxtype's interrupted-meeting notice (above). Re-read the meeting code on every Voxtype
    release (it changed a lot between 1.3.0 and 1.3.2, and 1.4 added resume). Only an authenticated
    transport (upstream: Unix-socket endpoint) closes 2-4.
  - **Testing.** Never start a real meeting, recording or daemon in tests, and never signal
    `voxtype.service`. `tests/guard_harness.py` refuses every signal except to the stub daemons, lets
    only those look like Voxtype (so the `/proc` scan can't find the real one) and renames the unit;
    `tests/fakebin` comes first in PATH. Port ownership is injected through `PROC_NET` files, never read
    from the real table in the kill tests. The live test with the owner stops the socket, like the
    dictation guard's test (the lab's `voxtype13/meeting-guard/LIVE-TEST.md`).
- **`enable` doesn't run `flm validate` while the server is up** (it opens the NPU from a second
  process). The running server proves driver, firmware and memlock; firmware comes from sysfs (`fw_version`, 0.14.0).
- **Status paths must not open the NPU (0.14.0, power study 2026-10-27).** FastFlowLM 1.0.9 opens the NPU
  in *every* command except `validate`, before looking at the command (`src/src/main.cpp` 664-670), so a
  plain `flm list` is a second process on the NPU; so is `xrt-smi examine`. The card's 5 s `status --json`
  did both (2-3 `flm list` + `xrt-smi`), which woke the NPU every time (autosuspend is 5 s, so it never
  slept with the card open). Now: firmware from `/sys/class/accel/accel*/device/fw_version` (xrt-smi only
  as a once-per-boot fallback), `flm list`/`flm pull` via `flm_hidden` (bwrap with `/dev/accel` and
  `/sys/class/accel` hidden; FastFlowLM treats a missing NPU as normal for these), `flm list` output cached
  in `$XDG_RUNTIME_DIR` keyed on the flm binary and `find $FLM_MODELS -maxdepth 2` mtimes/sizes, and the
  proxy unit has `PrivateDevices=yes` (its downloaded-model check runs `flm list`). Check with
  `cat /sys/class/accel/accel0/device/power/{runtime_status,runtime_active_time}` around a status call: it
  must stay `suspended` with an unchanged active time. Measured: status --json 0.47 s / 206 processes ->
  0.13 s / 119; card open 25 s with 0 ms NPU activity.
- **Cheap status (0.14.0):** `vox_cache_load` reads Voxtype's [whisper] and [output] once (NUL-separated,
  one Python start) for `status`, `status --json` and `doctor`; `voxtype_cfg get` serves from it until a
  `set`. Call it in the main shell, not inside `$(...)`, or the snapshot is lost. It holds only the keys in its
  `KEYS` list (security review: a quoted TOML key with `\u0000` could otherwise shift the NUL-separated
  stream): add any new key `voxtype_cfg get` reads there, or it reads as empty. Python runs with `-I`
  (`PYI`), so a `json.py` in the current directory isn't imported. Python runs as
  `/usr/bin/python3` (`$PY`): the user's PATH puts mise shims first, doubling processes per call. The
  dictation guard's hook keeps `python3` (changing it would rewrite users' Voxtype configs for ~7 ms).
- **Idle cost, for proportion (2026-10-27):** card closed, everything the plugin runs is <10 mW (quickshell
  0.17% of a core, flm 10 ms CPU/min, proxy wake-ups ~0 since `serve_forever(poll_interval=3600)`; the bar
  check is 10 processes every 15 s per screen). The card skips reassigning `info`/`micInputs` when
  nothing changed, and only the focused screen's widget watches the mic level. Not possible: journald
  `LogFilterPatterns=` for FastFlowLM's ~10 noise lines per request ("only available in system services,
  not in per-user services", systemd 262). Outside the plugin, voxtype-osd-gtk4 idles at ~0.8% of a core.
- **Never let outside data reach Bash arithmetic** (HANCORE's Medium on 0.13.0, b70c61c): `(( ))`,
  `$(( ))` and the numeric tests in `[[ ]]` (`-lt`, `-le`, `-gt`, ...) evaluate their operands as
  arithmetic, and an array subscript in a string like `HOME[$(cmd)]` runs `cmd` (reproduced: a model
  `config.json` with that as `max_position_embeddings` ran a command on `load --ctx`; `set -u` only
  stops it for unset names). Anything from a file, a server response, the FastFlowLM catalog or a
  model folder must match `^[0-9]+$` first. `models_json` keeps only real JSON integers (`count()`),
  and `cmd_load` re-checks digits before comparing. Audit with
  `grep -nE '\(\(|\$\(\(| -(le|ge|lt|gt|eq|ne) ' bin/amd-npu`.
- **Always `Commons.Color`, never bare `Color`** (`import qs.Commons as Commons`, as Omarchy 4.0.5's
  own shell does). Qt 6.12 (Omarchy 4.0.5) adds a `QtQuick` `Color` type that can shadow Omarchy's
  singleton, leaving theme colours `undefined` ("Unable to assign [undefined] to QColor"). A
  standalone Quickshell file on 6.12 shows it; the running shell happened to still resolve it.
  `grep -nE '(^|[^.A-Za-z])Color\.' *.qml` must find nothing. `Style`, `Util` and `Border` aren't
  shadowed. (PR #23, 0.11.4.)
- **The card scrolls (0.12.0).** `KeyboardPanel` caps the card at the screen's logical height under
  the bar: 764 px on the Z13 at 2x, ~604 at 2.5x, ~464 at 3.2x, 504 on a 1080p screen at 2x. The idle
  card is ~640 px and grows with the mic list, warnings, a loaded model or a test result, so the
  column sits in a `Flickable` (the harness card's and Omarchy's Dropbox/Tailscale pattern): wheel,
  touch, Up/Down/j/k via `onMoveRequested`, back to the top on open, scrollbar flashed on open when
  it scrolls. Test scales without touching the config:
  `hyprctl eval 'hl.monitor({ output = "eDP-1", mode = "2560x1600@180", position = "320x1080", scale = 2.5 })'`
  (2560x1600 also divides by 3.2), then `scale = "auto"` to restore; `wtype -k Down` scrolls an open card.
- **Waveform after a scale change (0.13.0):** changing a monitor's scale makes the bar rebuild its
  widgets, and the rebuilt widget used to take the new layout as its baseline, so the Voxtype waveform
  kept the old geometry (found 2026-10-22: after screenshots at 1.6x, the waveform drew below the 2x
  screen). The baseline now also lives in `$XDG_RUNTIME_DIR/amd-npu-screens`; a new widget compares
  against it. Tested: 2 -> 1.6 and back each restart the overlay, a plain shell restart doesn't. Voxtype
  itself restarts (and starts a fresh overlay) on every NPU-only/release switch.
- **Queued dictation (0.13.0):** FastFlowLM serves one request at a time, first come first served
  (2026-10-22: a 22.5 s dictation waited 58 s behind a Gemma 4 E4B answer). The proxy keeps the requests
  it has in flight (`_inflight`: answer / transcription / other, with start times) and answers
  `GET /amd-npu/queue` itself with `{"answering", "dictationWaiting"}`: waiting = a transcription
  started after an answer that's still in flight. Same admission and origin checks as every route.
  While Voxtype is transcribing, the card polls it every 500 ms and the overlay says "Waiting for the
  model response to finish on the NPU..." (the user's wording) instead of "Transcribing...". Test without typing: start a long chat request, then
  `amd-npu ping` (a transcription through the proxy) and read the route.
- **Context picker (0.13.0):** `models_json` adds `maxCtx` for downloaded models
  (`max_position_embeddings` from `$FLM_MODELS/<repo folder>/config.json`, the folder taken from the catalog
  URL; flash models are capped at their fixed default, since their config still says 128k). The card offers
  the default (`-1`, shown as the catalog's `default_context_length`) plus 64k/128k/256k up to `maxCtx`, resets
  to the default when another model is picked, and always passes `--ctx` on Load (so a CLI `--ctx` doesn't
  leak into card loads). `load` refuses a `--ctx` above `maxCtx`; `unload` resets `FLM_CTX` to -1. A context
  change restarts the server (no live swap). Measured 2026-10-22: the NPU memory for context is reserved on
  load (E4B 5.9/6.6/8.0 GB at 32k/64k/128k; 12B 8.6/9.2/10.2/12.2 GB up to 256k; sliding-window attention
  keeps it small), all next to Whisper.
- **Embeddings switch (0.12.0):** Off / On runs `embed off|on` (busy kinds `embedOn`/`embedOff`).
  "Wanted" = `enabled || paused`, so a paused state keeps On lit and Off drops the pause marker. On is
  dimmed while a shared LLM is loaded and embeddings aren't wanted (the CLI would refuse); when the
  model isn't downloaded, On opens `amd-npu pull embed-gemma:300m` in a terminal (it asks first).
- `Dropdown` opens its own popup; inside the card that risks clipping, so the model picker is a
  button list.
- **Don't churn files in the installed plugin folder while the shell runs.** Every change there
  hot-reloads the plugin. On 2026-10-03 a `git checkout -- .` plus `omarchy plugin update` (about 10
  files, screenshots included) fired ~17 reloads in half a second, and Quickshell 0.3.1 segfaulted
  in `qs::io::ipc::IpcHandler::updateRegistration` from `onPostReload` (ipchandler.cpp:318): a
  use-after-free of a torn-down engine generation. The shell relaunched itself and nothing was lost,
  but the user saw the crash. To test, copy only the files that changed, then `omarchy restart shell`.
  Any plugin's `omarchy plugin update` can in principle hit the same upstream bug.
- **Never `pkill -f` a pattern that appears in your own command line** (bit twice). Stop test servers
  by port: `ss -ltnpH 'sport = :PORT'`.
- **Dictation countdown (`Widget.qml`):** follows `voxtype status --follow --format json` (run
  under `setpriv --pdeathsig TERM`, as Omarchy does) and reads `max_duration_secs` from the
  Voxtype config with a watched `FileView` (`parseVoxtypeConfig`: `[audio] max_duration_secs` and
  the `[osd]` keys). It no longer uses Omarchy's OSD, which is pinned bottom-centre with no position
  option and overlapped Voxtype's waveform at the default `top_margin` 0.85. `CountdownOverlay.qml`
  places its own card instead. Voxtype's rule, measured with `hyprctl layers -j` during
  `record start`: for any centred position the waveform is at
  `y = clamp(H * top_margin, margin_px, H - height_px - margin_px)` in logical pixels from the very
  top of the screen (0.78 → y 780 on a 1000 px high screen). The countdown goes 8 px above it, or
  below it if there's no room; for a corner position, or `[osd] enabled = false`, it takes Omarchy's
  OSD spot (`Style.space(67)` from the bottom). Only the bar instance on `Hyprland.focusedMonitor`
  shows it. 0.15.0: `height_px` is only the GTK4 overlay's; with Voxtype's Quickshell overlay (default
  since 1.2.2) the card is 72 px, picked by reading `$XDG_RUNTIME_DIR/voxtype/osd_frontend`
  (`Widget.qml:673`, `voxHeight` at :777). `top-center` with `top_margin` > 0.5 is mirrored like
  Voxtype does: `y = H * (1 - f) - height`.
- **Microphone (`Widget.qml`, 0.7.0):** Voxtype's `[audio] device = "default"` (also `pipewire`,
  `pulse`) follows the system default input at record time, so the card shows
  `Pipewire.defaultAudioSource` and the picker sets the default exactly like Omarchy's audio panel
  (`Pipewire.preferredDefaultAudioSource` + `omarchy-audio-input-set-default <id> <name>`). Any other
  `device` is an ALSA name that locks dictation; the card then shows it and hides the picker. Rules
  copied from Omarchy's panel to keep Quickshell's Pipewire service stable: never read
  `node.properties` (only `nickname`/`description`/`name`), feed the Repeater a snapshot
  (`refreshMicInputs`, every 2 s while the card is open, skipped while recording) rather than the
  live node list. The countdown's mic line binds `Pipewire.defaultAudioSource` live (as Omarchy's
  `bar/widgets/Microphone.qml` does), so it follows an unplug mid-recording; 0.7.0 captured it once
  at record start and went stale. Internal
  inputs (`alsa_input.pci-*`) are labelled "Built-in mic (...)", since their nickname is the codec.
  **No-sound warning (0.7.2):** a `PwNodePeakMonitor` on the default input, enabled only while
  recording and armed 500 ms after it starts (so it doesn't open its stream at the same moment as
  Voxtype's). `peak` is on a perceptual scale, not linear: the built-in mic's room noise reads ~0.34
  while its raw samples peak at 127/32767. Anything above 0.02 counts as sound, so the warning means
  "no signal" (a dead, muted or reconnecting mic, or a noise-gated headset in a pause), not "you
  paused". The delay (`silenceWarnSec`: 0 = off, 3, 5, 10; default 3) lives in
  `~/.config/amd-npu/card.json`, written with `sh -c 'mkdir -p ... && printf ...'`, because plugins
  can't write their own `shell.json` settings. Found on 2026-10-03: replugging the wireless
  headset's receiver mid-recording moved the stream to a headset that sent pure zeros for a while,
  and Whisper then made up "Okay. Thank you." from the silence. To check a mic's real level without
  the shell: `timeout -s INT 2 pw-record --target <source> --rate 16000 --channels 1 --format s16
  /tmp/x.wav`, read the max sample, delete the file. Second test the same day: unplug then replug
  within one recording; after the replug the moved stream stayed silent for 9+ s while new
  recordings on the headset worked at once. It's documented in the README as a known limitation:
  the maintainer chose not to change PipeWire/WirePlumber or Voxtype device settings to work
  around it.
  To test switching without clicking: run `omarchy-audio-input-set-default <id> <name>` (ids from
  `wpctl status`), `voxtype record start`, check `pactl list source-outputs` shows Voxtype's stream
  on that source, `cancel`, then switch back.
- **Security review, 2026-10-03 (0.8.0)** fixed everything it found:
  - **Voxtype consent and restore:** `enable` prints the exact `[whisper]` changes and asks. The card
    opens `amd-npu enable` (Finish setup, Apply plugin update) in a terminal without `--yes`
    (`openSetup`, Widget.qml), so the prompts show there too; `--yes` is for scripts. The original values go to
    `~/.config/amd-npu/voxtype/original-whisper.json` on the first change, and `disable`/`remove`
    restore them (removing keys that weren't there). Copies `config.toml.first`/`.latest` sit beside it.
    `voxtype_cfg` edits the symlink target through a temp file + `os.replace`, and accepts
    `[whisper]  # comment` headers. A user's own `remote_timeout_secs` is only raised, never lowered.
    "On the NPU" means backend remote *and* our endpoint. Installs from before 0.8 have no recorded
    original, so `disable` falls back to `backend = "local"`; originals are never recorded while
    Voxtype already points at the NPU or mid NPU-only round trip (`$VOX_STATE/exclusive`), and are
    deleted after a restore. `voxtype_cfg` reads with `tomllib`, writes strings with `json.dumps`
    (`k:=json` keeps types), so `#`, quotes and decimal timeouts survive; `timeout_ok` never lowers
    a timeout. NPU-only mode switches Voxtype only if it was on the NPU, and back only if the
    marker says amd-npu switched it.
  - **Second review (same day)** also made the proxy parse multipart with the `email` package
    (strict MIME: closing delimiter required, every `name="model"` part counted, one Content-Type
    only), take request slots only after a request fully arrives, and give each connection 60 s for
    its whole request. `port_owner`/the card probe also catch `0.0.0.0`, `::`, `::1` and
    `::ffff:127.0.0.1` listeners (`/proc/net/tcp6`).
  - **Memlock:** only `/etc/security/limits.d/90-amd-npu-memlock.conf` (this user). PAM applies it to
    the user manager, whose hard limit is then unlimited. That's verified here: no `user@` drop-in,
    yet `/proc/<user systemd>/limits` shows unlimited. `enable` runs `flm validate` as
    `systemd-run --user --wait --pipe -p LimitMEMLOCK=infinity`. The old global drop-ins are deleted by
    `install`/`remove`. (The maintainer's machine still uses the lab's `99-npu-memlock.conf` files.)
  - **No silent downloads:** the `flm pull` refreshes in `load`/`enable` are gone. Whisper is pulled
    only after asking. A saved `FLM_LLM` that's no longer fully installed is dropped by `enable`
    (an updated model with new files shows as not installed).
  - `status --json` has `portOk` and `stale`. The card probe reports `foreign` when another UID owns
    52625 (**PORT TAKEN**). The card shows **Apply plugin update** when `install_stale`.
  - `status --json` used to crash when the proxy was stopped (variables were only set in that
    branch); fixed.
  - The CLI exports `no_proxy` for 127.0.0.1, the probe uses `curl --noproxy '*'`, and `chat.py`
    never uses a proxy (it used `ProxyHandler({})`; since the chat-ui work it opens a plain socket)
    and strips C0/C1 control characters from model output (now also lone surrogates, U+2028/2029
    and bidi overrides).
  - The card decodes the plugin path (`decodeURIComponent`) and quotes it twice for
    `omarchy-launch-floating-terminal-with-presentation`, which re-runs `"$*"` through `bash -c`.
- **Driver wedge defence (0.9.0).** On 2026-10-09 a ROCm `llama-server` from another project
  crashed amdxdna while `flm` held the NPU:
  - **What touches the NPU:** ROCr (`libhsa-runtime64`, including LM Studio's bundled copy) walks
    `/sys/class/accel`, matches "aie2" and opens `/dev/accel/accel0`. No environment variable stops it.
    The node is `crw-rw-rw-`, and `DevicePolicy` isn't enforced in user units.
  - **The crash:** the NPU runtime-suspends when `flm` is idle; a newcomer's GET_INFO ioctl resumes it,
    replaying `flm`'s hardware contexts in the caller (`aie2_hwctx_restart`). A kill arriving
    mid-resume hit `Failed to create a rescuer kthread for wq "xdna_mailbox": -EINTR`, then a NULL
    dereference in `xdna_mailbox_alloc_channel`. After that every open/close wedged, processes went
    D-state and unkillable, and shutdown hung on `/home`.
  - **`npu_health`** (never opens the device) reports:
    - `wedged`: one of your own threads in D state with a wchan of `amdxdna*`, `aie2*`, `xdna*` or
      `rpm_resume*` (`ps -L`), or `[amdxdna]` Oops / rescuer lines in `journalctl -k -b 0`;
    - `shared`: other own processes with an fd on `/dev/accel/accel*`, found via
      `find /proc/*/fd -lname`; pids in an `amd-npu*` cgroup don't count;
    - `ok`.
  - **`npu_guard`** runs in enable/disable/load/unload/chat/release/resume. Wedged always refuses;
    shared refuses unless `--force` (parsed globally, except after `hide-npu`).
  - **Card:** the probe reports `stuck` (D-state wchan check) and `released` (marker
    `$STATE_DIR/released`); `status --json` adds `npuHealth`, `npuDetail` and `released`.
  - **`release`/`resume`:** `release` disables and stops the unit and moves Voxtype to its CPU model
    via the exclusive marker; `resume` restarts Whisper-only and moves Voxtype back. Measured: 0.7 s,
    about 2.6 GB of RAM back with `qwen3.5:0.8b` loaded; resume takes 1.6 s, and the Voxtype config is
    byte-identical afterwards.
  - `TimeoutStopSec=15` on `amd-npu.service`, 5 on the proxy.
  - **Released is not broken:** `status` prints no red lines for the stopped server or proxy and
    `doctor` skips the live request (the socket still has to hold the port; `status` still exits 1).
    A request on the socket starts the proxy, so it can show either way (which is why `cmd_status` calls
    `server_up` once, after its `is-active` checks). `doctor` still fails when released and Voxtype
    points at the NPU, since dictation is broken. A stale marker is checked for: with the server up,
    status and doctor judge Voxtype and ping as usual; an enabled unit (`release` always disables it,
    so a `resume` didn't finish) or a failed proxy is red. The card offers model loading and Test
    dictation only while the server is up (`loadShown`, `testShown`), like the Embeddings switch.
  - **Last dictation** is `journalctl --grep ... -n 1 --since=-30d` (`last_latency`): a fixed `-n 200`
    tail lost it after a few Voxtype restarts. ~5 ms CPU, match or not (measured on ~800 entries).
  - `hide-npu` = `bwrap --dev-bind / / --tmpfs /dev/accel --tmpfs /sys/class/accel --die-with-parent`
    (`/dev/dri` and `/dev/kfd` stay).
  - **Test rule: never open `/dev/accel/accel0` from a second process to "test" any of this.** Fake the
    inputs instead (stub `ps`/`journalctl`, `NPU_NODE_GLOB` pointed at a temp file held by a `sleep`),
    as the 0.9.0 tests did.
- **Waveform after monitor changes (0.9.1; GTK4 overlay and pre-1.2.2 only).** Voxtype's Quickshell
  overlay (1.2.2+) makes one surface per output and re-places itself live, so the restart below matches
  nothing there and is just a safety net. `voxtype-osd-gtk4` positions itself once, from the
  screen it started on. On 2026-10-11 it started with HDMI connected; after unplugging, the laptop
  screen (1280x800 logical at 320,1080) got the waveform at y 2024, off-screen. `Widget.qml` keeps a
  `screensSig` (each screen's name and size). A change, after a 3 s debounce and only on the widget
  on `Quickshell.screens[0]`, runs `pkill -TERM -u $(id -u) -x voxtype-osd-gtk` (the kernel
  truncates the name to 15 characters, so `-x voxtype-osd-gtk4` matches nothing; never use `-f`
  here). While recording or transcribing, the restart waits for idle (`osdRestartPending`). The
  daemon restarts its child after 1 s, doubling the delay for children that ran only briefly (1, 2,
  4, 8, 16 s seen when tested five times in two minutes), so test restarts sparingly. IPC:
  `fixWaveform`. The baseline is taken at load, so a shell restart doesn't trigger it.
- **Voxtype 1.1 `mode` vs `backend` (0.10.1, 2026-10-16, voxtype-bin 1.1.1).** `[whisper] backend` is
  deprecated in favour of `mode` (the daemon logs a warning on start and on every transcription).
  Tested with temp configs and `voxtype -c <tmp> transcribe`:
  - `mode` wins when both are set: `mode = "local"` plus `backend = "remote"` transcribes locally;
  - `mode` alone produces no warning.

  So `voxtype_backend` reads `mode`, then `backend`. `voxtype_use` writes `mode` and removes
  `backend`. Both are managed keys, so originals restore exactly (a restored `backend` line lands at
  the end of the section). `enable` renames `backend` to `mode` when the config is already on the
  NPU. A pacman upgrade doesn't restart the running daemon: check
  `systemctl --user show voxtype -p ActiveEnterTimestamp` against the upgrade time before trusting
  "it still works".
- **Voxtype 1.2.1 (checked 2026-11-12, voxtype-bin 1.2.1-2).** Our managed keys read the same
  (`voxtype config get <key>` takes one key per call); dictation, the guard and doctor all passed
  after a daemon restart. What's new that touches us:
  - **Settings panel.** The daemon links `io.voxtype.settings` into `~/.config/omarchy/plugins` on
    start (opt out: `[omarchy] link_settings_plugin = false`; status: `voxtype setup omarchy --status`).
    It edits every schema key through `voxtype config set`, including `whisper.mode`,
    `remote_endpoint`, `remote_model` and `output.pre_recording_command`, so a user can undo our
    setup from there. The card and doctor catch that as they do a hand edit. `config set` writes by
    atomic replace, as `voxtype_cfg set` does, and the card's `FileView` follows it. The link logs
    `PluginRegistry.setEnabled: unknown plugin io.voxtype.settings` and qmlscanner "outside of the
    config folder" warnings: Voxtype's, not ours.
  - **Meeting mode** (`voxtype meeting start`, `[meeting] enabled = false` by default) uses the same
    transcriber (`create_transcriber` in `src/meeting/mod.rs`), so on our config it sends 30 s chunks
    to 52625, the mic and loopback tracks separately. It never runs `pre_recording_command` (only
    the push-to-talk and streaming starts in `src/daemon.rs` do), so **the dictation guard doesn't
    cover meetings**; the meeting guard does (below). Each chunk also takes a turn on
    the NPU like a dictation. Diarization (`simple`, or `ml` with an ONNX model) runs on the CPU,
    and summaries go to Ollama or a remote API, not to us. Nothing to expose on the card; if a
    user asks, the README says meetings are transcribed on the NPU too (see Voxtype 1.3.0).
  - **Model upgrade offers** (`voxtype setup migrate --json`, read-only) are for local models only;
    there were none on our remote config. Accepting one switches engine and model in one write;
    untested whether that leaves remote mode alone, so run doctor after one.
- **Voxtype 1.4.1 (checked 2026-12-26, source read from the v1.4.1 tarball; owner's machine 1.4.1).**
  - **Meeting resume (1.4.0) changes what a SIGKILL means.** A daemon that dies mid-meeting leaves
    `live.json` (written at start and after every chunk) and a tmpfs spool of untranscribed audio
    (`$XDG_RUNTIME_DIR/voxtype/meeting-spool/{mic,loopback}.f32`, up to a chunk plus two pairs). A daemon
    started within `RESUME_WINDOW` (120 s) carries the meeting on (`resume_crashed_meeting`, before the
    main loop) and puts the spool in front of its buffers, so a full chunk can go out right after its
    `recording` write. After a confirmed kill the guard removes the spool (`discard_spool()`, like
    Voxtype's `spool::discard`); the resumed meeting then starts empty and its `recording` write gets the
    usual check (a second kill within 2 minutes halts Voxtype). Not resumed: paused meetings.
  - **Restart delay.** Upstream's unit is now `RestartSec=1` with steps up to 30 s (Omarchy's
    `~/.config/systemd/user/voxtype.service` here is still 5 s), so the halt deadline is
    min(2 s, RestartUSec / 2), read from systemd (0.5 s if unreadable, never for 0).
  - **meeting_state** is still written in place (`std::fs::write`) on start/pause/resume/finalize/stop,
    but deleted on a clean daemon shutdown, so it's absent while idle after a restart: "missing" means
    nothing to do, and creation fires the path unit (tested). `cleanup_stale_meetings` still writes
    `idle` only when it marked meetings interrupted. pid file, cancel trigger and `record cancel`
    (2 s ack) unchanged; `pre_recording_command` runs at the four recording starts (push-to-talk,
    toggle, streaming, and the replayed/queued presses), dictation states still idle, recording,
    transcribing, streaming; logs still go to stderr; "Remote transcription completed in" is still logged
    (via `log_transcription`); the per-section salvage message is unchanged. New files
    `dictation_status.json` (local/cloud setups, not a state) and `meeting-view.owner`.
  - **New engines** deepgram, xai, assemblyai, elevenlabs, voxtype-cloud (serde lowercase): added to
    `voxtype_engine` and the card's names, else the card said READY while dictation went to a cloud.
  - **Not covered, noted:** `[api]` (off by default) serves `/v1/audio/transcriptions` on 127.0.0.1:8573 with
    the loaded transcriber, so in remote mode it relays API callers' audio to 52625 with no hook;
    `whisper.remote_audio_format = "opus"` (default wav) is untested with FastFlowLM; `remote_path`
    would be refused by the proxy's route list; `remote_provider` presets may send that provider's API
    key as a bearer to our port (the proxy ignores it).
- **Voxtype 1.3.0 (checked 2026-11-21).** Findings from the validation round; the work, evidence and
  reviews were kept outside this repo. All of it is handled in 0.15.0 unless noted.
  - **Engine bypass.** A top-level `engine` other than whisper makes Voxtype ignore `[whisper]`
    (also `VOXTYPE_ENGINE`, `transcribe --engine`, `record start --model <other engine's model>`;
    `secondary_model` only works with the built-in hotkey; profiles can't bypass). A missing,
    unknown or unreadable engine means whisper. So two predicates (`bin/amd-npu:294-316`):
    `voxtype_points_here` = `[whisper]` sends to our URL, `voxtype_on_npu` = that and engine whisper.
    The guard stays on `points_here` on purpose: with another engine a whisper `--model` override
    still sends to 52625, so a guard no-op would open a hole (rejected). Also rejected: forcing
    `[whisper] model = large-v3-turbo`, which breaks CPU-model mode (only base.en is local).
    `enable` switches the engine with a consent line and saves it to `original-engine.json`;
    `disable` restores it only if the engine is still whisper (`voxtype_engine_restore`, :341). It is restored only in the "endpoint is ours" branches of `voxtype_restore` (any loopback spelling of our port counts, `OUR_ENDPOINT_RE`); when the user re-pointed `[whisper]`, the saved engine is dropped with a note, like the rest of the group. `enable` prints its NPU claims late (`ok_later`/`flush_later`) so a dropped guard (`enable_stop_if_guard_dropped`) is never preceded by a green line.
    `voxtype_cfg` handles top-level keys with `VOX_SECTION=.` (insert before the first `[table]`; a
    key appended after a table lands inside it and Voxtype ignores it). `status --json` has `onNpu`
    and `engine`; the card uses `onNpu`, which also fixes it showing READY for any remote server.
  - **Config salvage.** Voxtype loads each top-level table separately; any serde failure (wrong
    type, unknown enum value, also in `[output.notification]`) resets that whole table to defaults.
    Unknown keys are fine, syntax errors are fatal. A bad `[output]` drops `pre_recording_command`
    while `[whisper]` still sends to 52625, and `guard_installed` (file only, on purpose: making it
    effective-aware would make "Apply plugin update" loop) still says yes. `guard_effective` asks
    `RUST_LOG=off voxtype -q -c "$VOXTYPE_CONFIG" config get output.pre_recording_command`: 1.3 logs
    its WARN lines to **stdout**, so without both flags another dropped section breaks the match.
    `null` = dropped (`guardIgnored`), failure or empty output = unknown (never red). The answer is
    cached in `$XDG_RUNTIME_DIR/amd-npu-guard-effective` as `<yes|no|unknown> <ident>` (`guard_effective_set`,
    `bin/amd-npu:527`). `ident` is the stat identity (dev.ino.size.mtime_ns.ctime_ns) of the config's real
    path and of the voxtype binary, taken by `vox_cache_load`'s Python run (`shutil.which`, no extra fork):
    an `mtime -nt` test missed `cp -p` restores, package upgrades (mtime kept) and sandbox runs with a
    temp config but the real runtime dir. No ident (cache not loaded, e.g. right after a `set`) means no
    cache. A timeout (`timeout 3`) is remembered as `timeout@<epoch>` and read as unknown for 60 s, then asked again; an old Voxtype's failure is (`unknown`), so it isn't
    exec'd every 5 s. There is no
    `config validate`. `config get` uses the same loader as the daemon. `voxtype config set` refuses
    bad values (rc 2) but replaces a symlinked config with a regular file, so we never shell out to
    it. Hand edits and upgrades are the risk.
  - **Guard speed.** `voxtype record cancel` blocks ~2 s: the CLI waits for the daemon to
    acknowledge, and the daemon is blocked awaiting our hook (`CANCEL_ACK_TIMEOUT` 2 s, hooks have no
    timeout). `lib/dictation-guard.py:70-97` now starts the cancel without waiting and polls for
    `$XDG_RUNTIME_DIR/voxtype/cancel` (10 ms steps, up to 1 s): the trigger file on disk is what makes
    the cancel win over a queued stop, so don't fire and forget. Idle ~50 ms instead of 2.08 s.
    `notify-send` has `timeout=2`. Voxtype's own "hook failed" notice is late and misworded.
  - **`-c` and temp daemons.** `-c <missing file>` silently gives built-in defaults (an item-4 test
    ran on defaults and transcribed on the CPU, nothing sent). The CLI and the daemon resolve `-c`
    separately, and temp daemons share `$XDG_RUNTIME_DIR/voxtype`. The guard reads the real config,
    never `-c`. Don't test with a temp config unless the file exists.
  - **Meetings** (`src/meeting/mod.rs:1073`): chunk transcription is synchronous and blocks the
    daemon's main loop, so push-to-talk started 6 s late (the start was lost) and SIGTERM is ignored
    while finalizing. The state file stays `idle` (read `meeting_state` or `status --extended`), so the
    card is honest but blind. `dictationWaiting` fires for meeting chunks: one waited 52 s behind a
    53 s answer, no loss; a wait over ~177 s fails a chunk. Two requests per 30 s, ~7.3 s of NPU time.
    `meeting start` downloads GTCRN (536 KB) even with `echo_cancel = disabled`. `meeting_state` can
    stay `finalizing` after a killed daemon. The doctor/status warning (`meeting.enabled`) doesn't set
    `ready=1`.
  - **eager / streaming / VAD.** `eager_processing`: 3 requests per 12 s (at +5 s, +10 s and the
    tail), 6.75 s of NPU time vs 2.77 s, a failed chunk is dropped without notice or failed-audio, no
    in-flight cap (the proxy returns 503 past `MAX_REQUESTS` 16); doctor notes it when on.
    `streaming` does nothing on the NPU; in CPU-model mode the state file reads `streaming` (the card
    counts it as recording, `Widget.qml:98`). VAD: the Energy fallback works and silence sends 0
    requests, but noise passes (floor 0.001) and can hallucinate; `voxtype doctor` shows an ERROR
    anyway (`backend = "energy"` silences it). Whether FastFlowLM honours `language` is open (needs a
    non-English clip).
  - **Quickshell overlay (default since 1.2.2).** Supervised child is `qs`; never match
    `voxtype-osd-qui` (the theme follower, which nothing respawns), and `pkill -x voxtype-osd-gtk`
    matches nothing. `osd_frontend` in the runtime dir names the frontend; the compact card is 72 px
    whatever `height_px` says. Measured at scale 1 and 1.25: the countdown sits 8 px above, as
    computed. The chip ("whisper · base.en", the local model key, not the NPU model) draws inside the
    countdown card's bottom padding for ~1.8 s at each start. Cosmetic; no clearance added. The OSD
    child can outlive the daemon.
  - **Restore group rule** (`voxtype_restore`, :425). `[whisper]` mode, backend, endpoint, model and
    timeout restore as one group, and only if the file's `remote_endpoint` is still on our port (any loopback spelling: `OUR_ENDPOINT_RE`, 127.0.0.1, localhost or [::1] on port 52625, trailing slash allowed);
    otherwise it's left alone and the saved originals are dropped. Keys the user changed after enable
    (current is neither ours nor the original) are named; "ours" for mode is `local` when
    `$VOX_EXCLUSIVE` exists. Since 0.15.2 each command restarts Voxtype once (`voxtype_restart_flush`). Not done yet:
    and our own endpoint can be recorded as the "original" (old installs hold `mode local` plus our
    endpoint). The card follows `voxtype config set` edits live; whether the daemon applies a new
    `max_duration_secs` without a restart is untested.
- **F9 toggle (0.11.0).** `hypr/amd-npu-f9-toggle.lua` (`hl.unbind("F9")` + `o.bind("F9", …,
  "voxtype record toggle")`) is copied to `~/.local/state/omarchy/toggles/hypr/`, which Omarchy's
  `default/hypr/toggles.lua` loads after the defaults and the user's bindings (the
  `omarchy-hyprland-toggle` mechanism). Then `hyprctl reload`; if `hyprctl configerrors` reports
  anything, the file is removed and Hyprland reloaded again. `hl.unbind("F9")` removes both of
  Omarchy's F9 bindings (press start, release stop): `hyprctl binds -j` shows 1 F9 binding in toggle
  mode and 2 in hold mode. `status --json` has `f9`; the card's F9 row runs `amd-npu f9 <mode>`.
  **Don't test by sending F9 with wtype**: if the binding misses, the key lands in the focused window.
  Run `voxtype record toggle`, then `record cancel`.
- **Proxy admission (0.11.1, after a marketplace reviewer's note on #10983).** Previously every
  accepted connection got a thread and a deadline timer before the 16-request cap applied, so another
  account could hold partial requests open and exhaust threads and fds.
  - `Server.process_request` now runs `peer_uid()` before any thread exists. Since 0.11.2 (the
    reviewer's second note) it matches the full TCP 4-tuple in `/proc/net/tcp`: local = the client's
    ip:port, remote = the accepted socket's `getsockname()`, state ESTABLISHED (01), and exactly one
    entry, otherwise refused. Ports alone collided: loopback is all of 127.0.0.0/8, so an unrelated
    127.0.0.2→127.0.0.3:52625 socket shares the ports. That was reproduced live, and a crafted-lines
    test shows 0.11.1 picking the decoy's UID. Addresses use `proc_net_addr()`
    (host-order hex, `0100007F` for 127.0.0.1). The listener is IPv4-only, so only `/proc/net/tcp`.
  - Other UIDs are closed at once. This UID's connections are capped by
    `CONNECTIONS = BoundedSemaphore(32)`, released in `process_request_thread`.
  - Tested: 200 half-open own connections give 32 admitted and 168 closed, peaking at 65 threads
    (32 workers plus their timers) and back to 1 afterwards. A proxy believing it runs as another UID
    closes everything at accept.
- **Whisper + embeddings + LLM don't fit (0.11.3, found 2026-10-16 while retaking screenshots).**
  - **Symptom:** with `FLM_EMBED=1` and Whisper on, a shared LLM fails to load. FastFlowLM logs
    `DRM_IOCTL_AMDXDNA_CREATE_HWCTX IOCTL failed (err=-22)` and answers **HTTP 200** with
    `{"error":"Failed to load … model!"}`. `/api/ps` then errors, and the card showed `llm: null`.
  - **Why it went unnoticed:** `warm_llm` only checked for 200, so `load` claimed "Swapped".
  - **Fixes:**
    - `warm_llm` requires `.choices` in the body.
    - A shared load pauses embeddings (`FLM_EMBED=0`, marker `$STATE_DIR/embed-paused-for-llm`, the
      card reads "paused while the LLM shares the NPU").
    - `unload`/`resume` restore them; `rollback_and_die` clears the marker if embeddings were restored.
    - `embed on` refuses in share mode; `embed off` while paused just drops the marker.
  - **NPU-only (LLM + embeddings, no Whisper) works**, so embeddings stay on there.
- **Setup states:** when `amd-npu.service` doesn't exist, the probe asks `amd-npu setup-state`:
  `unsupported` (chip hidden), `driver`, `install`, `reboot` (`ulimit -l` isn't unlimited yet),
  `enable`, or `installed`. The card shows a short explanation, plus Set up / Finish setup / Check
  buttons that open `amd-npu install|enable|check` in a floating terminal. To screenshot a state,
  temporarily prefix the installed copy's `probe` with `echo <state>; exit;`, restart the shell, then
  copy the repo's `Widget.qml` back.
- **Testing the countdown without typing into a window:** `voxtype record start`, screenshot,
  then `voxtype record cancel` (discards). For the "Transcribing..." state, `voxtype record stop`,
  screenshot within ~0.3 s, then `cancel`; check the journal says "Transcription cancelled". To see
  the warning state, temporarily lower `max_duration_secs` in the file. The card re-reads it, but
  the running daemon keeps its old limit until restarted, so it won't auto-stop and type. To test
  placement, add a temporary `[osd]` block (`top_margin = 0.5`; `position = "top-center"` with
  `top_margin = 0.05`; `top_margin = 0.85` with `position = "top-center"`, the mirrored case;
  `position = "bottom-right"`), restart Voxtype, then `record start` and
  `cancel`, and restore the file.
- **Terminal chat (`lib/chat.py`, branch `chat-ui`, design and numbers in `docs/chat-ui-notes.md`).**
  - Output modes: a terminal gets wrapping, colours and animations; `TERM=dumb` gets wrapping only,
    with no escape codes; a pipe gets the text unchanged. `AMD_NPU_CHAT_ANIM=0` or `--no-anim`
    (`amd-npu chat --no-anim` passes it on) turns the animations off. `NO_COLOR` drops colours but
    keeps bold and dim.
  - Wrapping is done by the chat, never the terminal. The last column stays empty, so the terminal
    never soft-wraps and the counted column is always right. A word is printed at once and moved
    to the next line if it reaches the edge, so wrapping never delays text. Columns come from
    `unicodedata` (wide = 2, combining = 0, U+FE0F = 1 because grapheme-aware terminals widen the
    emoji before it); there is no wcwidth in the standard library. The tests' terminal
    (`tests/vt.py`) has its own hand-written width table, so a width bug in the chat shows up there.
    Indents are capped (`_cap`) so a wide character always fits; terminals of any width work.
  - Only the current row is ever redrawn. Words settle from the accent colour as whole words
    (never mid-word; the word still arriving waits for the 0.8 s stall, because at 6 to 7 tok/s
    its pieces are ~156 ms apart, longer than FADE); they are recoloured in place with `CSI n D` only when every character
    involved is in `_width_safe` (ASCII to Latin Extended, CJK, Hangul), otherwise the row is
    redrawn from `\r`. Spaces are never "new"; a combining mark is redrawn with the character it
    sits on.
  - **During an answer the input terminal's ECHO is off** (`Term.quiet`/`loud`, ISIG kept) and
    SIGTSTP is ignored. Keys typed meanwhile wait in the tty and reach readline at the next prompt
    (Enter sends them then); before this, they landed in the middle of the text. With the echo
    off, Ctrl+C prints no `^C` either (that once doubled letters on the real NPU); the row is still
    redrawn from `\r` when stdin isn't the terminal. SIGTERM, SIGHUP and SIGQUIT exit through
    `sys.exit(128 + n)`, so the finally blocks restore the echo, the cursor and the colours;
    `main()` also restores them on any exit (not after `kill -9`: then `stty sane` or `reset`).
    Test with a pty: `tcgetattr(master)[3] & ECHO`.
  - Resizes: a SIGWINCH handler that only sets a flag, installed **before** `import readline`.
    Readline's C handler chains to whatever was installed when it loaded, so the order keeps both
    working. Installed after, it would replace readline's, and the input line would stop
    following resizes. Don't call `os.get_terminal_size` per token: it measured about 29 µs on a pty.
  - Streaming is a plain socket in the main thread (`Stream`): `poll()` when an animation frame is
    due, otherwise a blocking `recv()` with the old 600 s timeout; no threads. It sends
    `Host: 127.0.0.1:52625`, which the proxy's Host check needs, and never uses an environment
    proxy. The parser (`Reply`, no socket, unit-tested byte by byte) accepts chunked bodies
    (sizes `^[0-9A-Fa-f]{1,8}$`, CRLF checked), Content-Length (ASCII digits only) or
    read-to-close, skips 1xx answers, and caps headers at 64 KiB, an unfinished line and a JSON
    error body at 1 MiB. Anything malformed, cut short or too big ends the answer with
    "request failed: ...", never silently as a normal end. Events that aren't the expected
    shapes (non-dict chunks, choices, deltas, non-string text, a non-dict usage, deep nesting) are
    skipped, and `ask()` catches any exception, so no answer can crash the chat.
  - Errors it shows: HTTP status plus `error.message`; FastFlowLM 1.0.9's plain JSON errors with
    HTTP 200 (for example "Max length reached!" when prefill fails); an error chunk mid-stream
    (`ModelRequestError`). Speeds come from the final chunk's `usage`, which FastFlowLM sends
    without `stream_options`.
  - Theme: `${XDG_STATE_HOME:-~/.local/state}/omarchy/current/theme/colors.toml` (what
    `omarchy-theme-color` and the shell read), only `#rrggbb` values, `omarchy-theme-color`'s
    fallbacks, re-read when its stat changes (once per message).
  - Theme file: opened `O_NONBLOCK`, read only if it is a regular file of at most 64 KiB, parsed
    with `tomllib.loads` under `except Exception` (FIFOs, `/dev/zero`, deep nesting all mean no
    theme).
  - Testing: `python3 -I tests/test_chat.py` (39 tests, about 40 s); watch it with
    `python3 -I tests/demo.py`.
    Never point tests at 52625. On the Z13 at 6.4 to 6.8 tok/s (gemma4-it:12b, shared) it used
    0.22 s of CPU per 1000 tokens and about 1.2 writes per token.
  - Screenshots of a test terminal: open it with its own app id and a runtime rule, for example
    `hyprctl eval 'hl.window_rule({ name = "x", match = { class = "^x$" }, float = true,
    no_initial_focus = true, size = "600 640", move = "1300 60" })'`, so it doesn't take focus.
    Disable the rule afterwards with `enabled = false`. Stop capturing before the window closes:
    `grim -g` keeps capturing whatever is behind it.
- **`lib/proxy.py` runs from `~/.local/share/amd-npu/`**, not the repo: re-run `amd-npu enable` after
  changing it.

## Commits

Branch + PR, like the other repos in `~/Github/my-projects`, with merge commits (`gh pr merge --merge
--delete-branch`). The maintainer has OK'd merging PRs for this repo. Before pushing, check that
nothing personal is in the diff: no home-directory usernames, tokens or emails beyond the git author.
Commit messages end with the Co-Authored-By line for Claude.

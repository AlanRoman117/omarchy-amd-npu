# To do

## Before announcing it
- [ ] Test on at least one more XDNA2 machine (Strix Point laptop, Framework 13 AMD AI 300, …).
- [ ] Test a clean install end to end: `install` → reboot → `enable` on a machine with no earlier setup.
- [x] Plugin id keeps the `alanroman117.` prefix: it's Omarchy's own `<username>.<id>` convention
      (`omarchy plugin clone`), and `omarchy.` is reserved for first-party plugins.

## Upstream idea
- [ ] Post to Omarchy Discussions → Suggestions: an NPU option in `omarchy voxtype install`,
      plus an `omarchy-hw-amd-npu` detection helper. Link this repo as the working proof, with the
      measured numbers.

## Own machine
- [ ] Optional: move the Z13 from the broad memlock drop-ins it was first set up with
      (`/etc/systemd/{system,user}.conf.d/99-npu-memlock.conf`,
      `/etc/security/limits.d/99-npu-memlock.conf`) to this repo's narrower
      `user@.service.d` version. Reboot and verify `flm validate`.

## Hardening (optional, from the 2026-09-30 security review)
- [x] 0.3.0: FastFlowLM on browser-blocked port 6669 behind `lib/proxy.py` on 52625 (refuses
      foreign origins, bad `Host`, plain-text bodies, missing models; strips CORS), and its models
      dir read-only. Supersedes 0.2.1's `--cors 0`, which FastFlowLM 1.0.4 only half honours.
- [ ] **For later, report upstream** (FastFlowLM 1.0.4):
      - with `--cors 0` it still sends `Access-Control-Allow-Origin: *` on every response and parses
        `text/plain` bodies as JSON. Fix: no CORS headers with `--cors 0`, and require
        `Content-Type: application/json`.
      - a request naming a catalog model triggers a download; when the download fails (e.g. a
        read-only models dir), the server hangs and stops answering everything, Whisper included.
        Fix: refuse unknown or missing models with an error, or add an opt-out of request-triggered
        downloads.
- [ ] Ask FastFlowLM upstream for an API key / token on `flm serve` (1.0.4 has none), so other
      local processes can't use the server. The proxy now checks `Host` (DNS rebinding) and could
      also require a token once Voxtype and `amd-npu` send one.
- [x] 0.8.0 (security review 2026-10-03): default-deny route allowlist in the proxy (no
      `/api/pull`, `/load`), strict lengths and multipart, client timeout and request cap; Voxtype
      consent + exact restore + atomic writes; per-user memlock only; no silent model downloads;
      hardened units (systemd-analyze 5.4 → 1.8); stale-install detection; `*` origin ignored.
- [x] Multi-user machines: the proxy forwards only to a 6669 owned by this UID, and the card
      (PORT TAKEN) and `status` warn when another account holds 52625. Not prevented outright:
      socket activation of the proxy would close the gap fully.
- [ ] Clean-install test of 0.8.0's per-user memlock on a machine that never had the old global
      drop-ins (this machine still uses the lab's 99-npu-memlock files).

## Local models: ideas
- [ ] Dictation priority in share mode: FastFlowLM runs one request at a time, so a long LLM answer
      delays dictation. Options: ask FastFlowLM upstream for request priority, or have `amd-npu`
      switch Voxtype to the CPU model while an answer is streaming.
- [x] Gemma 4 E4B and 12B measured (2026-10-21, README model table). Still to measure: `qwen3.5:2b`, `lfm2.5-it:1.2b`,
      `gpt-oss:20b`.
- [x] 0.13.0 (2026-10-22): context length picker in the card (`--ctx`; today
  CLI-only). The model's default stays the default (FastFlowLM's catalog: 32,768 for Gemma 4 and Qwen 3.5;
  Gemma 4 goes up to 128k), with a choice next to Share / NPU only, e.g. Default / 64k / 128k, capped at
  what each model supports. Measure what 128k costs in memory on E4B and the 12B first, and say it on the card.
- [x] Embeddings (`embed-gemma:300m`, `--embed 1`) for local RAG tools: `amd-npu embed on|off|status` (0.10.0, 2026-10-15).
- [ ] `status`: show NPU utilisation when FastFlowLM exposes it.

## Upstream (amdxdna)
- [ ] Report the 2026-10-09 oops to the amdxdna maintainers (dri-devel / AMD's xdna-driver repo), on
      kernel 7.2.5 with firmware 1.1.2.65. The sequence:
      - `flm` holds the NPU, and the NPU is runtime-suspended;
      - a second process's `DRM_IOCTL_AMDXDNA_GET_INFO` resumes it, via `aie2_hwctx_restart`;
      - that process is being killed, so `Failed to create a rescuer kthread for wq "xdna_mailbox": -EINTR`;
      - then a NULL dereference in `xdna_mailbox_alloc_channel.cold`.

      Afterwards every open and close hangs in D state. Include the trace from that boot's journal.

## Upstream (Quickshell)
- [ ] Report: rapid hot reloads of a plugin with an `IpcHandler` crash Quickshell 0.3.1 in
      `IpcHandler::updateRegistration` (from `onPostReload`, ipchandler.cpp:318). Seen 2026-10-03 when
      `omarchy plugin update` rewrote ~10 files in the plugin folder at once. Core dump symbolized
      with Arch's debuginfod; see CLAUDE.md.

## Voxtype 1.3.0 round (2026-11-21)
Follow-up tests:
- [ ] Does the daemon apply a changed `max_duration_secs` without a restart? (The card follows it live.)
- [ ] A non-English `language` clip: does FastFlowLM honour `language`?
- [ ] Re-run the checks on Voxtype 1.3.2 (the meeting code was read for 1.3.2; the rest of the round was 1.3.0).
- [x] One Voxtype restart per command (0.15.2: `voxtype_restart` defers, `voxtype_restart_flush` restarts once, after clearing the start limit).
- [ ] Don't record our own endpoint as the "original" `[whisper]` (old installs hold `mode local` plus our endpoint).
- [x] Retake the README screenshots in Jade Horse (done 2026-12-24; the two model shots stay Osaka Jade, still accurate).
- [ ] Card meeting UI (the state file stays idle; use `meeting_state`): only if a user asks.
- [ ] Trim long silence at the start and end of a dictation in the proxy before Whisper sees it. A 32 s
      hold-to-talk with ~15 s of quiet came back as `*Made to the end*` x3 (Whisper fills a mostly non-speech
      30 s window with sound tags); the same card read in 17 s was perfect. Never clip quiet speech; saves NPU time too.

## Next: 0.16, a transport that verifies every request (so meetings can come back)
Meetings fail closed since 0.15.2 because Voxtype can't verify who answers on 127.0.0.1:52625. Plan:
- [ ] A **system** socket unit (root, installed by `amd-npu install`) listening on a **privileged loopback
      port** (below 1024; `/proc/sys/net/ipv4/ip_unprivileged_port_start` is 1024 here), so no other
      account can ever bind it, before or after login.
- [ ] It hands each connection to this user: `systemd-socket-proxyd` (or a tiny equivalent) running **as
      the user**, forwarding to a **0700 Unix socket in `%t`** that the user's proxy listens on (the
      Unix socket's permissions decide who can listen; no TCP port of ours is left for anyone to take).
- [ ] **Fail closed at both hops:** if the Unix socket is missing or not owned by this UID, the
      connection is refused (never forwarded elsewhere); the user proxy keeps its peer and upstream
      checks.
- [ ] Voxtype's `remote_endpoint` moves to the privileged port; then meetings can be allowed again
      (each request reaches only this account's proxy).
- [ ] `doctor` checks `ip_unprivileged_port_start` (if it was lowered to ≤ our port, another account
      could bind it again) and that the system unit is ours.
- [ ] Needs `amd-npu install` again (root); a multi-account machine needs one port per account.
- [ ] Gate it (Fable) and live-test with the owner, as before.

## Voxtype 1.4.1 (2026-12-26)
- [ ] `whisper.remote_audio_format = "opus"`: does FastFlowLM decode Ogg Opus uploads? If not, doctor should say so.
- [ ] Doctor warning when Voxtype's `[api] enabled = true` while Voxtype sends here: the local STT API on 127.0.0.1:8573 relays callers' audio to 52625 with no recipient check.
- [ ] `remote_provider` presets with our endpoint send the provider's API key to 52625: doctor note?
- [ ] Live check of the socket-stop kill and the spool removal on 1.4.1 with the owner (stop the socket mid-meeting).

## Upstream (Voxtype), 1.4 drafts for the owner to post
- [ ] **Crash resume fails with a remote model** (1.4.1, seen 2026-12-26): "Could not carry on meeting <id>:
      Configuration error: Unknown model 'whisper-v3:turbo'". `resume_crashed_meeting` passes the
      recorded model through `MeetingStartOptions`, and a remote model name is then validated as a
      local one.
- [ ] **After that failure the meeting stays "in progress"**: `meeting_state` still reads `recording <id>`,
      `meeting start` says "A meeting is already in progress", `meeting stop` does nothing and `meeting
      status` says recording, until the daemon restarts.
- [ ] **GTCRN is downloaded again** on the first 1.4.1 meeting start (it was there from 1.3), about 9 s
      before the meeting really starts.
- [ ] **A killed meeting is resumed with its spooled audio sent first.** A pre-resume hook (or honouring
      `pre_meeting_command`, see below) would let a guard refuse; today our guard deletes the spool.

## Meeting guard (2026-12-24)
- [x] Live test with the owner (checklist kept in the lab, `voxtype13/meeting-guard/LIVE-TEST.md`) and the Fable review gates (2026-12-24: all steps passed, kills in 47-54 ms).
- [ ] Optional add-on if the gate wants it: keep the guard running during a meeting and recheck the
      port every 0.5 s (closes most of the "port lost mid-meeting" window; costs a live process per meeting).
- [ ] Re-read Voxtype's meeting code (`src/daemon.rs` start/stop, `meeting_state` writes) on every Voxtype release.
- [x] Card: shows VOXTYPE STOPPED (`voxtypeRunning`) and a red line when `meetingGuard` is off or blind (2026-12-24).

## Upstream (Voxtype), drafts for the owner to post
- [ ] **Chip shows the wrong model.** In remote mode the overlay chip shows the local model key
      ("whisper · base.en"); it should show `remote_model`.
- [ ] **`config set` replaces a symlinked config** with a regular file (dotfile managers lose the link).
- [ ] **`meeting start` downloads GTCRN (536 KB)** even with `echo_cancel = "disabled"`.
- [ ] **Meeting chunk transcription blocks the daemon's main loop** (`meeting/mod.rs:1073`, synchronous):
      push-to-talk starts seconds late and SIGTERM is ignored while finalizing.
- [ ] **The OSD child (qs, audio bridge) outlives the daemon** when it's killed.
- [ ] **`-c <missing file>` silently uses built-in defaults.** It should fail.
- [ ] **Stale `meeting_state`** (`finalizing`) after a killed daemon.
- [ ] **`voxtype doctor` shows a VAD ERROR** although the Energy fallback works (`backend = "energy"` silences it).
- [ ] **`pre_recording_command` can't abort a recording.** `record cancel` from the hook stalls ~2 s
      (the CLI waits for an acknowledgement from the daemon that is blocked on the hook), hooks have
      no timeout, and the "hook failed" notice comes late and misworded.
- [ ] **Per-table config salvage** (1.3.0): one bad value resets the whole table, and only a log line
      says so. Ask for a visible notice, and for `config get` to log to stderr, not stdout.
- [ ] **`remote_endpoint` over a Unix socket** (or a pinned server certificate). Voxtype's remote
      client takes `http://`/`https://` only (`src/transcribe/remote.rs:72`, ureq 2 with public CAs),
      so it can't tell who listens on a loopback port: on a shared machine another account that binds
      it first gets dictation and meeting audio and chooses the text. An API key doesn't help (it's
      sent to whoever listens). A Unix socket (permissions decide who can listen) would cover
      dictation, meetings and the file commands at once, and would retire both of our guards.
- [ ] **`pre_meeting_command`, awaited, where a non-zero exit refuses the start** (like
      `pre_recording_command`, but able to say no, and run on every start route: CLI, tray, panel,
      auto-detect). Today nothing runs before a meeting (`start_meeting` in `src/daemon.rs`), so our
      meeting guard watches `meeting_state` and has to SIGKILL the daemon.
- [ ] **`voxtype meeting stop --discard`**: end a meeting without transcribing the buffered tail, and
      the same on SIGTERM when asked (an option or an env var). Every graceful stop sends the tail now
      (`meeting stop` writes `finalizing` and transcribes; shutdown calls `stop_meeting`), so SIGKILL
      is the only safe abort. Pause-then-stop discards in 1.3.2, but only because `transcribe_track`
      returns early when not active; please make it a documented contract or offer the flag.
- [ ] **Is audio captured during a pause transcribed after resume?** `meeting pause` sends nothing by
      itself, but capture keeps buffering (`src/meeting/mod.rs:486`); it looks like the paused part is
      sent after `meeting resume`. Ask which is intended and document it (users expect a pause to
      drop what was said).

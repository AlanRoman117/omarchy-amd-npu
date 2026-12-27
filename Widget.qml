import QtQuick
import QtQuick.Controls as Controls
import Quickshell
import Quickshell.Io
import Quickshell.Hyprland
import Quickshell.Services.Pipewire
import qs.Commons
import qs.Commons as Commons
import qs.Ui

// AMD NPU: bar icon plus a popup card in the style of Omarchy's own panels
// (power, network, bluetooth). The card covers Voxtype dictation on the NPU
// (Whisper) and small local LLMs: load one next to Whisper or give it the
// NPU alone, see what's loaded, test it, unload it. While you dictate, a
// countdown shows above Voxtype's waveform (CountdownOverlay.qml). Before setup,
// the card walks you through it, since Omarchy plugins can't install anything.
Panel {
  id: root
  moduleName: "alanroman117.amd-npu"
  ipcTarget: "alanroman117.amd-npu"
  // Own the IPC target so it can also carry refresh().
  manageIpc: false

  // Bar icon state: "ready" (service active and answering), "stopped", a setup
  // step from `amd-npu setup-state` ("driver", "install", "reboot", "enable"),
  // or "unsupported" (no XDNA2 NPU: widget hidden).
  property string status: "unsupported"
  // Card details, from `amd-npu status --json`.
  property var info: ({})
  property string infoText: ""
  // "", "switch", "load", "unload", "share"
  property string busy: ""
  property bool testingNpu: false
  property bool testingLlm: false
  property string npuTest: ""
  property string llmTest: ""
  property string actionError: ""
  property string selectedModel: ""
  property bool loadExclusive: false
  property bool confirming: false
  // Context for the next load: -1 is the model's own default (FastFlowLM's catalog), otherwise a
  // size up to the model's limit. Back to the default whenever another model is picked.
  property int selectedCtx: -1
  onSelectedModelChanged: selectedCtx = -1

  // Live dictation countdown: Voxtype's state while F9 is held, against its
  // max_duration_secs (read from ~/.config/voxtype/config.toml, default 60).
  property string recState: "idle"
  property int recLimit: 60
  property real recStartMs: 0
  property int recRemaining: 0
  // Voxtype's [osd] settings, so the countdown can sit above its waveform.
  property bool voxOsdEnabled: true
  property string voxOsdPosition: "bottom-center"
  property real voxOsdTopMargin: 0.85
  property int voxOsdHeight: 48
  property int voxOsdMargin: 24
  // Which overlay Voxtype 1.3 draws its waveform with ("quickshell" or "gtk4"), from
  // $XDG_RUNTIME_DIR/voxtype/osd_frontend; empty when the file isn't there.
  property string voxOsdFrontend: ""
  // Voxtype's [audio] device. "default" (and the pipewire/pulse ALSA plugins)
  // follow the system default input at record time; anything else locks
  // dictation to that ALSA device.
  property string voxDevice: "default"

  // The microphone dictation uses: the system default input, as in Omarchy's
  // audio panel. Only nickname/description/name are read, never `properties`,
  // which can destabilise Quickshell's Pipewire service while Voxtype's capture
  // stream appears.
  readonly property var micSource: Pipewire.defaultAudioSource
  readonly property bool micLocked: ["default", "pipewire", "pulse", ""].indexOf(voxDevice) < 0
  readonly property bool micMuted: !micLocked && !!(micSource && micSource.audio && micSource.audio.muted)
  readonly property string micName: micLocked ? voxDevice : micLabel(micSource)
  // "No sound" warning: while recording, the active mic's level is watched
  // (PwNodePeakMonitor, as in Omarchy's audio panel). If nothing louder than
  // speech-level noise arrives for silenceWarnSec, the countdown's mic line
  // says so; it clears as soon as sound returns. 0 turns it off. Kept in
  // ~/.config/amd-npu/card.json, since plugins can't write their shell settings.
  property int silenceWarnSec: 3
  property bool peakArmed: false
  property real lastSoundMs: 0
  property real micSinceMs: 0
  property bool micSilent: false
  // FastFlowLM answers one request at a time: a dictation sent while a model is writing an answer
  // waits for it. The proxy reports that (/amd-npu/queue), checked every half second while
  // transcribing, so the overlay can say so instead of a "Transcribing..." that looks stuck.
  property bool dictationWaiting: false
  // Only the widget on the focused monitor shows the countdown, so only it watches the mic level
  // (one capture stream instead of one per screen).
  readonly property bool peakWatching: recording && peakArmed && onFocusedMonitor && !micLocked && silenceWarnSec > 0 && !!micSource
  readonly property string cardConfigDir: configHome + "/amd-npu"
  onMicSourceChanged: micSinceMs = Date.now()

  // Input list for the picker: a snapshot taken while the card is open, never
  // bound to the live node list (rebuilding from it has crashed Quickshell).
  property var micInputs: []
  // "streaming" is the CPU-model mode with whisper.streaming = true; it records like "recording".
  readonly property bool recording: recState === "recording" || recState === "streaming"
  readonly property bool recWarn: recording && recRemaining <= 15
  // The NPU driver is stuck (a thread asleep in it, or a driver crash in this boot's kernel log):
  // nothing may start or stop on the NPU until a reboot.
  readonly property bool stuck: status === "stuck" || info.npuHealth === "wedged"
  readonly property bool released: status === "released"
  readonly property bool setupMode: ["driver", "install", "reboot", "enable", "foreign"].indexOf(status) >= 0 || stuck
  // The bar makes one widget per monitor; only the one on the focused monitor
  // (where Voxtype draws its waveform) shows the countdown.
  readonly property var barScreen: button.QsWindow.window ? button.QsWindow.window.screen : null

  // GTK4 waveform overlay only: it works out its position once, from the screen it started on, so
  // after a monitor is plugged in or unplugged it can end up off-screen. When the screens change,
  // its process is restarted (the Voxtype daemon starts a new one within about a second), only
  // while Voxtype is idle, and by one widget instance only. This is a safety net: Voxtype 1.2.2+
  // defaults to the Quickshell overlay, which makes one surface per output and re-places itself
  // live, so the restart matches nothing there. Never match voxtype-osd-qui (the theme follower,
  // which nothing respawns); the supervised child is qs.
  readonly property string screensSig: Quickshell.screens.map(function(s) { return s.name + ":" + s.width + "x" + s.height }).join(",")
  property string screensBaseline: ""
  property bool osdRestartPending: false
  readonly property bool osdOwner: !!barScreen && Quickshell.screens.length > 0 && barScreen === Quickshell.screens[0]
  // The baseline is kept in a file too: a scale change makes the bar rebuild its widgets, and a
  // rebuilt widget taking the new layout as its baseline would never restart the waveform.
  readonly property string screensFile: (Quickshell.env("XDG_RUNTIME_DIR") || "/tmp") + "/amd-npu-screens"
  Component.onCompleted: screensReadProc.running = true
  onScreensSigChanged: if (screensBaseline !== "" && screensSig !== screensBaseline) osdDebounce.restart()
  readonly property bool onFocusedMonitor: !Hyprland.focusedMonitor || !barScreen || Hyprland.focusedMonitor.name === barScreen.name
  readonly property string configHome: Quickshell.env("XDG_CONFIG_HOME") || (Quickshell.env("HOME") + "/.config")

  readonly property string cli: decodeURIComponent(Qt.resolvedUrl("bin/amd-npu").toString().replace("file://", ""))
  readonly property var llm: info.llm || null
  readonly property var downloaded: info.downloaded || []
  // Loading needs the NPU server up. A load or unload restarts it, so the controls (and their
  // "Loading..." label) stay while one of those runs.
  readonly property bool loadShown: status === "ready" || busy === "load" || busy === "unload"
  // A dictation test needs the server too; kept while one is running.
  readonly property bool testShown: status === "ready" || testingNpu
  readonly property bool exclusive: info.mode === "exclusive"
  // Voxtype sends its audio to our NPU server. A stale CLI doesn't send info.onNpu; it only says
  // "remote", which then stands in for it.
  readonly property bool backendNpu: info.onNpu === undefined ? info.backend === "remote" : !!info.onNpu
  readonly property bool onNpu: backendNpu && info.service === "active" && !exclusive
  // Voxtype's daemon isn't running (voxtype.service failed or inactive, e.g. after the meeting guard
  // stopped it). Only when the CLI says so (voxtypeRunning) and Voxtype is set up (backend not "-").
  readonly property bool voxStopped: info.voxtypeRunning === false && !!info.backend && info.backend !== "-"
  // bin/amd-npu's meetingGuard: null when meetings are off or Voxtype doesn't send here; otherwise
  // "active", "off" (the path unit isn't running) or "blind" (state_file disabled). Voxtype meetings
  // aren't supported with the plugin (0.15.2): any non-null value is a red line on the card.
  readonly property bool meetingsOn: typeof info.meetingGuard === "string"
  readonly property bool meetingGuardDown: info.meetingGuard === "off" || info.meetingGuard === "blind"
  // "foreign": another account listens where 127.0.0.1:52625 traffic would go (loopback, 0.0.0.0,
  // ::, ::1 or ::ffff:127.0.0.1; port hex CD91). It would receive the audio and choose the text
  // Voxtype types, so this is checked before anything talks to it.
  // "stuck": one of this user's threads is asleep inside the NPU driver. "released": `amd-npu release`.
  // Every 15 s per screen, so it avoids extra processes: bash's own $UID, and a file test for the unit.
  readonly property string probe: "[ -f \"${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user/amd-npu.service\" ] || { " + quote(cli) + " setup-state; exit; }; " +
    "ps -L -u \"$UID\" -o stat=,wchan:40= 2>/dev/null | awk '$1 ~ /^D/ && $2 ~ /^(amdxdna|aie2|xdna|rpm_resume)/ { f = 1 } END { exit !f }' && { echo stuck; exit; }; " +
    "[ -f \"${XDG_CONFIG_HOME:-$HOME/.config}/amd-npu/released\" ] && { echo released; exit; }; " +
    "awk -v u=\"$UID\" 'FNR > 1 && $4 == \"0A\" && $8 != u && $2 ~ /^(0100007F|00000000|00000000000000000000000000000000|00000000000000000000000001000000|0000000000000000FFFF00000100007F):CD91$/ { f = 1 } END { exit !f }' /proc/net/tcp /proc/net/tcp6 2>/dev/null && { echo foreign; exit; }; " +
    "if systemctl --user is-active --quiet amd-npu.service && " +
    "[ \"$(curl -s --noproxy '*' -m 2 -o /dev/null -w '%{http_code}' http://127.0.0.1:52625/api/version)\" = 200 ]; " +
    "then echo ready; else echo stopped; fi"

  // The bar API handed to third-party plugins has run() but not shellQuote(),
  // so quote locally.
  function quote(value) {
    return "'" + String(value).replace(/'/g, "'\\''") + "'"
  }

  function gb(mb) {
    return (Number(mb || 0) / 1024).toFixed(1) + " GB"
  }

  function refresh() {
    if (!probeProc.running) probeProc.running = true
    if (opened && !setupMode && !infoProc.running) infoProc.running = true
  }

  // Refresh every copy of the widget (one per monitor), as BarWidget.broadcast does.
  function refreshAll() {
    var items = bar && typeof bar.moduleWidgets === "function" ? bar.moduleWidgets(moduleName) : [root]
    for (var i = 0; i < items.length; i++) {
      if (items[i] && typeof items[i].refresh === "function") items[i].refresh()
    }
  }

  function runAction(kind, args) {
    if (busy !== "") return
    busy = kind
    actionError = ""
    npuTest = ""
    llmTest = ""
    actionProc.command = [cli].concat(args)
    actionProc.running = true
  }

  // The NPU switch: off releases the NPU and its memory (Whisper and any LLM; dictation moves to
  // Voxtype's CPU model), on brings Whisper back.
  function toggleNpu() {
    if (stuck) return
    runAction("switch", status === "ready" ? ["release"] : ["resume"])
  }

  function npuSubtitle() {
    if (actionError !== "") return actionError
    if (released) return "Off: released. The NPU and its memory are free; dictation uses the CPU model."
    if (status !== "ready") return "Off: the NPU server isn't running."
    var held = gb(info.npuMb) + " NPU + " + gb(info.rssMb)
    if (exclusive && llm) return "On: " + llm.name + " has the NPU alone (" + held + "); dictation on the CPU"
    if (llm) return "On: dictation + " + llm.name + " (" + held + ")"
    if (!onNpu) return "On: Whisper (" + held + "); " + dictationElsewhere()
    return "On: dictation (" + held + ")"
  }

  // "Also using the NPU: llama-server (pid 123)", from status --json's npuDetail ("pid:comm ...").
  function holdersText() {
    var items = String(info.npuDetail || "").split(" ").filter(function(x) { return x !== "" })
    return items.map(function(x) { var i = x.indexOf(":"); return x.slice(i + 1) + " (pid " + x.slice(0, i) + ")" }).join(", ")
  }

  function requestLoad() {
    if (selectedModel === "") return
    if (loadExclusive && !confirming) {
      confirming = true
      return
    }
    confirming = false
    var args = ["load", selectedModel, "--ctx", String(selectedCtx)]
    runAction("load", loadExclusive ? args.concat(["--exclusive", "--yes"]) : args)
  }

  function testNpu() {
    if (testingNpu) return
    testingNpu = true
    npuTest = ""
    pingProc.running = true
  }

  function testLlm() {
    if (testingLlm) return
    testingLlm = true
    llmTest = ""
    benchProc.running = true
  }

  function openFullStatus() {
    if (!bar) return
    close()
    bar.run("omarchy-launch-floating-terminal-with-presentation " + quote(quote(cli)) + " status")
  }

  // A plain floating terminal: the presentation wrapper's logo and "press any key" don't suit a chat.
  function openChat() {
    if (!bar || busy !== "") return
    close()
    bar.run("setsid uwsm-app -- xdg-terminal-exec --app-id=org.omarchy.terminal --title=" + quote("AMD NPU chat") + " -e " + quote(cli) + " chat")
  }

  // Setup runs in a terminal: it asks for sudo, and install ends with a reboot.
  function openSetup(command) {
    if (!bar) return
    close()
    // The helper runs its arguments through `bash -c` again, so the path is quoted twice.
    bar.run("omarchy-launch-floating-terminal-with-presentation " + quote(quote(cli)) + " " + command)
  }

  function statusCaption() {
    if (stuck) return "NPU STUCK"
    if (status === "foreign") return "PORT TAKEN"
    if (status === "driver") return "DRIVER MISSING"
    if (status === "install") return "NOT SET UP"
    if (status === "reboot") return "RESTART NEEDED"
    if (status === "enable") return "ONE STEP LEFT"
    if (busy === "load") return "LOADING MODEL..."
    if (busy === "unload") return "UNLOADING..."
    if (busy === "share" || busy === "switch") return "SWITCHING..."
    if (busy === "embedOn") return "LOADING EMBEDDINGS..."
    if (busy === "embedOff") return "UNLOADING EMBEDDINGS..."
    if (released) return "RELEASED"
    if (status !== "ready") return "STOPPED"
    if (voxStopped) return "VOXTYPE STOPPED"
    if (exclusive) return "LLM ONLY"
    if (info.guardIgnored === true) return "GUARD OFF"
    if (llm && backendNpu) return "READY + LLM"
    if (backendNpu) return "READY"
    var eng = otherEngine()
    if (eng !== "") return eng.toUpperCase()
    if (info.backend === "remote") return "OTHER SERVER"
    return "CPU MODEL"
  }

  function setupText() {
    if (status === "driver") return "This machine has an AMD XDNA2 NPU, but its driver (amdxdna, in Linux 6.14 and later) isn't loaded."
    if (status === "install") return "Run Whisper dictation and small local models on the NPU. Setup installs xrt, xrt-plugin-amdxdna and fastflowlm and raises the locked-memory limit (it asks for your password), then needs a restart."
    if (status === "reboot") return "Installed. Restart the computer to apply the locked-memory limit, then finish setup here."
    if (status === "enable") return "Last step: download Whisper, start the NPU server and point Voxtype at it (it asks before changing Voxtype's settings)."
    if (stuck) return "The NPU driver is stuck" + (info.npuDetail ? " (" + info.npuDetail + ")" : "") + ". Reboot to recover, and save your work first: shutdown may hang on the stuck process. If it sits on the logo for more than a few minutes, hold the power button. Don't turn the NPU on or off until then."
    if (status === "foreign") return "Another account on this computer is using port 52625, where dictation goes. " + (info.guard
      ? "Each recording is cancelled before any audio is sent until it's gone."
      : "Don't dictate until it's gone: it would receive your audio and choose the text that gets typed.") + " Restarting the NPU server (Details) takes the port back once it's free."
    return ""
  }


  // The Embeddings switch: On loads the embedding model next to Whisper, or next to an LLM that has
  // the NPU alone. Whisper, embeddings and a shared LLM don't all fit, so while one shares the NPU
  // embeddings are paused (still wanted, back on unload) or On waits until it's unloaded.
  readonly property var embed: info.embed || ({})
  readonly property string embedName: embed.name || "embed-gemma:300m"
  readonly property bool embedWanted: !!embed.enabled || !!embed.paused
  readonly property bool embedBlocked: !!llm && !exclusive && !embedWanted
  readonly property bool embedCanSwitch: status === "ready" && busy === ""

  function setEmbed(on) {
    if (!embedCanSwitch || embedWanted === on) return
    if (on && embedBlocked) return
    // The download asks first and shows progress, so it runs in a terminal.
    if (on && !embed.installed) { openSetup("pull " + quote(embedName)); return }
    runAction(on ? "embedOn" : "embedOff", ["embed", on ? "on" : "off"])
  }

  function embedText() {
    if (busy === "embedOn") return "Loading " + embedName + " next to Whisper..."
    if (busy === "embedOff") return "Unloading " + embedName + "..."
    if (status !== "ready") return "Turn the NPU on to change this."
    if (embed.paused) return "Paused while " + (llm ? llm.name : "the model") + " is loaded; back when you unload it."
    if (embedBlocked) return "Unload " + (llm ? llm.name : "the model") + " first: Whisper, embeddings and a model don't all fit."
    if (embed.enabled) return embedName + " answers apps that search by meaning (/v1/embeddings)."
    if (!embed.installed) return "On downloads " + embedName + " first (~0.6 GB; it asks)."
    return "Loads " + embedName + " (~0.6 GB) for apps that search by meaning."
  }

  // Voxtype's engine names as the product spells them.
  readonly property var engineNames: ({
    parakeet: "Parakeet", moonshine: "Moonshine", sensevoice: "SenseVoice", paraformer: "Paraformer",
    dolphin: "Dolphin", omnilingual: "Omnilingual", cohere: "Cohere", gguf: "GGUF", openvino: "OpenVINO", soniox: "Soniox",
    deepgram: "Deepgram", xai: "xAI", assemblyai: "AssemblyAI", elevenlabs: "ElevenLabs", "voxtype-cloud": "Voxtype Cloud"
  })
  // The engine when it is not Whisper (Voxtype ignores [whisper] then), else "".
  function otherEngine() {
    var eng = String(info.engine || "")
    if (eng === "" || eng === "whisper") return ""
    return engineNames[eng] || eng
  }

  // Where dictation goes when it is not the NPU, for the switch's subtitle.
  function dictationElsewhere() {
    var eng = otherEngine()
    if (eng !== "") return "Voxtype uses its " + eng + " engine"
    if (info.backend === "remote" && !backendNpu) return "Voxtype uses another server"
    return "Voxtype uses its CPU model"
  }

  function backendText() {
    if (info.backend === "-" || info.backend === undefined) return "not set up"
    var eng = otherEngine()
    if (eng !== "") return eng
    if (backendNpu) return "NPU"
    if (info.backend === "remote") return "Other server"
    return "CPU model"
  }

  function micLabel(node) {
    if (!node) return ""
    var label = String(node.nickname || node.description || node.name || "").trim()
      .replace(/\s+(Input|Mono)$/i, "").replace(/\bMicrophones\b/g, "Microphone")
    // The laptop's own mic is named after its audio chip ("ALC294 Analog"),
    // which doesn't say "built-in". Internal inputs sit on the PCI bus.
    if (String(node.name || "").indexOf("alsa_input.pci-") === 0) return "Built-in mic (" + label + ")"
    return label
  }

  function refreshMicInputs() {
    if (recording || recState === "transcribing") return
    var nodes = Pipewire.nodes ? Pipewire.nodes.values : []
    var list = []
    for (var i = 0; i < nodes.length; i++) {
      var n = nodes[i]
      if (!n || n.isSink || n.isStream || n.name === "quickshell") continue
      if (n.audio || String(n.type || "").indexOf("Source") >= 0) list.push(n)
    }
    // Same inputs as before: keep the list, so the picker's buttons aren't recreated every 2 s.
    var same = list.length === micInputs.length
    for (var j = 0; same && j < list.length; j++) same = list[j] === micInputs[j]
    if (!same) micInputs = list
  }

  // Same as Omarchy's audio panel: Voxtype follows the default at the next recording.
  function setMic(node) {
    if (!node) return
    Pipewire.preferredDefaultAudioSource = node
    if (node.id !== undefined && node.name)
      Quickshell.execDetached(["omarchy-audio-input-set-default", String(node.id), String(node.name)])
  }

  function setSilenceWarn(seconds) {
    silenceWarnSec = seconds
    saveCardProc.command = ["sh", "-c", "mkdir -p \"$1\" && printf '%s\\n' \"$2\" > \"$1/card.json\"",
      "sh", cardConfigDir, JSON.stringify({ silenceWarnSec: seconds })]
    saveCardProc.running = true
  }

  function mmss(seconds) {
    var s = Math.max(0, Math.floor(seconds))
    return Math.floor(s / 60) + ":" + ("0" + (s % 60)).slice(-2)
  }

  // Reads what the card needs from Voxtype's config.toml: the recording limit
  // ([audio] max_duration_secs) and where its waveform sits ([osd]).
  function parseVoxtypeConfig(text) {
    var section = "", values = {}
    var lines = String(text || "").split("\n")
    for (var i = 0; i < lines.length; i++) {
      var line = lines[i].replace(/\s+#.*$/, "").trim()
      var header = /^\[([^\]]+)\]$/.exec(line)
      if (header) { section = header[1].trim(); continue }
      var pair = /^([A-Za-z0-9_]+)\s*=\s*(.+)$/.exec(line)
      if (pair) values[section + "." + pair[1]] = pair[2].trim().replace(/^"(.*)"$/, "$1")
    }
    function num(key, fallback) {
      var n = parseFloat(values[key])
      return isNaN(n) ? fallback : n
    }
    recLimit = Math.round(num("audio.max_duration_secs", 60))
    voxOsdEnabled = values["osd.enabled"] !== "false"
    voxOsdPosition = values["osd.position"] || "bottom-center"
    voxOsdTopMargin = num("osd.top_margin", 0.85)
    voxOsdHeight = Math.round(num("osd.height_px", 48))
    voxOsdMargin = Math.round(num("osd.margin_px", 24))
    voxDevice = values["audio.device"] || "default"
  }

  function saveScreens() {
    screensSaveProc.command = ["sh", "-c", "printf '%s\\n' \"$2\" > \"$1\"", "sh", screensFile, screensSig]
    screensSaveProc.running = true
  }

  function restartWaveform(anyInstance) {
    if (!anyInstance && !osdOwner) return
    if (recState !== "idle") {
      osdRestartPending = true
      return
    }
    osdRestartPending = false
    if (!osdRestartProc.running) osdRestartProc.running = true
  }

  function onVoxtypeState(raw) {
    var data
    try { data = JSON.parse(String(raw)) } catch (e) { return }
    var state = String(data.alt || data["class"] || "idle")
    if (state === recState) return
    recState = state
    if (state === "recording" || state === "streaming") {
      osdFrontendFile.reload()
      recStartMs = Date.now()
      micSilent = false
      peakArmTimer.restart()
      recRemaining = -1
      tickCountdown()
    } else if (state === "idle" && osdRestartPending) {
      restartWaveform(true)
    }
  }

  function tickCountdown() {
    var left = Math.max(0, recLimit - Math.floor((Date.now() - recStartMs) / 1000))
    if (left !== recRemaining) recRemaining = left
    var since = Math.max(recStartMs, micSinceMs, lastSoundMs)
    micSilent = peakWatching && Date.now() - since >= silenceWarnSec * 1000
  }

  IpcHandler {
    target: "alanroman117.amd-npu"

    function open(): void { root.open() }
    function close(): void { root.close() }
    function show(): void { root.open() }
    function hide(): void { root.close() }
    function toggle(): void { root.toggle() }
    function refresh(): void { root.refreshAll() }
    function chat(): void { root.openChat() }
    function fixWaveform(): void { root.restartWaveform(true) }
  }

  onOpenedChanged: {
    if (opened) {
      npuTest = ""
      llmTest = ""
      actionError = ""
      confirming = false
      refresh()
      flick.contentY = 0
      // Nothing else hints that a card taller than the screen has more below, so show the
      // scrollbar for a moment once it's laid out.
      Qt.callLater(function() { if (flick.interactive) { vbar.active = true; barFlash.restart() } })
    }
  }

  // Up / Down (and j / k) in the card: a step of about two rows, kept inside the content.
  function scrollCard(dy) {
    if (!flick.interactive) return
    var maxY = Math.max(0, flick.contentHeight - flick.height)
    flick.contentY = Math.max(0, Math.min(maxY, flick.contentY + dy * Style.space(48)))
    // Setting contentY doesn't move the Flickable, so show the scrollbar for a moment the way a
    // wheel scroll does.
    vbar.active = true
    barFlash.restart()
  }

  Timer {
    id: barFlash
    interval: 700
    onTriggered: vbar.active = flick.moving || vbar.pressed || vbar.hovered
  }

  // 32768 -> "32k"
  function kTokens(n) {
    return Math.round(Number(n) / 1024) + "k"
  }

  // Context sizes for the selected model: its default, then 64k / 128k / 256k up to its own limit.
  function ctxChoices() {
    var m = null
    for (var i = 0; i < downloaded.length; i++) if (downloaded[i].name === selectedModel) m = downloaded[i]
    if (!m) return []
    var def = Number(m.ctx || 32768), most = Number(m.maxCtx || def)
    var out = [{ value: -1, label: kTokens(def) }]
    var sizes = [65536, 131072, 262144]
    for (var j = 0; j < sizes.length; j++) if (sizes[j] > def && sizes[j] <= most) out.push({ value: sizes[j], label: kTokens(sizes[j]) })
    return out
  }

  function ctxText() {
    if (!llm) return ""
    var set = Number(llm.ctxSetting)
    return set > 0 ? kTokens(set) + " tokens" : kTokens(llm.ctx || 32768) + " tokens (model default)"
  }

  onDownloadedChanged: {
    var names = downloaded.map(function(m) { return m.name })
    if (names.indexOf(selectedModel) < 0) selectedModel = names.length > 0 ? names[0] : ""
  }

  visible: status !== "unsupported"
  implicitWidth: visible ? button.implicitWidth : 0
  implicitHeight: visible ? button.implicitHeight : 0

  Process {
    id: probeProc
    command: ["bash", "-c", root.probe]
    stdout: SplitParser {
      onRead: function(line) {
        var value = String(line).trim()
        if (value !== "") root.status = value
      }
    }
  }

  Process {
    id: queueProc
    command: ["curl", "-s", "--noproxy", "*", "-m", "1", "http://127.0.0.1:52625/amd-npu/queue"]
    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: {
        var waiting = false
        try { waiting = !!JSON.parse(String(text || "{}")).dictationWaiting } catch (e) { }
        root.dictationWaiting = waiting && root.recState === "transcribing"
      }
    }
  }

  Timer {
    interval: 500
    repeat: true
    triggeredOnStart: true
    running: root.recState === "transcribing" && root.onFocusedMonitor && root.status === "ready"
    onTriggered: if (!queueProc.running) queueProc.running = true
    onRunningChanged: if (!running) root.dictationWaiting = false
  }

  Process {
    id: infoProc
    command: [root.cli, "status", "--json"]
    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: {
        // Unchanged status: keep the old object, so the card's bindings and lists aren't rebuilt.
        var raw = String(text || "{}")
        if (raw === root.infoText) return
        try { root.info = JSON.parse(raw); root.infoText = raw } catch (e) { }
      }
    }
  }

  Process {
    id: actionProc
    stdout: StdioCollector { waitForEnd: true }
    stderr: StdioCollector {
      id: actionErr
      waitForEnd: true
    }
    onExited: function(exitCode) {
      root.busy = ""
      if (exitCode !== 0) {
        var lines = String(actionErr.text || "").trim().split("\n")
        root.actionError = (lines[lines.length - 1] || "Failed").replace(/\u001b\[[0-9;]*m/g, "").replace(/^Error:\s*/, "")
      }
      root.refreshAll()
    }
  }

  Process {
    id: pingProc
    command: [root.cli, "ping"]
    stdout: StdioCollector {
      id: pingOut
      waitForEnd: true
    }
    onExited: function(exitCode) {
      root.testingNpu = false
      var parts = String(pingOut.text || "").trim().split(" ")
      if (parts[0] === "ok") root.npuTest = "Whisper OK in " + parseFloat(parts[1]).toFixed(2) + " s"
      else if (parts[1] === "no-whisper") root.npuTest = "Whisper is off while the LLM has the NPU"
      else root.npuTest = "Whisper test failed" + (parts[1] ? " (" + parts[1] + ")" : "")
    }
  }

  Process {
    id: benchProc
    command: [root.cli, "bench-llm", "--raw"]
    stdout: StdioCollector {
      id: benchOut
      waitForEnd: true
    }
    onExited: function(exitCode) {
      root.testingLlm = false
      var parts = String(benchOut.text || "").trim().split(" ")
      root.llmTest = parts[0] === "ok"
        ? "Generation " + parseFloat(parts[2]).toFixed(1) + " tok/s (" + parts[3] + " tokens)"
        : "LLM test failed"
    }
  }

  // Voxtype's live state, as Omarchy's own Dictation indicator reads it. The
  // follower dies with the shell (pdeathsig) and is restarted if Voxtype restarts.
  Process {
    id: voxtypeStatus
    command: ["setpriv", "--pdeathsig", "TERM", "voxtype", "status", "--follow", "--format", "json"]
    running: true
    stdout: SplitParser {
      onRead: function(line) { root.onVoxtypeState(line) }
    }
    onExited: {
      root.onVoxtypeState('{"alt": "idle"}')
      voxtypeRetry.restart()
    }
  }

  Timer {
    id: voxtypeRetry
    interval: 10000
    onTriggered: voxtypeStatus.running = true
  }

  Timer {
    interval: 250
    running: root.recording
    repeat: true
    onTriggered: root.tickCountdown()
  }

  FileView {
    path: root.configHome + "/voxtype/config.toml"
    watchChanges: true
    printErrors: false
    onFileChanged: reload()
    onLoaded: root.parseVoxtypeConfig(text())
    onLoadFailed: root.parseVoxtypeConfig("")
  }

  // The file may be created after the shell started (Voxtype writes it when it starts the overlay),
  // so it is read again whenever a recording begins.
  FileView {
    id: osdFrontendFile
    path: (Quickshell.env("XDG_RUNTIME_DIR") || "/tmp") + "/voxtype/osd_frontend"
    watchChanges: true
    printErrors: false
    onFileChanged: reload()
    onLoaded: root.voxOsdFrontend = String(text()).trim()
    onLoadFailed: root.voxOsdFrontend = ""
  }

  Timer {
    id: osdDebounce
    interval: 3000
    onTriggered: {
      root.screensBaseline = root.screensSig
      root.saveScreens()
      root.restartWaveform(false)
    }
  }

  // The layout the waveform was last placed for (this boot), or the current one on the first run.
  Process {
    id: screensReadProc
    command: ["cat", root.screensFile]
    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: {
        var last = String(text || "").trim()
        root.screensBaseline = last !== "" ? last : root.screensSig
        if (last === "") root.saveScreens()
        else if (last !== root.screensSig) osdDebounce.restart()
      }
    }
  }

  Process {
    id: screensSaveProc
  }

  // The GTK4 overlay's process name is truncated to 15 characters by the kernel ("voxtype-osd-gtk4").
  // Matches nothing under the Quickshell overlay, which is fine.
  Process {
    id: osdRestartProc
    command: ["sh", "-c", "pkill -TERM -u \"$(id -u)\" -x voxtype-osd-gtk"]
  }

  PwObjectTracker { objects: root.micSource ? [root.micSource] : [] }

  // Starts half a second into a recording, so it doesn't open its stream on
  // the mic at the same moment as Voxtype's.
  Timer {
    id: peakArmTimer
    interval: 500
    onTriggered: root.peakArmed = root.recording
  }

  onRecordingChanged: if (!recording) { peakArmed = false; micSilent = false }

  PwNodePeakMonitor {
    node: root.peakWatching ? root.micSource : null
    enabled: root.peakWatching
    // Speech is well above 0.02; a silent or still-connecting mic stays below.
    onPeakChanged: if (peak > 0.02) root.lastSoundMs = Date.now()
  }

  FileView {
    path: root.cardConfigDir + "/card.json"
    watchChanges: true
    printErrors: false
    onFileChanged: reload()
    onLoaded: {
      try {
        var v = JSON.parse(text()).silenceWarnSec
        if (typeof v === "number" && v >= 0) root.silenceWarnSec = Math.round(v)
      } catch (e) { }
    }
  }

  Process { id: saveCardProc }

  Timer {
    interval: 2000
    running: root.opened && !root.setupMode
    repeat: true
    triggeredOnStart: true
    onTriggered: root.refreshMicInputs()
  }

  CountdownOverlay {
    targetScreen: root.barScreen
    // Live: if the mic is unplugged mid-recording, PipeWire moves the stream to
    // the new default, and this follows (as Omarchy's own mic indicator does).
    mic: root.micName ? root.micName + (root.micMuted ? " (muted)" : (root.micSilent ? " - no sound" : "")) : "No microphone"
    micAlert: root.micMuted || root.micSilent || !root.micName
    showing: (root.recording || root.recState === "transcribing") && root.onFocusedMonitor
    transcribing: root.recState === "transcribing"
    remaining: Math.max(0, root.recRemaining)
    limit: root.recLimit
    warn: root.recWarn
    label: root.recState === "transcribing" ? (root.dictationWaiting ? "Waiting for the model response to finish on the NPU..." : "Transcribing...")
      : root.mmss(Math.max(0, root.recRemaining)) + (root.recWarn ? " left - finishing soon" : " left")
    voxEnabled: root.voxOsdEnabled
    voxPosition: root.voxOsdPosition
    voxTopMargin: root.voxOsdTopMargin
    // The Quickshell compact card is 72 px whatever height_px says; GTK4 uses height_px.
    voxHeight: root.voxOsdFrontend === "quickshell" ? 72 : root.voxOsdHeight
    voxMargin: root.voxOsdMargin
  }

  // Bar icon: poll at the configured interval. Card details: every 5 s while open.
  Timer {
    interval: Math.max(5, root.setting("refreshIntervalSec", 15)) * 1000
    running: true
    repeat: true
    triggeredOnStart: true
    onTriggered: root.refresh()
  }

  Timer {
    interval: 5000
    running: root.opened
    repeat: true
    onTriggered: root.refresh()
  }

  BarIconButton {
    id: button
    anchors.fill: parent
    bar: root.bar
    text: "\udb81\ude1a"
    // The shell scales `text` to icon size, so the countdown is a label (it widens
    // the slot itself). A vertical bar has no room for it: icon only, still red.
    labelText: root.recording && !vertical ? root.mmss(root.recRemaining) : ""
    fontSize: root.recording ? Style.font.body : Style.bar.iconFont
    active: root.recWarn
    dimmed: root.status !== "ready" && !root.recording
    tooltipText: root.opened || root.recording ? "" : (root.status === "ready"
      ? (root.voxStopped ? "AMD NPU: Voxtype stopped"
      : root.info.guardIgnored === true ? "AMD NPU: guard off"
      : (!root.backendNpu && !root.exclusive && !root.released ? "AMD NPU: dictation not on the NPU"
      : (root.llm ? "AMD NPU: dictation + " + root.llm.name : "AMD NPU: dictation ready")))
      : (root.stuck ? "AMD NPU: driver stuck, reboot needed" : (root.released ? "AMD NPU: released"
      : (root.setupMode ? "AMD NPU: not set up yet" : "AMD NPU server stopped"))))
    onPressed: function(b) { root.toggle() }
  }

  KeyboardPanel {
    id: panel
    anchorItem: button
    owner: root
    bar: root.bar
    open: root.opened
    focusTarget: keyCatcher
    contentWidth: panel.fittedContentWidth(Style.space(380))
    contentHeight: panel.fittedContentHeight(column.implicitHeight)

    PanelKeyCatcher {
      id: keyCatcher
      anchors.fill: parent
      onCloseRequested: root.close()
      onTabRequested: function(direction) { root.switchPanel(direction) }
      // Up / Down (and j / k) scroll the card when it's taller than the screen.
      onMoveRequested: function(dx, dy) { root.scrollCard(dy) }

      // The shell caps the card at the screen's height under the bar. Above 1x scale (or with the
      // mic list, a warning or a test result showing) the content can be taller, so it scrolls
      // instead of running off the screen.
      Flickable {
        id: flick
        anchors.fill: parent
        contentWidth: width
        contentHeight: column.implicitHeight
        clip: true
        boundsBehavior: Flickable.StopAtBounds
        flickableDirection: Flickable.VerticalFlick
        interactive: contentHeight > height
        Controls.ScrollBar.vertical: Controls.ScrollBar {
          id: vbar
          policy: Controls.ScrollBar.AsNeeded
        }

        Column {
          id: column
          width: flick.width
          spacing: Style.space(14)

          // ---------- Hero: chip, title/status, last dictation time ----------
          Item {
            width: parent.width
            implicitHeight: Math.max(heroIcon.implicitHeight, heroLabels.implicitHeight, heroValue.implicitHeight)

            Text {
              id: heroIcon
              textFormat: Text.PlainText
              text: "\udb81\ude1a"
              color: root.bar.foreground
              opacity: root.status === "ready" ? 1 : 0.45
              font.family: root.bar.fontFamily
              font.pixelSize: Style.font.display
              anchors.left: parent.left
              anchors.verticalCenter: parent.verticalCenter
            }

            Column {
              id: heroLabels
              anchors.left: heroIcon.right
              anchors.leftMargin: Style.space(14)
              anchors.right: heroValue.left
              anchors.rightMargin: Style.space(10)
              anchors.verticalCenter: parent.verticalCenter
              spacing: Style.space(2)

              Text {
                text: "AMD NPU"
                color: root.bar.foreground
                font.family: root.bar.fontFamily
                font.pixelSize: Style.font.title
                font.bold: true
                elide: Text.ElideRight
                width: parent.width
              }

              Text {
                textFormat: Text.PlainText
                text: root.statusCaption()
                color: root.status === "ready" && (root.voxStopped || (!root.exclusive && root.info.guardIgnored === true)) ? Commons.Color.urgent : Qt.darker(root.bar.foreground, 1.4)
                font.family: root.bar.fontFamily
                font.pixelSize: Style.font.caption
                font.bold: true
                font.letterSpacing: 1.2
                elide: Text.ElideRight
                width: parent.width
              }
            }

            Column {
              id: heroValue
              visible: !root.setupMode
              anchors.right: parent.right
              anchors.verticalCenter: parent.verticalCenter
              spacing: 0

              Text {
                anchors.right: parent.right
                textFormat: Text.PlainText
                text: root.info.last ? root.info.last.replace("s", " s") : "-"
                color: root.bar.foreground
                font.family: root.bar.fontFamily
                font.pixelSize: Style.font.title
                font.bold: true
              }

              Text {
                anchors.right: parent.right
                text: "LAST DICTATION"
                color: Qt.darker(root.bar.foreground, 1.4)
                font.family: root.bar.fontFamily
                font.pixelSize: Style.font.caption
                font.letterSpacing: 1.2
              }
            }
          }

          PanelSeparator { foreground: root.bar.foreground }

          // ---------- Setup (before amd-npu.service exists) ----------
          Column {
            visible: root.setupMode
            width: parent.width
            spacing: Style.space(10)

            Text {
              textFormat: Text.PlainText
              text: root.setupText()
              color: root.stuck || root.status === "foreign" ? Commons.Color.urgent : root.bar.foreground
              font.family: root.bar.fontFamily
              font.pixelSize: Style.font.bodySmall
              wrapMode: Text.WordWrap
              width: parent.width
            }

            Row {
              id: setupRow
              visible: root.status !== "reboot"
              readonly property string primary: root.status === "install" ? "install" : (root.status === "enable" ? "enable" : (root.status === "foreign" || root.stuck ? "status" : "check"))
              width: parent.width
              spacing: Style.space(6)
              readonly property real cellWidth: (width - spacing) / 2

              Button {
                width: setupRow.cellWidth
                iconText: root.status === "driver" || root.status === "foreign" || root.stuck ? "\uf120" : "\uf019"
                text: root.status === "install" && !root.stuck ? "Set up" : (root.status === "enable" && !root.stuck ? "Finish setup" : "Details")
                fontSize: Style.font.bodySmall
                foreground: root.bar.foreground
                fontFamily: root.bar.fontFamily
                bordered: true
                onClicked: root.openSetup(setupRow.primary)
              }

              Button {
                width: setupRow.cellWidth
                iconText: "\uf120"
                text: "Check"
                visible: root.status !== "driver" && root.status !== "foreign" && !root.stuck
                fontSize: Style.font.bodySmall
                foreground: root.bar.foreground
                fontFamily: root.bar.fontFamily
                bordered: true
                onClicked: root.openSetup("check")
              }
            }
          }

          // ---------- Dictation on/off ----------
          Item {
            visible: !root.setupMode
            width: parent.width
            implicitHeight: Math.max(toggleLabels.implicitHeight, npuSwitch.implicitHeight)

            Column {
              id: toggleLabels
              anchors.left: parent.left
              anchors.right: npuSwitch.left
              anchors.rightMargin: Style.space(10)
              anchors.verticalCenter: parent.verticalCenter
              spacing: Style.space(2)

              Text {
                text: "NPU"
                color: root.bar.foreground
                font.family: root.bar.fontFamily
                font.pixelSize: Style.font.body
                width: parent.width
                elide: Text.ElideRight
              }

              Text {
                textFormat: Text.PlainText
                text: root.npuSubtitle()
                color: root.actionError !== "" ? Commons.Color.urgent : root.bar.foreground
                opacity: root.actionError !== "" ? 1 : 0.6
                font.family: root.bar.fontFamily
                font.pixelSize: Style.font.bodySmall
                width: parent.width
                wrapMode: Text.WordWrap
              }
            }

            ToggleSwitch {
              id: npuSwitch
              anchors.right: parent.right
              anchors.verticalCenter: parent.verticalCenter
              checked: root.status === "ready"
              busy: root.busy === "switch" || root.busy === "share"
              foreground: root.bar.foreground
              onToggled: root.toggleNpu()
            }
          }

          // Another program has the NPU open: the situation that can crash the driver.
          Text {
            visible: !root.setupMode && root.info.npuHealth === "shared"
            textFormat: Text.PlainText
            text: "Also using the NPU: " + root.holdersText() + ". Two programs on the NPU can crash its driver; close it, or start it with amd-npu hide-npu."
            color: Commons.Color.urgent
            font.family: root.bar.fontFamily
            font.pixelSize: Style.font.bodySmall
            wrapMode: Text.WordWrap
            width: parent.width
          }

          // Voxtype ignores its [output] section, so the dictation guard is off, or will be at Voxtype's
          // next restart. enable can't fix that, so it is a warning here and not a setup state.
          Text {
            visible: !root.setupMode && root.info.guardIgnored === true
            textFormat: Text.PlainText
            text: "Guard off: Voxtype ignores its [output] section (run amd-npu doctor)"
            color: Commons.Color.urgent
            font.family: root.bar.fontFamily
            font.pixelSize: Style.font.bodySmall
            wrapMode: Text.WordWrap
            width: parent.width
          }

          // Voxtype's daemon isn't running: no dictation, no meetings (after a meeting-guard stop, or a crash).
          Text {
            visible: !root.setupMode && root.voxStopped
            textFormat: Text.PlainText
            text: "Voxtype isn't running: amd-npu doctor, then systemctl --user start voxtype"
            color: Commons.Color.urgent
            font.family: root.bar.fontFamily
            font.pixelSize: Style.font.bodySmall
            wrapMode: Text.WordWrap
            width: parent.width
          }

          // Voxtype's meetings are on: not supported with the plugin (they're stopped at their start).
          Text {
            visible: !root.setupMode && root.meetingsOn
            textFormat: Text.PlainText
            text: "Voxtype meetings aren't supported with the NPU plugin: any meeting is stopped at its start. Turn them off in Voxtype's Settings panel (or run amd-npu enable)."
              + (root.info.meetingGuard === "off" ? " The meeting guard isn't running either: run amd-npu enable."
              : root.info.meetingGuard === "blind" ? " With Voxtype's state_file disabled the guard may miss one (amd-npu doctor)." : "")
            color: Commons.Color.urgent
            font.family: root.bar.fontFamily
            font.pixelSize: Style.font.bodySmall
            wrapMode: Text.WordWrap
            width: parent.width
          }

          PanelSeparator { visible: !root.setupMode; foreground: root.bar.foreground }

          // ---------- Local model ----------
          Column {
            visible: !root.setupMode
            width: parent.width
            spacing: Style.space(8)

            PanelSectionHeader {
              text: "LOCAL MODEL"
              foreground: root.bar.foreground
              fontFamily: root.bar.fontFamily
            }

            // Loaded: details and actions
            Column {
              visible: !!root.llm
              width: parent.width
              spacing: Style.space(8)

              InfoPair { label: "Model"; value: root.llm ? root.llm.name : "" }
              InfoPair { label: "Size"; value: root.llm ? root.llm.params + " " + root.llm.quant : "" }
              InfoPair { label: "Mode"; value: root.exclusive ? "NPU only (dictation on CPU)" : "Shared with Whisper" }
              InfoPair { label: "Context"; value: root.ctxText() }
              InfoPair { label: "Memory"; value: root.gb(root.info.npuMb) + " NPU + " + root.gb(root.info.rssMb) }
              InfoPair { label: "API"; value: "127.0.0.1:52625/v1" }

              // NPU-only: bring dictation back next to the model (the switch used to do this).
              Button {
                visible: root.exclusive
                width: parent.width
                iconText: "\uf130"
                text: root.busy === "share" ? "Switching..." : "Share the NPU with dictation"
                fontSize: Style.font.bodySmall
                foreground: root.bar.foreground
                fontFamily: root.bar.fontFamily
                bordered: true
                onClicked: root.runAction("share", ["load", root.llm.name, "--share"])
              }

              Row {
                id: llmActions
                width: parent.width
                spacing: Style.space(6)
                readonly property real cellWidth: (width - 2 * spacing) / 3

                Button {
                  width: llmActions.cellWidth
                  iconText: "\uf04b"
                  text: root.testingLlm ? "Testing..." : "Test LLM"
                  fontSize: Style.font.bodySmall
                  foreground: root.bar.foreground
                  fontFamily: root.bar.fontFamily
                  bordered: true
                  onClicked: root.testLlm()
                }

                Button {
                  width: llmActions.cellWidth
                  iconText: "\uf086"
                  text: "Chat"
                  tooltipText: "Chat with the model in a terminal"
                  fontSize: Style.font.bodySmall
                  foreground: root.bar.foreground
                  fontFamily: root.bar.fontFamily
                  bordered: true
                  onClicked: root.openChat()
                }

                Button {
                  width: llmActions.cellWidth
                  iconText: "\uf00d"
                  text: root.busy === "unload" ? "Unloading..." : "Unload"
                  fontSize: Style.font.bodySmall
                  foreground: root.bar.foreground
                  fontFamily: root.bar.fontFamily
                  bordered: true
                  onClicked: root.runAction("unload", ["unload"])
                }
              }

              Text {
                visible: root.llmTest !== ""
                textFormat: Text.PlainText
                text: root.llmTest
                color: root.bar.foreground
                opacity: 0.8
                font.family: root.bar.fontFamily
                font.pixelSize: Style.font.bodySmall
                width: parent.width
                horizontalAlignment: Text.AlignHCenter
              }
            }

            // Server stopped, disabled or released: nothing to load onto (as Embeddings does)
            Text {
              visible: !root.llm && !root.loadShown
              textFormat: Text.PlainText
              text: "Turn the NPU on to load a model."
              color: root.bar.foreground
              opacity: 0.6
              font.family: root.bar.fontFamily
              font.pixelSize: Style.font.bodySmall
              width: parent.width
              wrapMode: Text.WordWrap
            }

            // Not loaded, nothing downloaded
            Text {
              visible: !root.llm && root.loadShown && root.downloaded.length === 0
              textFormat: Text.PlainText
              text: "No models downloaded yet. In a terminal: amd-npu models, then amd-npu pull qwen3.5:4b"
              color: root.bar.foreground
              opacity: 0.6
              font.family: root.bar.fontFamily
              font.pixelSize: Style.font.bodySmall
              width: parent.width
              wrapMode: Text.WordWrap
            }

            // Not loaded: pick a downloaded model, a mode, then load
            Column {
              visible: !root.llm && root.loadShown && root.downloaded.length > 0
              width: parent.width
              spacing: Style.space(6)

              Repeater {
                model: root.downloaded
                Button {
                  required property var modelData
                  width: parent.width
                  leftAlign: true
                  text: modelData.name + "   " + modelData.params + ", ~" + modelData.footprint + " GB"
                  fontSize: Style.font.bodySmall
                  foreground: root.bar.foreground
                  fontFamily: root.bar.fontFamily
                  bordered: true
                  active: root.selectedModel === modelData.name
                  onClicked: {
                    root.selectedModel = modelData.name
                    root.confirming = false
                  }
                }
              }

              Row {
                id: modeRow
                width: parent.width
                spacing: Style.space(6)
                readonly property real cellWidth: (width - spacing) / 2

                Button {
                  width: modeRow.cellWidth
                  text: "Share with Whisper"
                  fontSize: Style.font.bodySmall
                  foreground: root.bar.foreground
                  fontFamily: root.bar.fontFamily
                  bordered: true
                  active: !root.loadExclusive
                  onClicked: { root.loadExclusive = false; root.confirming = false }
                }

                Button {
                  width: modeRow.cellWidth
                  text: "NPU only"
                  fontSize: Style.font.bodySmall
                  foreground: root.bar.foreground
                  fontFamily: root.bar.fontFamily
                  bordered: true
                  active: root.loadExclusive
                  onClicked: { root.loadExclusive = true; root.confirming = false }
                }
              }

              // Context: the model's default, or more room for long chats and documents
              Row {
                id: ctxRow
                visible: ctxRepeater.count > 1
                width: parent.width
                spacing: Style.space(6)
                readonly property real labelWidth: ctxLabel.implicitWidth + Style.space(8)
                readonly property real cellWidth: (width - labelWidth - spacing * ctxRepeater.count) / Math.max(1, ctxRepeater.count)

                InfoLabel {
                  id: ctxLabel
                  width: ctxRow.labelWidth
                  anchors.verticalCenter: parent.verticalCenter
                  text: "Context"
                }

                Repeater {
                  id: ctxRepeater
                  model: root.ctxChoices()
                  Button {
                    required property var modelData
                    width: ctxRow.cellWidth
                    text: modelData.label
                    tooltipText: modelData.value === -1 ? "The model's own default" : modelData.value + " tokens"
                    fontSize: Style.font.bodySmall
                    foreground: root.bar.foreground
                    fontFamily: root.bar.fontFamily
                    bordered: true
                    active: root.selectedCtx === modelData.value
                    onClicked: root.selectedCtx = modelData.value
                  }
                }
              }

              InfoLabel {
                visible: ctxRow.visible
                width: parent.width
                wrapMode: Text.WordWrap
                text: root.selectedCtx === -1
                  ? "The model's default. More holds longer chats and documents."
                  : "Reserves more NPU memory when it loads (Gemma 4 E4B: +2 GB at 128k), and answers slow as a long chat fills it."
              }

              Text {
                visible: root.confirming
                textFormat: Text.PlainText
                text: "Dictation will use the CPU model (lower accuracy) until you unload " + root.selectedModel + "."
                color: Commons.Color.urgent
                font.family: root.bar.fontFamily
                font.pixelSize: Style.font.bodySmall
                width: parent.width
                wrapMode: Text.WordWrap
              }

              Row {
                id: loadRow
                width: parent.width
                spacing: Style.space(6)
                readonly property real cellWidth: (width - spacing) / 2

                Button {
                  visible: root.confirming
                  width: loadRow.cellWidth
                  text: "Cancel"
                  fontSize: Style.font.bodySmall
                  foreground: root.bar.foreground
                  fontFamily: root.bar.fontFamily
                  bordered: true
                  onClicked: root.confirming = false
                }

                Button {
                  width: root.confirming ? loadRow.cellWidth : loadRow.width
                  iconText: "\uf019"
                  text: root.busy === "load" ? "Loading..." : (root.confirming ? "Load anyway" : "Load " + root.selectedModel)
                  fontSize: Style.font.bodySmall
                  foreground: root.bar.foreground
                  fontFamily: root.bar.fontFamily
                  bordered: true
                  onClicked: root.requestLoad()
                }
              }
            }
          }

          PanelSeparator { visible: !root.setupMode; foreground: root.bar.foreground }

          // ---------- Details ----------
          Column {
            visible: !root.setupMode
            width: parent.width
            spacing: Style.space(8)

            PanelSectionHeader {
              text: "DICTATION"
              foreground: root.bar.foreground
              fontFamily: root.bar.fontFamily
            }

            InfoPair { label: "Whisper"; value: (root.info.modelName || "whisper-v3:turbo") + (root.info.model === false ? " (not downloaded)" : "") }
            InfoPair { label: "NPU firmware"; value: root.info.firmware || "-" }
            InfoPair { label: "Voxtype uses"; value: root.backendText() }

            Row {
              id: micRow
              width: parent.width
              spacing: Style.space(8)

              InfoLabel { id: micLabelText; text: "Microphone" }
              Item { width: Math.max(0, micRow.width - micLabelText.implicitWidth - micValue.width - micRow.spacing * 2); height: 1 }
              InfoValue {
                id: micValue
                width: Math.min(implicitWidth, micRow.width - micLabelText.implicitWidth - micRow.spacing * 2)
                elide: Text.ElideRight
                text: (root.micName || "none") + (root.micLocked ? " (Voxtype config)" : (root.micMuted ? " (muted)" : ""))
                color: root.micMuted || !root.micName ? Commons.Color.urgent : root.bar.foreground
              }
            }

            // Pick the input (changes the system default, like Omarchy's audio panel)
            Column {
              visible: !root.micLocked && root.micInputs.length > 1
              width: parent.width
              spacing: Style.space(6)

              Repeater {
                model: root.micInputs
                Button {
                  required property var modelData
                  width: parent.width
                  leftAlign: true
                  text: root.micLabel(modelData)
                  fontSize: Style.font.bodySmall
                  foreground: root.bar.foreground
                  fontFamily: root.bar.fontFamily
                  bordered: true
                  active: !!root.micSource && modelData.id === root.micSource.id
                  onClicked: root.setMic(modelData)
                }
              }

              InfoLabel {
                width: parent.width
                wrapMode: Text.WordWrap
                text: "Sets the system's default input for all apps, as Omarchy's audio panel does."
              }
            }

            // F9: hold to talk (Omarchy's default) or tap to start / tap to stop (amd-npu f9)
            Row {
              id: f9Row
              width: parent.width
              spacing: Style.space(6)
              readonly property real labelWidth: silenceLabel.implicitWidth + Style.space(4)
              readonly property real cellWidth: (width - labelWidth - spacing * 2) / 2

              InfoLabel {
                width: f9Row.labelWidth
                anchors.verticalCenter: parent.verticalCenter
                text: "F9"
              }

              Repeater {
                model: [{ mode: "hold", label: "Hold to talk" }, { mode: "toggle", label: "Tap to toggle" }]
                Button {
                  required property var modelData
                  width: f9Row.cellWidth
                  text: modelData.label
                  fontSize: Style.font.bodySmall
                  foreground: root.bar.foreground
                  fontFamily: root.bar.fontFamily
                  bordered: true
                  active: (root.info.f9 || "hold") === modelData.mode
                  onClicked: if (!active) root.runAction("f9", ["f9", modelData.mode])
                }
              }
            }

            // When the countdown says a mic isn't hearing anything
            Row {
              id: silenceRow
              visible: !root.micLocked
              width: parent.width
              spacing: Style.space(6)
              readonly property real labelWidth: silenceLabel.implicitWidth + Style.space(4)
              readonly property real cellWidth: (width - labelWidth - spacing * 4) / 4

              InfoLabel {
                id: silenceLabel
                width: silenceRow.labelWidth
                anchors.verticalCenter: parent.verticalCenter
                text: "Warn on silence"
              }

              Repeater {
                model: [0, 3, 5, 10]
                Button {
                  required property var modelData
                  width: silenceRow.cellWidth
                  text: modelData === 0 ? "Off" : modelData + " s"
                  fontSize: Style.font.bodySmall
                  foreground: root.bar.foreground
                  fontFamily: root.bar.fontFamily
                  bordered: true
                  active: root.silenceWarnSec === modelData
                  onClicked: root.setSilenceWarn(modelData)
                }
              }
            }

            // Embeddings on the NPU (amd-npu embed on|off), for apps that search by meaning
            Row {
              id: embedRow
              width: parent.width
              spacing: Style.space(6)
              readonly property real labelWidth: silenceLabel.implicitWidth + Style.space(4)
              readonly property real cellWidth: (width - labelWidth - spacing * 2) / 2

              InfoLabel {
                width: embedRow.labelWidth
                anchors.verticalCenter: parent.verticalCenter
                text: "Embeddings"
              }

              Repeater {
                model: [false, true]
                Button {
                  required property var modelData
                  readonly property bool usable: root.embedCanSwitch && !(modelData && root.embedBlocked)
                  width: embedRow.cellWidth
                  text: modelData ? "On" : "Off"
                  fontSize: Style.font.bodySmall
                  foreground: root.bar.foreground
                  fontFamily: root.bar.fontFamily
                  bordered: true
                  opacity: usable || active ? 1 : 0.45
                  active: root.embedWanted === modelData
                  onClicked: if (usable && !active) root.setEmbed(modelData)
                }
              }
            }

            InfoLabel {
              width: parent.width
              wrapMode: Text.WordWrap
              text: root.embedText()
            }
          }

          // ---------- Actions ----------
          Column {
            visible: !root.setupMode
            width: parent.width
            spacing: Style.space(8)

            // The plugin was updated but the running proxy/service files are older: enable applies them.
            Button {
              visible: !!root.info.stale
              width: parent.width
              iconText: "\uf019"
              text: "Apply plugin update"
              tooltipText: "Installs the updated proxy and service files (amd-npu enable)"
              fontSize: Style.font.bodySmall
              foreground: root.bar.foreground
              fontFamily: root.bar.fontFamily
              bordered: true
              onClicked: root.openSetup("enable")
            }

            Row {
              id: actionRow
              width: parent.width
              spacing: Style.space(6)
              readonly property real cellWidth: (width - spacing) / 2

              Button {
                width: actionRow.cellWidth
                iconText: "\uf130"
                text: root.testingNpu ? "Testing..." : "Test dictation"
                visible: root.testShown
                fontSize: Style.font.bodySmall
                foreground: root.bar.foreground
                fontFamily: root.bar.fontFamily
                bordered: true
                onClicked: root.testNpu()
              }

              Button {
                width: root.testShown ? actionRow.cellWidth : actionRow.width
                iconText: "\uf120"
                text: "Full status"
                fontSize: Style.font.bodySmall
                foreground: root.bar.foreground
                fontFamily: root.bar.fontFamily
                bordered: true
                onClicked: root.openFullStatus()
              }
            }

            Text {
              visible: root.npuTest !== "" && root.testShown
              textFormat: Text.PlainText
              text: root.npuTest
              color: root.npuTest.indexOf("OK") >= 0 ? root.bar.foreground : Commons.Color.urgent
              opacity: 0.8
              font.family: root.bar.fontFamily
              font.pixelSize: Style.font.bodySmall
              width: parent.width
              horizontalAlignment: Text.AlignHCenter
            }
          }
        }
      }
    }
  }

  component InfoPair: Row {
    property string label: ""
    property string value: ""

    width: parent.width
    spacing: Style.space(8)

    InfoLabel { text: label }
    Item { width: Math.max(0, parent.width - parent.children[0].implicitWidth - parent.children[2].implicitWidth - parent.spacing * 2); height: 1 }
    InfoValue { text: value }
  }

  component InfoLabel: Text {
    textFormat: Text.PlainText
    color: root.bar.foreground
    opacity: 0.6
    font.family: root.bar.fontFamily
    font.pixelSize: Style.font.bodySmall
  }

  component InfoValue: Text {
    textFormat: Text.PlainText
    color: root.bar.foreground
    font.family: root.bar.fontFamily
    font.pixelSize: Style.font.bodySmall
  }
}

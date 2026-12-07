import QtQuick
import Quickshell.Io
import "Model.js" as Model

// The scanner is local to the panel, independent of the maintenance runner.
Item {
  id: root
  visible: false

  property var report: null
  property bool requested: false
  property bool loading: false
  property bool failed: false
  property var exitCode: null
  property var output: null
  readonly property var helper: ["/usr/bin/env", decodeURIComponent(Qt.resolvedUrl("omaintain").toString().replace(/^file:\/\//, "")), "unsaved"]

  // Settings belong to this panel, not the item or the maintenance runner.
  property bool preferenceDue: false
  property var choices: []
  property string preset: ""
  property string model: ""
  property string effort: ""
  property var held: null
  property var askAnswer: ({})
  property string askAction: ""
  property string askError: ""
  property string preferenceError: ""
  readonly property bool asking: askAction !== ""
  readonly property var role: preset ? {preset: preset, model: model, effort: effort, custom: false} : null

  property var discardMachine: null
  property var discardPreview: null
  property var discardRecovery: null
  property string discardError: ""
  property string discardAction: ""
  property var discardAnswer: ({})
  readonly property bool discardPending: discardAction !== "" || discardPreview !== null
  readonly property bool canRefresh: !loading && askAction !== "ask" && !discardPending

  property var detailItem: null
  property var detailMachine: null
  property var detailReport: null
  property var detailDiff: null
  property string detailFile: ""
  property string detailError: ""
  property int detailGeneration: 0
  property var detailInFlight: null
  property var detailPending: null
  property var detailAnswer: ({})
  readonly property bool detailLoading: detailPending !== null
    || (detailInFlight !== null && detailInFlight.generation === detailGeneration)
  readonly property bool detailLive: detailMachine !== null && detailMachine.status === "ok" && !failed

  function openDetails(machine, item) {
    closeDetails()
    detailMachine = machine
    detailItem = item
    if (detailLive) requestDetails("")
  }

  function closeDetails() {
    ++detailGeneration
    detailPending = null
    detailItem = detailMachine = detailReport = detailDiff = null
    detailFile = detailError = ""
  }

  function showFileList() {
    ++detailGeneration
    detailPending = detailDiff = null
    detailFile = detailError = ""
  }

  function requestDetails(file) {
    if (!detailLive || !detailItem) return
    detailError = ""
    detailFile = file
    detailDiff = null
    const args = ["details"].concat(detailMachine.local ? [] : ["--machine=" + detailMachine.name],
      ["--path=" + detailItem.path, "--kind=" + detailItem.kind, "--branch=" + (detailItem.branch || "")],
      file ? ["--file=" + file] : [])
    detailPending = { generation: detailGeneration, command: helper.concat(args), file: file }
    startDetails()
  }

  function startDetails() {
    if (detailInFlight || !detailPending) return
    detailAnswer = ({})
    detailInFlight = detailPending
    detailPending = null
    detailProcess.command = detailInFlight.command
    detailProcess.running = true
  }

  function receiveDetails(key, value) {
    detailAnswer[key] = value
    if (!("exit" in detailAnswer && "out" in detailAnswer)) return
    const request = detailInFlight
    if (request.generation === detailGeneration && !detailPending) {
      try {
        const result = JSON.parse(detailAnswer.out)
        if (detailAnswer.exit !== 0) detailError = result.error || qsTr("Could not read Git details.")
        else if (request.file) detailDiff = result
        else detailReport = result
      } catch (failure) {
        detailError = qsTr("Could not read Git details.")
      }
    }
    detailInFlight = null
    startDetails()
  }

  function canAsk(machine, item) {
    return canRefresh && !asking && !failed && machine.status === "ok"
      && ["uncommitted", "unpushed", "worktree"].includes(item.kind) && /^(\/|~\/)/.test(item.path || "")
  }

  function loadPreference() {
    if (asking) {
      preferenceDue = true
      return
    }
    preferenceError = ""
    runAsk("preference", [])
  }

  function savePreference(preset, model, effort) {
    preferenceError = ""
    runAsk("preference", ["--preset=" + preset, "--model=" + model, "--effort=" + effort])
  }

  function pickPreset(value) {
    if (asking || value === preset || (value && !choices.some(choice => choice.id === value))) return
    savePreference(value, "", "")
  }

  function pickTuning(flag, value) {
    if (asking || !preset) return
    const chosen = value === Model.DEFAULT ? "" : value
    if (flag === "--model") {
      savePreference(preset, chosen, Model.effortLevels(held, chosen).includes(effort) ? effort : "")
    } else if (flag === "--effort") savePreference(preset, model, chosen)
  }

  function launchAsk(machine, item) {
    if (!canAsk(machine, item)) return
    askError = ""
    runAsk("ask", (machine.local ? [] : ["--machine=" + machine.name]).concat(
      ["--path=" + item.path, "--kind=" + item.kind, "--detail=" + item.text, "--return-on-start"]))
  }

  function runAsk(action, flags) {
    askAnswer = ({})
    askAction = action
    askProcess.command = helper.concat([action], flags)
    askProcess.running = true
  }

  function receiveAsk(key, value) {
    askAnswer[key] = value
    if (!("exit" in askAnswer && "out" in askAnswer && "err" in askAnswer)) return
    const action = askAction
    try {
      if (askAnswer.exit !== 0) throw new Error("Ask command failed")
      if (action === "models") held = Model.listingOf(askAnswer.out)
      if (action === "preference") {
        const { chosen, harnesses } = JSON.parse(askAnswer.out)
        choices = harnesses.map(p => ({id: p.id, title: p.name}))
        const nextPreset = chosen.preset || ""
        const listModels = nextPreset && (preset !== nextPreset || held === null)
        preset = nextPreset
        model = chosen.model || ""
        effort = chosen.effort || ""
        if (listModels) {
          held = "listing"
          runAsk("models", ["--preset=" + preset])
          return
        }
        if (!preset) held = null
      }
    } catch (failure) {
      if (action === "ask") askError = askAnswer.err.trim() || qsTr("Could not start Ask.")
      else {
        preferenceError = askAnswer.err.trim() || qsTr("Could not read or save the Ask settings.")
        if (action === "models") held = Model.listingOf("")  // allow a typed model if the lookup failed
      }
    }
    if (preferenceDue) {
      preferenceDue = false
      runAsk("preference", [])
    } else askAction = ""
  }

  function previewDiscard(machine, item) {
    if (item.kind !== "unpushed" || !item.branch || !canAsk(machine, item)) return
    askError = ""
    discardRecovery = null
    discardError = ""
    discardMachine = machine.local ? "" : machine.name
    runDiscard("preview", ["--path=" + item.path, "--ref=refs/heads/" + item.branch])
  }

  function cancelDiscard() {
    discardMachine = discardPreview = null
  }

  function confirmDiscard() {
    const target = discardPreview
    if (!target || discardAction) return
    discardPreview = null
    runDiscard("confirm", ["--path=" + target.repo, "--ref=" + target.ref, "--oid=" + target.oid,
      "--fingerprint=" + target.fingerprint])
  }

  function runDiscard(action, flags) {
    discardAnswer = ({})
    discardAction = action
    discardProcess.command = helper.concat(["discard", action], discardMachine ? ["--machine=" + discardMachine] : [], flags)
    discardProcess.running = true
  }

  function receiveDiscard(key, value) {
    discardAnswer[key] = value
    if (!("exit" in discardAnswer && "out" in discardAnswer && "err" in discardAnswer)) return
    const action = discardAction
    discardAction = ""
    if (action === "preview" && discardMachine === null) return  // left the tab or closed the panel
    try {
      const result = JSON.parse(discardAnswer.out)
      if (discardAnswer.exit !== 0) {
        discardError = result.error || discardAnswer.err.trim()
        if (discardError) return
        throw new Error("Discard failed")
      }
      if (!(result.machine && result.repo && result.ref && result.oid && result.fingerprint))
        throw new Error("Missing discard target")
      if (action === "preview") discardPreview = result
      else {
        if (!(result.restore && result.recovery_ref)) throw new Error("Missing recovery information")
        discardRecovery = result
        refresh()
      }
    } catch (failure) {
      discardError = discardAnswer.err.trim() || "Could not read the result of Discard."
    }
  }

  function refresh() {
    if (!canRefresh) return
    askError = ""
    requested = true
    loading = true
    exitCode = null
    output = null
    fetch.running = true
  }

  // Output and exit may arrive in either order. Only adopt a complete, successful answer.
  function finish() {
    if (exitCode === null || output === null) return
    try {
      const result = JSON.parse(output)
      if (exitCode !== 0 || !result || !Array.isArray(result.machines) || typeof result.total !== "number")
        throw new Error("invalid report")
      report = result
      failed = false
    } catch (failure) {
      failed = true
    }
    loading = false
  }

  Process {
    id: askProcess
    onExited: function(code) { root.receiveAsk("exit", code) }
    stdout: StdioCollector { onStreamFinished: root.receiveAsk("out", text) }
    stderr: StdioCollector { onStreamFinished: root.receiveAsk("err", text) }
  }

  Process {
    id: detailProcess
    onExited: function(code) { root.receiveDetails("exit", code) }
    stdout: StdioCollector { onStreamFinished: root.receiveDetails("out", text) }
  }

  Process {
    id: discardProcess
    onExited: function(code) { root.receiveDiscard("exit", code) }
    stdout: StdioCollector { onStreamFinished: root.receiveDiscard("out", text) }
    stderr: StdioCollector { onStreamFinished: root.receiveDiscard("err", text) }
  }

  Process {
    id: fetch
    // env turns a missing or non-executable helper into an exit status (Process otherwise only logs it).
    command: root.helper.concat(["fetch"])
    onExited: function(code) {
      root.exitCode = code
      root.finish()
    }
    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: {
        root.output = text
        root.finish()
      }
    }
  }
}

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

  // Ask selections belong to this item only. They are never saved as maintenance settings.
  property Item askRow: null
  property var askItem: null
  property var askMachine: null
  property var choices: []
  property string preset: ""
  property string model: ""
  property string effort: ""
  property var held: null
  property var askAnswer: ({})
  property string askAction: ""
  property string askError: ""
  property bool askFailed: false
  readonly property bool asking: askAction !== ""
  readonly property var role: preset ? {preset: preset, model: model, effort: effort, custom: false} : null

  property var discardMachine: null
  property var discardPreview: null
  property var discardRecovery: null
  property string discardError: ""
  property string discardAction: ""
  property var discardAnswer: ({})
  readonly property bool discardPending: discardAction !== "" || discardPreview !== null
  readonly property bool canRefresh: !loading && !asking && !discardPending

  function canAsk(machine, item) {
    return canRefresh && !failed && machine.status === "ok"
      && ["uncommitted", "unpushed", "worktree"].includes(item.kind) && /^(\/|~\/)/.test(item.path || "")
  }

  function openAsk(row, machine, item) {
    if (!canAsk(machine, item)) return
    closeAsk()
    askRow = row
    askItem = item
    askMachine = machine
    runAsk("harnesses", [])
  }

  function closeAsk() {
    if (asking) return
    askRow = null
    askItem = null
    askMachine = null
    choices = []
    preset = model = effort = askError = ""
    held = null
    askFailed = false
  }

  function pickPreset(value) {
    if (asking || value === preset || !choices.some(choice => choice.id === value)) return
    preset = value
    model = effort = ""
    held = "listing"
    runAsk("models", ["--preset=" + preset])
  }

  function pickTuning(flag, value) {
    if (asking) return
    const chosen = value === Model.DEFAULT ? "" : value
    if (flag === "--model") {
      model = chosen
      if (!Model.effortLevels(held, model).includes(effort)) effort = ""
    } else if (flag === "--effort") effort = chosen
  }

  function launchAsk() {
    if (!askItem || !preset || !canAsk(askMachine, askItem)) return
    runAsk("ask", ["--preset=" + preset, "--path=" + askItem.path, "--kind=" + askItem.kind,
      "--detail=" + askItem.text, "--model=" + model, "--effort=" + effort, "--return-on-start"])
  }

  function runAsk(action, flags) {
    askError = ""
    askFailed = false
    askAnswer = ({})
    askAction = action
    askProcess.command = helper.concat([action], askMachine.local ? [] : ["--machine=" + askMachine.name], flags)
    askProcess.running = true
  }

  function receiveAsk(key, value) {
    askAnswer[key] = value
    if (!("exit" in askAnswer && "out" in askAnswer && "err" in askAnswer)) return
    const action = askAction
    askAction = ""
    try {
      if (askAnswer.exit !== 0) throw new Error("Ask command failed")
      if (action === "ask") closeAsk()
      else if (action === "models") held = Model.listingOf(askAnswer.out)
      else choices = JSON.parse(askAnswer.out).map(p => ({id: p.id, title: p.name, current: false}))
    } catch (failure) {
      askFailed = true
      askError = askAnswer.err.trim()
      if (action === "models") held = Model.listingOf("")  // allow a typed model if the lookup failed
    }
  }

  function previewDiscard(machine, item) {
    if (item.kind !== "unpushed" || !item.branch || !canAsk(machine, item)) return
    closeAsk()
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
    closeAsk()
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

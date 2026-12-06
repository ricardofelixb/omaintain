import QtQuick
import Quickshell.Io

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

  function refresh() {
    if (loading) return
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
    id: fetch
    // env turns a missing or non-executable helper into an exit status (Process otherwise only logs it).
    command: ["/usr/bin/env", decodeURIComponent(Qt.resolvedUrl("omaintain").toString().replace(/^file:\/\//, "")), "unsaved", "fetch"]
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

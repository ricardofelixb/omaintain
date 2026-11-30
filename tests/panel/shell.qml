import QtQuick
import Quickshell

// Changes picked faster than the engine answers: tests/run.sh runs this with quickshell, beside a copy of Service.qml
// whose engine is tests/panel/helper. It prints "panel: ok" or what went wrong.
ShellRoot {
  Service { id: forks }

  property var steps: [
    function() {  // a model then an effort, the second picked while the first is saved: both land, in order
      forks.setTuning(false, "--model", "sonnet")
      forks.setTuning(false, "--effort", "high")
    },
    function() {
      expect(calls(), ["set-agent --model sonnet", "set-agent --effort high", "status --json"], "both changes")
      expect(forks.agentFailed, false, "no failure")
      reset()
      forks.setTuning(false, "--model", "too-long")  // refused, so the effort picked after it is not sent
      forks.setTuning(false, "--effort", "high")
      forks.setSetting("demo", "auto-merge", false)  // another control's change still is
    },
    function() {
      expect(calls(), ["set-agent --model too-long", "set demo auto-merge off", "status --json"],
        "the changes after a refused one")
      expect([forks.agentFailed, forks.agentNote],
        [true, "model name is longer than 200 characters (the changes after it were not made)"], "the refusal")
      expect(forks.settingFailed, false, "the other control's change")
    },
  ]
  property int step: 0
  property var failures: []

  function calls() {
    var request = new XMLHttpRequest()
    request.open("GET", "file://" + Quickshell.env("PANEL_TEST_CALLS"), false)
    request.send()
    return request.responseText.split("\n").filter(function(line) { return line !== "" })
  }
  function reset() {
    var request = new XMLHttpRequest()
    request.open("PUT", "file://" + Quickshell.env("PANEL_TEST_CALLS"), false)
    request.send("")
  }
  function expect(got, wanted, what) {
    if (JSON.stringify(got) !== JSON.stringify(wanted))
      failures.push(what + ": got " + JSON.stringify(got) + ", wanted " + JSON.stringify(wanted))
  }

  Timer {
    interval: 2500
    running: true
    repeat: true
    triggeredOnStart: true
    onTriggered: {
      if (step === 0)
        forks.ready = true  // without initialize(), which asks the engine more than this test is about
      if (step < steps.length) {
        steps[step++]()
        return
      }
      console.log(failures.length === 0 ? "panel: ok" : "panel: " + failures.join("; "))
      Qt.quit()
    }
  }
}

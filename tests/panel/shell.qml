import QtQuick
import Quickshell
import "Model.js" as Model

// Changes picked faster than the engine answers: tests/run.sh runs this with quickshell, beside a copy of Service.qml
// whose engine is tests/panel/helper. It prints "panel: ok" or what went wrong.
ShellRoot {
  Service { id: forks }

  property var steps: [
    function() {  // a model then an effort, the second picked while the first is saved: both land, in order
      expectCopyNotes()
      const settings = { sync: true, merge: true, agent: false }
      expect(Model.settingRows(settings).map(function(row) { return row.name }), ["sync", "merge"],
        "The conflict opt-out is not a panel switch, and tags are each fork's own")
      const checked = {enabled: true, tags: true, localChecks: true, check: {sha: "0123456789abcdef", state: "failed", log: "/state/checks/me-app/0123.log"}}
      expect(Model.forkSettingRows(checked).map(function(row) { return [row.name, row.on] }), [["tags", true], ["local-checks", true]],
        "a fork's strip has its own tags and local checks")
      expect(Model.forkSettingRows({enabled: true}).map(function(row) { return row.on }), [false, false], "both are off until turned on")
      expect([Model.checkText(checked), Model.checkLog(checked)], ["local checks failed on 0123456", checked.check.log],
        "a local check shows its state and opens its log")
      expect([Model.checkText(Object.assign({}, checked, {localChecks: false})), Model.checkText(Object.assign({}, checked, {check: null})),
              Model.checkText(Object.assign({}, checked, {check: {sha: "0123456", state: "", log: ""}}))], ["", "", ""],
        "nothing shows with local checks off, before the first one, or for one that is to run again")
      const timedOut = Object.assign({}, checked, {check: Object.assign({}, checked.check, {timedOut: true})})
      expect([Model.checkText(timedOut), Model.checkLog(timedOut)], ["local checks timed out on 0123456", checked.check.log],
        "a check that timed out says so and opens its log")
      const passed = Object.assign({}, checked, {check: Object.assign({}, checked.check, {state: "passed"})})
      const running = Object.assign({}, checked, {behind: 0, needsYou: [], check: Object.assign({}, checked.check, {state: "running"})})
      expect([Model.checkText(passed), Model.checkLog(passed), Model.checkText(running), Model.checkLog(running)], ["", "", "", ""],
        "a passed or running check has no row of its own")
      expect([Model.statusText(running, 0), Model.statusText(passed, 0)], ["up to date with upstream · checking 0123456 · not run yet", ""],
        "a running check is a word in the fork's status line")
      expect(Model.changeAnswer(0, JSON.stringify({ settings: settings }), ""),
        { failed: false, note: "", settings: settings }, "A successful toggle keeps the settings without a save notice")
      const ended = {enabled: true, lastLog: "/state/agents/me-app.reviewer-2.log"}  // its loop is over, the log kept
      expect([Model.agentText(ended), Model.agentLog(ended)], ["", ""], "a loop that is over shows nothing")
      const loop = {phase: "resolving", round: 2, log: "/state/agents/me-app.resolver-2.log"}
      expect(Model.agentText({enabled: true, review: Object.assign({}, loop, {phase: "reviewing", round: 7})}), "reviewing round 7",
        "a review runs until it is clean: its round has no cap")
      expect(Model.changeAnswer(0, JSON.stringify({enabled: true, agent: {}}), "").note, "Saved: review on", "a saved review has no rounds")
      expect([Model.agentText({enabled: true, review: loop}), Model.agentLog({enabled: true, review: loop})], ["agent resolving (round 2)", ""],
        "a loop at work shows where it is without its log")
      const stopped = Object.assign({}, loop, {phase: "needs-you", reason: "the agent stopped without pushing"})
      expect(Model.agentLog({enabled: true, lastLog: ended.lastLog, review: stopped}), loop.log, "a loop that needs you opens its log")
      const agent = {since: "2026-12-01T10:00:00Z", log: "/state/agents/me-app.log", working: true}
      expect([Model.agentLog({enabled: true, agent: agent}), Model.agentLog({enabled: true, agent: Object.assign({}, agent, {working: false})})],
        ["", agent.log], "an agent's log opens once it stopped before resolving")
      expect(Model.settingsPlaceholder("agent", "vps", "this machine", "ok", false, 1, false, ""),
        "Switching machines…", "Agent shows the machine change in flight")
      expect(Model.settingsPlaceholder("review", "", "vps", "", true, 0, false, ""),
        "Checking agents on vps…", "Review loads runner capabilities, not forks")
      expect(Model.settingsPlaceholder("sync", "", "vps", "", true, 0, false, ""),
        "Reading your forks…", "Sync keeps its fork loading message")
      expect(Model.settingsPlaceholder("agent", "", "vps", "ok", false, 0, false, ""),
        "Switch a fork on first.", "An empty runner is not loading")
      forks.agent = {chosen: {custom: "my-agent", model: "old"}, model: "old"}
      forks.setTuning(false, "--model", "sonnet")
      forks.setTuning(false, "--effort", "high")
      expect(forks.agentSaveText(false), "Saving model…", "Agent shows the active selection before the helper answers")
      expect(forks.agentSaveText(false, "--model"), "Saving model…", "The model label shows the save in flight")
      expect(forks.agentSaveText(false, "--effort"), "Saving effort…", "The effort label shows a queued save immediately")
      expect(forks.agentSaveText(false, ""), "", "Tuning saves are not repeated above the controls")
      expect(forks.agentSaveText(true, "--model"), "", "The Agent save does not appear in Review")
      expect(forks.agent.model, "old", "Agent keeps the confirmed choice while saving")
    },
    function() {
      expect(calls(), ["set-agent --model sonnet", "set-agent --effort high", "status --json"], "both changes")
      expect(forks.agentFailed, false, "no failure")
      expect(forks.agentSaveText(false, "--model"), "", "The model label resets after saving")
      expect(forks.agentSaveText(false, "--effort"), "", "The effort label resets after saving")
      expect(forks.agentNote, "Saved: the custom command", "Agent shows success only after the save")
      expect(forks.agent.model, "sonnet", "Agent uses the confirmed setting without waiting for status")
      reset()
      forks.setTuning(false, "--model", "too-long")  // refused, so the effort picked after it is not sent
      forks.setTuning(false, "--effort", "high")
      forks.setSetting("auto-merge", false)  // another control's change still is, and its switch has flipped
      expect(forks.settings, { "auto-merge": false }, "a setting flips at once")
    },
    function() {
      expect(calls(), ["set-agent --model too-long", "set auto-merge off", "status --json"],
        "the changes after a refused one")
      expect([forks.agentFailed, forks.agentNote],
        [true, "model name is longer than 200 characters (the changes after it were not made)"], "the refusal")
      expect(forks.agent.model, "sonnet", "a refused setting does not change the confirmed Agent choice")
      expect(forks.settingFailed, false, "the other control's change")
      reset()
      forks.changeMachine("add", "vps")  // checked and updated at once, with a progress line until it answers
      forks.changeMachine("add", "other")  // while one is going, another is not started
      expect(forks.otherNote, "Checking vps and updating its copies…", "the progress line")
    },
    function() {
      expect(calls(), ["updates add vps", "status --json"], "adding a machine")
      expect([forks.otherFailed, forks.otherNote], [false, "vps added; vps: 1 copy updated"], "its answer")
      reset()
      forks.changeMachine("add", "nogit")
    },
    function() {
      expect([forks.otherFailed, forks.otherNote], [true, "nogit: git is missing"], "a machine without git")
      reset()
      forks.settings = { sync: true, merge: true }
      forks.setSetting("sync", false)  // two switches flipped faster than the first is saved
      forks.setSetting("merge", false)
      shown = []
    },
    function() {
      expect(calls(), ["set sync off", "set merge off", "merge saved", "status --json"], "both settings")
      expect(shown.filter(function(settings) { return settings.merge !== false }), [],
        "a switch still to save stays flipped when the one before it is saved")
      expect(forks.settings, { sync: false, merge: false }, "both saved")
      reset()
      forks.review = {enabled: true}
      forks.refresh(true)
      forks.setReview(false)  // queued behind the listing
      expect(forks.agentSaveText(true), "Saving review settings…", "Review shows pending even while queued behind status")
      expect(forks.agentSaveText(false), "", "The Review save does not appear in Agent")
      expect(forks.review.enabled, true, "Review keeps the confirmed switch value while saving")
      forks.setSetting("merge", false)
      forks.setEnabled("owner/fork", true)
    },
    function() {
      expect(calls(), ["status --json", "set-review off", "set merge off", "merge saved", "enable owner/fork", "status --json"],
        "the fork waits for settings queued behind the listing")
      expect(forks.agentSaveText(true), "", "Review has finished saving")
      expect(forks.agentNote, "Saved: review off", "Review shows success only after the save")
      expect(forks.review.enabled, false, "Review uses the confirmed setting without waiting for status")
      expect(forks.review.agent, null, "the shared reviewer has no separate agent")
      expect(forks.review.model, "sonnet", "the shared reviewer inherits the resolver's model")
      reset()
      forks.setSetting("merge", false)  // starts before the fork is switched on
      forks.setEnabled("owner/fork", true)
    },
    function() {
      expect(calls(), ["set merge off", "merge saved", "enable owner/fork", "status --json"],
        "the fork waits for a setting in flight")
      reset()
      forks.setEnabled("owner/first", true)
      forks.setSetting("merge", false)
      forks.setEnabled("owner/second", true)
    },
    function() {
      expect(calls(), ["enable owner/first", "set merge off", "merge saved", "enable owner/second", "status --json"],
        "a queued setting can run between fork switches")
      reset()
      forks.apply('{"state":"ok","forks":[{"slug":"owner/new","enabled":false},{"slug":"owner/kept","enabled":true}]}', "")
      forks.setSetting("agent", false)
      forks.setEnabled("owner/new", true)
      forks.setEnabled("owner/kept", false)
      forks.setEnabled("owner/kept", true)
      shownForks = []
    },
    function() {
      expect(calls(), ["set agent off", "disable owner/kept", "status --json"], "skip enables, not disables, after a refused setting")
      expect(shownForks.some(function(rows) {
        return rows.length === 2 && rows.every(function(fork) { return !fork.enabled })
      }), true, "roll back the optimistic enables before the next listing")
      expect([forks.settingFailed, forks.settingNote],
        [true, "the runner vps is unreachable\nQueued forks were not switched on."], "explain why the enables were canceled")
      reset()
      forks.setSetting("merge", false)  // clear the preceding save failure before testing the fork itself
    },
    function() {
      expect(forks.settingFailed, false, "a saved setting clears the previous failure")
      reset()
      forks.apply('{"state":"ok","forks":[{"slug":"owner/pending","enabled":false}]}', "")
      forks.setEnabled("owner/pending", true)
      forks.syncNow("owner/pending")
    },
    function() {
      expect(calls(), ["enable owner/pending", "enable saved", "status --json"], "no sync before the enable is saved")
      forks.syncNow("owner/pending")
    },
    function() {
      expect(calls(), ["enable owner/pending", "enable saved", "status --json", "run --fork owner/pending --now", "status --json"],
        "sync now works after the enable is saved")
      since = calls().length  // keep the saved enable in the stand-in engine's log
      forks.refresh(true)
      forks.setSetting("merge", false)
      expect(forks.canSync("owner/pending"), false, "disable sync while the setting is queued behind a listing")
      forks.syncNow("owner/pending")
    },
    function() {
      expect(calls().slice(since), ["status --json", "set merge off", "merge saved", "status --json"],
        "no run with a setting still queued")
      expect(forks.canSync("owner/pending"), true, "allow sync once the setting saves")
      since = calls().length
      forks.setSetting("agent", false)
      expect(forks.canSync("owner/pending"), false, "disable sync while the setting is saving")
      forks.syncNow("owner/pending")
    },
    function() {
      expect(forks.canSync("owner/pending"), false, "keep sync disabled when the setting fails")
      forks.syncNow("owner/pending")
      forks.setSetting("agent", false)
    },
    function() {
      expect(calls().slice(since), ["set agent off", "status --json", "set agent off", "status --json"],
        "no run while saving or after the failed save")
      expect(forks.canSync("owner/pending"), true, "allow sync after the retry saves")
      since = calls().length
      forks.syncNow("owner/pending")
    },
    function() {
      expect(calls().slice(since), ["run --fork owner/pending --now", "status --json"], "sync now works after the retry")
      const fork = {slug: reviewSlug, enabled: true, review: {phase: "needs-you"}, needsYou: [
        {kind: "warning", text: "sync PR has no checks"}, {kind: "review", text: "review stopped"}
      ]}
      expect(Model.needsRows([fork]).map(function(row) { return row.stoppedReview }), [false, true],
        "offer the actions only on the stopped review warning")
      forks.savedForks = [fork]
      since = calls().length
      forks.actOnReview("retry", reviewSlug)
      expect(label("retry", reviewSlug), "Retrying…", "retry acknowledges the click before the helper answers")
      expect(label("retry", "owner/other"), "Retry", "retry feedback is for the affected fork only")
      expect(forks.canManageReview(reviewSlug), false, "disable both actions while retry is running")
      forks.actOnReview("dismiss", reviewSlug)  // can't start a second command yet
    },
    function() {
      expect(calls().slice(since), ["retry owner/pending", "status --json"], "retry addresses the fork and refreshes")
      expect(forks.reviewActionNote, "", "retry completion does not claim success")
      expect(warnings(), ["owner/pending: sync PR has no checks", "owner/pending: review stopped"],
        "retry completion does not clear the stopped review")
      gate("failure")
      forks.actOnReview("dismiss", reviewSlug)
    },
    function() {
      expect(forks.reviewActionNote, "owner/pending: the review loop is busy", "report dismissal failure")
      expect(forks.canManageReview(reviewSlug), true, "keep the stopped review after failure")
      gate("busy")
      forks.actOnReview("dismiss", reviewSlug)
    },
    function() {
      expect(forks.reviewActionNote, "Another run is going.", "report run-lock contention despite exit zero")
      expect(forks.canManageReview(reviewSlug), true, "keep the stopped review on lock contention")
      gate("hold")
      since = calls().length
      forks.refresh(true)
      forks.actOnReview("dismiss", reviewSlug)
      expect(label("dismiss", reviewSlug), "Dismissing…", "dismiss acknowledges the click before the helper answers")
      expect(label("retry", reviewSlug), "Retry", "dismiss does not show retry in progress")
      expect(forks.canManageReview(reviewSlug), false, "disable both actions while dismiss is running")
      forks.actOnReview("dismiss", reviewSlug)
    },
    function() {
      expect(forks.loading && calls().slice(since).includes("old status held"), true, "the old status is still held")
      expect(calls().slice(since).filter(function(line) { return line === "dismiss owner/pending" }).length, 1,
        "send only one dismissal")
      expect(forks.reviewActionNote, "owner/pending: Review dismissed.", "confirm dismissal before status refresh")
      expect(warnings(), ["owner/pending: sync PR has no checks"], "hide only the dismissed warning immediately")
      shownForks = []
      gate("release")
    },
    function() {
      expect(forks.loading, false, "the status refresh finished")
      expect(calls().slice(since).filter(function(line) { return line === "status --json" }).length, 2,
        "request a fresh status after the old one completes")
      expect(forks.login, "current", "apply the fresh status")
      expect(forks.reviewActionNote, "owner/pending: Review dismissed.", "refresh does not erase dismissal feedback")
      expect(shownForks.some(function(rows) {
        return Model.needsRows(rows).some(function(row) { return row.kind === "review" })
      }), false, "an old status response must not bring the dismissed warning back")
      expect(warnings(), ["owner/pending: sync PR has no checks"], "retain the unrelated warning after refresh")
      expect(forks.canManageReview(reviewSlug), false, "no actions once the stopped review is gone")
      since = calls().length
      forks.agent = {chosen: {preset: "pi"}}
      forks.review = {enabled: true, agent: {preset: "codex"}}
      expect([forks.listings.pi, forks.listings.codex], ["listing", "listing"], "model discovery starts on role data")
      expect(forks.agentSaveText(true), "", "discovering models is not a settings save")
    },
    function() {
      expect(calls().slice(since), ["models --json pi", "pi models answered", "models --json codex", "codex models answered"],
        "model discovery for distinct roles runs serially, without opening either tab")
      forks.apply('{"state":"ok","forks":[],"review":{"enabled":true,"agent":{"custom":"my-review","model":"old","effort":"low"},"model":"old","effort":"low","instructions":"user"}}', "")
      gate("hold-review")
      since = calls().length
      forks.setTuning(true, "--model", "sonnet")
      forks.setTuning(true, "--effort", "high")
      expect(forks.agentSaveText(true, "--model"), "Saving model…", "Review marks its model save")
      expect(forks.agentSaveText(true, "--effort"), "Saving effort…", "Review marks its effort save")
    },
    function() {
      expect(calls().slice(since), ["set-review --model sonnet", "set-review --effort high", "status --json"],
        "save the model and effort before the held status refresh")
      expect(forks.loading, true, "status has not answered yet")
      const role = Model.tuningOf(forks.agent, forks.review, true)
      expect([role.model, role.effort], ["sonnet", "high"], "show confirmed reviewer tuning before status answers")
      expect(forks.review.instructions, "user", "keep Reset visible for user instructions")
      since = calls().length
      // The controls only send Default when the displayed choice is not already Default.
      if (role.model) forks.setTuning(true, "--model", Model.DEFAULT)
      if (role.effort) forks.setTuning(true, "--effort", Model.DEFAULT)
      gate("release-review")
    },
    function() {
      expect(calls().slice(since), ["set-review --model default", "set-review --effort default", "status --json"],
        "selecting Default after confirmation sends both changes")
      const role = Model.tuningOf(forks.agent, forks.review, true)
      expect([role.model, role.effort], ["", ""], "show defaults after clearing reviewer tuning")
      forks.apply('{"state":"ok","forks":[{"slug":"owner/own","enabled":true,"needsYou":[],"localChecks":false}]}', "")
      forks.setForkSetting("owner/own", Model.forkSettingRows(null)[1], true)
      forks.setCheckCommand("owner/own", " make test ")
      forks.setCheckCommand("owner/own", "")
      expect(forks.forks[0].localChecks, true, "a fork's own switch flips at once")
      const asked = (forks.changing ? [forks.changeCommand] : []).concat(forks.changeQueue.map(function(c) { return c.command }))
      expect(asked.slice(-3).map(function(words) { return words.join(" ") }), ["set owner/own local-checks on",
        "set owner/own check-command make test", "set owner/own check-command none"], "a fork's own settings go to the engine by its slug")
    },
  ]
  property int step: 0
  property int since: 0
  readonly property string reviewSlug: "owner/pending"
  property var shown: []  // each value the settings took since it was emptied
  property var shownForks: []

  Connections {
    target: forks
    function onSettingsChanged() { shown.push(forks.settings) }
    function onForksChanged() { shownForks.push(forks.forks) }
  }
  property var failures: []

  function calls() {
    var request = new XMLHttpRequest()
    request.open("GET", "file://" + Quickshell.env("PANEL_TEST_CALLS"), false)
    request.send()
    return request.responseText.split("\n").filter(function(line) { return line !== "" })
  }
  function reset(suffix = "") {
    var request = new XMLHttpRequest()
    request.open("PUT", "file://" + Quickshell.env("PANEL_TEST_CALLS") + suffix, false)
    request.send("")
  }
  function gate(name) { reset("." + name) }
  function label(action, slug) {
    return typeof forks.reviewActionLabel === "function" ? forks.reviewActionLabel(action, slug)
      : action === "retry" ? "Retry" : "Dismiss"
  }
  function expectCopyNotes() {
    const fork = {slug: "owner/copies", enabled: true, behind: 134}
    const copies = [{path: "/home/me/current", state: "current"}, {path: "/home/me/updated", state: "updated", command: "ok"}]
    function note(extra) {
      return Model.localCopyNote(fork, "/home/me", {"owner/copies": {copies: copies.concat(extra)}})
    }
    expect(Model.statusText(fork, 0), "134 commits behind upstream", "explicitly label upstream lag")
    expect(note([]), {summary: "", rows: []}, "local copy successes stay hidden")
    expect(note([{path: "/home/me/dirty", state: "left-alone", reason: "uncommitted changes"},
      {path: "/home/me/plugin", kind: "plugin", state: "failed", reason: "fetch failed"},
      {path: "/home/me/build", state: "updated", command: "update command failed (exit 2)"}]), {
      summary: "Local updates: 3 copies need attention",
      rows: [{text: "~/dirty · clone · left alone: uncommitted changes"},
        {text: "~/plugin · Omarchy plugin · failed: fetch failed"},
        {text: "~/build · clone · updated · update command failed (exit 2)"}]
    }, "keep details only for local update exceptions")
  }

  function warnings() {
    return Model.needsRows(forks.forks).map(function(row) { return row.text })
  }
  function expect(got, wanted, what) {
    if (JSON.stringify(got) !== JSON.stringify(wanted))
      failures.push(what + ": got " + JSON.stringify(got) + ", wanted " + JSON.stringify(wanted))
  }

  Timer {
    interval: 2250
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

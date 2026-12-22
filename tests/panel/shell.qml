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
      expectChangelog()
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
      const needed = Object.assign({}, checked, {pr: {number: 1, head: checked.check.sha},
        needsYou: [{kind: "checks-failed", text: "sync PR #1 checks failed: local checks"}]})
      expect([Model.checkNeeded(needed), Model.needsLogs(needed), Model.checkNeeded(checked), Model.needsLogs(checked)],
        [true, {log: checked.check.log, checkLog: ""}, false, {log: "", checkLog: ""}],
        "the PR's failed check is on the needs line, its log as the line's Log")
      const tagCheck = Object.assign({}, needed, {pr: {number: 1, head: "a-older-pr-head"}})
      expect([Model.checkNeeded(tagCheck), Model.needsLogs(tagCheck)], [false, {log: "", checkLog: ""}],
        "a later check of another commit, as a tag's, keeps its own row and log")
      const stoppedToo = Object.assign({}, needed, {agent: {working: false, log: "/state/agents/me-app.log"}})
      expect([Model.checkNeeded(stoppedToo), Model.needsLogs(stoppedToo)], [true, {log: "/state/agents/me-app.log", checkLog: checked.check.log}],
        "with a stopped agent too the line has both logs, the check's as Check log")
      const timedOut = Object.assign({}, checked, {check: Object.assign({}, checked.check, {timedOut: true})})
      expect([Model.checkText(timedOut), Model.checkLog(timedOut)], ["local checks timed out on 0123456", checked.check.log],
        "a check that timed out says so and opens its log")
      const passed = Object.assign({}, checked, {check: Object.assign({}, checked.check, {state: "passed"})})
      const running = Object.assign({}, checked, {behind: 0, needsYou: [], check: Object.assign({}, checked.check, {state: "running"})})
      expect([Model.checkText(passed), Model.checkLog(passed), Model.checkText(running), Model.checkLog(running)], ["", "", "", ""],
        "a passed or running check has no row of its own")
      expect([Model.statusText(running), Model.statusText(passed)], ["Up to date · checking 0123456", ""],
        "a running check stays on the fork's status line without a run label")
      const behind = {enabled: true, behind: 64, needsYou: [], lastRun: {at: "2026-12-01T10:00:00Z"}}
      expect([Model.statusText(behind), Model.statusText({behind: 0})], ["64 commits behind upstream", "Up to date"],
        "known counts show the distance from upstream, not when maintenance ran")
      const unknown = {enabled: true, behind: null, needsYou: []}
      const unknownPr = Object.assign({}, unknown, {pr: {number: 7, checks: "unknown"}})
      expect([Model.statusText(unknown), Model.statusText(unknownPr)], ["", "#7 checks unknown"],
        "an unknown count is not zero and does not hide PR checks")
      expect(Model.prText({number: 7, checks: "missing"}), "#7 checks missing", "checks that didn't run are not none")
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
      expect(Model.settingsPlaceholder("vps", "this machine", "ok", false, 1, false, ""),
        "Switching machines…", "Forks settings show the machine change in flight")
      expect(Model.settingsPlaceholder("", "vps", "", true, 0, false, ""),
        "Reading your forks…", "Forks settings wait for the forks before the agents")
      expect(Model.settingsPlaceholder("", "vps", "ok", false, 0, false, ""),
        "Switch a fork on first.", "An empty runner is not loading")
      expect(Model.settingsPlaceholder("", "vps", "ok", false, 1, false, ""),
        "Checking agents on vps…", "The agents are read after the forks")
      expect(Model.settingsPlaceholder("", "vps", "ok", false, 1, true, ""), "", "Ready settings need no line")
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
      expect(forks.agentNoteForReview, false, "the agent's refusal shows by the agent's controls")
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
      expect(forks.agentNoteForReview, true, "the reviewer's save shows by the reviewer's controls")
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
      expect(Model.needsText(fork), "sync PR has no checks · review stopped", "a fork's row says all it needs you for on one line")
      const stuck = {slug: "owner/stuck", enabled: true, pr: {number: 4}, needsYou: [{kind: "agent-stuck", text: "upstream sync conflicts in a: the agent didn't resolve them"}]}
      expect([Model.needsText(stuck), Model.needsText(Object.assign({}, stuck, {enabled: false})), Model.needsText({enabled: true})],
        ["the agent stopped before resolving upstream's conflicts", "", ""], "an agent that stopped says so; a fork off or fine says nothing")
      const expired = {enabled: true, agent: {working: false}, needsYou: [{kind: "checks-failed", text: "sync PR #4 checks failed: ci"}]}
      expect([Model.agentNeeded(fork), Model.agentNeeded(Object.assign({}, stuck, {agent: {working: false}})), Model.agentNeeded(expired)],
        [true, true, false], "the needs say a stopped agent only by its own reason, not by any other")
      expect([Model.summary("ok", [fork, stuck, {slug: "owner/fine", enabled: true, needsYou: []}]), Model.summary("ok", [{enabled: false}])],
        ["3 of 3 forks switched on · 2 need you", "0 of 1 fork switched on"], "the hero counts the forks that need you")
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
      expect(warnings(), ["owner/pending: sync PR has no checks · review stopped"],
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
        return rows.some(function(fork) { return (fork.needsYou || []).some(function(need) { return need.kind === "review" }) })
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
    function() {
      const row = function(slug, enabled) { return {slug: slug, enabled: enabled} }
      expect(Model.split([row("a", false), row("b", true), row("c", false), row("d", true)]),
        {on: [row("b", true), row("d", true)], off: [row("a", false), row("c", false)]}, "split puts the rows on first and the rest in the fold, each in order")
      expect([Model.split([]), Model.split([row("a", true)])], [{on: [], off: []}, {on: [row("a", true)], off: []}], "split of nothing, and with no row off")
      const schedule = {weekdays: ["monday", "thursday"], hour: 3}
      const line = function(run, when, enabled) {
        return Model.upkeepLine({slug: "me/app", enabled: enabled !== false, merge: false, run: run}, schedule, when.getTime())
      }
      const friday = new Date(2026, 11, 4, 10, 0), mondayEarly = new Date(2026, 11, 7, 2, 0), mondayLate = new Date(2026, 11, 7, 4, 0)
      expect([line(null, friday), line(null, mondayEarly), line(null, mondayLate)],
        ["next run Monday 03:00", "next run Monday 03:00", "next run Thursday 03:00"], "a repo that never ran says when upkeep runs next")
      expect(line(null, friday, false), "", "a repo that is off says nothing")
      expect(Model.upkeepLine({slug: "me/app", enabled: true, run: null}, {weekdays: [], hour: 3}, friday.getTime()), "",
        "no line without a schedule to read")
      expect(["implementing", "reviewing", "checks", "fixing", "fixing-ci"].map(function(phase) {
        return line({phase: phase, folder: "src"}, friday)
      }), ["working on src · implementing", "working on src · reviewing", "working on src · waiting for checks", "working on src · fixing",
           "working on src · fixing CI"], "a loop at work says its folder and phase")
      expect(["checks", "fixing-ci"].map(function(phase) { return line({phase: phase, folder: "apps/web/public", pr: {number: 256}}, friday) }),
        ["PR #256 · waiting for checks", "PR #256 · fixing CI"], "a loop with a PR leads with it, not the folder")
      expect(["draft", "merged", "closed"].map(function(phase) { return line({phase: phase, folder: "src", pr: {number: 12}}, friday) }),
        ["PR #12 · draft", "PR #12 · merged", "PR #12 · closed"], "a PR says its number and where it stands")
      expect(line({phase: "nothing", folder: "src/ui"}, friday), "nothing worth changing in src/ui", "a pass that changed nothing")
      expect([line({phase: "needs-you", reason: "PR #7: the checks keep failing"}, friday), line({phase: "needs-you", reason: ""}, friday)],
        ["PR #7: the checks keep failing", "upkeep needs you"], "a repo that needs you says why")
      expect([Model.upkeepUrl({slug: "me/app", run: {pr: {number: 12}}}), Model.upkeepUrl({slug: "me/app", run: {pr: {number: "12/../x"}}}),
              Model.upkeepUrl({slug: "me/app", run: null})], ["https://github.com/me/app/pull/12", "https://github.com/me/app", "https://github.com/me/app"],
        "the PR's link is built from the slug and its number, else the repo's")
      expect([Model.upkeepRunNote(0, "upkeep me/app: started on src\n", ""), Model.upkeepRunNote(0, "upkeep: waiting for the agent\n", ""),
              Model.upkeepRunNote(0, "", ""), Model.upkeepRunNote(1, "", "upkeep: no such repo\n"), Model.upkeepRunNote(1, "", "")],
        ["", "upkeep: waiting for the agent", "", "upkeep: no such repo", "Could not start the run."],
        "a Run now that starts nothing says why")
      expect(["implementing", "reviewing", "fixing", "fixing-ci", "checks", "draft", "needs-you"].map(function(phase) {
        return Model.upkeepActive({enabled: true, run: {phase: phase}})
      }), [true, true, true, true, true, false, false], "a loop is live in the first five phases, where Run now waits")
      const repos = [{slug: "me/api", enabled: true, run: {phase: "needs-you", reason: "PR #7: the checks keep failing", pr: {number: 7}}},
                     {slug: "me/off", enabled: false, run: {phase: "needs-you", reason: "old"}},
                     {slug: "me/ok", enabled: true, run: {phase: "draft", pr: {number: 2}}}]
      expect(Model.needsYouCount(repos), 1, "only a repo that is on and needs you counts")
      const unread = {phase: "checks", folder: "src", pr: {number: 256}, reason: "PR #256: reading the required checks of main failed (exit 1)"}
      expect([Model.upkeepNeedsYou({enabled: true, run: unread}), Model.needsYouCount([{slug: "me/web", enabled: true, run: unread}]), line(unread, friday)],
        [true, 1, "PR #256: reading the required checks of main failed (exit 1)"], "a PR whose checks can't be read needs you, and says why")
      expect([Model.needsYouCount(undefined), Model.needsYouCount([])], [0, 0], "none before the first listing")
      expect([Model.upkeepSummary("ok", repos), Model.upkeepSummary("ok", []), Model.upkeepSummary("", [])],
        ["2 of 3 repos switched on · 1 needs you", "no repos on GitHub you can push to", "the repos you can push to on GitHub"],
        "the hero counts the repos on and those that need you")
      since = calls().length
      forks.showUpkeep()
    },
    function() {
      expect(calls().slice(since), ["upkeep status --json"], "the Upkeep tab lists the repos once when it is first shown")
      expect([forks.upkeep.state, forks.upkeepRepos.map(function(repo) { return repo.slug })], ["ok", ["me/app", "me/api", "me/site"]],
        "the listing is kept")
      expect(forks.badgeCount, 1, "an upkeep repo that needs you is in the badge")
      expect(forks.canManageReview("me/api", true), true, "a stopped upkeep run has retry and dismiss actions")
      expect(forks.canManageReview("me/app", true), false, "a repo without a stopped run has no actions")
      since = calls().length
      forks.actOnReview("retry", "me/api", true)
      expect(forks.reviewActionLabel("retry", "me/api", true), "Retrying…", "acknowledge the upkeep retry")
      expect(forks.canManageReview("me/api", true), false, "disable both actions until the retry answers")
      forks.actOnReview("dismiss", "me/api", true)
    },
    function() {
      expect(calls().slice(since).filter(function(line) { return line.endsWith(" me/api") }), ["upkeep retry me/api"],
        "retry targets upkeep and sends only one command")
      expect([forks.upkeepFailed, forks.upkeepNote], [true, "the upkeep run is busy"], "a retry failure says why")
      since = calls().length
      forks.actOnReview("dismiss", "me/api", true)
    },
    function() {
      expect(calls().slice(since).filter(function(line) { return line.endsWith(" me/api") }), ["upkeep dismiss me/api"],
        "dismiss targets upkeep")
      expect([forks.badgeCount, forks.canManageReview("me/api", true), forks.upkeepFailed], [0, false, false],
        "dismissal refreshes the upkeep row and clears its badge")
      since = calls().length
      forks.setUpkeep("me/app", true)
      forks.setUpkeepMerge("me/app", true)
      expect([forks.upkeepRepos[0].enabled, forks.upkeepRepos[0].merge], [true, true], "both flip at once")
    },
    function() {
      const asked = calls().slice(since)
      expect(asked.slice(0, 2), ["upkeep on me/app", "upkeep merge me/app on"], "the switch then the merge go in click order")
      expect(asked.slice(2).sort(), ["status --json", "upkeep status --json"], "both listings are read after them")
      expect([forks.upkeepFailed, forks.upkeepNote], [false, ""], "no failure")
      expect([forks.upkeepRepos[0].enabled, forks.upkeepRepos[0].merge], [true, true], "the engine's listing agrees")
      expect(Model.upkeepLine(forks.upkeepRepos[0], forks.upkeep.schedule, new Date(2026, 11, 4, 10, 0).getTime()), "next run Monday 03:00",
        "the repo just switched on says when it runs")
      expect(forks.canRunUpkeep("me/app"), true, "Run now is open for a repo on whose agent is not running")
      forks.applyUpkeep('{"state":"ok","repos":[{"slug":"me/app","enabled":true,"merge":true,"run":{"phase":"fixing","folder":"src"}}]}', "")
      expect(forks.canRunUpkeep("me/app"), false, "Run now waits while the repo's agent runs")
      forks.applyUpkeep('{"state":"ok","repos":[{"slug":"me/app","enabled":true,"merge":true,"run":{"phase":"checks","folder":"src"}}]}', "")
      expect(forks.canRunUpkeep("me/app"), false, "Run now waits while the PR waits for its checks, the loop is live")
      forks.applyUpkeep(String(JSON.stringify({state: "ok", repos: [{slug: "me/app", enabled: true, merge: true, run: null}]})), "")
      since = calls().length
      forks.runUpkeep("me/app")
      forks.runUpkeep("me/app")  // not twice
    },
    function() {
      expect(calls().slice(since).filter(function(line) { return line.startsWith("upkeep run") }), ["upkeep run --repo me/app --now"],
        "Run now starts the repo's run once")
      expect([forks.upkeepFailed, forks.upkeepNote], [true, "upkeep: waiting for the agent"], "a Run now that starts nothing says why")
      since = calls().length
      forks.setUpkeep("me/app", false)
      expect(forks.upkeepRepos[0].enabled, false, "switching off flips at once")
    },
    function() {
      expect(calls().slice(since)[0], "upkeep off me/app", "the switch queue sends the off too")
      expect(forks.error, "", "an upkeep switch's answer is not read as a fork listing")
    },
    function() {  // the upkeep settings: day chips, the hour, the agent; each apart from the forks'
      expect([Model.toggledWeekdays(["monday", "thursday"], "saturday"), Model.toggledWeekdays(["thursday", "saturday"], "monday"),
              Model.toggledWeekdays(["monday", "thursday"], "monday"), Model.toggledWeekdays(["monday"], "monday"), Model.toggledWeekdays(["monday"], "sunday")],
        [["monday", "thursday", "saturday"], ["monday", "thursday", "saturday"], ["thursday"], ["monday"], ["monday", "sunday"]],
        "a chip adds or clears its day in week order, and the last one chosen stays")
      forkSchedule = JSON.stringify(forks.syncSchedule)
      forkAgent = JSON.stringify([forks.agent, forks.review])
      since = calls().length
      forks.loadUpkeep()
    },
    function() {
      expect(forks.upkeepSchedule, {weekdays: ["monday", "thursday"], hour: 3}, "upkeep runs Monday and Thursday at 03:00 unless told otherwise")
      expect(forks.upkeepAgent.chosen, {preset: "claude"}, "upkeep's agent is the one `upkeep status` says")
      since = calls().length
      forks.setUpkeepWeekdays(Model.toggledWeekdays(forks.upkeepSchedule.weekdays, "saturday"))
      expect(forks.upkeepSchedule.weekdays, ["monday", "thursday", "saturday"], "a chip flips at once")
      forks.setUpkeepWeekdays([])  // never saved
      forks.setUpkeepWeekdays(forks.upkeepSchedule.weekdays)  // nothing changed
      forks.setUpkeepHour(4)
      expect(forks.upkeepSchedule.hour, 4, "the hour flips at once")
      forks.note("upkeep-schedule", {failed: false, note: "Saved", upkeepSchedule: {weekdays: ["monday", "thursday", "saturday"], hour: 3}})
      expect(forks.upkeepSchedule.hour, 4, "an answer to the days does not flip back the hour still to save")
    },
    function() {
      expect(upkeepCalls(), ["upkeep schedule --weekdays monday,thursday,saturday", "upkeep schedule --hour 4"],
        "the days then the hour go in click order, and the last day alone is not saved")
      expect([forks.upkeepScheduleFailed, forks.upkeepScheduleNote], [true, "upkeep at hour 4 is not possible; choose 0 to 23"],
        "a refused save shows the engine's reason")
      expect(forks.upkeepSchedule, {weekdays: ["monday", "thursday", "saturday"], hour: 3}, "a refused hour is read back, the saved days stay")
      expect(JSON.stringify(forks.syncSchedule), forkSchedule, "the fork schedule is unchanged")
      var listed = forks.upkeep
      forks.applyUpkeep(JSON.stringify({state: "error", login: "", message: "config unreadable", repos: []}), "")
      expect([forks.upkeepSettingsReady, forks.upkeepError], [false, "config unreadable"], "an error answer has no settings to show")
      forks.applyUpkeep(JSON.stringify(Object.assign({}, listed)), "")
      expect(forks.upkeepSettingsReady, true, "a listing with a schedule and an agent has settings to show")
      forks.applyUpkeep("", "vps: can't reach the runner")
      expect([forks.upkeepSettingsReady, forks.upkeepError], [false, "vps: can't reach the runner"], "a failed refresh shows its error, not the settings it read before")
      forks.applyUpkeep(JSON.stringify(Object.assign({}, listed)), "")
      expect(forks.upkeepSettingsReady, true, "the next good answer shows the settings again")
      var stale = JSON.stringify(Object.assign({}, listed, {schedule: {weekdays: ["monday", "thursday"], hour: 3}}))
      forks.changeQueue = [{target: "upkeep-schedule", command: ["upkeep", "schedule", "--weekdays", "monday,thursday,saturday"]}]
      forks.applyUpkeep(stale, "")
      expect(forks.upkeepSchedule.weekdays, ["monday", "thursday", "saturday"], "a status read before a queued day change does not flip it back")
      forks.changeQueue = []
      forks.changing = true
      forks.changeTarget = "upkeep-schedule"
      forks.changeCommand = ["upkeep", "schedule", "--hour", "5"]
      forks.applyUpkeep(stale, "")
      expect(forks.upkeepSchedule.hour, 5, "nor one read before a change that is saving")
      forks.changing = false
      forks.changeTarget = ""
      forks.changeCommand = []
      forks.applyUpkeep(JSON.stringify(Object.assign({}, listed)), "")
      var github = Object.assign({}, listed, {state: "no-login", message: "gh is not logged in"})
      forks.applyUpkeep(JSON.stringify(github), "")
      expect([forks.upkeepSettingsReady, forks.upkeepError], [true, "gh is not logged in"], "a listing error still shows the local settings")
      forks.applyUpkeep(JSON.stringify(Object.assign({}, listed)), "")
      forks.upkeepAskedAt = forks.upkeepEdits  // a status read now...
      forks.upkeepEdits += 1  // ...and a save answered since, as a day added and saved
      forks.applyUpkeep(stale, "")
      expect(forks.upkeepSchedule.weekdays, ["monday", "thursday", "saturday"], "a status read before a finished save does not undo it")
      forks.upkeepAskedAt = forks.upkeepEdits
      forks.applyUpkeep(JSON.stringify(Object.assign({}, listed)), "")
      since = calls().length
      forks.showUpkeepSettings()
      expect(forks.upkeepReview, {agent: null, model: null, effort: null, instructions: "shipped"},
        "upkeep reviews with its agent unless told otherwise")
      forks.setAgent("codex", true)
      forks.setCustomAgent("my-upkeep", true)
      expect(forks.agentSaveText(false, "", true), "Saving agent…", "the agent row says it is saving")
      expect(forks.agentSaveText(false, ""), "", "the forks' agent row does not")
      forks.setTuning(false, "--model", "sonnet", true)
      forks.setTuning(false, "--model", "too-long", true)
      expect(forks.agentSaveText(false, "--model", true), "Saving model…", "a model field says it is saving")
    },
    function() {
      expect(upkeepCalls(), ["upkeep agent codex", "upkeep agent --custom my-upkeep", "upkeep agent --model sonnet", "upkeep agent --model too-long"],
        "the agent, the custom command and the model are saved through `upkeep agent`, in click order")
      expect([forks.upkeepAgentFailed, forks.upkeepAgentNote], [true, "model name is longer than 200 characters"],
        "a refused model shows the engine's reason")
      expect(forks.upkeepAgentNoteForReview, false, "upkeep's agent refusal shows by its agent's controls")
      expect(forks.upkeepAgent.chosen, {custom: "my-upkeep", model: "sonnet"}, "the upkeep agent keeps what was saved")
      expect(forks.agentSaveText(false, "", true), "", "nothing is saving any more")
      expect(forks.listings["codex"] !== undefined, true, "the models of the harness upkeep was switched to are listed")
      expect(JSON.stringify([forks.agent, forks.review]), forkAgent, "the fork agent and the reviewer stay as they were")
      expect(calls().slice(since).filter(function(line) { return line.startsWith("set-agent") || line.startsWith("set-review") || line.startsWith("set-schedule") }), [],
        "no fork setting is asked for")
      since = calls().length
      forks.upkeepAgentNote = ""
      forks.upkeepAgentFailed = false
      forks.setReviewer("codex", true)
      expect(forks.agentSaveText(true, "", true), "Saving reviewer…", "the reviewer row says it is saving")
      expect(forks.agentSaveText(false, "", true), "", "the agent row does not")
      forks.setTuning(true, "--model", "sonnet", true)
      forks.setTuning(true, "--model", "too-long", true)
      expect(forks.agentSaveText(true, "--model", true), "Saving model…", "the reviewer's model field says it is saving")
      forks.instructions("edit", true, true)
    },
    function() {
      expect(upkeepCalls(), ["upkeep review --agent codex", "upkeep review --model sonnet", "upkeep review --model too-long"],
        "the reviewer and its model are saved through `upkeep review`, in click order")
      expect([forks.upkeepAgentFailed, forks.upkeepAgentNote], [true, "model name is longer than 200 characters"],
        "a refused reviewer model shows the engine's reason")
      expect(forks.upkeepAgentNoteForReview, true, "upkeep's reviewer refusal shows by its reviewer's controls")
      expect(forks.upkeepReview.agent, {preset: "codex", model: "sonnet"}, "upkeep's reviewer keeps what was saved")
      expect(Model.tuningOf(forks.upkeepAgent, forks.upkeepReview, true).model, "sonnet", "its model is the reviewer's own")
      expect(calls().slice(since).filter(function(line) { return line.startsWith("instructions") }), ["instructions edit --upkeep-review"],
        "its instructions are upkeep's reviewer's")
      expect(JSON.stringify([forks.agent, forks.review]), forkAgent, "the fork agent and the reviewer stay as they were")
      since = calls().length
      forks.instructions("edit", false, true)
    },
    function() {
      expect(calls().slice(since).filter(function(line) { return line.startsWith("instructions") }), ["instructions edit --upkeep"],
        "the upkeep agent's Edit instructions opens upkeep's, not the forks'")
    },
  ]
  property int step: 0
  property int since: 0
  property string forkSchedule: ""
  property string forkAgent: ""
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
  function upkeepCalls() {  // what the upkeep settings asked since `since`
    return calls().slice(since).filter(function(line) { return line.startsWith("upkeep schedule") || line.startsWith("upkeep agent")
      || line.startsWith("upkeep review") })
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
  function expectChangelog() {
    const at = Date.parse("2026-12-01T10:00:00Z")
    const titles = {pr: 7, url: "https://github.com/o/f/pull/7", mergedAt: "2026-12-01T10:00:00Z", lines: [], titles: ["fix: a", "feat: b"], more: 3}
    expect(Model.changelogLines(titles), ["fix: a", "feat: b", "3 more commits"], "without a summary, upstream's titles")
    expect(Model.changelogMeta(titles, at + 7200000), "Merged 2 h ago in PR #7 · upstream's commits", "when and which PR")
    const summed = {pr: 7, url: "", mergedAt: "", lines: ["Upstream sped up startup."], titles: [], more: 0}
    expect([Model.changelogLines(summed), Model.changelogMeta(summed, at)], [["Upstream sped up startup."], "Merged in PR #7"], "a summary")
    expect([Model.changelogLines(null), Model.changelogMeta(null, at)], [["No sync from upstream has merged yet."], ""], "none yet")
  }
  function expectCopyNotes() {
    const fork = {slug: "owner/copies", enabled: true, behind: 134}
    const copies = [{path: "/home/me/current", state: "current"}, {path: "/home/me/updated", state: "updated", command: "ok"}]
    function note(extra) {
      return Model.localCopyNote(fork, "/home/me", {"owner/copies": {copies: copies.concat(extra)}})
    }
    expect(Model.statusText(fork), "134 commits behind upstream", "explicitly label upstream lag")
    expect(note([]), {summary: "", rows: []}, "local copy successes stay hidden")
    expect(note([{path: "/home/me/dirty", state: "left-alone", reason: "uncommitted changes"},
      {path: "/home/me/plugin", kind: "plugin", state: "failed", reason: "fetch failed"},
      {path: "/home/me/build", state: "updated", command: "update command failed (exit 2)"}]), {
      summary: "Local updates: 3 copies need attention",
      rows: [{text: "~/dirty · clone · left alone: uncommitted changes"},
        {text: "~/plugin · Omarchy plugin · failed: fetch failed"},
        {text: "~/build · clone · updated · update command failed (exit 2)"}]
    }, "keep details for local update exceptions")
    const moved = {path: "/home/me/plugin", kind: "plugin", state: "updated", switchedFrom: "upstream/plugin"}
    const row = {text: "~/plugin · Omarchy plugin · updated · switched from upstream/plugin"}
    expect(note([moved]), {summary: "Local updates: 1 copy switched to the fork", rows: [row]}, "show local switches")
    expect(Model.copyRows([moved], "/home/me"), [row], "show switches in other machine details")
  }

  function warnings() {
    return forks.forks.filter(function(fork) { return Model.needsText(fork) !== "" })
      .map(function(fork) { return fork.slug + ": " + Model.needsText(fork) })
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

import QtQuick
import Quickshell
import Quickshell.Io
import "Model.js" as Model

// Exercise the panel beside Omarchy's shell modules. The panel is never opened, so no window maps.
// This prints "settings: ok" or what went wrong.
ShellRoot {
  Panel { id: panel }

  property var failures: []

  // Every object under the panel, the card's back and the Service among them, none of them reachable by id from here.
  function objects() {
    var found = []
    function walk(object) {
      if (!object || found.indexOf(object) >= 0) return
      found.push(object)
      var lists = [object.data, object.children]
      lists.forEach(function(list) { for (var i = 0; list && i < list.length; i++) walk(list[i]) })
    }
    walk(panel)
    return found
  }

  // The tops on screen of the shown texts saying this, after the card's columns are laid out as they would be once shown.
  function tops(text) {
    var found = objects()
    found.filter(function(object) { return typeof object.forceLayout === "function" }).reverse()
      .forEach(function(column) { column.forceLayout() })
    return found.filter(function(object) { return object.text === text && object.visible })
      .map(function(item) { return Math.round(item.mapToItem(null, 0, 0).y) })
  }

  readonly property var card: objects().find(object => object.front?.contentItem && object.back?.contentItem)
  function onSide(item, side) {
    for (let parent = item; parent; parent = parent.parent)
      if (parent === side) return true
    return false
  }

  function expectGeometry() {
    const status = forks.status, error = forks.error, review = forks.reviewActionNote
    forks.status = "ok"
    forks.error = forks.reviewActionNote = ""
    function point(text, side, listStart = false) {
      tops(text)  // settle positioners first
      let item = objects().find(object => object.visible && object.text === text && onSide(object, side))
      if (!item || !side) return null
      if (listStart) {
        // Titles can be centered next to a toggle. Compare the enclosing list/first row instead.
        while (item.parent && item.parent.parent !== side.contentItem) item = item.parent
      }
      const p = item.mapToItem(side.contentItem, 0, 0)
      return [Math.round(p.x), Math.round(p.y)]
    }
    function same(label, measurements) {
      if (measurements.some(value => !value || JSON.stringify(value) !== JSON.stringify(measurements[0])))
        failures.push(label + " geometry differs: " + JSON.stringify(measurements))
    }
    const tabs = ["forks", "upkeep", "unsaved"]
    const front = tabs.map((tab, index) => {
      view.showFront(tab)
      const first = point(["app", "project", "away"][index], card?.front, true)
      const caption = index === 2 ? "Refresh Unsaved"
        : Model.runnerText(forks.runnerName, forks.unreachable, forks.unreachableSince, !forks.remote)
      return [point("Omaintain", card?.front), point("Forks", card?.front), first, point(caption, card?.front)]
    })
    same("front title", front.map(entry => entry[0]))
    same("front tabs", front.map(entry => entry[1]))
    same("front list start", front.map(entry => entry[2]))
    same("front caption action", front.map(entry => entry[3]))
    view.show()
    const settings = tabs.map((tab, index) => {
      view.showTab(tab)
      return [point("Settings", card?.back), point("Forks", card?.back),
        point(index === 2 ? "Ask" : "Schedule", card?.back)]
    })
    same("settings title", settings.map(entry => entry[0]))
    same("settings tabs", settings.map(entry => entry[1]))
    same("settings first section", settings.map(entry => entry[2]))
    view.flipped = false
    forks.status = status
    forks.error = error
    forks.reviewActionNote = review
  }

  // A refused save of the agent or the reviewer, on a tab, shows by that role's controls: under its header, above the next.
  function expectNote(tab, forReview) {
    const note = forReview ? "the reviewer's refusal" : "the agent's refusal"
    forks.roleNote(tab === "upkeep", note, true, forReview)
    const at = tops(note), agent = tops("Agent")[0], reviewer = tops("Reviewer")[0]
    const placed = at.length === 1 && (forReview ? at[0] > reviewer : at[0] > agent && at[0] < reviewer)
    if (!placed)
      failures.push(tab + ": " + note + " at " + JSON.stringify(at) + ", the Agent header at " + agent + ", the Reviewer's at "
        + reviewer)
  }

  // A fork's page shows what its last sync brought in and its PR (the button and its label), and none of the settings;
  // the gear's show() leaves it.
  function expectForkPage() {
    forks.savedForks = [{slug: "owner/app", enabled: true, changelog: {pr: 7, url: "https://github.com/owner/app/pull/7",
      mergedAt: "2026-12-01T10:00:00Z", lines: ["Upstream sped up startup."], titles: [], more: 0}}]
    view.showRepo("owner/app", false)
    const shown = [tops("• Upstream sped up startup.").length, tops("Sync PR #7").length, tops("Agent").length]
    view.show()
    const back = [tops("• Upstream sped up startup.").length, tops("Agent").length]
    if (JSON.stringify([shown, back]) !== JSON.stringify([[1, 2, 0], [0, 1]]))
      failures.push("fork page: [line, PR, Agent] shown " + JSON.stringify(shown) + ", [line, Agent] after show() " + JSON.stringify(back))
  }

  function expectUpkeepPage() {
    const repo = {slug: "owner/project", enabled: true, changelog: null}
    forks.upkeep = Object.assign({}, forks.upkeep, {repos: [repo]})
    view.flipped = false
    view.showFront("upkeep")
    const row = objects().find(function(object) { return object.text === "project" })
    function tap(item) {
      for (var i = 0; item && i < item.data.length; i++) {
        if (typeof item.data[i].tapped === "function") {
          item.data[i].tapped(null, Qt.LeftButton)
          return true
        }
      }
      return false
    }
    const chevron = objects().find(function(object) { return object.text === "󰅀" && row && object.parent === row.parent.parent })
    if (!tap(chevron) || view.flipped || panel.expandedSlug !== repo.slug || tops("Run now").length === 0)
      failures.push("upkeep chevron did not open the controls")
    if (!row || !tap(row.parent) || !view.flipped || tops("No upkeep PR has merged yet.").length !== 1)
      failures.push("upkeep name did not open the empty changelog")
    repo.changelog = {pr: 8, url: "https://github.com/owner/project/pull/8",
      mergedAt: "2026-12-01T10:00:00Z", lines: ["Removed a duplicate parser."]}
    forks.upkeep = Object.assign({}, forks.upkeep, {repos: [repo]})
    const shown = [tops("• Removed a duplicate parser.").length, tops("Upkeep PR #8").length, tops("Agent").length]
    view.show()
    const back = [tops("• Removed a duplicate parser.").length, tops("Agent").length]
    if (JSON.stringify([shown, back]) !== JSON.stringify([[1, 2, 0], [0, 1]]))
      failures.push("upkeep page: [line, PR, Agent] shown " + JSON.stringify(shown) + ", [line, Agent] after show() " + JSON.stringify(back))
  }

  function finish() {
    console.log(failures.length === 0 ? "settings: ok" : "settings: " + failures.join("; "))
    Qt.quit()
  }

  FileView { id: calls; path: Quickshell.env("PANEL_TEST_CALLS"); blockAllReads: true }
  Component { id: preferenceFactory; UnsavedService {} }
  Item { id: recreationHost }

  Timer {
    id: unsavedCheck
    interval: 200
    repeat: true
    property int ticks: 0
    property int phase: 0
    property string maintenanceSettings: ""
    property var savedForkList
    property var compactReport
    property UnsavedService recreated: null
    readonly property var scan: objects().find(object => object instanceof UnsavedService)
    readonly property string oid: "1111111111111111111111111111111111111111"
    readonly property string longName: "project".repeat(30)
    readonly property string longPath: "/work/" + longName + "/<extra>"
    function discardPlan() { return controls().find(object => typeof object.handleDiscardKey === "function") }
    function confirmCount() {
      calls.reload()
      return (calls.text().match(/^unsaved discard confirm /gm) || []).length
    }
    function controls() {
      return objects().filter(object => {
        if (!object.visible) return false
        for (let parent = object.parent; parent; parent = parent.parent)
          if (parent instanceof UnsavedWork) return true
        return false
      })
    }
    function changes() { return JSON.stringify([forks.agent, forks.review, forks.upkeepAgent, forks.upkeepReview, forks.listings]) }
    function button(label) { return controls().find(object => object.text === label && typeof object.clicked === "function") }
    function action(label, index) {
      return controls().filter(object => object.text === label && typeof object.clicked === "function")[index]
    }
    function tooltip(label) { return objects().find(object => object.visible && object.tooltipText === label) }
    function keys() { return objects().find(object => typeof object.moveRequested === "function") }
    function inViewport(text) {
      tops(text)
      const item = controls().find(object => object.text === text)
      if (!item) return false
      const y = item.mapToItem(card.front, 0, 0).y
      return y >= -1 && y + item.height <= card.front.height + 1
    }
    function openLastDisclosure() {
      tops("cached-worktree")
      const buttons = controls().filter(object => object.iconText === "󰅀" && object.focusable)
      const last = buttons[buttons.length - 1]
      card.front.contentY = 0
      keys().forceActiveFocus()
      keys().moveRequested(0, -1)
      if (!last?.focus || card.front.contentY <= 0) {
        failures.push("unsaved: Up did not focus and scroll to the last disclosure")
        return
      }
      last.clicked()
      // The fixture never maps. Measure the Loader, then reflow the text at its assigned width.
      const items = objects().reverse()
      for (let pass = 0; pass < 2; pass++) {
        items.forEach(object => {
          object.ensurePolished?.()
          object.forceLayout?.()
        })
      }
    }
    function picker(value) {
      const side = view.flipped ? card.back : card.front
      return objects().find(object => object.visible && onSide(object, side) && typeof object.changed === "function"
        && Array.isArray(object.options) && object.options.some(option => (option.value ?? option) === value))
    }
    function expectDetails() {
      const description = "A dirty worktree"
      if (tops(longPath).length || tops(description).length || tops("1 uncommitted file on topic").length)
        failures.push("unsaved: full paths and details should be hidden by default")
      const chevrons = controls().filter(object => object.iconText === "󰅀" && object.focusable)
      const keyCatcher = keys()
      if (chevrons.length !== 5 || !keyCatcher) {
        failures.push("unsaved: each row needs a focusable disclosure")
        return
      }
      keyCatcher.moveRequested(0, 1)
      if (!chevrons[0].focus) failures.push("unsaved: Down did not focus the first disclosure")
      keyCatcher.moveRequested(0, 1)
      keyCatcher.moveRequested(0, 1)
      if (!chevrons[2].focus) failures.push("unsaved: Down did not move between machine groups")
      chevrons[2].clicked()
      const path = controls().find(object => object.text === longPath)
      if (tops(description).length !== 1 || !path || !path.readOnly || !path.selectByMouse
          || path.textFormat !== TextEdit.PlainText || path.contentHeight <= path.font.pixelSize * 2)
        failures.push("unsaved: disclosure did not reveal the full description and wrapped, selectable plain path")
      chevrons[2].clicked()
      if (tops(longPath).length || tops(description).length) failures.push("unsaved: disclosure did not close")
    }
    onTriggered: {
      const error = "Could not refresh Unsaved."
      const work = "<b>" + longName + "</b>"
      if (++ticks > 38) {
        failures.push("unsaved: tab did not load or refresh, phase " + phase)
        finish()
      } else if (phase === 0 && tops(work).length === 1) {
        const refresh = tooltip("Refresh Unsaved")
        const repo = controls().find(object => object.text === work)
        const count = controls().find(object => object.text === "1 file")
        const ask = button("Ask")
        function middle(item) { return item.mapToItem(null, 0, item.height / 2).y }
        if (!repo || repo.textFormat !== Text.PlainText || repo.lineCount !== 1 || !repo.truncated
            || !count || !ask || Math.abs(middle(repo) - middle(count)) > 1 || Math.abs(middle(repo) - middle(ask)) > 1)
          failures.push("unsaved: repo, count and action should stay on one line, with the long repo elided")
        const fold = controls().find(object => object.label === "Off 1" && typeof object.toggled === "function")
        if (!fold || fold.opened || tops("<b>asleep</b>").length) failures.push("unsaved: offline peers should start folded")
        fold?.toggled()
        if (!refresh || ["<b>asleep</b>", "desk", "last-clean", "last-dirty", "legacy", "cached-branch", "cached-worktree",
            "other", "5 UNSAVED ITEMS", "Scan failed", "Tailnet status unavailable"].some(text => tops(text).length !== 1)
            || ["broken", "phone", "idle"].some(text => tops(text).length)
            || ["Offline", "Scan failed"].some(state => !controls().some(object => String(object.text).startsWith(state + " · Last good: "))))
          failures.push("unsaved: missing known/local status or cached work, or showing unscanned and clean peers")
        fold?.toggled()
        if (tops("<b>asleep</b>").length) failures.push("unsaved: offline peers did not fold again")
        expectDetails()
        if (tops("fork listing failed").length || tops("fork review note").length || tops("Sign in to GitHub").length
            || tops("Runs here").length)
          failures.push("unsaved: fork status or controls leaked into the tab")
        maintenanceSettings = changes()
        expectGeometry()
        const gear = tooltip("Settings")
        if (!gear || !gear.enabled) {
          failures.push("unsaved: needs the standard settings gear")
          phase = 1
          return
        }
        gear.clicked()
        if (!view.flipped || view.tab !== "unsaved" || !objects().some(object => object.visible
            && object.text === "Ask" && onSide(object, card.back)))
          failures.push("unsaved: settings gear did not open the Unsaved Work settings")
        // The unmapped Flipable has no render loop to enable the rotated face.
        card.back.enabled = true
        phase = 15
      } else if (phase === 1) {
        compactReport = scan.report
        const items = Array.from({length: 12}, (_, index) => ({repo: "cached-" + index, kind: "worktree"}))
        scan.report = Object.assign({}, compactReport, {machines: compactReport.machines.concat({name: "scroll", status: "offline", items})})
        controls().find(object => object.label === "Off 2" && typeof object.toggled === "function")?.toggled()
        tops("cached-11")
        const ask = button("Ask")
        if (!ask || !ask.enabled || card.front.contentHeight < 160) {
          failures.push("unsaved: no Ask action or insufficient rows to scroll"); finish(); return
        }
        card.front.contentY = 160
        if (card.front.contentY < 100) failures.push("ask: fixture did not scroll away from the error area")
        ask.clicked()
        phase = 2
      } else if (phase === 2) {
        if (picker("codex") || button("Open terminal")) {
          failures.push("ask: picker or second launch button leaked into the front list"); finish(); return
        }
        if (tops("<b>terminal unavailable</b>").length !== 1) return
        const issue = controls().find(object => object.text === "<b>terminal unavailable</b>")
        if (issue.textFormat !== Text.PlainText) failures.push("ask: did not show launch failure as plain text")
        if (Math.abs(card.front.contentY) > 1) failures.push("ask: launch error stayed above the viewport")
        scan.report = compactReport
        button("Ask").clicked()
        phase = 3
      } else if (phase === 3 && action("Ask", 2)?.enabled) {
        action("Ask", 2).clicked()
        phase = 4
      } else if (phase === 4 && button("Ask")?.enabled) {
        calls.reload()
        const commands = calls.text()
        const routes = commands.split("\n").filter(line => line.startsWith("unsaved ask "))
        if (routes.length !== 3 || !routes[0].includes("--machine=away --path=/work/project") || routes[0] !== routes[1]
            || !routes[2].includes("--machine=other --path=" + longPath + " --kind=worktree --detail=A dirty worktree")
            || /--(preset|model|effort)=/.test(routes.join(" "))
            || (commands.match(/^ask launched$/gm) || []).length !== 2)
          failures.push("ask: not one click per launch on the exact item hostname: " + JSON.stringify(routes))
        if (changes() !== maintenanceSettings || /^(set-agent|set-review|upkeep (agent|review)) /m.test(commands))
          failures.push("ask: changed Forks or Upkeep settings")
        if (tops(error).length || tops(work).length !== 1 || (commands.match(/^unsaved fetch$/gm) || []).length !== 1)
          failures.push("unsaved: revisiting the tab should not rescan or lose its report")
        action("Ask", 2).clicked()
        savedForkList = forks.savedForks
        forks.status = "ok"
        forks.savedForks = Array.from({length: 20}, (_, index) => ({slug: "owner/scroll-" + index, enabled: true}))
        view.showFront("forks")
        tops("scroll-0")
        card.front.contentY = 240
        if (Math.abs(card.front.contentY - 240) > 1) failures.push("ask: fixture did not scroll Forks")
        phase = 22
      } else if (phase === 22 && objects().some(object => object instanceof UnsavedService
          && object.askError === "Harness unavailable on other")) {
        if (Math.abs(card.front.contentY - 240) > 1)
          failures.push("ask: late launch failure reset Forks scroll to " + card.front.contentY)
        forks.savedForks = savedForkList
        forks.status = "logged-out"
        view.showFront("unsaved")
        if (tops("Harness unavailable on other").length !== 1 || Math.abs(card.front.contentY) > 1)
          failures.push("ask: returning to Unsaved Work did not reveal the late error")
        const discard = button("Discard")
        if (!discard || !discard.enabled || controls().filter(object => object.text === "Discard"
            && typeof object.clicked === "function").length !== 1) {
          failures.push("discard: expected one button, for the unpushed branch only"); finish(); return
        }
        discard.clicked()
        phase = 6
      } else if (phase === 6 && tops("Update Orchestrator on the item machine for guarded discard v2.").length === 1) {
        if (button("Discard branch") || confirmCount()) failures.push("discard: old helper allowed confirmation")
        button("Discard").clicked()
        phase = 28
      } else if (phase === 28 && !scan.discardAction) {
        if (button("Discard branch") || !scan.discardError || confirmCount()) {
          failures.push("discard: incomplete plan enabled confirmation"); finish(); return
        }
        button("Discard").clicked()
        phase = 7
      } else if (phase === 7 && button("Discard branch")) {
        const preview = controls().find(object => object.text === "Repository: /work/<branch>")
        const destination = "Switch this checkout to refs/heads/trunk before discarding."
        const fields = ["Machine: away", "Repository: /work/<branch>", "Branch: refs/heads/topic", "Commit: " + oid, destination]
        const actionY = button("Discard branch").mapToItem(null, 0, 0).y
        if (!preview || preview.textFormat !== Text.PlainText || fields.some(text => tops(text).length !== 1
            || tops(text)[0] >= actionY)) failures.push("discard: exact plan was not visible before the confirm action")
        if (!button("Cancel").selected) failures.push("discard: confirmation did not default to Cancel")
        discardPlan().handleDiscardKey({key: Qt.Key_Return, isAutoRepeat: true})
        if (!button("Discard branch") || confirmCount()) failures.push("discard: held Enter applied the preview")
        discardPlan().handleDiscardKey({key: Qt.Key_Return})
        if (button("Discard branch") || confirmCount()) failures.push("discard: Cancel did not clear the preview without applying")
        button("Discard").clicked()
        phase = 8
      } else if (phase === 8 && button("Discard branch")) {
        const confirm = button("Discard branch")
        confirm.clicked()
        confirm.clicked()
        phase = 9
      } else if (phase === 9 && tops("<b>branch tip changed</b>").length === 1) {
        if (controls().find(object => object.text === "<b>branch tip changed</b>").textFormat !== Text.PlainText
            || confirmCount() !== 1) failures.push("discard: refusal not plain text or approval applied twice")
        tooltip("Refresh Unsaved").clicked()
        phase = 10
      } else if (phase === 10 && button("Discard") && button("Discard").enabled) {
        if (tops("<b>branch tip changed</b>").length !== 1) failures.push("discard: refresh lost the refusal")
        button("Discard").clicked()
        phase = 11
      } else if (phase === 11 && button("Discard branch")) {
        button("Discard branch").clicked()
        phase = 29
      } else if (phase === 29 && !scan.discardAction && !scan.loading) {
        if (tops("partial: switched to refs/heads/trunk; discard not verified").length !== 1
            || tops("git branch -- topic " + oid).length !== 1 || !button("Discard")?.enabled
            || confirmCount() !== 2) failures.push("discard: partial switch did not show the failure and verified recovery")
        button("Discard").clicked()
        phase = 30
      } else if (phase === 30 && button("Discard branch")) {
        button("Discard branch").clicked()
        phase = 12
      } else if (phase === 12 && !button("Discard") && tops("git branch -- topic " + oid).length === 1) {
        const restore = controls().find(object => object.text === "git branch -- topic " + oid)
        if (!restore.readOnly || !restore.selectByMouse || restore.textFormat !== TextEdit.PlainText
            || tops("To restore, run in /work/<branch> on away:").length !== 1
            || tops("Local recovery expires at 2033-05-18T03:33:20Z (UTC).").length !== 1
            || scan.discardError || confirmCount() !== 3)
          failures.push("discard: verified recovery was not copyable with the expiry, repo and host named")
        restore.selectAll()
        if (restore.selectedText !== restore.text) failures.push("discard: the full recovery command was not selectable")
        tooltip("Refresh Unsaved").clicked()
        phase = 13
      } else if (phase === 13 && tops(error).length === 1) {
        if (tops(work).length !== 1) failures.push("unsaved: refresh failure hid last good work")
        const found = objects()
        const keys = found.find(object => typeof object.textKey === "function")
        const refresh = tooltip("Refresh Unsaved")
        if (keys) keys.textKey("r", 0)
        if (!refresh || refresh.enabled) failures.push("unsaved: r did not start a scan")
        phase = 14
      } else if (phase === 14) {
        const refresh = tooltip("Refresh Unsaved")
        if (refresh && refresh.enabled && tops(error).length === 1) {
          scan.failed = false
          scan.report = {total: 0, machines: [{name: "desk", local: true, status: "ok", items: []},
            {name: "unreachable", status: "failed", items: []}]}
          if (tops("No unsaved work reported.").length !== 1 || tops("desk").length || tops("unreachable").length)
            failures.push("unsaved: empty state should describe the report, not claim unscanned peers are clean")
          finish()
        }
      } else if (phase === 15 && picker("codex")?.enabled) {
        if (!picker("pi") || picker("custom") || picker("codex").value !== "")
          failures.push("ask settings: should start at Auto with interactive harnesses only")
        picker("codex").changed("codex")
        phase = 16
      } else if (phase === 16 && picker("local-model")?.enabled) {
        picker("local-model").changed("local-model")
        phase = 17
      } else if (phase === 17 && picker("low")?.enabled && picker("local-model").value === "local-model") {
        if (picker("high")) failures.push("ask settings: model's effort choices were not applied")
        picker("low").changed("low")
        const tabs = picker("unsaved")
        tabs.changed("forks")
        if (view.tab !== "forks") failures.push("settings tabs: could not switch to Forks")
        tabs.changed("unsaved")  // reopen while the save is still in flight
        phase = 18
      } else if (phase === 18 && picker("low")?.value === "low" && picker("low").enabled) {
        calls.reload()
        if (!calls.text().includes("unsaved preference --preset=codex --model=local-model --effort=low\nunsaved preference\n"))
          failures.push("ask settings: reopening during a save should reread only after it finishes")
        if (picker("codex")?.value !== "codex" || picker("local-model")?.value !== "local-model")
          failures.push("ask settings: choices lost after changing tabs")
        const back = tooltip("Back to Unsaved")
        if (back) back.clicked()
        if (!back || view.flipped) { failures.push("unsaved: missing standard back navigation"); finish(); return }
        view.showFront("forks")
        view.showFront("unsaved")
        recreated = preferenceFactory.createObject(recreationHost)
        recreated.loadPreference()
        phase = 19
      } else if (phase === 19 && !recreated.asking) {
        if (recreated.preset !== "codex" || recreated.model !== "local-model" || recreated.effort !== "low")
          failures.push("ask settings: saved choice was missing from the recreated service")
        recreated.pickTuning("--model", "other-model")
        phase = 20
      } else if (phase === 20 && !recreated.asking) {
        if (recreated.model !== "other-model") failures.push("ask settings: the other service did not save its choice")
        recreated.destroy()
        recreated = null
        card.front.enabled = true
        tooltip("Settings").clicked()
        card.back.enabled = true
        phase = 21
      } else if (phase === 21 && picker("local-model")?.enabled) {
        if (picker("local-model")?.value !== "other-model")
          failures.push("ask settings: reopening did not show the other service's saved choice")
        tooltip("Back to Unsaved").clicked()
        card.front.enabled = true
        openLastDisclosure()
        phase = 23
      } else if (phase === 23) {
        if (!inViewport("worktree archived: idle, idle 6 days") || !inViewport("/work/archive"))
          failures.push("unsaved: last row opened but its description or path was clipped")
        compactReport = scan.report
        const machines = compactReport.machines.slice()
        const last = machines[machines.length - 1]
        const item = Object.assign({}, last.items[0], {text: "Another detail line\n".repeat(80)})
        machines[machines.length - 1] = Object.assign({}, last, {items: [item]})
        scan.report = Object.assign({}, compactReport, {machines})
        phase = 24
      } else if (phase === 24) {
        openLastDisclosure()
        phase = 25
      } else if (phase === 25) {
        if (!inViewport("cached-worktree") || inViewport("/work/archive"))
          failures.push("unsaved: oversized details did not open at the start of the row")
        const start = card.front.contentY
        let previous = start
        for (let i = 0; i < 30 && !inViewport("/work/archive"); i++) {
          keys().moveRequested(0, 1)
          const next = card.front.contentY
          if (next <= previous || next - previous >= card.front.height) break
          previous = next
        }
        if (!inViewport("/work/archive") || previous === start)
          failures.push("unsaved: Down could not scroll through the oversized details to the path")
        const end = card.front.contentY
        keys().moveRequested(0, 1)
        if (!inViewport("/work/archive")) failures.push("unsaved: Down at the end jumped back to the chevron")
        keys().moveRequested(0, -1)
        if (card.front.contentY >= end || !tooltip("Hide details")?.focus)
          failures.push("unsaved: Up did not scroll back within the open row")
        scan.report = compactReport
        calls.reload()
        if (calls.text().includes("unsaved details")) failures.push("unsaved: read details before opening a row")
        const away = scan.report.machines.find(machine => machine.name === "away")
        objects().find(object => object instanceof UnsavedWork).itemRequested(away, away.items[0])
        card.back.enabled = true
        if (!view.flipped || !view.onUnsavedItem || view.onSettings) failures.push("unsaved: did not flip to the item page")
        phase = 26
      } else if (phase === 26 && tops("Changed files").length === 1) {
        calls.reload()
        if (!calls.text().includes("unsaved details --machine=away --path=/work/project --kind=uncommitted --branch=\n")
            || calls.text().includes("--file=")) failures.push("unsaved: wrong details host or loaded a diff early")
        const file = objects().find(object => object.visible && object.text === "MM  <b>file</b>"
          && typeof object.clicked === "function")
        if (!file) { failures.push("unsaved: no changed file action"); finish(); return }
        file.clicked()
        phase = 27
      } else if (phase === 27 && tops("+<b>literal diff</b>\n").length === 1) {
        const diff = objects().find(object => object.visible && object.text === "+<b>literal diff</b>\n")
        if (diff.textFormat !== TextEdit.PlainText || !diff.readOnly) failures.push("unsaved: diff was not plain and read-only")
        tooltip("Back to Unsaved").clicked()
        card.front.enabled = true
        if (view.flipped || scan.detailItem !== null) failures.push("unsaved: did not return and clear the item")
        phase = 1
      }
    }
  }

  property var forks: null  // the panel's Service
  property var view: null  // the card's state: its side and the settings' tab

  Timer {
    interval: 1000  // after the Service's config file has been read, so that it does not undo what is set here
    running: true
    onTriggered: {
      const found = objects()
      forks = found.filter(function(object) { return typeof object.roleNote === "function" })[0]
      view = found.filter(function(object) { return typeof object.roleLine === "function" })[0]
      const agent = {chosen: {preset: "claude"}, installed: [{id: "claude", name: "Claude Code"}], instructions: "shipped"}
      const review = {agent: {custom: "my-review", model: "review-model"}, instructions: "shipped"}
      forks.runner = "maintenance-vps"
      forks.configured = {version: 1, forks: {"owner/app": {enabled: true}}}
      forks.savedForks = [{slug: "owner/app", enabled: true}]
      forks.status = "ok"
      forks.settings = {sync: true, merge: true, agent: true}
      forks.agent = agent
      forks.review = review
      const upkeepAgent = Object.assign({}, agent, {chosen: {custom: "my-upkeep", effort: "high"}, effort: "high"})
      forks.upkeep = {state: "ok", schedule: {weekdays: ["monday"], hour: 3}, agent: upkeepAgent, review: review, repos: []}
      view.flipped = true
      ;["forks", "upkeep"].forEach(function(tab) {
        view.tab = tab
        expectNote(tab, false)
        expectNote(tab, true)
      })
      expectForkPage()
      expectUpkeepPage()
      calls.reload()
      if (calls.text().includes("unsaved fetch")) failures.push("unsaved: scanned before opening the tab")
      view.flipped = false
      forks.error = "fork listing failed"
      forks.reviewActionNote = "fork review note"
      forks.status = "logged-out"
      view.showFront("unsaved")
      unsavedCheck.start()
    }
  }
}

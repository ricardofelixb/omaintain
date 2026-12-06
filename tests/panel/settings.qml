import QtQuick
import Quickshell
import Quickshell.Io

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

  FileView { id: calls; path: Quickshell.env("PANEL_TEST_CALLS") }

  Timer {
    id: unsavedCheck
    interval: 200
    repeat: true
    property int ticks: 0
    property int phase: 0
    property string maintenanceSettings: ""
    readonly property string oid: "1111111111111111111111111111111111111111"
    function dialog() { return objects().find(object => object.confirmText === "Discard branch" && object.visible) }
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
    function picker(value) { return controls().find(object => typeof object.changed === "function"
      && Array.isArray(object.options) && object.options.some(option => (option.value || option) === value)) }
    onTriggered: {
      const error = "Could not refresh Unsaved Work."
      const work = "1 uncommitted file on topic"
      if (++ticks > 30) {
        failures.push("unsaved: tab did not load or refresh, phase " + phase)
        finish()
      } else if (phase === 0 && tops(work).length === 1) {
        const refresh = objects().find(object => object.tooltipText === "Refresh Unsaved Work" && object.visible)
        const repo = objects().find(object => object.text === "<b>project</b>" && object.visible)
        if (!refresh || !repo || repo.textFormat !== Text.PlainText || tops("<b>asleep</b>").length !== 1
            || tops("2 UNSAVED ITEMS").length !== 1 || tops("Scan failed").length !== 1
            || !objects().some(object => object.visible && String(object.text).startsWith("Offline · Last good: ")))
          failures.push("unsaved: missing refresh, plain work rows, count or per-machine status")
        if (tops("fork listing failed").length || tops("fork review note").length || tops("Sign in to GitHub").length
            || tops("Runs here").length || objects().some(object => object.visible && object.tooltipText === "Settings"))
          failures.push("unsaved: fork status or controls leaked into the tab")
        view.showFront("forks")
        view.showFront("unsaved")
        phase = 1
      } else if (phase === 1) {
        maintenanceSettings = changes()
        const ask = button("Ask")
        if (!ask || !ask.enabled) { failures.push("unsaved: no Ask action on the item"); finish(); return }
        ask.clicked()
        phase = 2
      } else if (phase === 2 && picker("codex")) {
        const harness = picker("codex")
        const launch = button("Open terminal")
        if (!picker("pi") || harness.value !== "Choose a harness" || picker("custom") || !launch || launch.enabled)
          failures.push("ask: requires an explicit interactive choice, without custom commands")
        harness.changed("codex")
        phase = 3
      } else if (phase === 3 && picker("peer-model")) {
        picker("peer-model").changed("peer-model")
        const effort = picker("low")
        const launch = button("Open terminal")
        if (!effort || picker("high") || !launch || !launch.enabled) {
          failures.push("ask: did not apply the peer model's own effort levels"); finish(); return
        }
        effort.changed("low")
        launch.clicked()
        phase = 4
      } else if (phase === 4 && tops("<b>terminal unavailable</b>").length === 1) {
        const issue = controls().find(object => object.text === "<b>terminal unavailable</b>")
        if (issue.textFormat !== Text.PlainText) failures.push("ask: did not show launch failure as plain text")
        button("Open terminal").clicked()
        phase = 5
      } else if (phase === 5) {
        calls.reload()
        const commands = calls.text()
        if (!commands.includes("ask launched") || button("Open terminal")) return
        if (changes() !== maintenanceSettings || /^(set-agent|set-review|upkeep (agent|review)) /m.test(commands))
          failures.push("ask: changed Forks or Upkeep settings")
        if (tops(error).length || tops(work).length !== 1 || (commands.match(/^unsaved fetch$/gm) || []).length !== 1)
          failures.push("unsaved: revisiting the tab should not rescan or lose its report")
        const discard = button("Discard")
        if (!discard || !discard.enabled || controls().filter(object => object.text === "Discard"
            && typeof object.clicked === "function").length !== 1) {
          failures.push("discard: expected one button, for the unpushed branch only"); finish(); return
        }
        discard.clicked()
        phase = 6
      } else if (phase === 6 && button("Continue to confirmation")) {
        const preview = controls().find(object => object.text === "Repository: /work/<branch>")
        if (!preview || preview.textFormat !== Text.PlainText || tops("Commit: " + oid).length !== 1
            || tops("Machine: away").length !== 1 || tops("Branch: refs/heads/topic").length !== 1)
          failures.push("discard: preview did not show the exact target as plain text")
        button("Continue to confirmation").clicked()
        phase = 7
      } else if (phase === 7 && dialog()) {
        if (dialog().selectedIndex !== 0) failures.push("discard: dialog did not default to Cancel")
        dialog().handleKey({key: Qt.Key_Escape})
        calls.reload()
        if (dialog() || button("Continue to confirmation") || calls.text().includes("unsaved discard confirm"))
          failures.push("discard: Cancel did not clear the preview without applying")
        button("Discard").clicked()
        phase = 8
      } else if (phase === 8 && button("Continue to confirmation")) {
        button("Continue to confirmation").clicked()
        dialog().confirmed()
        phase = 9
      } else if (phase === 9 && tops("<b>branch tip changed</b>").length === 1) {
        if (controls().find(object => object.text === "<b>branch tip changed</b>").textFormat !== Text.PlainText)
          failures.push("discard: refusal was not plain text")
        objects().find(object => object.tooltipText === "Refresh Unsaved Work" && object.visible).clicked()
        phase = 10
      } else if (phase === 10 && button("Discard") && button("Discard").enabled) {
        if (tops("<b>branch tip changed</b>").length !== 1) failures.push("discard: refresh lost the refusal")
        button("Discard").clicked()
        phase = 11
      } else if (phase === 11 && button("Continue to confirmation")) {
        button("Continue to confirmation").clicked()
        dialog().confirmed()
        phase = 12
      } else if (phase === 12 && !button("Discard") && tops("git branch -- topic " + oid).length === 1) {
        const restore = controls().find(object => object.text === "git branch -- topic " + oid)
        if (!restore.readOnly || !restore.selectByMouse || restore.textFormat !== TextEdit.PlainText
            || tops("To restore, run in /work/<branch> on away:").length !== 1)
          failures.push("discard: verified recovery was not copyable with the repo and host named")
        restore.selectAll()
        if (restore.selectedText !== restore.text) failures.push("discard: the full recovery command was not selectable")
        objects().find(object => object.tooltipText === "Refresh Unsaved Work" && object.visible).clicked()
        phase = 13
      } else if (phase === 13 && tops(error).length === 1) {
        if (tops(work).length !== 1) failures.push("unsaved: refresh failure hid last good work")
        const found = objects()
        const keys = found.find(object => typeof object.textKey === "function")
        const refresh = found.find(object => object.tooltipText === "Refresh Unsaved Work" && object.visible)
        if (keys) keys.textKey("r", 0)
        if (!refresh || refresh.enabled) failures.push("unsaved: r did not start a scan")
        phase = 14
      } else if (phase === 14) {
        const refresh = objects().find(object => object.tooltipText === "Refresh Unsaved Work" && object.visible)
        if (refresh && refresh.enabled && tops(error).length === 1) finish()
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

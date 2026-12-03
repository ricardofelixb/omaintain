import QtQuick
import Quickshell

// Where the settings' save notes show: tests/run.sh runs this with quickshell, beside a copy of Panel.qml and Omarchy's
// shell modules. The panel is never opened, so no window maps. It prints "settings: ok" or what went wrong.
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
      const review = {agent: null, instructions: "shipped"}
      forks.configured = {version: 1, forks: {"owner/app": {enabled: true}}}
      forks.savedForks = [{slug: "owner/app", enabled: true}]
      forks.status = "ok"
      forks.agent = agent
      forks.review = review
      forks.upkeep = {state: "ok", schedule: {weekdays: ["monday"], hour: 3}, agent: agent, review: review, repos: []}
      view.flipped = true
      ;["forks", "upkeep"].forEach(function(tab) {
        view.tab = tab
        expectNote(tab, false)
        expectNote(tab, true)
      })
      console.log(failures.length === 0 ? "settings: ok" : "settings: " + failures.join("; "))
      Qt.quit()
    }
  }
}

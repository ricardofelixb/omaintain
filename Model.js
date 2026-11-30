.pragma library

function plural(count, word) {
  return count + " " + word + (count === 1 ? "" : "s")
}

function enabledCount(forks) {
  var total = 0
  for (var i = 0; i < forks.length; i++) if (forks[i].enabled) total++
  return total
}

// What the panel says under its title.
function summary(state, forks) {
  if (state !== "ok") return "forks of your GitHub account"
  if (forks.length === 0) return "no forks on your account"
  return enabledCount(forks) + " of " + plural(forks.length, "fork") + " switched on"
}

// The line under a fork's name.
function detail(fork) {
  var parts = []
  if (fork.parent) parts.push("upstream " + fork.parent)
  if (fork.defaultBranch) parts.push(fork.defaultBranch)
  if (fork.archived) parts.push("archived")
  return parts.join(" · ")
}

// An archived fork can't be synced, so it can be switched off but not on.
function switchable(fork) {
  return !fork.archived || fork.enabled
}

// What the list says when it has nothing to show; the engine's own message is shown apart.
function emptyText(state, loading) {
  if (loading) return "Reading your forks…"
  return state === "ok" ? "You have no forks on GitHub yet." : ""
}

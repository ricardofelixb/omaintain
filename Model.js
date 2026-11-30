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

// Engine text is untrusted: a link opens only when it is on github.com and holds nothing a shell or a browser
// could take for more than a path.
function safeUrl(url) {
  var text = String(url || "")
  return /^https:\/\/github\.com\/[A-Za-z0-9_.\/#?=&%-]*$/.test(text) ? text : ""
}

function forkUrl(slug) {
  return safeUrl("https://github.com/" + slug)
}

// A switched-on fork first, as the engine listed them otherwise.
function ordered(forks) {
  var on = [], off = []
  for (var i = 0; i < forks.length; i++) (forks[i].enabled ? on : off).push(forks[i])
  return on.concat(off)
}

// "up to date" or "N behind upstream"; the engine can't always say.
function behindText(fork) {
  if (fork.behind === null || fork.behind === undefined) return "behind: unknown"
  return fork.behind === 0 ? "up to date" : fork.behind + " behind upstream"
}

// "#4 checks failing", or what is missing.
function prText(pr) {
  if (!pr) return "no open sync PR"
  var checks = { passed: "passing", ready: "ready to merge", failed: "failing", pending: "running", none: "none", unknown: "unknown" }
  return "#" + pr.number + " checks " + (checks[pr.checks] || "unknown")
}

function lastRunText(lastRun, nowMs) {
  var at = lastRun ? Date.parse(lastRun.at) : NaN
  if (!isFinite(at)) return "not run yet"
  var minutes = Math.max(0, Math.floor((nowMs - at) / 60000))
  if (minutes < 1) return "last run just now"
  if (minutes < 60) return "last run " + minutes + " min ago"
  var hours = Math.floor(minutes / 60)
  return "last run " + (hours < 48 ? hours + " h" : Math.floor(hours / 24) + " d") + " ago"
}

// Where a fork's review loop is: the resolver's round, the review's, clean, or why it needs the user. Empty without one.
function reviewText(fork) {
  var loop = fork && fork.enabled ? fork.review : null
  if (!loop || typeof loop.phase !== "string") return ""
  var round = Number(loop.round) || 1, rounds = Number(loop.rounds) || round
  if (loop.phase === "claimed" || loop.phase === "resolving") return "agent resolving (round " + round + ")"
  if (loop.phase === "reviewing") return "reviewing round " + round + " of " + rounds
  if (loop.phase === "clean") return "review clean, waiting for checks"
  return String(loop.reason || "the review needs you")
}

// The findings the review loop kept, for the text popup; empty without any.
function reviewFindings(fork) {
  var loop = fork && fork.enabled ? fork.review : null
  return loop && typeof loop.findings === "string" ? loop.findings : ""
}

// What a fork's agent is doing: its review loop's line when it has one, else working on the claimed conflict since a
// time of day, or stopped. Empty without one.
function agentText(fork) {
  var loop = reviewText(fork)
  if (loop) return loop
  var agent = fork && fork.enabled ? fork.agent : null
  if (!agent) return ""
  if (!agent.working) return "agent stopped before resolving the conflicts"
  var at = new Date(Date.parse(agent.since))
  if (!isFinite(at.getTime())) return "agent resolving the conflicts"
  var pad = function(n) { return (n < 10 ? "0" : "") + n }
  return "agent resolving since " + pad(at.getHours()) + ":" + pad(at.getMinutes())
}

// The agent's log when this machine has it: an absolute path of plain characters, which an editor opens.
function agentLog(fork) {
  var loop = fork && fork.enabled && fork.review ? String(fork.review.log || "") : ""
  var log = loop || (fork && fork.enabled && fork.agent ? String(fork.agent.log || "") : "")
  return /^\/[A-Za-z0-9_.\/-]+$/.test(log) && log.indexOf("..") < 0 ? log : ""
}

// The rows of what needs the user, each naming its fork and opening the PR, or the fork when there is none.
function needsRows(forks) {
  var rows = []
  for (var i = 0; i < forks.length; i++) {
    var fork = forks[i], needs = fork.enabled && fork.needsYou ? fork.needsYou : []
    for (var j = 0; j < needs.length; j++)
      rows.push({
        slug: fork.slug,
        kind: needs[j].kind,
        text: fork.slug + ": " + (needs[j].kind === "agent-stuck"
          ? "the agent stopped before resolving upstream's conflicts" + (fork.pr ? " (PR #" + fork.pr.number + ")" : "")
          : needs[j].text),
        url: (fork.pr && safeUrl(fork.pr.url)) || forkUrl(fork.slug)
      })
  }
  return rows
}

// The slugs switched on in the engine's config, which needs no GitHub to be read.
function enabledSlugs(config) {
  if (!config || config.version !== 1 || typeof config.forks !== "object" || config.forks === null) return []
  return Object.keys(config.forks).filter(function(slug) {
    return config.forks[slug] && config.forks[slug].enabled === true
  }).sort()
}

// The badge: what the last run's report warned of, for the forks that are switched on.
function badgeTotal(report, slugs) {
  if (!report || typeof report.forks !== "object" || report.forks === null || report.version !== 1) return 0
  var total = 0
  for (var i = 0; i < slugs.length; i++) {
    var entry = report.forks[slugs[i]]
    if (entry && Array.isArray(entry.warnings)) total += entry.warnings.length
  }
  return total
}

// A fork list that came without the state of its forks (the switches' answer) keeps the state it had.
function keepState(old, forks) {
  var known = {}
  for (var i = 0; i < old.length; i++) if (old[i].needsYou !== undefined) known[old[i].slug] = old[i]
  return forks.map(function(fork) {
    var before = known[fork.slug]
    if (fork.needsYou !== undefined || !fork.enabled || !before) return fork
    return Object.assign({}, fork, { behind: before.behind, pr: before.pr, lastRun: before.lastRun, agent: before.agent, review: before.review,
                                       needsYou: before.needsYou })
  })
}

// The choices of a switched-on fork, in the order of its settings card. The tags text says what the tags look
// like, since a fork with its own release scheme would get these as well.
var SETTINGS = [
  { name: "sync", title: "Weekly upstream sync PR", hint: "Open a PR with upstream's news" },
  { name: "merge", title: "Merge when checks pass", hint: "Merge the sync PR once its checks pass" },
  { name: "tags", title: "Release tags", hint: "Push calendar tags like v2026.105.1 when checks pass on the default branch" },
  { name: "agent", title: "Agent resolves conflicts", hint: "Hand upstream conflicts to the chosen agent; off leaves them for you" }
]

// What a custom command may hold, as the engine fills them in, shell-quoted.
var PLACEHOLDERS = "{prompt} prompt file · {checkout} · {fork} · {upstream} · {branch} · {pr} · {files}"
var REVIEW_PLACEHOLDERS = PLACEHOLDERS + " · {verdict} verdict file · {sha} merge under review"

// The Agent section's choices: each installed preset by its harness, then the custom command; the one a run uses is
// marked. The engine's answer is untrusted, so only its strings are kept.
function agentChoices(agent) {
  var chosen = (agent && agent.chosen) || {}
  var found = (agent && Array.isArray(agent.installed)) ? agent.installed : []
  var rows = found.filter(function(preset) { return preset && typeof preset.id === "string" }).map(function(preset) {
    return { id: String(preset.id), title: String(preset.name || preset.id), hint: String(preset.path || ""), custom: false,
             current: chosen.preset === preset.id }
  })
  rows.push({ id: "", title: "Custom command", hint: "", custom: true, current: typeof chosen.custom === "string" })
  return rows
}

// The custom command saved, for its field.
function customCommand(agent) {
  var chosen = (agent && agent.chosen) || {}
  return typeof chosen.custom === "string" ? chosen.custom : ""
}

// Said when nothing can take a conflict: no preset installed and no custom command, whatever preset was chosen.
function noAgent(agent) {
  if (!agent) return false
  var found = Array.isArray(agent.installed) ? agent.installed : []
  return found.length === 0 && customCommand(agent) === ""
}

// The reviewer's choices: the resolver's agent, each installed preset, then the custom command; the one in use marked.
// `review` is status's review settings, `agent` its agent, for the presets installed.
function reviewChoices(review, agent) {
  var chosen = (review && review.agent) || {}
  var rows = agentChoices({ chosen: chosen, installed: agent && agent.installed })
  rows.unshift({ id: "same", title: "Same as resolver", hint: "", custom: false, current: !chosen.preset && typeof chosen.custom !== "string" })
  return rows
}

function reviewCustom(review) {
  return customCommand({ chosen: review && review.agent })
}

function instructionsText(agent) {
  return agent && agent.instructions === "user" ? "Your own instructions are in use" : "The shipped instructions are in use"
}

// "Recommended fork conventions": this machine's harnesses and whose fork-maintenance skill each holds, as `skills
// --json` answered. The answer is untrusted, so only its strings and the four states are kept.
var SKILL_STATES = { installed: "installed", yours: "yours, left as is", edited: "edited by you, left as is", absent: "not installed" }

function skillsOf(raw) {
  try {
    var rows = JSON.parse(String(raw))
    return Array.isArray(rows) ? rows : []
  } catch (failure) {
    return []
  }
}

function skillRows(rows, home) {
  return (Array.isArray(rows) ? rows : []).filter(function(row) {
    return row && typeof row.harness === "string" && typeof row.path === "string" && typeof row.state === "string"
      && Object.prototype.hasOwnProperty.call(SKILL_STATES, row.state)
  }).map(function(row) {
    var path = home && row.path.indexOf(home + "/") === 0 ? "~" + row.path.slice(home.length) : row.path
    return { harness: row.harness, text: row.harness + ": " + SKILL_STATES[row.state] + " (" + path + ")" }
  })
}

// Until `skills` has answered (rows is null) the harnesses are not known, which is not the same as none found.
function conventionsText(rows) {
  var names = skillRows(rows, "").map(function(row) { return row.harness })
  var into = rows === null ? "the harnesses found on this machine" : names.length > 0 ? names.join(", ") : "no harness found on this machine"
  return "Agents keep fork code in fork-owned folders behind small hooks and keep a docs/fork.md inventory. "
    + "Installs the fork-maintenance skill into: " + into + "."
}

// The card's rows for one fork; a setting the engine has not listed reads as off.
function settingRows(fork) {
  var chosen = (fork && fork.settings) || {}
  return SETTINGS.map(function(row) {
    return { name: row.name, title: row.title, hint: row.hint, on: chosen[row.name] === true }
  })
}

// What the cadence fields show; the engine's answer is kept as it came, defaults until it has given one.
function cadenceOf(cadence) {
  var days = cadence && cadence.syncEveryDays, hours = cadence && cadence.runEveryHours
  return { syncEveryDays: typeof days === "number" ? days : 7, runEveryHours: typeof hours === "number" ? hours : 6 }
}

// What a saved setting says, in the engine's own words for its values.
function savedText(answer) {
  var chosen = answer && answer.settings
  if (!chosen) return ""
  return "Saved: " + SETTINGS.map(function(row) { return row.name + " " + (chosen[row.name] ? "on" : "off") }).join(", ")
}

// The note of a finished change: any failure shows the engine's words (or a plain one when it said none), and only a
// clean exit shows what was saved.
function changeAnswer(exitCode, out, err) {
  var words = String(err || "").trim()
  if (exitCode !== 0 || words !== "") return { failed: true, note: words || "Could not save the change." }
  try {
    var answer = JSON.parse(String(out))
    if (answer.settings) return { failed: false, note: savedText(answer) }
    if (typeof answer.rounds === "number" && typeof answer.enabled === "boolean")
      return { failed: false, note: "Saved: review " + (answer.enabled ? "on, " + plural(answer.rounds, "round") : "off"), review: answer }
    if (typeof answer.conventions === "boolean")
      return { failed: false, note: "Saved: fork conventions " + (answer.conventions ? "on" : "off"), conventions: answer.conventions }
    if (answer.chosen !== undefined)
      return { failed: false, note: answer.chosen && answer.chosen.custom !== undefined ? "Saved: the custom command"
               : "Saved: " + String(answer.chosen && answer.chosen.preset) }
    if (answer.syncEveryDays !== undefined)
      return {
        failed: false,
        note: "Saved: sync every " + plural(answer.syncEveryDays, "day") + ", run every " + plural(answer.runEveryHours, "hour")
      }
  } catch (failure) {
  }
  return { failed: false, note: "" }
}

// The machine that runs the maintenance, as panel.json names it: "local", or an ssh target the engine accepted.
var LOCAL = "local"

function validTarget(target) {
  return /^[A-Za-z0-9_.@:\/\[\]%+][A-Za-z0-9_.@:\/\[\]%+-]*$/.test(String(target || ""))
}

function runnerOf(panel) {
  var runner = panel && panel.runner
  return typeof runner === "string" && runner !== LOCAL && validTarget(runner) ? runner : LOCAL
}

// The copy of the runner's instructions open for editing, which the service watches; "" when none is.
function editingOf(panel, review) {
  var path = panel && (review ? panel.editingReview : panel.editing)
  return runnerOf(panel) !== LOCAL && typeof path === "string" && path.charAt(0) === "/" ? path : ""
}

// The Machine section's rows: `machines --json` (this machine first), each marked when it runs the maintenance; a
// typed ssh host that runs it is listed too. The engine's answer is untrusted, so only its strings are kept.
function machineRows(machines, runner) {
  var rows = (Array.isArray(machines) ? machines : []).filter(function(machine) {
    return machine && typeof machine.name === "string" && (machine.target === LOCAL || validTarget(machine.target))
  }).map(function(machine) {
    return { name: machine.name, target: String(machine.target), online: machine.online === true,
             self: machine.self === true, current: machine.target === runner }
  })
  if (runner !== LOCAL && !rows.some(function(row) { return row.current }))
    rows.push({ name: runner, target: runner, online: true, self: false, current: true })
  return rows
}

// What the runner is called: its tailnet name when listed, else what was typed; this machine by its name.
function runnerName(machines, runner) {
  var rows = machineRows(machines, runner)
  for (var i = 0; i < rows.length; i++) if (rows[i].current) return rows[i].name
  return runner === LOCAL ? "this machine" : runner
}

// The line that says which machine every view reads, or since when it can't be reached.
function runnerText(name, unreachable, sinceMs) {
  if (!unreachable) return "Running on " + name
  var at = new Date(sinceMs)
  var pad = function(n) { return (n < 10 ? "0" : "") + n }
  return name + " unreachable since " + (isFinite(at.getTime()) ? pad(at.getHours()) + ":" + pad(at.getMinutes()) : "now")
}

// The engine's word that ssh could not reach the runner (it exits 2 with it).
function isUnreachable(err) {
  return /^the runner \S+ is unreachable$/m.test(String(err || ""))
}

// The last line a command said, for a one-line answer.
function lastLine(text) {
  var lines = String(text || "").trim().split("\n")
  return lines[lines.length - 1].trim()
}

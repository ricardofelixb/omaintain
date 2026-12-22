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
  return enabledCount(forks) + " of " + plural(forks.length, "fork") + " switched on" + needsYouText(needsYouCount(forks))
}

// The rows that need the user, forks and upkeep repos alike; only a switched-on one can.
function needsYouCount(rows) {
  var total = 0
  for (var i = 0; i < (Array.isArray(rows) ? rows.length : 0); i++) {
    var row = rows[i]
    if (row.enabled && ((row.needsYou && row.needsYou.length > 0) || upkeepNeedsYou(row))) total++
  }
  return total
}

// " · 2 need you" for the hero, nothing when none does.
function needsYouText(count) {
  return count ? " · " + count + " need" + (count === 1 ? "s" : "") + " you" : ""
}

// A fork's name without its owner, who is always you.
function shortName(slug) {
  var text = String(slug || "")
  return text.slice(text.indexOf("/") + 1)
}

// The one line under a fork's name: a switched-on fork's state once a run reported it, a local check that runs
// included, else how far behind upstream it is when the status said; an archived fork says so.
function statusText(fork) {
  if (!fork) return ""
  if (fork.enabled && fork.needsYou !== undefined)
    return [behindText(fork), fork.pr ? prText(fork.pr) : "", checkingText(fork)].filter(Boolean).join(" · ")
  if (fork.archived) return "archived"
  return behindText(fork)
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

// The Forks settings' line until all of them show: the forks are read first, then the agents on the runner.
function settingsPlaceholder(choosing, runnerName, state, loading, enabledCount, agentReady, message) {
  if (choosing) return "Switching machines…"
  if (state !== "ok") return emptyText(state, loading) || message
  if (enabledCount === 0) return "Switch a fork on first."
  return agentReady ? "" : "Checking agents on " + runnerName + "…"
}

// Whether a role's save is the reviewer's: `set-review ...` for the forks, `upkeep review ...` for upkeep.
function reviewSave(command) {
  return command[0] === "set-review" || (command[0] === "upkeep" && command[1] === "review")
}

// Upkeep's saves (`upkeep agent|review ...`) are named as the forks' ones (`set-agent|set-review ...`).
function agentSaveLabel(command, forReview, field) {
  if (command[0] === "upkeep")
    command = [{ agent: "set-agent", review: "set-review" }[command[1]] || ""].concat(command.slice(2))
  var action = command[0], flag = command[1]
  var tuningField = flag === "--model" || flag === "--effort" ? flag : ""
  if (field !== undefined && field !== tuningField) return ""
  if (action === "set-conventions") return forReview ? "" : "Saving fork conventions…"
  if (action !== (forReview ? "set-review" : "set-agent")) return ""
  if (flag === "--model") return "Saving model…"
  if (flag === "--effort") return "Saving effort…"
  if (!forReview) return "Saving agent…"
  if (flag === "--agent" || flag === "--custom") return "Saving reviewer…"
  return "Saving review settings…"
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

// A row's fork among those listed. A row whose fork is listed no more reads as a switched-off one until the list
// drops it.
function forkOf(forks, slug) {
  for (var i = 0; i < forks.length; i++) if (forks[i].slug === slug) return forks[i]
  return { slug: slug, enabled: false }
}

// The rows that are on, and the rows that are off for the fold under them, each in the order they were listed.
function split(rows) {
  var on = [], off = []
  for (var i = 0; i < rows.length; i++) (rows[i].enabled ? on : off).push(rows[i])
  return { on: on, off: off }
}

// What the last merged PR changed. A sync without a summary shows upstream's commits.
function changelogLines(changelog, forUpkeep) {
  if (!changelog) return [forUpkeep ? "No upkeep PR has merged yet." : "No sync from upstream has merged yet."]
  if (forUpkeep || changelog.lines.length > 0) return changelog.lines
  var titles = changelog.titles.slice()
  if (changelog.more > 0) titles.push(plural(changelog.more, "more commit"))
  return titles
}

function changelogMeta(changelog, nowMs) {
  if (!changelog) return ""
  var at = Date.parse(changelog.mergedAt)
  var said = changelog.titles && !changelog.lines.length ? " · upstream's commits" : ""
  return "Merged " + (isFinite(at) ? agoText(at, nowMs) + " " : "") + "in PR #" + changelog.pr + said
}

// Compare the fork to its upstream, not the local checkout to the fork.
function behindText(fork) {
  if (typeof fork.behind !== "number") return ""
  if (fork.behind <= 0) return "Up to date"
  return plural(fork.behind, "commit") + " behind upstream"
}

// "#4 checks failing", or what is missing.
function prText(pr) {
  if (!pr) return "no open sync PR"
  var checks = { passed: "passing", ready: "ready to merge", failed: "failing", pending: "running", missing: "missing", none: "none", unknown: "unknown" }
  return "#" + pr.number + " checks " + (checks[pr.checks] || "unknown")
}

function agoText(atMs, nowMs) {
  var minutes = Math.max(0, Math.floor((nowMs - atMs) / 60000))
  if (minutes < 1) return "just now"
  if (minutes < 60) return minutes + " min ago"
  var hours = Math.floor(minutes / 60)
  return (hours < 48 ? hours + " h" : Math.floor(hours / 24) + " d") + " ago"
}

// Where a fork's review loop is: the resolver's round, the review's, clean, or why it needs the user. Empty without one.
function reviewText(fork) {
  var loop = fork && fork.enabled ? fork.review : null
  if (!loop || typeof loop.phase !== "string") return ""
  if (loop.waiting) return "waiting for the agent"
  var round = Number(loop.round) || 1
  if (loop.phase === "claimed" || loop.phase === "resolving") return "agent resolving (round " + round + ")"
  if (loop.phase === "reviewing") return "reviewing round " + round
  if (loop.phase === "clean") return "review clean, waiting for checks"
  return String(loop.reason || "the review needs you")
}

// The findings the review loop kept, for the text popup; empty without any.
function reviewFindings(fork) {
  var loop = fork && fork.enabled ? fork.review : null
  return loop && typeof loop.findings === "string" ? loop.findings : ""
}

// What a fork's agent is doing: its review loop's line when it has one, else working on the claimed conflict since a
// time of day, or stopped. Empty without one, also once a loop is over.
function agentText(fork) {
  var agent = fork && fork.enabled ? fork.agent : null
  if (agent && agent.waiting) return "waiting for the agent"
  var loop = reviewText(fork)
  if (loop) return loop
  if (!agent) return ""
  if (!agent.working) return "agent stopped before resolving the conflicts"
  var at = new Date(Date.parse(agent.since))
  if (!isFinite(at.getTime())) return "agent resolving the conflicts"
  var pad = function(n) { return (n < 10 ? "0" : "") + n }
  return "agent resolving since " + pad(at.getHours()) + ":" + pad(at.getMinutes())
}

// A log when this machine has it: an absolute path of plain characters, which an editor opens.
function plainPath(log) {
  return /^\/[A-Za-z0-9_.\/-]+$/.test(log) && log.indexOf("..") < 0 ? log : ""
}

// A fork's agent run needs the user: its loop stopped, or it stopped before resolving.
function agentStopped(fork) {
  if (!fork || !fork.enabled) return false
  return fork.review ? stoppedReview(fork) : !!fork.agent && fork.agent.working === false
}

// The log of an agent run that needs the user. Empty while it works.
function agentLog(fork) {
  return agentStopped(fork) ? plainPath(String((fork.review || fork.agent).log || "")) : ""
}

function localCheck(fork) {
  return fork && fork.enabled && fork.localChecks && fork.check ? fork.check : null
}

// A local check that runs, for the fork's status line: "checking d3ee8e7". Empty otherwise.
function checkingText(fork) {
  var check = localCheck(fork)
  return check && check.state === "running" ? "checking " + String(check.sha).slice(0, 7) : ""
}

// The newest local check's own row, only when it failed or timed out. Empty otherwise.
function checkText(fork) {
  var check = localCheck(fork)
  if (!check || check.state !== "failed") return ""
  return "local checks " + (check.timedOut === true ? "timed out" : "failed") + " on " + String(check.sha).slice(0, 7)
}

function checkLog(fork) {
  return checkText(fork) === "" ? "" : plainPath(String(fork.check.log || ""))
}

// A failed local check of the sync PR's head, which its needs already say ("checks failed: local checks"): the needs
// line has it. A check of another commit, as a tag's on the default branch, keeps its own row.
function checkNeeded(fork) {
  return checkText(fork) !== "" && !!fork.pr && fork.pr.head === fork.check.sha
    && (fork.needsYou || []).some(function(need) { return need.kind === "checks-failed" })
}

// The logs the needs line opens: one as its Log, the stopped agent's or the PR check's; with both, the check's as
// its Check log.
function needsLogs(fork) {
  var agent = agentLog(fork), check = checkNeeded(fork) ? checkLog(fork) : ""
  return agent && check ? { log: agent, checkLog: check } : { log: agent || check, checkLog: "" }
}

function stoppedReview(fork) {
  return !!(fork && fork.enabled && fork.review && fork.review.phase === "needs-you")
}

// Whether the fork's needs already say its agent stopped, by the agent-stuck warning or the stopped review loop.
function agentNeeded(fork) {
  var kind = fork && fork.review ? "review" : "agent-stuck"
  return agentStopped(fork) && (fork.needsYou || []).some(function(need) { return need.kind === kind })
}

// What a switched-on fork needs the user for, on one line under its name; empty when nothing.
function needsText(fork) {
  var needs = fork && fork.enabled && Array.isArray(fork.needsYou) ? fork.needsYou : []
  return needs.map(function(need) {
    return need.kind === "agent-stuck" ? "the agent stopped before resolving upstream's conflicts" : String(need.text || "")
  }).filter(Boolean).join(" · ")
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
                                       needsYou: before.needsYou, copies: before.copies, updateCommand: before.updateCommand,
                                       tags: before.tags, localChecks: before.localChecks, checkCommand: before.checkCommand,
                                       check: before.check })
  })
}

// The forks with the switches still on their way to the engine as they were flipped, so that a listing that
// left before them doesn't flip them back.
function withSwitches(forks, switches) {
  return forks.map(function(fork) {
    return fork.slug in switches && fork.enabled !== switches[fork.slug]
      ? Object.assign({}, fork, { enabled: switches[fork.slug] }) : fork
  })
}

// What the switched-on forks get, all of them alike, in the order of the Schedule section. A subtitle only where the
// name leaves it unclear.
var SETTINGS = [
  { name: "sync", title: "Sync PR", subtitle: "Opens a PR with upstream's changes" },
  { name: "merge", title: "Merge when checks pass", subtitle: "" }
]

// What a fork has of its own, in the order of its strip: by the name `set` takes and the key its state has. The tags
// one says what the tags look like, since a fork with its own release scheme gets them too.
var FORK_SETTINGS = [
  { name: "tags", key: "tags", title: "Release tags", subtitle: "Tags like v2026.105.1 once checks pass" },
  { name: "local-checks", key: "localChecks", title: "Local checks",
    subtitle: "Your command on the runner passes a commit, not GitHub's checks; merges as admin past required ones" }
]

// What a custom command may hold, as the engine fills them in, shell-quoted.
var PLACEHOLDERS = "{prompt} prompt file · {checkout} · {fork} · {upstream} · {branch} · {pr} · {files} · {model} · {effort}"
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
  rows.unshift({ id: "same", title: "Same as the agent", hint: "", custom: false, current: !chosen.preset && typeof chosen.custom !== "string" })
  return rows
}

function reviewCustom(review) {
  return customCommand({ chosen: review && review.agent })
}

// A save returns the stored choice, not the status summary. Keep the instruction source from status.
function reviewAfterSave(saved, previous, resolver) {
  var choice = saved.agent && Object.keys(saved.agent).length > 0 ? saved.agent : null
  var tuning = choice || resolver || {}
  return { enabled: saved.enabled, agent: choice,
           model: tuning.model || null, effort: tuning.effort || null,
           instructions: previous ? previous.instructions : null }
}

// A role's harness, model and effort, as status said: the resolver's chosen agent or the first installed preset; the
// reviewer's own agent, null when it is the resolver's ("same as resolver") or there is no agent.
var DEFAULT = "default"

function tuningOf(agent, review, forReview) {
  var chosen = forReview ? (review && review.agent) : (agent && agent.chosen)
  var found = (agent && Array.isArray(agent.installed)) ? agent.installed : []
  if (!chosen && (forReview || found.length === 0)) return null
  var custom = !!chosen && typeof chosen.custom === "string"
  var preset = custom ? "" : String(chosen ? chosen.preset || "" : found[0].id)
  var row = found.filter(function(p) { return p && p.id === preset })[0]
  var source = (forReview ? review : agent) || {}
  return { preset: preset, custom: custom, name: custom ? "the custom command" : String(row ? row.name : preset),
           model: typeof source.model === "string" ? source.model : "",
           effort: typeof source.effort === "string" ? source.effort : "" }
}

// `models --json`'s answer, untrusted: only its strings are kept; an answer that isn't one is a harness without listing
// or effort control, so the model is typed and no effort is offered.
function listingOf(raw) {
  var data = {}
  try { data = JSON.parse(String(raw)) || {} } catch (failure) {}
  var strings = function(list) { return Array.isArray(list) ? list.filter(function(s) { return typeof s === "string" }) : [] }
  var models = (Array.isArray(data.models) ? data.models : []).filter(function(m) { return m && typeof m.id === "string" })
  return { listed: data.listed === true && models.length > 0, efforts: strings(data.efforts), suggestions: strings(data.suggestions),
           suffix: typeof data.level_suffix === "string" ? data.level_suffix : "",
           models: models.map(function(m) {
             return { id: m.id, name: typeof m.name === "string" && m.name !== "" ? m.name : m.id,
                      efforts: Array.isArray(m.efforts) ? strings(m.efforts) : null }
           }) }
}

function modelOptions(listing, model) {
  var rows = [{ value: DEFAULT, label: "Harness default" }].concat((listing ? listing.models : []).map(function(m) {
    return { value: m.id, label: m.name === m.id ? m.id : m.name + " · " + m.id }
  }))
  if (model !== "" && !rows.some(function(row) { return row.value === model }))
    rows.push({ value: model, label: model })  // set by hand, or no longer listed
  return rows
}

// The levels the effort may take: the chosen model's where the listing gives them (Codex), else the harness's; none
// when the harness has no effort control or the model carries its own level (pi's "…:high", agy's "…-high").
function effortLevels(listing, model) {
  if (!listing || listing.efforts.length === 0) return []
  if (listing.suffix !== "" && listing.efforts.some(function(level) { return model.endsWith(listing.suffix + level) }))
    return []
  var own = listing.models.filter(function(m) { return model !== "" && m.id === model && m.efforts && m.efforts.length })[0]
  return own ? own.efforts : listing.efforts
}

function effortOptions(listing, model) {
  return [{ value: DEFAULT, label: "Harness default" }].concat(effortLevels(listing, model))
}

// "Recommended fork conventions": this machine's harnesses and whose omaintain-forks skill each holds, as `skills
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
  return "Agents keep fork code in its own folders, listed in docs/fork.md. Skill goes into " + into + "."
}

// The settings the engine said after saving one, with those still to save as they were flipped, so that its answer
// doesn't flip them back.
function withQueued(settings, queue) {
  var shown = Object.assign({}, settings)
  queue.forEach(function(change) {
    if (change.target === "setting") shown[change.command[1]] = change.command[2] === "on"
  })
  return shown
}

// Upkeep's schedule the engine said after saving a change, with the changes still to save as they were flipped.
function withQueuedSchedule(schedule, queue) {
  var shown = Object.assign({}, schedule)
  queue.forEach(function(change) {
    if (change.target !== "upkeep-schedule") return
    if (change.command[2] === "--weekdays") shown.weekdays = change.command[3].split(",")
    if (change.command[2] === "--hour") shown.hour = Number(change.command[3])
  })
  return shown
}

// The Forks settings' switches, from status's settings; one the engine has not listed reads as off.
function settingRows(settings) {
  var chosen = settings || {}
  return SETTINGS.map(function(row) {
    return { name: row.name, title: row.title, subtitle: row.subtitle, on: chosen[row.name] === true }
  })
}

function forkSettingRows(fork) {
  return FORK_SETTINGS.map(function(row) {
    return { name: row.name, key: row.key, title: row.title, subtitle: row.subtitle, on: !!fork && fork[row.key] === true }
  })
}

var WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]

function weekdayLabel(day) {
  return day.charAt(0).toUpperCase() + day.slice(1)
}

function hourLabel(hour) {
  return (hour < 10 ? "0" : "") + hour + ":00"
}

// The days chosen once `day`'s chip is clicked, in week order; the same set when it is the last one chosen, which the
// engine would refuse to clear.
function toggledWeekdays(chosen, day) {
  var has = chosen.indexOf(day) >= 0
  if (has && chosen.length === 1) return chosen
  return WEEKDAYS.filter(function(each) { return each === day ? !has : chosen.indexOf(each) >= 0 })
}

// Upkeep's schedule as `upkeep status` said it (untrusted), its defaults before the first listing.
function upkeepScheduleOf(upkeep) {
  var held = (upkeep && upkeep.schedule) || {}
  var days = Array.isArray(held.weekdays) ? WEEKDAYS.filter(function(day) { return held.weekdays.indexOf(day) >= 0 }) : []
  var hour = Number.isInteger(held.hour) && held.hour >= 0 && held.hour <= 23 ? held.hour : 3
  return { weekdays: days.length > 0 ? days : ["monday", "thursday"], hour: hour }
}

function hourOptions() {
  var options = []
  for (var hour = 0; hour < 24; hour++) options.push({ value: String(hour), label: hourLabel(hour) })
  return options
}

function scheduleOf(chosen) {
  return chosen || { every: "week", weekday: "monday", hour: 3 }
}

// "Update my machines after a merge": what became of a fork's copies at the last update, on the machine that runs the
// maintenance, or with `local` (copies.json's forks) on this one. A copy left alone or a failed update command shows
// here, but needs no one: the fork is fine.
var COPY_STATES = [["updated", "updated"], ["left-alone", "left alone"], ["failed", "failed"], ["current", "up to date"]]

function copyList(fork, local) {
  var held = fork && fork.enabled ? (local && typeof local === "object" ? local[fork.slug] : fork.copies) : null
  return held && Array.isArray(held.copies) ? held.copies.filter(function(copy) {
    return copy && typeof copy.path === "string" && typeof copy.state === "string"
  }) : []
}

// A summary for another machine, including routine updates.
function copiesText(list) {
  var parts = []
  COPY_STATES.forEach(function(pair) {
    var count = list.filter(function(copy) { return copy.state === pair[0] }).length
    if (count === 0) return
    parts.push((parts.length === 0 ? count + (count === 1 ? " copy " : " copies ") : count + " ") + pair[1])
  })
  return parts.join(", ")
}

function homePath(path, home) {
  return home && (path === home || path.indexOf(home + "/") === 0) ? "~" + path.slice(home.length) : path
}

// Show switches and problems, not routine local updates.
function localCopyNote(fork, home, local) {
  var list = copyList(fork, local)
  var attention = 0, switched = 0
  var details = list.filter(function(copy) {
    var problem = copy.state === "left-alone" || copy.state === "failed" || (copy.command && copy.command !== "ok")
    if (problem) attention++
    if (copy.switchedFrom) switched++
    return problem || copy.switchedFrom
  })
  var parts = []
  if (attention) parts.push(attention === 1 ? "1 copy needs attention" : attention + " copies need attention")
  if (switched) parts.push((switched === 1 ? "1 copy" : switched + " copies") + " switched to the fork")
  return { summary: parts.length ? "Local updates: " + parts.join(", ") : "", rows: copyRows(details, home) }
}

// Each copy's path, kind, state and reason, and how its update command went.
function copyRows(list, home) {
  var words = {}
  COPY_STATES.forEach(function(pair) { words[pair[0]] = pair[1] })
  return list.map(function(copy) {
    var state = (words[copy.state] || copy.state) + (copy.reason ? ": " + String(copy.reason) : "")
    var switched = copy.switchedFrom ? " · switched from " + String(copy.switchedFrom) : ""
    var ran = copy.command === "ok" ? " · update command ran" : copy.command ? " · " + String(copy.command) : ""
    var kind = copy.kind === "plugin" ? "Omarchy plugin" : copy.kind || "clone"
    return { text: homePath(copy.path, home) + " · " + kind + " · " + state + switched + ran }
  })
}

// The folders searched for clones, as the engine said; the home folder is looked in one level down.
function foldersText(updates) {
  var searched = updates && Array.isArray(updates.searched) ? updates.searched : []
  var names = searched.map(function(folder) { return folder === "~" ? "~ (one level)" : String(folder) })
  return "Clones in " + (names.length > 0 ? names.join(", ") : "no folder")
}

// The folders as the text field holds them, comma separated; empty for the default list.
function foldersField(updates) {
  return updates && Array.isArray(updates.folders) ? updates.folders.join(", ") : ""
}

function foldersOf(text) {
  var folders = String(text || "").split(",").map(function(folder) { return folder.trim() }).filter(function(folder) { return folder !== "" })
  return folders.length > 0 ? folders : ["default"]
}

// The note of a finished change: any failure shows the engine's words (or a plain one when it said none), and only a
// clean exit shows what was saved.
function changeAnswer(exitCode, out, err) {
  var words = String(err || "").trim()
  if (exitCode !== 0 || words !== "") return { failed: true, note: words || "Could not save the change." }
  try {
    var answer = JSON.parse(String(out))
    if (answer.updateCommand !== undefined)
      return { failed: false, note: answer.updateCommand ? "Saved: after an update, run " + answer.updateCommand : "Saved: nothing runs after an update" }
    if (Array.isArray(answer.searched))
      return { failed: false, note: "Saved: updates " + (answer.enabled ? "on" : "off") + ". " + foldersText(answer), updates: answer }
    if (answer.settings) return { failed: false, note: "", settings: answer.settings }
    if (typeof answer.enabled === "boolean" && answer.agent !== undefined)
      return { failed: false, note: "Saved: review " + (answer.enabled ? "on" : "off"), review: answer }
    if (answer.review && typeof answer.review === "object") {
      var reviewer = answer.review.agent
      return { failed: false, upkeepReview: answer.review,
               note: !reviewer ? "Saved: same as the agent" : reviewer.custom !== undefined ? "Saved: the custom command" : "Saved: " + String(reviewer.preset) }
    }
    if (typeof answer.conventions === "boolean")
      return { failed: false, note: "Saved: fork conventions " + (answer.conventions ? "on" : "off"), conventions: answer.conventions }
    if (answer.chosen !== undefined)
      return { failed: false, note: answer.chosen && answer.chosen.custom !== undefined ? "Saved: the custom command"
               : "Saved: " + String(answer.chosen && answer.chosen.preset), agent: answer }
    if (Array.isArray(answer.weekdays) && typeof answer.hour === "number")
      return {
        failed: false,
        note: "Saved: " + answer.weekdays.map(function(day) { return weekdayLabel(day).slice(0, 3) }).join(", ") + " at " + hourLabel(answer.hour),
        upkeepSchedule: answer
      }
    if (answer.every === "day" || answer.every === "week")
      return {
        failed: false,
        note: "Saved: " + (answer.every === "day" ? "daily" : "every " + weekdayLabel(answer.weekday)) + " at " + hourLabel(answer.hour),
        schedule: answer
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
// `which` is false, true for the reviewer's, "upkeep" for upkeep's agent's or "upkeep-review" for its reviewer's.
function editingOf(panel, which) {
  var key = which === "upkeep" ? "editingUpkeep" : which === "upkeep-review" ? "editingUpkeepReview"
    : which ? "editingReview" : "editing"
  var path = panel && panel[key]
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
function runnerText(name, unreachable, sinceMs, local) {
  if (!unreachable) return local ? "Runs here" : "Runs on " + name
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

// "Other machines": those kept updated over ssh, as status listed them, each with what its last push did: when it was
// last reached, its copies per fork as in the forks' strips, or since when it can't be reached. Its words are only text.
function otherMachineRows(updates, nowMs) {
  var listed = updates && Array.isArray(updates.machines) ? updates.machines : []
  return listed.filter(function(machine) { return machine && validTarget(machine.target) }).map(function(machine) {
    var record = machine.record && typeof machine.record === "object" ? machine.record : null
    var reached = record ? Date.parse(record.lastReached) : NaN
    var since = record ? Date.parse(record.unreachableSince) : NaN
    var line = !record ? "not reached yet" : isFinite(reached) ? "last reached " + agoText(reached, nowMs) : "never reached"
    if (record && record.reached === false)
      line = "unreachable since " + (isFinite(since) ? whenText(since, nowMs) : "the last run") + " · " + line
    else if (record && record.error)
      line += " · failed: " + String(record.error)
    var forks = record && record.forks && typeof record.forks === "object" ? record.forks : {}
    var rows = []
    Object.keys(forks).sort().forEach(function(slug) {
      var copies = copyList({ enabled: true, copies: forks[slug] })
      rows.push({ text: slug + ": " + (copiesText(copies) || "no copy found") })
      copyRows(copies, "").forEach(function(row) { rows.push({ text: "    " + row.text }) })
    })
    return { target: String(machine.target), line: line, rows: rows }
  })
}

// A time: its hour today, else its day too.
function whenText(atMs, nowMs) {
  var at = new Date(atMs), now = new Date(nowMs)
  var pad = function(n) { return (n < 10 ? "0" : "") + n }
  var hour = pad(at.getHours()) + ":" + pad(at.getMinutes())
  return at.toDateString() === now.toDateString() ? hour : at.getFullYear() + "-" + pad(at.getMonth() + 1) + "-" + pad(at.getDate()) + " " + hour
}

// The machines "Add a machine" offers: `machines --json --any-os` peers but this machine, the runner and those listed.
function peerChoices(machines, runner, updates) {
  var listed = (updates && Array.isArray(updates.machines) ? updates.machines : []).map(function(m) { return m && m.target })
  return (Array.isArray(machines) ? machines : []).filter(function(machine) {
    return machine && machine.self !== true && typeof machine.name === "string" && validTarget(machine.target)
      && machine.target !== LOCAL && machine.target !== runner && listed.indexOf(machine.target) < 0
  }).map(function(machine) {
    return { name: machine.name, target: String(machine.target), online: machine.online === true,
             os: machine.os === "macos" ? "macOS" : "Linux" }
  })
}

// What the hero says under the Upkeep tab.
function upkeepSummary(state, repos) {
  if (state !== "ok") return "the repos you can push to on GitHub"
  if (repos.length === 0) return "no repos on GitHub you can push to"
  return enabledCount(repos) + " of " + plural(repos.length, "repo") + " switched on" + needsYouText(needsYouCount(repos))
}

var UPKEEP_ACTIVE = ["implementing", "reviewing", "fixing", "fixing-ci", "checks"]
var UPKEEP_PHASES = { implementing: "implementing", reviewing: "reviewing", checks: "waiting for checks", fixing: "fixing", "fixing-ci": "fixing CI" }

function upkeepStopped(repo) {
  return !!(repo && repo.enabled === true && repo.run && repo.run.phase === "needs-you")
}

// A stopped run needs you, as does a PR whose checks couldn't be read until a later read succeeds.
function upkeepNeedsYou(repo) {
  var run = repo && repo.enabled === true ? repo.run : null
  return upkeepStopped(repo) || (!!run && run.phase === "checks" && !!run.reason)
}

// A repo's agent is at work: Run now waits for it.
function upkeepActive(repo) {
  return !!repo && repo.enabled === true && !!repo.run && UPKEEP_ACTIVE.indexOf(repo.run.phase) >= 0
}

// "Monday 03:00": the next time upkeep runs on the schedule, today counting while its hour is still to come.
function nextRunText(schedule, nowMs) {
  var days = schedule && Array.isArray(schedule.weekdays) ? schedule.weekdays : []
  var hour = schedule ? Number(schedule.hour) : NaN
  if (days.length === 0 || !isFinite(hour)) return ""
  var now = new Date(nowMs)
  for (var ahead = 0; ahead <= 7; ahead++) {
    var at = new Date(now.getFullYear(), now.getMonth(), now.getDate() + ahead, hour, 0)
    if (at.getTime() <= nowMs) continue
    var day = WEEKDAYS[(at.getDay() + 6) % 7]
    if (days.indexOf(day) >= 0) return weekdayLabel(day) + " " + hourLabel(hour)
  }
  return ""
}

// The one line under an upkeep repo's name, from the state of its last loop; nothing for a repo that is off. A loop at
// work leads with its PR once it has one, else its folder, and ends with its phase (the panel elides its middle).
function upkeepLine(repo, schedule, nowMs) {
  if (!repo || !repo.enabled) return ""
  var run = repo.run
  if (!run) {
    var next = nextRunText(schedule, nowMs === undefined ? Date.now() : nowMs)
    return next ? "next run " + next : ""
  }
  var pr = run.pr && run.pr.number ? "PR #" + run.pr.number : ""
  if (run.phase === "draft" || run.phase === "merged" || run.phase === "closed") return (pr ? pr + " · " : "") + run.phase
  if (run.phase === "dismissed") return (pr ? pr + " · " : "") + "upkeep dismissed"
  if (run.phase === "nothing") return "nothing worth changing in " + run.folder
  if (upkeepNeedsYou(repo)) return run.reason || "upkeep needs you"
  if (run.phase in UPKEEP_PHASES) return (pr || "working on " + run.folder) + " · " + UPKEEP_PHASES[run.phase]
  return ""
}

// The PR's page, built from the slug and the PR's number alone, else the repo's.
function upkeepUrl(repo) {
  var number = repo && repo.run && repo.run.pr ? repo.run.pr.number : 0
  return forkUrl(repo.slug + (Number.isInteger(number) && number > 0 ? "/pull/" + number : ""))
}

// What a Run now tells when it did not start a run: the engine's words ("upkeep: waiting for the agent"), or why it failed.
// "" when the run started.
function upkeepRunNote(exitCode, out, err) {
  var last = lastLine(out).replace(/^WARN /, "")
  if (exitCode !== 0)
    return String(err || "").trim() || last || "Could not start the run."
  return /: started on /.test(last) ? "" : last
}

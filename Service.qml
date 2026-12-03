import QtQuick
import Quickshell
import Quickshell.Io
import "Model.js" as Model

// The forks of the GitHub account and their switches. The engine owns GitHub, git and the config;
// this item runs it and exposes its last answer to the panel.
Item {
    id: root

    property bool ready: false
    property bool loading: false
    // The engine's answer: ok, logged-out, no-gh or error, with a message for the last three.
    property string status: ""
    property string message: ""
    property string login: ""
    property var savedForks: []
    readonly property var forks: Model.withSwitches(savedForks, switches)
    // The repos upkeep can look after, those the user can push to: the last `upkeep status --json` answer (null until
    // the Upkeep tab was shown), with the switches still on their way as flipped. Fork and repo slugs never meet, so both
    // lists share the switches.
    property var upkeep: null
    property bool upkeepWanted: false
    property bool upkeepQueued: false
    property string upkeepRunner: ""
    property string upkeepError: ""
    property string upkeepNote: ""
    property bool upkeepFailed: false
    // Upkeep's own schedule, agent and reviewer, as `upkeep status` says them, apart from the forks'; each has its notes.
    readonly property var upkeepSchedule: Model.upkeepScheduleOf(upkeep)
    readonly property var upkeepAgent: upkeep && upkeep.agent ? upkeep.agent : null
    readonly property var upkeepReview: upkeep && upkeep.review ? upkeep.review : null
    // An error answer (an unreadable config) holds neither, and its message is what to show instead of defaults.
    // A refresh that failed keeps the old answer, but its error is what to show then, not settings that may be stale.
    // An answer with a message of its own (GitHub logged out) still carries the local settings, which stay shown.
    property bool upkeepRefreshFailed: false
    readonly property bool upkeepSettingsReady: upkeep !== null && !!upkeep.schedule && !!upkeep.agent && !upkeepRefreshFailed
    // Counts the schedule and agent saves, asked and answered: a status read before the latest one is out of date.
    property int upkeepEdits: 0
    property int upkeepAskedAt: 0
    property string upkeepScheduleNote: ""
    property bool upkeepScheduleFailed: false
    property string upkeepAgentNote: ""
    property bool upkeepAgentFailed: false
    property bool upkeepAgentNoteForReview: false  // the note is the reviewer's, shown by its controls
    readonly property bool upkeepAgentSaving: (changing && changeTarget === "upkeep-agent" && changeRunner === runner)
        || changeQueue.some(function(c) { return c.target === "upkeep-agent" })
    property bool upkeepRolesWanted: false  // the upkeep settings were shown: its agent's models are listed too
    readonly property var upkeepRepos: upkeep && Array.isArray(upkeep.repos) ? Model.withSwitches(upkeep.repos, switches) : []
    property string error: ""
    property string syncingSlug: ""
    property string reviewActionNote: ""
    property string reviewActionNoteSlug: ""
    readonly property bool reviewActionSucceeded: dismissNoteTimer.running
    // Shared switches and sync schedule, with separate notes for each and for a fork's update command.
    property var settings: null
    property var syncSchedule: Model.scheduleOf(null)
    property string settingNote: ""
    property bool settingFailed: false
    property string forkNote: ""
    property bool forkFailed: false
    property string scheduleNote: ""
    property bool scheduleFailed: false
    // The agent: the choice a run makes, the presets installed and whose instructions are in use, as status said.
    property var agent: null
    property string agentNote: ""
    property bool agentFailed: false
    property bool agentNoteForReview: false  // the note is the reviewer's, shown by its controls
    readonly property bool agentSaving: (changing && changeTarget === "agent" && changeRunner === runner)
        || changeQueue.some(function(c) { return c.target === "agent" })
    // "Recommended fork conventions": the runner's switch, as its listings say, and this machine's harnesses with
    // whose omaintain-forks skill each holds, as `skills` answered (null until it has).
    property bool conventions: false
    property var skills: null
    // "Update my machines after a merge", for all forks: {enabled, folders (null for the usual places), searched}, as
    // status said (null until it has).
    property var updates: null
    property string updatesNote: ""
    property bool updatesFailed: false
    // "Other machines", kept updated over ssh: the tailnet's peers "Add a machine" offers (`machines --json --any-os`),
    // the machine being added or removed, and the one-line answer.
    property var peers: []
    property string otherBusy: ""
    property string otherNote: ""
    property bool otherFailed: false
    // On a machine whose runner is another one, this machine's own copies (its copies.json forks), which it updates
    // itself with `updates pull` each time it reads the runner's status; null on the runner.
    property var localCopies: null
    // The review of the agent's merge, for all forks: {enabled, agent, instructions}, as status said.
    property var review: null
    // The models and levels of each role's harness, by preset id ("listing" while asked), as `models --json` answered.
    // They are listed again each time the panel opens and for another runner, since harnesses change their lists.
    property var listings: ({})
    property var listingQueue: []
    property string listingRunner: ""
    // Bumped each time the listings are forgotten: an answer asked for before is not kept.
    property int listingRound: 0
    // The skill folders are brought in step with the switch when the widget loads, which is also after a plugin
    // update, each time the panel opens and when another runner is chosen: by the first listing after, which says
    // whether the switch is on. Off takes back the copies still recorded here, as on brings them.
    property bool skillsDue: false
    property string skillsNext: ""
    // Which control the change in flight came from, so that its answer shows beside it.
    property string changeTarget: ""
    property string changeRunner: ""
    property var changeCommand: []
    // Changes asked for while another command runs, run in order after it: a model then an effort picked fast both land.
    property var changeQueue: []
    property bool changing: false  // from its start to its answer: `running` turns true only once the process starts
    readonly property bool settingPending: (changing && changeTarget === "setting")
        || changeQueue.some(function(c) { return c.target === "setting" })
    property var pending: ({ exit: null, out: null, err: null })
    property var listing: ({ exit: null, out: null, err: null })
    // The runner the listing and the switch in flight were asked of: an answer that arrives after another machine was
    // chosen is not that machine's, and is dropped.
    property string listedRunner: ""
    property bool listedBeforeDismissal: false
    property string switchedRunner: ""
    property bool switchedUpkeep: false
    property var upkeepListing: ({ exit: null, out: null, err: null })
    // A switch flips at once and is saved behind it: the ones still to save, in order, the one being saved, and the
    // value each flipped fork shows until its last switch is saved.
    property var switchQueue: []
    property var switching: null
    property var switches: ({})
    // The last run's report, which the file watcher keeps current: the bar badge comes from it.
    property var report: null
    // The switches as the engine's config holds them, which the badge reads without a GitHub listing.
    property var configured: null
    readonly property var enabledSlugs: Model.enabledSlugs(configured)
    // The machine that runs the maintenance (panel.json): every command below is answered by it, the engine forwarding
    // them over ssh. Its status.json and config are not here, so the badge comes from its status, read when the panel
    // opens and once per run interval.
    property string runner: Model.LOCAL
    // The copy of a remote runner's instructions that `instructions edit` opened: each change to it is sent back.
    // Choosing a runner names none, so a copy opened before is no longer watched.
    property string editing: ""
    property string editingReview: ""
    property string editingUpkeep: ""
    property string editingUpkeepReview: ""
    // The copies edited, by their `instructions` flag ("" for the agent's), waiting to be sent one at a time.
    property var putWaiting: []
    readonly property bool remote: runner !== Model.LOCAL
    property int remoteBadge: 0
    property bool unreachable: false
    property double unreachableSince: 0
    // The machines that can run it, and the last word of choosing one.
    property var machines: []
    property string choosing: ""
    property string machineNote: ""
    property bool machineFailed: false
    readonly property string runnerName: Model.runnerName(machines, runner)
    readonly property int badgeCount: (remote ? remoteBadge : Model.badgeTotal(report, enabledSlugs)) + Model.needsYouCount(upkeep ? upkeep.repos : [])
    property bool detailedQueued: false
    readonly property int enabledCount: remote ? Model.enabledCount(forks) : enabledSlugs.length

    function reportPath() {
        var state = Quickshell.env("XDG_STATE_HOME") || (Quickshell.env("HOME") + "/.local/state");
        return state + "/omaintain/status.json";
    }

    function configPath() {
        var config = Quickshell.env("XDG_CONFIG_HOME") || (Quickshell.env("HOME") + "/.config");
        return config + "/omaintain/config.json";
    }

    function panelPath() {
        var config = Quickshell.env("XDG_CONFIG_HOME") || (Quickshell.env("HOME") + "/.config");
        return config + "/omaintain/panel.json";
    }

    function helperPath() {
        return decodeURIComponent(Qt.resolvedUrl("omaintain").toString().replace(/^file:\/\//, ""));
    }

    function initialize() {
        if (ready)
            return ;
        ready = true;
        skillsDue = true;
        refresh(remote);
    }

    // What is on show is the machine before's: it goes, so that a runner that can't be reached shows nothing of it.
    onRunnerChanged: {
        unreachable = false;
        remoteBadge = 0;
        skillsDue = true;
        savedForks = [];
        upkeep = null;
        upkeepError = "";
        upkeepRefreshFailed = false;
        upkeepNote = "";
        upkeepFailed = false;
        upkeepScheduleNote = "";
        upkeepScheduleFailed = false;
        upkeepAgentNote = "";
        upkeepAgentFailed = false;
        status = "";
        message = "";
        error = "";
        settingNote = "";
        settingFailed = false;
        dismissNoteTimer.stop();
        reviewActionNote = "";
        agent = null;
        review = null;
        agentNote = "";
        agentFailed = false;
        forgetListings();
        changeQueue = [];  // asked of the machine before
        switchQueue = [];
        switches = ({});
        refresh(true);
    }

    // The bar's first listing is light; the panel asks for the state of each fork, which reads GitHub. A detailed
    // ask that finds a listing or a switch in flight waits for it and runs when it ends, as the light one's answer
    // lacks that state.
    function refresh(detailed) {
        if (!ready)
            return ;
        if (detailed)
            pull();
        if (loading || listProcess.running || switchProcess.running || changing || settingProcess.running) {
            if (detailed)
                detailedQueued = true;
            return ;
        }
        detailedQueued = false;
        loading = true;
        listing = ({ exit: null, out: null, err: null });
        listedRunner = runner;
        listedBeforeDismissal = false;
        listProcess.command = [helperPath(), detailed ? "status" : "forks", "--json"];
        listProcess.running = true;
        if (detailed && upkeepWanted)
            loadUpkeep();
    }

    // The Upkeep tab lists the repos when it is first shown and on each refresh after, not live.
    function showUpkeep() {
        if (!ready)
            return ;
        upkeepWanted = true;
        if (upkeep === null)
            loadUpkeep();
    }

    function loadUpkeep() {
        if (upkeepProcess.running) {
            upkeepQueued = true;
            return ;
        }
        upkeepQueued = false;
        upkeepAskedAt = upkeepEdits;
        upkeepRunner = runner;
        upkeepListing = ({ exit: null, out: null, err: null });
        upkeepProcess.command = [helperPath(), "upkeep", "status", "--json"];
        upkeepProcess.running = true;
    }

    function upkeepListed(part, value) {
        upkeepListing[part] = value;
        if (upkeepListing.exit === null || upkeepListing.out === null || upkeepListing.err === null)
            return ;
        const answer = upkeepListing;
        upkeepListing = ({ exit: null, out: null, err: null });
        if (upkeepRunner === runner)
            applyUpkeep(answer.out, answer.err);
        if (upkeepQueued)
            Qt.callLater(function() { root.loadUpkeep() });
    }

    // The changes not yet saved, the one running first: what an answer read before them must not flip back.
    function pendingChanges() {
        const running = changing ? [{ target: changeTarget, command: changeCommand }] : [];
        return running.concat(changeQueue);
    }

    function applyUpkeep(raw, err) {
        try {
            const data = JSON.parse(String(raw));
            if (typeof data.state !== "string" || !Array.isArray(data.repos))
                throw new Error("not a list of repos");
            const current = upkeep !== null && upkeep.schedule && upkeep.agent ? upkeep : null;
            const outdated = upkeepAskedAt !== upkeepEdits && current !== null;
            const schedule = outdated ? current.schedule : data.schedule;
            upkeep = Object.assign({}, data, outdated ? { schedule: schedule, agent: current.agent, review: current.review } : {},
                                   schedule ? { schedule: Model.withQueuedSchedule(schedule, pendingChanges()) } : {});
            upkeepRefreshFailed = false;
            upkeepError = data.state === "ok" ? "" : String(data.message || "");
        } catch (failure) {
            upkeepRefreshFailed = true;
            upkeepError = String(err || "").trim() || "Could not read the list of repos.";
        }
    }

    // Exit and the two streams arrive in no fixed order: the listing is applied once all three are in, so that an
    // unreachable runner's words on stderr are there when stdout turns out empty.
    function listed(part, value) {
        listing[part] = value;
        if (listing.exit === null || listing.out === null || listing.err === null)
            return ;
        const answer = listing;
        listing = ({ exit: null, out: null, err: null });
        loading = false;
        if (listedRunner === runner && !listedBeforeDismissal)
            apply(answer.out, answer.err);
        Qt.callLater(function() { root.nextChange() });
        if (detailedQueued)
            Qt.callLater(function() { root.refresh(true) });
    }

    function apply(raw, err) {
        try {
            var data = JSON.parse(String(raw));
            if (typeof data.state !== "string" || !Array.isArray(data.forks))
                throw new Error("not a list of forks");
            status = data.state;
            message = String(data.message || "");
            login = String(data.login || "");
            savedForks = Model.keepState(savedForks, data.forks);
            if (data.settings !== undefined && !settingPending)  // one flipped since shows as flipped
                settings = data.settings;
            if (data.schedule !== undefined)
                syncSchedule = Model.scheduleOf(data.schedule);
            if (data.agent !== undefined)
                agent = data.agent;
            if (data.review !== undefined)
                review = data.review;
            if (data.updates !== undefined)
                updates = data.updates;
            if (typeof data.conventions === "boolean") {
                conventions = data.conventions;
                if (skillsDue) {
                    skillsDue = false;
                    tendSkills(conventions ? "install" : "remove");
                }
            }
            if (remote && typeof data.needsYouTotal === "number")
                remoteBadge = data.needsYouTotal;
            unreachable = false;
            error = "";
        } catch (failure) {
            let words = String(err || "").trim();
            // An unreachable runner keeps its last answer on show, grayed, with since when.
            if (remote && Model.isUnreachable(words)) {
                if (!unreachable)
                    unreachableSince = Date.now();
                unreachable = true;
                return ;
            }
            error = words || "Could not read the list of forks.";
        }
    }

    // The switch flips at once; the engine saves the switches one after another, and a refused one flips back.
    function setEnabled(slug, on) {
        if (!ready)
            return ;
        error = "";
        const flipped = Object.assign({}, switches);
        flipped[slug] = on;
        switches = flipped;
        switchQueue = switchQueue.concat([{ slug: slug, on: on, upkeep: false }]);
        nextSwitch();
    }

    // A repo's upkeep goes on and off through the queue the fork switches use, so the switches stay in click order.
    function setUpkeep(slug, on) {
        if (!ready)
            return ;
        upkeepNote = "";
        upkeepFailed = false;
        const flipped = Object.assign({}, switches);
        flipped[slug] = on;
        switches = flipped;
        switchQueue = switchQueue.concat([{ slug: slug, on: on, upkeep: true }]);
        nextSwitch();
    }

    // "Merge when checks pass" flips at once and is saved behind it; the listing read after it has what the engine kept.
    function setUpkeepMerge(slug, on) {
        if (upkeep === null)
            return ;
        upkeep = Object.assign({}, upkeep, { repos: upkeep.repos.map(function(repo) {
            return repo.slug === slug ? Object.assign({}, repo, { merge: on }) : repo;
        }) });
        change(["upkeep", "merge", slug, on ? "on" : "off"], "upkeep");
    }

    // The run outlives the shell, as a fork's does. It waits while the repo's agent is at work.
    function canRunUpkeep(slug) {
        const repo = Model.forkOf(upkeepRepos, slug);
        return ready && syncingSlug === "" && !syncProcess.running && !settingPending && !settingFailed
            && !(slug in switches) && !(changing && changeTarget === "upkeep")
            && !changeQueue.some(function(c) { return c.target === "upkeep" })
            && repo.enabled === true && !Model.upkeepActive(repo);
    }

    function runUpkeep(slug) {
        if (canRunUpkeep(slug))
            startSyncCommand(slug, ["upkeep", "run", "--repo", slug, "--now"], "");
    }

    function nextSwitch() {
        // Enabling a fork can start its timer: save the global settings before the run can read them.
        if (switching !== null || switchQueue.length === 0 || settingPending)
            return ;
        switching = switchQueue[0];
        switchQueue = switchQueue.slice(1);
        switchedRunner = runner;
        switchedUpkeep = switching.upkeep;
        switchProcess.command = switching.upkeep ? [helperPath(), "upkeep", switching.on ? "on" : "off", switching.slug]
            : [helperPath(), switching.on ? "enable" : "disable", switching.slug];
        switchProcess.running = true;
    }

    function switched(exitCode, words) {
        const done = switching;
        switching = null;
        if (switchedRunner === runner) {
            if (exitCode === 0) {
                const saved = {};
                saved[done.slug] = done.on;
                if (done.upkeep) {
                    if (upkeep !== null)
                        upkeep = Object.assign({}, upkeep, { repos: Model.withSwitches(upkeep.repos, saved) });
                } else {
                    savedForks = Model.withSwitches(savedForks, saved);
                }
            } else if (done.upkeep) {
                upkeepNote = words || "Could not change the switch.";
                upkeepFailed = true;
            } else {
                error = words || "Could not change the switch.";
            }
        }
        const later = switchQueue.some(function(next) { return next.slug === done.slug; });
        if (!later) {
            const left = Object.assign({}, switches);
            delete left[done.slug];
            switches = left;
        }
        Qt.callLater(root.continueChanges);
    }

    // A refused setting must not let a new fork run with the old one. Disabling forks is still safe.
    function cancelEnables() {
        const kept = switchQueue.filter(function(next) { return !next.on; });
        if (kept.length === switchQueue.length)
            return false;
        const left = {};
        for (const next of kept)
            left[next.slug] = false;
        switchQueue = kept;
        switches = left;
        return true;
    }

    function continueChanges() {
        nextSwitch();
        nextChange();
        // Read the state of a fork just switched on once the queued changes are saved.
        if (switching === null && switchQueue.length === 0 && !changing && changeQueue.length === 0)
            refresh(true);
    }

    // A change asks the engine, which checks it; its answer or its one-line reason is shown as it comes.
    function change(command, target) {
        if (!ready)
            return ;
        if (target === "upkeep-schedule" || target === "upkeep-agent")
            upkeepEdits += 1;
        changeQueue = changeQueue.concat([{ command: command, target: target }]);
        nextChange();
    }

    function nextChange() {
        if (!ready || changeQueue.length === 0 || changing || settingProcess.running
                || switching !== null || switchProcess.running || loading || listProcess.running)
            return ;
        const command = changeQueue[0].command;
        const target = changeQueue[0].target;
        changeTarget = target;
        changeRunner = runner;
        changeCommand = command;
        changing = true;
        changeQueue = changeQueue.slice(1);
        pending = ({ exit: null, out: null, err: null });
        note(target, { failed: false, note: "" });
        settingProcess.command = [helperPath()].concat(command);
        settingProcess.running = true;
    }

    function settled(part, value) {
        pending[part] = value;
        if (pending.exit === null || pending.out === null || pending.err === null)
            return ;
        let answer = Model.changeAnswer(pending.exit, pending.out, pending.err);
        pending = ({ exit: null, out: null, err: null });
        if (changeRunner !== runner) {
            changing = false;
            Qt.callLater(root.continueChanges);
            return ;
        }
        if (answer.failed) {
            // The same control's later changes were picked against the refused one: drop them, say so, and keep its
            // reason on show. Other controls' changes go on.
            const kept = changeQueue.filter(function(c) { return c.target !== changeTarget });
            if (kept.length < changeQueue.length)
                answer = { failed: true, note: answer.note + " (the changes after it were not made)" };
            changeQueue = kept;
            if (changeTarget === "setting" && cancelEnables())
                answer.note += "\nQueued forks were not switched on.";
        }
        note(changeTarget, answer);
        if (!answer.failed && answer.settings)
            settings = Model.withQueued(answer.settings, changeQueue);
        if (!answer.failed && typeof answer.conventions === "boolean")
            tendSkills(answer.conventions ? "install" : "remove");
        changing = false;
        Qt.callLater(root.continueChanges);
    }

    function note(target, answer) {
        if (target === "schedule") {
            scheduleNote = answer.note;
            scheduleFailed = answer.failed;
            if (answer.schedule)
                syncSchedule = Model.scheduleOf(answer.schedule);
        } else if (target === "updates") {
            updatesNote = answer.note;
            updatesFailed = answer.failed;
        } else if (target === "agent") {
            if (answer.agent)
                agent = answer.agent;
            if (answer.review)
                review = Model.reviewAfterSave(answer.review, review, agent);
            if (typeof answer.conventions === "boolean")
                conventions = answer.conventions;
            roleNote(false, answer.note, answer.failed, Model.reviewSave(changeCommand));
        } else if (target === "upkeep") {
            upkeepNote = answer.note;
            upkeepFailed = answer.failed;
        } else if (target === "upkeep-schedule") {
            upkeepEdits += 1;
            upkeepScheduleNote = answer.note;
            upkeepScheduleFailed = answer.failed;
            if (answer.failed)
                loadUpkeep();  // what the click showed was not saved: read what the engine kept
            else if (answer.upkeepSchedule && upkeep !== null)
                upkeep = Object.assign({}, upkeep, { schedule: Model.withQueuedSchedule(answer.upkeepSchedule, changeQueue) });
        } else if (target === "upkeep-agent") {
            upkeepEdits += 1;
            roleNote(true, answer.note, answer.failed, Model.reviewSave(changeCommand));
            if (answer.agent && upkeep !== null)
                upkeep = Object.assign({}, upkeep, { agent: answer.agent });
            if (answer.upkeepReview && upkeep !== null)
                upkeep = Object.assign({}, upkeep, { review: answer.upkeepReview });
        } else if (target === "fork") {
            forkNote = answer.note;
            forkFailed = answer.failed;
        } else {
            settingNote = answer.note;
            settingFailed = answer.failed;
        }
    }

    // A setting flips at once, as a fork's switch does, and is saved behind it; a refused one comes back with the
    // status read after it.
    function setSetting(name, on) {
        const flipped = Object.assign({}, settings);
        flipped[name] = on;
        settings = flipped;
        change(["set", name, on ? "on" : "off"], "setting");
    }

    // A fork's own switch flips at once too; the status read after its save has what the engine kept.
    function setForkSetting(slug, row, on) {
        savedForks = savedForks.map(function(fork) {
            const flipped = {};
            flipped[row.key] = on;
            return fork.slug === slug ? Object.assign({}, fork, flipped) : fork;
        });
        change(["set", slug, row.name, on ? "on" : "off"], "fork");
    }

    function setCheckCommand(slug, command) {
        change(["set", slug, "check-command", command.trim() === "" ? "none" : command.trim()], "fork");
    }

    // An empty command runs nothing after an update.
    function setUpdateCommand(slug, command) {
        change(["set", slug, "update-command", command.trim() === "" ? "none" : command.trim()], "fork");
    }

    function setUpdates(on) {
        change(["updates", on ? "on" : "off"], "updates");
    }

    // Empty restores the usual places.
    function setFolders(text) {
        change(["updates", "folders"].concat(Model.foldersOf(text)), "updates");
    }

    function setSchedule(field, value) {
        change(["set-schedule", "--" + field, String(value)], "schedule");
    }

    // The weekday chips and the hour flip at once and are saved behind it; a refused save is read back. The last day
    // chosen can't be cleared, and a set already saved is not sent again.
    function setUpkeepWeekdays(days) {
        if (upkeep === null || days.length === 0 || days.join(",") === upkeepSchedule.weekdays.join(","))
            return ;
        upkeep = Object.assign({}, upkeep, { schedule: Object.assign({}, upkeepSchedule, { weekdays: days }) });
        change(["upkeep", "schedule", "--weekdays", days.join(",")], "upkeep-schedule");
    }

    function setUpkeepHour(hour) {
        if (upkeep === null || Number(hour) === upkeepSchedule.hour)
            return ;
        upkeep = Object.assign({}, upkeep, { schedule: Object.assign({}, upkeepSchedule, { hour: Number(hour) }) });
        change(["upkeep", "schedule", "--hour", String(hour)], "upkeep-schedule");
    }

    // The agent and reviewer settings below are the forks', or with `forUpkeep` upkeep's own (`upkeep agent|review`).
    function roleCommand(forReview, forUpkeep) {
        return forUpkeep ? ["upkeep", forReview ? "review" : "agent"] : [forReview ? "set-review" : "set-agent"];
    }

    function roleChange(forReview, forUpkeep, args) {
        change(roleCommand(forReview, forUpkeep).concat(args), forUpkeep ? "upkeep-agent" : "agent");
    }

    function agentSaveText(forReview, field, forUpkeep) {
        const target = forUpkeep ? "upkeep-agent" : "agent";
        if (changing && changeTarget === target && changeRunner === runner) {
            const active = Model.agentSaveLabel(changeCommand, forReview, field);
            if (active !== "")
                return active;
        }
        for (const item of changeQueue) {
            if (item.target !== target)
                continue;
            const queued = Model.agentSaveLabel(item.command, forReview, field);
            if (queued !== "")
                return queued;
        }
        return "";
    }

    function setAgent(id, forUpkeep) {
        roleChange(false, forUpkeep, [id]);
    }

    function setCustomAgent(command, forUpkeep) {
        roleChange(false, forUpkeep, ["--custom", command]);
    }

    // The switch is the runner's; the skill's copies are this machine's, made once the runner saved the switch on
    // and taken back once it saved it off.
    // The forks' review switch (upkeep's review is always on) and the reviewer ("same" is the agent).
    function setReview(on) {
        change(["set-review", on ? "on" : "off"], "agent");
    }

    function setReviewer(id, forUpkeep) {
        roleChange(true, forUpkeep, ["--agent", id]);
    }

    function setCustomReviewer(command, forUpkeep) {
        roleChange(true, forUpkeep, ["--custom", command]);
    }

    // A role's model or effort, "default" for the harness's own; the engine drops an effort the new model doesn't take.
    function setTuning(forReview, flag, value, forUpkeep) {
        roleChange(forReview, forUpkeep, [flag, value === "" ? Model.DEFAULT : value]);
    }

    onAgentChanged: if (agent !== null) listRoles()
    onReviewChanged: if (review !== null) listRoles()
    onUpkeepAgentChanged: if (upkeepRolesWanted && upkeepAgent !== null) listRoles()
    onUpkeepReviewChanged: if (upkeepRolesWanted && upkeepReview !== null) listRoles()

    function forgetListings() {
        upkeepRolesWanted = false;
        listings = ({});
        listingQueue = [];
        listingRound++;
    }

    // Upkeep's harness is listed once its settings are shown, not with the repos.
    function showUpkeepSettings() {
        upkeepRolesWanted = true;
        listRoles();
    }

    // Each role's harness is listed once, one listing at a time.
    function listRoles() {
        var copy = Object.assign({}, listings);
        var roles = [Model.tuningOf(agent, review, false), Model.tuningOf(agent, review, true)];
        if (upkeepRolesWanted)
            roles.push(Model.tuningOf(upkeepAgent, upkeepReview, false), Model.tuningOf(upkeepAgent, upkeepReview, true));
        roles.forEach(function(role) {
            if (role && role.preset !== "" && copy[role.preset] === undefined) {
                copy[role.preset] = "listing";
                listingQueue = listingQueue.concat([role.preset]);
            }
        });
        listings = copy;
        nextListing();
    }

    function nextListing() {
        if (!ready || modelsProcess.running || modelsProcess.waiting || listingQueue.length === 0)
            return ;
        modelsProcess.preset = listingQueue[0];
        listingQueue = listingQueue.slice(1);
        listingRunner = runner;
        modelsProcess.round = listingRound;
        modelsProcess.waiting = true;
        modelsProcess.command = [helperPath(), "models", "--json", modelsProcess.preset];
        modelsProcess.running = true;
    }

    function setConventions(on) {
        change(["set-conventions", on ? "on" : "off"], "agent");
    }

    // `skills install|remove|status` here, answered with the state of each harness. One asked for while another
    // runs waits for it, the last one asked winning.
    function tendSkills(action) {
        if (skillsProcess.running) {
            skillsNext = action;
            return ;
        }
        skillsNext = "";
        skillsProcess.command = [helperPath(), "skills", action, "--json"];
        skillsProcess.running = true;
    }

    // Edit opens the user's copy (made from the shipped file at first) in their editor; reset removes it. With
    // `forReview` these are the reviewer's instructions, and with `forUpkeep` too upkeep's reviewer's.
    function instructions(action, forReview, forUpkeep) {
        if (!ready || instructionsProcess.running)
            return ;
        roleNote(!!forUpkeep, "", false, !!forReview);
        instructionsProcess.forUpkeep = !!forUpkeep;
        instructionsProcess.forReview = !!forReview;
        instructionsProcess.command = [helperPath(), "instructions", action].concat(instructionsFlags(forReview, forUpkeep));
        instructionsProcess.running = true;
    }

    function putLater(flag) {
        if (putWaiting.indexOf(flag) < 0)
            putWaiting = putWaiting.concat([flag]);
        putTimer.restart();
    }

    function instructionsFlags(forReview, forUpkeep) {
        const flag = forUpkeep ? (forReview ? "--upkeep-review" : "--upkeep") : (forReview ? "--review" : "");
        return flag ? [flag] : [];
    }

    function roleNote(forUpkeep, text, failed, forReview) {
        if (forUpkeep) {
            upkeepAgentNote = text;
            upkeepAgentFailed = failed;
            upkeepAgentNoteForReview = forReview;
        } else {
            agentNote = text;
            agentFailed = failed;
            agentNoteForReview = forReview;
        }
    }

    function canSync(slug) {
        // The run reads saved settings; it must not act on a setting the user tried to change.
        return ready && syncingSlug === "" && !syncProcess.running && !settingPending && !settingFailed
            && !(slug in switches) && Model.forkOf(savedForks, slug).enabled;
    }

    function canManageReview(slug, forUpkeep) {
        if (forUpkeep)
            return !unreachable && !upkeepAgentSaving && canRunUpkeep(slug) && Model.upkeepStopped(Model.forkOf(upkeepRepos, slug));
        return !unreachable && canSync(slug) && !agentSaving && Model.stoppedReview(Model.forkOf(savedForks, slug));
    }

    function reviewActionFor(slug, forUpkeep) {
        return slug !== "" && slug === syncingSlug && syncProcess.targetRunner === runner && syncProcess.upkeepRun === !!forUpkeep
            ? syncProcess.reviewAction : "";
    }

    function reviewActionLabel(action, slug, forUpkeep) {
        const pending = reviewActionFor(slug, forUpkeep) === action;
        return action === "retry" ? (pending ? "Retrying…" : "Retry") : (pending ? "Dismissing…" : "Dismiss");
    }

    function actOnReview(action, slug, forUpkeep) {
        if ((action !== "retry" && action !== "dismiss") || !canManageReview(slug, forUpkeep))
            return ;
        if (forUpkeep) {
            upkeepNote = "";
            upkeepFailed = false;
            startSyncCommand(slug, ["upkeep", action, slug], action);
        } else {
            dismissNoteTimer.stop();
            reviewActionNote = "";
            startSyncCommand(slug, [action, slug], action);
        }
    }

    // One fork now, whatever the week says. The run outlives the shell (setsid); the row refreshes when it ends.
    function syncNow(slug) {
        if (canSync(slug))
            startSyncCommand(slug, ["run", "--fork", slug, "--now"], "");
    }

    function startSyncCommand(slug, args, reviewAction) {
        syncProcess.reviewAction = reviewAction;
        syncProcess.targetRunner = runner;
        syncProcess.upkeepRun = args[0] === "upkeep";
        syncingSlug = slug;
        syncProcess.result = ({ exit: null, out: null, err: null });
        syncProcess.command = ["setsid", "-w", helperPath()].concat(args);
        syncProcess.running = true;
    }

    function syncAnswer(part, value) {
        const result = syncProcess.result;
        result[part] = value;
        if (result.exit === null || result.out === null || result.err === null)
            return ;
        const action = reviewActionFor(syncingSlug, syncProcess.upkeepRun);
        if (syncProcess.upkeepRun && syncProcess.targetRunner === runner) {  // not on another runner's tab
            upkeepNote = action === "" ? Model.upkeepRunNote(result.exit, result.out, result.err)
                : result.exit === 0 ? "" : result.err.trim().replace(/^WARN /, "") || "Could not update upkeep.";
            upkeepFailed = upkeepNote !== "";
        } else if (action !== "") {
            reviewAnswered(action, syncingSlug, result);
        }
        syncingSlug = "";
        refresh(true);
    }

    function reviewAnswered(action, slug, result) {
        reviewActionNoteSlug = slug;
        const last = Model.lastLine(result.out);
        if (result.exit !== 0)
            reviewActionNote = result.err.trim() || last.replace(/^WARN /, "") || "Could not update the review.";
        else if (last === "another run is going")
            reviewActionNote = "Another run is going.";
        else if (action === "dismiss")
            showDismissal(slug);
    }

    function showDismissal(slug) {
        // A status asked for before dismissal can still carry the old review. Read it again instead.
        listedBeforeDismissal = loading;
        savedForks = savedForks.map(function(fork) {
            if (fork.slug !== slug || !Model.stoppedReview(fork))
                return fork;
            return Object.assign({}, fork, { review: null, agent: null,
                needsYou: (fork.needsYou || []).filter(function(need) { return need.kind !== "review"; }) });
        });
        reviewActionNote = slug + ": Review dismissed.";
        dismissNoteTimer.restart();
    }

    Timer {
        id: dismissNoteTimer
        interval: 5000
        onTriggered: root.reviewActionNote = ""
    }

    // The log is on the runner: a remote one's opens in a terminal over ssh. Model.agentLog let only plain path
    // characters through, so ssh's joining of its words can't change it.
    function openLog(path) {
        if (remote && Model.validTarget(runner))
            Quickshell.execDetached(["omarchy-launch-terminal", "ssh", "-t", "--", runner, "less", "+G", path]);
        else if (!remote)
            Quickshell.execDetached(["omarchy-launch-editor", path]);
    }

    // The runner's job done with this machine's copies, as its status is read: at start, on opening, once per interval.
    function pull() {
        if (!remote || pullProcess.running)
            return ;
        pullProcess.command = [helperPath(), "updates", "pull"];
        pullProcess.running = true;
    }

    function copiesPath() {
        var state = Quickshell.env("XDG_STATE_HOME") || (Quickshell.env("HOME") + "/.local/state");
        return state + "/omaintain/copies.json";
    }

    function loadPeers() {
        if (!ready || peersProcess.running)
            return ;
        peersProcess.command = [helperPath(), "machines", "--json", "--any-os"];
        peersProcess.running = true;
    }

    // `updates add` checks the machine over ssh and updates its copies at once; `updates remove` takes it out.
    function changeMachine(action, target) {
        if (!ready || otherProcess.running || !Model.validTarget(target))
            return ;
        otherBusy = target;
        otherFailed = false;
        otherNote = action === "add" ? "Checking " + target + " and updating its copies…" : "Removing " + target + "…";
        otherProcess.command = [helperPath(), "updates", action, target];
        otherProcess.running = true;
    }

    function loadMachines() {
        if (!ready || machinesProcess.running)
            return ;
        machinesProcess.command = [helperPath(), "machines", "--json"];
        machinesProcess.running = true;
    }

    // `runner use` checks the machine, sets it up and moves the timer there; its last line is the answer.
    function chooseRunner(target) {
        if (!ready || runnerProcess.running || target === "")
            return ;
        choosing = target;
        machineFailed = false;
        machineNote = "Setting up " + target + "…";
        runnerProcess.command = [helperPath(), "runner", "use", target];
        runnerProcess.running = true;
    }

    // gh signs in on the machine that runs the maintenance.
    function signIn() {
        if (remote && Model.validTarget(runner))
            Quickshell.execDetached(["omarchy-launch-terminal", "ssh", "-t", "--", runner, "gh", "auth", "login"]);
        else if (!remote)
            Quickshell.execDetached(["omarchy-launch-terminal", "gh", "auth", "login"]);
    }

    visible: false

    FileView {
        path: root.panelPath()
        watchChanges: true
        printErrors: false
        onFileChanged: reload()
        onLoaded: {
            var panel = null;
            try {
                panel = JSON.parse(text());
            } catch (failure) {
            }
            root.runner = Model.runnerOf(panel);
            root.editing = Model.editingOf(panel);
            root.editingReview = Model.editingOf(panel, true);
            root.editingUpkeep = Model.editingOf(panel, "upkeep");
            root.editingUpkeepReview = Model.editingOf(panel, "upkeep-review");
        }
        onLoadFailed: {
            root.runner = Model.LOCAL;
            root.editing = "";
            root.editingReview = "";
            root.editingUpkeep = "";
            root.editingUpkeepReview = "";
        }
    }

    FileView {
        path: root.remote ? root.copiesPath() : ""
        watchChanges: true
        printErrors: false
        onFileChanged: reload()
        onLoaded: {
            try {
                var held = JSON.parse(text());
                root.localCopies = held && typeof held.forks === "object" && held.forks !== null ? held.forks : ({});
            } catch (failure) {
                root.localCopies = ({});
            }
        }
        onLoadFailed: root.localCopies = root.remote ? ({}) : null
        onPathChanged: if (path === "") root.localCopies = null
    }

    Process {
        id: pullProcess

        running: false
        command: []
    }

    Process {
        id: peersProcess

        running: false
        command: []

        stdout: StdioCollector {
            waitForEnd: true
            onStreamFinished: {
                try {
                    let found = JSON.parse(text);
                    if (Array.isArray(found))
                        root.peers = found;
                } catch (failure) {
                }
            }
        }
    }

    Process {
        id: otherProcess

        running: false
        command: []
        onExited: function(exitCode) {
            root.otherFailed = exitCode !== 0;
            root.otherNote = Model.lastLine(exitCode === 0 ? otherOut.text : otherErrors.text)
                || (exitCode === 0 ? "" : "Could not change " + root.otherBusy + ".");
            root.otherBusy = "";
            Qt.callLater(function() { root.refresh(true) });
        }

        stdout: StdioCollector {
            id: otherOut

            waitForEnd: true
        }

        stderr: StdioCollector {
            id: otherErrors

            waitForEnd: true
        }
    }

    // A remote runner's badge, read again once per run interval.
    Timer {
        interval: 3600000
        running: root.ready && root.remote
        repeat: true
        onTriggered: root.refresh(true)
    }

    FileView {
        path: root.editing
        watchChanges: true
        printErrors: false
        onFileChanged: {
            reload();
            root.putLater("");
        }
    }

    FileView {
        path: root.editingReview
        watchChanges: true
        printErrors: false
        onFileChanged: {
            reload();
            root.putLater("--review");
        }
    }

    FileView {
        path: root.editingUpkeep
        watchChanges: true
        printErrors: false
        onFileChanged: {
            reload();
            root.putLater("--upkeep");
        }
    }

    FileView {
        path: root.editingUpkeepReview
        watchChanges: true
        printErrors: false
        onFileChanged: {
            reload();
            root.putLater("--upkeep-review");
        }
    }

    // An editor saves in a burst of writes: the last one is sent. The engine reads the copy itself and sends it only
    // while it is still the one open for the runner.
    Timer {
        id: putTimer

        interval: 500
        onTriggered: {
            if (putProcess.running) {
                restart();
                return ;
            }
            if (root.putWaiting.length === 0)
                return ;
            const flag = root.putWaiting[0];
            root.putWaiting = root.putWaiting.slice(1);
            putProcess.forUpkeep = flag.startsWith("--upkeep");
            putProcess.forReview = flag.endsWith("review");
            putProcess.command = [root.helperPath(), "instructions", "put", "--edited"].concat(flag ? [flag] : []);
            putProcess.running = true;
        }
    }

    Process {
        id: putProcess

        property bool forUpkeep: false
        property bool forReview: false

        running: false
        command: []
        onExited: function(exitCode) {
            if (exitCode !== 0)
                root.roleNote(forUpkeep, String(putErrors.text || "").trim() || "Could not send the instructions to " + root.runnerName + ".", true, forReview);
            else
                Qt.callLater(function() { root.refresh(true) });
            if (root.putWaiting.length > 0)
                putTimer.restart();
        }

        stderr: StdioCollector {
            id: putErrors

            waitForEnd: true
        }
    }

    Process {
        id: machinesProcess

        running: false
        command: []

        stdout: StdioCollector {
            waitForEnd: true
            onStreamFinished: {
                try {
                    let found = JSON.parse(text);
                    if (Array.isArray(found))
                        root.machines = found;
                } catch (failure) {
                }
            }
        }
    }

    Process {
        id: runnerProcess

        running: false
        command: []
        onExited: function(exitCode) {
            root.machineFailed = exitCode !== 0;
            root.machineNote = Model.lastLine(exitCode === 0 ? runnerOut.text : runnerErrors.text)
                || (exitCode === 0 ? "" : "Could not set up " + root.choosing + ".");
            root.choosing = "";
            Qt.callLater(function() { root.refresh(true) });
        }

        stdout: StdioCollector {
            id: runnerOut

            waitForEnd: true
        }

        stderr: StdioCollector {
            id: runnerErrors

            waitForEnd: true
        }
    }

    FileView {
        path: root.configPath()
        watchChanges: true
        printErrors: false
        onFileChanged: reload()
        onLoaded: {
            try {
                root.configured = JSON.parse(text());
            } catch (failure) {
                root.configured = null;
            }
        }
        onLoadFailed: root.configured = null
    }

    FileView {
        path: root.reportPath()
        watchChanges: true
        printErrors: false
        onFileChanged: reload()
        onLoaded: {
            try {
                root.report = JSON.parse(text());
            } catch (failure) {
                root.report = null;
            }
        }
        onLoadFailed: root.report = null
    }

    Process {
        id: syncProcess

        property string reviewAction: ""
        property string targetRunner: ""
        property bool upkeepRun: false
        property var result: ({ exit: null, out: null, err: null })
        running: false
        command: []
        onExited: function(exitCode) { root.syncAnswer("exit", exitCode); }
        stdout: StdioCollector { onStreamFinished: root.syncAnswer("out", text) }
        stderr: StdioCollector { onStreamFinished: root.syncAnswer("err", text) }
    }

    Process {
        id: listProcess

        running: false
        command: []
        onExited: function(exitCode) {
            root.listed("exit", exitCode);
        }

        stdout: StdioCollector {
            waitForEnd: true
            onStreamFinished: root.listed("out", text)
        }

        stderr: StdioCollector {
            waitForEnd: true
            onStreamFinished: root.listed("err", text)
        }
    }

    Process {
        id: upkeepProcess

        running: false
        command: []
        onExited: function(exitCode) { root.upkeepListed("exit", exitCode); }
        stdout: StdioCollector {
            waitForEnd: true
            onStreamFinished: root.upkeepListed("out", text)
        }

        stderr: StdioCollector {
            waitForEnd: true
            onStreamFinished: root.upkeepListed("err", text)
        }
    }

    Process {
        id: switchProcess

        running: false
        command: []
        onExited: function(exitCode) {
            root.switched(exitCode, String(switchErrors.text || "").trim());
        }

        stdout: StdioCollector {
            waitForEnd: true
            onStreamFinished: if (text.trim() !== "" && !root.switchedUpkeep && root.switchedRunner === root.runner) root.apply(text, "")
        }

        stderr: StdioCollector {
            id: switchErrors

            waitForEnd: true
        }
    }

    Process {
        id: instructionsProcess

        property bool forUpkeep: false
        property bool forReview: false

        running: false
        command: []
        onExited: function(exitCode) {
            if (exitCode !== 0)
                root.roleNote(forUpkeep, String(instructionsErrors.text || "").trim() || "Could not change the instructions.", true, forReview);
            Qt.callLater(function() { root.refresh(true) });
        }

        stdout: StdioCollector {
            waitForEnd: true
            onStreamFinished: {
                var path = text.trim();
                if (path.startsWith("/") && path.indexOf("\n") < 0)
                    Quickshell.execDetached(["omarchy-launch-editor", path]);
            }
        }

        stderr: StdioCollector {
            id: instructionsErrors

            waitForEnd: true
        }
    }

    Process {
        id: skillsProcess

        running: false
        command: []
        onExited: function(exitCode) {
            if (exitCode !== 0) {
                root.roleNote(false, String(skillsErrors.text || "").trim() || "Could not reach the skill folders.", true, false);
            }
            if (root.skillsNext !== "")
                Qt.callLater(function() { root.tendSkills(root.skillsNext) });
        }

        stdout: StdioCollector {
            waitForEnd: true
            onStreamFinished: if (text.trim() !== "") root.skills = Model.skillsOf(text)
        }

        stderr: StdioCollector {
            id: skillsErrors

            waitForEnd: true
        }
    }

    Process {
        id: modelsProcess

        property string preset: ""
        property int round: 0
        property bool waiting: false // until its answer is read, which may come after it exits

        running: false
        command: []
        onExited: Qt.callLater(function() { root.nextListing() })

        stdout: StdioCollector {
            waitForEnd: true
            onStreamFinished: {
                if (root.listingRunner === root.runner && modelsProcess.round === root.listingRound && root.listings[modelsProcess.preset] === "listing") {
                    var copy = Object.assign({}, root.listings);
                    copy[modelsProcess.preset] = Model.listingOf(text);
                    root.listings = copy;
                }
                modelsProcess.waiting = false;
                Qt.callLater(function() { root.nextListing() });
            }
        }
    }

    Process {
        id: settingProcess

        running: false
        command: []
        // Exit and the two streams arrive in no fixed order: the answer is chosen once all three are in, and a
        // failure (the exit code, or the engine's words on stderr) wins over the saved values on stdout.
        onExited: function(exitCode) {
            root.settled("exit", exitCode);
        }

        stdout: StdioCollector {
            waitForEnd: true
            onStreamFinished: root.settled("out", text)
        }

        stderr: StdioCollector {
            waitForEnd: true
            onStreamFinished: root.settled("err", text)
        }
    }
}

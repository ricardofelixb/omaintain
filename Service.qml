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
    property var forks: []
    property string error: ""
    property string busySlug: ""
    property string syncingSlug: ""
    // The settings card that is open (a fork's slug), the cadence, and the engine's last word on a change.
    property string settingsSlug: ""
    property var cadence: Model.cadenceOf(null)
    property string settingNote: ""
    property bool settingFailed: false
    property string cadenceNote: ""
    property bool cadenceFailed: false
    // The agent: the choice a run makes, the presets installed and whose instructions are in use, as status said.
    property var agent: null
    property string agentNote: ""
    property bool agentFailed: false
    // Which control the change in flight came from (setting, cadence or agent), so that its answer shows beside it.
    property string changeTarget: ""
    property var pending: ({ exit: null, out: null, err: null })
    // The last run's report, which the file watcher keeps current: the bar badge comes from it.
    property var report: null
    // The switches as the engine's config holds them, which the badge reads without a GitHub listing.
    property var configured: null
    readonly property var enabledSlugs: Model.enabledSlugs(configured)
    readonly property int badgeCount: Model.badgeTotal(report, enabledSlugs)
    property bool runStarted: false
    property bool detailedQueued: false
    readonly property int enabledCount: enabledSlugs.length

    function reportPath() {
        var state = Quickshell.env("XDG_STATE_HOME") || (Quickshell.env("HOME") + "/.local/state");
        return state + "/omarchy-fork-maintenance/status.json";
    }

    function configPath() {
        var config = Quickshell.env("XDG_CONFIG_HOME") || (Quickshell.env("HOME") + "/.config");
        return config + "/omarchy-fork-maintenance/config.json";
    }

    function helperPath() {
        return decodeURIComponent(Qt.resolvedUrl("omarchy-fork-maintenance").toString().replace(/^file:\/\//, ""));
    }

    function initialize() {
        if (ready)
            return ;
        ready = true;
        refresh();
    }

    // The bar's first listing is light; the panel asks for the state of each fork, which reads GitHub. A detailed
    // ask that finds a listing or a switch in flight waits for it and runs when it ends, as the light one's answer
    // lacks that state.
    function refresh(detailed) {
        if (!ready)
            return ;
        if (listProcess.running || switchProcess.running || settingProcess.running) {
            if (detailed)
                detailedQueued = true;
            return ;
        }
        detailedQueued = false;
        loading = true;
        listProcess.command = [helperPath(), detailed ? "status" : "forks", "--json"];
        listProcess.running = true;
    }

    function apply(raw) {
        try {
            var data = JSON.parse(String(raw));
            if (typeof data.state !== "string" || !Array.isArray(data.forks))
                throw new Error("not a list of forks");
            status = data.state;
            message = String(data.message || "");
            login = String(data.login || "");
            forks = Model.keepState(forks, data.forks);
            if (data.cadence !== undefined)
                cadence = Model.cadenceOf(data.cadence);
            if (data.agent !== undefined)
                agent = data.agent;
            error = "";
        } catch (failure) {
            error = String(listErrors.text || "").trim() || "Could not read the list of forks.";
        }
    }

    // The switch shows what the engine saved: its answer is the new list.
    function setEnabled(slug, on) {
        if (!ready || switchProcess.running || listProcess.running)
            return ;
        busySlug = slug;
        error = "";
        switchProcess.command = [helperPath(), on ? "enable" : "disable", slug];
        switchProcess.running = true;
    }

    // A change asks the engine, which checks it; its answer or its one-line reason is shown as it comes.
    function change(command, target) {
        if (!ready || settingProcess.running || switchProcess.running || listProcess.running)
            return ;
        changeTarget = target;
        pending = ({ exit: null, out: null, err: null });
        note(target, { failed: false, note: "" });
        settingProcess.command = [helperPath()].concat(command);
        settingProcess.running = true;
    }

    function settled(part, value) {
        pending[part] = value;
        if (pending.exit === null || pending.out === null || pending.err === null)
            return ;
        const answer = Model.changeAnswer(pending.exit, pending.out, pending.err);
        pending = ({ exit: null, out: null, err: null });
        note(changeTarget, answer);
        Qt.callLater(function() { root.refresh(true) });
    }

    function note(target, answer) {
        if (target === "cadence") {
            cadenceNote = answer.note;
            cadenceFailed = answer.failed;
        } else if (target === "agent") {
            agentNote = answer.note;
            agentFailed = answer.failed;
        } else {
            settingNote = answer.note;
            settingFailed = answer.failed;
        }
    }

    function setSetting(slug, name, on) {
        change(["set", slug, name, on ? "on" : "off"], "setting");
    }

    function setCadence(days, hours) {
        change(["set-cadence", "--sync-days", String(days), "--run-hours", String(hours)], "cadence");
    }

    function setAgent(id) {
        change(["set-agent", id], "agent");
    }

    function setCustomAgent(command) {
        change(["set-agent", "--custom", command], "agent");
    }

    // Edit opens the user's copy (made from the shipped file at first) in their editor; reset removes it.
    function instructions(action) {
        if (!ready || instructionsProcess.running)
            return ;
        agentNote = "";
        agentFailed = false;
        instructionsProcess.command = [helperPath(), "instructions", action];
        instructionsProcess.running = true;
    }

    // One fork now, whatever the week says. The run outlives the shell (setsid); the row refreshes when it ends.
    function syncNow(slug) {
        if (!ready || syncProcess.running)
            return ;
        syncingSlug = slug;
        syncProcess.command = ["setsid", "-w", helperPath(), "run", "--fork", slug, "--now"];
        syncProcess.running = true;
    }

    function runNow() {
        Quickshell.execDetached([helperPath(), "run"]);
        runStarted = true;
    }

    function openLog(path) {
        Quickshell.execDetached(["omarchy-launch-editor", path]);
    }

    function signIn() {
        Quickshell.execDetached(["omarchy-launch-terminal", "gh", "auth", "login"]);
    }

    visible: false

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

        running: false
        command: []
        onExited: function(exitCode) {
            root.syncingSlug = "";
            root.refresh(true);
        }
    }

    Process {
        id: listProcess

        running: false
        command: []
        // Exit and end-of-output arrive in no fixed order, so the answer is applied when its
        // stream ends and exit only clears the spinner.
        onExited: function(exitCode) {
            root.loading = false;
            if (root.detailedQueued)
                Qt.callLater(function() { root.refresh(true) });
        }

        stdout: StdioCollector {
            waitForEnd: true
            onStreamFinished: root.apply(text)
        }

        stderr: StdioCollector {
            id: listErrors

            waitForEnd: true
        }
    }

    Process {
        id: switchProcess

        running: false
        command: []
        onExited: function(exitCode) {
            root.busySlug = "";
            if (exitCode !== 0)
                root.error = String(switchErrors.text || "").trim() || "Could not change the switch.";
            if (exitCode === 0 || root.detailedQueued)
                Qt.callLater(function() { root.refresh(true) });
        }

        stdout: StdioCollector {
            waitForEnd: true
            onStreamFinished: if (text.trim() !== "") root.apply(text)
        }

        stderr: StdioCollector {
            id: switchErrors

            waitForEnd: true
        }
    }

    Process {
        id: instructionsProcess

        running: false
        command: []
        onExited: function(exitCode) {
            if (exitCode !== 0) {
                root.agentNote = String(instructionsErrors.text || "").trim() || "Could not change the instructions.";
                root.agentFailed = true;
            }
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

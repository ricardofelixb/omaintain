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
    property bool runStarted: false
    readonly property int enabledCount: Model.enabledCount(forks)

    function helperPath() {
        return decodeURIComponent(Qt.resolvedUrl("omarchy-fork-maintenance").toString().replace(/^file:\/\//, ""));
    }

    function initialize() {
        if (ready)
            return ;
        ready = true;
        refresh();
    }

    // A listing in flight is already on its way to a fresh answer, so asking again waits for it.
    function refresh() {
        if (!ready || listProcess.running || switchProcess.running)
            return ;
        loading = true;
        listProcess.command = [helperPath(), "forks", "--json"];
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
            forks = data.forks;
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

    function runNow() {
        Quickshell.execDetached([helperPath(), "run"]);
        runStarted = true;
    }

    function signIn() {
        Quickshell.execDetached(["omarchy-launch-terminal", "gh", "auth", "login"]);
    }

    visible: false

    Process {
        id: listProcess

        running: false
        command: []
        // Exit and end-of-output arrive in no fixed order, so the answer is applied when its
        // stream ends and exit only clears the spinner.
        onExited: function(exitCode) {
            root.loading = false;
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
}

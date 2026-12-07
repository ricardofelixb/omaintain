"""Unsaved Work through its local CLI, with drift and the tailnet stood in for."""

import io
import json
import os
import stat
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from support import load_entry


class UnsavedWork(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.cache = self.home / "cache/omaintain/unsaved.json"
        self.legacy = self.home / "cache/omarchy-unsaved-work/machines.json"
        self.drift = self.home / "drift with spaces.py"
        self.bin = self.home / "bin"
        self.bin.mkdir()
        self.addCleanup(patch.stopall)
        patch.dict(os.environ, {"HOME": str(self.home), "XDG_CACHE_HOME": str(self.home / "cache"),
                                "XDG_CONFIG_HOME": str(self.home / "config"),
                                "PATH": f"{self.bin}:{os.environ['PATH']}"}).start()
        self.tool("tailscale", 'test "$*" = "status --json" && cat "$HOME/tailnet"')
        self.tool("ssh", '''
if [ "$*" = "-G -- peer-alias" ]; then echo 'hostname 100.0.0.2'; exit 0; fi
printf '%s\\n' "$*" >> "$HOME/ssh.calls"
[ "$1 $2 $3 $4 $5 $6" = "-o BatchMode=yes -o ConnectTimeout=5 -- peer-alias" ] || exit 255
echo 'SSH login banner'
cat "$HOME/peer.json"
exit "$(<"$HOME/peer.exit")"
''')
        ssh = self.home / ".ssh"
        ssh.mkdir()
        (ssh / "config").write_text("Host peer-alias\n  HostName 100.0.0.2\n")
        self.tailnet()
        self.local_report({"repos": []})
        self.peer_report({"repos": []})
        self.entry = load_entry()

    def tool(self, name, body):
        path = self.bin / name
        path.write_text("#!/bin/bash\n" + body + "\n")
        path.chmod(0o700)

    def tailnet(self, *, online=True):
        (self.home / "tailnet").write_text(json.dumps({"Self": {"DNSName": "desk.test."}, "Peer": {
            "one": {"DNSName": "away.test.", "TailscaleIPs": ["100.0.0.2"], "Online": online, "OS": "windows"},
            "two": {"DNSName": "asleep.test.", "Online": False, "OS": "linux"},
        }}))

    def local_report(self, report, code=0):
        self.drift.write_text(f"print({json.dumps(report)!r})\nraise SystemExit({code})\n")

    def peer_report(self, report, code=0):
        (self.home / "peer.json").write_text(json.dumps(report) + "\n")
        (self.home / "peer.exit").write_text(str(code))

    def scan(self):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            try:
                code = self.entry.main(["unsaved", "fetch", "--drift", "~/drift with spaces.py"])
            except SystemExit as failure:
                self.fail(f"CLI exited {failure.code}: {err.getvalue()}")
        self.assertEqual(code, 0, err.getvalue())
        report = json.loads(out.getvalue())
        return report, {machine["name"]: machine for machine in report["machines"]}

    def ask_cli(self, *args):
        return subprocess.run([str(Path(self.entry.__file__).resolve()), "unsaved", *args],
                              capture_output=True, text=True, input="\n", timeout=10)

    def ask_tools(self):
        self.tool("omarchy-launch-terminal", 'test "$1" = -- || exit 2; shift; exec "$@"')
        self.tool("ssh", '''
if [ "$*" = "-G -- peer-alias" ]; then echo 'hostname 100.0.0.2'; exit 0; fi
if [ "$1" = -tt ]; then echo tty >> "$HOME/ssh.calls"; shift; fi
[ "$1 $2 $3 $4 $5 $6" = "-o BatchMode=yes -o ConnectTimeout=5 -- peer-alias" ] || exit 255
exec /bin/sh -c "$7"
''')
        self.path = self.home / "-repo with 'quotes' \\; $signs"
        self.path.mkdir()
        self.model = 'name "with quotes" \\ $(touch SHOULD_NOT_EXIST)'
        self.detail = '-p --yolo; `touch SHOULD_NOT_EXIST`\n"quote" \\'
        self.tool("harness-log", '''
python3 -c 'import json, os, sys; print(json.dumps([os.getcwd(), *sys.argv[1:]]))' "$@"
''')

    def details_repo(self):
        self.ask_tools()  # SSH executes our fixture's command locally with its quoting intact.

        def git(*args):
            return subprocess.check_output(["git", "-C", str(self.path), *args], text=True).strip()

        git("init", "-q", "-b", "main")
        git("config", "user.name", "Test")
        git("config", "user.email", "test@example.invalid")
        return git

    def details(self, kind, branch, *args, code=0):
        done = self.ask_cli("details", "--machine=away", f"--path={self.path}", f"--kind={kind}",
                            f"--branch={branch}", *args)
        self.assertEqual(done.returncode, code, done.stdout + done.stderr)
        return json.loads(done.stdout)

    def test_details_lists_worktree_files_and_reads_one_literal_diff(self):
        git = self.details_repo()
        name = "file $(touch NOT_RUN).txt"
        path = self.path / name
        path.write_text("original\n")
        (self.path / ".gitattributes").write_text("*.txt filter=untrusted\n")
        git("add", "--", name, ".gitattributes")
        git("commit", "-qm", "base")
        path.write_text("staged\n")
        git("add", "--", name)
        path.write_text("working\n")
        (self.path / "untracked").write_text("do not read this\n")
        git("config", "filter.untrusted.clean", "touch SHOULD_NOT_RUN; cat")
        index = (self.path / ".git/index").read_bytes()
        result = self.details("uncommitted", "main")
        self.assertEqual(result["files"], [{"path": name, "status": "MM"},
                                           {"path": "untracked", "status": "??"}])
        self.assertNotIn("diffs", result)
        diff = self.details("uncommitted", "main", "--file=" + name)["diffs"]
        self.assertEqual([part["kind"] for part in diff], ["staged", "working"])
        self.assertIn("+staged", diff[0]["text"])
        self.assertIn("+working", diff[1]["text"])
        self.assertTrue(self.details("uncommitted", "main", "--file=untracked")["untracked"])
        self.assertIn("no longer", self.details("uncommitted", "main", "--file=../outside", code=1)["error"])
        self.assertIn("changed branches", self.details("uncommitted", "old", code=1)["error"])
        self.assertEqual((self.path / ".git/index").read_bytes(), index)
        self.assertEqual(sorted(p.name for p in self.path.iterdir()), [".git", ".gitattributes", name, "untracked"])

    def test_details_compares_a_branch_without_switching_the_checkout(self):
        git = self.details_repo()
        git("commit", "-qm", "base", "--allow-empty")
        base = git("rev-parse", "HEAD")
        git("update-ref", "refs/remotes/origin/main", base)
        git("switch", "-qc", "topic")
        (self.path / "patch").write_text("branch content\n")
        git("add", "patch")
        git("commit", "-qm", "branch")
        git("switch", "-q", "main")
        report = self.details("unpushed", "topic")
        self.assertEqual(report["base"], base)
        self.assertEqual(report["files"], [{"path": "patch", "status": "A"}])
        diff = self.details("unpushed", "topic", "--file=patch")["diffs"][0]
        self.assertEqual(diff["kind"], "branch")
        self.assertIn("+branch content", diff["text"])
        self.assertEqual(git("branch", "--show-current"), "main")
        self.assertFalse((self.path / "patch").exists())

    def test_details_caps_large_diffs_and_refuses_an_offline_host(self):
        git = self.details_repo()
        path = self.path / "large"
        path.write_text("base\n")
        git("add", "large")
        git("commit", "-qm", "base")
        path.write_text("a new line of text\n" * 5000)
        diff = self.details("uncommitted", "main", "--file=large")
        self.assertTrue(diff["truncated"])
        self.assertLessEqual(len(diff["diffs"][0]["text"]), 64 * 1024)
        self.tailnet(online=False)
        self.assertIn("online tailnet peer", self.details("uncommitted", "main", code=1)["error"])

    def ask(self, preset, *args, model=None, effort=""):
        return self.ask_cli("ask", f"--preset={preset}", f"--path={self.path}", "--kind=unpushed",
                            f"--detail={self.detail}", f"--model={self.model if model is None else model}",
                            f"--effort={effort}", *args)

    def test_ask_uses_each_interactive_preset_and_passes_the_model_as_data(self):
        self.ask_tools()
        cases = {
            "claude": (["--permission-mode", "plan", "--model", self.model, "--effort", "high"], "high"),
            "codex": (["--sandbox", "read-only", "--ask-for-approval", "on-request", "-m", self.model,
                       "-c", 'model_reasoning_effort="high"'], "high"),
            "pi": (["--no-extensions", "--no-mcp", "--tools", "read,grep,find,ls", "--model", self.model,
                    "--thinking", "high"], "high"),
            "agy": (["--mode", "plan", "--model", self.model, "--effort", "high", "--prompt-interactive"], "high"),
            "gemini": (["--approval-mode", "default", "-m", self.model, "--prompt-interactive"], ""),
        }
        for preset, (expected, effort) in cases.items():
            with self.subTest(preset=preset):
                self.tool(preset, 'exec harness-log "$@"')
                done = self.ask(preset, effort=effort)
                self.assertEqual(done.returncode, 0, done.stderr)
                path, *args, prompt = json.loads(done.stdout)
                self.assertEqual(path, str(self.path))
                self.assertEqual(args, expected)
                self.assertIn(json.dumps(self.detail), prompt)
                self.assertIn("Do not change", prompt)
                self.assertFalse((self.path / "SHOULD_NOT_EXIST").exists())

    def test_remote_ask_uses_discovered_peer_not_runner_and_quotes_every_argument(self):
        self.ask_tools()
        self.tool("codex", 'exec harness-log "$@"')
        argv = ["unsaved", "ask", "--machine=away", "--preset=codex", f"--path={self.path}",
                "--kind=unpushed", f"--detail={self.detail}", f"--model={self.model}"]
        run = subprocess.run
        launches = []

        def capture(command, **kwargs):
            if command[0] != "omarchy-launch-terminal":
                return run(command, **kwargs)
            launches.append(run(command, capture_output=True, text=True, timeout=10, **kwargs))
            return launches[-1]

        with patch.object(self.entry.runner, "choice", side_effect=AssertionError("runner consulted")), \
                patch.object(self.entry.unsaved.subprocess, "run", side_effect=capture):
            self.assertEqual(self.entry.main(argv), 0)
        done, = launches
        self.assertEqual(done.returncode, 0, done.stderr)
        path, *args, prompt = json.loads(done.stdout)
        self.assertEqual(path, str(self.path))
        self.assertEqual(args[-2:], ["-m", self.model])
        self.assertIn(json.dumps(self.detail), prompt)
        self.assertEqual((self.home / "ssh.calls").read_text().splitlines(), ["tty"])
        self.assertFalse((self.path / "SHOULD_NOT_EXIST").exists())
        self.assertNotEqual(self.ask("codex", "--machine=-oProxyCommand=bad").returncode, 0)

    def test_shared_ask_preference_uses_item_host_and_survives_new_processes(self):
        self.ask_tools()
        patch.dict(os.environ, {"PATH": f"{self.bin}:/usr/bin:/bin"}).start()
        self.tool("claude", 'exec harness-log claude "$@"')
        self.tool("codex", 'exec harness-log codex "$@"')
        peer_bin = self.home / "peer-bin"
        peer_bin.mkdir()
        for name in ("codex", "harness-log"):
            (peer_bin / name).symlink_to(self.bin / name)
        ssh = self.bin / "ssh"
        ssh.write_text(ssh.read_text().replace('exec /bin/sh', '''
export PATH="$HOME/peer-bin:/usr/bin:/bin" SHELL=/bin/false
exec /bin/sh'''))
        config = Path(os.environ["XDG_CONFIG_HOME"]) / "omaintain"
        config.mkdir(parents=True)
        runner = config / "panel.json"
        runner.write_text('{"runner":"maintenance-vps","selection":"7"}')
        roles = config / "config.json"
        roles.write_text('{"agent":{"preset":"claude"},"upkeep":{"agent":{"preset":"pi"}}}')
        before = [file.read_bytes() for file in (runner, roles)]
        base = ("ask", f"--path={self.path}", "--kind=unpushed", f"--detail={self.detail}")

        def launch(preset, *flags):
            done = self.ask_cli(*base, *flags)
            self.assertEqual(done.returncode, 0, done.stderr)
            path, harness, *argv = json.loads(done.stdout)
            self.assertEqual((path, harness), (str(self.path), preset))
            return argv[:-1]

        read = self.ask_cli("preference")
        self.assertEqual(read.returncode, 0, read.stderr)
        self.assertEqual(json.loads(read.stdout)["chosen"], {})
        launch("claude")  # Claude is before Codex in the registry.
        launch("codex", "--machine=away")  # Claude is not installed on the peer.
        done = self.ask_cli("preference", "--preset=codex", "--model=shared-model", "--effort=high")
        self.assertEqual(done.returncode, 0, done.stderr)
        expected = {"preset": "codex", "model": "shared-model", "effort": "high"}
        self.assertEqual(json.loads(self.ask_cli("preference").stdout)["chosen"], expected)
        for flags in [(), ("--machine=away",)]:
            self.assertEqual(launch("codex", *flags)[-4:], ["-m", "shared-model", "-c", 'model_reasoning_effort="high"'])
        self.assertEqual(self.ask_cli("preference", "--preset=claude").returncode, 0)
        rejected = self.ask_cli(*base, "--machine=away")
        self.assertNotEqual(rejected.returncode, 0)
        self.assertIn("Claude Code is not installed on away", rejected.stderr)
        self.assertEqual([file.read_bytes() for file in (runner, roles)], before)
        self.assertEqual(self.ask_cli("preference", "--preset=").returncode, 0)
        launch("codex", "--machine=away")

    def test_panel_launch_returns_when_the_terminal_starts_and_reports_startup_failure(self):
        self.ask_tools()
        self.tool("codex", "exit 0")
        self.tool("omarchy-launch-terminal", "echo 'could not open terminal' >&2; exit 45")
        failed = self.ask("codex", "--return-on-start")
        self.assertEqual(failed.returncode, 45, failed.stderr)
        self.assertIn("could not open terminal", failed.stderr)

        self.tool("omarchy-launch-terminal", '''
shift
: > "$HOME/window-open"
"$@" || exit $?
# Stay open until the test cleans up its home. Waiting for this process would time out the CLI call.
while [ -d "$HOME" ]; do sleep 0.05; done
''')
        launched = self.ask("codex", "--return-on-start")
        self.assertEqual(launched.returncode, 0, launched.stderr)
        self.assertTrue((self.home / "window-open").exists())

    def test_ask_rejects_options_and_reports_missing_harness_or_directory(self):
        self.ask_tools()
        patch.dict(os.environ, {"PATH": f"{self.bin}:/usr/bin:/bin"}).start()
        self.tool("gemini", "exit 88")
        for args in (("custom",), ("gemini", "--machine=asleep")):
            self.assertNotEqual(self.ask(*args).returncode, 0)
        done = self.ask("gemini", model="--yolo")
        self.assertNotEqual(done.returncode, 88)
        self.assertNotEqual(done.returncode, 0)
        (self.bin / "gemini").unlink()
        done = self.ask("gemini")
        self.assertEqual(done.returncode, 127, done.stderr)
        self.assertIn("gemini is not installed", done.stderr)
        self.path = Path("-bad-option")
        self.assertNotEqual(self.ask("gemini").returncode, 0)
        self.path = self.home / "nonexistent"
        done = self.ask("gemini")
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("nonexistent", done.stderr)

    def test_ask_uses_the_peer_login_path_without_changing_maintenance_models(self):
        self.ask_tools()
        tool = '''
if [ "$*" != 'debug models' ]; then exec harness-log "$@"; fi
printf '%s\\n' '{"models":[{"slug":"'"${ITEM_HOST:-local}"'","supported_reasoning_levels":[{"effort":"high"}]}]}'
'''
        self.tool("codex", tool)
        self.tool("peer-shell", '''
[ "$1" = -lc ] || exit 2
export PATH="$HOME/bin:/usr/bin:/bin"
echo 'login banner, not a path or model'
exec /bin/sh -c "$2"
''')
        ssh = self.bin / "ssh"
        ssh.write_text(ssh.read_text().replace('exec /bin/sh', '''
export ITEM_HOST=away SHELL="$HOME/bin/peer-shell" PATH="$HOME/no-tools"
exec /bin/sh'''))
        done = self.ask_cli("harnesses", "--machine=away")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("codex", [p["id"] for p in json.loads(done.stdout)])
        peer = self.ask_cli("models", "--machine=away", "--preset=codex")
        local = self.ask_cli("models", "--preset=codex")
        self.assertEqual(peer.returncode, 0, peer.stderr)
        self.assertEqual(local.returncode, 0, local.stderr)
        self.assertEqual(json.loads(peer.stdout)["models"][0], {"id": "away", "name": "away", "efforts": ["high"]})
        maintenance = subprocess.run([self.entry.__file__, "--here", "models", "--json", "codex"],
                                     capture_output=True, text=True, timeout=10)
        self.assertEqual(maintenance.returncode, 0, maintenance.stderr)
        self.assertEqual(json.loads(local.stdout), json.loads(maintenance.stdout))
        rejected = self.ask("codex", "--machine=away", model="away", effort="low")
        self.assertNotEqual(rejected.returncode, 0)
        self.assertIn("Unsupported effort", rejected.stderr)
        launched = self.ask("codex", "--machine=away", model="away", effort="high")
        self.assertEqual(launched.returncode, 0, launched.stderr)
        path, *args, _ = json.loads(launched.stdout)
        self.assertEqual(path, str(self.path))
        self.assertEqual(args[-4:], ["-m", "away", "-c", 'model_reasoning_effort="high"'])

    def test_maintenance_noise_is_not_unsaved_work(self):
        when = "2026-11-20T10:00:00Z"
        details = [f"repo-{i}: fatal: Could not resolve host: github.com\n<detail>" for i in range(4)]
        details += [f"maintenance warning {i}" for i in range(4, 8)]
        self.local_report({"repos": [], "needs_you": [
            {"job": "nightly", "since": when, "message": text} for text in details
        ]})
        self.peer_report({"repos": []}, code=255)
        report, machines = self.scan()
        self.assertEqual(report["total"], 0)
        self.assertEqual(machines["desk"]["items"], [])
        self.assertNotIn("maintenance", machines["desk"])
        self.assertEqual(json.loads(self.cache.read_text())["desk"]["items"], [])
        self.assertEqual(machines["away"]["status"], "failed")
        self.assertEqual(machines["asleep"]["status"], "offline")

    def test_legacy_seed_and_last_good_survive_failure_but_not_a_clean_scan(self):
        when = "2026-11-20T10:00:00Z"
        work = {"kind": "worktree", "text": "a worktree"}
        warning = {"kind": "needs_you", "repo": "fetch maintenance", "text": "fetch failed", "since": when}
        self.legacy.parent.mkdir(parents=True)
        self.legacy.write_text(json.dumps({
            "desk": {"local": True, "seen_at": when, "items": [{**work, "kind": "uncommitted"}]},
            "away": {"seen_at": when, "items": [work, warning]},
            "asleep": {"seen_at": when, "items": [work]},
            "retired": {"seen_at": when, "items": [work]},
        }))
        self.legacy.chmod(0o600)
        before = self.legacy.read_bytes(), self.legacy.stat().st_mode, self.legacy.stat().st_mtime_ns
        self.local_report({"repos": []}, code=1)  # valid but partial output
        self.peer_report({"repos": []}, code=1)
        report, machines = self.scan()
        self.assertEqual(report["total"], 3)
        self.assertEqual(list(machines), ["desk", "asleep", "away"])
        self.assertEqual([machines[name]["status"] for name in machines], ["failed", "offline", "failed"])
        self.assertEqual(machines["away"]["items"], [work])
        self.assertNotIn("maintenance", machines["away"])
        self.assertEqual(json.loads(self.cache.read_text())["away"]["items"], [work])
        self.assertEqual(machines["away"]["seen_at"], when)
        self.assertEqual(stat.S_IMODE(self.cache.stat().st_mode), 0o600)

        self.local_report({"repos": []})
        self.peer_report({"repos": []})
        report, machines = self.scan()
        self.assertEqual(report["total"], 1)
        for name in ("desk", "away"):
            self.assertEqual(machines[name]["status"], "ok")
            self.assertEqual(machines[name]["seen_at"], report["fetched_at"])
            self.assertEqual(machines[name]["items"], [])
            self.assertNotIn("maintenance", machines[name])

        previous = json.loads(self.cache.read_text())
        previous["asleep"]["items"].append(warning)
        self.cache.write_text(json.dumps(previous))
        (self.home / "tailnet").unlink()
        self.drift.unlink()
        report, machines = self.scan()
        self.assertEqual(report["total"], 1)  # no reseed from legacy
        self.assertEqual(machines["desk"]["status"], "failed")
        self.assertEqual(machines["away"]["status"], "unknown")  # discovery failed, not known offline
        self.assertEqual(machines["asleep"]["items"], [work])
        self.assertEqual(json.loads(self.cache.read_text())["asleep"]["items"], [work])
        self.assertEqual(before, (self.legacy.read_bytes(), self.legacy.stat().st_mode, self.legacy.stat().st_mtime_ns))

    def test_mobile_peers_are_reported_without_ssh_and_keep_cached_work(self):
        seen_at = "2026-11-20T10:00:00Z"
        work = {"kind": "worktree", "path": "/work/scratch", "text": "a worktree"}
        self.cache.parent.mkdir(parents=True)
        self.cache.write_text(json.dumps({"phone": {"seen_at": seen_at, "items": [work]}}))
        tailnet = self.home / "tailnet"
        status = json.loads(tailnet.read_text())
        status["Peer"].update({
            "three": {"DNSName": "phone.test.", "Online": True, "OS": "android"},
            "four": {"DNSName": "tablet.test.", "Online": False, "OS": "iOS"},
            "five": {"DNSName": "mac.test.", "Online": True, "OS": "macOS"},
        })
        tailnet.write_text(json.dumps(status))
        self.peer_report({"repos": [{"path": "/work/project", "uncommitted": 1}]})

        report, machines = self.scan()
        calls = (self.home / "ssh.calls").read_text().splitlines()
        self.assertCountEqual([call.split()[5] for call in calls], ["peer-alias", "mac"])
        self.assertEqual(machines["phone"]["status"], "unsupported")
        self.assertEqual(machines["phone"]["seen_at"], seen_at)
        self.assertEqual(machines["phone"]["items"], [work])
        self.assertEqual(machines["tablet"]["status"], "unsupported")
        self.assertIsNone(machines["tablet"]["seen_at"])
        self.assertEqual(machines["mac"]["status"], "failed")
        self.assertEqual(machines["away"]["status"], "ok")
        self.assertEqual(report["total"], 2)
        self.assertEqual(json.loads(self.cache.read_text())["phone"]["items"], [work])

    def test_runner_is_not_consulted_and_raw_peers_use_ssh_config(self):
        self.peer_report({"repos": [{"path": "/work/project", "unpushed": [{"branch": "topic", "commits": 2}],
                                     "stale_worktrees": [{"path": "/work/scratch", "idle_days": 6}]}]})
        with patch.object(self.entry.runner, "choice", return_value=("remote-runner", "elsewhere")) as choice:
            report, machines = self.scan()
            choice.assert_not_called()
        self.assertEqual(report["total"], 2)
        self.assertEqual([item["kind"] for item in machines["away"]["items"]], ["unpushed", "worktree"])
        self.assertEqual((self.home / "ssh.calls").read_text().splitlines(),
                         ["-o BatchMode=yes -o ConnectTimeout=5 -- peer-alias python3 ~/'drift with spaces.py'"])

"""Unsaved Work through its local CLI, with drift and the tailnet stood in for."""

import io
import json
import os
import stat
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

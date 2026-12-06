"""Discard actions only ever run in disposable Git checkouts."""

import json
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import unittest


CLI = Path(__file__).resolve().parents[1] / "omaintain"


class Discard(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.bin = self.home / "bin"
        self.bin.mkdir()
        self.env = {**os.environ, "HOME": str(self.home), "XDG_CONFIG_HOME": str(self.home / "config"),
                    "PATH": f"{self.bin}:/usr/bin:/bin", "GIT_CONFIG_NOSYSTEM": "1"}
        self.repo = self.home / "a repo ' $(touch NO)"
        self.repo.mkdir()
        self.git("init", "-q", "-b", "base")
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.invalid")
        self.git("config", "core.fileMode", "true")
        self.path = "<tracked[1]>"
        self.put(self.path, "original\n")
        self.put(".gitignore", "ignored\n")
        self.git("add", ".")
        self.git("commit", "-qm", "base")
        self.branch = "topic/$'topic"
        self.git("checkout", "-qb", self.branch)
        self.put(self.path, "staged\n")
        self.git("add", "--", self.path)
        self.put(self.path, "working\n")
        self.put("--new", "untracked\n").chmod(0o755)
        self.put("ignored", "keep\n")
        self.jobs = self.home / "jobs"
        self.jobs.mkdir()
        maintenance = self.home / "Projects/orchestrator/maintenance"
        maintenance.mkdir(parents=True)
        (maintenance / "worktrees.py").write_text('''
import contextlib, json, os, sqlite3
from pathlib import Path
HOME = Path.home()
JOBS = str(HOME / "jobs")
def main_checkouts(errors): return [p for p in HOME.iterdir() if (p / ".git").is_dir()]
def process_cwds():
    path = HOME / "cwd"
    return json.loads(path.read_text()) if path.exists() else []
def in_use(path, cwds): return cwds is None or any(p == path or p.startswith(path + "/") for p in cwds)
@contextlib.contextmanager
def holding(folder):
    if folder is None:
        yield True
        return
    with contextlib.closing(sqlite3.connect(Path(folder) / "lock.db", timeout=0)) as db:
        try: db.execute("BEGIN EXCLUSIVE")
        except sqlite3.Error:
            yield False
            return
        yield True
''')
        self.tailnet()
        self.tool("tailscale", 'if [ "${ITEM_HOST:-}" = peer ]; then cat "$HOME/peer"; else cat "$HOME/tailnet"; fi')

    def tool(self, name, script):
        path = self.bin / name
        path.write_text("#!/bin/sh\n" + script + "\n")
        path.chmod(0o700)

    def tailnet(self, online=True, ambiguous=False, peer_id="node-away"):
        desk = {"ID": "node-desk", "DNSName": "desk.test."}
        peer = {"ID": "node-away", "DNSName": "away.test.", "Online": online}
        peers = {"one": peer, **({"two": peer} if ambiguous else {})}
        (self.home / "tailnet").write_text(json.dumps({"Self": desk, "Peer": peers}))
        (self.home / "peer").write_text(json.dumps({"Self": {**peer, "ID": peer_id}}))

    def put(self, path, value):
        file = self.repo / path
        file.write_text(value)
        return file

    def git(self, *args, **kwargs):
        return subprocess.run(["/usr/bin/git", "--no-optional-locks", *args], cwd=self.repo, env=self.env,
                              capture_output=True, text=True, check=True, timeout=5, **kwargs).stdout.strip()

    def cli(self, action="preview", fingerprint=None, path=None, machine=None, branch=None):
        argv = [str(CLI), "unsaved", "discard", action, f"--path={path or self.repo}",
                f"--branch={branch or self.branch}"]
        argv += ([f"--fingerprint={fingerprint}"] if fingerprint else []) + ([f"--machine={machine}"] if machine else [])
        done = subprocess.run(argv, env=self.env, capture_output=True, text=True, timeout=12)
        self.assertTrue(done.stdout, done.stderr)
        return done.returncode, json.loads(done.stdout)

    def preview(self, **kwargs):
        code, result = self.cli(**kwargs)
        self.assertEqual(code, 0, result)
        return result

    def test_exact_read_only_preview_and_staged_unstaged_untracked_recovery(self):
        index = self.repo / ".git/index"
        before = index.read_bytes(), index.stat().st_mtime_ns
        other = self.git("rev-parse", "base")
        preview = self.preview()
        self.assertEqual(preview["machine"], "desk")
        self.assertEqual(preview["repo"], str(self.repo))
        self.assertEqual(preview["branch"], self.branch)
        self.assertEqual(preview["files"], [{"status": "??", "path": "--new"}, {"status": "MM", "path": self.path}])
        self.assertEqual(before, (index.read_bytes(), index.stat().st_mtime_ns))
        self.assertEqual(self.git("stash", "list"), "")
        self.assertEqual((self.repo / self.path).read_text(), "working\n")
        code, result = self.cli("confirm", preview["fingerprint"])
        self.assertEqual(code, 0, result)
        stash = self.git("rev-parse", "refs/stash")
        self.assertEqual(result["recovery"], f"git stash apply --index {stash}")
        self.assertEqual(result["repo"], str(self.repo))
        self.assertEqual(self.git("status", "--porcelain"), "")
        self.assertEqual(self.git("rev-parse", "base"), other)
        self.git("stash", "apply", "--index", stash)
        self.assertEqual(self.git("show", f":{self.path}"), "staged")
        self.assertEqual((self.repo / self.path).read_text(), "working\n")
        self.assertEqual((self.repo / "--new").read_text(), "untracked\n")
        self.assertTrue(os.access(self.repo / "--new", os.X_OK))
        self.assertEqual((self.repo / "ignored").read_text(), "keep\n")
        self.assertFalse((self.repo / "NO").exists())

    def test_changed_content_mode_or_index_needs_new_preview(self):
        for change, undo in (
            (lambda: self.put(self.path, "WORKING\n"), lambda: self.put(self.path, "working\n")),
            (lambda: self.put("--new", "UNTRACKED\n"), lambda: self.put("--new", "untracked\n")),
            (lambda: (self.repo / "--new").chmod(0o644), lambda: (self.repo / "--new").chmod(0o755)),
            (lambda: self.git("add", "--", self.path), lambda: None),
        ):
            with self.subTest(change=change):
                preview = self.preview()
                change()
                code, result = self.cli("confirm", preview["fingerprint"])
                self.assertNotEqual(code, 0, result)
                self.assertIn("changed", result["error"])
                self.assertEqual(self.git("stash", "list"), "")
                undo()

    def test_in_use_unknown_bad_checkout_and_unsafe_states_refuse(self):
        other = self.home / "linked"
        self.git("worktree", "add", "--detach", str(other), "base")
        for args in ({"path": other}, {"path": self.repo / ".git"}, {"branch": "base"}):
            self.assertNotEqual(self.cli(**args)[0], 0)
        for state in ([str(self.repo / "sub")], None):
            cwd = self.home / "cwd"
            cwd.write_text(json.dumps(state))
            self.assertNotEqual(self.cli()[0], 0)
            cwd.unlink()
        (self.repo / ".git/MERGE_HEAD").write_text(self.git("rev-parse", "HEAD") + "\n")
        self.assertNotEqual(self.cli()[0], 0)
        (self.repo / ".git/MERGE_HEAD").unlink()
        self.git("update-index", "--assume-unchanged", "--", self.path)
        self.assertNotEqual(self.cli()[0], 0)
        self.assertEqual(self.git("stash", "list"), "")

    def test_job_lock_rechecked_and_held_during_git_stash(self):
        job = self.jobs / "job"
        job.mkdir()
        (job / "job.json").write_text(json.dumps({"worktree": str(self.repo)}))
        preview = self.preview()
        with sqlite3.connect(job / "lock.db") as lock:
            lock.execute("BEGIN EXCLUSIVE")
            self.assertNotEqual(self.cli("confirm", preview["fingerprint"])[0], 0)
        self.tool("git", '''
if [ "$*" != "${*%stash push*}" ]; then
    python3 -c 'import os,sqlite3; sqlite3.connect(os.path.expanduser("~/jobs/job/lock.db"),timeout=0).execute("BEGIN EXCLUSIVE")' 2>/dev/null && exit 42
fi
exec /usr/bin/git "$@"
''')
        code, result = self.cli("confirm", preview["fingerprint"])
        self.assertEqual(code, 0, result)

    def test_remote_identity_and_fingerprint_are_not_the_runner(self):
        self.tool("ssh", '''
[ "$1 $2 $3 $4 $5 $6" = "-o BatchMode=yes -o ConnectTimeout=5 -- away" ] || exit 255
printf '%s\n' called >> "$HOME/ssh.calls"
echo 'login banner'
export ITEM_HOST=peer
exec /bin/sh -c "$7"
''')
        preview = self.preview(machine="away")
        self.assertEqual(preview["machine"], "away")
        self.assertNotEqual(self.cli("confirm", preview["fingerprint"])[0], 0)
        for properties in ({"online": False}, {"ambiguous": True}, {"peer_id": "wrong"}):
            self.tailnet(**properties)
            self.assertNotEqual(self.cli(machine="away")[0], 0)
        self.assertEqual((self.home / "ssh.calls").read_text().splitlines(), ["called", "called"])
        self.tailnet()
        code, result = self.cli("confirm", preview["fingerprint"], machine="away")
        self.assertEqual(code, 0, result)
        self.assertEqual(result["machine"], "away")

    def test_failed_stash_preserves_error_and_recovery_if_created(self):
        preview = self.preview()
        self.tool("git", '''
case " $* " in
  *' stash push '*) /usr/bin/git "$@" || exit $?; echo '<partial failure>' >&2; exit 1 ;;
  *) exec /usr/bin/git "$@" ;;
esac
''')
        code, result = self.cli("confirm", preview["fingerprint"])
        self.assertNotEqual(code, 0, result)
        self.assertIn("<partial failure>", result["error"])
        self.assertEqual(result["recovery"], "git stash apply --index " + self.git("rev-parse", "refs/stash"))

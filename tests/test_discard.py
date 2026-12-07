"""The real CLI, disposable Git repositories, and stand-ins for SSH and the installed helper."""

from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest

from support import ROOT, STAND_INS


CLI = ROOT / "omaintain"
PROTOCOL = "git-drop-merged/discard-guarded/v2"
MARKER = "# " + PROTOCOL
RECOVERY_NS = "refs/git-drop-merged/recovery-v2/"
RECOVERY_ID = "0123456789ab4def8123456789abcdef"
DEFAULT = "refs/heads/main"
HELPER = '''#!/usr/bin/env bash
__MARKER__
exec python3 -I -B - "$0" "$@" <<'PY'
from datetime import datetime, timezone
import hashlib, json, math, os, shlex, subprocess, sys, time
from pathlib import Path

home = Path.home()
assert Path(sys.argv.pop(1)).resolve() == home / 'bin/helper'
mode = (home / 'mode').read_text() if (home / 'mode').exists() else ''
_, flag, step, ref, *approval = sys.argv
assert flag == '--discard-guarded-v2' and step in ('preview', 'confirm')

def git(*args):
    return subprocess.check_output(['git', *args], text=True).strip()

def refuse(reason):
    sys.exit('guarded discard: ' + reason)

repo = os.getcwd()
with (home / ('helper.' + step)).open('a') as calls:
    print(json.dumps([repo, os.environ.get('ITEM_HOST'), *sys.argv[1:]]), file=calls)
if git('rev-parse', '--absolute-git-dir') != git('rev-parse', '--path-format=absolute', '--git-common-dir'):
    refuse('run v2 from the main checkout')
head = git('symbolic-ref', 'HEAD')
default = git('symbolic-ref', 'refs/remotes/origin/HEAD').replace('refs/remotes/origin/', 'refs/heads/')
if ref in ('refs/heads/main', default):
    refuse('protected or default branch')
listing = git('worktree', 'list', '--porcelain')
if ref != head and ('branch ' + ref) in listing:
    refuse('checked out elsewhere')
oid = git('rev-parse', '--verify', ref)
if not git('rev-list', '-1', oid, '--not', '--remotes'):
    refuse('no unpushed commits')
dest = default if head == ref else None
if dest and git('status', '--porcelain'):
    refuse('main checkout is not clean')
fingerprint = hashlib.sha256(json.dumps([repo, ref, oid, head, default, listing]).encode()).hexdigest()
receipt = dict(protocol='__PROTOCOL__', repo=repo, ref=ref, oid=oid, fingerprint=fingerprint, switch_to=dest)
if step == 'preview':
    assert not approval
    if mode == 'bad-preview':
        del receipt['switch_to']
    if mode == 'forged-switch':
        receipt['switch_to'] = 'refs/remotes/origin/main'
    print(json.dumps(receipt))
    sys.exit()
assert approval == [oid, fingerprint]
if mode == 'refusal':
    refuse('active orchestrate job <job>')
if dest:
    git('switch', '--', dest.removeprefix('refs/heads/'))
transaction = '1' * 32 if mode.startswith('invalid-id') else '__RECOVERY_ID__'
expiry = math.ceil(time.time()) + 7 * 86400
if mode.startswith('expiry-past'):
    expiry -= 8 * 86400
elif mode.startswith('expiry-future'):
    expiry = 2000000000
recovery = f'refs/git-drop-merged/recovery-v2/{expiry}/{transaction}/{oid}'
if mode == 'switch-only':
    refuse(f'partial: switched to {dest}; discard not verified [transaction recovery ref: {recovery}]')
if mode != 'no-ref':
    subprocess.run(['git', 'update-ref', '--stdin'],
                   input=f'create {recovery} {oid}\\ndelete {ref} {oid}\\n', text=True, check=True)
if mode == 'nonzero' or mode.endswith('-partial'):
    refuse(f'partial failure <job> [transaction recovery ref: {recovery}]')
expires_at = datetime.fromtimestamp(expiry, timezone.utc).isoformat().replace('+00:00', 'Z')
receipt.update(recovery_ref=recovery, expires_at=expires_at,
               restore=shlex.join(['git', 'branch', '--', ref.removeprefix('refs/heads/'), oid]))
if mode in receipt:
    receipt[mode] = 'wrong'
print(json.dumps(receipt))
PY
'''.replace('__MARKER__', MARKER).replace('__PROTOCOL__', PROTOCOL).replace('__RECOVERY_ID__', RECOVERY_ID)


class Discard(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.bin = self.home / "bin"
        self.bin.mkdir()
        self.env = {**os.environ, "HOME": str(self.home), "XDG_CONFIG_HOME": str(self.home / "config"),
                    "PATH": f"{self.bin}:{STAND_INS}:/usr/bin:/bin", "GIT_CONFIG_NOSYSTEM": "1"}
        self.repo = self.home / "repo with ' $(touch NO)"
        self.git("init", "-qb", "main", str(self.repo), cwd=self.home)
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.invalid")
        self.git("commit", "--allow-empty", "-qm", "base")
        self.base = self.git("rev-parse", "HEAD")
        self.git("remote", "add", "origin", "https://example.invalid/no-network")
        self.git("update-ref", "refs/remotes/origin/main", self.base)
        self.git("symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
        self.branch = "topic/$'topic;&"
        self.ref = "refs/heads/" + self.branch
        self.git("switch", "-qc", self.branch)
        self.git("commit", "--allow-empty", "-qm", "unpushed")
        self.oid = self.git("rev-parse", "HEAD")
        self.git("switch", "-q", "main")
        self.git("branch", "keep", self.base)
        (self.repo / "untracked").write_text("keep")
        self.installed = self.home / ".pi/agent/scripts/git-drop-merged"
        self.installed.parent.mkdir(parents=True)
        self.helper = self.tool("helper", HELPER, literal=True)
        self.installed.symlink_to(self.helper)
        self.tailnet()
        self.tool("tailscale", 'if [ "${ITEM_HOST:-}" = peer ]; then cat "$HOME/peer"; else cat "$HOME/tailnet"; fi')
        self.tool("ssh", '''
[ "$1 $2 $3 $4 $5 $6" = "-o BatchMode=yes -o ConnectTimeout=5 -- away" ] || exit 255
echo called >> "$HOME/ssh.calls"
echo 'login banner'
export ITEM_HOST=peer
exec /bin/sh -c "$7"
''')

    def tool(self, name, script, literal=False):
        path = self.bin / name
        path.write_text(script if literal else "#!/bin/sh\n" + script + "\n")
        path.chmod(0o700)
        return path

    def tailnet(self, online=True, ambiguous=False, peer_id="node-away", observed_id=None):
        desk = {"ID": "node-desk", "DNSName": "desk.test."}
        peer = {"ID": peer_id, "DNSName": "away.test.", "Online": online}
        peers = {"one": peer, **({"two": peer} if ambiguous else {})}
        (self.home / "tailnet").write_text(json.dumps({"Self": desk, "Peer": peers}))
        (self.home / "peer").write_text(json.dumps({"Self": {**peer, "ID": observed_id or peer_id}}))

    def git(self, *args, cwd=None):
        return subprocess.run(["/usr/bin/git", *args], cwd=cwd or self.repo, env=self.env,
                              capture_output=True, text=True, check=True, timeout=5).stdout.strip()

    def cli(self, approval=None, *, path=None, ref=None, machine=None):
        argv = [str(CLI), "unsaved", "discard", "confirm" if approval else "preview",
                f"--path={path or self.repo}", f"--ref={ref or self.ref}"]
        if machine:
            argv += [f"--machine={machine}"]
        if approval:
            argv += [f"--oid={approval['oid']}", f"--fingerprint={approval['fingerprint']}"]
        done = subprocess.run(argv, env=self.env, capture_output=True, text=True, timeout=12)
        self.assertTrue(done.stdout, done.stderr)
        return done.returncode, json.loads(done.stdout)

    def preview(self, **kwargs):
        code, result = self.cli(**kwargs)
        self.assertEqual(code, 0, result)
        return result

    @property
    def recovery(self):
        return self.git("for-each-ref", "--format=%(refname)", RECOVERY_NS)

    def unused(self):
        self.assertEqual(self.calls("confirm"), [])
        self.assertEqual(self.git("rev-parse", self.ref), self.oid)
        self.assertEqual(self.git("for-each-ref", "refs/git-drop-merged/"), "")

    def test_preview_leaves_refs_untouched_and_confirm_uses_exact_argv(self):
        linked = self.home / "linked"
        self.git("worktree", "add", "-q", str(linked), "keep")
        listing = self.git("worktree", "list", "--porcelain")
        preview = self.preview()
        self.assertEqual((preview["machine"], preview["repo"], preview["ref"], preview["oid"]),
                         ("desk", str(self.repo), self.ref, self.oid))
        self.unused()
        before = math.ceil(time.time())
        code, result = self.cli(preview)
        after = math.ceil(time.time())
        self.assertEqual(code, 0, result)
        self.assertIsNone(preview["switch_to"])
        self.assertEqual(result["recovery_ref"], self.recovery)
        expiry = int(self.recovery.removeprefix(RECOVERY_NS).split("/", 1)[0])
        self.assertTrue(before + 7 * 86400 <= expiry <= after + 7 * 86400)
        self.assertEqual(datetime.fromisoformat(result["expires_at"].replace("Z", "+00:00")).timestamp(), expiry)
        self.assertEqual(self.git("rev-parse", self.recovery), self.oid)
        self.assertEqual(self.git("branch", "--list", self.branch), "")
        self.assertNotEqual(self.cli(preview)[0], 0)
        self.assertEqual(self.git("rev-parse", "keep"), self.base)
        self.assertEqual(self.git("worktree", "list", "--porcelain"), listing)
        self.assertEqual((self.repo / "untracked").read_text(), "keep")
        calls = self.calls("confirm")
        self.assertEqual(len(calls), 1)
        argv = calls[0]
        self.assertEqual(argv[:-1], [str(self.repo), None, "--discard-guarded-v2", "confirm", self.ref, self.oid])
        self.assertRegex(argv[-1], "^[0-9a-f]{64}$")
        self.assertNotEqual(argv[-1], preview["fingerprint"])
        subprocess.run(["/bin/sh", "-c", result["restore"]], cwd=self.repo, env=self.env, check=True, timeout=5)
        self.assertEqual(self.git("rev-parse", self.ref), self.oid)
        self.assertFalse((self.repo / "NO").exists())

    def test_confirm_returns_restore_for_long_unicode_target(self):
        repo = self.home
        while len(str(repo)) + 102 < 1024:
            repo /= "é" * 100
        repo /= "é" * (1023 - len(str(repo)))
        repo.parent.mkdir(parents=True)
        self.repo.rename(repo)
        self.repo = repo
        branch = "/".join(["é" * 100] * 2)
        self.git("branch", "-m", self.branch, branch)
        self.branch, self.ref = branch, "refs/heads/" + branch

        preview = self.preview()
        self.unused()
        code, result = self.cli(preview)
        self.assertEqual(code, 0, result)
        self.assertEqual(self.git("rev-parse", self.recovery), self.oid)
        self.assertEqual(self.git("branch", "--list", self.branch), "")
        subprocess.run(["/bin/sh", "-c", result["restore"]], cwd=self.repo, env=self.env, check=True, timeout=5)
        self.assertEqual(self.git("rev-parse", self.ref), self.oid)

    def test_refuses_stale_or_unsupported_targets(self):
        preview = self.preview()
        self.git("branch", "other", self.oid)
        self.assertNotEqual(self.cli(preview, ref="refs/heads/other")[0], 0)
        twin = self.home / "twin"
        self.git("clone", "-q", str(self.repo), str(twin))
        self.git("branch", self.branch, self.oid, cwd=twin)
        self.git("update-ref", "-d", f"refs/remotes/origin/{self.branch}", cwd=twin)
        self.git("update-ref", "-d", "refs/remotes/origin/other", cwd=twin)
        self.assertIn("does not match the preview", self.cli(preview, path=twin)[1]["error"])
        self.git("update-ref", "refs/remotes/origin/other", self.oid)
        self.git("symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/other")
        self.assertIn("default branch", self.cli(ref="refs/heads/other")[1]["error"])
        self.git("symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
        self.git("update-ref", "-d", "refs/remotes/origin/other")
        (self.repo / "sub").mkdir()
        self.assertNotEqual(self.cli(path=self.repo / "sub")[0], 0)
        self.assertNotEqual(self.cli(ref="refs/heads/main")[0], 0)
        self.git("worktree", "add", "-q", str(self.home / "another"), self.branch)
        self.assertIn("checked out", self.cli()[1]["error"])
        self.assertNotEqual(self.cli(preview)[0], 0)
        self.assertNotEqual(self.cli(path=self.home / "another")[0], 0)
        self.git("worktree", "remove", str(self.home / "another"))
        self.git("update-ref", f"refs/remotes/origin/{self.branch}", self.oid)
        self.assertIn("unpushed", self.cli(preview)[1]["error"])
        self.git("update-ref", "-d", f"refs/remotes/origin/{self.branch}")
        self.unused()
        self.git("update-ref", self.ref, self.base)
        self.assertNotEqual(self.cli(preview)[0], 0)
        self.assertEqual(self.calls("confirm"), [])

    def test_missing_marker_and_helper_disappearing_never_execute(self):
        preview = self.preview()
        previews = self.calls("preview")
        self.helper.write_text(HELPER.replace(MARKER, MARKER.replace("/v2", "/v1")))
        self.assertIn("Update Orchestrator", self.cli()[1]["error"])
        self.assertIn("helper", self.cli(preview)[1]["error"])
        self.installed.unlink()
        self.assertIn("helper", self.cli()[1]["error"])
        self.assertEqual(self.calls("preview"), previews)
        self.unused()

    def test_confirm_does_not_execute_helper_replaced_during_inspection(self):
        preview = self.preview()
        self.tool("replacement", 'touch "$HOME/unsupported-ran"; exit 13')
        self.tool("git", '''
if [ -f "$HOME/bin/replacement" ]; then mv "$HOME/bin/replacement" "$HOME/bin/helper"; fi
exec /usr/bin/git "$@"
''')
        code, result = self.cli(preview)
        self.assertFalse((self.home / "unsupported-ran").exists(), result)
        self.assertEqual(code, 0, result)
        self.assertEqual(result["recovery_ref"], self.recovery)

    def test_does_not_enter_checkout_replaced_during_root_check(self):
        self.env["ITEM_REPO"] = str(self.repo)
        self.tool("git", '''
mv -- "$ITEM_REPO" "$ITEM_REPO.moved"
cp -a -- "$ITEM_REPO.moved" "$ITEM_REPO"
exec /usr/bin/git "$@"
''')
        code, result = self.cli()
        self.assertNotEqual(code, 0, result)
        self.assertIn("stable exact repository root", result["error"])
        self.assertEqual(self.calls("preview"), [])
        self.unused()

    def test_confirm_requires_the_canonical_path_from_preview(self):
        alias = "~/" + self.repo.name
        preview = self.preview(path=alias)
        self.assertEqual(preview["repo"], str(self.repo))
        code, result = self.cli(preview, path=alias)
        self.assertNotEqual(code, 0, result)
        self.unused()
        self.assertIn("canonical", result["error"])
        code, result = self.cli(preview, path=preview["repo"])
        self.assertEqual(code, 0, result)
        self.assertEqual(result["recovery_ref"], self.recovery)

    def test_remote_bound_to_both_discovered_and_observed_node(self):
        preview = self.preview(machine="away")
        self.assertEqual(preview["machine"], "away")
        self.assertNotEqual(self.cli(preview)[0], 0)
        for props in ({"online": False}, {"ambiguous": True}, {"observed_id": "wrong"}, {"peer_id": "new"}):
            self.tailnet(**props)
            self.assertNotEqual(self.cli(preview, machine="away")[0], 0)
        self.assertEqual((self.home / "ssh.calls").read_text().splitlines(), ["called"] * 3)
        self.unused()
        self.tailnet()
        code, result = self.cli(preview, machine="away")
        self.assertEqual(code, 0, result)
        self.assertEqual(self.calls("confirm")[0][1], "peer")

    def test_real_refusal_and_invalid_receipts_are_not_success(self):
        for mode in ("refusal", "protocol", "repo", "ref", "oid", "fingerprint", "switch_to", "restore",
                     "recovery_ref", "expires_at", "no-ref", "nonzero"):
            with self.subTest(mode=mode):
                preview = self.preview()
                (self.home / "mode").write_text(mode)
                code, result = self.cli(preview)
                recovery = self.recovery
                if recovery:
                    self.git("update-ref", "-d", recovery)
                self.git("update-ref", self.ref, self.oid)
                (self.home / "mode").unlink()
                self.assertNotEqual(code, 0, result)
                self.assertNotIn("restore", result)
                if mode in ("refusal", "nonzero"):
                    self.assertIn("<job>", result["error"])
                if mode == "nonzero":
                    self.assertEqual(result["recovery"]["recovery_ref"], recovery)
                    expiry = int(recovery.removeprefix(RECOVERY_NS).split("/", 1)[0])
                    expires_at = result["recovery"]["expires_at"].replace("Z", "+00:00")
                    self.assertEqual(datetime.fromisoformat(expires_at).timestamp(), expiry)
                else:
                    self.assertNotIn("recovery", result)

    def test_unexpirable_recovery_id_is_not_offered_even_when_ref_exists(self):
        self.reject_recovery(("invalid-id", "invalid-id-partial"), "1" * 32)

    def test_recovery_outside_seven_day_window_is_uncertain(self):
        self.reject_recovery(("expiry-past", "expiry-future", "expiry-past-partial", "expiry-future-partial"),
                             RECOVERY_ID)

    def reject_recovery(self, modes, transaction):
        for mode in modes:
            with self.subTest(mode=mode):
                preview = self.preview()
                (self.home / "mode").write_text(mode)
                code, result = self.cli(preview)
                recovery = self.recovery
                recovered = self.git("rev-parse", recovery)
                self.git("update-ref", self.ref, self.oid)
                self.git("update-ref", "-d", recovery)
                self.assertTrue(recovery.endswith(f"/{transaction}/{self.oid}"), recovery)
                self.assertEqual(recovered, self.oid)
                self.assertNotEqual(code, 0, result)
                self.assertIs(result.get("refresh"), True, result)
                self.assertNotIn("recovery", result)
                self.assertNotIn("restore", result)

    def calls(self, step):
        log = self.home / ("helper." + step)
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []

    def test_clean_current_branch_previews_switch_and_only_helper_can_confirm(self):
        (self.repo / "untracked").unlink()
        self.git("switch", "--", self.branch)
        preview = self.preview()
        self.assertEqual(preview["switch_to"], DEFAULT)
        self.unused()
        self.assertEqual(self.git("symbolic-ref", "HEAD"), self.ref)
        (self.repo / "untracked").write_text("keep")
        self.assertIn("not clean", self.cli(preview)[1]["error"])
        self.unused()
        self.assertEqual(self.git("symbolic-ref", "HEAD"), self.ref)
        (self.repo / "untracked").unlink()
        self.git("switch", "main")
        self.assertIn("does not match the preview", self.cli(preview)[1]["error"])
        self.unused()
        self.git("switch", "--", self.branch)
        code, result = self.cli(self.preview())
        self.assertEqual(code, 0, result)
        self.assertEqual(result["switch_to"], DEFAULT)
        self.assertEqual(self.git("symbolic-ref", "HEAD"), DEFAULT)
        self.assertEqual(self.git("rev-parse", "keep"), self.base)
        self.assertEqual(self.git("rev-parse", self.recovery), self.oid)

    def test_partial_switch_reports_error_without_unverified_recovery(self):
        (self.repo / "untracked").unlink()
        self.git("switch", "--", self.branch)
        preview = self.preview()
        (self.home / "mode").write_text("switch-only")
        code, result = self.cli(preview)
        self.assertNotEqual(code, 0, result)
        self.assertIn(f"switched to {DEFAULT}", result["error"])
        self.assertNotIn("recovery", result)
        self.assertEqual(self.git("symbolic-ref", "HEAD"), DEFAULT)
        self.assertEqual(self.git("rev-parse", self.ref), self.oid)

    def test_incomplete_or_out_of_namespace_previews_never_approve(self):
        for mode in ("bad-preview", "forged-switch"):
            with self.subTest(mode=mode):
                (self.home / "mode").write_text(mode)
                self.assertNotEqual(self.cli()[0], 0)
                self.unused()

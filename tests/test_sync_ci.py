"""A sync PR whose checks failed, a clean merge that broke the fork's tests, is handed to an agent on a claim of its
own: one agent per head, at most sync.CI_TRIES per PR, so it never loops."""

# pyright: basic

import datetime
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.dont_write_bytecode = True
from engine import agents, checks, config, review, sync
from test_sync import SyncCase

UTC = datetime.timezone.utc
FAR = datetime.datetime(2031, 1, 5, tzinfo=UTC)  # long after any commit these tests make
FAILED = "me/app: sync PR #1 checks failed: test"


class CiCase(SyncCase):
    REVIEW = False

    def setUp(self):
        super().setUp()
        self.spawned = []
        for patch in (
            mock.patch.object(sync.agents, "first", lambda: agents.PRESETS[0]),
            mock.patch.object(sync, "spawn", lambda *a, **k: self.spawned.append((a, k))),
            mock.patch.object(sync.socket, "gethostname", lambda: "box"),
            mock.patch.dict(os.environ, {"INVOCATION_ID": "", "CI": "true"}),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        config.set_review(enabled=self.REVIEW)

    def failing_pr(self):
        """A clean sync PR, ready, whose test check failed in Actions run 77; returns its head."""
        self.clock = datetime.datetime.now(UTC)
        self.commit_to(self.upstream, "a.txt", "1")
        self.assertEqual(self.run_forks(), [])
        head = self.tip("sync/upstream")
        self.gh.prs[0]["draft"] = False
        self.gh.runs[head] = ["completed success lint", "completed failure test"]
        self.gh.failed_logs["77"] = ("test", "FAIL: test_fork_feature\n")
        self.clock = FAR
        return head

    def agent_pushes(self, text="fixed"):
        """The agent's fix on top of its claim, then its exit, done well; returns its head."""
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp) / "w"
            self.git("clone", "-q", "-b", "sync/upstream", str(self.origin), str(work), cwd=Path(tmp))
            (work / "fix.txt").write_text(text)
            self.git("add", "fix.txt", cwd=work)
            self.git("commit", "-q", "-m", f"fix: {text}", cwd=work)
            self.git("push", "-q", "origin", "HEAD", cwd=work)
            head = self.git("rev-parse", "HEAD", cwd=work)
        run = (review.load("me/app") or {}).get("run") or {}
        if run.get("role") == "resolver":
            (self.base / "state/omaintain/agents/me-app.audit.md").write_text("Checked the fix.\n")
        Path(run.get("done") or agents.named("me/app", ".done")).write_text("0\n")
        return head

    def prompt(self):
        return Path(agents.named("me/app", ".prompt.md")).read_text()

    def subject(self, ref="sync/upstream"):
        return self.git("log", "-1", "--format=%s", ref, cwd=self.origin)


class CiFix(CiCase):
    def test_failed_checks_are_claimed_and_an_agent_gets_their_logs(self):
        head = self.failing_pr()
        self.assertEqual(self.run_forks(), [])
        claim = self.tip("sync/upstream")
        self.assertEqual(self.subject(), f"{sync.CLAIM_CI}{head}")
        self.assertEqual(self.git("rev-parse", f"{claim}^", cwd=self.origin), head)
        self.assertEqual(self.git("rev-parse", f"{claim}^{{tree}}", cwd=self.origin), self.git("rev-parse", f"{head}^{{tree}}", cwd=self.origin))
        self.assertEqual(len(self.spawned), 1)
        told = self.prompt()
        for fact in ("# Fix the failing checks", "Failed checks: test", "FAIL: test_fork_feature", "#1"):
            self.assertIn(fact, told)
        self.assertTrue(any("started Claude Code" in line and "on the failing checks" in line for line in self.said), self.said)
        self.assertEqual(self.gh.prs[0]["draft"], False)  # without review the agent readies nothing: it stays as it was

    def test_its_claim_waits_for_the_agent_and_its_fix_merges_once_checks_pass(self):
        self.failing_pr()
        self.run_forks()
        self.clock = datetime.datetime.now(UTC)
        self.assertEqual(self.run_forks(), [])  # the agent has its time
        self.assertTrue(any("waits for its agent" in line or "fixes" in line for line in self.said), self.said)
        fixed = self.agent_pushes()
        self.gh.runs[fixed] = ["completed success lint", "completed success test"]
        self.assertEqual(self.run_forks(), [])
        self.assertEqual([c for c in self.gh.calls if c[:2] == ("pr", "merge")][-1][-1], fixed)

    def test_an_agent_that_pushed_nothing_is_a_warning_and_no_second_agent_starts_on_the_same_head(self):
        self.failing_pr()
        self.run_forks()
        claim = self.tip("sync/upstream")
        Path(agents.named("me/app", ".done")).write_text("1\n")  # it gave up
        self.gh.runs[claim] = ["completed success lint", "completed failure test"]
        self.assertEqual(self.run_forks(), [f"{FAILED}: the agent didn't fix them"])
        self.assertEqual(self.run_forks(), [f"{FAILED}: the agent didn't fix them"])
        self.assertEqual((len(self.spawned), self.tip("sync/upstream")), (1, claim))

    def test_an_agent_that_failed_is_a_warning_at_once_and_its_pushed_fix_is_checked(self):
        self.failing_pr()
        self.run_forks()
        self.clock = datetime.datetime.now(UTC)  # well within the claim's wait
        fixed = self.agent_pushes()
        Path(agents.named("me/app", ".done")).write_text("1\n")  # then it failed
        self.gh.runs[fixed] = ["completed success lint", "completed success test"]
        self.assertEqual(self.run_forks(), ["me/app: sync PR #1: the agent fixing its checks failed (exit 1)"])
        self.assertEqual([c for c in self.gh.calls if c[:2] == ("pr", "merge")][-1][-1], fixed)

    def test_a_push_of_the_claim_that_fails_is_a_warning_not_a_moved_head(self):
        head = self.failing_pr()
        hook = self.origin / "hooks/pre-receive"
        hook.write_text("#!/bin/sh\necho denied >&2\nexit 1\n")
        hook.chmod(0o755)
        warned = self.run_forks()
        self.assertEqual(len(warned), 1, warned)
        self.assertIn("push of the claim on sync/upstream failed", warned[0])
        self.assertEqual((self.spawned, self.tip("sync/upstream")), ([], head))

    def test_after_three_agents_the_failing_checks_are_the_users(self):
        self.failing_pr()
        for attempt in range(sync.CI_TRIES):
            self.assertEqual(self.run_forks(), [])
            fixed = self.agent_pushes(f"try {attempt}")
            self.gh.runs[fixed] = ["completed success lint", "completed failure test"]
        self.assertEqual(self.run_forks(), [f"{FAILED}: 3 agents didn't fix them"])
        self.assertEqual(self.run_forks(), [f"{FAILED}: 3 agents didn't fix them"])
        self.assertEqual(len(self.spawned), sync.CI_TRIES)

    def test_with_the_agent_off_failed_checks_are_only_a_warning(self):
        head = self.failing_pr()
        config.set_setting("agent", False)
        self.assertEqual(self.run_forks(), [FAILED])
        self.assertEqual((self.spawned, self.tip("sync/upstream")), ([], head))

    def test_a_busy_agent_slot_waits_and_warns(self):
        head = self.failing_pr()
        with review.agent_slot("other") as free:
            self.assertTrue(free)
            self.assertEqual(self.run_forks(), [f"{FAILED}: an agent fixes them once the running one ends"])
        self.assertEqual((self.spawned, self.tip("sync/upstream")), ([], head))

    def test_a_dry_run_claims_nothing(self):
        head = self.failing_pr()
        self.assertEqual(self.run_forks(dry=True), [])
        self.assertIn(f"{FAILED}: would claim sync/upstream and start an agent", self.said)
        self.assertEqual((self.spawned, self.tip("sync/upstream")), ([], head))

    def test_unreadable_logs_still_start_the_agent(self):
        self.failing_pr()
        self.gh.failed_logs.clear()
        self.assertEqual(self.run_forks(), [])
        self.assertIn("(no log: the failed checks are not runs of GitHub Actions)", self.prompt())

    def test_upstream_news_wait_while_the_agent_fixes_the_checks(self):
        self.failing_pr()
        self.run_forks()
        claim = self.tip("sync/upstream")
        self.clock = datetime.datetime.now(UTC)
        self.commit_to(self.upstream, "b.txt", "2")
        self.assertEqual(self.run_forks(now=True), [])
        self.assertEqual(self.tip("sync/upstream"), claim)  # its claim is not clobbered

    def test_a_ci_claim_still_marks_the_pr_as_an_agents(self):
        self.failing_pr()
        self.run_forks()
        job = sync.Job(sync.Fork("me/app", "up/app"), str(self.origin), True, self.said.append, self.said.append)
        job.base = "main"
        self.assertTrue(job.carries_claim(self.tip("sync/upstream")))


class LocalChecks(CiCase):
    def test_the_local_checks_log_tail_is_the_agents_input(self):
        head = self.failing_pr()
        config.set_fork("me/app", "localChecks", True)
        os.makedirs(checks.folder("me/app"), exist_ok=True)
        Path(checks.named("me/app", head, ".log")).write_text("x" * 20000 + "LOCAL FAIL: test_y\n")
        job = sync.Job(sync.Fork("me/app", "up/app"), str(self.origin), True, self.said.append, self.said.append)
        found = job.failed_logs(sync.PR(1, head, sync.TITLE), ["local checks"])
        self.assertTrue(found.endswith("LOCAL FAIL: test_y\n"))
        self.assertLessEqual(len(found), review.FINDINGS_MAX)


class Reviewed(CiCase):
    REVIEW = True

    def setUp(self):
        super().setUp()
        self.comments = []
        fake = self.gh

        def gh(slug, *args, json_out=False):
            if args[:2] == ("pr", "comment"):
                self.comments.append(args[args.index("--body") + 1])
                return 0, ""
            if args[:2] == ("pr", "view"):
                return 0, '{"body": "Syncs upstream."}'
            if args[:2] == ("pr", "edit") and "--body-file" in args:
                return 0, ""
            if args[0] == "api" and any(a.endswith("/issues/1/comments") for a in args):
                return 0, "\n".join(f'["OWNER", {body!r}]'.replace("'", '"') for body in self.comments)
            return fake(slug, *args, json_out=json_out)

        patch = mock.patch.object(sync.github, "gh", gh)
        patch.start()
        self.addCleanup(patch.stop)

    def test_a_failed_push_of_the_claim_puts_the_pr_back_to_ready(self):
        head = self.failing_pr()
        hook = self.origin / "hooks/pre-receive"
        hook.write_text("#!/bin/sh\nexit 1\n")
        hook.chmod(0o755)
        warned = self.run_forks()
        self.assertEqual(len(warned), 1, warned)
        self.assertIn("push of the claim on sync/upstream failed", warned[0])
        self.assertIn(("pr", "ready", "--undo", "1"), self.gh.calls)
        self.assertEqual((self.gh.prs[0]["draft"], self.tip("sync/upstream"), self.spawned), (False, head, []))

    def test_the_ci_claim_drafts_the_pr_and_starts_a_review_loop_of_its_own(self):
        head = self.failing_pr()
        self.comments.append(review.mark("clean", head, head))  # an earlier claim's clean review of this head
        self.assertEqual(self.run_forks(), [])
        claim = self.tip("sync/upstream")
        self.assertIn(("pr", "ready", "--undo", "1"), self.gh.calls)
        self.assertTrue(self.gh.prs[0]["draft"])
        self.assertEqual(self.git("log", "-1", "--format=%b", claim, cwd=self.origin), "omaintain on box\nreview: on")
        loop = review.load("me/app")
        self.assertEqual((loop["claim"], loop["phase"], loop["facts"]["checks"]), (claim, "resolving", ["test"]))
        self.assertIn(agents.NO_READY, self.prompt())
        self.assertEqual([c for c in self.gh.calls if c[:2] == ("pr", "merge")], [])

    def test_the_reviewer_is_told_of_the_failed_checks(self):
        self.failing_pr()
        self.run_forks()
        state = review.load("me/app")
        told = review.reviewer_prompt("me/app", {**state, "reviewed": "abc"}, "def", "/verdict")
        self.assertIn("Checks that failed, which the other agent fixed: test.", told)
        self.assertNotIn("Files that conflicted", told)


if __name__ == "__main__":
    unittest.main()

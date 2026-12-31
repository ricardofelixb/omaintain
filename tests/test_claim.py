"""A conflicting upstream merge is claimed for an agent, whose PR is left alone until it has had its time and then
merges under the agent's check rules."""

# pyright: basic

import datetime
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stdout
from copy import copy
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.dont_write_bytecode = True
from engine import agents, config, github, review, schedule, seen, status, sync
from support import listed, load_entry
from test_sync import FakeGh, SyncCase

UTC = datetime.timezone.utc
FAR = datetime.datetime(2031, 1, 5, tzinfo=UTC)  # long after any commit these tests make
CLAIM = "Claim: an agent resolves the conflicts with upstream "
STUCK = "me/app: upstream sync conflicts in README: the agent didn't resolve them (PR #1)"


class ClaimCase(SyncCase):
    def setUp(self):
        super().setUp()
        self.spawned = []  # (args, kwargs) of each agent started
        for patch in (
            mock.patch.object(sync.agents, "first", lambda: agents.PRESETS[0]),
            mock.patch.object(sync, "spawn", lambda *a, **k: self.spawned.append((a, k))),
            mock.patch.object(sync.socket, "gethostname", lambda: "box"),
            mock.patch.dict(os.environ, {"INVOCATION_ID": "", "CI": "true"}),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        config.set_review(enabled=self.REVIEW)

    REVIEW = False  # e01's rules: a claim without `review: on`

    def advance(self, hours):
        """The clock `hours` from now. Commits the run makes are dated by the real clock, whatever self.clock says."""
        self.clock = datetime.datetime.now(UTC) + datetime.timedelta(hours=hours)

    def conflict(self):
        """The fork and upstream change the same line; returns upstream's tip."""
        self.commit_to(self.origin, "README", "the fork's line\n")
        return self.commit_to(self.upstream, "README", "their line\n")

    def another_conflict(self):
        other = copy(self)
        other.base = self.base / "other"
        other.base.mkdir()
        other.build("main", "main")
        other.conflict()
        config.set_enabled("me/other", True)
        self.listing.append(listed("me/other", "up/other"))
        remote, gh, fake = github.remote_url, github.gh, FakeGh(other)
        urls = {"me/other": str(other.origin), "up/other": str(other.upstream)}
        for patch in (
            mock.patch.object(github, "remote_url", lambda slug: urls[slug] if slug in urls else remote(slug)),
            mock.patch.object(github, "gh", lambda slug, *a, **k: (fake if slug in urls else gh)(slug, *a, **k)),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def keep_agent_running(self):
        """Use a real, harmless child so a later run can see the process start and exit."""
        child = subprocess.Popen(["sleep", "60"])
        self.addCleanup(child.wait)
        self.addCleanup(child.terminate)
        return child

    def claimed_run(self):
        """A run that claims a conflict; returns (upstream's tip, the claim)."""
        self.advance(0)
        theirs = self.conflict()
        self.assertEqual(self.run_forks(), [])
        return theirs, self.tip("sync/upstream")

    def agent_pushes(self):
        """The agent's merge of upstream onto the claim, then its exit, done well; returns its head."""
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp) / "w"
            self.git("clone", "-q", "-b", "sync/upstream", str(self.origin), str(work), cwd=Path(tmp))
            self.git("remote", "add", "upstream", str(self.upstream), cwd=work)
            self.git("fetch", "-q", "upstream", cwd=work)
            self.git("merge", "-q", "-X", "theirs", "-m", "Merge upstream", "upstream/main", cwd=work)
            self.git("push", "-q", "origin", "HEAD", cwd=work)
            head = self.git("rev-parse", "HEAD", cwd=work)
        self.agent_exits()
        return head

    def agent_exits(self):
        """The loop's current run ends well, a resolver with its self-audit: its exit code is what the loop reads."""
        run = (review.load("me/app") or {}).get("run") or {}
        done = run.get("done")
        if run.get("role") == "resolver":
            (self.agent_dir() / "me-app.audit.md").write_text("Checked the merge.\n")
        if done:
            Path(done).write_text("0\n")

    def agent_dir(self):
        return self.base / "state/omaintain/agents"

    def left(self):
        """What the agents folder holds of the forks, without the machine's own record of its agent."""
        return sorted(path.name for path in self.agent_dir().iterdir() if not path.name.startswith("."))

    def merges(self):
        return [c for c in self.gh.calls if c[:2] == ("pr", "merge")]

    def readies(self):
        return [c for c in self.gh.calls if c[:2] == ("pr", "ready")]

    def pushed_a_while_ago(self, head):
        """This machine saw head when the agent pushed it, long before the clock now."""
        seen.note("me/app", head, datetime.datetime.now(UTC))


class Claim(ClaimCase):
    # -- the claim

    def test_a_second_fork_waits_for_the_first_resolver_to_exit(self):
        self.advance(0)
        self.conflict()
        self.another_conflict()
        child = self.keep_agent_running()
        with mock.patch.object(sync, "spawn", side_effect=[child, None]) as spawn:
            self.assertEqual(self.run_forks(slugs=("me/other", "me/app")), [])
            self.assertEqual([Path(c.kwargs["cwd"]).name for c in spawn.call_args_list], ["me-app"])
            self.assertEqual(status.agent_of(self.report(), "me/other"), {"waiting": True})
            self.assertEqual(self.run_forks(slugs=("me/other",)), [])
            self.assertEqual(spawn.call_count, 1)
            child.terminate()
            child.wait()
            self.assertEqual(self.run_forks(slugs=("me/app", "me/other")), [])
            self.assertEqual([Path(c.kwargs["cwd"]).name for c in spawn.call_args_list], ["me-app", "me-other"])
            self.assertFalse(status.agent_of(self.report(), "me/other").get("waiting"))

    def test_sync_now_stays_queued_through_a_failed_check(self):
        self.advance(0)
        self.assertEqual(self.run_forks(), [])  # no news, so the slot has been serviced
        self.conflict()
        self.another_conflict()
        child = self.keep_agent_running()
        with mock.patch.object(sync, "spawn", side_effect=[child, None]) as spawn:
            self.assertEqual(self.run_forks(slugs=("me/other",)), [])
            self.assertEqual(self.run_forks(now=True), [])
            self.assertEqual(status.agent_of(self.report(), "me/app"), {"waiting": True})
            with mock.patch.object(github, "fork_list", return_value={"state": "error", "forks": [], "message": "listing failed"}):
                self.assertEqual(self.run_forks(), ["me/app: listing failed"])
            self.assertEqual(status.agent_of(self.report(), "me/app"), {"waiting": True})
            child.terminate()
            child.wait()
            with mock.patch.object(sync.Job, "prepare", side_effect=sync.Failed("fetch failed")):
                self.assertEqual(self.run_forks(), ["me/app: fetch failed"])
            self.assertEqual(self.run_forks(), [])
            self.assertEqual(spawn.call_count, 2)
            self.assertTrue(self.has_branch("sync/upstream"))
            self.assertFalse(status.agent_of(self.report(), "me/app").get("waiting"))

    def test_a_conflict_is_claimed_with_a_draft_pr_and_an_agent_is_started(self):
        theirs, claim = self.claimed_run()
        main = self.tip("main")
        self.assertEqual(self.merge_parents("sync/upstream"), [claim, main])  # the fork's tree on top of its default
        self.assertEqual(self.git("rev-parse", f"{claim}^{{tree}}", cwd=self.origin), self.git("rev-parse", f"{main}^{{tree}}", cwd=self.origin))
        self.assertEqual(self.git("log", "-1", "--format=%s", claim, cwd=self.origin), f"{CLAIM}{theirs}")
        self.assertEqual(self.git("log", "-1", "--format=%b", claim, cwd=self.origin), "omaintain on box")
        ((pr,),) = [(p,) for p in self.gh.prs]
        self.assertEqual((pr["title"], pr["draft"]), ("chore(sync): merge upstream", True))
        self.assertEqual(len(self.spawned), 1)
        self.assertEqual(
            [self.said[0], self.said[2]],
            ["me/app: claimed sync/upstream for an agent: conflicts in README", f"me/app: started Claude Code (default model, default effort) on the conflicts, writing to {self.agent_dir() / 'me-app.log'}"],
        )

    def test_the_agent_runs_in_a_checkout_the_engine_made_with_the_prompt(self):
        theirs, claim = self.claimed_run()
        ((args, kwargs),) = self.spawned
        checkout = self.agent_dir() / "me-app"
        prompt = self.agent_dir() / "me-app.prompt.md"
        self.assertEqual(kwargs["cwd"], str(checkout))
        ran = f"claude -p --dangerously-skip-permissions --output-format stream-json --verbose < {prompt}"
        self.assertEqual(args[0][-2:], ["-lc", agents.clearing(ran, agents.tmp_dir("me/app"))])  # no loop to wake: its exit sweeps when no run is to come
        self.assertEqual(args[0][args[0].index("--after") + 1], review.ending(str(self.agent_dir() / "me-app.done"), "me/app"))
        self.assertNotIn("CI", kwargs["env"])
        self.assertEqual(self.git("rev-parse", "HEAD", cwd=checkout), claim)
        self.assertEqual(self.git("branch", "--show-current", cwd=checkout), "sync/upstream")
        text = prompt.read_text()
        for fact in ("me/app", "README", theirs, "#1", str(checkout)):
            self.assertIn(fact, text)
        self.assertEqual(kwargs["env"]["OMAINTAIN_PR_BODY"], agents.pr_body_path("me/app", 1))
        self.assertIn(f"PR description: {agents.pr_body_path('me/app', 1)}", text)
        self.assertIn("# Pull request format", text)
        self.assertIn("Conflicting files:", self.gh.prs[0]["body"])
        self.assertIn("- `README`", self.gh.prs[0]["body"])
        self.assertIn(agents.instructions(), text)

    def test_the_agent_checkout_is_not_one_of_the_run_clones_and_the_log_survives_the_next_run(self):
        self.claimed_run()
        (self.agent_dir() / "me-app.log").write_text("the agent's output\n")
        self.assertEqual(self.run_forks(), [])
        self.assertEqual(self.work_dirs(), [])
        self.assertEqual((self.agent_dir() / "me-app.log").read_text(), "the agent's output\n")

    def test_a_conflict_with_no_agent_installed_claims_nothing_and_warns(self):
        self.advance(0)
        self.conflict()
        before = self.refs()
        with mock.patch.object(sync.agents, "first", lambda: None):
            self.assertEqual(self.run_forks(), ["me/app: upstream sync conflicts in README: no agent is installed to resolve them"])
        self.assertEqual((self.refs(), self.creates(), self.spawned), (before, [], []))

    def test_a_dry_run_only_says_it_would_claim(self):
        self.advance(0)
        self.conflict()
        before = self.refs()
        self.assertEqual(self.run_forks(dry=True), [])
        self.assertEqual(self.said, ["me/app: conflicts in README: would claim sync/upstream and start an agent"])
        self.assertEqual((self.refs(), self.creates(), self.spawned, self.agent_dir().exists()), (before, [], [], False))

    def test_a_conflict_in_many_files_names_five(self):
        self.advance(0)
        for name in "abcdefg":
            self.commit_to(self.origin, name, "fork\n")
            self.commit_to(self.upstream, name, "upstream\n")
        self.run_forks(dry=True)
        self.assertEqual(self.said, ["me/app: conflicts in a, b, c, d, e and 2 more: would claim sync/upstream and start an agent"])

    def test_another_machine_that_claimed_first_leaves_no_second_agent(self):
        self.advance(0)
        theirs = self.conflict()
        main = self.tip("main")

        def other_machine_first():  # it lands its claim between this run's look and its push
            claim = self.git("commit-tree", f"{main}^{{tree}}", "-p", main, "-m", f"{CLAIM}{theirs}", "-m", "x on other", cwd=self.origin)
            self.git("update-ref", "refs/heads/sync/upstream", claim, cwd=self.origin)
            return agents.PRESETS[0]

        with mock.patch.object(sync.agents, "first", other_machine_first):
            self.assertEqual(self.run_forks(), [])
        self.assertEqual((self.spawned, self.creates()), ([], []))
        self.assertIn("me/app: another machine claimed the upstream sync conflicts", self.said)

    # -- waiting for the agent

    def test_a_young_claim_is_waited_for_with_no_second_agent(self):
        self.claimed_run()
        before = self.refs()
        self.said.clear()
        self.advance(5)
        self.assertEqual(self.run_forks(), [])
        self.assertEqual((self.refs(), len(self.spawned), len(self.gh.prs)), (before, 1, 1))
        self.assertEqual(self.said, ["me/app: an agent resolves the upstream sync conflicts (PR #1)"])

    def test_an_old_claim_with_its_pr_open_is_a_warning(self):
        self.claimed_run()
        self.advance(7)
        self.assertEqual(self.run_forks(), [STUCK])
        self.assertEqual(len(self.spawned), 1)

    def test_an_old_claim_whose_pr_was_closed_is_not_a_warning(self):
        self.claimed_run()
        self.gh.prs.clear()
        self.advance(7)
        self.said.clear()
        self.assertEqual(self.run_forks(), [])
        self.assertEqual(self.said, ["me/app: the sync PR was closed: upstream sync conflicts in README wait for the next sync"])

    def test_news_from_upstream_wait_for_an_agent_still_at_work_even_when_sync_now(self):
        self.claimed_run()
        self.commit_to(self.upstream, "more.txt", "news")
        before = self.refs()
        self.advance(5)
        self.assertEqual(self.run_forks(now=True), [])
        self.assertEqual((self.refs(), len(self.spawned)), (before, 1))

    def test_news_after_the_week_claim_again_on_top_of_the_old_claim(self):
        theirs, claim = self.claimed_run()
        newer = self.commit_to(self.upstream, "README", "their newer line\n")
        self.advance(24 * 8)
        self.assertEqual(self.run_forks(), [])
        tip = self.tip("sync/upstream")
        self.assertEqual(self.merge_parents("sync/upstream"), [tip, claim])
        self.assertEqual(self.git("log", "-1", "--format=%s", tip, cwd=self.origin), f"{CLAIM}{newer}")
        self.assertEqual(len(self.spawned), 2)
        self.assertEqual(len(self.gh.prs), 1)  # the open PR carries the new claim

    def test_news_within_the_week_of_an_old_claim_wait_for_the_weekly_sync(self):
        self.claimed_run()
        self.commit_to(self.upstream, "README", "their newer line\n")
        before = self.refs()
        self.advance(24 * 2)
        self.said.clear()
        self.assertEqual(self.run_forks(), [STUCK])
        self.assertEqual((self.refs(), len(self.spawned)), (before, 1))

    def test_the_forks_own_commit_does_not_go_on_top_of_a_claim(self):
        _, claim = self.claimed_run()
        self.commit_to(self.origin, "other.txt", "the fork's newer work\n")
        self.advance(1)
        self.assertEqual(self.run_forks(), [])
        self.assertEqual((self.tip("sync/upstream"), len(self.spawned)), (claim, 1))

    def test_a_fork_commit_conflicting_with_an_open_sync_pr_is_claimed_once_the_week_is_up(self):
        self.advance(0)
        self.commit_to(self.upstream, "a.txt", "upstream\n")
        self.assertEqual(self.run_forks(), [])  # an ordinary sync PR
        pr_tip = self.tip("sync/upstream")
        self.commit_to(self.origin, "a.txt", "the fork's line\n")  # conflicts with the PR's a.txt
        self.advance(1)
        self.assertEqual(self.run_forks(), [])
        self.assertEqual((self.tip("sync/upstream"), self.spawned), (pr_tip, []))  # held for the week
        self.assertIn("me/app: upstream sync conflicts in a.txt wait for the next sync", self.said)
        self.advance(24 * 8)
        self.assertEqual(self.run_forks(), [])
        self.assertEqual(self.git("log", "-1", "--format=%s", self.tip("sync/upstream"), cwd=self.origin)[: len(CLAIM)], CLAIM)
        self.assertEqual(len(self.spawned), 1)

    def test_a_claim_on_top_of_an_open_pr_tells_the_agent_to_merge_the_forks_default_branch_too(self):
        self.advance(0)
        self.commit_to(self.upstream, "a.txt", "upstream\n")
        self.assertEqual(self.run_forks(), [])
        self.commit_to(self.origin, "a.txt", "the fork's line\n")
        self.advance(24 * 8)
        self.assertEqual(self.run_forks(), [])
        ((_, kwargs),) = self.spawned
        checkout = Path(kwargs["cwd"])
        main = self.tip("main")
        text = (self.agent_dir() / "me-app.prompt.md").read_text()
        self.assertIn("also merge `origin/main`", text)
        self.assertEqual(self.git("rev-parse", "origin/main", cwd=checkout), main)

    def test_a_claim_of_the_old_maintenance_is_honored(self):
        self.advance(0)
        theirs = self.conflict()
        main = self.tip("main")
        claim = self.git("commit-tree", f"{main}^{{tree}}", "-p", main, "-m", f"{CLAIM}{theirs}", "-m", "maintenance/forks.py on laptop", cwd=self.origin)
        self.git("update-ref", "refs/heads/sync/upstream", claim, cwd=self.origin)
        self.gh.prs.append({"number": 1, "head": "sync/upstream", "base": "main", "title": sync.TITLE, "draft": True})
        before = self.refs()
        self.assertEqual(self.run_forks(), [])
        self.assertEqual((self.refs(), self.spawned), (before, []))
        self.assertIn("me/app: an agent resolves the upstream sync conflicts (PR #1)", self.said)

    # -- the agent's PR

    def test_the_agents_pr_is_left_alone_while_its_agent_may_still_work(self):
        self.claimed_run()
        head = self.agent_pushes()
        self.gh.runs[head] = ["completed success CI"]
        self.advance(2)
        self.said.clear()
        self.assertEqual(self.run_forks(), [])
        self.assertEqual((self.readies(), self.merges()), ([], []))
        self.assertEqual(self.said, ["me/app: sync PR #1 waits for its agent"])

    def test_a_successful_local_agent_no_longer_holds_its_young_pr(self):
        self.claimed_run()
        head = self.agent_pushes()
        (self.agent_dir() / "me-app.done").write_text("0\n")
        self.gh.prs[0]["draft"] = False
        self.gh.runs[head] = ["in_progress null CI"]
        self.advance(1 / 6)
        self.said.clear()
        self.assertEqual(self.run_forks(), [])
        self.assertIn("me/app: sync PR #1 waits for its checks", self.said)
        self.assertNotIn("me/app: sync PR #1 waits for its agent", self.said)
        self.gh.runs[head] = ["completed success CI"]
        self.assertEqual(self.run_forks(), [])
        self.assertEqual(len(self.merges()), 1)

    def test_an_agent_that_still_runs_or_failed_keeps_its_young_pr_waiting(self):
        child = self.keep_agent_running()
        with mock.patch.object(sync, "spawn", return_value=child):
            self.claimed_run()
        head = self.agent_pushes()  # and goes on working
        self.gh.prs[0]["draft"] = False
        self.gh.runs[head] = ["completed success CI"]
        self.advance(1 / 6)
        for code in (None, "1\n"):  # running, then exited with a failure
            if code:
                child.terminate()
                child.wait()
                (self.agent_dir() / "me-app.done").write_text(code)
            self.said.clear()
            self.assertEqual(self.run_forks(), [])
            self.assertEqual(self.said, ["me/app: sync PR #1 waits for its agent"])
        self.assertEqual(self.merges(), [])

    def test_a_success_of_an_earlier_claims_agent_does_not_free_a_newer_claims_pr(self):
        self.claimed_run()
        (self.agent_dir() / "me-app.done").write_text("0\n")
        os.utime(self.agent_dir() / "me-app.done", (time.time() - 3600, time.time() - 3600))  # before this claim
        head = self.agent_pushes()  # another machine's agent, say
        self.gh.prs[0]["draft"] = False
        self.gh.runs[head] = ["completed success CI"]
        self.advance(1 / 6)
        self.assertEqual(self.run_forks(), [])
        self.assertIn("me/app: sync PR #1 waits for its agent", self.said)
        self.assertEqual(self.merges(), [])

    def test_a_successful_agents_exit_merges_its_pr_whose_checks_passed(self):
        self.claimed_run()
        head = self.agent_pushes()
        self.gh.prs[0]["draft"] = False
        self.gh.runs[head] = ["completed success CI"]
        (self.agent_dir() / "me-app.done").write_text("0\n")
        self.advance(1 / 6)
        with redirect_stdout(io.StringIO()):
            self.assertEqual(load_entry().main(["--here", "step", "me/app"]), 0)  # what the agent's exit wakes
        self.assertEqual(self.merges(), [("pr", "merge", "1", "--merge", "--delete-branch", "--match-head-commit", head)])

    def test_a_successful_agents_exit_watches_its_pr_while_its_checks_run(self):
        self.claimed_run()
        head = self.agent_pushes()
        self.gh.prs[0]["draft"] = False
        self.gh.runs[head] = ["in_progress null CI"]
        (self.agent_dir() / "me-app.done").write_text("0\n")
        self.advance(1 / 6)
        with mock.patch.object(sync.watch, "keep") as keep, redirect_stdout(io.StringIO()):
            self.assertEqual(load_entry().main(["--here", "step", "me/app"]), 0)
        self.assertEqual(keep.call_args.args[:3], ("fork", "me/app", 1))
        self.assertTrue(keep.call_args.kwargs["poll"])
        self.assertEqual(self.merges(), [])

    def test_the_engines_own_merge_onto_an_agents_pr_does_not_restart_its_wait(self):
        self.claimed_run()
        self.agent_pushes()  # an agent this runner can't see: it waits out its time
        self.advance(7)
        self.commit_to(self.upstream, "news.txt", "upstream's newer work\n")
        self.said.clear()
        with mock.patch.dict(os.environ, {"GIT_COMMITTER_DATE": self.clock.isoformat()}):  # the engine merges now
            self.assertEqual(self.run_forks(now=True), [])
        self.assertIn("me/app: pushed sync/upstream", self.said)
        self.assertNotIn("me/app: sync PR #1 waits for its agent", self.said)
        self.assertEqual(self.readies(), [("pr", "ready", "1")])

    def test_the_fork_commit_waits_for_a_young_agent_pr_instead_of_moving_its_branch(self):
        self.claimed_run()
        head = self.agent_pushes()
        self.commit_to(self.origin, "other.txt", "the fork's newer work\n")
        self.advance(2)
        self.said.clear()
        self.assertEqual(self.run_forks(), [])
        self.assertEqual(self.tip("sync/upstream"), head)
        self.assertIn("me/app: sync PR #1 waits for its agent", self.said)
        self.assertNotIn("me/app: pushed sync/upstream", self.said)

    def test_the_agents_draft_is_readied_when_old_and_merged_on_a_later_run(self):
        self.claimed_run()
        head = self.agent_pushes()
        self.pushed_a_while_ago(head)
        self.gh.runs[head] = ["completed success CI"]
        self.clock = FAR
        self.assertEqual(self.run_forks(), [])
        self.assertEqual((self.readies(), self.merges()), ([("pr", "ready", "1")], []))
        self.assertFalse(self.gh.prs[0]["draft"])
        self.assertEqual(self.run_forks(), [])
        self.assertEqual(self.merges(), [("pr", "merge", "1", "--merge", "--delete-branch", "--match-head-commit", head)])
        self.assertEqual(self.git("show", "main:README", cwd=self.origin), "their line")  # the agent's resolution landed

    def checked(self, runs, required=None):
        self.claimed_run()
        head = self.agent_pushes()
        self.pushed_a_while_ago(head)
        self.gh.prs[0]["draft"] = False
        self.gh.runs[head] = runs
        self.gh.required = required
        self.clock = FAR
        return head

    def test_an_agents_pr_waits_for_every_check_but_the_clas(self):
        head = self.checked(["completed success CI", "completed success lint", "in_progress null e2e"], required=["CI"])
        self.assertEqual(self.run_forks(), [])
        self.assertEqual(self.merges(), [])  # the slow e2e is not required, but an agent's PR answers to it too
        self.assertIn("me/app: sync PR #1 waits for its checks", self.said)
        self.gh.runs[head] = ["completed success CI", "completed failure CLA check"]
        self.assertEqual(self.run_forks(), [])
        self.assertEqual(len(self.merges()), 1)  # the CLA's failure means nothing to a fork

    def test_an_agents_pr_with_a_failed_check_that_is_not_required_is_a_warning(self):
        self.checked(["completed success CI", "completed failure e2e"], required=["CI"])
        config.set_setting("agent", False)  # with the agent on, it takes failing checks: see test_sync_ci
        self.assertEqual(self.run_forks(), ["me/app: sync PR #1 checks failed: e2e"])
        self.assertEqual(self.merges(), [])

    def test_status_judges_an_agents_pr_by_the_agent_rules_too(self):
        self.checked(["completed success CI", "completed failure lint"], required=["CI"])
        config.set_setting("agent", False)  # with the agent on, it takes failing checks: see test_sync_ci
        self.assertEqual(self.run_forks(), ["me/app: sync PR #1 checks failed: lint"])
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(load_entry().main(["status", "--json"]), 0)
        fork = next(f for f in json.loads(out.getvalue())["forks"] if f["slug"] == "me/app")
        self.assertEqual((fork["pr"]["checks"], fork["pr"]["failed"]), ("failed", ["lint"]))
        self.assertEqual(fork["needsYou"], [{"kind": "checks-failed", "text": "sync PR #1 checks failed: lint"}])

    def test_status_finds_an_agents_pr_another_machine_claimed(self):
        self.checked(["completed success CI", "completed failure lint"], required=["CI"])
        config.set_setting("agent", False)  # with the agent on, it takes failing checks: see test_sync_ci
        self.run_forks()
        os.remove(self.report_path())  # this machine's report knows nothing of the PR
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(load_entry().main(["status", "--json"]), 0)
        fork = next(f for f in json.loads(out.getvalue())["forks"] if f["slug"] == "me/app")
        self.assertEqual((fork["pr"]["checks"], fork["pr"]["failed"]), ("failed", ["lint"]))

    def status_of_the_fork(self):
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(load_entry().main(["status", "--json"]), 0)
        return next(f for f in json.loads(out.getvalue())["forks"] if f["slug"] == "me/app")

    def test_status_does_not_judge_a_pr_by_the_ordinary_rules_when_the_claim_lookup_fails(self):
        self.checked(["completed success CI", "completed failure lint"], required=["CI"])
        self.gh.claims_down = True
        self.assertEqual(self.status_of_the_fork()["pr"]["checks"], "unknown")

    def test_status_finds_a_claim_far_back_in_a_long_history(self):
        self.advance(0)
        self.commit_to(self.upstream, "a.txt", "upstream\n")
        with tempfile.TemporaryDirectory() as tmp:  # many upstream commits, in one clone
            work = Path(tmp) / "w"
            self.git("clone", "-q", self.upstream, str(work), cwd=Path(tmp))
            for n in range(255):
                (work / f"f{n}").write_text("x")
                self.git("add", f"f{n}", cwd=work)
                self.git("commit", "-q", "-m", f"change f{n}", cwd=work)
            self.git("push", "-q", "origin", "HEAD", cwd=work)
        self.assertEqual(self.run_forks(), [])  # an ordinary sync PR with all of them
        self.commit_to(self.origin, "a.txt", "the fork's line\n")
        self.advance(24 * 8)
        self.assertEqual(self.run_forks(), [])  # the claim, on top of the PR's 256 commits
        head = self.agent_pushes()
        self.pushed_a_while_ago(head)
        self.gh.prs[0]["draft"] = False
        self.gh.runs[head] = ["completed success CI", "completed failure lint"]
        self.gh.required = ["CI"]
        self.clock = FAR
        self.assertEqual(self.status_of_the_fork()["pr"]["checks"], "failed")

    def test_a_young_claim_whose_pr_was_closed_is_left_untouched_even_when_forced(self):
        _, claim = self.claimed_run()
        self.gh.prs.clear()
        self.commit_to(self.upstream, "README", "the fork's line\n")
        self.advance(1)
        self.assertEqual(self.run_forks(now=True), [])
        self.assertEqual((self.tip("sync/upstream"), len(self.creates()), len(self.gh.prs)), (claim, 1, 0))

    def test_a_young_claim_is_left_untouched_even_when_forced_and_upstream_now_merges_clean(self):
        _, claim = self.claimed_run()
        self.commit_to(self.upstream, "README", "the fork's line\n")  # upstream now agrees with the fork
        self.advance(1)
        self.assertEqual(self.run_forks(now=True), [])
        self.assertEqual((self.tip("sync/upstream"), len(self.spawned)), (claim, 1))
        self.assertIn("me/app: an agent resolves the upstream sync conflicts (PR #1)", self.said)

    def test_an_agents_pr_still_answers_to_the_required_statuses(self):
        head = self.checked(["completed success CI"], required=["CI", "ci/status"])
        config.set_setting("agent", False)  # with the agent on, it takes failing checks: see test_sync_ci
        self.gh.statuses[head] = ["failure ci/status"]
        self.assertEqual(self.run_forks(), ["me/app: sync PR #1 checks failed: ci/status"])
        self.gh.statuses[head] = ["success ci/status"]
        self.assertEqual(self.run_forks(), [])
        self.assertEqual(len(self.merges()), 1)

    def test_a_required_check_that_never_ran_on_an_agents_pr_is_a_warning(self):
        self.checked(["completed success lint"], required=["CI"])
        self.assertEqual(self.run_forks(), ["me/app: sync PR #1: its required checks didn't all run"])

    def test_a_pr_that_is_not_an_agents_still_waits_only_for_the_required_checks(self):
        self.advance(0)
        self.commit_to(self.upstream, "a.txt", "1")
        self.assertEqual(self.run_forks(), [])
        head = self.tip("sync/upstream")
        self.gh.runs[head] = ["completed success CI", "completed failure e2e"]
        self.gh.required = ["CI"]
        self.assertEqual(self.run_forks(), [])
        self.assertEqual(len(self.merges()), 1)

    def test_an_agents_merge_that_rewrote_a_fork_line_merges_once_checks_pass(self):
        self.claimed_run()
        head = self.agent_pushes()
        self.pushed_a_while_ago(head)
        self.gh.prs[0]["draft"] = False
        self.gh.runs[head] = ["completed success CI"]
        self.clock = FAR
        self.assertEqual(self.run_forks(), [])
        self.assertEqual(self.git("show", "main:README", cwd=self.origin), "their line")  # the fork's line is gone

    def test_a_claim_the_agent_has_not_pushed_over_is_left_to_the_claim_rules(self):
        self.claimed_run()
        self.advance(7)
        self.assertEqual(self.run_forks(), [STUCK])
        self.assertEqual((self.readies(), self.merges()), ([], []))  # a draft with only the claim is not readied


class Sweep(ClaimCase):
    """Without a review loop nothing ends the agent's run for the engine: each run sweeps what no loop holds."""

    def test_the_last_fork_switched_off_is_swept_with_no_run_to_come(self):
        self.claimed_run()  # its agent is over
        (self.agent_dir() / "gone-fork/.git").mkdir(parents=True)
        with mock.patch.object(schedule, "keep"), redirect_stdout(io.StringIO()):
            self.assertEqual(load_entry().main(["--here", "disable", "me/app"]), 0)
        self.assertEqual(self.left(), ["me-app.log"])
        for folder in ("gone-fork/.git", "left-fork/.git"):
            (self.agent_dir() / folder).mkdir(parents=True)
        self.assertEqual(sync.run_forks([], False, self.said.append), [])  # a run with no fork to tend
        self.assertEqual(self.left(), ["me-app.log"])
        (self.agent_dir() / "gone-fork/.git").mkdir(parents=True)
        with redirect_stdout(io.StringIO()):
            self.assertEqual(load_entry().main(["--here", "step", "me/app"]), 0)  # the wake of a run that outlived the switch
        self.assertEqual(self.left(), ["me-app.log"])

    def test_a_sweep_that_finds_a_run_going_is_made_once_that_run_is_over(self):
        self.claimed_run()  # its agent is over
        entry = load_entry()
        with mock.patch.object(schedule, "keep"), redirect_stdout(io.StringIO()):
            with mock.patch.object(entry.subprocess, "Popen") as popen, schedule.run_lock() as free:  # a sync goes on
                self.assertTrue(free)
                self.assertEqual(entry.main(["--here", "disable", "me/app"]), 0)
                self.assertEqual(popen.call_args.args[0][2:], ["schedule", "refresh"])  # a waiter: the panel can't wait
                waiter = threading.Thread(target=entry.main, args=(["--here", "step", "me/app"],))  # an agent's exit can
                waiter.start()
                waiter.join(0.5)
                self.assertEqual((waiter.is_alive(), "me-app" in self.left()), (True, True))
            waiter.join(10)  # the run is over
            self.assertEqual((waiter.is_alive(), self.left()), (False, ["me-app.log"]))
            (self.agent_dir() / "gone-fork/.git").mkdir(parents=True)
            self.assertEqual(entry.main(["--here", "schedule", "refresh"]), 0)  # what the waiter runs
        self.assertEqual(self.left(), ["me-app.log"])

    def test_the_exit_of_a_run_that_outlived_the_last_fork_on_sweeps_what_it_left(self):
        child = self.keep_agent_running()  # as the shell that ran the agent still does, when its exit wakes the sweep
        with mock.patch.object(sync, "spawn", return_value=child):
            self.claimed_run()
        with mock.patch.object(schedule, "keep"), redirect_stdout(io.StringIO()):
            self.assertEqual(load_entry().main(["--here", "disable", "me/app"]), 0)
            self.assertIn("me-app", self.left())  # its agent runs
            (self.agent_dir() / "me-app.done").write_text("0\n")
            self.assertEqual(load_entry().main(["--here", "step", "me/app"]), 0)
        self.assertEqual(self.left(), ["me-app.done", "me-app.log"])  # its exit code stays with its log, a week

    def test_a_run_sweeps_what_no_loop_holds_once_no_agent_runs(self):
        child = self.keep_agent_running()
        with mock.patch.object(sync, "spawn", return_value=child):
            self.claimed_run()
        scratch = [Path(agents.tmp_dir(slug), "build") for slug in ("gone/fork", "me/app")]  # one of a fork since removed
        for folder in [self.agent_dir() / "gone-fork/.git"] + scratch:
            folder.mkdir(parents=True)
        (self.agent_dir() / "gone-fork.lock").write_text("")
        self.assertEqual(self.spawned, [])
        self.run_forks()
        running = ["me-app", "me-app.lock", "me-app.log", "me-app.prompt.md"]
        self.assertEqual(self.left(), ["gone-fork", "gone-fork.lock"] + running)  # an agent runs: nothing is touched
        self.assertTrue(all(folder.exists() for folder in scratch))
        child.terminate()
        child.wait()
        self.run_forks()
        self.assertEqual(self.left(), ["me-app.log"])  # the panel opens it; a week on it goes too
        self.assertFalse([path for path in self.agent_dir().iterdir() if path.name.startswith(".tmp")])
        os.utime(self.agent_dir() / "me-app.log", (0, 0))
        self.run_forks()
        self.assertEqual(self.left(), [])


class ReviewClaim(ClaimCase):
    """With review on, a second agent reviews the agent's merge, and only a clean review of the head it saw readies
    the draft; a claim without `review: on` keeps the rules above."""

    REVIEW = True

    def setUp(self):
        super().setUp()
        self.comments = []  # the engine's, as the repo's owner
        self.others = []  # (association, body) of comments by anyone else
        self.ready_fails = 0  # how many `gh pr ready` calls fail first
        self.ready_lies = 0  # how many `gh pr ready` calls take yet report a failure
        self.draft_fails = 0  # how many `gh pr ready --undo` calls fail first
        self.comment_fails = 0  # how many `gh pr comment` calls fail first
        self.body, self.edits = "Syncs upstream.", []  # the sync PR's body, and each body `gh pr edit` set
        fake = self.gh

        def gh(slug, *args, json_out=False):
            if args[:2] == ("pr", "comment") and self.comment_fails:
                self.comment_fails -= 1
                return 1, "HTTP 502: Bad Gateway"
            if args[:2] == ("pr", "comment"):
                self.comments.append(args[args.index("--body") + 1])
                return 0, ""
            if args[:2] == ("pr", "view") and "body" in args:
                return 0, json.dumps({"body": self.body})
            if args[:2] == ("pr", "edit"):
                self.body = Path(args[args.index("--body-file") + 1]).read_text()
                self.edits.append(self.body)
                return 0, ""
            if args[:2] == ("pr", "ready") and "--undo" in args:
                fake.calls.append(args)
                if self.draft_fails:
                    self.draft_fails -= 1
                    return 1, "HTTP 502: Bad Gateway"
                self.gh.prs[0]["draft"] = True
                return 0, ""
            if args[:2] == ("pr", "ready") and self.ready_lies:  # GitHub took it, the client saw an error
                fake(slug, *args, json_out=json_out)
                self.ready_lies -= 1
                return 1, "connection reset by peer"
            if args[:2] == ("pr", "ready") and self.ready_fails:
                fake.calls.append(args)
                self.ready_fails -= 1
                return 1, "HTTP 502: Bad Gateway"
            if args[0] == "api" and any(a.endswith("/issues/1/comments") for a in args):
                said = [("OWNER", body) for body in self.comments] + self.others
                return 0, "\n".join(json.dumps(list(pair)) for pair in said)
            return fake(slug, *args, json_out=json_out)

        patch = mock.patch.object(github, "gh", gh)
        patch.start()
        self.addCleanup(patch.stop)

    def loop(self):
        return review.load("me/app")

    def reviewing(self):
        """A claim whose agent pushed its merge, and the run that starts the reviewer; returns the merge."""
        self.claimed_run()
        head = self.agent_pushes()
        self.gh.runs[head] = ["completed success CI"]
        self.assertEqual(self.run_forks(), [])
        self.assertEqual((self.loop()["phase"], self.loop()["reviewed"], len(self.spawned)), ("reviewing", head, 2))
        return head

    def verdict(self, text):
        (self.agent_dir() / "me-app.verdict.md").write_text(text)

    def test_a_reviewer_waits_for_a_resolver_on_another_fork(self):
        self.claimed_run()
        self.agent_pushes()
        self.another_conflict()
        config.set_review(enabled=False)
        child = self.keep_agent_running()
        with mock.patch.object(sync, "spawn", return_value=child) as spawn:
            self.assertEqual(self.run_forks(slugs=("me/other",)), [])
            self.assertEqual(self.run_forks(), [])
            self.assertEqual(spawn.call_count, 1)
            self.assertTrue(status.review_of("me/app")["waiting"])
        child.terminate()
        child.wait()
        self.assertEqual(self.run_forks(), [])
        self.assertEqual(self.loop()["phase"], "reviewing")
        self.assertFalse(status.review_of("me/app").get("waiting"))

    def test_the_claim_says_review_on_and_the_resolver_is_told_to_leave_the_draft(self):
        _, claim = self.claimed_run()
        self.assertEqual(self.git("log", "-1", "--format=%b", claim, cwd=self.origin), "omaintain on box\nreview: on")
        self.assertEqual((self.loop()["claim"], self.loop()["phase"], self.loop()["round"]), (claim, "resolving", 1))
        self.assertIn(agents.NO_READY, (self.agent_dir() / "me-app.prompt.md").read_text())
        ((args, _),) = self.spawned
        after = args[0][args[0].index("--after") + 1]
        self.assertTrue(after.endswith(f"exec {review.ENTRY} step me/app"), after)
        self.assertIn(str(self.agent_dir() / "me-app.resolver-1.done"), after)

    def test_clean_first_time_readies_the_draft_and_it_merges_once_checks_pass(self):
        head = self.reviewing()
        worktree = self.agent_dir() / "me-app.review"
        self.assertEqual(self.git("rev-parse", "HEAD", cwd=worktree), head)
        self.assertEqual(self.spawned[1][1]["cwd"], str(worktree))
        self.assertIn("me/app: review round 1 started with Claude Code (default model, default effort)", self.said)
        self.verdict("**VERDICT: clean**\n")
        self.assertEqual(self.run_forks(), [])
        self.assertEqual(self.readies(), [("pr", "ready", "1")])
        self.assertEqual(self.edits, ["Syncs upstream.\n\nReviewed by Claude Code, in 1 round: clean.\n"])  # once, before the ready
        self.assertEqual(self.merges(), [("pr", "merge", "1", "--merge", "--delete-branch", "--match-head-commit", head)])
        self.assertEqual((self.loop(), worktree.exists(), len(self.comments)), (None, False, 1))  # merged: the loop is over

    def test_a_clean_review_whose_checks_passed_merges_at_its_exit_not_the_next_hourly_run(self):
        head = self.reviewing()
        self.verdict("VERDICT: clean\n")
        with redirect_stdout(io.StringIO()):
            self.assertEqual(load_entry().main(["--here", "step", "me/app"]), 0)  # what the reviewer's exit wakes
        self.assertEqual(self.readies(), [("pr", "ready", "1")])
        self.assertEqual(self.merges(), [("pr", "merge", "1", "--merge", "--delete-branch", "--match-head-commit", head)])
        self.assertIsNone(self.loop())

    def test_findings_go_back_to_the_resolver_in_the_same_clone(self):
        head = self.reviewing()
        self.verdict("VERDICT: findings\n1. README lost the fork's banner\n")
        self.assertEqual(self.run_forks(), [])
        checkout = self.agent_dir() / "me-app"
        self.assertEqual((len(self.spawned), self.spawned[2][1]["cwd"]), (3, str(checkout)))
        self.assertEqual((self.loop()["phase"], self.loop()["round"], self.loop()["base"]), ("resolving", 2, head))
        text = (self.agent_dir() / "me-app.prompt.md").read_text()
        self.assertIn("# Review findings (round 2)", text)
        self.assertIn("1. README lost the fork's banner", text)
        self.assertEqual((self.readies(), self.merges()), ([], []))
        fixed = self.commit_to(self.origin, "banner.txt", "the fork's banner\n", branch="sync/upstream")
        self.agent_exits()
        self.assertEqual(self.run_forks(), [])
        self.assertEqual((self.loop()["phase"], self.loop()["reviewed"], len(self.spawned)), ("reviewing", fixed, 4))
        self.assertIn("me/app: review round 2 started with Claude Code (default model, default effort)", self.said)
        self.assertIn("1. README lost the fork's banner", (self.agent_dir() / "me-app.review.prompt.md").read_text())

    def test_findings_answered_without_a_push_go_back_to_the_reviewer_with_the_answer(self):
        head = self.reviewing()
        self.verdict("VERDICT: findings\n1. README lost the fork's banner\n")
        self.assertEqual(self.run_forks(), [])
        reply = self.agent_dir() / "me-app.reply.md"
        self.assertIn(f"Reply file: {reply}", (self.agent_dir() / "me-app.prompt.md").read_text())
        reply.write_text("1. The banner is upstream's now, in u123.\n")
        (self.agent_dir() / "me-app.resolver-2.done").write_text("0\n")
        self.assertEqual(self.run_forks(), [])
        loop = self.loop()
        self.assertEqual((loop["phase"], loop["round"], loop["reviewed"], len(self.spawned)), ("reviewing", 2, head, 4))
        self.assertIn("1. The banner is upstream's now, in u123.", (self.agent_dir() / "me-app.review.prompt.md").read_text())

    @mock.patch("engine.notify.thread_id", return_value="dm")
    @mock.patch("engine.notify.alma", return_value="")
    def test_a_new_conflict_draft_and_a_stalled_review_each_notify_once(self, alma, _thread):
        head = self.reviewing()
        self.pushed_a_while_ago(head)
        self.clock = FAR
        self.assertEqual(self.run_forks(dry=True), [])
        needs = "me/app: the review of the agent's merge needs you: the reviewer gave no verdict"
        self.assertEqual(self.run_forks(), [needs])
        self.assertEqual(self.run_forks(), [needs])
        draft, stopped = [call.args[3] for call in alma.call_args_list]
        self.assertIn("me/app: Fork sync draft opened", draft)
        self.assertIn("README", draft)
        self.assertIn("me/app: Fork review needs you", stopped)
        self.assertIn("the reviewer gave no verdict", stopped)
        for message in (draft, stopped):
            self.assertTrue(message.endswith("[PR #1](https://github.com/me/app/pull/1)"))

    def test_a_review_on_draft_is_not_readied_at_any_age_and_no_verdict_needs_the_user_once(self):
        head = self.reviewing()
        self.pushed_a_while_ago(head)
        self.clock = FAR
        needs = "me/app: the review of the agent's merge needs you: the reviewer gave no verdict"
        self.assertEqual(self.run_forks(), [needs])
        self.assertEqual(self.run_forks(), [needs])
        self.assertEqual((self.readies(), self.merges(), len(self.spawned)), ([], [], 2))
        self.assertEqual(len(self.comments), 1)
        self.assertIn("the reviewer gave no verdict", self.comments[0])
        self.assertIn("me/app: sync PR #1 waits for its review", self.said)

    def test_an_agent_that_never_pushes_starts_no_reviewer(self):
        self.claimed_run()
        self.said.clear()
        self.assertEqual(self.run_forks(), ["me/app: the review of the agent's merge needs you: the agent failed or never started"])
        self.assertEqual((len(self.spawned), self.loop()["reason"]), (1, "failed"))

    def test_an_agent_out_of_usage_says_so_and_starts_again_past_the_reset_by_itself(self):
        self.claimed_run()
        log = self.agent_dir() / "me-app.run.log"
        with log.open("a") as out:
            out.write("[assistant] You've hit your 5-hour limit · resets 7:20am (UTC)\n[result ERROR] error · 1 turns\n")
        Path(self.loop()["run"]["done"]).write_text("1\n")
        needs = "me/app: the review of the agent's merge needs you: Claude hit its usage limit, resets 7:20am"
        self.assertEqual(self.run_forks(), [needs])
        self.assertEqual(self.run_forks(), [needs])
        self.assertEqual(log.read_text().count("[engine] resolver round 1 exited with code 1"), 1)  # once, not every run
        self.clock = agents.resets(log.read_text(), self.clock)
        self.assertEqual(self.run_forks(), [])
        loop = self.loop()
        self.assertEqual((loop["phase"], loop["round"], loop["launches"], len(self.spawned)), ("resolving", 1, 2, 2))

    def test_a_loop_waiting_for_its_usage_limit_keeps_its_claim_when_upstream_moves(self):
        _, claim = self.claimed_run()
        future = self.clock + datetime.timedelta(days=14)
        month = agents.MONTHS[future.month - 1].capitalize()
        with (self.agent_dir() / "me-app.run.log").open("a") as out:
            out.write(f"[assistant] Weekly limit reached ∙ resets {month} {future.day}, 1pm (UTC)\n")
        Path(self.loop()["run"]["done"]).write_text("1\n")
        self.assertTrue(self.run_forks())
        self.commit_to(self.upstream, "README", "a different conflict\n")
        for hours in (1, 24 * 8):  # a young claim, then one the week is up for
            self.advance(hours)
            self.run_forks(now=True)
            loop = self.loop()
            self.assertEqual((loop["claim"], loop["phase"], loop["reason"], loop["launches"]), (claim, "needs-you", "quota", 1))
            self.assertEqual((self.tip("sync/upstream"), len(self.creates()), len(self.spawned)), (claim, 1, 1))

    def test_a_first_resolver_that_answers_without_a_push_goes_to_the_reviewer(self):
        reply = self.agent_dir() / "me-app.reply.md"
        reply.parent.mkdir(parents=True, exist_ok=True)
        reply.write_text("an earlier loop's answer\n")
        self.claimed_run()
        told = (self.agent_dir() / "me-app.prompt.md").read_text()
        self.assertIn(f"Reply file: {reply}", told)  # the first launch names it, as later rounds do
        self.assertIn(review.FIRST, told)
        self.assertFalse(reply.exists())
        reply.write_text("The claim already holds the right merge: upstream's change is in it.\n")
        self.agent_exits()
        self.assertEqual(self.run_forks(), [])
        loop = self.loop()
        self.assertEqual((loop["phase"], loop["round"], len(self.spawned)), ("reviewing", 1, 2))
        self.assertIn("upstream's change is in it", (self.agent_dir() / "me-app.review.prompt.md").read_text())

    def test_an_agent_that_ends_well_without_a_push_is_started_again_and_told_so(self):
        self.claimed_run()
        (self.agent_dir() / "me-app.resolver-1.done").write_text("0\n")
        self.assertEqual(self.run_forks(), [])
        loop = self.loop()
        self.assertEqual((loop["phase"], loop["round"], len(self.spawned)), ("resolving", 1, 2))
        self.assertIn(review.AGAIN, (self.agent_dir() / "me-app.prompt.md").read_text())
        self.assertFalse((self.agent_dir() / "me-app.resolver-1.done").exists())  # the new run's, once it ends

    def loop_action(self, action):
        out = io.StringIO()
        with redirect_stdout(out):
            code = load_entry().main(["--here", action, "me/app"])
        return code, out.getvalue()

    def test_retry_restarts_at_round_one_on_the_same_draft_with_current_selection(self):
        self.reviewing()
        self.verdict("VERDICT: findings\n1. README lost the banner\n")
        self.assertEqual(self.run_forks(), [])
        self.assertTrue(self.run_forks())  # the second resolver stopped without pushing
        self.assertEqual((self.loop()["phase"], self.loop()["round"]), ("needs-you", 2))
        codex = {"id": "codex", "name": "Codex", "path": "/bin/codex"}
        with mock.patch.object(agents, "installed", return_value=[codex]):
            config.set_agent({"preset": "codex", "model": "gpt-6.2-sol"})
            code, out = self.loop_action("retry")
        self.assertEqual(code, 0, out)
        loop = self.loop()
        self.assertEqual((loop["phase"], loop["round"], loop["findings"], loop["facts"]["pr"]), ("resolving", 1, "", 1))
        self.assertEqual([(p["number"], p["draft"]) for p in self.gh.prs], [(1, True)])  # its claim is still the branch's
        self.assertEqual((len(self.creates()), [c for c in self.gh.calls if c[:2] == ("pr", "close")]), (1, []))
        self.assertIn("codex", self.spawned[-1][0][0][-1])
        self.assertIn("gpt-6.2-sol", self.spawned[-1][0][0][-1])
        self.assertEqual(self.report()["forks"]["me/app"]["warnings"], [])

    def stop_without_push(self):
        self.claimed_run()
        Path(self.loop()["run"]["done"]).write_text("1\n")  # it failed: one that ends well starts again
        self.assertTrue(self.run_forks())
        self.assertEqual(self.loop()["phase"], "needs-you")

    def test_a_loop_waiting_for_the_owner_is_no_failed_run(self):
        self.stop_without_push()
        out = io.StringIO()
        with mock.patch.object(schedule, "systemctl", return_value=(0, "")), redirect_stdout(out):
            self.assertEqual(load_entry().main(["--here", "run"]), 0)  # systemd marks no hourly run failed
        self.assertIn("WARN me/app: the review of the agent's merge needs you", out.getvalue())  # it still says so

    def test_dismiss_clears_the_warning_and_waits_for_upstream_to_move(self):
        self.stop_without_push()
        entry = github.fork_list(())["forks"][0]
        self.assertEqual([n["kind"] for n in status.fork_state(entry, self.report())["needsYou"]], ["review"])
        code, out = self.loop_action("dismiss")
        self.assertEqual(code, 0, out)
        self.assertIsNone(self.loop())
        self.assertEqual(self.gh.prs, [])
        self.assertFalse(self.has_branch("sync/upstream"))
        fork = status.fork_state(entry, self.report())
        self.assertEqual((fork["needsYou"], fork["lastRun"]["warnings"]), ([], []))

        self.clock = FAR  # another scheduled slot, still at the dismissed SHA
        self.assertEqual(self.run_forks(), [])
        self.assertEqual((self.loop(), len(self.spawned)), (None, 1))
        moved = self.commit_to(self.upstream, "README", "a different conflict\n")
        self.assertEqual(self.run_forks(), [])
        self.assertEqual((self.loop()["facts"]["sha"], self.loop()["round"], len(self.spawned)), (moved, 1, 2))

    def test_sync_now_or_retry_can_start_again_at_the_dismissed_head(self):
        self.stop_without_push()
        for action in ("now", "retry"):
            with self.subTest(action=action):
                code, out = self.loop_action("dismiss")
                self.assertEqual(code, 0, out)
                if action == "now":
                    self.assertEqual(self.run_forks(now=True), [])
                else:
                    code, out = self.loop_action("retry")
                    self.assertEqual(code, 0, out)
                self.assertEqual((self.loop()["phase"], self.loop()["round"]), ("resolving", 1))
                self.assertTrue(self.run_forks())  # stops again without pushing

    def test_retry_replaces_the_branch_when_the_draft_was_closed(self):
        old = self.reviewing()
        self.assertTrue(self.run_forks())  # the reviewer stopped without a verdict
        self.assertEqual(self.loop()["phase"], "needs-you")
        self.gh.prs.clear()  # the user closed the PR but kept the branch
        code, out = self.loop_action("retry")
        self.assertEqual(code, 0, out)
        loop = self.loop()
        self.assertEqual((loop["phase"], loop["round"], len(self.spawned)), ("resolving", 1, 3))
        self.assertEqual([(pr["number"], pr["draft"]) for pr in self.gh.prs], [(2, True)])
        self.assertNotEqual(self.tip("sync/upstream"), old)
        self.assertEqual(self.git("rev-parse", "sync/upstream^", cwd=self.origin), self.tip("main"))

    def test_dismiss_deletes_the_claim_branch_when_the_draft_was_closed(self):
        self.stop_without_push()
        self.gh.prs.clear()
        code, out = self.loop_action("dismiss")
        self.assertEqual(code, 0, out)
        self.assertEqual((self.loop(), self.has_branch("sync/upstream"), len(self.spawned)), (None, False, 1))

    def test_retry_keeps_an_unrecognized_push_after_the_draft_was_closed(self):
        self.stop_without_push()
        self.gh.prs.clear()
        head = self.commit_to(self.origin, "note", "a manual edit\n", branch="sync/upstream")
        code, out = self.loop_action("retry")
        self.assertEqual(code, 1, out)
        self.assertIn("is not the stopped loop's draft", out)
        self.assertEqual((self.tip("sync/upstream"), self.loop()["phase"], len(self.spawned)), (head, "needs-you", 1))

    def dismiss_readied_pr(self):
        self.stop_without_push()
        self.gh.prs[0]["draft"] = False
        before = self.refs()
        code, out = self.loop_action("dismiss")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.refs(), before)
        self.assertEqual([(pr["number"], pr["draft"]) for pr in self.gh.prs], [(1, False)])
        self.assertIsNone(self.loop())
        self.assertEqual(self.report()["forks"]["me/app"]["warnings"], [])
        return self.tip("sync/upstream")

    def test_dismiss_keeps_the_ready_pr_but_claims_moved_upstream(self):
        old = self.dismiss_readied_pr()
        self.assertEqual(self.run_forks(), [])
        self.assertEqual((self.loop(), len(self.spawned)), (None, 1))
        moved = self.commit_to(self.upstream, "README", "a different conflict\n")
        self.assertEqual(self.run_forks(), [])
        loop = self.loop()
        self.assertIsNotNone(loop, self.said)
        self.assertEqual((loop["facts"]["sha"], loop["round"], len(self.spawned)), (moved, 1, 2))
        self.assertEqual([pr["number"] for pr in self.gh.prs], [1])
        self.assertEqual(self.git("rev-parse", "sync/upstream^", cwd=self.origin), old)

    def test_sync_now_can_reclaim_a_dismissed_head_with_its_ready_pr(self):
        old = self.dismiss_readied_pr()
        self.assertEqual(self.run_forks(now=True), [])
        loop = self.loop()
        self.assertIsNotNone(loop, self.said)
        self.assertEqual((loop["round"], len(self.spawned)), (1, 2))
        self.assertEqual([pr["number"] for pr in self.gh.prs], [1])
        self.assertEqual(self.git("rev-parse", "sync/upstream^", cwd=self.origin), old)

    def test_dismiss_does_not_depend_on_the_current_default_branch(self):
        self.stop_without_push()
        self.git("symbolic-ref", "HEAD", "refs/heads/unavailable", cwd=self.origin)
        code, out = self.loop_action("dismiss")
        self.assertEqual(code, 0, out)
        self.assertEqual((self.loop(), self.gh.prs, self.has_branch("sync/upstream")), (None, [], False))

    def test_loop_actions_leave_everything_alone_while_a_run_holds_the_lock(self):
        self.stop_without_push()
        before = (self.refs(), self.loop(), self.report(), len(self.gh.calls))
        with schedule.run_lock() as free:
            self.assertTrue(free)
            for action in ("retry", "dismiss"):
                self.assertEqual(self.loop_action(action), (0, "another run is going\n"))
        self.assertEqual((self.refs(), self.loop(), self.report(), len(self.gh.calls)), before)

    def other_machines_claim(self, body):
        """Another machine's claim with this body, its draft PR and its agent's merge, ten hours ago; returns the merge."""
        self.advance(0)
        theirs = self.conflict()
        main = self.tip("main")
        claim = self.git("commit-tree", f"{main}^{{tree}}", "-p", main, "-m", f"{CLAIM}{theirs}", "-m", body, cwd=self.origin)
        self.git("update-ref", "refs/heads/sync/upstream", claim, cwd=self.origin)
        self.gh.prs.append({"number": 1, "head": "sync/upstream", "base": "main", "title": sync.TITLE, "draft": True})
        head = self.agent_pushes()
        self.pushed_a_while_ago(head)
        self.gh.runs[head] = ["completed success CI"]
        self.clock = FAR
        return head

    def test_a_second_machine_leaves_a_review_on_draft_and_reports_it_under_review(self):
        self.other_machines_claim("omaintain on laptop\nreview: on")
        self.assertEqual(self.run_forks(), [])
        self.assertEqual((self.readies(), self.merges(), self.spawned, self.loop()), ([], [], [], None))
        self.assertIn("me/app: the sync PR is under review on laptop", self.said)
        self.assertIn("me/app: sync PR #1 waits for its review on laptop", self.said)

    def test_a_pr_the_user_marked_ready_merges(self):
        head = self.other_machines_claim("omaintain on laptop\nreview: on")
        self.gh.prs[0]["draft"] = False
        self.assertEqual(self.run_forks(), [])
        self.assertEqual(self.merges(), [("pr", "merge", "1", "--merge", "--delete-branch", "--match-head-commit", head)])

    def test_a_claim_without_the_line_keeps_the_agent_rules(self):
        self.other_machines_claim("omaintain on laptop")
        self.assertEqual(self.run_forks(), [])
        self.assertEqual(self.readies(), [("pr", "ready", "1")])
        self.assertEqual(self.run_forks(), [])
        self.assertEqual(len(self.merges()), 1)

    def test_a_push_after_the_clean_review_goes_back_to_draft_and_merges_only_once_the_user_readies_it(self):
        head = self.reviewing()
        del self.gh.runs[head]  # its checks are still going
        self.verdict("VERDICT: clean\n")
        self.assertEqual(self.run_forks(), [])
        self.assertFalse(self.gh.prs[0]["draft"])
        pushed = self.commit_to(self.origin, "late.txt", "unreviewed\n", branch="sync/upstream")
        self.gh.runs[pushed] = ["completed success CI"]
        self.assertEqual(self.run_forks(), ["me/app: the review of the agent's merge needs you: the branch moved during the review"])
        self.assertEqual((self.merges(), self.gh.prs[0]["draft"], self.loop()["reason"]), ([], True, "moved"))
        self.gh.prs[0]["draft"] = False  # the user looked and readied it
        self.run_forks()
        self.assertEqual(self.merges(), [("pr", "merge", "1", "--merge", "--delete-branch", "--match-head-commit", pushed)])

    def test_another_machine_never_merges_a_push_after_the_clean_review(self):
        head = self.other_machines_claim("omaintain on laptop\nreview: on")
        claim = self.git("rev-parse", f"{head}^1", cwd=self.origin)
        self.comments.append(f"clean\n\n{review.mark('clean', claim, head)}")
        self.gh.prs[0]["draft"] = False
        pushed = self.commit_to(self.origin, "late.txt", "unreviewed\n", branch="sync/upstream")
        self.pushed_a_while_ago(pushed)
        self.gh.runs[pushed] = ["completed success CI"]
        self.others.append(("NONE", review.mark("clean", claim, pushed)))  # a stranger can't approve it
        self.assertEqual(self.run_forks(), [])
        self.assertEqual(self.merges(), [])
        self.assertIn("me/app: sync PR #1 waits: it moved after its clean review on laptop", self.said)
        self.comments.append(review.mark("needs-you", claim))  # laptop put it back; the user readied it again
        self.run_forks()
        self.assertEqual(self.merges(), [("pr", "merge", "1", "--merge", "--delete-branch", "--match-head-commit", pushed)])

    def test_a_failed_ready_is_tried_again_and_the_clean_comment_is_said_once(self):
        head = self.reviewing()
        del self.gh.runs[head]
        self.ready_fails = 1
        self.verdict("VERDICT: clean\n")
        self.run_forks()
        self.assertEqual((len(self.readies()), self.gh.prs[0]["draft"], self.loop()["phase"]), (1, True, "clean"))
        self.run_forks()
        self.assertEqual((len(self.readies()), self.gh.prs[0]["draft"], len(self.comments)), (2, False, 1))
        self.gh.runs[head] = ["completed success CI"]
        self.run_forks()
        self.assertEqual(len(self.merges()), 1)

    def test_a_failed_draft_is_tried_again_and_the_user_is_handed_the_pr_only_once_it_is_a_draft(self):
        head = self.reviewing()
        del self.gh.runs[head]
        self.verdict("VERDICT: clean\n")
        self.run_forks()
        pushed = self.commit_to(self.origin, "late.txt", "unreviewed\n", branch="sync/upstream")
        self.gh.runs[pushed] = ["completed success CI"]
        self.draft_fails = 1
        self.run_forks()
        self.assertEqual((self.merges(), self.gh.prs[0]["draft"], len(self.comments)), ([], False, 1))  # no hand-over yet
        self.assertEqual(review.last_mark([("OWNER", c) for c in self.comments], self.loop()["claim"]), ("clean", head))
        self.run_forks()
        self.assertEqual((self.merges(), self.gh.prs[0]["draft"], len(self.comments)), ([], True, 2))
        self.assertIn(review.mark("needs-you", self.loop()["claim"]), self.comments[1])
        self.run_forks()
        self.assertEqual((len(self.comments), self.merges()), (2, []))  # said once; the draft waits for the user

    def agent_merges_main(self):
        """The agent's merge of the fork's default branch onto a claim on top of an open PR; returns its head."""
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp) / "w"
            self.git("clone", "-q", "-b", "sync/upstream", str(self.origin), str(work), cwd=Path(tmp))
            self.git("merge", "-q", "-X", "theirs", "-m", "Merge main", "origin/main", cwd=work)
            self.git("push", "-q", "origin", "HEAD", cwd=work)
            head = self.git("rev-parse", "HEAD", cwd=work)
        self.agent_exits()
        return head

    def test_a_ready_that_took_despite_an_error_goes_back_to_draft_before_the_user_is_handed_the_pr(self):
        head = self.reviewing()
        del self.gh.runs[head]
        self.ready_lies = 1
        self.verdict("VERDICT: clean\n")
        self.run_forks()
        self.assertFalse(self.gh.prs[0]["draft"])  # it took
        pushed = self.commit_to(self.origin, "late.txt", "unreviewed\n", branch="sync/upstream")
        self.gh.runs[pushed] = ["completed success CI"]
        self.run_forks()
        self.assertEqual((self.merges(), self.gh.prs[0]["draft"]), ([], True))
        self.assertIn("needs-you", self.comments[-1])

    def test_an_earlier_claims_clean_review_does_not_block_the_users_ready_on_a_new_claim(self):
        head = self.reviewing()
        del self.gh.runs[head]  # its checks are still going
        self.verdict("VERDICT: clean\n")
        self.run_forks()
        self.assertFalse(self.gh.prs[0]["draft"])
        self.commit_to(self.origin, "README", "the fork's newer line\n")  # conflicts with the PR's merge
        self.advance(24 * 8)
        self.run_forks()
        claim = self.tip("sync/upstream")
        self.assertEqual((self.loop()["claim"], self.gh.prs[0]["draft"]), (claim, True))
        newer = self.agent_merges_main()
        self.gh.runs[newer] = ["completed success CI"]
        self.run_forks()
        self.assertEqual(self.loop()["phase"], "reviewing")
        self.gh.prs[0]["draft"] = False  # the user readied it while its reviewer still runs
        with mock.patch.object(review, "finished", return_value=(False, None)):
            self.run_forks()
        self.assertEqual(self.merges(), [("pr", "merge", "1", "--merge", "--delete-branch", "--match-head-commit", newer)])

    def test_a_failed_clean_comment_is_said_again_then_the_pr_is_readied(self):
        head = self.reviewing()
        self.comment_fails = 1
        self.verdict("VERDICT: clean\n")
        self.run_forks()
        self.assertEqual((self.readies(), self.comments, self.merges()), ([], [], []))
        self.run_forks()
        self.assertEqual((self.readies(), len(self.comments)), ([("pr", "ready", "1")], 1))
        self.run_forks()
        self.assertEqual(self.merges(), [("pr", "merge", "1", "--merge", "--delete-branch", "--match-head-commit", head)])

    def test_an_open_ready_pr_goes_back_to_draft_when_claimed_and_waits_for_its_review(self):
        self.advance(0)
        self.commit_to(self.upstream, "a.txt", "upstream\n")
        self.assertEqual(self.run_forks(), [])  # an ordinary sync PR, ready
        self.assertFalse(self.gh.prs[0]["draft"])
        self.commit_to(self.origin, "a.txt", "the fork's line\n")
        self.advance(24 * 8)
        self.assertEqual(self.run_forks(), [])
        self.assertEqual((len(self.spawned), self.gh.prs[0]["draft"]), (1, True))
        head = self.agent_merges_main()
        self.gh.runs[head] = ["completed success CI"]
        self.assertEqual(self.run_forks(), [])
        self.assertEqual((self.loop()["phase"], self.merges()), ("reviewing", []))
        self.gh.prs[0]["draft"] = False  # the user readied it after the claim
        self.run_forks()
        self.assertEqual(self.merges(), [("pr", "merge", "1", "--merge", "--delete-branch", "--match-head-commit", head)])

    def test_a_ready_pr_that_cannot_go_back_to_draft_is_not_claimed(self):
        self.advance(0)
        self.commit_to(self.upstream, "a.txt", "upstream\n")
        self.run_forks()
        tip = self.tip("sync/upstream")
        self.commit_to(self.origin, "a.txt", "the fork's line\n")
        self.advance(24 * 8)
        self.draft_fails = 1
        self.assertEqual(len(self.run_forks()), 1)
        self.assertEqual((self.tip("sync/upstream"), self.spawned, self.loop()), (tip, [], None))

    def test_an_overrun_reviewer_keeps_its_worktree_until_it_exits(self):
        self.reviewing()
        worktree = self.agent_dir() / "me-app.review"
        self.clock = FAR
        with mock.patch.object(review, "finished", return_value=(False, None)):
            self.run_forks()
        self.assertEqual((self.loop()["reason"], worktree.exists()), ("no-verdict", True))
        self.run_forks()  # it exited
        self.assertFalse(worktree.exists())

    def test_the_first_resolver_starts_under_the_loops_lock(self):
        held = []

        def spawn(*args, **kwargs):
            with review.lock("me/app") as mine:
                held.append(not mine)

        with mock.patch.object(sync, "spawn", spawn):
            self.claimed_run()
        self.assertEqual(held, [True])

    def test_one_log_holds_the_resolver_and_the_reviewer_with_what_the_engine_decided(self):
        self.reviewing()
        self.verdict("VERDICT: clean\n")
        self.assertEqual(self.run_forks(), [])
        text = (self.agent_dir() / "me-app.run.log").read_text()
        found = [text.index(part) for part in ("===== resolver round 1 · ", "[engine] resolver round 1 exited with code", "===== reviewer round 1 · ", "[engine] me/app: review: clean")]
        self.assertEqual(found, sorted(found), text)

    def test_the_panels_log_stays_the_loops_while_a_clean_review_waits_for_checks(self):
        head = self.reviewing()
        del self.gh.runs[head]  # its checks are still going
        self.verdict("VERDICT: clean\n")
        self.run_forks()
        self.assertEqual(self.loop()["phase"], "clean")
        last = str(self.agent_dir() / "me-app.run.log")
        shown = status.fork_state(github.fork_list(())["forks"][0], self.report())
        self.assertEqual((shown["review"]["log"], self.report()["forks"]["me/app"]["agent"]["log"]), (last, last))

    def test_the_log_has_the_verdict_and_findings_a_reviewer_wrote_to_its_file_alone(self):
        self.reviewing()
        self.verdict("VERDICT: findings\n1. README lost the fork's banner\n")
        self.run_forks()
        text = (self.agent_dir() / "me-app.run.log").read_text()
        self.assertIn("[engine] reviewer round 1 verdict file:\nVERDICT: findings\n1. README lost the fork's banner", text)

    def test_the_log_has_a_long_verdict_whole(self):
        self.reviewing()
        self.verdict("VERDICT: findings\n1. " + "x" * (review.FINDINGS_MAX * 4) + "\n2. README lost the fork's banner\n")
        self.run_forks()
        self.assertIn("2. README lost the fork's banner", (self.agent_dir() / "me-app.run.log").read_text())

    def test_a_merged_sync_pr_leaves_only_its_last_log_and_verdict_for_a_week(self):
        self.reviewing()
        self.verdict("VERDICT: clean\n")
        self.assertEqual(self.run_forks(), [])  # merged, its branch deleted: the loop ends with it
        self.assertEqual(self.left(), ["me-app.lock", "me-app.run.log", "me-app.verdict.md"])
        entry = github.fork_list(())["forks"][0]
        last = str(self.agent_dir() / "me-app.run.log")  # the panel still opens it
        self.assertEqual(status.fork_state(entry, self.report())["lastLog"], last)
        self.assertEqual(self.run_forks(), [])
        self.assertEqual(self.left(), ["me-app.run.log", "me-app.verdict.md"])
        self.assertEqual(self.run_forks(), [])  # a second sweep changes nothing
        self.assertEqual(self.left(), ["me-app.run.log", "me-app.verdict.md"])
        for name in self.left():
            os.utime(self.agent_dir() / name, (0, 0))
        self.assertEqual(self.run_forks(), [])
        self.assertEqual((self.left(), status.fork_state(entry, self.report())["lastLog"]), ([], ""))

    def test_a_loop_that_needs_you_keeps_its_clone_and_files(self):
        self.stop_without_push()
        self.run_forks()
        kept = ["me-app", "me-app.lock", "me-app.loop.json", "me-app.prompt.md", "me-app.resolver-1.done", "me-app.run.log"]
        self.assertEqual(self.left(), kept)

    def test_dismiss_leaves_only_the_last_log(self):
        self.stop_without_push()
        code, out = self.loop_action("dismiss")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.left(), ["me-app.lock", "me-app.run.log"])
        self.run_forks()
        self.assertEqual(self.left(), ["me-app.run.log"])

    def switched_off_keeps(self):
        kept, phase = self.left(), self.loop()["phase"]
        config.set_enabled("me/app", False)
        review.sweep()
        self.assertEqual((self.left(), self.loop()["phase"]), (kept, phase))
        self.assertLessEqual({"me-app", "me-app.prompt.md"}, set(kept))

    def test_a_fork_switched_off_keeps_what_its_loops_next_round_starts_from(self):
        self.reviewing()
        self.switched_off_keeps()

    def test_a_fork_switched_off_keeps_what_its_loop_waits_for_you_with(self):
        self.stop_without_push()
        self.switched_off_keeps()  # to retry from

    def test_a_fork_switched_off_whose_pr_was_closed_is_swept_with_its_loop(self):
        self.reviewing()
        config.set_enabled("me/app", False)
        self.gh.prs.clear()  # closed on GitHub by hand: no run steps the loop of a fork that is off
        review.sweep()
        self.assertEqual((self.loop(), self.left()), (None, ["me-app.run.log"]))

    def test_the_timer_outlives_the_last_fork_on_until_a_run_finds_nothing_left(self):
        self.reviewing()
        timer, entry = self.base / "config/systemd/user" / schedule.TIMER, load_entry()
        with mock.patch.object(schedule, "systemctl", return_value=(0, "")), redirect_stdout(io.StringIO()):
            self.assertEqual(entry.main(["--here", "disable", "me/app"]), 0)
            self.assertEqual((self.loop()["phase"], timer.exists()), ("reviewing", True))  # a run is to see its end
            self.gh.prs.clear()  # closed on GitHub by hand, with every fork off
            self.assertEqual(entry.main(["--here", "run"]), 0)
            self.assertEqual((self.loop(), self.left(), timer.exists()), (None, ["me-app.run.log"], True))
            old = time.time() - agents.KEPT - 60  # the log has had its week
            os.utime(self.agent_dir() / "me-app.run.log", (old, old))
            self.assertEqual(entry.main(["--here", "run"]), 0)
        self.assertEqual((self.left(), timer.exists()), ([], False))

    def test_the_loop_of_a_fork_the_config_no_longer_holds_is_swept(self):
        self.reviewing()
        with config.transaction():
            config.save({**config.load(), "forks": {}})
        review.sweep()
        self.assertEqual((self.loop(), self.left()), (None, ["me-app.run.log"]))

    def test_a_loop_whose_pr_was_closed_is_over_once_its_agent_stopped(self):
        self.claimed_run()
        self.gh.prs.clear()  # closed on GitHub, its branch kept
        with mock.patch.object(review, "finished", return_value=(False, None)):
            self.run_forks()
        self.assertEqual((self.loop()["phase"], "me-app" in self.left()), ("resolving", True))  # the agent still runs there
        self.run_forks()
        self.assertEqual((self.loop(), self.left()), (None, ["me-app.lock", "me-app.run.log"]))

    def test_each_run_has_a_temp_folder_of_its_own_that_goes_when_it_ends(self):
        self.claimed_run()
        tmp = Path(agents.tmp_dir("me/app"))
        self.assertEqual({self.spawned[0][1]["env"][name] for name in ("TMPDIR", "TMP", "TEMP")}, {str(tmp)})
        self.assertEqual(self.spawned[0][1]["env"]["OMAINTAIN_AUDIT"], agents.named("me/app", ".audit.md"))  # the resolver's
        (tmp / "bundle").write_text("scratch")
        with mock.patch.object(review, "finished", return_value=(False, None)):
            self.run_forks()
        self.assertTrue((tmp / "bundle").exists())  # the resolver still runs
        head = self.agent_pushes()
        self.gh.runs[head] = ["completed success CI"]
        self.run_forks()
        self.assertEqual((self.spawned[1][1]["env"]["TMPDIR"], list(tmp.iterdir())), (str(tmp), []))  # the reviewer's
        self.assertNotIn("OMAINTAIN_AUDIT", self.spawned[1][1]["env"])
        self.run_forks()  # it stopped, with no verdict
        self.assertEqual((self.loop()["phase"], tmp.exists()), ("needs-you", False))

    def test_a_finished_loop_whose_claim_left_the_branch_is_dropped(self):
        self.claimed_run()
        self.run_forks()
        self.assertEqual(self.loop()["phase"], "needs-you")
        self.git("update-ref", "refs/heads/sync/upstream", self.tip("main"), cwd=self.origin)
        self.assertIsNone(review.advance("me/app", self.said.append, sync.spawn))
        self.assertIsNone(self.loop())

    def test_a_loop_whose_claim_left_the_branch_is_dropped(self):
        self.claimed_run()
        self.git("update-ref", "refs/heads/sync/upstream", self.tip("main"), cwd=self.origin)
        self.assertIsNone(review.advance("me/app", self.said.append, sync.spawn))
        self.assertIsNone(self.loop())


if __name__ == "__main__":
    unittest.main()

"""`run` merges the open sync PR once the checks that count have passed, and tends the PR while it is open."""

# pyright: basic

import datetime
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.dont_write_bytecode = True
from engine import config, github, seen, sync
from test_sync import SyncCase

UTC = datetime.timezone.utc
FAR = datetime.datetime(2031, 1, 5, tzinfo=UTC)  # long after any commit these tests make
PLAN_403 = (  # gh's output, as of 2026-12, for the protection of a private repo on GitHub Free
    '{"message":"Upgrade to GitHub Pro or make this repository public to enable this feature.",'
    '"documentation_url":"https://docs.github.com/rest/branches/branch-protection#get-status-checks-protection","status":"403"}'
    "gh: Upgrade to GitHub Pro or make this repository public to enable this feature. (HTTP 403)"
)


class Merge(SyncCase):
    def open_sync_pr(self):
        """A sync PR with upstream's first news in it, pushed now; returns its head."""
        self.advance(0)
        self.commit_to(self.upstream, "a.txt", "1")
        self.assertEqual(self.run_forks(), [])
        return self.tip("sync/upstream")

    def advance(self, days):
        """The clock `days` from now. Commits the run makes are dated by the real clock, whatever self.clock says."""
        self.clock = datetime.datetime.now(UTC) + datetime.timedelta(days=days)

    def merges(self):
        return [c for c in self.gh.calls if c[:2] == ("pr", "merge")]

    def merge_call(self, head):
        return ("pr", "merge", "1", "--merge", "--delete-branch", "--match-head-commit", head)

    def edits(self):
        return [c for c in self.gh.calls if c[:2] == ("pr", "edit")]

    def has_commit(self, tip, sha):
        return subprocess.run(["git", "merge-base", "--is-ancestor", sha, tip], cwd=self.origin).returncode == 0

    def test_a_fork_with_a_check_command_is_only_told_to_turn_local_checks_on(self):
        head = self.open_sync_pr()
        config.set_check_command("me/app", "make test")
        self.gh.runs[head] = []
        self.gh.workflows = 2
        self.clock = FAR
        self.assertEqual(
            self.run_forks(),
            ["me/app: sync PR #1: no checks ran, though it has workflows: enable Actions on the fork, "
             "or turn on local checks with `omaintain set me/app local-checks on`"],
        )

    def test_the_sync_prs_body_asks_for_a_merge_commit_when_merged_by_hand(self):
        self.open_sync_pr()
        self.assertIn("merge commit (never squash or rebase)", self.gh.prs[0]["body"])

    def test_a_squashed_sync_pr_is_a_warning_when_the_next_one_opens(self):
        self.open_sync_pr()
        self.assertEqual(self.gh.merge(("pr", "merge", "1", "--squash", "--delete-branch"))[0], 0)
        self.advance(8)  # the next slot
        self.assertEqual(
            self.run_forks(),
            ["me/app: sync PR #1 was squashed or rebased, which dropped the link to upstream's history: "
             "merge the next sync PR with a merge commit"],
        )
        self.assertEqual([pr["number"] for pr in self.gh.prs], [2])  # the next PR opens all the same

    def test_a_sync_pr_merged_with_a_merge_commit_warns_of_nothing(self):
        self.open_sync_pr()
        self.assertEqual(self.gh.merge(("pr", "merge", "1", "--merge", "--delete-branch"))[0], 0)
        self.commit_to(self.upstream, "b.txt", "2")
        self.advance(8)
        self.assertEqual(self.run_forks(), [])

    # -- when it merges

    def test_a_sync_pr_whose_checks_passed_is_merged_and_its_branch_deleted(self):
        head = self.open_sync_pr()
        self.gh.runs[head] = ["completed success CI", "completed skipped Docs", "completed neutral Lint"]
        self.assertEqual(self.run_forks(), [])
        self.assertEqual(self.merges(), [self.merge_call(head)])
        self.assertEqual(self.git("show", "main:a.txt", cwd=self.origin), "1")
        self.assertEqual(len(self.merge_parents("main")), 3)  # a merge commit
        self.assertFalse(self.has_branch("sync/upstream"))
        self.assertIn("me/app: merged PR #1", self.said)

    def test_a_sync_pr_merges_as_pushed_when_its_checks_pass_though_upstream_moved_on(self):
        head = self.open_sync_pr()
        self.commit_to(self.upstream, "b.txt", "2")
        self.gh.runs[head] = ["completed success CI"]
        self.advance(1)
        self.assertEqual(self.run_forks(), [])
        self.assertEqual(len(self.merges()), 1)
        self.assertEqual(self.git("rev-parse", "main^2", cwd=self.origin), head)
        self.assertEqual(self.git("ls-tree", "--name-only", "main", cwd=self.origin).split(), ["README", "a.txt"])

    def test_a_sync_pr_with_checks_pending_is_left_for_the_next_run(self):
        head = self.open_sync_pr()
        self.gh.runs[head] = ["completed success CI", "in_progress null Slow"]
        self.assertEqual(self.run_forks(), [])
        self.assertEqual((self.merges(), len(self.gh.prs)), ([], 1))
        self.assertIn("me/app: sync PR #1 waits for its checks", self.said)

    @mock.patch("engine.notify.thread_id", return_value="dm")
    @mock.patch("engine.notify.alma", return_value="")
    def test_a_sync_pr_with_a_failed_check_stays_open_and_is_a_warning_naming_it(self, alma, _thread):
        config.set_setting("agent", False)  # with the agent on, it takes failing checks: see test_sync_ci
        head = self.open_sync_pr()
        self.gh.runs[head] = ["completed success CI", "completed failure test", "completed cancelled lint"]
        self.assertEqual(self.run_forks(), ["me/app: sync PR #1 checks failed: test, lint"])
        self.assertEqual((self.merges(), len(self.gh.prs)), ([], 1))
        self.assertIn("WARN me/app: sync PR #1 checks failed: test, lint", self.said)
        self.run_forks()
        alma.assert_called_once()
        self.assertIn("checks failed: test, lint (agent off)", alma.call_args.args[3])
        self.assertTrue(alma.call_args.args[3].endswith("[PR #1](https://github.com/me/app/pull/1)"))

    def test_no_check_runs_means_none_only_once_the_commit_is_old_enough(self):
        head = self.open_sync_pr()
        self.gh.runs[head] = []
        self.assertEqual(self.run_forks(), [])
        self.assertEqual(self.merges(), [])  # they may just not have started
        self.clock = FAR
        self.assertEqual(self.run_forks(), [])
        self.assertEqual(len(self.merges()), 1)  # a fork without CI

    def test_no_check_runs_on_a_fork_with_workflows_is_a_warning_not_a_merge(self):
        head = self.open_sync_pr()
        self.gh.runs[head] = []
        self.gh.workflows = 2  # Actions is off, or none of them runs on pull requests
        self.clock = FAR
        self.assertEqual(
            self.run_forks(),
            ["me/app: sync PR #1: no checks ran, though it has workflows: enable Actions on the fork, "
             "or turn on local checks with `omaintain set me/app check-command '<command>'` "
             "and `omaintain set me/app local-checks on`"],
        )
        self.assertEqual(self.merges(), [])

    def test_a_pr_another_machine_merged_first_is_not_an_error(self):
        head = self.open_sync_pr()
        self.gh.runs[head] = ["completed success CI"]
        real = self.gh.__call__

        def racing(slug, *args, **kw):
            if args[:2] == ("pr", "merge"):
                real(slug, *args, **kw)  # the other machine gets there first
            return real(slug, *args, **kw)

        with mock.patch.object(github, "gh", racing):
            self.assertEqual(self.run_forks(), [])
        self.assertEqual(self.gh.prs, [])

    @mock.patch("engine.notify.thread_id", return_value="dm")
    @mock.patch("engine.notify.alma", return_value="")
    def test_a_merge_gh_refuses_while_the_pr_is_still_open_is_a_warning(self, alma, _thread):
        head = self.open_sync_pr()
        self.gh.runs[head] = ["completed success CI"]
        real = self.gh.__call__

        def refusing(slug, *args, **kw):
            return (1, "Pull request is not mergeable") if args[:2] == ("pr", "merge") else real(slug, *args, **kw)

        with mock.patch.object(github, "gh", refusing):
            for _ in range(2):
                self.assertEqual(self.run_forks(), ["me/app: merge of sync PR #1 failed (exit 1): Pull request is not mergeable"])
        alma.assert_called_once()
        self.assertIn("Pull request is not mergeable", alma.call_args.args[3])
        self.assertIn("[PR #1](https://github.com/me/app/pull/1)", alma.call_args.args[3])

    def test_a_head_pushed_after_its_checks_were_read_is_not_merged(self):
        head = self.open_sync_pr()
        self.gh.runs[head] = ["completed success CI"]
        real = self.gh.__call__
        pushed = []

        def raced(slug, *args, **kw):
            if args[:2] == ("pr", "merge") and not pushed:
                pushed.append(self.commit_to(self.origin, "c.txt", "3", branch="sync/upstream"))  # checks not run yet
            return real(slug, *args, **kw)

        with mock.patch.object(github, "gh", raced):
            self.assertEqual(self.run_forks(), [])
        self.assertEqual(self.merges()[0][-2:], ("--match-head-commit", head))
        self.assertEqual((len(self.gh.prs), self.tip("sync/upstream")), (1, pushed[0]))
        self.assertFalse(self.has_commit(self.tip("main"), pushed[0]))
        self.assertTrue(any("sync PR #1 moved on while its checks were read" in line for line in self.said))

    def test_a_dry_run_only_says_it_would_merge(self):
        head = self.open_sync_pr()
        self.gh.runs[head] = ["completed success CI"]
        self.assertEqual(self.run_forks(dry=True), [])
        self.assertEqual((self.merges(), len(self.gh.prs)), ([], 1))
        self.assertIn("me/app: would merge PR #1", self.said)

    def test_a_pr_from_another_repo_or_into_another_branch_is_never_merged(self):
        head = self.open_sync_pr()
        self.gh.runs[head] = ["completed success CI"]
        self.gh.cross_repo = [1]  # dry, so that the engine opens no PR of its own in its place
        self.assertEqual(self.run_forks(dry=True), [])
        self.gh.cross_repo = []
        self.gh.prs[0]["base"] = "release"
        self.assertEqual(self.run_forks(dry=True), [])
        self.assertNotIn("me/app: would merge PR #1", self.said)

    # -- which checks count

    def test_only_the_required_checks_gate_the_merge(self):
        self.gh.required = ["Fast checks"]
        head = self.open_sync_pr()
        self.gh.runs[head] = ["completed success Fast checks", "in_progress null Slow browser"]
        self.assertEqual(self.run_forks(), [])
        self.assertEqual(len(self.merges()), 1)

    def test_a_failed_check_that_is_not_required_holds_nothing_up(self):
        self.gh.required = ["Fast checks"]
        head = self.open_sync_pr()
        self.gh.runs[head] = ["completed success Fast checks", "completed failure Browser regression"]
        self.assertEqual(self.run_forks(), [])
        self.assertEqual(len(self.merges()), 1)

    def test_a_sync_pr_waits_for_its_required_checks_then_merges(self):
        self.gh.required = ["Fast checks"]
        head = self.open_sync_pr()
        self.assertEqual(self.merges(), [])
        self.assertIn("me/app: sync PR #1 waits for its checks", self.said)
        self.gh.runs[head] = ["completed success Fast checks"]
        self.assertEqual(self.run_forks(), [])
        self.assertEqual(self.merges(), [self.merge_call(head)])

    def test_a_branch_without_protection_counts_every_check_run(self):
        config.set_setting("agent", False)  # with the agent on, it takes failing checks: see test_sync_ci
        head = self.open_sync_pr()  # the protection read answers 404
        self.gh.runs[head] = ["completed success CI", "completed failure test"]
        self.assertEqual(self.run_forks(), ["me/app: sync PR #1 checks failed: test"])

    def run_with_protection(self, answer):
        """A run whose read of main's required checks gets `answer`, an exit code and gh's output."""
        real = self.gh.__call__

        def protection(slug, *args, **kw):
            return answer if any(a.endswith("/protection/required_status_checks") for a in args) else real(slug, *args, **kw)

        with mock.patch.object(github, "gh", protection):
            return self.run_forks()

    def test_a_protection_read_that_fails_otherwise_is_a_warning_and_merges_nothing(self):
        head = self.open_sync_pr()
        self.gh.runs[head] = ["completed success CI"]
        warnings = self.run_with_protection((1, "HTTP 500 server error"))
        self.assertEqual(len(warnings), 1)
        self.assertIn("required checks of main failed (exit 1): HTTP 500 server error", warnings[0])
        self.assertEqual(self.merges(), [])

    def test_a_private_fork_on_a_free_plan_has_no_protection_and_counts_every_check_run(self):
        head = self.open_sync_pr()
        self.gh.runs[head] = ["completed success CI"]
        self.assertEqual(self.run_with_protection((1, PLAN_403)), [])
        self.assertEqual(self.merges(), [self.merge_call(head)])

    def test_a_403_for_another_reason_is_still_a_warning(self):
        head = self.open_sync_pr()
        self.gh.runs[head] = ["completed success CI"]
        warnings = self.run_with_protection((1, "gh: Resource not accessible by personal access token (HTTP 403)"))
        self.assertEqual(len(warnings), 1)
        self.assertIn("required checks of main failed (exit 1)", warnings[0])
        self.assertEqual(self.merges(), [])

    def test_a_required_check_that_never_ran_is_a_warning_once_it_should_have(self):
        self.gh.required = ["Fast checks"]
        head = self.open_sync_pr()
        self.gh.runs[head] = ["completed success Other"]
        self.assertEqual(self.run_forks(), [])  # it may still start
        self.clock = FAR
        self.assertEqual(self.run_forks(), ["me/app: sync PR #1: its required checks didn't all run"])
        self.assertEqual(self.merges(), [])

    def test_a_required_commit_status_counts_like_a_check_run(self):
        self.gh.required = ["ci/external"]
        head = self.open_sync_pr()
        self.gh.runs[head] = []
        self.gh.statuses[head] = ["pending ci/external"]
        self.assertEqual(self.run_forks(), [])
        self.assertEqual(self.merges(), [])
        self.gh.statuses[head] = ["success ci/external"]
        self.assertEqual(self.run_forks(), [])
        self.assertEqual(len(self.merges()), 1)

    def test_a_required_commit_status_beyond_the_first_page_counts(self):
        self.gh.required = ["ci/external"]
        head = self.open_sync_pr()
        self.gh.runs[head] = []
        self.gh.statuses[head] = [f"success bot/{n}" for n in range(40)] + ["success ci/external"]
        self.assertEqual(self.run_forks(), [])
        self.assertEqual(len(self.merges()), 1)

    def test_a_failed_required_commit_status_is_a_warning(self):
        config.set_setting("agent", False)  # with the agent on, it takes failing checks: see test_sync_ci
        self.gh.required = ["ci/external"]
        head = self.open_sync_pr()
        self.gh.statuses[head] = ["failure ci/external"]
        self.assertEqual(self.run_forks(), ["me/app: sync PR #1 checks failed: ci/external"])

    def test_commit_statuses_count_only_for_required_contexts(self):
        head = self.open_sync_pr()  # main requires nothing
        self.gh.runs[head] = ["completed success CI"]
        self.gh.statuses[head] = ["failure some bot"]
        self.assertEqual(self.run_forks(), [])
        self.assertEqual(len(self.merges()), 1)

    def test_a_check_run_a_later_run_of_the_same_check_replaced_does_not_count(self):
        head = self.open_sync_pr()  # its title check failed, then passed once the title was set
        self.gh.runs[head] = ["completed failure Pull request title", "completed success Pull request title"]
        self.assertEqual(self.run_forks(), [])
        self.assertEqual(len(self.merges()), 1)

    def test_the_newest_run_of_a_check_counts_even_when_it_failed(self):
        config.set_setting("agent", False)  # with the agent on, it takes failing checks: see test_sync_ci
        head = self.open_sync_pr()
        self.gh.runs[head] = ["completed success CI", "completed failure CI"]
        self.assertEqual(self.run_forks(), ["me/app: sync PR #1 checks failed: CI"])

    def test_a_forks_actions_left_off_is_a_warning(self):
        self.gh.workflow_states = ["active Release", "disabled_fork CI", "disabled_manually Website"]
        self.assertEqual(self.run_forks(), ["me/app: GitHub turned off its workflows (CI): enable Actions on me/app"])

    def test_a_workflow_a_schedule_idle_too_long_turned_off_is_a_warning(self):
        self.gh.workflow_states = ["disabled_inactivity Nightly"]
        self.assertEqual(self.run_forks(), ["me/app: GitHub turned off its workflows (Nightly): enable Actions on me/app"])

    # -- tending the open PR

    def test_a_title_that_is_not_the_syncs_is_set_back(self):
        self.open_sync_pr()
        self.gh.prs[0]["title"] = "Merge upstream"
        self.assertEqual(self.run_forks(), [])
        self.assertEqual(self.gh.prs[0]["title"], sync.TITLE)
        self.assertEqual(self.edits(), [("pr", "edit", "1", "--title", sync.TITLE)])
        self.run_forks()
        self.assertEqual(len(self.edits()), 1)  # right already

    def test_a_dry_run_only_says_it_would_set_the_title(self):
        self.open_sync_pr()
        self.gh.prs[0]["title"] = "Merge upstream"
        self.assertEqual(self.run_forks(dry=True), [])
        self.assertEqual((self.gh.prs[0]["title"], self.edits()), ("Merge upstream", []))

    def test_upstream_news_wait_while_an_open_pr_is_under_a_week_old(self):
        head = self.open_sync_pr()
        self.commit_to(self.upstream, "b.txt", "2")
        for days in (1, 5):
            self.advance(days)
            self.assertEqual(self.run_forks(), [])
            self.assertEqual(self.tip("sync/upstream"), head)
        self.assertIn("me/app: new upstream commits wait for the next sync", self.said)

    def test_the_forks_own_commit_reaches_the_open_pr_but_upstreams_news_wait(self):
        head = self.open_sync_pr()
        news = self.commit_to(self.upstream, "b.txt", "2")
        mine = self.commit_to(self.origin, "c.txt", "3")
        self.advance(2)
        self.assertEqual(self.run_forks(), [])
        tip = self.tip("sync/upstream")
        self.assertEqual([self.has_commit(tip, sha) for sha in (head, mine, news)], [True, True, False])
        self.assertEqual(len(self.gh.prs), 1)

    def test_a_branch_dated_long_ago_but_pushed_now_still_waits_the_week(self):
        head = self.open_sync_pr()
        long_ago = {"GIT_COMMITTER_DATE": "2020-01-01T00:00:00Z", "GIT_AUTHOR_DATE": "2020-01-01T00:00:00Z"}
        with mock.patch.dict(os.environ, long_ago):
            old = self.commit_to(self.origin, "c.txt", "3", branch="sync/upstream")  # pushed now, made in 2020
        news = self.commit_to(self.upstream, "b.txt", "2")
        self.advance(1)
        self.assertEqual(self.run_forks(), [])
        self.assertEqual(self.tip("sync/upstream"), old)
        self.assertFalse(self.has_commit(old, news))
        self.advance(8)  # a week after it was first seen
        self.assertEqual(self.run_forks(), [])
        self.assertTrue(self.has_commit(self.tip("sync/upstream"), news))
        self.assertTrue(self.has_commit(self.tip("sync/upstream"), head))

    def test_check_grace_uses_the_latest_push_from_github_even_without_a_local_note(self):
        head = self.open_sync_pr()
        stamp = "%Y-%m-%dT%H:%M:%SZ"
        self.gh.pushes = [(self.clock - datetime.timedelta(days=8)).strftime(stamp), self.clock.strftime(stamp)]
        os.remove(seen.path())  # a machine that never saw this branch
        self.gh.runs[head] = []
        self.assertEqual(self.run_forks(), [])
        self.assertEqual(self.merges(), [])
        self.clock += datetime.timedelta(seconds=sync.GRACE)
        self.assertEqual(self.run_forks(), [])
        self.assertEqual(self.merges(), [self.merge_call(head)])

    def test_a_later_push_restarts_check_grace_even_when_the_head_is_already_noted(self):
        head = self.open_sync_pr()  # noted as pushed now
        self.advance(8)
        self.gh.pushes = [self.clock.strftime("%Y-%m-%dT%H:%M:%SZ")]  # moved away and back to head today
        self.gh.runs[head] = []
        self.assertEqual(self.run_forks(), [])
        self.assertEqual(self.merges(), [])
        self.clock += datetime.timedelta(seconds=sync.GRACE)
        self.assertEqual(self.run_forks(), [])
        self.assertEqual(self.merges(), [self.merge_call(head)])

    def test_a_branch_a_closed_pr_left_gets_upstreams_news_at_the_next_slot(self):
        self.open_sync_pr()
        self.advance(8)
        self.gh.prs.clear()  # the user closed the PR and left its branch
        news = self.commit_to(self.upstream, "b.txt", "2")
        self.assertEqual(self.run_forks(), [])
        self.assertTrue(self.has_commit(self.tip("sync/upstream"), news))
        self.assertEqual(len(self.creates()), 2)

    def test_the_grace_for_checks_to_start_counts_from_when_the_head_was_pushed_not_made(self):
        self.open_sync_pr()
        long_ago = {"GIT_COMMITTER_DATE": "2020-01-01T00:00:00Z", "GIT_AUTHOR_DATE": "2020-01-01T00:00:00Z"}
        with mock.patch.dict(os.environ, long_ago):
            old = self.commit_to(self.origin, "c.txt", "3", branch="sync/upstream")  # pushed now, made in 2020
        self.gh.runs[old] = []
        self.advance(1)
        self.assertEqual(self.run_forks(), [])
        self.assertEqual(self.merges(), [])  # its checks may still be starting
        self.clock += datetime.timedelta(seconds=sync.GRACE)
        self.assertEqual(self.run_forks(), [])
        self.assertEqual(len(self.merges()), 1)

    def test_a_pr_that_could_not_take_the_forks_commits_is_not_merged(self):
        head = self.open_sync_pr()
        self.gh.runs[head] = ["completed success CI"]
        mine = self.commit_to(self.origin, "c.txt", "3")
        git = sync.Job.git

        def push_refused(job, *args):
            return (1, "remote: denied") if args[0] == "push" else git(job, *args)

        with mock.patch.object(sync.Job, "git", push_refused):
            warnings = self.run_forks()
        self.assertEqual(warnings, ["me/app: push of sync/upstream failed (exit 1): remote: denied"])
        self.assertEqual((self.merges(), self.tip("sync/upstream")), ([], head))
        self.assertFalse(self.has_commit(self.tip("sync/upstream"), mine))

    def test_a_fork_commit_that_lands_while_the_checks_are_read_holds_the_merge_to_the_next_run(self):
        head = self.open_sync_pr()
        self.gh.runs[head] = ["completed success CI"]
        real = self.gh.__call__
        landed = []

        def racing(slug, *args, **kw):
            if any("/check-runs" in a for a in args) and not landed:
                landed.append(self.commit_to(self.origin, "c.txt", "3"))
            return real(slug, *args, **kw)

        with mock.patch.object(github, "gh", racing):
            self.assertEqual(self.run_forks(), [])
        self.assertEqual((self.merges(), len(self.gh.prs)), ([], 1))
        self.assertIn("me/app: sync PR #1 waits: it lacks the newest commits of main", self.said)
        self.assertEqual(self.run_forks(), [])  # the next run puts it on the PR, and its checks restart
        self.assertTrue(self.has_commit(self.tip("sync/upstream"), landed[0]))

    def test_the_forks_commit_reaches_the_open_pr_when_upstream_has_no_news_for_it(self):
        head = self.open_sync_pr()
        self.merge_upstream_into_main()  # the user did it by hand: no news left
        mine = self.commit_to(self.origin, "c.txt", "3")
        self.advance(1)
        self.assertEqual(self.run_forks(), [])
        tip = self.tip("sync/upstream")
        self.assertTrue(self.has_commit(tip, mine) and self.has_commit(tip, head))
        self.assertEqual((self.merges(), len(self.gh.prs)), ([], 1))  # the new head waits for its own checks

    def test_a_week_old_open_pr_is_brought_up_to_date_on_the_same_pr(self):
        first = self.open_sync_pr()
        refs = self.refs()
        self.assertEqual(self.run_forks(), [])
        self.assertEqual((self.refs(), len(self.creates())), (refs, 1))  # a second run changes nothing
        news = self.commit_to(self.upstream, "b.txt", "2")
        self.advance(7)
        self.assertEqual(self.run_forks(), [])
        second = self.tip("sync/upstream")
        self.assertTrue(self.has_commit(second, first))  # pushed on top, not forced
        self.assertTrue(self.has_commit(second, news))
        self.assertEqual((len(self.gh.prs), len(self.creates())), (1, 1))

    def test_a_forks_commit_another_machine_pushed_first_is_not_an_error(self):
        self.open_sync_pr()
        mine = self.commit_to(self.origin, "c.txt", "3")
        prepare = sync.Job.prepare

        def prepare_then_lose_the_race(job):
            prepare(job)
            self.other_machine_merges(mine)

        with mock.patch.object(sync.Job, "prepare", prepare_then_lose_the_race):
            self.assertEqual(self.run_forks(), [])
        self.assertTrue(self.has_commit(self.tip("sync/upstream"), mine))
        self.assertIn("me/app: sync/upstream was pushed by another machine", self.said)

    def merge_upstream_into_main(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp) / "work"
            self.git("clone", "-q", "-b", "main", str(self.origin), str(work), cwd=Path(tmp))
            self.git("fetch", "-q", str(self.upstream), "main", cwd=work)
            self.git("merge", "-q", "--no-ff", "-m", "by hand", "FETCH_HEAD", cwd=work)
            self.git("push", "-q", "origin", "HEAD:refs/heads/main", cwd=work)

    def other_machine_merges(self, sha):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp) / "work"
            self.git("clone", "-q", "-b", "sync/upstream", str(self.origin), str(work), cwd=Path(tmp))
            self.git("merge", "-q", "--no-ff", "-m", "merged elsewhere", sha, cwd=work)
            self.git("push", "-q", "origin", "HEAD:refs/heads/sync/upstream", cwd=work)


if __name__ == "__main__":
    unittest.main()

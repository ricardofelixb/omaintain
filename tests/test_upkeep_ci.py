"""The CI phase of an upkeep PR: judged each timer run and at each CI agent's exit, failing checks fixed by the agent
within MAX_LAUNCHES starts, a green PR squash-merged, and what the run left released or swept. The loop runs on a temp
git repo as the remote, the same harness as test_upkeep_run, with ci.judge, gh and the agents stubbed."""

# pyright: basic

import datetime
import io
import json
import os
import sys
import time
import unittest
from contextlib import nullcontext, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.dont_write_bytecode = True
from engine import agents, ci, config, github, review, schedule, upkeep
from support import ROOT, load_entry
from test_upkeep_run import SAYS, SLUG, T0, Remote

LATER = T0 + datetime.timedelta(minutes=30)
LIMIT = "still going after 20 rounds"
LOG = "FAIL test_a\nAssertionError: 1 != 2\n"
REQUIRED_CHECKS = ci.required_checks  # the real read, which the Ci cases stub


class Ci(Remote):
    """A loop whose clean review opened a ready PR, with merge on; ci.judge, `gh pr view|checks|merge` and `gh run` stubbed."""

    def setUp(self):
        super().setUp()
        config.set_upkeep_merge(SLUG, True)
        self.verdict, self.failed, self.pr_state, self.pr_head, self.required = "pending", [], "OPEN", None, set()
        self.checks = [{"name": "test", "link": f"https://github.com/{SLUG}/actions/runs/77/job/5", "bucket": "fail"}]
        self.logs, self.merge_answer, self.judged, self.clock, self.after_merge = {"77": LOG}, (0, ""), [], LATER, None
        self.checks_answer, self.real_judge = None, ci.judge
        self.merged_at = "2025-01-08T12:34:56Z"
        for target, name, stand_in in (
            (ci, "judge", self.judge),
            (ci, "required_checks", lambda slug, base: self.required),
        ):
            patch = mock.patch.object(target, name, stand_in)
            patch.start()
            self.addCleanup(patch.stop)

    def judge(self, slug, sha, first_seen, required_only=False, **more):
        self.judged.append((slug, sha, required_only))
        return self.verdict, list(self.failed)

    def head(self):
        return self.pr_head or self.git(self.remote, "rev-parse", upkeep.load(SLUG)["branch"])

    def gh(self, slug, *args, json_out=False):
        key = args[:2]
        if key == ("pr", "view"):
            self.gh_calls.append((slug, args, None))
            return 0, json.dumps({"state": self.pr_state, "headRefOid": self.head(), "mergedAt": self.merged_at if self.pr_state == "MERGED" else None})
        if key == ("pr", "checks"):
            self.gh_calls.append((slug, args, None))
            return self.checks_answer or (1, json.dumps(self.checks))  # gh exits non-zero while a check fails
        if key == ("run", "view"):
            self.gh_calls.append((slug, args, None))
            return 0, self.logs.get(args[2], "")
        if key == ("pr", "merge"):
            self.gh_calls.append((slug, args, None))
            self.pr_head = self.after_merge or self.pr_head
            return self.merge_answer
        if key == ("run", "rerun"):
            self.gh_calls.append((slug, args, None))
            return 0, ""
        return super().gh(slug, *args, json_out=json_out)

    def calls(self, *key):
        return [args for _, args, _ in self.gh_calls if args[: len(key)] == key]

    def tick(self):
        """One step of the repo at a clock an hour on from the last: the timer's judgment, or an agent's exit."""
        self.clock += datetime.timedelta(hours=1)
        return upkeep.advance(SLUG, self.say, clock=lambda: self.clock)

    def agent_ends(self, text="y = 2\n", **kwargs):
        """The agent ends having left `text` in engine/a.py, none to leave nothing."""
        self.finish(edit=False, **kwargs)
        if text is not None:
            (Path(upkeep.clone_path(SLUG)) / "engine/a.py").write_text(text)

    def in_checks(self):
        """A run from its start to its ready PR, waiting for checks."""
        self.tend()
        self.starts.clear()
        self.agent_ends()
        self.assertEqual(self.tick()["phase"], "reviewing")
        self.review_ends("VERDICT: clean\n")
        state = self.tick()
        self.starts.clear()  # the reviewer's
        self.published, self.judged = self.judged, []  # the read at its publication
        return state

    def in_fixing(self, failed=("test",)):
        self.in_checks()
        self.verdict, self.failed = "failed", list(failed)
        state = self.tick()
        self.assertEqual(state["phase"], "fixing-ci")
        return state

    def prompt(self, index=-1):
        text = self.starts[index][0][-1]
        return Path(text.split("__ofm_prompt_0=")[1].split("; ")[0].strip("'")).read_text()


class Phase(Ci):
    def test_failed_job_tails_are_shared_by_run_and_bounded(self):
        self.checks.append({"name": "lint", "link": f"https://github.com/{SLUG}/actions/runs/77/job/6"})
        self.logs["77"] = "old output" + "x" * review.FINDINGS_MAX + LOG
        text, runs = ci.failures(SLUG, 12, ["test", "lint"])
        self.assertEqual(runs, ["77"])
        self.assertEqual(self.calls("run", "view"), [("run", "view", "77", "--log-failed")])
        self.assertLessEqual(len(text), review.FINDINGS_MAX)
        self.assertIn("test, lint", text)
        self.assertTrue(text.endswith(LOG.strip()))

    def test_a_clean_review_with_merge_on_opens_a_ready_pr_and_waits_for_its_checks(self):
        state = self.in_checks()
        self.assertEqual((state["phase"], state["pr"]["number"], state["ci_launches"], state["ci"]), ("checks", 12, 0, {"failed": []}))
        self.assertNotIn("--draft", self.calls("pr", "create")[0])
        self.assertEqual(self.published, [(SLUG, self.head(), False)])  # read at once: they may have passed already
        self.assertTrue(os.path.isdir(upkeep.clone_path(SLUG)))

    def test_a_clean_review_of_a_head_whose_checks_passed_merges_in_the_same_step(self):
        state = self.in_checks()
        upkeep.save(SLUG, {**state, "phase": "needs-you", "reason": upkeep.LIMIT})
        upkeep.manage_stop(SLUG, dismiss=False, say=self.say, clock=lambda: self.clock)
        self.review_ends("VERDICT: clean\n")
        self.verdict = "passed"  # its checks ran on the head the reviewer passed again
        state = self.tick()  # the reviewer's exit: no hourly run in between
        self.assertEqual((state["phase"], len(self.calls("pr", "merge"))), ("merged", 1))

    def test_a_clean_review_that_publishes_a_head_whose_checks_passed_merges_and_records_its_changelog_in_the_same_step(self):
        self.tend()
        self.agent_ends()
        self.assertEqual(self.tick()["phase"], "reviewing")
        self.review_ends("VERDICT: clean\n")
        self.verdict = "passed"  # the head's checks ran before the PR opened
        state = self.tick()
        self.assertEqual((state["phase"], len(self.calls("pr", "merge"))), ("merged", 1))
        self.assertEqual(upkeep.changelog_of(SLUG), {"pr": 12, "url": state["pr"]["url"], "mergedAt": self.clock.isoformat(), "lines": [SAYS]})

    def test_pending_checks_wait(self):
        self.in_checks()
        state = self.tick()
        self.assertEqual((state["phase"], state["reason"], self.calls("pr", "merge"), self.starts), ("checks", "", [], []))
        self.assertEqual(self.judged, [(SLUG, self.head(), False)])  # an agent's PR: every check counts

    def test_passed_checks_squash_merge_the_judged_head_and_the_loop_is_over(self):
        self.in_checks()
        self.verdict = "passed"
        state = self.tick()
        self.assertEqual(self.calls("pr", "merge"), [("pr", "merge", "12", "--squash", "--delete-branch", "--match-head-commit", self.head())])
        self.assertEqual((state["phase"], state["pr"]["number"], state["reason"]), ("merged", 12, ""))
        self.assertIn(f"upkeep {SLUG}: PR #12 merged", self.said)

    def test_a_merged_loop_releases_its_clone_scratch_and_config_but_keeps_its_logs(self):
        self.in_checks()
        self.verdict = "passed"
        self.tick()
        for gone in (upkeep.clone_path(SLUG), upkeep.tmp_dir(SLUG), upkeep.named(SLUG, "summary.md"), upkeep.trusted_config(SLUG)):
            self.assertFalse(os.path.lexists(gone), gone)
        names = os.listdir(upkeep.named(SLUG, ""))
        self.assertIn("state.json", names)
        self.assertTrue([name for name in names if name.endswith(".log")])

    def test_the_timer_judges_a_loop_in_checks_before_it_starts_a_due_repo(self):
        self.in_checks()
        config.set_upkeep_enabled("me/beta", True)
        self.verdict, self.said = "passed", []
        self.tend(T0 + datetime.timedelta(hours=2))
        self.assertEqual(upkeep.load(SLUG)["phase"], "merged")
        self.assertEqual(upkeep.load("me/beta")["phase"], "implementing")
        merged, started = f"upkeep {SLUG}: PR #12 merged", "upkeep me/beta: started on ."
        self.assertLess(self.said.index(merged), self.said.index(started))

    def test_a_loop_in_checks_is_not_started_again_when_the_next_slot_comes(self):
        self.in_checks()
        self.tend(T0 + datetime.timedelta(days=7))
        self.assertEqual((upkeep.load(SLUG)["phase"], self.starts), ("checks", []))

    def ends_by_hand(self, gone):
        self.in_checks()
        self.pr_state = gone
        state = self.tick()
        self.assertEqual(state["phase"], gone.lower())
        self.assertEqual((self.judged, self.calls("pr", "merge"), os.path.lexists(upkeep.clone_path(SLUG))), ([], [], False))

    def test_a_pr_closed_by_someone_else_ends_the_loop_without_a_judgment_or_a_merge(self):
        self.ends_by_hand("CLOSED")

    def test_a_pr_merged_by_someone_else_ends_the_loop_and_records_its_changelog(self):
        self.ends_by_hand("MERGED")
        self.assertEqual(upkeep.changelog_of(SLUG)["mergedAt"], self.merged_at)

    def test_missing_checks_need_you_with_the_forks_words(self):
        self.in_checks()
        self.verdict = "missing"
        self.required = {"ci"}
        state = self.tick()
        self.assertEqual((state["phase"], state["reason"]), ("needs-you", "PR #12: its required checks didn't all run"))
        self.assertEqual((self.calls("pr", "merge"), os.path.isdir(upkeep.clone_path(SLUG))), ([], True))
        self.verdict, self.required = "missing", set()
        upkeep.save(SLUG, {**upkeep.load(SLUG), "phase": "checks"})
        self.assertEqual(self.tick()["reason"], "PR #12: no checks ran, though it has workflows")

    def test_a_merge_github_refuses_needs_you_with_its_message_and_leaves_the_pr_open(self):
        self.in_checks()
        self.verdict = "passed"
        self.merge_answer = (1, "Pull request #12 is not mergeable: the base branch policy prohibits the merge.\n")
        state = self.tick()
        self.assertEqual((state["phase"], state["reason"]), ("needs-you", "gh pr merge failed (exit 1)"))
        self.assertIn("base branch policy prohibits the merge", Path(state["log"]).read_text())
        self.assertEqual((self.calls("pr", "close"), os.path.isdir(upkeep.clone_path(SLUG))), ([], True))

    @mock.patch("engine.notify.thread_id", return_value="dm")
    @mock.patch("engine.notify.alma", return_value="")
    def test_a_merge_error_with_a_merged_pr_sends_a_merge_notice_not_a_stall(self, alma, _thread):
        self.in_checks()
        self.verdict, self.merge_answer = "passed", (1, "already merged")
        gh = self.gh

        def merged_during_request(slug, *args, **kwargs):
            if args[:2] == ("pr", "merge"):
                self.pr_state = "MERGED"
            return gh(slug, *args, **kwargs)

        with mock.patch.object(github, "gh", merged_during_request):
            self.assertEqual(self.tick()["phase"], "merged")
            self.assertEqual(self.tick()["phase"], "merged")
        alma.assert_called_once()
        text = alma.call_args.args[3]
        self.assertIn(f"{SLUG}: Upkeep merged", text)
        self.assertIn(SAYS, text)
        self.assertTrue(text.endswith(f"[PR #12](https://github.com/{SLUG}/pull/12)"))

    def test_a_merge_refused_because_the_head_moved_is_judged_again_next_run(self):
        self.in_checks()
        self.verdict, self.merge_answer, self.after_merge = "passed", (1, "head branch was modified"), "e" * 40
        state = self.tick()
        self.assertEqual((state["phase"], state["reason"]), ("checks", ""))
        self.pr_head, self.after_merge, self.merge_answer = None, None, (0, "")
        self.assertEqual(self.tick()["phase"], "merged")

    def in_draft(self):
        config.set_upkeep_merge(SLUG, False)
        self.tend()
        self.agent_ends()
        self.tick()
        self.review_ends("VERDICT: clean\n")
        return self.tick()

    def test_a_draft_ends_the_loop_when_it_opens_and_its_checks_are_never_judged(self):
        state = self.in_draft()
        self.assertEqual((state["phase"], os.path.lexists(upkeep.clone_path(SLUG)), self.judged), ("draft", False, []))

    @mock.patch("engine.notify.thread_id", return_value="dm")
    @mock.patch("engine.notify.alma", return_value="")
    def test_draft_then_manually_merged_notices_keep_the_saved_summary(self, alma, _thread):
        draft = self.in_draft()
        self.pr_state = "MERGED"
        for _ in range(2):
            self.assertEqual(upkeep.waits(SLUG, draft, self.say), "")
        opened, landed = [call.args[3] for call in alma.call_args_list]
        self.assertIn(f"{SLUG}: Upkeep draft opened", opened)
        self.assertIn(f"{SLUG}: Upkeep merged", landed)
        for message in (opened, landed):
            self.assertIn(SAYS, message)
            self.assertIn(upkeep.title_of(SAYS, "."), message)
            self.assertTrue(message.endswith(f"[PR #12](https://github.com/{SLUG}/pull/12)"))

    @mock.patch("engine.notify.thread_id", return_value="dm")
    @mock.patch("engine.notify.alma", return_value="")
    def test_checks_need_you_once_then_a_successful_merge_is_reported_once(self, alma, _thread):
        self.in_checks()
        self.verdict, self.required = "missing", {"ci"}
        for _ in range(2):
            upkeep.save(SLUG, {**upkeep.load(SLUG), "phase": "checks"})
            self.assertEqual(self.tick()["phase"], "needs-you")
        upkeep.save(SLUG, {**upkeep.load(SLUG), "phase": "checks"})
        self.verdict = "passed"
        self.assertEqual(self.tick()["phase"], "merged")
        self.assertEqual(self.tick()["phase"], "merged")
        waiting, landed = [call.args[3] for call in alma.call_args_list]
        self.assertIn(f"{SLUG}: Upkeep needs you", waiting)
        self.assertIn("required checks didn't all run", waiting)
        self.assertIn(f"{SLUG}: Upkeep merged", landed)
        self.assertIn(SAYS, landed)
        for message in (waiting, landed):
            self.assertTrue(message.endswith(f"[PR #12](https://github.com/{SLUG}/pull/12)"))

    def test_a_github_read_that_fails_waits_for_the_next_run_with_a_short_reason(self):
        self.in_checks()
        with mock.patch.object(ci, "judge", side_effect=ci.Failed("reading the check runs of abc failed (exit 1): HTTP 502")):
            state = self.tick()
        self.assertEqual((state["phase"], state["reason"]), ("checks", "PR #12: reading the check runs of abc failed (exit 1)"))
        self.assertTrue(any(line.startswith("WARN ") and line.endswith("waits for its checks: PR #12: reading the check runs of abc failed (exit 1)") for line in self.said))
        self.assertIn("HTTP 502", Path(state["log"]).read_text())  # the whole message is in the run's log
        self.assertEqual(self.tick()["reason"], "")


class Judging(Ci):
    """What the judgment counts and reads, with the real ci.judge over stubbed check runs."""

    def real(self, runs, workflows=1):
        for target, name, stand_in in (
            (ci, "judge", self.real_judge),
            (ci, "check_runs", lambda slug, sha: runs),
            (ci, "statuses", lambda slug, sha, contexts: []),
            (ci, "workflows", lambda slug: workflows),
        ):
            patch = mock.patch.object(target, name, stand_in)
            patch.start()
            self.addCleanup(patch.stop)

    def test_a_failing_cla_check_fails_an_upkeep_pr_the_forks_agent_pr_is_not_held_to_it(self):
        self.in_checks()
        self.real([ci.Run("completed", "success", "test"), ci.Run("completed", "failure", "CLA")])
        state = self.tick()
        self.assertEqual((state["phase"], state["ci"]["failed"], self.calls("pr", "merge")), ("fixing-ci", ["CLA"], []))
        self.assertEqual(ci.judge(SLUG, "a" * 40, lambda sha: LATER, required=set(), runs=None, clock=lambda: LATER), ("passed", []))

    def test_a_head_someone_else_pushed_whose_checks_never_start_is_missing_after_the_grace_not_pending_for_ever(self):
        self.in_checks()
        self.real([])
        self.pr_head = "e" * 40
        self.assertEqual(self.tick()["phase"], "checks")  # first seen
        self.assertEqual(self.tick()["phase"], "needs-you")  # an hour on, past the grace
        self.assertEqual(upkeep.load(SLUG)["reason"], "PR #12: no checks ran, though it has workflows")

    def test_a_head_seen_again_inside_the_grace_is_still_pending(self):
        self.in_checks()
        self.real([])
        self.pr_head = "e" * 40
        state = self.tick()
        self.clock -= datetime.timedelta(minutes=50)
        self.assertEqual((self.tick()["phase"], state["pushed"]["sha"]), ("checks", "e" * 40))

    def test_a_github_read_of_the_failed_checks_that_fails_is_retried_with_a_short_reason(self):
        self.in_checks()
        self.verdict, self.failed = "failed", ["test"]
        self.checks_answer = (1, "error connecting to api.github.com\nretrying\nretrying\ngave up\n")
        state = self.tick()
        self.assertEqual((state["phase"], self.starts, self.calls("run", "view")), ("checks", [], []))  # not taken for no checks
        self.assertEqual(state["reason"], "PR #12: gh pr checks failed (exit 1)")
        self.assertIn("error connecting", Path(state["log"]).read_text())  # the whole message is in the run's log
        self.assertTrue(any(line.startswith("WARN ") and "PR #12: gh pr checks failed (exit 1)" in line for line in self.said))
        self.checks_answer = None
        self.assertEqual(self.tick()["phase"], "fixing-ci")

    def test_a_failed_log_read_is_retried_too(self):
        self.in_checks()
        self.verdict, self.failed = "failed", ["test"]
        with mock.patch.object(github, "gh", lambda slug, *args, json_out=False: (1, "boom") if args[:2] == ("run", "view") else self.gh(slug, *args, json_out=json_out)):
            state = self.tick()
        self.assertEqual((state["phase"], state["reason"], self.starts), ("checks", "PR #12: gh run view 77 failed (exit 1)", []))
        self.assertIn("boom", Path(state["log"]).read_text())

    def test_a_required_checks_read_that_fails_merges_nothing_until_a_read_succeeds(self):
        self.in_checks()
        detail = "gh: Resource not accessible by personal access token (HTTP 403)"
        with mock.patch.object(ci, "judge", mock.Mock(side_effect=ci.Failed(f"reading the required checks of main failed (exit 1): {detail}"))):
            state = self.tick()
        self.assertEqual((state["phase"], state["reason"]), ("checks", "PR #12: reading the required checks of main failed (exit 1)"))
        self.assertEqual(self.calls("pr", "merge"), [])
        self.assertIn(detail, Path(state["log"]).read_text())
        self.verdict = "passed"
        self.assertEqual((self.tick()["phase"], len(self.calls("pr", "merge"))), ("merged", 1))

    def test_a_read_that_succeeds_while_the_agent_slot_is_taken_clears_the_failed_ones_reason(self):
        self.in_checks()
        with mock.patch.object(ci, "judge", mock.Mock(side_effect=ci.Failed("reading the check runs of abc failed (exit 1)", "gh: Bad Gateway (HTTP 502)"))):
            self.assertTrue(self.tick()["reason"])
        self.verdict, self.failed = "failed", ["test"]
        with mock.patch.object(review, "agent_slot", lambda slug: nullcontext(False)):
            state = self.tick()
        self.assertEqual((state["phase"], state["reason"], "unread" in state, self.starts), ("checks", "", False, []))
        self.assertEqual(upkeep.load(SLUG), state)
        self.assertEqual(self.tick()["phase"], "fixing-ci")  # the CI fix starts once the slot is free

    def test_each_new_answer_of_a_failed_required_checks_read_is_logged_whole_once(self):
        self.in_checks()
        answer = [(1, '{"message":"Resource not accessible by integration","status":"403"}\ngh: Forbidden (HTTP 403)')]

        def gh(slug, *args, json_out=False):
            return answer[0] if any(a.endswith("/protection/required_status_checks") for a in args) else self.gh(slug, *args, json_out=json_out)

        with mock.patch.object(ci, "judge", lambda slug, sha, *rest, base, **more: REQUIRED_CHECKS(slug, base)), mock.patch.object(github, "gh", gh):
            state = self.tick()
            self.assertIn("Resource not accessible by integration", Path(state["log"]).read_text())  # not only gh's last line
            answer[0] = (1, "gh: Bad Gateway (HTTP 502)")
            self.tick()
            state = self.tick()
        self.assertEqual((state["phase"], state["reason"]), ("checks", "PR #12: reading the required checks of main failed (exit 1)"))
        self.assertEqual(Path(state["log"]).read_text().count("Bad Gateway (HTTP 502)"), 1)  # a new answer, though its reason is not

    def test_the_plain_status_shows_the_phase_the_pr_and_the_failed_checks_of_each_repo_with_a_run(self):
        self.in_fixing(("test", "lint"))
        out = io.StringIO()
        answer = {"state": "ok", "login": "me", "message": "", "repos": [{"slug": SLUG, "private": False, "enabled": True, "merge": True}]}
        with mock.patch.object(github, "repo_list", lambda held: answer), redirect_stdout(out), redirect_stderr(io.StringIO()):
            self.assertEqual(load_entry().main(["--here", "upkeep", "status"]), 0)
        line = next(line for line in out.getvalue().splitlines() if SLUG in line)
        for shown in ("fixing-ci", "PR #12", "test", "lint"):
            self.assertIn(shown, line)
        upkeep.save(SLUG, {**upkeep.load(SLUG), "phase": "checks"})
        out.truncate(0), out.seek(0)
        with mock.patch.object(github, "repo_list", lambda held: answer), redirect_stdout(out), redirect_stderr(io.StringIO()):
            self.assertEqual(load_entry().main(["--here", "upkeep", "status"]), 0)
        self.assertIn("checks  PR #12  failed: test, lint", out.getvalue())  # until its checks pass


class Moved(Ci):
    """Someone else pushed a new head to the PR's branch while the loop waited."""

    def other_pushes(self):
        branch = upkeep.load(SLUG)["branch"]
        old = self.git(self.remote, "rev-parse", branch)
        tree = self.git(self.remote, "rev-parse", f"{old}^{{tree}}")
        new = self.git(self.remote, "-c", "user.name=o", "-c", "user.email=o@o", "commit-tree", tree, "-p", old, "-m", "their push")
        self.git(self.remote, "update-ref", f"refs/heads/{branch}", new)
        self.pr_head = new
        return new

    def test_the_ci_agent_starts_from_the_head_that_failed_not_the_clones_old_one(self):
        self.in_checks()
        head = self.other_pushes()
        self.verdict, self.failed = "failed", ["test"]
        self.assertEqual(self.tick()["phase"], "fixing-ci")
        self.assertEqual(self.git(upkeep.clone_path(SLUG), "rev-parse", "HEAD"), head)

    def test_a_fix_that_changed_nothing_on_a_head_someone_else_pushed_reruns_the_failed_jobs(self):
        self.in_checks()
        self.other_pushes()
        self.verdict, self.failed = "failed", ["test"]
        self.tick()
        self.agent_ends(None)
        state = self.tick()
        self.assertEqual((state["phase"], self.calls("run", "rerun")), ("checks", [("run", "rerun", "77", "--failed")]))

    def test_a_fix_on_a_head_someone_else_pushed_is_pushed_on_top_of_it(self):
        self.in_checks()
        head = self.other_pushes()
        self.verdict, self.failed = "failed", ["test"]
        self.tick()
        self.agent_ends("fixed = 1\n")
        state = self.tick()
        self.assertEqual(state["phase"], "checks")
        self.assertEqual(self.git(self.remote, "rev-parse", f"{state['branch']}~1"), head)


class Fixing(Ci):
    def test_failed_checks_start_the_agent_in_the_clone_with_the_check_names_and_their_log_and_count_one_launch(self):
        state = self.in_fixing()
        self.assertEqual((state["ci_launches"], state["launches"], state["ci"]["failed"]), (1, 2, ["test"]))
        (argv, kwargs), = self.starts
        self.assertEqual(kwargs["cwd"], upkeep.clone_path(SLUG))
        told = self.prompt()
        self.assertTrue(told.startswith((ROOT / "prompts" / "upkeep-ci.md").read_text().rstrip()))
        self.assertIn("test", told)
        self.assertIn(LOG.strip(), told)
        self.assertEqual(self.calls("run", "view"), [("run", "view", "77", "--log-failed")])
        self.assertRegex(state["log"], r"/run-\d{8}-\d{6}\.log\Z")
        self.assertIn(f"upkeep {SLUG}: the CI agent fixes failed checks (test)", self.said)

    def test_the_log_is_the_tail_of_each_failed_run_capped_in_all(self):
        self.checks.append({"name": "lint", "link": f"https://github.com/{SLUG}/actions/runs/78/job/6", "bucket": "fail"})
        self.logs = {"77": "a" * 30000 + "END77", "78": "b" * 30000 + "END78"}
        state = self.in_fixing(("test", "lint"))
        self.assertLessEqual(len(state["ci"]["log"]), review.FINDINGS_MAX)
        self.assertIn("END77", state["ci"]["log"])
        self.assertIn("END78", state["ci"]["log"])
        self.assertEqual(len(self.calls("run", "view")), 2)

    def test_the_agents_fix_is_committed_and_pushed_plainly_to_the_prs_branch_and_the_loop_waits_for_checks_again(self):
        state = self.in_fixing()
        before = self.git(self.remote, "rev-parse", state["branch"])
        self.agent_ends("fixed = 1\n", summary="Fix test_a.")
        state = self.tick()
        self.assertEqual((state["phase"], state["ci_launches"], state["pr"]["number"]), ("checks", 1, 12))
        after = self.git(self.remote, "rev-parse", state["branch"])
        self.assertNotEqual(after, before)
        self.assertEqual(self.git(self.remote, "rev-list", "--count", f"{before}..{after}"), "1")
        self.assertEqual(self.git(self.remote, "log", "-1", "--format=%s", state["branch"]), "fix(ci): fix test_a.")
        self.assertEqual(self.git(self.remote, "show", f"{state['branch']}:engine/a.py"), "fixed = 1")
        self.assertEqual(self.git(upkeep.clone_path(SLUG), "status", "--porcelain"), "")
        self.assertEqual(self.remote_branches(), ["main", state["branch"]])
        self.assertEqual(state["pushed"]["sha"], after)

    def test_a_fix_with_no_summary_is_committed_with_the_failed_names(self):
        self.in_fixing()
        self.agent_ends("fixed = 1\n", summary=None)
        state = self.tick()
        self.assertEqual(self.git(self.remote, "log", "-1", "--format=%s", state["branch"]), "fix(ci): fix failing checks: test")

    def test_the_changelog_uses_the_pr_summary_not_the_ci_fix_summary(self):
        self.in_fixing()
        self.agent_ends("fixed = 1\n", summary="Fix test_a.")
        self.assertEqual(self.tick()["phase"], "checks")
        self.verdict = "passed"
        self.assertEqual(self.tick()["phase"], "merged")
        self.assertEqual(upkeep.changelog_of(SLUG)["lines"], [SAYS])

    def test_failed_then_fixed_then_failed_again_then_fixed_and_green_merges_after_two_launches(self):
        self.in_fixing()
        self.agent_ends("fixed = 1\n")
        self.assertEqual(self.tick()["phase"], "checks")
        self.logs["77"] = "second failure\n"
        state = self.tick()  # failed again
        self.assertEqual((state["phase"], state["ci_launches"]), ("fixing-ci", 2))
        self.assertIn("second failure", self.prompt())
        self.assertNotIn(LOG.strip(), self.prompt())
        self.agent_ends("fixed = 2\n")
        self.assertEqual(self.tick()["phase"], "checks")
        self.verdict, self.failed = "passed", []
        state = self.tick()
        self.assertEqual((state["phase"], state["ci_launches"], len(self.calls("pr", "merge"))), ("merged", 2, 1))
        self.assertEqual(self.git(self.remote, "show", f"{state['branch']}:engine/a.py"), "fixed = 2")

    def test_the_21st_fix_start_is_refused_and_the_repo_needs_you_with_the_failed_checks_and_the_pr_open(self):
        self.in_checks()
        upkeep.save(SLUG, {**upkeep.load(SLUG), "ci_launches": 20})
        self.verdict, self.failed = "failed", ["test"]
        state = self.tick()
        self.assertEqual((state["phase"], state["reason"], state["ci_launches"], self.starts), ("needs-you", LIMIT, 20, []))
        self.assertEqual(state["ci"]["failed"], ["test"])
        self.assertIn(LOG.strip(), state["ci"]["log"])
        self.assertEqual((self.calls("pr", "merge"), self.calls("pr", "close"), os.path.isdir(upkeep.clone_path(SLUG))), ([], [], True))
        self.assertEqual(state["pr"]["number"], 12)
        self.assertIn(f"WARN upkeep {SLUG}: needs you: {LIMIT}", self.said)

    def test_the_20th_start_is_allowed_and_the_reviews_launches_are_counted_apart(self):
        self.in_checks()
        upkeep.save(SLUG, {**upkeep.load(SLUG), "ci_launches": 19, "launches": 20})
        self.verdict, self.failed = "failed", ["test"]
        state = self.tick()
        self.assertEqual((state["phase"], state["ci_launches"], state["launches"]), ("fixing-ci", 20, 20))

    def test_a_fix_that_changed_nothing_reruns_the_failed_jobs_without_counting_a_launch(self):
        self.in_fixing()
        self.agent_ends(None, summary="The failure is a flaky network call.")
        state = self.tick()
        self.assertEqual(self.calls("run", "rerun"), [("run", "rerun", "77", "--failed")])
        self.assertEqual((state["phase"], state["ci_launches"], len(self.starts)), ("checks", 1, 1))
        self.assertEqual(self.remote_branches(), ["main", state["branch"]])
        state = self.tick()  # a real failure goes back to the agent, and that start counts
        self.assertEqual((state["phase"], state["ci_launches"], len(self.starts)), ("fixing-ci", 2, 2))

    def test_a_crashed_ci_agent_needs_you_in_one_sentence_and_pushes_nothing(self):
        state = self.in_fixing()
        before = self.git(self.remote, "rev-parse", state["branch"])
        self.agent_ends("fixed = 1\n", code=1, log="working\nError: usage limit reached\n")
        state = self.tick()
        self.assertEqual((state["phase"], state["reason"]), ("needs-you", "the CI agent stopped with an error"))
        self.assertEqual((self.git(self.remote, "rev-parse", state["branch"]), self.calls("pr", "merge")), (before, []))
        self.assertTrue(os.path.isdir(upkeep.clone_path(SLUG)))

    def test_a_ci_agent_still_running_changes_nothing_and_its_exit_is_what_steps_the_loop(self):
        self.in_fixing()
        held = upkeep.load(SLUG)
        self.assertEqual(self.tick(), held)
        self.assertEqual(len(self.starts), 1)

    def test_the_ci_agent_holds_the_one_agent_slot_while_it_runs(self):
        self.in_fixing()
        config.set_upkeep_enabled("me/beta", True)
        self.said = []
        self.tend(T0 + datetime.timedelta(hours=5))
        self.assertIsNone(upkeep.load("me/beta"))
        self.assertIn("upkeep: waiting for the agent", self.said)

    def test_the_ci_prompt_is_the_unattended_rules_with_no_round_vocabulary(self):
        told = (ROOT / "prompts" / "upkeep-ci.md").read_text()
        self.assertNotRegex(told, r"(?i)\brounds?\b")
        for rule in ("nobody", "$omaintain_summary", "$tmpdir", "no commit", "no behavior change", "checks"):
            self.assertIn(rule, told.lower())


class Off(Ci):
    def test_switched_off_while_waiting_for_checks_ends_the_loop_leaves_the_pr_and_releases_the_clone(self):
        self.in_checks()
        config.set_upkeep_enabled(SLUG, False)
        self.verdict = "passed"
        state = self.tick()
        self.assertEqual(state["phase"], "nothing")
        self.assertIn("switched off", state["reason"])
        self.assertEqual((self.calls("pr", "merge"), self.calls("pr", "close"), self.judged), ([], [], []))
        self.assertEqual(state["pr"]["number"], 12)
        self.assertFalse(os.path.lexists(upkeep.clone_path(SLUG)))

    def test_the_timer_ends_the_loop_of_a_repo_switched_off_too(self):
        self.in_checks()
        config.set_upkeep_enabled(SLUG, False)
        self.said = []
        self.tend(T0 + datetime.timedelta(hours=2))
        self.assertIn(f"upkeep {SLUG}: upkeep was switched off", self.said)  # and with it over, the sweep removed its files
        self.assertEqual(self.calls("pr", "merge"), [])
        self.assertEqual(os.listdir(upkeep.named(SLUG, "")), ["state.json"])  # but the state of its open PR

    def test_switched_off_while_the_ci_agent_runs_leaves_it_running_and_its_exit_ends_the_loop_without_a_push(self):
        state = self.in_fixing()
        before = self.git(self.remote, "rev-parse", state["branch"])
        config.set_upkeep_enabled(SLUG, False)
        self.assertEqual(self.tick()["phase"], "fixing-ci")  # not killed
        self.agent_ends("fixed = 1\n")
        state = self.tick()
        self.assertEqual((state["phase"], self.git(self.remote, "rev-parse", state["branch"])), ("nothing", before))
        self.assertFalse(os.path.lexists(upkeep.clone_path(SLUG)))

    def test_merge_switched_off_while_waiting_stops_the_loop_instead_of_merging(self):
        self.in_checks()
        config.set_upkeep_merge(SLUG, False)
        self.verdict = "passed"
        state = self.tick()
        self.assertEqual((state["phase"], self.calls("pr", "merge")), ("nothing", []))
        self.assertIn("merge", state["reason"])


class Sweep(Remote):
    OLD = 8 * 24 * 3600

    def put(self, name, text="x", age=0):
        path = Path(upkeep.upkeep_dir()) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if text is None:
            path.mkdir()
        else:
            path.write_text(text)
        stamp = time.time() - age
        os.utime(path, (stamp, stamp))
        return path

    def make(self, phase="merged", at=T0, clone=True, key="me.app"):
        self.put(f"{key}/state.json", json.dumps({"phase": phase, "at": at.isoformat(), "pr": {"number": 12}, "reason": ""}))
        self.put(f"{key}/lock", "")
        self.put(f"{key}/summary.md", "s")
        self.put(f"{key}/gitconfig", "c")
        self.put(f"{key}/implement-20261203-030400.log", "log")
        self.put(f"{key}/implement-20261203-030400.done", "0\n")
        self.put(f"{key}/verdict-20261203-031000.md", "VERDICT: clean")
        self.put(f"{key}/tmp/prompt.md", "p")
        if clone:
            self.put(f"{key}/clone/.git/HEAD", "ref")

    def names(self):
        """What the upkeep folder holds: its own names, and each folder's."""
        root = Path(upkeep.upkeep_dir())
        return sorted(str(path.relative_to(root)) for path in [*root.glob("*"), *root.glob("*/*")] if not path.is_dir() or path.parent != root)

    def test_everything_of_a_repo_switched_off_with_no_active_loop_goes(self):
        self.make()
        config.set_upkeep_enabled(SLUG, False)
        upkeep.sweep(T0)
        self.assertEqual(os.listdir(upkeep.upkeep_dir()), [])  # its folder too

    def test_the_files_of_a_repo_switched_on_stay_while_they_are_young(self):
        self.make()
        before = self.names()
        upkeep.sweep(T0)
        self.assertEqual(self.names(), before)

    def test_an_active_loop_of_a_repo_switched_off_is_not_swept(self):
        for phase in ("checks", "fixing-ci", "implementing"):
            self.make(phase=phase)
            config.set_upkeep_enabled(SLUG, False)
            before = self.names()
            upkeep.sweep(T0)
            self.assertEqual(self.names(), before, phase)

    def test_a_needs_you_clone_older_than_7_days_goes_and_its_logs_and_state_stay(self):
        self.make(phase="needs-you", at=T0 - datetime.timedelta(days=8))
        upkeep.sweep(T0)
        names = self.names()
        self.assertNotIn("me.app/clone", names)
        self.assertNotIn("me.app/tmp", names)
        self.assertIn("me.app/state.json", names)
        self.assertIn("me.app/implement-20261203-030400.log", names)

    def test_a_needs_you_clone_younger_than_7_days_stays(self):
        self.make(phase="needs-you", at=T0 - datetime.timedelta(days=6))
        upkeep.sweep(T0)
        self.assertIn("me.app/clone", self.names())

    def test_logs_verdicts_and_done_files_past_kept_go_and_younger_ones_stay(self):
        self.make()
        for name in ("me.app/implement-20261203-030400.log", "me.app/implement-20261203-030400.done", "me.app/verdict-20261203-031000.md"):
            os.utime(Path(upkeep.upkeep_dir()) / name, (time.time() - agents.KEPT - 60,) * 2)
        self.put("me.app/review-20261203-040000.log", "recent", age=3600)
        upkeep.sweep(T0)
        names = self.names()
        self.assertNotIn("me.app/implement-20261203-030400.log", names)
        self.assertNotIn("me.app/implement-20261203-030400.done", names)
        self.assertNotIn("me.app/verdict-20261203-031000.md", names)
        self.assertIn("me.app/review-20261203-040000.log", names)
        self.assertIn("me.app/state.json", names)

    def test_a_repo_whose_name_has_hyphens_is_matched_by_its_files(self):
        config.set_upkeep_enabled("me/my-app", True)
        config.set_upkeep_enabled(SLUG, False)
        self.make(key="me.my-app", phase="needs-you", at=T0 - datetime.timedelta(days=8))
        self.make(key="me.app")
        upkeep.sweep(T0)  # me/app is off: all its files go; me/my-app is on: only its old clone
        names = self.names()
        self.assertFalse([name for name in names if name.startswith("me.app/")], names)
        self.assertIn("me.my-app/state.json", names)
        self.assertNotIn("me.my-app/clone", names)

    def test_two_repos_whose_owner_and_name_join_alike_keep_apart(self):
        mine, theirs = "my-org/app", "my/org-app"  # both were my-org-app
        self.assertEqual(len({path(slug) for slug in (mine, theirs) for path in (upkeep.clone_path, upkeep.tmp_dir, upkeep.trusted_config)}), 6)
        upkeep.save(mine, {"phase": "draft", "pr": {"number": 7}})
        self.assertIsNone(upkeep.load(theirs))
        config.set_upkeep_enabled(mine, True)
        config.set_upkeep_enabled(SLUG, False)
        self.make(key="my.org-app")  # the files of a repo switched off
        upkeep.sweep(T0)
        self.assertEqual(self.names(), ["my-org.app/lock", "my-org.app/state.json"])  # and the lock the sweep took

    def test_a_repo_named_like_another_repos_file_keeps_both_its_clone_and_the_others_state(self):
        other = "me/app.json"  # its clone was me.app.json, the state of me/app
        upkeep.save(SLUG, {"phase": "draft", "pr": {"number": 7}})
        upkeep.clone(other, "upkeep/x")
        self.assertEqual(upkeep.load(SLUG), {"phase": "draft", "pr": {"number": 7}})
        self.assertTrue(os.path.isdir(os.path.join(upkeep.clone_path(other), ".git")))

    def test_an_unknown_file_in_the_folder_is_left_alone(self):
        self.put("notes.txt")
        config.set_upkeep_enabled(SLUG, False)
        upkeep.sweep(T0)
        self.assertEqual(self.names(), ["notes.txt"])

    def test_the_timer_stays_while_the_sweep_has_files_of_a_repo_switched_off_to_remove(self):
        self.make()
        config.set_upkeep_enabled(SLUG, False)
        self.assertEqual(config.upkeep_slugs(), [])
        self.assertTrue(schedule.wanted())
        upkeep.sweep(T0)
        self.assertFalse(schedule.wanted())

    def test_the_timer_does_not_stay_for_the_files_of_a_repo_that_is_on_alone(self):
        config.set_upkeep_enabled(SLUG, True)
        self.make()
        self.assertEqual(schedule.wanted(), [SLUG])


if __name__ == "__main__":
    unittest.main()

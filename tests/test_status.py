"""`status --json`: per switched-on fork, how far behind upstream it is, its sync PR and checks, the last run and
what needs the user."""

# pyright: basic

import datetime
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.dont_write_bytecode = True
from engine import agents, config, review, seen, status
from support import ROOT, load_entry
from support import listed as repo_entry
from test_sync import SyncCase


class StatusCase(SyncCase):
    def open_sync_pr(self):
        """The sync PR with upstream's first news in it; returns its head."""
        self.commit_to(self.upstream, "a.txt", "1")
        self.assertEqual(self.run_forks(), [])
        return self.tip("sync/upstream")

    def answer(self):
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(load_entry().main(["status", "--json"]), 0)
        return json.loads(out.getvalue())

    def fork(self, slug="me/app"):
        return next(f for f in self.answer()["forks"] if f["slug"] == slug)

    def write_report(self, **fork):
        entry = {"at": "2026-01-05T09:00:00+00:00", "lines": [], "warnings": [], **fork}
        self.report_path().parent.mkdir(parents=True, exist_ok=True)
        self.report_path().write_text(json.dumps({"version": 1, "forks": {"me/app": entry}}))


class Notes(unittest.TestCase):
    def test_processes_noting_at_once_lose_none_of_each_others_notes(self):
        with tempfile.TemporaryDirectory() as state:
            code = (
                "import sys, datetime; sys.path.insert(0, sys.argv[1]); from engine import seen\n"
                "for i in range(40): seen.note(f'me/{sys.argv[2]}-{i}', 'abc', datetime.datetime.now(datetime.timezone.utc))"
            )
            env = {**os.environ, "XDG_STATE_HOME": state}
            procs = [subprocess.Popen([sys.executable, "-I", "-c", code, str(ROOT), str(n)], env=env) for n in range(6)]
            self.assertEqual([p.wait() for p in procs], [0] * 6)
            notes = json.loads((Path(state) / "omaintain/sync-branches.json").read_text())
            self.assertEqual(len(notes), 6 * 40)


class Behind(StatusCase):
    def test_it_is_what_the_compare_of_the_forks_branch_with_upstreams_says(self):
        self.gh.behind = 12
        self.assertEqual(self.fork()["behind"], 12)
        compares = [c for c in self.gh.calls if c[0] == "api" and "/compare/" in c[1]]
        self.assertEqual(compares[0][1], "repos/me/app/compare/main...up:main")

    def test_it_is_null_when_the_compare_fails(self):
        self.gh.behind = None
        self.assertIsNone(self.fork()["behind"])

    def compares(self):
        return len([c for c in self.gh.calls if c[0] == "api" and "/compare/" in c[1] and ".ahead_by" in c])

    def test_a_count_holds_until_the_fork_or_upstream_moves(self):
        self.gh.behind = 12
        self.assertEqual((self.fork()["behind"], self.compares()), (12, 1))
        self.gh.behind = 99  # what a compare would say now; the tips didn't move, so none is made
        self.assertEqual((self.fork()["behind"], self.compares()), (12, 1))
        self.commit_to(self.upstream, "a.txt", "1")
        self.gh.behind = 13
        self.assertEqual((self.fork()["behind"], self.compares()), (13, 2))
        self.commit_to(self.origin, "b.txt", "2")
        self.gh.behind = 0
        self.assertEqual((self.fork()["behind"], self.compares()), (0, 3))

    def test_a_failed_count_is_made_again(self):
        self.gh.behind = None
        self.assertIsNone(self.fork()["behind"])
        self.gh.behind = 4
        self.assertEqual((self.fork()["behind"], self.compares()), (4, 2))

    def test_without_the_tips_every_fork_is_compared_and_none_kept(self):
        self.heads_down = True
        self.gh.behind = 5
        self.assertEqual(self.fork()["behind"], 5)
        self.gh.behind = 6
        self.assertEqual((self.fork()["behind"], self.compares()), (6, 2))
        self.assertIn(("api", "repos/up/app", "--jq", ".default_branch"), self.gh.calls)

    def test_one_read_gets_the_tips_of_every_fork_and_one_github_cant_resolve_is_read_on_its_own(self):
        self.listing.append(repo_entry("me/off", "up/off"))
        self.answer()
        self.assertEqual(len([c for c in self.account_calls if c[:2] == ("api", "graphql")]), 1)
        self.assertNotIn(("api", "repos/up/app", "--jq", ".default_branch"), self.gh.calls)
        self.assertIn(("api", "repos/up/off", "--jq", ".default_branch"), self.gh.calls)
        self.answer()
        self.assertEqual(len([c for c in self.gh.calls if "repos/me/app/compare/" in c[1]]), 1)

    def test_a_switched_off_fork_says_only_how_far_behind_it_is(self):
        config.set_enabled("me/off", True)
        config.set_enabled("me/off", False)
        self.listing.append(repo_entry("me/off", "up/off"))
        self.gh.behind = 3
        off = self.fork("me/off")
        self.assertEqual((off["enabled"], off["behind"], "pr" in off), (False, 3, False))
        asked = [c[1] for c in self.gh.calls if "me/off" in " ".join(c)]
        self.assertEqual(asked, ["repos/me/off/compare/main...up:main"])


class PullRequest(StatusCase):
    def test_no_open_sync_pr_is_null(self):
        self.assertIsNone(self.fork()["pr"])

    def test_checks_that_passed(self):
        head = self.open_sync_pr()
        self.gh.runs[head] = ["completed success CI", "completed skipped Docs"]
        self.assertEqual(
            self.fork()["pr"],
            {"number": 1, "url": "https://github.com/me/app/pull/1", "draft": False, "head": head, "checks": "passed", "failed": []},
        )  # the head, so the panel can tell the PR's local check from a later one on the default branch

    def test_checks_that_failed_name_the_failed_ones(self):
        head = self.open_sync_pr()
        self.gh.runs[head] = ["completed success CI", "completed failure lint", "completed cancelled test"]
        pr = self.fork()["pr"]
        self.assertEqual((pr["checks"], pr["failed"]), ("failed", ["lint", "test"]))

    def test_checks_still_running_are_pending(self):
        head = self.open_sync_pr()
        self.gh.runs[head] = ["completed success CI", "in_progress null Slow"]
        self.assertEqual(self.fork()["pr"]["checks"], "pending")

    def test_a_commit_without_check_runs_has_none_once_it_is_old_enough_to_have_had_some(self):
        head = self.open_sync_pr()
        self.gh.runs[head] = []
        self.clock += datetime.timedelta(hours=1)
        self.assertEqual(self.fork()["pr"]["checks"], "none")

    def test_a_required_check_that_has_not_started_on_a_new_push_is_pending(self):
        head = self.open_sync_pr()
        self.gh.required = ["CI"]
        self.gh.runs[head] = []
        self.assertEqual(self.fork()["pr"]["checks"], "pending")

    def test_a_head_this_machine_never_saw_gets_its_grace_period_from_the_first_status_read(self):
        head = self.open_sync_pr()
        (self.base / "state/omaintain/sync-branches.json").unlink()
        self.gh.required = ["CI"]
        self.gh.runs[head] = []
        self.assertEqual(self.fork()["pr"]["checks"], "pending")
        self.clock += datetime.timedelta(hours=1)
        self.assertEqual(self.fork()["pr"]["checks"], "missing")

    def test_a_new_head_on_a_fork_that_already_has_a_note_gets_its_grace_period_from_the_first_read(self):
        head = self.open_sync_pr()
        notes = self.base / "state/omaintain/sync-branches.json"
        notes.write_text(json.dumps({"me/app": {"sha": "an-older-head", "at": self.clock.isoformat()}}))
        before = notes.read_text()
        self.gh.required = ["CI"]
        self.gh.runs[head] = []
        self.assertEqual(self.fork()["pr"]["checks"], "pending")
        self.clock += datetime.timedelta(hours=1)
        self.assertEqual(self.fork()["pr"]["checks"], "missing")
        self.assertEqual(notes.read_text(), before)  # the run's note is the run's alone

    def test_a_check_running_on_the_first_read_does_not_hide_when_the_head_was_first_seen(self):
        head = self.open_sync_pr()
        (self.base / "state/omaintain/sync-branches.json").unlink()
        self.gh.required = ["CI", "lint"]
        self.gh.runs[head] = ["in_progress null CI"]
        self.assertEqual(self.fork()["pr"]["checks"], "pending")
        self.clock += datetime.timedelta(hours=1)
        self.gh.runs[head] = ["completed success CI"]  # lint never started
        self.assertEqual(self.fork()["pr"]["checks"], "missing")

    def test_a_head_a_run_noted_since_keeps_the_runs_time_over_the_reads(self):
        head = self.open_sync_pr()
        self.gh.required = ["CI"]
        self.gh.runs[head] = []
        (self.base / "state/omaintain/sync-branches.json").unlink()
        self.assertEqual(self.fork()["pr"]["checks"], "pending")  # the read saw it first, now
        pushed = self.clock - datetime.timedelta(days=2)
        seen.note("me/app", head, pushed)  # a run noted it as pushed two days ago
        self.assertEqual(self.fork()["pr"]["checks"], "missing")

    def test_a_pr_whose_checks_cannot_be_read_stays_with_its_checks_unknown_and_needs_nothing(self):
        head = self.open_sync_pr()
        self.gh.checks_down = True
        answer = self.answer()
        pr = next(f for f in answer["forks"] if f["slug"] == "me/app")["pr"]
        self.assertEqual(
            pr, {"number": 1, "url": "https://github.com/me/app/pull/1", "draft": False, "head": head, "checks": "unknown", "failed": []}
        )
        self.assertEqual(answer["needsYouTotal"], 0)

    def test_only_the_required_checks_count_when_the_branch_requires_some(self):
        head = self.open_sync_pr()
        self.gh.required = ["CI"]
        self.gh.runs[head] = ["completed success CI", "completed failure Slow"]
        self.assertEqual(self.fork()["pr"]["checks"], "passed")

    def test_a_draft_says_so(self):
        self.open_sync_pr()
        self.gh.prs[0]["draft"] = True
        self.assertTrue(self.fork()["pr"]["draft"])

    def test_asking_github_does_not_note_when_the_branch_was_pushed(self):
        self.open_sync_pr()
        notes = self.base / "state/omaintain/sync-branches.json"
        before = notes.read_text()
        self.clock = self.clock.replace(year=2030)
        self.fork()
        self.assertEqual(notes.read_text(), before)


class NeedsYou(StatusCase):
    def test_failed_checks_of_the_sync_pr(self):
        head = self.open_sync_pr()
        self.gh.runs[head] = ["completed failure lint"]
        answer = self.answer()
        self.assertEqual(
            self.fork()["needsYou"], [{"kind": "checks-failed", "text": "sync PR #1 checks failed: lint"}]
        )
        self.assertEqual(answer["needsYouTotal"], 1)

    def test_checks_that_never_ran_need_the_user_apart_from_a_fork_without_workflows(self):
        head = self.open_sync_pr()
        self.gh.runs[head] = []
        self.clock += datetime.timedelta(hours=1)
        self.assertEqual((self.fork()["pr"]["checks"], self.fork()["needsYou"]), ("none", []))  # no workflows
        self.gh.workflows = 2  # Actions is off on the fork
        self.write_report(warnings=["sync PR #1: no checks ran, though it has workflows: enable Actions"])
        self.assertEqual(self.fork()["pr"]["checks"], "missing")
        self.assertEqual(
            self.fork()["needsYou"],
            [{"kind": "checks-missing", "text": "sync PR #1: its checks didn't run: enable Actions on the fork, "
              "or turn on local checks with `omaintain set me/app check-command '<command>'` "
             "and `omaintain set me/app local-checks on`"}],
        )

    def test_the_agents_failure_and_a_missing_agent_are_kinds_of_their_own(self):
        stuck = "upstream sync conflicts in README: the agent didn't resolve them (PR #1)"
        none = "upstream sync conflicts in README: no agent is installed to resolve them"
        self.write_report(warnings=[stuck, none, "reading the workflows failed"])
        self.assertEqual(
            self.fork()["needsYou"],
            [
                {"kind": "agent-stuck", "text": stuck},
                {"kind": "no-agent", "text": none},
                {"kind": "warning", "text": "reading the workflows failed"},
            ],
        )

    def test_the_runs_warning_of_failed_checks_is_not_said_twice_nor_after_they_pass(self):
        head = self.open_sync_pr()
        self.write_report(warnings=["sync PR #1 checks failed: lint"])
        self.gh.runs[head] = ["completed failure lint"]
        self.assertEqual([n["kind"] for n in self.fork()["needsYou"]], ["checks-failed"])
        self.gh.runs[head] = ["completed success lint"]
        self.assertEqual(self.fork()["needsYou"], [])

    def test_nothing_needs_the_user_by_default_and_the_total_sums_over_forks(self):
        self.assertEqual((self.fork()["needsYou"], self.answer()["needsYouTotal"]), ([], 0))
        self.write_report(warnings=["a", "b"])
        self.assertEqual(self.answer()["needsYouTotal"], 2)


class Agent(StatusCase):
    """The agent of a claimed conflict: null without one, else since when, its log and whether it still has time."""

    def agent(self, **fields):
        since = (self.clock - datetime.timedelta(hours=fields.pop("hours", 1))).isoformat()
        return {"pr": 1, "head": "abc", "since": since, "log": fields.pop("log", ""), "claim": True, **fields}

    def test_no_agent_is_null(self):
        self.write_report()
        self.assertIsNone(self.fork()["agent"])
        self.write_report(agent=None)
        self.assertIsNone(self.fork()["agent"])

    def test_an_agent_within_its_time_is_working(self):
        self.write_report(agent=self.agent(hours=1, log="/state/agents/me-app.log"))
        self.assertEqual(
            self.fork()["agent"],
            {"since": (self.clock - datetime.timedelta(hours=1)).isoformat(), "log": "/state/agents/me-app.log", "working": True},
        )

    def test_an_agent_past_its_time_is_not(self):
        self.write_report(agent=self.agent(hours=7))
        self.assertFalse(self.fork()["agent"]["working"])

    def test_an_agent_that_pushed_its_merge_is_gone_from_the_row(self):
        self.write_report(agent=self.agent(claim=False))
        self.assertIsNone(self.fork()["agent"])

    def test_a_report_with_a_broken_agent_says_none(self):
        self.write_report(agent="x")
        self.assertIsNone(self.fork()["agent"])
        self.write_report(agent={"claim": True, "since": 5})
        self.assertIsNone(self.fork()["agent"])


class Review(StatusCase):
    """The review loop of a claimed conflict: null without one, else where it is, and kind review when it needs you."""

    def loop(self, **fields):
        state = {**review.begin("c" * 40, {"base": "main", "theirs": "main", "sha": "u" * 40, "files": [], "pr": 1}), **fields}
        review.save("me/app", state)

    def test_every_fork_has_a_review_field(self):
        self.write_report()
        self.assertTrue(all("review" in fork for fork in self.answer()["forks"]))
        self.assertIsNone(self.fork()["review"])

    def test_a_loop_under_way_is_shown_with_its_round(self):
        self.write_report()
        self.loop(phase="reviewing", round=2, run={"role": "reviewer", "started": 0, "log": "/state/agents/me-app.reviewer-2.log"})
        self.assertEqual(
            self.fork()["review"],
            {"phase": "reviewing", "round": 2, "reason": "", "findings": "", "log": "/state/agents/me-app.reviewer-2.log"},
        )
        self.assertEqual(self.fork()["needsYou"], [])

    def test_a_finished_resolver_is_not_working_even_with_time_left(self):
        claim = "c" * 40
        self.write_report(agent={"head": claim, "claim": True, "since": self.clock.isoformat()})
        done = self.base / "resolver-1.done"
        done.write_text("0\n")
        for phase in ("resolving", "needs-you"):
            with self.subTest(phase=phase):
                self.loop(phase=phase, round=1, reason="no-push", run={"role": "resolver", "done": str(done)})
                self.assertFalse(self.fork()["agent"]["working"])

    def test_a_loop_from_before_that_ran_out_of_rounds_still_says_why(self):
        self.write_report()
        self.loop(phase="needs-you", round=3, rounds=3, reason="cap")
        self.assertEqual(self.fork()["review"]["reason"], "the reviewer still had findings")

    def test_a_loop_that_needs_you_says_why_once(self):
        self.write_report(warnings=["the review of the agent's merge needs you: the reviewer gave no verdict"])
        self.loop(phase="needs-you", round=3, reason="no-verdict", findings="1. src/app.ts lost the banner")
        fork = self.fork()
        self.assertEqual(fork["review"]["reason"], "the reviewer gave no verdict")
        self.assertEqual(fork["review"]["findings"], "1. src/app.ts lost the banner")
        self.assertEqual(
            fork["needsYou"],
            [{"kind": "review", "text": "the review of the agent's merge needs you: the reviewer gave no verdict"}],
        )

    def test_status_says_the_review_settings(self):
        self.write_report()
        config.set_review(choice={"preset": "pi"})
        self.assertEqual(self.answer()["review"], {"enabled": True, "agent": {"preset": "pi"}, "instructions": "shipped", "model": None, "effort": None})


class Installed(StatusCase):
    def test_agents_json_lists_the_installed_presets(self):
        out = io.StringIO()
        found = [{"id": "claude", "name": "Claude Code", "path": "/x/claude"}]
        with mock.patch.object(agents, "installed", lambda: found), redirect_stdout(out):
            self.assertEqual(load_entry().main(["agents", "--json"]), 0)
        self.assertEqual(json.loads(out.getvalue()), found)


class LastRun(StatusCase):
    def test_it_is_the_reports_entry_for_the_fork_or_null(self):
        self.assertIsNone(self.fork()["lastRun"])
        self.write_report(lines=["nothing to sync"])
        self.assertEqual(
            self.fork()["lastRun"],
            {"at": "2026-01-05T09:00:00+00:00", "lines": ["nothing to sync"], "warnings": []},
        )

    def test_a_report_of_another_version_or_a_corrupt_one_is_ignored(self):
        self.report_path().parent.mkdir(parents=True)
        for text in ('{"version": 2, "forks": {"me/app": {"warnings": ["x"]}}}', "{no"):
            self.report_path().write_text(text)
            self.assertEqual((self.fork()["lastRun"], self.fork()["needsYou"]), (None, []))


class Pure(unittest.TestCase):
    def test_needs_you_from_a_pr_and_a_last_run(self):
        pr = {"number": 4, "checks": "failed", "failed": ["lint"]}
        last = {"warnings": ["x"]}
        self.assertEqual([n["kind"] for n in status.needs_you(pr, last)], ["checks-failed", "warning"])


if __name__ == "__main__":
    unittest.main()

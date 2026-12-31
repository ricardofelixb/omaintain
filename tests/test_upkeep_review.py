"""The review of an upkeep change before its PR opens: the pure step through each path, then the loop end to end on a temp
git repo as the remote, the same harness as test_upkeep_run, with the agent, the reviewer and gh stubbed."""

# pyright: basic

import datetime
import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.dont_write_bytecode = True
from engine import agents, config, review, upkeep
from support import ROOT
from test_upkeep_run import SAYS, SLUG, T0, Remote, implementing, seen

LATER = T0 + datetime.timedelta(minutes=30)
FINDING = "1. engine/a.py: the helper's default changed from 3 to 4; restore it."
MORE = "1. engine/new.py: the file grows the code; fold it into engine/a.py."
LIMIT = "still going after 20 rounds"
HEAD = "c" * 40


def reviewing(**more):
    return implementing(**{"phase": "reviewing", "launches": 2, "verdict": "/x.verdict.md", "reviewed": HEAD, **more})


def verdict(text, head=None):
    return seen(verdict=text, head=head or HEAD)


class Line(unittest.TestCase):
    def test_the_line_names_the_reviewer_as_it_launched_even_if_its_preset_is_gone_by_publication(self):
        state = implementing(launches=3, reviewer={"name": "Codex", "model": "m", "effort": ""}, review_choice={"preset": "codex"})
        with mock.patch.object(agents, "installed", return_value=[]):
            self.assertEqual(upkeep.review_line_of(state), "Reviewed by Codex m, in 3 rounds: clean.\n\n")

    def test_a_run_saved_before_the_reviewer_was_kept_resolves_its_pinned_choice_and_a_run_without_review_has_no_line(self):
        self.assertEqual(upkeep.review_line_of(implementing(launches=2, review_choice={"custom": "sh {prompt}"})),
                         "Reviewed by the custom command, in 2 rounds: clean.\n\n")  # fmt: skip
        self.assertEqual(upkeep.review_line_of(implementing()), "")


class Step(unittest.TestCase):
    def test_a_change_goes_to_review(self):
        state, actions = upkeep.step(implementing(launches=1), seen(), LATER)
        self.assertEqual((state["phase"], actions, state["pr"]), ("reviewing", [{"do": "review"}], None))

    def test_a_clean_verdict_publishes_and_clears_the_findings(self):
        state, actions = upkeep.step(reviewing(findings=FINDING), verdict("VERDICT: clean\n"), LATER)
        self.assertEqual((state["phase"], actions, state["findings"]), ("draft", [{"do": "publish", "draft": True}], ""))

    def test_findings_start_the_agent_again_with_this_verdicts_findings_in_place_of_earlier_ones(self):
        state, actions = upkeep.step(reviewing(findings=MORE), verdict(f"VERDICT: findings\n{FINDING}\n"), LATER)
        self.assertEqual((state["phase"], actions, state["findings"]), ("fixing", [{"do": "fix"}], FINDING))

    def test_findings_again_on_the_head_that_had_them_need_you_at_once_and_on_a_new_head_go_on(self):
        held = reviewing(launches=4, findings=FINDING, findings_on=HEAD)  # the fixer left the head as it was
        state, actions = upkeep.step(held, verdict(f"VERDICT: findings\n{FINDING}\n2. engine/b.py: x\n"), LATER)
        self.assertEqual((state["phase"], actions, state["reason"]), ("needs-you", [], "the agent and the reviewer disagree on 2 findings"))
        self.assertEqual(state["findings"], f"{FINDING}\n2. engine/b.py: x")
        state, actions = upkeep.step(reviewing(launches=4, findings_on="d" * 40), verdict(f"VERDICT: findings\n{FINDING}"), LATER)
        self.assertEqual((state["phase"], actions, state["findings_on"]), ("fixing", [{"do": "fix"}], HEAD))
        state, actions = upkeep.step(held, verdict("VERDICT: clean"), LATER)  # the summary settled it
        self.assertEqual(state["phase"], "draft")

    def test_the_findings_are_capped(self):
        state, _ = upkeep.step(reviewing(), verdict("VERDICT: findings\n" + "x" * 20000), LATER)
        self.assertEqual(len(state["findings"]), review.FINDINGS_MAX)

    def test_a_fixer_that_exits_cleanly_goes_back_to_review_whether_or_not_it_changed_anything(self):
        for changed in (True, False):
            state, actions = upkeep.step(implementing(phase="fixing", launches=3), seen(changed=changed), LATER)
            self.assertEqual((state["phase"], actions), ("reviewing", [{"do": "review"}]), changed)

    def test_a_clean_verdict_for_a_head_the_reviewer_moved_is_reviewed_again_not_published(self):
        state, actions = upkeep.step(reviewing(launches=5), verdict("VERDICT: clean", head="d" * 40), LATER)
        self.assertEqual((state["phase"], actions), ("reviewing", [{"do": "review"}]))
        state, actions = upkeep.step(reviewing(launches=20, findings=FINDING), verdict("VERDICT: clean", head="d" * 40), LATER)
        self.assertEqual((state["phase"], actions, state["reason"]), ("needs-you", [], LIMIT))  # counted like any start

    def test_a_reviewer_that_exits_0_without_a_verdict_line_runs_again(self):
        for text in (None, "", "I looked at it and it is fine.\n"):
            state, actions = upkeep.step(reviewing(findings=FINDING), verdict(text), LATER)
            self.assertEqual((state["phase"], actions, state["findings"]), ("reviewing", [{"do": "review"}], FINDING), text)

    def test_a_crashed_reviewer_needs_you_in_one_sentence(self):
        state, actions = upkeep.step(reviewing(), seen(code=1, log="thinking\nusage limit reached\n", verdict="VERDICT: clean"), LATER)
        self.assertEqual((state["phase"], actions, state["reason"]), ("needs-you", [], "the reviewer stopped with an error"))

    def test_a_failed_runs_reason_is_read_from_where_its_own_output_began(self):
        with tempfile.TemporaryDirectory() as folder:
            log = os.path.join(folder, "run.log")
            Path(log).write_text("===== implement · A · t =====\nthe implementer's words\n\n===== fix round 1 · A · t =====\n")
            begins = os.path.getsize(log)
            self.assertEqual(review.tail(log, begins=begins), "")  # it printed nothing: not the run before's words
            Path(log).write_text(Path(log).read_text() + "Compilation failed: missing token\n===== Build failed =====\n")
            self.assertEqual(review.tail(log, begins=begins), "Compilation failed: missing token\n===== Build failed =====\n")

    def test_a_crashed_fixer_needs_you_in_one_sentence(self):
        state, actions = upkeep.step(implementing(phase="fixing", launches=3), seen(code=2, log="auth refused\n"), LATER)
        self.assertEqual((state["phase"], actions, state["reason"]), ("needs-you", [], "the agent stopped with an error"))

    def test_a_git_error_after_the_reviewer_needs_you(self):
        state, actions = upkeep.step(reviewing(), seen(error="git status failed (exit 128): bad"), LATER)
        self.assertEqual((state["phase"], actions), ("needs-you", []))

    def test_the_reviewer_still_running_changes_nothing(self):
        held = reviewing()
        self.assertEqual(upkeep.step(held, seen(done=False, code=None), LATER), (held, []))

    def test_the_21st_start_is_refused_with_the_reason_and_the_latest_findings(self):
        state, actions = upkeep.step(reviewing(launches=20, findings=MORE), verdict(f"VERDICT: findings\n{FINDING}"), LATER)
        self.assertEqual((state["phase"], actions, state["reason"], state["findings"]), ("needs-you", [], LIMIT, FINDING))

    def test_the_20th_start_is_allowed(self):
        state, actions = upkeep.step(reviewing(launches=19), verdict(f"VERDICT: findings\n{FINDING}"), LATER)
        self.assertEqual((state["phase"], actions), ("fixing", [{"do": "fix"}]))

    def test_a_reviewer_run_again_for_want_of_a_verdict_counts_against_the_limit_too(self):
        state, actions = upkeep.step(reviewing(launches=20, findings=FINDING), verdict(None), LATER)
        self.assertEqual((state["phase"], actions, state["reason"], state["findings"]), ("needs-you", [], LIMIT, FINDING))

    def test_a_clean_verdict_on_the_last_launch_still_publishes(self):
        state, actions = upkeep.step(reviewing(launches=20), verdict("VERDICT: clean"), LATER)
        self.assertEqual((state["phase"], actions), ("draft", [{"do": "publish", "draft": True}]))

    def test_a_fixer_on_the_last_launch_cannot_start_a_reviewer_beyond_it(self):
        state, actions = upkeep.step(implementing(phase="fixing", launches=20), seen(), LATER)
        self.assertEqual((state["phase"], actions, state["reason"]), ("needs-you", [], LIMIT))

    def test_a_state_with_no_round_field_steps_on_and_a_new_run_has_none(self):
        held = reviewing()
        self.assertNotIn("round", held)
        state, _ = upkeep.step(held, verdict("VERDICT: findings\nx"), LATER)
        self.assertFalse({"round", "rounds"} & set(state))
        self.assertFalse({"round", "rounds"} & set(upkeep.begin(None, T0)))
        self.assertEqual(upkeep.MAX_LAUNCHES, 20)
        with tempfile.TemporaryDirectory() as temp, mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": temp}):
            self.assertFalse({"round", "rounds", "launches", "max_launches"} & set(config.upkeep()))


class Prompts(unittest.TestCase):
    def test_the_shipped_prompts_have_no_round_vocabulary_and_the_reviewer_never_edits_commits_or_pushes(self):
        for name in ("upkeep.md", "upkeep-review.md"):
            self.assertNotRegex((ROOT / "prompts" / name).read_text(), r"(?i)\brounds?\b", name)
        told = (ROOT / "prompts" / "upkeep-review.md").read_text().lower()
        for rule in ("git diff", "behavior", "comment-only", "no edit", "no push", "verdict: clean", "verdict: findings"):
            self.assertIn(rule, told)
        self.assertNotIn("gh pr", told)
        self.assertIn("not run:", told)  # a check it could not run is said, not a finding the fixer can't fix
        for name in ("upkeep.md", "upkeep-review.md", "upkeep-ci.md", "review.md", "fork-conflicts.md", "fork-ci.md"):
            self.assertIn("dependencies from its lockfile", (ROOT / "prompts" / name).read_text(), name)  # installing them is no reach outside

    def test_shared_simplifications_require_checking_external_callers_and_tests(self):
        for name, heading, rule in (
            ("upkeep.md", "How you change code", r"grep .*external callers.*test coverage.*skip"),
            ("upkeep-review.md", "What to check", r"flag .*shared symbol or helper.*untested external callers"),
        ):
            with self.subTest(prompt=name):
                section = (ROOT / "prompts" / name).read_text().split(f"## {heading}\n", 1)[1].split("\n## ", 1)[0]
                words = " ".join(section.lower().split())
                self.assertRegex(words, rule)
                self.assertIn("signature and behavior", words)
                self.assertRegex(words, r"untouched or (?:adds?|added) test coverage")

    def test_the_agent_prompt_holds_the_rule_for_review_findings(self):
        told = (ROOT / "prompts" / "upkeep.md").read_text().lower()
        self.assertIn("review findings", told)
        self.assertIn("why", told)

    def test_the_findings_section_replaces_an_earlier_one_and_keeps_the_first_prompt(self):
        first = upkeep.prompt("simplify", "engine")
        once = upkeep.with_findings(first, FINDING)
        twice = upkeep.with_findings(once, MORE)
        self.assertTrue(once.startswith(first.rstrip()))
        self.assertIn(FINDING, once)
        self.assertTrue(twice.startswith(first.rstrip()))
        self.assertIn(MORE, twice)
        self.assertNotIn(FINDING, twice)


class Loop(Remote):
    """The loop from the agent's exit to the PR, each agent and reviewer ending as its wrapper writes it."""

    def start(self):
        self.tend()
        self.starts.clear()

    def advance(self, at=LATER):
        return upkeep.advance(SLUG, self.say, clock=lambda: at)

    def agent_ends(self, text="y = 2\n", **kwargs):
        """The agent or the fixer ends: `text` is what it leaves in engine/a.py, None to leave nothing."""
        state = upkeep.load(SLUG)
        self.finish(edit=False, **kwargs)
        if text is not None:
            (Path(upkeep.clone_path(SLUG)) / "engine/a.py").write_text(text)
        return state

    def prompt(self, index=-1):
        text = self.starts[index][0][-1]
        return Path(text.split("__ofm_prompt_0=")[1].split("; ")[0].strip("'")).read_text()

    def to_findings(self, finding=FINDING, text="z = 3\n"):
        """From a running agent to a running fixer: the agent ends, the reviewer finds `finding`."""
        self.agent_ends(text)
        self.assertEqual(self.advance()["phase"], "reviewing")
        self.review_ends(f"VERDICT: findings\n{finding}\n")
        return self.advance()

    def test_a_clean_verdict_opens_the_pr_and_only_then(self):
        self.start()
        self.agent_ends()
        state = self.advance()
        self.assertEqual((state["phase"], state["launches"], self.gh_calls, self.remote_branches()), ("reviewing", 2, [], ["main"]))
        self.review_ends("VERDICT: clean\n")
        state = self.advance()
        self.assertEqual((state["phase"], state["pr"]["number"], state["launches"], state["findings"]), ("draft", 12, 2, ""))
        self.assertEqual(self.remote_branches(), ["main", state["branch"]])
        self.assertEqual(len(self.gh_calls), 1)
        self.assertFalse(os.path.exists(upkeep.tmp_dir(SLUG)))
        self.assertFalse(os.path.lexists(upkeep.clone_path(SLUG)))  # a draft ends the loop: its checkout is let go

    def test_the_reviewer_runs_in_the_clone_with_its_prompt_the_pass_the_summary_and_the_diff_to_read(self):
        self.start()
        self.agent_ends()
        state = self.advance()
        (argv, kwargs), = self.starts
        clone = upkeep.clone_path(SLUG)
        self.assertEqual(kwargs["cwd"], clone)
        told = self.prompt()
        self.assertTrue(told.startswith((ROOT / "prompts" / "upkeep-review.md").read_text().rstrip()))
        for part in (f"git diff {state['base']}..HEAD", upkeep.PASSES["simplify"].replace("{}", "."), SAYS, state["verdict"]):
            self.assertIn(part, told)
        self.assertRegex(state["verdict"], r"/upkeep/me\.app/verdict-\d{8}-\d{6}\.md\Z")
        self.assertRegex(state["log"], r"/upkeep/me\.app/run-\d{8}-\d{6}\.log\Z")
        self.assertEqual(state["run"]["log"], state["log"])
        # the change under review is committed: the diff has it and the tree is clean
        self.assertEqual(self.git(clone, "status", "--porcelain"), "")
        self.assertEqual(self.git(clone, "diff", "--name-only", f"{state['base']}..HEAD").split(), ["engine/a.py"])
        self.assertEqual(self.git(clone, "log", "-1", "--format=%s"), upkeep.title_of(SAYS, "."))

    def test_the_log_has_a_long_verdict_whole_and_the_state_its_capped_findings(self):
        self.start()
        self.agent_ends()
        self.advance()
        text = "x" * (review.FINDINGS_MAX * 4) + "\nVERDICT: findings\n1. " + "x" * review.FINDINGS_MAX + "\n2. engine/b.py: x"
        self.review_ends(text)
        state = self.advance()
        self.assertEqual((state["phase"], len(state["findings"])), ("fixing", review.FINDINGS_MAX))
        self.assertTrue(text in Path(state["log"]).read_text(), "the full verdict file should be logged")

    def test_a_blocker_past_the_read_limit_stops_and_is_logged_in_full(self):
        self.start()
        self.agent_ends()
        self.advance()
        text = "VERDICT: clean\n" + "x" * (review.FINDINGS_MAX * 4) + "\nBLOCKED: the checkout is incomplete"
        self.review_ends(text)
        state = self.advance()
        self.assertEqual((state["phase"], self.gh_calls), ("needs-you", []))
        self.assertTrue(text in Path(state["log"]).read_text(), "the full verdict file should be logged")

    def test_dependencies_the_agent_installed_are_not_committed_where_the_repo_ignores_nothing(self):
        self.start()
        state = self.agent_ends()
        installed = Path(upkeep.clone_path(SLUG)) / "node_modules" / "left-pad"
        installed.mkdir(parents=True)
        (installed / "index.js").write_text("module.exports = 1\n")
        state = self.advance()
        self.assertEqual(state["phase"], "reviewing")
        self.assertEqual(self.git(upkeep.clone_path(SLUG), "diff", "--name-only", f"{state['base']}..HEAD").split(), ["engine/a.py"])

    def test_findings_start_the_agent_again_in_the_same_clone_with_those_findings_and_then_the_reviewer_again(self):
        self.start()
        clone = upkeep.clone_path(SLUG)
        inode = os.stat(clone).st_ino
        state = self.to_findings()
        self.assertEqual((state["phase"], state["findings"], state["launches"]), ("fixing", FINDING, 3))
        (argv, kwargs), = self.starts[-1:]
        self.assertEqual((kwargs["cwd"], os.stat(clone).st_ino), (clone, inode))
        told = self.prompt()
        self.assertTrue(told.startswith(upkeep.prompt("simplify", ".").rstrip()))
        self.assertIn("Review findings", told)
        self.assertIn(FINDING, told)
        self.assertRegex(state["log"], r"/run-\d{8}-\d{6}\.log\Z")
        self.agent_ends("z = 4\n")
        state = self.advance()
        self.assertEqual((state["phase"], state["launches"], len(self.starts)), ("reviewing", 4, 3))
        self.assertEqual(self.git(clone, "status", "--porcelain"), "")
        self.assertEqual(self.git(clone, "rev-list", "--count", f"{state['base']}..HEAD"), "2")
        self.review_ends("VERDICT: clean\n")
        state = self.advance()
        self.assertEqual((state["phase"], state["pr"]["number"], len(self.gh_calls)), ("draft", 12, 1))
        self.assertEqual(self.git(self.remote, "show", f"{state['branch']}:engine/a.py"), "z = 4")

    def test_the_runs_one_log_holds_each_agent_in_order_with_what_the_engine_decided(self):
        self.start()
        self.to_findings()
        self.agent_ends("z = 4\n")
        self.advance()
        self.review_ends("VERDICT: clean\n")
        state = self.advance()
        text = Path(state["log"]).read_text()
        sections = re.findall(r"^===== (.+?) · .+ · \d{4}-\d\d-\d\d \d\d:\d\d:\d\d =====$", text, re.M)
        self.assertEqual(sections, ["implement", "review round 1", "fix round 1", "review round 2"])
        found = [text.index(part) for part in ("===== implement", "implementing: the agent exited with code 0", "===== review round 1", f"verdict file:\nVERDICT: findings\n{FINDING}", "===== fix round 1", "===== review round 2", "VERDICT: clean")]
        self.assertEqual(found, sorted(found))
        self.assertIn("[engine] ", text.splitlines()[-1])  # the PR it opened is the last thing said

    def test_a_reviewer_that_fails_silently_is_not_told_with_the_engines_lines_or_an_earlier_agents_output(self):
        self.start()
        self.agent_ends()
        state = self.advance()
        self.assertEqual(state["phase"], "reviewing")
        text = Path(state["log"]).read_text()
        self.assertTrue(text.index("under review") < text.index("===== review round 1"))  # said before the section begins
        self.assertEqual(text[state["run"]["from"]:], "")  # nothing of the engine's is in the reviewer's own output
        self.review_ends(None, code=2, log="")
        state = self.advance()
        self.assertEqual(state["phase"], "needs-you")
        self.assertNotIn("under review", state["reason"])
        self.assertNotIn("=====", state["reason"])

    def test_nothing_is_logged_as_started_while_the_agent_slot_is_taken(self):
        self.start()
        self.agent_ends()
        slot = mock.MagicMock()
        slot.__enter__.return_value = False
        with mock.patch.object(review, "agent_slot", return_value=slot):
            state = self.advance()
        self.assertEqual(state["phase"], "implementing")
        self.assertNotIn("under review", Path(state["log"]).read_text())
        with mock.patch.object(review, "agent_slot", return_value=slot):
            self.advance()
        self.assertEqual(Path(state["log"]).read_text().count("waiting for the agent"), 1)  # said once, with why
        self.assertEqual(self.advance()["phase"], "reviewing")  # the next tick has the slot

    def test_a_later_verdicts_findings_replace_the_earlier_ones_in_the_prompt_and_the_state(self):
        self.start()
        self.to_findings()
        self.agent_ends("z = 4\n")
        self.advance()
        self.review_ends(f"VERDICT: findings\n{MORE}\n")
        state = self.advance()
        self.assertEqual(state["findings"], MORE)
        told = self.prompt()
        self.assertIn(MORE, told)
        self.assertNotIn(FINDING, told)
        self.assertEqual(told.count("# Review findings"), 1)
        self.assertTrue(told.startswith(upkeep.prompt("simplify", ".").rstrip()))

    def test_a_fix_that_changes_nothing_is_reviewed_again_and_the_reviewer_sees_the_summary_saying_why(self):
        self.start()
        self.to_findings()
        self.agent_ends(None, summary="Finding 1 is wrong: the default was 4 before this change too.")
        before = self.git(upkeep.clone_path(SLUG), "rev-parse", "HEAD")
        state = self.advance()
        self.assertEqual((state["phase"], state["launches"]), ("reviewing", 4))
        self.assertEqual(self.git(upkeep.clone_path(SLUG), "rev-parse", "HEAD"), before)
        self.assertIn("Finding 1 is wrong", self.prompt())
        self.assertIn(FINDING, self.prompt())  # what it answers
        self.review_ends(f"VERDICT: findings\n{FINDING}\n")
        state = self.advance()  # findings again on the head the fix left as it was: no more rounds
        self.assertEqual((state["phase"], state["reason"], state["launches"]), ("needs-you", "the agent and the reviewer disagree on 1 finding", 4))
        self.assertEqual((state["findings"], len(self.starts), self.gh_calls, self.remote_branches()), (FINDING, 3, [], ["main"]))
        self.assertIn(FINDING, Path(state["log"]).read_text())
        self.assertTrue(os.path.isdir(upkeep.clone_path(SLUG)))
        self.assertEqual(self.advance(), state)  # nothing more happens

        retried = upkeep.manage_stop(SLUG, dismiss=False, say=self.say, clock=lambda: LATER)
        self.assertEqual((retried["phase"], retried["launches"], retried["reviewed"]), ("reviewing", 1, state["reviewed"]))
        self.assertEqual([retried[k] for k in ("branch", "folder", "serviced", "log")], [state[k] for k in ("branch", "folder", "serviced", "log")])
        self.review_ends(f"VERDICT: findings\n{FINDING}\n")
        self.assertEqual(self.advance()["phase"], "fixing")  # a retry gets a fresh fix round

    def test_retry_of_a_ci_stop_reviews_the_same_head_without_opening_a_second_pr(self):
        config.set_upkeep_merge(SLUG, True)
        self.start()
        self.agent_ends()
        self.advance()
        self.review_ends()
        state = self.advance()
        upkeep.save(SLUG, {**state, "phase": "needs-you", "reason": upkeep.LIMIT, "ci_launches": upkeep.MAX_LAUNCHES})
        retried = upkeep.manage_stop(SLUG, dismiss=False, say=self.say, clock=lambda: LATER)
        self.assertEqual((retried["phase"], retried["reviewed"], retried["ci_launches"]), ("reviewing", state["reviewed"], 0))
        self.review_ends()
        resumed = self.advance()
        self.assertEqual((resumed["phase"], resumed["pr"], resumed["pushed"], len(self.gh_calls)), ("checks", state["pr"], state["pushed"], 1))

    def test_a_reviewer_with_no_verdict_is_run_again_and_the_run_goes_on(self):
        self.start()
        self.agent_ends()
        self.advance()
        self.review_ends(None)
        state = self.advance()
        self.assertEqual((state["phase"], state["launches"], len(self.starts)), ("reviewing", 3, 2))
        self.assertEqual(self.gh_calls, [])
        self.review_ends("VERDICT: clean\n")
        self.assertEqual(self.advance()["phase"], "draft")

    def test_a_stale_verdict_is_not_read_by_the_reviewer_started_again(self):
        self.start()
        self.agent_ends()
        self.advance()
        self.review_ends(f"VERDICT: findings\n{FINDING}\n")
        self.advance()
        self.agent_ends("z = 4\n")
        state = self.advance()  # same clock: same file name
        self.assertFalse(os.path.exists(state["verdict"]))
        self.assertEqual(self.advance()["phase"], "reviewing")

    def test_a_crashed_reviewer_needs_you_opens_no_pr_and_keeps_the_clone(self):
        self.start()
        self.agent_ends()
        self.advance()
        self.review_ends("VERDICT: clean\n", code=1, log="working\nusage limit reached\n")
        state = self.advance()
        self.assertEqual((state["phase"], state["reason"]), ("needs-you", "the reviewer stopped with an error"))
        self.assertEqual((self.gh_calls, self.remote_branches()), ([], ["main"]))
        self.assertTrue(os.path.isdir(upkeep.clone_path(SLUG)))
        self.assertTrue(any("needs you" in line for line in self.said))

    def test_a_crashed_fixer_needs_you_and_the_clone_is_kept(self):
        self.start()
        self.to_findings()
        self.agent_ends("z = 9\n", code=1, log="auth refused\n")
        state = self.advance()
        self.assertEqual((state["phase"], state["reason"]), ("needs-you", "the agent stopped with an error"))
        self.assertEqual(state["findings"], FINDING)
        self.assertEqual((self.gh_calls, self.remote_branches()), ([], ["main"]))
        self.assertTrue(os.path.isdir(upkeep.clone_path(SLUG)))

    def test_five_findings_then_fix_cycles_still_go_on_and_do_not_need_you(self):
        self.start()
        self.agent_ends()
        state = self.advance()
        for count in range(5):
            self.review_ends(f"VERDICT: findings\n{FINDING} ({count})\n")
            state = self.advance()
            self.assertEqual(state["phase"], "fixing")
            self.agent_ends(f"v = {count}\n")
            state = self.advance()
            self.assertEqual(state["phase"], "reviewing")
        self.review_ends(f"VERDICT: findings\n{MORE}\n")
        state = self.advance()
        self.assertEqual((state["phase"], state["launches"], state["reason"], len(self.starts)), ("fixing", 13, "", 12))
        self.assertIn(MORE, self.prompt())

    def test_the_21st_start_is_refused_with_the_reason_the_latest_findings_the_clone_and_no_pr(self):
        self.start()
        self.agent_ends()
        state = self.advance()
        while state["phase"] != "needs-you":
            self.assertLessEqual(state["launches"], 20)
            if state["phase"] == "reviewing":
                self.review_ends(f"VERDICT: findings\n{FINDING} at {state['launches']}\n")
            else:
                self.agent_ends(f"v = {state['launches']}\n")
            state = self.advance()
        self.assertEqual((state["launches"], len(self.starts) + 1, state["reason"]), (20, 20, LIMIT))
        self.assertEqual(state["findings"], f"{FINDING} at 20")
        self.assertEqual((self.gh_calls, self.remote_branches()), ([], ["main"]))
        self.assertTrue(os.path.isdir(upkeep.clone_path(SLUG)))
        self.assertTrue(any(LIMIT in line for line in self.said))
        self.assertEqual(json.loads(Path(upkeep.named(SLUG, "state.json")).read_text())["launches"], 20)
        self.assertEqual(self.advance(), state)  # nothing more happens

    def test_launches_belong_to_the_run_and_start_at_0_with_each_new_one(self):
        self.start()
        self.agent_ends()
        self.advance()
        self.review_ends()
        self.advance()
        self.assertEqual(upkeep.load(SLUG)["launches"], 2)
        self.viewed = (0, '{"state": "CLOSED", "headRefOid": "abc"}')  # its draft PR is not open
        self.tend(T0 + datetime.timedelta(days=7), only=SLUG, force=True)
        self.assertEqual(upkeep.load(SLUG)["launches"], 1)

    def test_a_loop_that_has_not_settled_is_not_started_over_even_with_now(self):
        self.start()
        self.agent_ends()
        self.advance()
        self.tend(T0 + datetime.timedelta(days=7), only=SLUG, force=True)
        state = upkeep.load(SLUG)
        self.assertEqual((state["phase"], state["launches"], len(self.starts)), ("reviewing", 2, 1))

    def test_a_reviewers_lost_wake_is_stepped_by_the_next_tick(self):
        self.start()
        self.agent_ends()
        self.advance()
        self.review_ends(f"VERDICT: findings\n{FINDING}\n")
        self.tend(T0 + datetime.timedelta(hours=1))
        self.assertEqual((upkeep.load(SLUG)["phase"], len(self.starts)), ("fixing", 2))

    def test_the_next_agent_waits_when_another_agent_took_the_slot_and_the_state_is_kept(self):
        self.start()
        self.agent_ends()
        held = upkeep.load(SLUG)
        with mock.patch.object(review, "agent_slot") as slot:
            slot.return_value.__enter__.return_value = False
            state = self.advance()
        self.assertEqual((state, upkeep.load(SLUG), self.starts), (held, held, []))
        self.assertEqual(self.advance()["phase"], "reviewing")  # the slot is free again

    def test_a_reviewer_that_commits_gets_that_commit_reviewed_before_it_is_pushed(self):
        self.start()
        self.agent_ends()
        self.advance()
        clone = upkeep.clone_path(SLUG)
        (Path(clone) / "engine/extra.py").write_text("oops\n")
        self.git(clone, "add", "-A")
        self.git(clone, "commit", "-q", "-m", "reviewer's own")
        self.review_ends("VERDICT: clean\n")
        state = self.advance()
        self.assertEqual((state["phase"], state["launches"], self.gh_calls, self.remote_branches()), ("reviewing", 3, [], ["main"]))
        self.assertEqual(state["reviewed"], self.git(clone, "rev-parse", "HEAD"))
        self.assertIn("engine/extra.py", self.git(clone, "diff", "--name-only", f"{state['base']}..HEAD"))
        self.review_ends("VERDICT: clean\n")
        state = self.advance()
        self.assertEqual(state["phase"], "draft")
        self.assertIn("engine/extra.py", self.git(self.remote, "ls-tree", "-r", "--name-only", state["branch"]))

    def test_the_run_keeps_the_agent_slot_between_launches_and_gives_it_up_when_it_ends(self):
        self.start()
        self.agent_ends()  # the agent's done file exists, nothing has started the reviewer yet
        with review.agent_slot() as free:
            self.assertFalse(free)  # a fork's agent waits behind the loop
        with review.agent_slot("other/repo") as free:
            self.assertFalse(free)
        with review.agent_slot(SLUG) as free:
            self.assertTrue(free)
        self.advance()
        self.review_ends("VERDICT: clean\n")
        with review.agent_slot() as free:
            self.assertFalse(free)
        self.assertEqual(self.advance()["phase"], "draft")
        with review.agent_slot() as free:
            self.assertTrue(free)

    def test_a_reservation_of_a_run_that_needs_you_or_has_no_state_is_ignored(self):
        self.start()
        self.agent_ends()
        self.advance()
        self.review_ends("VERDICT: clean\n", code=1)
        self.assertEqual(self.advance()["phase"], "needs-you")
        with review.agent_slot() as free:
            self.assertTrue(free)
        self.tend(T0 + datetime.timedelta(days=7), only=SLUG, force=True)
        self.agent_ends()
        os.remove(upkeep.named(SLUG, "state.json"))
        with review.agent_slot() as free:
            self.assertTrue(free)

    def test_the_reviewer_and_the_fixer_keep_the_agent_the_run_started_with_when_the_setting_changes(self):
        config.set_upkeep_agent({"custom": "my-agent {model} {effort} {prompt}", "model": "m1", "effort": "high"})
        self.start()
        config.set_upkeep_agent({"custom": "my-agent {model} {effort} {prompt}", "model": "m2", "effort": "low"})
        self.agent_ends()
        self.advance()
        self.review_ends(f"VERDICT: findings\n{FINDING}\n")
        self.advance()
        self.assertEqual(len(self.starts), 2)  # the reviewer and the fixer: start() cleared the first agent's
        for argv, _ in self.starts:
            self.assertIn("__ofm_model_0=m1; ", argv[-1])
            self.assertIn("__ofm_effort_0=high; ", argv[-1])
            self.assertNotIn("m2", argv[-1])

    def test_with_no_reviewer_set_the_review_starts_the_agent_with_its_model_and_effort(self):
        self.assertEqual(config.upkeep()["reviewer"], {})
        config.set_upkeep_agent({"custom": "my-agent {model} {effort} {prompt}", "model": "m1", "effort": "high"})
        self.start()
        self.agent_ends()
        self.assertEqual(self.advance()["phase"], "reviewing")
        (argv, _), = self.starts
        self.assertIn("__ofm_model_0=m1; ", argv[-1])
        self.assertIn("__ofm_effort_0=high; ", argv[-1])

    def test_the_reviewer_set_for_upkeep_reviews_with_its_model_and_effort_and_the_agent_fixes(self):
        both = [{"id": "claude", "name": "Claude Code", "path": "/bin/claude"}, {"id": "codex", "name": "Codex", "path": "/bin/codex"}]
        config.set_upkeep_reviewer({"preset": "codex", "model": "r1", "effort": "low"})
        config.set_upkeep_agent({"custom": "my-agent {model} {effort} {prompt}", "model": "m1", "effort": "high"})
        with mock.patch.object(agents, "installed", lambda: both):
            self.start()
            config.set_upkeep_reviewer({"preset": "claude"})  # the run keeps the reviewer it started with
            self.agent_ends()
            self.advance()
            self.review_ends(f"VERDICT: findings\n{FINDING}\n")
            self.advance()
        (review_argv, _), (fix_argv, _) = self.starts
        self.assertIn("codex exec", review_argv[-1])
        self.assertIn("r1", review_argv[-1])
        self.assertIn("low", review_argv[-1])
        self.assertNotIn("claude", review_argv[-1])
        self.assertIn("__ofm_model_0=m1; ", fix_argv[-1])
        self.assertNotIn("codex", fix_argv[-1])

    def test_the_users_upkeep_review_instructions_replace_the_shipped_ones(self):
        agents.put_instructions("Only look at names.\n", agents.UPKEEP_REVIEW)
        self.start()
        self.agent_ends()
        self.advance()
        told = self.prompt()
        self.assertTrue(told.startswith("Only look at names."))
        self.assertNotIn((ROOT / "prompts" / "upkeep-review.md").read_text().strip()[:200], told)

    def test_the_users_upkeep_instructions_replace_the_shipped_ones_for_the_agent(self):
        agents.put_instructions("Keep it tiny.\n", agents.UPKEEP)
        self.tend()  # the agent's launch
        told = self.prompt()
        self.assertTrue(told.startswith("Keep it tiny."))
        self.assertNotIn((ROOT / "prompts" / "upkeep.md").read_text().strip()[:200], told)

    def test_the_default_agent_is_resolved_once_for_the_run_so_an_agent_installed_meanwhile_is_not_used(self):
        config.set_upkeep_agent({})
        both = [{"id": "claude", "name": "Claude Code", "path": "/bin/claude"}, {"id": "codex", "name": "Codex", "path": "/bin/codex"}]
        with mock.patch.object(agents, "installed", lambda: both[1:]):
            self.start()
            self.assertEqual(upkeep.load(SLUG)["choice"], {"preset": "codex"})
        with mock.patch.object(agents, "installed", lambda: both):
            self.agent_ends()
            self.advance()
            self.review_ends(f"VERDICT: findings\n{FINDING}\n")
            self.advance()
        self.assertEqual(len(self.starts), 2)
        for argv, _ in self.starts:
            self.assertIn("codex exec", argv[-1])
            self.assertNotIn("claude", argv[-1])

    def test_a_run_started_before_the_choice_was_kept_goes_on_with_the_setting_and_keeps_it_from_then_on(self):
        self.start()
        state = upkeep.load(SLUG)
        del state["choice"], state["review_choice"]  # made by the version before
        upkeep.save(SLUG, state)
        self.agent_ends()
        state = self.advance()
        self.assertEqual((state["phase"], state["choice"]), ("reviewing", {"custom": "sh {prompt}", "model": "m1", "effort": "high"}))
        config.set_upkeep_agent({"custom": "other {prompt}", "model": "m2", "effort": "low"})
        self.review_ends(f"VERDICT: findings\n{FINDING}\n")
        self.assertEqual(self.advance()["choice"]["model"], "m1")

    def test_a_reviewer_that_edits_the_tree_does_not_get_it_pushed(self):
        self.start()
        self.agent_ends()
        self.advance()
        (Path(upkeep.clone_path(SLUG)) / "engine/extra.py").write_text("oops\n")
        self.review_ends()
        state = self.advance()
        self.assertEqual(state["phase"], "draft")
        self.assertNotIn("engine/extra.py", self.git(self.remote, "ls-tree", "-r", "--name-only", state["branch"]))

    def test_status_gives_the_findings_and_the_reviewers_log(self):
        self.start()
        self.to_findings()
        run = upkeep.status_of(SLUG)
        self.assertEqual(run["findings"], FINDING)
        self.assertEqual(run["phase"], "fixing")
        self.assertRegex(run["log"], r"/run-")
        self.assertFalse({"round", "rounds"} & set(run))
        self.agent_ends("z = 4\n")
        self.advance()
        self.assertRegex(upkeep.status_of(SLUG)["log"], r"/run-")


if __name__ == "__main__":
    unittest.main()

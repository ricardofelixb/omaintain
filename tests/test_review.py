"""The review loop: a second agent reviews the resolver's merge, its findings go back to the resolver, and only a clean
review of the exact head pushed readies the PR. The state machine is tested on plain dicts; the prompts on files."""

# pyright: basic

import datetime
import json
import os
import shlex
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.dont_write_bytecode = True
from engine import agents, config, github, review
from support import ROOT

HOUR = 3600
UTC = datetime.timezone.utc
T0 = 1_000_000.0
CLAIM, PUSH1, PUSH2, OTHER = "c" * 40, "1" * 40, "2" * 40, "9" * 40
FACTS = {"base": "main", "theirs": "main", "sha": "u" * 40, "files": ["src/app.ts"], "parent": "up/app", "pr": 1}


def seen(done=True, head=CLAIM, verdict=None, log="", code=0, reply=None, audit="checked the diff"):
    return {"done": done, "code": code if done else None, "head": head, "verdict": verdict, "log": log, "reply": reply, "audit": audit}


def todo(actions):
    return [action["do"] for action in actions]


class Step(unittest.TestCase):
    def claimed(self):
        state, actions = review.step(review.begin(CLAIM, FACTS), seen(done=False), T0)
        self.assertEqual(todo(actions), ["start-resolver"])
        self.assertEqual((state["phase"], state["round"], state["base"]), ("resolving", 1, CLAIM))
        return state

    def resolved(self, state, head, at=T0 + HOUR):
        state, actions = review.step(state, seen(head=head), at)
        self.assertEqual(todo(actions), ["start-reviewer"])
        self.assertEqual((state["phase"], state["reviewed"]), ("reviewing", head))
        return state

    def test_clean_first_time_readies_the_pr(self):
        state = self.resolved(self.claimed(), PUSH1)
        state, actions = review.step(state, seen(head=PUSH1, verdict="VERDICT: clean\n"), T0 + 2 * HOUR)
        self.assertEqual(state["phase"], "clean")
        self.assertEqual(todo(actions), ["comment", "review-line", "ready-pr"])  # the mark that approves the head, the line, then the ready
        self.assertIn(review.mark("clean", CLAIM, PUSH1), actions[0]["text"])
        self.assertEqual(todo(review.step(state, seen(done=False, head=PUSH1), T0 + 3 * HOUR)[1]), ["none"])

    def test_a_clean_review_says_and_readies_again_what_failed(self):
        state = self.resolved(self.claimed(), PUSH1)
        state, _ = review.step(state, seen(head=PUSH1, verdict="VERDICT: clean"), T0 + 2 * HOUR)
        self.assertEqual(todo(review.step({**state, "readied": False}, seen(done=False, head=PUSH1), T0)[1]), ["ready-pr"])
        self.assertEqual(todo(review.step({**state, "marked": False, "readied": False}, seen(done=False, head=PUSH1), T0)[1]), ["comment", "ready-pr"])
        needs, _ = review.step(state, seen(done=False, head=OTHER), T0)
        self.assertEqual(todo(review.step({**needs, "drafting": False, "told": False}, seen(done=False, head=OTHER), T0)[1]), ["comment"])
        self.assertEqual(todo(review.step({**needs, "told": False}, seen(done=False, head=OTHER), T0)[1]), ["draft-pr", "comment"])
        self.assertEqual(todo(review.step({**needs, "drafting": False}, seen(done=False, head=OTHER), T0)[1]), ["none"])

    def test_a_push_after_the_clean_review_puts_the_pr_back_to_draft(self):
        state = self.resolved(self.claimed(), PUSH1)
        state, _ = review.step(state, seen(head=PUSH1, verdict="VERDICT: clean"), T0 + 2 * HOUR)
        moved, actions = review.step(state, seen(done=False, head=OTHER), T0 + 3 * HOUR)
        self.assertEqual((moved["phase"], moved["reason"], todo(actions)), ("needs-you", "moved", ["draft-pr", "comment"]))
        self.assertIn(review.mark("needs-you", CLAIM), actions[1]["text"])

    def test_only_the_owners_last_mark_counts(self):
        said = [("OWNER", review.mark("clean", CLAIM, PUSH1)), ("NONE", review.mark("needs-you", CLAIM)), ("CONTRIBUTOR", review.mark("clean", CLAIM, OTHER))]
        self.assertEqual(review.last_mark(said, CLAIM), ("clean", PUSH1))
        self.assertEqual(review.last_mark(said + [("COLLABORATOR", "x\n" + review.mark("needs-you", CLAIM))], CLAIM), ("needs-you", ""))
        self.assertEqual(review.last_mark([], CLAIM), ("", ""))
        self.assertEqual(review.last_mark(said, OTHER), ("", ""))  # an earlier claim's review says nothing of this one

    def test_findings_go_back_to_the_resolver_then_clean(self):
        state = self.resolved(self.claimed(), PUSH1)
        verdict = "VERDICT: findings\n1. src/app.ts lost the fork's banner\n"
        state, actions = review.step(state, seen(head=PUSH1, verdict=verdict), T0 + 2 * HOUR)
        self.assertEqual(todo(actions), ["start-resolver"])
        self.assertEqual((state["phase"], state["round"], state["base"]), ("resolving", 2, PUSH1))
        self.assertEqual(state["findings"], "1. src/app.ts lost the fork's banner")
        state = self.resolved(state, PUSH2, T0 + 3 * HOUR)
        state, actions = review.step(state, seen(head=PUSH2, verdict="VERDICT: clean"), T0 + 4 * HOUR)
        self.assertEqual((state["phase"], todo(actions)), ("clean", ["comment", "review-line", "ready-pr"]))

    def test_findings_go_back_to_the_resolver_for_20_launches_then_the_user_gets_the_last(self):
        state = self.claimed()
        for round_ in range(1, review.LAUNCHES):
            state = self.resolved(state, PUSH1 if round_ % 2 else PUSH2, T0 + round_)
            state, actions = review.step(state, seen(head=state["reviewed"], verdict=f"VERDICT: findings\n{round_}. put back X"), T0 + round_)
            self.assertEqual((state["phase"], state["round"], todo(actions)), ("resolving", round_ + 1, ["start-resolver"]))
        self.assertEqual(review.LAUNCHES, 20)
        state = self.resolved(state, PUSH2, T0 + 30)  # round 19 pushed PUSH1
        done, actions = review.step(state, seen(head=PUSH2, verdict="VERDICT: findings\n20. put back Y"), T0 + 30)
        self.assertEqual((done["phase"], done["reason"], done["findings"], todo(actions)), ("needs-you", "limit", "20. put back Y", ["comment"]))
        self.assertEqual(review.words(done), "still going after 20 rounds")
        self.assertIn("20. put back Y", review.needs_text(done))
        self.assertNotIn("rounds", state)

    def test_every_launch_counts_toward_the_limit_a_relaunch_too(self):
        state = self.claimed()
        for launch in range(2, review.LAUNCHES + 1):  # each run ends well with neither a push nor a reply
            state, actions = review.step(state, seen(head=CLAIM), T0 + launch)
            self.assertEqual((state["phase"], state["launches"], todo(actions)), ("resolving", launch, ["start-resolver"]))
        done, actions = review.step(state, seen(head=CLAIM), T0 + 30)
        self.assertEqual((done["phase"], done["reason"], todo(actions)), ("needs-you", "limit", ["comment"]))

    def test_a_loop_saved_before_the_limit_counts_its_rounds(self):
        state = self.resolved(self.claimed(), PUSH1)
        state.pop("launches")
        state["round"] = review.LAUNCHES
        done, _ = review.step(state, seen(head=PUSH1, verdict="VERDICT: findings\n1. x"), T0 + 2 * HOUR)
        self.assertEqual((done["phase"], done["reason"]), ("needs-you", "limit"))

    def test_a_reviewer_with_no_verdict_needs_the_user(self):
        state = self.resolved(self.claimed(), PUSH1)
        for text in (None, "", "looks fine to me\n"):
            done, actions = review.step(state, seen(head=PUSH1, verdict=text), T0 + 2 * HOUR)
            self.assertEqual((done["phase"], done["reason"], todo(actions)), ("needs-you", "no-verdict", ["comment"]))
        self.assertEqual(review.words(done), "the reviewer gave no verdict")

    def test_a_verdict_in_markdown_bold_is_read(self):
        self.assertEqual(review.verdict("\n**VERDICT: Clean**\n"), ("clean", ""))
        self.assertEqual(review.verdict("# Review\n\n- **Verdict: findings**\n1. x\n2. y\n"), ("findings", "1. x\n2. y"))
        self.assertEqual(review.verdict("VERDICT: cleanish"), (None, ""))
        self.assertEqual(len(review.verdict("VERDICT: findings\n" + "x" * 9000)[1]), 8000)

    def test_a_first_resolver_that_ends_well_without_a_push_starts_again(self):
        state = self.claimed()
        again, actions = review.step(state, seen(head=CLAIM, log="working\n"), T0 + HOUR)
        self.assertEqual((again["phase"], again["round"], again["again"], todo(actions)), ("resolving", 1, True, ["start-resolver"]))
        self.assertEqual(again["run"], {"role": "resolver", "started": T0 + HOUR})
        self.assertNotIn("again", self.resolved(again, PUSH1))  # its push goes to the reviewer as any other
        reply = "The merge on the claim is already right: upstream's change is in it."
        judged, actions = review.step(state, seen(head=CLAIM, reply=reply), T0 + HOUR)  # it judged, and said why
        self.assertEqual(todo(actions), ["start-reviewer"])
        self.assertEqual((judged["phase"], judged["round"], judged["reviewed"], judged["answer"]), ("reviewing", 1, CLAIM, reply))
        more, actions = review.step(judged, seen(head=CLAIM, verdict="VERDICT: findings\n1. x"), T0 + 2 * HOUR)
        self.assertEqual((more["phase"], todo(actions)), ("resolving", ["start-resolver"]))  # the first findings on that head

    def test_a_first_resolver_with_no_self_audit_goes_back_once_then_to_the_reviewer(self):
        state = self.claimed()
        said = "[tool result] AUDIT: an old checklist\n[assistant] Merged and pushed.\n"  # its output is no audit
        back, actions = review.step(state, seen(head=PUSH1, log=said, audit=None), T0 + HOUR)
        self.assertEqual((back["phase"], back["round"], back["launches"], todo(actions)), ("resolving", 1, 2, ["start-resolver"]))
        self.assertTrue(back["unaudited"])
        reviewed, actions = review.step(back, seen(head=PUSH1, audit=" \n"), T0 + HOUR)  # still none: asked once
        self.assertEqual((todo(actions), reviewed["audit"]), (["start-reviewer"], ""))  # the reviewer takes it
        self.assertNotIn("unaudited", reviewed)
        later, actions = review.step(self.answered(), seen(head=PUSH2, audit=None), T0 + 3 * HOUR)
        self.assertEqual(todo(actions), ["start-reviewer"])  # after the first review the reviewer judges alone

    def test_the_audit_send_back_counts_toward_the_launch_limit(self):
        state = {**self.claimed(), "launches": review.LAUNCHES}
        done, actions = review.step(state, seen(head=PUSH1, audit=None), T0 + HOUR)
        self.assertEqual((done["phase"], done["reason"]), ("needs-you", "limit"))

    def test_an_agent_that_fails_without_a_push_needs_the_user(self):
        state = self.claimed()
        for code, head in ((1, CLAIM), (None, CLAIM), (1, PUSH1), (None, PUSH1)):  # it crashed, or never started
            done, actions = review.step(state, seen(head=head, code=code), T0 + HOUR)  # a push before a crash too
            self.assertEqual((done["phase"], done["reason"], todo(actions)), ("needs-you", "failed", ["comment"]))
        self.assertEqual(review.words(done), "the agent failed or never started")

    LIMIT = "[assistant] You've hit your 5-hour limit · resets 7:20am (UTC)\n[result ERROR] error · 1 turns\n"

    def test_a_run_stopped_by_a_usage_limit_starts_again_on_the_first_step_past_its_reset(self):
        state = self.claimed()
        stopped, actions = review.step(state, seen(code=1, log=self.LIMIT), T0 + 60)
        self.assertEqual((stopped["phase"], stopped["reason"], todo(actions)), ("needs-you", "quota", ["comment"]))
        self.assertEqual(review.words(stopped), "Claude hit its usage limit, resets 7:20am")
        reset = datetime.datetime.fromtimestamp(T0 + 60, UTC).replace(hour=7, minute=20, second=0)
        reset += datetime.timedelta(days=1) if reset.timestamp() <= T0 + 60 else datetime.timedelta()
        self.assertEqual(todo(review.step(stopped, seen(code=1, log=self.LIMIT), reset.timestamp() - 1)[1]), ["none"])
        again, actions = review.step(stopped, seen(code=1, log=self.LIMIT), reset.timestamp())
        self.assertEqual((again["phase"], again["round"], again["launches"], todo(actions)), ("resolving", 1, 2, ["start-resolver"]))
        spent, _ = review.step({**stopped, "launches": review.LAUNCHES}, seen(code=1), reset.timestamp())
        self.assertEqual((spent["phase"], spent["reason"]), ("needs-you", "limit"))  # it counts against the launches

    def test_a_usage_limit_seen_after_its_reset_starts_again_at_once(self):
        state = self.claimed()
        ended = datetime.datetime.fromtimestamp(T0, UTC).replace(hour=7, minute=6, second=0).timestamp() + 86400
        said = {**seen(code=1, log=self.LIMIT), "ended": ended}  # it stopped at 07:06, its wake was lost
        again, actions = review.step(state, said, ended + HOUR)  # 08:06: the 07:20 reset is past, not tomorrow's
        self.assertEqual((again["phase"], again["launches"], todo(actions)), ("resolving", 2, ["start-resolver"]))

    def test_a_usage_limit_without_a_reset_time_starts_again_on_the_next_step(self):
        state = self.resolved(self.claimed(), PUSH1)
        stopped, _ = review.step(state, seen(head=PUSH1, code=1, log="Claude AI usage limit reached|1764738600\n"), T0 + 2 * HOUR)
        self.assertEqual((stopped["phase"], stopped["reason"]), ("needs-you", "quota"))
        again, actions = review.step(stopped, seen(head=PUSH1, code=1), T0 + 3 * HOUR)
        self.assertEqual((again["phase"], again["reviewed"], todo(actions)), ("reviewing", PUSH1, ["start-reviewer"]))
        self.assertEqual(again["launches"], 2)

    def test_a_usage_limit_without_a_reset_time_retries_on_first_sighting_if_the_wake_was_lost(self):
        ended = T0 + HOUR
        said = {**seen(code=1, log="Claude AI usage limit reached|1764738600\n"), "ended": ended}
        again, actions = review.step(self.claimed(), said, ended + HOUR)
        self.assertEqual((again["phase"], again["launches"], todo(actions)), ("resolving", 2, ["start-resolver"]))

    def answered(self):
        """A loop in round 2: the reviewer had findings on the first push."""
        state = self.resolved(self.claimed(), PUSH1)
        state, _ = review.step(state, seen(head=PUSH1, verdict="VERDICT: findings\n1. a.txt lost X"), T0 + 2 * HOUR)
        self.assertEqual((state["phase"], state["round"], state["base"]), ("resolving", 2, PUSH1))
        return state

    def test_a_resolver_that_answers_findings_without_a_push_goes_back_to_the_reviewer(self):
        state = self.answered()
        reply = "1. a.txt: X is upstream's now, in u123; the merge is right as it is"
        again, actions = review.step(state, seen(head=PUSH1, reply=reply), T0 + 3 * HOUR)
        self.assertEqual(todo(actions), ["start-reviewer"])
        self.assertEqual((again["phase"], again["round"], again["reviewed"], again["answer"]), ("reviewing", 2, PUSH1, reply))
        clean, actions = review.step(again, seen(head=PUSH1, verdict="VERDICT: clean"), T0 + 4 * HOUR)
        self.assertEqual((clean["phase"], todo(actions)), ("clean", ["comment", "review-line", "ready-pr"]))
        more, actions = review.step(again, seen(head=PUSH1, verdict="VERDICT: findings\n1. a.txt lost X"), T0 + 4 * HOUR)
        self.assertEqual((more["phase"], more["reason"], todo(actions)), ("needs-you", "disagree", ["comment"]))  # same head, same findings
        self.assertEqual(review.words(more), "the agent and the reviewer disagree on 1 finding")
        self.assertIn("1. a.txt lost X", review.needs_text(more))
        said = "BLOCKED: X is the owner's call"  # no exit any more: an answer like any other
        again, actions = review.step(state, seen(head=PUSH1, log=said, reply=said), T0 + 3 * HOUR)
        self.assertEqual((again["phase"], todo(actions)), ("reviewing", ["start-reviewer"]))

    def test_a_resolver_that_answers_findings_broken_needs_the_user(self):
        state = self.answered()
        for said in (seen(head=PUSH1, code=1), seen(head=PUSH1, code=None), seen(head=PUSH2, code=1, reply="1. fixed")):
            done, actions = review.step(state, said, T0 + 3 * HOUR)
            self.assertEqual((done["phase"], done["reason"], todo(actions)), ("needs-you", "failed", ["comment"]))

    def test_a_resolver_that_ends_well_with_neither_a_push_nor_a_reply_starts_again(self):
        state = self.answered()
        for said in (seen(head=PUSH1), seen(head=PUSH1, reply=" \n")):
            again, actions = review.step(state, said, T0 + 3 * HOUR)
            self.assertEqual((again["phase"], again["round"], again["again"], todo(actions)), ("resolving", 2, True, ["start-resolver"]))
            self.assertEqual(again["findings"], state["findings"])

    def test_a_run_that_overruns_needs_the_user_and_is_left_running(self):
        state = self.claimed()
        still, actions = review.step(state, seen(done=False), T0 + 5 * HOUR)
        self.assertEqual((still["phase"], todo(actions)), ("resolving", ["none"]))
        over, actions = review.step(state, seen(done=False), T0 + 6 * HOUR)
        self.assertEqual((over["phase"], over["reason"], todo(actions)), ("needs-you", "overrun", ["comment"]))
        self.assertEqual(review.words(over), "an agent ran over 6 hours")
        reviewing = self.resolved(self.claimed(), PUSH1)
        over, _ = review.step(reviewing, seen(done=False), T0 + 8 * HOUR)
        self.assertEqual((over["phase"], over["reason"]), ("needs-you", "no-verdict"))

    def test_the_branch_moved_during_the_review_is_never_readied(self):
        state = self.resolved(self.claimed(), PUSH1)
        for text in ("VERDICT: clean", "VERDICT: findings\n1. x"):
            moved, actions = review.step(state, seen(head=OTHER, verdict=text), T0 + 2 * HOUR)
            self.assertEqual((moved["phase"], moved["reason"], todo(actions)), ("needs-you", "moved", ["comment"]))
        self.assertEqual(review.words(moved), "the branch moved during the review")

    def test_needs_you_comments_once(self):
        state = self.claimed()
        state, actions = review.step(state, seen(head=CLAIM, code=1), T0 + HOUR)
        self.assertEqual(todo(actions), ["comment"])
        for later in (seen(head=CLAIM), seen(head=PUSH1, verdict="VERDICT: clean")):
            again, actions = review.step(state, later, T0 + 2 * HOUR)
            self.assertEqual((again, todo(actions)), (state, ["none"]))

    def test_step_leaves_the_state_it_was_given_alone(self):
        state = self.claimed()
        before = dict(state)
        review.step(state, seen(head=PUSH1), T0 + HOUR)
        self.assertEqual(state, before)


class ReviewLine(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        patch = mock.patch.dict(os.environ, {"XDG_STATE_HOME": str(Path(temp.name) / "state"), "XDG_CONFIG_HOME": str(Path(temp.name) / "config")})
        patch.start()
        self.addCleanup(patch.stop)

    def test_the_line_names_harness_model_effort_and_rounds(self):
        who = {"name": "Codex", "model": "gpt-6.1-terra", "effort": "high"}
        self.assertEqual(review.review_line(who, 2), "Reviewed by Codex gpt-6.1-terra, high effort, in 2 rounds: clean.")
        self.assertEqual(review.review_line({**who, "effort": ""}, 1), "Reviewed by Codex gpt-6.1-terra, in 1 round: clean.")
        self.assertEqual(review.review_line({"name": "Claude Code", "model": "", "effort": ""}, 3), "Reviewed by Claude Code, in 3 rounds: clean.")

    def test_a_new_line_replaces_the_old_one_and_the_rest_of_the_body_stays(self):
        body = "Merges upstream.\n\nReviewed by Codex, in 1 round: clean.\n"
        self.assertEqual(review.with_review_line(body, "Reviewed by X, in 2 rounds: clean."), "Merges upstream.\n\nReviewed by X, in 2 rounds: clean.\n")
        self.assertEqual(review.with_review_line("Merges upstream.", "L"), "Merges upstream.\n\nL\n")
        crlf = "Merges upstream.\r\n\r\nReviewed by Codex, in 1 round: clean.\r\n"  # as the web editor saves it
        self.assertEqual(review.with_review_line(crlf, "L"), "Merges upstream.\n\nL\n")

    def test_the_reviewer_that_starts_is_kept_in_the_state_for_the_line(self):
        preset = agents.Preset("codex", "Codex", "codex", "x", model="m", effort="high")
        state = {**review.begin(CLAIM, FACTS), "round": 1, "reviewed": PUSH1}
        with mock.patch.object(review, "git", return_value=(0, "b" * 40)), mock.patch.object(review, "remove_review"), \
             mock.patch.object(review, "reviewer_prompt", return_value="p"), mock.patch.object(agents, "chosen", return_value=preset), \
             mock.patch.object(agents, "command", return_value="c"), mock.patch.object(review, "launch", return_value={}):  # fmt: skip
            review.start_reviewer("me/app", state, mock.Mock())
        self.assertEqual(state["reviewer"], {"name": "Codex", "model": "m", "effort": "high"})

    def test_a_clean_loop_edits_the_body_once_replacing_an_older_line(self):
        calls, edited = [], []

        def gh(slug, *args, json_out=False):
            calls.append(args[:2])
            if args[:2] == ("pr", "view"):
                return 0, json.dumps({"body": "Merges upstream.\n\nReviewed by Codex, in 1 round: clean."})
            if args[:2] == ("pr", "edit"):
                edited.append(Path(args[args.index("--body-file") + 1]).read_text())
            return 0, ""

        state = {**review.begin(CLAIM, FACTS), "phase": "reviewing", "round": 2, "launches": 2, "reviewed": PUSH1,
                 "reviewer": {"name": "Codex", "model": "gpt-6.1-terra", "effort": "high"}}  # fmt: skip
        state, actions = review.step(state, seen(head=PUSH1, verdict="VERDICT: clean"), T0)
        self.assertEqual(todo(actions), ["comment", "review-line", "ready-pr"])
        with mock.patch.object(github, "gh", gh):
            state = review.perform("me/app", state, actions, lambda line: None, mock.Mock())
            _, again = review.step(state, seen(done=False, head=PUSH1), T0)
            self.assertEqual(todo(again), ["none"])
        self.assertEqual(edited, ["Merges upstream.\n\nReviewed by Codex gpt-6.1-terra, high effort, in 2 rounds: clean.\n"])
        self.assertEqual(calls.count(("pr", "edit")), 1)

    def run_clean(self, gh, **more):
        state = {**review.begin(CLAIM, FACTS), "phase": "reviewing", "round": 1, "launches": 1, "reviewed": PUSH1, **more}
        state, actions = review.step(state, seen(head=PUSH1, verdict="VERDICT: clean"), T0)
        with mock.patch.object(github, "gh", gh):
            return review.perform("me/app", state, actions, lambda line: None, mock.Mock())

    def test_a_pr_is_not_readied_until_its_line_is_in_and_both_are_retried(self):
        calls, fail = [], [True]

        def gh(slug, *args, json_out=False):
            calls.append(args[:2])
            if args[:2] == ("pr", "view"):
                return 0, json.dumps({"body": "    code block\n\nrest"})
            return (1, "boom") if args[:2] == ("pr", "edit") and fail[0] else (0, "")

        state = self.run_clean(gh, reviewer={"name": "Codex"})
        self.assertNotIn(("pr", "ready"), calls)
        self.assertEqual((state["lined"], state["readied"]), (False, False))
        fail[0] = False
        with mock.patch.object(github, "gh", gh):
            _, actions = review.step(state, seen(done=False, head=PUSH1), T0)
            self.assertEqual(todo(actions), ["review-line", "ready-pr"])
            review.perform("me/app", state, actions, lambda line: None, mock.Mock())
        self.assertEqual(calls[-1], ("pr", "ready"))

    def test_the_body_is_edited_with_its_leading_indentation_kept(self):
        edited = []

        def gh(slug, *args, json_out=False):
            if args[:2] == ("pr", "view"):
                return 0, json.dumps({"body": "    code block\n\nrest"})
            if args[:2] == ("pr", "edit"):
                edited.append(Path(args[args.index("--body-file") + 1]).read_text())
            return 0, ""

        self.run_clean(gh, reviewer={"name": "Codex"})
        self.assertTrue(edited[0].startswith("    code block\n\nrest\n\nReviewed by Codex, in 1 round: clean."))

    def test_a_loop_saved_before_the_reviewer_was_kept_takes_it_from_its_runs_label_not_from_the_setting(self):
        edited = []

        def gh(slug, *args, json_out=False):
            if args[:2] == ("pr", "edit"):
                edited.append(Path(args[args.index("--body-file") + 1]).read_text())
            return 0, json.dumps({"body": ""})

        run = {"role": "reviewer", "agent": "Codex (m, high)", "started": T0}
        gemini = agents.Preset("gemini", "Gemini", "gemini", "x")
        with mock.patch.object(agents, "chosen", return_value=gemini):  # the setting changed since
            self.run_clean(gh, run=run)
        self.assertIn("Reviewed by Codex m, high effort, in 1 round: clean.", edited[0])
        self.assertEqual(review.who_from_label("Claude Code (default model, default effort)"), {"name": "Claude Code", "model": "", "effort": ""})
        self.assertIsNone(review.who_from_label(""))

    def test_add_review_line_uses_written_pr_body_redacts_ignores_symlink_and_skips_ci_fix(self):
        edited, viewed = [], []

        def gh(slug, *args, json_out=False):
            if args[:2] == ("pr", "view"):
                viewed.append(args)
                return 0, json.dumps({"body": "Existing PR body."})
            if args[:2] == ("pr", "edit"):
                edited.append(Path(args[args.index("--body-file") + 1]).read_text())
            return 0, ""

        body_path = Path(agents.pr_body_path("me/app", 1))
        body_path.parent.mkdir(parents=True, exist_ok=True)
        body_path.write_text("## What\nMerged upstream with token ghp_" + "a" * 30 + "\n")
        with mock.patch.object(github, "gh", gh):
            self.assertTrue(review.add_review_line("me/app", 1, "Reviewed by Codex, in 1 round: clean."))
        self.assertEqual(viewed, [])
        self.assertFalse(body_path.exists())
        self.assertNotIn("ghp_", edited[0])
        self.assertIn("merge commit (never squash or rebase)", edited[0])
        self.assertTrue(edited[0].endswith("Reviewed by Codex, in 1 round: clean.\n"))

        # CI-fix review rounds ignore pr-body-<n>.md and read the live PR body.
        body_path.write_text("## Should not overwrite\n")
        with mock.patch.object(github, "gh", gh):
            self.assertTrue(review.add_review_line("me/app", 1, "L", use_written=False))
        self.assertEqual(len(viewed), 1)
        self.assertTrue(edited[1].startswith("Existing PR body."))
        body_path.unlink()

        # Symlink at pr-body-<n>.md is refused.
        real = body_path.parent / "secret.md"
        real.write_text("secret content")
        os.symlink(real, body_path)
        with mock.patch.object(github, "gh", gh):
            self.assertTrue(review.add_review_line("me/app", 1, "L"))
        self.assertEqual(len(viewed), 2)
        self.assertNotIn("secret content", edited[2])

    def test_a_loop_that_needs_you_adds_nothing(self):
        state = {**review.begin(CLAIM, FACTS), "phase": "reviewing", "round": 1, "launches": 1, "reviewed": PUSH1, "reviewer": {"name": "Codex"}}
        _, actions = review.step(state, seen(head=OTHER, verdict="VERDICT: clean"), T0)
        self.assertNotIn("review-line", todo(actions))


class Files(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        patch = mock.patch.dict(os.environ, {"XDG_STATE_HOME": str(self.base / "state"), "XDG_CONFIG_HOME": str(self.base / "config")})
        patch.start()
        self.addCleanup(patch.stop)

    def test_a_new_claim_starts_a_new_loop(self):
        old = {**review.begin(CLAIM, FACTS), "phase": "needs-you", "reason": "no-push"}
        review.save("me/app", old)
        self.assertEqual(review.load("me/app")["claim"], CLAIM)
        review.save("me/app", review.begin(OTHER, FACTS))
        self.assertEqual((review.load("me/app")["claim"], review.load("me/app")["phase"]), (OTHER, "claimed"))
        self.assertEqual(review.load("other/app"), None)
        path = Path(agents.named("me/app", ".loop.json"))
        self.assertEqual(oct(path.stat().st_mode & 0o777), "0o600")

    def test_a_second_step_leaves_at_once_while_one_holds_the_lock(self):
        with review.lock("me/app") as mine:
            self.assertTrue(mine)
            with review.lock("me/app") as second:
                self.assertFalse(second)
        with review.lock("me/app") as again:
            self.assertTrue(again)

    def test_an_agents_exit_wake_waits_for_the_step_that_holds_the_lock(self):
        import threading

        got = []
        with review.lock("me/app") as mine:
            self.assertTrue(mine)
            waker = threading.Thread(target=lambda: got.append(review.advance("me/app", wait=10)))
            waker.start()
            waker.join(0.3)
            self.assertTrue(waker.is_alive())  # it waits rather than leaving
            review.save("me/app", {**review.begin(CLAIM, FACTS), "phase": "needs-you"})
        waker.join(10)
        self.assertEqual(got[0]["phase"], "needs-you")

    def test_a_run_is_done_when_its_done_file_says_so_or_its_process_is_gone(self):
        done = Path(agents.named("me/app", ".resolver-1.done"))
        run = {"done": str(done), "pid": os.getpid()}
        self.assertEqual(review.finished(run), (False, None))
        done.parent.mkdir(parents=True, exist_ok=True)
        done.write_text("3\n")
        self.assertEqual(review.finished(run), (True, 3))
        done.unlink()
        with mock.patch.object(review.os, "kill", side_effect=ProcessLookupError):
            self.assertEqual(review.finished(run), (True, None))  # exit code unknown, read as done
        with mock.patch.object(review.subprocess, "run", return_value=mock.Mock(returncode=3)):
            self.assertEqual(review.finished({"done": str(done), "unit": "x.service"}), (True, None))
        with mock.patch.object(review.subprocess, "run", return_value=mock.Mock(returncode=0)):
            self.assertEqual(review.finished({"done": str(done), "unit": "x.service"}), (False, None))

    def test_the_wrapper_records_the_exit_then_wakes_the_loop(self):
        done = self.base / "d"
        cmd = review.wrap("exit 7 # a comment", str(done), "me/app", engine="echo")
        out = __import__("subprocess").run(["bash", "-c", cmd], capture_output=True, text=True)
        self.assertEqual((done.read_text().strip(), out.stdout.strip()), ("7", "step me/app"))
        self.assertIn(shlex.quote(str(done)), cmd)


class Prompts(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        patch = mock.patch.dict(os.environ, {"XDG_STATE_HOME": str(self.base / "state"), "XDG_CONFIG_HOME": str(self.base / "config")})
        patch.start()
        self.addCleanup(patch.stop)
        self.facts = agents.Facts("me/app", "main", "main", "u" * 40, ["src/app.ts"], "sync/upstream", 1, "/w", False, "up/app")

    def test_the_resolver_is_told_to_leave_the_pr_a_draft(self):
        text = agents.prompt(self.facts, "Mark it ready with gh pr ready.", review=True)
        self.assertIn("A second agent reviews your merge after you exit. Leave the PR a draft; do not run `gh pr ready`", text)
        self.assertNotIn("A second agent", agents.prompt(self.facts, "x"))

    def test_the_resolvers_later_round_gets_the_findings(self):
        base = agents.prompt(self.facts, "instructions", review=True)
        round2 = review.with_findings(base, 2, "1. src/app.ts lost the fork's banner")
        self.assertTrue(round2.startswith(base.rstrip()))
        self.assertIn("# Review findings (round 2)\n", round2)
        self.assertIn("1. src/app.ts lost the fork's banner", round2)
        self.assertIn("Fix each finding and push to `sync/upstream`", round2)
        round3 = review.with_findings(round2, 3, "1. still")
        self.assertEqual(round3.count("# Review findings"), 1)
        self.assertNotIn("banner", round3)
        reply = review.with_findings(base, 2, "1. x", "/a/me-app.reply.md")
        self.assertIn("Reply file: /a/me-app.reply.md", reply)

    def test_the_first_resolver_is_told_a_reply_without_a_push_goes_to_the_reviewer(self):
        base = agents.prompt(self.facts, "instructions", review=True)
        first = review.with_findings(base, 1, "", "/a/me-app.reply.md")
        self.assertIn(review.FIRST, first)
        self.assertNotIn(review.FIX, first)  # no findings to fix yet
        self.assertIn("Reply file: /a/me-app.reply.md", first)
        again = review.with_findings(first, 1, "", "/a/me-app.reply.md", again=True)
        self.assertEqual((again.count(review.AGAIN), again.count("# Review findings")), (1, 1))
        later = review.with_findings(again, 2, "1. x", "/a/me-app.reply.md")
        self.assertEqual((review.FIRST in later, review.AGAIN in later, review.FIX in later), (False, False, True))

    def test_a_resolver_sent_back_for_its_audit_is_told_why_and_keeps_its_reply(self):
        base = agents.prompt(self.facts, "instructions", review=True)
        back = review.with_findings(base, 1, "", "/a/me-app.reply.md", audit=True)
        self.assertEqual((back.count(review.UNAUDITED), review.AGAIN in back), (1, False))
        self.assertNotIn(review.UNAUDITED, review.with_findings(back, 2, "1. x"))
        Path(review.reply_file("me/app")).parent.mkdir(parents=True, exist_ok=True)
        Path(review.reply_file("me/app")).write_text("why")
        review.resolver_prompt("me/app", base, {**review.begin(CLAIM, FACTS), "round": 1, "unaudited": True})
        self.assertEqual(Path(review.reply_file("me/app")).read_text(), "why")
        review.resolver_prompt("me/app", base, {**review.begin(CLAIM, FACTS), "round": 1})
        self.assertFalse(Path(review.reply_file("me/app")).exists())

    def test_the_reviewer_gets_the_resolvers_answer_to_its_findings(self):
        state = {**review.begin(CLAIM, FACTS), "round": 2, "reviewed": PUSH1, "findings": "1. a.txt lost X", "answer": "1. X is upstream's"}
        text = review.reviewer_prompt("me/app", state, "m" * 40, "/v").split("# Review the merge")[0]
        self.assertIn("# The other agent's answer to them\n\n1. X is upstream's", text)
        self.assertNotIn("answer to them", review.reviewer_prompt("me/app", {**state, "answer": ""}, "m" * 40, "/v"))
        first = review.reviewer_prompt("me/app", {**state, "round": 1, "findings": ""}, "m" * 40, "/v")
        self.assertIn("# The other agent's answer on why it pushed no merge\n\n1. X is upstream's", first)

    def test_the_reviewer_gets_the_resolvers_self_audit_or_none(self):
        state = {**review.begin(CLAIM, FACTS), "round": 1, "reviewed": PUSH1, "audit": "Scope: README only."}
        self.assertIn("# The other agent's self-audit\n\nScope: README only.", review.reviewer_prompt("me/app", state, "m" * 40, "/v"))
        self.assertIn("# The other agent's self-audit\n\n(none)", review.reviewer_prompt("me/app", {**state, "audit": ""}, "m" * 40, "/v"))

    def facts_of(self, conventions=False):
        state = {**review.begin(CLAIM, FACTS), "round": 2, "reviewed": PUSH2, "findings": "1. earlier finding"}
        with mock.patch.object(review.config, "conventions", lambda: conventions):
            return review.reviewer_prompt("me/app", state, "m" * 40, "/v/me-app.verdict.md")

    def test_the_reviewer_gets_the_facts_and_the_review_prompt(self):
        text = self.facts_of()
        for fact in ("me/app", "`main`", "m" * 40, "u" * 40, PUSH2, "src/app.ts", "Review round 2.", "/v/me-app.verdict.md", "1. earlier finding"):
            self.assertIn(fact, text)
        self.assertIn(Path(ROOT / "prompts/review.md").read_text().strip(), text)
        self.assertNotIn("docs/fork.md", text.split("# Review the merge")[0])
        self.assertIn(f"- Merge report: `{ROOT / 'omaintain'} merge-report`", text.split("# Review the merge")[0])
        self.assertIn("First run the merge report command named in the facts above", text.split("# Review the merge")[1])

    def test_a_feature_upstream_took_is_checked_against_its_commit_not_the_old_fork(self):
        text = self.facts_of()
        self.assertNotIn("upstream now does the same thing", text)  # too narrow: it revived old fork defaults
        self.assertIn("check the merge against that commit, not against the fork's old behavior", text)
        self.assertIn("fork behavior, defaults or settings deleted for it are right, not a finding", text)

    def test_the_conventions_check_only_when_on(self):
        line = "The fork keeps a `docs/fork.md` inventory"
        self.assertNotIn(line, self.facts_of())
        self.assertIn(line, self.facts_of(conventions=True))

    def test_the_review_override_is_used_and_reset(self):
        self.assertEqual(agents.instructions_in_use(review=True)[0], "shipped")
        path = agents.edit_instructions(review=True)
        self.assertEqual(Path(path), self.base / "config/omaintain/review.md")
        Path(path).write_text("Review it my way.\n")
        self.assertEqual(agents.instructions(review=True), "Review it my way.\n")
        self.assertIn("Review it my way.", self.facts_of())
        self.assertEqual(agents.instructions_in_use()[0], "shipped")  # the conflict instructions are apart
        agents.reset_instructions(review=True)
        self.assertEqual(agents.instructions_in_use(review=True)[0], "shipped")

    def test_the_reviewers_custom_command_quotes_verdict_and_sha(self):
        cmd = "my-review {prompt} {verdict} {sha} {checkout}"
        self.assertEqual(agents.custom_problem(cmd, review=True), "")
        self.assertIn("is not a placeholder", agents.custom_problem(cmd))  # not the resolver's
        self.assertIn("is not written bare", agents.custom_problem('my-review {prompt} "{verdict}"', review=True))
        preset = agents.Preset(agents.CUSTOM, "the custom command", "", "printf '%s\\n' {prompt} {verdict} {sha} {checkout}")
        facts = self.facts._replace(checkout="/r/it's here")
        line = agents.command(preset, "/p", facts, {"verdict": "/v/$(x).md", "sha": "m" * 40})
        out = __import__("subprocess").run(["bash", "-c", line], capture_output=True, text=True).stdout
        self.assertEqual(out.splitlines(), ["/p", "/v/$(x).md", "m" * 40, "/r/it's here"])


if __name__ == "__main__":
    unittest.main()

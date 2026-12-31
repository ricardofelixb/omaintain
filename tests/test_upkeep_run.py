"""An upkeep run: the rotation over source folders, who is due, the agent's start in a fresh clone, and the step after
the agent that commits, pushes and opens the PR. The rotation, the slot and the step are tested on plain values; the
run end to end on a temp git repo as the remote, with the agent and gh stubbed."""

# pyright: basic

import datetime
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.dont_write_bytecode = True
from engine import agents, config, github, review, upkeep
from support import ROOT, load_entry

UTC = datetime.timezone.utc
T0 = datetime.datetime(2026, 12, 3, 3, 4, tzinfo=UTC)
SLUG = "me/app"
SAYS = "No flaky tests were fixed; the helper in engine/a.py had two copies."
IDENTITY = {
    "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
    "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null",
}  # fmt: skip


def local(*args):
    return datetime.datetime(*args).astimezone()


class Rotation(unittest.TestCase):
    def test_source_takes_each_listed_extension(self):
        for ext in ("py", "js", "jsx", "ts", "tsx", "go", "rs", "swift", "kt", "rb", "PY"):
            self.assertTrue(upkeep.SOURCE.match(f"src/app.{ext}"), ext)
        for name in ("src/app.md", "src/app.json", "src/app.c", "README"):
            self.assertFalse(upkeep.SOURCE.match(name), name)

    def test_source_leaves_out_tests_vendor_docs_build_output_declarations_and_minified(self):
        for name in (
            "src/app.test.ts", "src/test_app.py", "spec/app.rb", "src/app.spec.js", "src/generated/api.ts", "vendor/x/y.go",
            "db/migrations/001.py", "docs/gen.py", "doc/gen.py", "dist/app.js", "build/app.js", "node_modules/x/i.js",
            "src/types.d.ts", "src/app.min.js", "src/Tests/App.swift",
        ):  # fmt: skip
            self.assertFalse(upkeep.SOURCE.match(name), name)
        self.assertTrue(upkeep.SOURCE.match("src/distance.ts"))  # dist/ is a folder, not a prefix

    def test_folders_are_sorted_and_unique_with_the_root_as_a_dot(self):
        files = ["web/b.ts", "app.py", "engine/z.py", "engine/a.py", "web/deep/c.ts", "readme.md", "src/x.test.ts"]
        self.assertEqual(upkeep.folders(files), [".", "engine", "web", "web/deep"])
        self.assertEqual(upkeep.folders(["readme.md"]), [])

    def test_the_next_folder_in_turn_wraps_to_the_first(self):
        names = [".", "engine", "web"]
        self.assertEqual(upkeep.pick(names, ""), ".")  # no run yet
        self.assertEqual(upkeep.pick(names, "."), "engine")
        self.assertEqual(upkeep.pick(names, "engine"), "web")
        self.assertEqual(upkeep.pick(names, "web"), ".")  # wrap
        self.assertEqual(upkeep.pick(names, "gone"), "web")  # a removed folder is skipped
        self.assertEqual(upkeep.pick(names, "zzz"), ".")

    def test_the_pass_is_todays_maintain_text_with_the_folder_put_in_and_the_bug_fix_exception(self):
        today = (
            "Start from the folder `{}`: look over the files directly in it (subfolders get their own turn), pick the one or "
            "two spots most worth simplifying, and simplify them and the code they connect to (what they import, what calls "
            "them, and sibling files with the same patterns). Delete dead code and needless abstractions, merge duplication, cut "
            "lines, and remove clear waste such as repeated work and needless database queries or API calls. Keep the PR "
            "focused on those spots and make no comment-only cuts. No behavior change. The code must not grow. Only a bug "
            "fix and its test, as the rules above say, may do either. If nothing is worth changing, change nothing."
        )
        self.assertEqual(upkeep.PASSES["simplify"], today)
        self.assertEqual(upkeep.MAINTAIN, today)

    def test_the_prompt_is_the_unattended_rules_then_the_pass_for_the_folder(self):
        rules = (ROOT / "prompts" / "upkeep.md").read_text()
        told = upkeep.prompt("simplify", "engine", guide="")
        self.assertTrue(told.startswith(rules.rstrip()))
        self.assertIn(upkeep.PASSES["simplify"].replace("{}", "engine"), told)
        self.assertIn("# Pull request format", told)
        self.assertIn("refactor(engine):", told)
        for rule in ("Nobody", "$OMAINTAIN_SUMMARY", "$TMPDIR", "72 characters", "no commit"):
            self.assertIn(rule.lower(), rules.lower())


class Due(unittest.TestCase):
    DAYS = {"weekdays": ["monday", "thursday"], "hour": 3}

    def test_the_slot_is_the_latest_chosen_weekday_and_hour_at_or_before_now(self):
        for at, slot in (
            (local(2026, 12, 3, 2), local(2026, 11, 30, 3)),  # Thursday before the hour: Monday's
            (local(2026, 12, 3, 3), local(2026, 12, 3, 3)),  # at the hour: now
            (local(2026, 12, 3, 12), local(2026, 12, 3, 3)),
            (local(2026, 12, 6, 12), local(2026, 12, 3, 3)),  # Sunday: Thursday's
            (local(2026, 12, 7, 2, 59), local(2026, 12, 3, 3)),  # Monday before the hour
        ):
            self.assertEqual(upkeep.slot(at, self.DAYS), slot, at)

    def test_the_slot_reads_the_configs_schedule_unless_given(self):
        with tempfile.TemporaryDirectory() as temp, mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": temp}):
            self.assertEqual(upkeep.slot(local(2026, 12, 3, 12)), local(2026, 12, 3, 3))

    def test_a_repo_is_due_when_not_serviced_since_the_slot(self):
        slot = local(2026, 12, 3, 3)
        before, after = (slot - datetime.timedelta(minutes=1)).isoformat(), (slot + datetime.timedelta(minutes=1)).isoformat()
        self.assertTrue(upkeep.due(None, slot))
        self.assertTrue(upkeep.due({"serviced": before}, slot))
        self.assertTrue(upkeep.due({"serviced": "garbage"}, slot))
        self.assertFalse(upkeep.due({"serviced": after}, slot))
        self.assertFalse(upkeep.due({"serviced": slot.isoformat()}, slot))


def implementing(**more):
    return {
        "pass": "simplify", "folder": "engine", "started": T0.isoformat(), "serviced": T0.isoformat(), "phase": "implementing",
        "branch": "omaintain/upkeep-20261203-0304", "base": "b" * 40, "default": "main", "pr": None, "reason": "", "log": "/x.log",
        "at": T0.isoformat(), "run": {"log": "/x.log"}, **more,
    }  # fmt: skip


def seen(**more):
    return {"done": True, "code": 0, "log": "", "audit": "checked", "changed": True, "error": "", "merge": False, **more}


class Step(unittest.TestCase):
    LATER = T0 + datetime.timedelta(minutes=30)

    def test_an_agent_still_running_changes_nothing(self):
        state, actions = upkeep.step(implementing(), seen(done=False, code=None), self.LATER)
        self.assertEqual((state, actions), (implementing(), []))

    def test_an_agent_that_crashed_needs_you_in_one_sentence_and_pushes_nothing(self):
        log = (
            "ls: cannot access 'node_modules': No such file or directory\n"
            "[session] claude-opus · cwd /home/me/upkeep/me.app/clone · session_id 0f3a\n"
            "[assistant] Error: the build broke\n[result ERROR] success · 14 turns · $0.7636 · 55.4s\n"
        )
        state, actions = upkeep.step(implementing(), seen(code=1, log=log), self.LATER)
        self.assertEqual((state["phase"], actions, state["reason"]), ("needs-you", [], "the agent stopped with an error"))
        self.assertEqual(state["at"], self.LATER.isoformat(timespec="seconds"))

    def test_an_agent_out_of_its_usage_needs_you_until_its_limit_resets(self):
        log = (
            "[session] claude-opus · cwd /home/me/upkeep/me.app/clone · session_id 0f3a\n"
            "[assistant] You've hit your 5-hour limit · resets 9:10pm (UTC)\n[result ERROR] success · 14 turns · $0.7636 · 55.4s\n"
        )
        state, _ = upkeep.step(implementing(), seen(code=1, log=log), self.LATER)
        self.assertEqual(state["reason"], "Claude hit its usage limit, resets 9:10pm")

    LIMIT = "[assistant] You've hit your 5-hour limit · resets 7:20am (UTC)\n[result ERROR] error · 1 turns\n"
    RESET = datetime.datetime(2026, 12, 3, 7, 20, tzinfo=UTC)

    def test_a_run_stopped_by_a_usage_limit_starts_again_on_the_first_step_past_its_reset(self):
        for phase, do in (("implementing", "implement"), ("reviewing", "review"), ("fixing", "fix"), ("fixing-ci", "ci-fix")):
            stopped, _ = upkeep.step(implementing(phase=phase, launches=1), seen(code=1, log=self.LIMIT), self.LATER)
            self.assertEqual((stopped["phase"], stopped["reason"]), ("needs-you", "Claude hit its usage limit, resets 7:20am"))
            self.assertEqual(upkeep.step(stopped, {"done": True}, self.RESET - datetime.timedelta(minutes=1)), (stopped, []))
            again, actions = upkeep.step(stopped, {"done": True}, self.RESET)
            self.assertEqual((again["phase"], again["reason"], [a["do"] for a in actions]), (phase, "", [do]), phase)
            self.assertNotIn("retry", again)
            spent, actions = upkeep.step({**stopped, "launches": upkeep.MAX_LAUNCHES, "ci_launches": upkeep.MAX_LAUNCHES}, {"done": True}, self.RESET)
            self.assertEqual((spent["phase"], spent["reason"], actions), ("needs-you", upkeep.LIMIT, []))  # it counts as a launch

    def test_a_usage_limit_seen_after_its_reset_starts_again_at_once(self):
        ended = datetime.datetime(2026, 12, 3, 7, 6, tzinfo=UTC)  # its wake was lost: the 08:00 run sees it
        said = seen(code=1, log=self.LIMIT, ended=ended.timestamp())
        again, actions = upkeep.step(implementing(launches=1), said, ended + datetime.timedelta(minutes=54))
        self.assertEqual((again["phase"], [a["do"] for a in actions]), ("implementing", ["implement"]))

    def test_a_usage_limit_without_a_reset_time_starts_again_on_the_next_hourly_run(self):
        stopped, _ = upkeep.step(implementing(), seen(code=1, log="Claude AI usage limit reached|1764738600\n"), self.LATER)
        self.assertEqual(upkeep.step(stopped, {"done": True}, self.LATER), (stopped, []))
        again, actions = upkeep.step(stopped, {"done": True}, self.LATER + datetime.timedelta(hours=1))
        self.assertEqual((again["phase"], [a["do"] for a in actions]), ("implementing", ["implement"]))

    def test_a_usage_limit_without_a_reset_time_retries_on_first_sighting_if_the_wake_was_lost(self):
        ended = self.LATER
        said = seen(code=1, log="Claude AI usage limit reached|1764738600\n", ended=ended.timestamp())
        again, actions = upkeep.step(implementing(), said, ended + datetime.timedelta(hours=1))
        self.assertEqual((again["phase"], [a["do"] for a in actions]), ("implementing", ["implement"]))

    def test_an_agent_with_no_exit_code_counts_as_crashed(self):
        state, actions = upkeep.step(implementing(), seen(code=None), self.LATER)
        self.assertEqual((state["phase"], actions), ("needs-you", []))

    def test_a_git_error_needs_you_with_its_message(self):
        state, actions = upkeep.step(implementing(), seen(error="git status failed (exit 128): not a repository"), self.LATER)
        self.assertEqual((state["phase"], actions, state["reason"]), ("needs-you", [], "git status failed (exit 128)"))

    def test_no_change_is_nothing_with_no_pr(self):
        state, actions = upkeep.step(implementing(), seen(changed=False), self.LATER)
        self.assertEqual((state["phase"], actions, state["pr"]), ("nothing", [], None))
        self.assertEqual(state["reason"], "nothing to change in engine")

    def test_a_change_goes_to_review_and_is_not_published(self):
        state, actions = upkeep.step(implementing(launches=1), seen(), self.LATER)
        self.assertEqual((state["phase"], actions), ("reviewing", [{"do": "review"}]))

    def test_a_change_with_no_self_audit_goes_back_once_before_the_first_review(self):
        said = seen(audit="", log="[tool result] AUDIT: an old checklist\n[assistant] Done.\n")  # its output is no audit
        state, actions = upkeep.step(implementing(launches=1), said, self.LATER)
        self.assertEqual((state["phase"], actions, state["sent"]), ("implementing", [{"do": "again"}], ["audit"]))
        state, actions = upkeep.step(state, seen(audit=""), self.LATER)
        self.assertEqual((state["phase"], actions), ("reviewing", [{"do": "review"}]))
        fixed = implementing(phase="fixing", launches=3, reviewed="c" * 40)
        self.assertEqual(upkeep.step(fixed, seen(audit=""), self.LATER)[1], [{"do": "review"}])  # reviewed once: no gate
        state, actions = upkeep.step(implementing(launches=upkeep.MAX_LAUNCHES), seen(audit=""), self.LATER)
        self.assertEqual((state["phase"], state["reason"]), ("needs-you", upkeep.LIMIT))

    def test_a_bug_fix_without_a_test_only_commit_first_goes_back_once(self):
        bug = seen(summary="Fix the folder pick\n\nBUG(last-folder): the last folder was skipped", tests_first=False)
        state, actions = upkeep.step(implementing(launches=1), bug, self.LATER)
        self.assertEqual((state["phase"], actions, state["sent"]), ("implementing", [{"do": "again"}], ["tests"]))
        self.assertEqual(upkeep.step(state, bug, self.LATER)[1], [{"do": "review"}])
        fixing = implementing(phase="fixing", launches=3, reviewed="c" * 40, bugs=["last-folder"])
        self.assertEqual(upkeep.step(fixing, bug, self.LATER)[1], [{"do": "review"}])  # the bug the review saw
        reworded = {**bug, "summary": "Fix the folder pick\n\nBUG(last-folder): the final folder was skipped"}
        self.assertEqual(upkeep.step(fixing, reworded, self.LATER)[1], [{"do": "review"}])  # the same bug, said anew
        replaced = {**bug, "summary": "Fix the folder pick\n\nBUG(twice): the first folder ran twice"}
        self.assertEqual(upkeep.step(fixing, replaced, self.LATER)[1], [{"do": "again"}])  # one bug fix swapped for another
        more = {**bug, "summary": bug["summary"] + "\nBUG(twice): the first folder ran twice"}
        self.assertEqual(upkeep.step(fixing, more, self.LATER)[1], [{"do": "again"}])  # a fix round's new bug fix
        self.assertEqual(upkeep.step(implementing(launches=1), {**bug, "tests_first": True}, self.LATER)[1], [{"do": "review"}])
        self.assertEqual(upkeep.step(implementing(launches=1), seen(summary="Merge two helpers"), self.LATER)[1], [{"do": "review"}])

    def test_a_clean_verdict_publishes_a_draft_when_merge_is_off_and_open_when_on(self):
        clean = seen(verdict="VERDICT: clean\n")
        state, actions = upkeep.step(implementing(phase="reviewing", launches=2), clean, self.LATER)
        self.assertEqual((state["phase"], actions), ("draft", [{"do": "publish", "draft": True}]))
        state, actions = upkeep.step(implementing(phase="reviewing", launches=2), {**clean, "merge": True}, self.LATER)
        self.assertEqual((state["phase"], actions), ("checks", [{"do": "publish", "draft": False}]))

    def test_the_given_state_is_left_as_it_is(self):
        held = implementing()
        upkeep.step(held, seen(code=1), self.LATER)
        self.assertEqual(held, implementing())

    def test_a_state_that_is_not_implementing_is_left_alone(self):
        held = implementing(phase="draft")
        self.assertEqual(upkeep.step(held, seen(code=1), self.LATER), (held, []))


class Remote(unittest.TestCase):
    """A bare repo as the remote, the engine's own state under a temp folder, gh and the agent's process stubbed."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.remote = self.base / "remote.git"
        env = {"TZ": "UTC", "HOME": str(self.base), "XDG_CONFIG_HOME": str(self.base / "config"), "XDG_STATE_HOME": str(self.base / "state"), **IDENTITY}
        patch = mock.patch.dict(os.environ, env)
        patch.start()
        time.tzset()  # the slot is read on the wall clock
        self.addCleanup(time.tzset)
        self.addCleanup(patch.stop)
        self.git(self.base, "init", "-q", "--bare", "-b", "main", str(self.remote))
        self.git(self.remote, "config", "uploadpack.allowFilter", "true")
        work = self.base / "work"
        self.git(self.base, "init", "-q", "-b", "main", str(work))
        for name in ("app.py", "engine/a.py", "web/b.ts", "README.md", "tests/t.py"):
            (work / name).parent.mkdir(parents=True, exist_ok=True)
            (work / name).write_text("x = 1\n")
        self.git(work, "add", "-A")
        self.git(work, "commit", "-q", "-m", "first")
        self.git(work, "push", "-q", str(self.remote), "main")
        self.gh_calls, self.gh_answer, self.starts, self.said = [], (0, f"https://github.com/{SLUG}/pull/12"), [], []
        self.viewed = (1, "gh: no network")  # what `gh pr view` says of the PR: a read that fails, until a test says otherwise
        for target, name, stand_in in (
            (github, "remote_url", lambda slug: f"file://{self.remote}"),
            (github, "gh", self.gh),
            (agents, "installed", lambda: []),
        ):
            patch = mock.patch.object(target, name, stand_in)
            patch.start()
            self.addCleanup(patch.stop)
        patch = mock.patch.object(upkeep, "spawn", self.spawn)  # the reviewer and the fixer start through advance
        patch.start()
        self.addCleanup(patch.stop)
        config.set_upkeep_enabled(SLUG, True)
        config.set_upkeep_agent({"custom": "sh {prompt}", "model": "m1", "effort": "high"})

    def git(self, where, *args):
        done = subprocess.run(["git", "-C", str(where), *args], capture_output=True, text=True, check=False)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.strip()

    def gh(self, slug, *args, json_out=False):
        if args[:2] == ("pr", "view"):
            return self.viewed
        self.gh_calls.append((slug, args, Path(args[args.index("--body-file") + 1]).read_text() if "--body-file" in args else None))
        return self.gh_answer

    def spawn(self, argv, **kwargs):
        self.starts.append((argv, kwargs))
        return mock.Mock(pid=os.getpid())

    def say(self, line):
        self.said.append(line)

    def tend(self, at=T0, **kwargs):
        return upkeep.tend(self.say, spawn=self.spawn, clock=lambda: at, **kwargs)

    def finish(self, code=0, edit=True, summary=SAYS, log="done\n", slug=SLUG, audit="Checked the diff.\n"):
        """What the agent leaves: edits in its clone, a summary, its self-audit, a log and its exit code, as its wrapper
        writes it."""
        state = upkeep.load(slug)
        if edit:
            for name in ("engine/a.py", "engine/new.py"):
                (Path(upkeep.clone_path(slug)) / name).write_text("y = 2\n")
        if summary is not None:
            Path(upkeep.named(slug, "summary.md")).write_text(summary)
        if audit is not None:
            Path(upkeep.named(slug, "audit.md")).write_text(audit)
        with open(state["run"]["log"], "a") as out:  # each run adds to the run's one log
            out.write(log)
        Path(state["run"]["done"]).write_text(f"{code}\n")
        ended = (T0 + datetime.timedelta(minutes=20)).timestamp()  # on the test's clock, which a usage limit's reset reads
        os.utime(state["run"]["done"], (ended, ended))

    def review_ends(self, verdict="VERDICT: clean\n", code=0, log="done\n", slug=SLUG):
        """What the reviewer leaves: its verdict file (none when `verdict` is None), a log and its exit code."""
        state = upkeep.load(slug)
        if verdict is not None:
            Path(state["verdict"]).write_text(verdict)
        with open(state["run"]["log"], "a") as out:  # each run adds to the run's one log
            out.write(log)
        Path(state["run"]["done"]).write_text(f"{code}\n")

    def remote_branches(self):
        return self.git(self.remote, "for-each-ref", "--format=%(refname:short)", "refs/heads/").split()


class Run(Remote):
    def test_a_run_starts_the_agent_in_a_fresh_clone_on_a_new_branch_with_the_first_folder(self):
        self.assertEqual(self.tend(), [])
        state = upkeep.load(SLUG)
        self.assertEqual((state["phase"], state["folder"], state["pass"]), ("implementing", ".", "simplify"))
        self.assertEqual((state["branch"], state["serviced"], state["started"]), ("omaintain/upkeep-20261203-0304", T0.isoformat(timespec="seconds"), T0.isoformat(timespec="seconds")))
        clone = Path(upkeep.clone_path(SLUG))
        self.assertEqual(clone, self.base / "state/omaintain/upkeep/me.app/clone")
        self.assertEqual(self.git(clone, "rev-parse", "--abbrev-ref", "HEAD"), state["branch"])
        self.assertEqual(self.git(clone, "rev-parse", "HEAD"), state["base"])
        self.assertEqual(self.git(clone, "config", "--get-all", "remote.origin.partialclonefilter"), "blob:none")
        self.assertIn("!gh auth git-credential", self.git(clone, "config", "--local", "--get-all", "credential.helper"))
        (argv, kwargs), = self.starts
        self.assertEqual(kwargs["cwd"], str(clone))
        self.assertIn("sh \"${__ofm_prompt_0}\"", argv[-1])
        self.assertEqual(kwargs["env"]["OMAINTAIN_SUMMARY"], str(self.base / "state/omaintain/upkeep/me.app/summary.md"))
        self.assertEqual(kwargs["env"]["OMAINTAIN_AUDIT"], str(self.base / "state/omaintain/upkeep/me.app/audit.md"))
        self.assertEqual(kwargs["env"]["TMPDIR"], str(self.base / "state/omaintain/upkeep/me.app/tmp"))
        self.assertNotIn("CI", kwargs["env"])
        prompt = Path(argv[-1].split("__ofm_prompt_0=")[1].split("; ")[0].strip("'")).read_text()
        self.assertIn("Start from the folder `.`", prompt)
        self.assertTrue(state["log"].startswith(str(self.base / "state/omaintain/upkeep/me.app/run-20261203-")))
        self.assertTrue(state["log"].endswith(".log"))
        self.assertEqual(state["run"]["pid"], os.getpid())
        self.assertIn(f"upkeep {SLUG}: started on .", self.said)
        # the agent's exit wakes this run's step, on this machine
        after = argv[argv.index("--after") + 1]
        self.assertIn("--here upkeep step", after)
        self.assertIn("me/app", after)

    def test_the_custom_agent_gets_its_placeholders(self):
        config.set_upkeep_agent({"custom": "my-agent {fork} {branch} {model} {effort} {upstream} {pr} {files} {checkout} {prompt}", "model": "m1", "effort": "high"})
        self.tend()
        text = self.starts[0][0][-1]
        for name in ("fork", "branch", "model", "effort", "checkout", "prompt"):
            self.assertIn(f"__ofm_{name}_0=", text)
        self.assertIn("__ofm_model_0=m1; ", text)
        self.assertIn("__ofm_upstream_0=''; ", text)
        self.assertIn("__ofm_pr_0=''; ", text)

    def test_each_run_takes_the_next_folder_in_turn_and_then_wraps(self):
        folders = []
        for day in range(4):
            at = T0 + datetime.timedelta(days=7 * day)
            self.tend(at)
            folders.append(upkeep.load(SLUG)["folder"])
            self.finish(edit=False)
            upkeep.advance(SLUG, self.say, clock=lambda at=at: at)
            self.assertEqual(upkeep.load(SLUG)["phase"], "nothing")
        self.assertEqual(folders, [".", "engine", "web", "."])

    def test_the_sweep_of_an_old_done_file_frees_the_agent_slot_its_ended_agent_held(self):
        self.tend()
        self.finish(edit=False)
        done = upkeep.load(SLUG)["run"]["done"]
        upkeep.advance(SLUG, self.say, clock=lambda: T0)  # nothing to publish: the loop is over
        old = time.time() - agents.KEPT - 60
        os.utime(done, (old, old))  # its agent ended long ago; its pid, this process's, still lives
        self.assertEqual(json.loads(Path(review.active_path()).read_text())["done"], done)
        upkeep.sweep(T0)
        self.assertFalse(os.path.exists(done))
        with review.agent_slot() as free:
            self.assertTrue(free)

    def test_a_removed_last_folder_does_not_break_the_turn(self):
        self.tend()
        self.finish(edit=False)
        upkeep.advance(SLUG, self.say, clock=lambda: T0)
        state = upkeep.load(SLUG)
        upkeep.save(SLUG, {**state, "folder": "engine-gone"})  # sorts after "engine", before "web"
        self.tend(T0 + datetime.timedelta(days=7))
        self.assertEqual(upkeep.load(SLUG)["folder"], "web")

    def test_one_due_repo_starts_per_tick_in_slug_order(self):
        for slug in ("me/zeta", "me/beta"):
            config.set_upkeep_enabled(slug, True)
        self.tend()
        self.assertEqual([slug for slug in ("me/app", "me/beta", "me/zeta") if upkeep.load(slug)], ["me/app"])
        self.tend(T0 + datetime.timedelta(minutes=60))  # the agent still runs: its slot is taken
        self.assertEqual(len(self.starts), 1)
        self.assertIn("upkeep: waiting for the agent", self.said)
        self.finish()
        upkeep.advance(SLUG, self.say, clock=lambda: T0)
        self.tend(T0 + datetime.timedelta(minutes=90))  # the reviewer runs on the slot
        self.assertEqual(len(self.starts), 2)
        self.assertIsNone(upkeep.load("me/beta"))
        self.review_ends()
        upkeep.advance(SLUG, self.say, clock=lambda: T0)
        self.tend(T0 + datetime.timedelta(minutes=120))
        self.assertEqual((len(self.starts), upkeep.load("me/beta")["phase"], upkeep.load("me/zeta")), (3, "implementing", None))

    def test_a_repo_serviced_since_the_slot_is_not_due_and_one_switched_off_never_is(self):
        self.tend()
        self.finish(edit=False)
        upkeep.advance(SLUG, self.say, clock=lambda: T0)
        self.tend(T0 + datetime.timedelta(hours=5))
        self.assertEqual(len(self.starts), 1)
        config.set_upkeep_enabled(SLUG, False)
        self.tend(T0 + datetime.timedelta(days=7))
        self.assertEqual(len(self.starts), 1)

    def test_a_repo_whose_loop_is_active_is_not_started_again_even_with_now(self):
        self.tend()
        self.tend(T0 + datetime.timedelta(days=7), only=SLUG, force=True)
        self.assertEqual(len(self.starts), 1)
        self.assertEqual(upkeep.load(SLUG)["phase"], "implementing")

    def test_now_starts_a_repo_that_is_not_due_and_only_one_that_is_switched_on(self):
        self.tend()
        self.finish(edit=False)
        upkeep.advance(SLUG, self.say, clock=lambda: T0)
        self.tend(T0 + datetime.timedelta(hours=5), only=SLUG)  # named, but not due
        self.assertEqual(len(self.starts), 1)
        self.tend(T0 + datetime.timedelta(hours=5), only=SLUG, force=True)
        self.assertEqual(len(self.starts), 2)
        warned = self.tend(T0, only="me/other", force=True)
        self.assertEqual(warned, ["me/other: not switched on"])

    def test_a_run_whose_wake_was_lost_is_stepped_by_the_next_tick(self):
        self.tend()
        self.finish()
        self.tend(T0 + datetime.timedelta(hours=1))  # the agent ended, its wake was lost: this tick steps it
        self.assertEqual(upkeep.load(SLUG)["phase"], "reviewing")
        self.assertEqual(len(self.starts), 2)  # the agent's, then the reviewer's

    def test_a_failed_start_still_counts_as_the_turn_and_keeps_the_rotation(self):
        self.tend()
        self.finish(edit=False)
        upkeep.advance(SLUG, self.say, clock=lambda: T0)
        shutil_target = self.remote
        self.remote = self.base / "missing.git"  # the clone fails
        at = T0 + datetime.timedelta(days=7)
        warned = self.tend(at)
        state = upkeep.load(SLUG)
        self.assertEqual((state["phase"], state["folder"], state["serviced"]), ("needs-you", ".", at.isoformat(timespec="seconds")))
        self.assertIn("git clone failed", state["reason"])
        self.assertIn("missing.git", Path(state["log"]).read_text())  # the clone's own words: in the run's log, made for it
        self.assertEqual(warned, [f"upkeep {SLUG}: {state['reason']}"])
        self.remote = shutil_target
        self.tend(at + datetime.timedelta(hours=1))  # not due again before the next slot
        self.assertEqual(len(self.starts), 1)

    def test_a_repo_with_no_source_files_stops_with_the_reason(self):
        work = self.base / "work"
        self.git(work, "rm", "-q", "-r", "app.py", "engine", "web")
        self.git(work, "commit", "-q", "-m", "drop")
        self.git(work, "push", "-q", str(self.remote), "main")
        self.tend()
        state = upkeep.load(SLUG)
        self.assertEqual((state["phase"], state["reason"], self.starts), ("needs-you", "no source files to upkeep", []))

    @mock.patch("engine.notify.thread_id", return_value="dm")
    @mock.patch("engine.notify.alma", return_value="")
    def test_no_agent_installed_needs_you(self, alma, _thread):
        config.set_upkeep_agent({})
        self.tend()
        self.tend(T0 + datetime.timedelta(hours=1))
        self.assertEqual((upkeep.load(SLUG)["phase"], upkeep.load(SLUG)["reason"]), ("needs-you", "no agent is installed"))
        alma.assert_called_once_with("thread", "notify", "dm", f"{SLUG}: Upkeep needs you\n\nno agent is installed")


class After(Remote):
    """The step after the agent, with git and gh working and the agent's change in the clone."""

    def start(self):
        self.tend()
        self.assertEqual(upkeep.load(SLUG)["phase"], "implementing")
        self.starts.clear()

    def advance(self, at=T0 + datetime.timedelta(minutes=30)):
        return upkeep.advance(SLUG, self.say, clock=lambda: at)

    def reviewed(self, at=T0 + datetime.timedelta(minutes=30)):
        """The step after the agent and, when it started the reviewer, the step after a reviewer that finds it clean."""
        state = self.advance(at)
        if state and state["phase"] == "reviewing":
            self.review_ends()
            state = self.advance(at)
        return state

    def test_the_agent_changed_files_so_the_engine_commits_pushes_and_opens_a_draft_pr_with_the_summary(self):
        self.start()
        self.finish()
        state = self.reviewed()
        self.assertEqual((state["phase"], state["pr"]), ("draft", {"number": 12, "url": f"https://github.com/{SLUG}/pull/12"}))
        branch = state["branch"]
        self.assertEqual(self.remote_branches(), ["main", branch])
        expected_title = upkeep.title_of(SAYS, ".")
        self.assertEqual(self.git(self.remote, "log", "-1", "--format=%s", branch), expected_title)
        self.assertEqual(self.git(self.remote, "diff", "--name-only", f"main..{branch}").split(), ["engine/a.py", "engine/new.py"])
        (slug, args, body), = self.gh_calls
        self.assertEqual((slug, args[:2]), (SLUG, ("pr", "create")))
        self.assertIn("--draft", args)
        self.assertEqual(args[args.index("--head") + 1], branch)
        self.assertEqual(args[args.index("--base") + 1], "main")
        self.assertEqual(args[args.index("--title") + 1], expected_title)
        self.assertTrue(body.startswith("## What\n\n" + expected_title))
        self.assertIn("An Omaintain upkeep run made this change from folder `.`", body)
        line = f"Reviewed by the custom command m1, high effort, in {state['launches']} rounds: clean."
        self.assertEqual(body.splitlines()[-3:-1], [line, ""])  # one line, before the closing
        self.assertEqual(upkeep.load(SLUG), state)
        self.assertFalse(os.path.exists(upkeep.tmp_dir(SLUG)))  # the run's scratch is gone with the agent
        self.assertFalse(os.path.lexists(upkeep.clone_path(SLUG)))  # a draft ends the loop: its checkout is let go
        self.assertTrue(any("draft" in line for line in self.said))

    def test_with_merge_on_the_pr_opens_ready(self):
        config.set_upkeep_merge(SLUG, True)
        self.start()
        self.finish(summary="Merge two helpers\n\nThey were copies.\n")
        state = self.reviewed()
        self.assertEqual(state["phase"], "checks")  # ready, and waiting for its checks
        self.assertNotIn("--draft", self.gh_calls[0][1])
        self.assertEqual(self.gh_calls[0][1][self.gh_calls[0][1].index("--title") + 1], "refactor: merge two helpers")
        self.assertEqual(self.git(self.remote, "log", "-1", "--format=%s", state["branch"]), "refactor: merge two helpers")
        self.assertNotIn("Merge two helpers", self.gh_calls[0][2])
        self.assertTrue(self.gh_calls[0][2].startswith("## What\n\nThey were copies.\n"))

    def test_a_long_first_line_is_cut_to_72_characters_and_no_summary_names_the_folder(self):
        self.start()
        self.finish(summary="x" * 100 + "\nmore")
        self.assertEqual(len(self.git(self.remote, "log", "-1", "--format=%s", self.reviewed()["branch"])), 72)

    def test_no_summary_gives_the_subject_simplify_folder(self):
        self.start()
        self.finish(summary=None)
        state = self.reviewed()
        self.assertEqual(self.git(self.remote, "log", "-1", "--format=%s", state["branch"]), "refactor: simplify root")
        self.assertEqual(self.gh_calls[0][1][self.gh_calls[0][1].index("--title") + 1], "refactor: simplify root")
        self.assertIn("## What\n\nrefactor: simplify root", self.gh_calls[0][2])

    def test_prompt_uses_repo_pr_template_when_present_else_skill_else_default(self):
        work = self.base / "work"
        tpl = work / ".github/PULL_REQUEST_TEMPLATE.md"
        tpl.parent.mkdir(parents=True, exist_ok=True)
        tpl.write_text("## Qué cambia\n\n<!-- comment -->\n")
        self.git(work, "add", "-A")
        self.git(work, "commit", "-q", "-m", "add pr template")
        self.git(work, "push", "-q", str(self.remote), "main")
        self.tend()
        argv, _ = self.starts[0]
        prompt_text = Path(argv[-1].split("__ofm_prompt_0=")[1].split("; ")[0].strip("'")).read_text()
        self.assertIn(".github/PULL_REQUEST_TEMPLATE.md", prompt_text)
        self.assertIn("## Qué cambia", prompt_text)

        skill = self.base / ".agents/skills/pr-descriptions/SKILL.md"
        skill.parent.mkdir(parents=True, exist_ok=True)
        skill.write_text("---\nname: pr-descriptions\n---\n\n# Global PR Guide\n")
        with_skill = upkeep.prompt("simplify", "engine", template=None)
        self.assertIn("# Global PR Guide", with_skill)

        skill.unlink()
        with_default = upkeep.prompt("simplify", "engine", template=None)
        self.assertIn("## What to check", with_default)

    def test_publish_separates_conventional_title_from_body_and_falls_back_when_single_line(self):
        self.start()
        summary = "refactor(engine): merge duplicate helpers\n\n## What\nMerged two copies.\n\n## Verified\nRan unittest.\n"
        self.finish(summary=summary)
        state = self.reviewed()
        (_, args, body), = self.gh_calls
        self.assertEqual(args[args.index("--title") + 1], "refactor(engine): merge duplicate helpers")
        self.assertNotIn("refactor(engine): merge duplicate helpers", body)
        self.assertTrue(body.startswith("## What\nMerged two copies.\n\n## Verified\nRan unittest.\n\n"))
        self.assertIn("An Omaintain upkeep run made this change from folder `.`", body)
        self.assertEqual(state["pr"]["number"], 12)

    def test_publish_reformats_plain_prose_body_into_repo_pr_template(self):
        work = self.base / "work"
        tpl = work / ".github/PULL_REQUEST_TEMPLATE.md"
        tpl.parent.mkdir(parents=True, exist_ok=True)
        tpl.write_text("## Qué cambia\n\n## Por qué\n\nCloses BAN-\n\n## Qué revisar\n\n## Cómo se probó\n")
        self.git(work, "add", "-A")
        self.git(work, "commit", "-q", "-m", "add pr template")
        self.git(work, "push", "-q", str(self.remote), "main")
        self.start()
        self.finish(summary="refactor(engine): merge helpers\n\nThey were duplicated.\n")
        self.reviewed()
        (_, _, body), = self.gh_calls
        for heading in ("## Qué cambia", "## Por qué", "## Qué revisar", "## Cómo se probó"):
            self.assertIn(heading, body)
        self.assertIn("They were duplicated.", body)
        self.assertNotIn("Closes BAN-", body)

    def test_publish_omitting_what_changed_uses_title_without_duplicating_headings(self):
        work = self.base / "work"
        tpl = work / ".github/PULL_REQUEST_TEMPLATE.md"
        tpl.parent.mkdir(parents=True, exist_ok=True)
        tpl.write_text("## What changed\n\n## Why\n\n## How you tested it\n")
        self.git(work, "add", "-A")
        self.git(work, "commit", "-q", "-m", "add ovis template")
        self.git(work, "push", "-q", str(self.remote), "main")
        self.start()
        self.finish(summary="refactor(engine): trim helper\n\n## Why\nDead code.\n\n## How you tested it\nRan tests.\n")
        self.reviewed()
        (_, _, body), = self.gh_calls
        _, _, after_what = body.partition("## What changed\n\n")
        what_section = after_what.split("\n\n## ", 1)[0]
        self.assertEqual(what_section, "refactor(engine): trim helper")
        self.assertEqual(body.count("Dead code."), 1)

    def test_an_agent_that_committed_itself_still_gets_its_work_pushed(self):
        self.start()
        clone = upkeep.clone_path(SLUG)
        (Path(clone) / "engine/a.py").write_text("z = 3\n")
        self.git(clone, "commit", "-q", "-a", "-m", "agent made this")
        self.finish(edit=False)
        state = self.reviewed()
        self.assertEqual(state["phase"], "draft")
        self.assertEqual(self.git(self.remote, "diff", "--name-only", f"main..{state['branch']}").split(), ["engine/a.py"])

    def test_a_bug_fix_with_its_test_committed_alone_first_goes_to_review(self):
        self.start()
        clone = upkeep.clone_path(SLUG)
        (Path(clone) / "tests/t.py").write_text("assert pick() == 'last'\n")
        self.git(clone, "commit", "-q", "-m", "test: the last folder", "--", "tests/t.py")
        self.finish(summary="Fix the pick\n\nBUG(last-folder): the last folder was skipped\n")
        self.assertEqual(self.advance()["phase"], "reviewing")
        self.assertEqual(self.git(clone, "log", "--format=%s", "main..HEAD").splitlines(), ["fix: fix the pick", "test: the last folder"])
        self.assertIn("# The agent's self-audit\n\nChecked the diff.", (Path(upkeep.tmp_dir(SLUG)) / "prompt.md").read_text())

    def test_a_fix_round_that_rewords_its_bug_line_goes_to_review_and_one_with_a_new_bug_goes_back(self):
        self.start()
        clone = upkeep.clone_path(SLUG)
        (Path(clone) / "tests/t.py").write_text("assert pick() == 'last'\n")
        self.git(clone, "commit", "-q", "-m", "test: the last folder", "--", "tests/t.py")
        self.finish(summary="Fix the pick\n\nBUG(last-folder): the last folder was skipped\n")
        self.assertEqual(self.advance()["phase"], "reviewing")
        for edit, summary in (("y = 3", "BUG(last-folder): the final folder was skipped\n"),  # the bug said anew
                              ("y = 4", "")):  # the fix dropped
            self.review_ends("VERDICT: findings\n\n1. Trim the helper.\n")
            self.assertEqual(self.advance()["phase"], "fixing")
            (Path(clone) / "engine/a.py").write_text(f"{edit}\n")  # each fix round's own edit
            self.finish(summary=f"Fix the pick\n\n{summary}", edit=False)
            self.assertEqual(self.advance()["phase"], "reviewing")
        self.review_ends("VERDICT: findings\n\n1. The first folder runs twice.\n")
        self.assertEqual(self.advance()["phase"], "fixing")
        (Path(clone) / "engine/a.py").write_text("y = 5\n")
        self.finish(summary="Fix the pick\n\nBUG(twice): the first folder ran twice\n", edit=False)
        state = self.advance()
        self.assertEqual((state["phase"], state["sent"]), ("fixing", ["tests"]))  # a new bug wants its own test first

    def test_only_a_first_commit_of_tests_alone_since_the_start_counts_as_the_test_first(self):
        self.start()
        clone, base = upkeep.clone_path(SLUG), upkeep.load(SLUG)["base"]

        def commit(*files):
            for name in files:
                (Path(clone) / name).write_text(f"# after {self.git(clone, 'rev-parse', 'HEAD')}")  # new each time
            self.git(clone, "add", "-A")
            self.git(clone, "commit", "-q", "-m", "x")
            return self.git(clone, "rev-parse", "HEAD").strip()

        commit("tests/t.py", "engine/a.py")
        before = commit("tests/t_test.py")
        self.assertFalse(upkeep.tests_first(clone, base))  # the test came with the fix, the later one counts not
        reviewed = commit("tests/u.test.js")
        self.assertTrue(upkeep.tests_first(clone, before))
        head = commit("engine/a.py")
        self.assertFalse(upkeep.tests_first(clone, reviewed))  # a fix round's: the earlier test is not its own
        self.assertFalse(upkeep.tests_first(clone, head))  # nothing since

    def test_a_bug_fix_with_no_test_commit_or_no_audit_goes_back_to_the_agent_with_why(self):
        self.start()
        self.finish(summary="Fix the pick\n\nBUG(last-folder): the last folder was skipped\n", audit=None)
        for gate in ("audit", "tests"):
            state = self.advance()
            self.assertEqual((state["phase"], state["sent"][-1], len(self.starts)), ("implementing", gate, 1))
            self.assertIn(upkeep.NOTES[gate], (Path(upkeep.tmp_dir(SLUG)) / "prompt.md").read_text())
            self.starts.clear()
            self.finish(summary="Fix the pick\n\nBUG(last-folder): the last folder was skipped\n", audit=None, edit=False)
        state = self.advance()
        self.assertEqual((state["phase"], "sent" in state), ("reviewing", False))  # each rule sends it back once

    def test_nothing_changed_means_no_branch_no_pr_and_the_folder_in_the_state(self):
        self.start()
        self.finish(edit=False)
        state = self.reviewed()
        self.assertEqual((state["phase"], state["reason"], state["pr"]), ("nothing", "nothing to change in .", None))
        self.assertEqual((self.remote_branches(), self.gh_calls), (["main"], []))

    def test_the_agent_crashed_so_nothing_is_pushed_and_the_repo_needs_you(self):
        self.start()
        self.finish(code=1, log="thinking\nusage limit reached\n")  # its edits are not committed either
        state = self.reviewed()
        self.assertEqual((state["phase"], state["reason"]), ("needs-you", "the agent stopped with an error"))
        self.assertEqual((self.remote_branches(), self.gh_calls), (["main"], []))

    def test_an_agent_out_of_usage_starts_again_by_itself_on_the_first_run_past_the_reset(self):
        self.start()
        self.finish(code=1, log=Step.LIMIT)
        self.assertEqual(self.advance()["reason"], "Claude hit its usage limit, resets 7:20am")
        self.tend(T0 + datetime.timedelta(hours=1))
        self.assertEqual((upkeep.load(SLUG)["phase"], self.starts), ("needs-you", []))
        self.tend(Step.RESET + datetime.timedelta(minutes=5))
        state = upkeep.load(SLUG)
        self.assertEqual((state["phase"], state["launches"], len(self.starts)), ("implementing", 2, 1))

    def test_a_run_waiting_for_its_usage_limit_is_not_replaced_by_the_next_scheduled_run(self):
        self.start()
        self.finish(code=1, log="[assistant] You've hit your weekly limit · resets Dec 10, 1pm (UTC)\n")
        self.assertEqual(self.advance()["phase"], "needs-you")
        for days in (7, 7 + 1 / 24):  # the next slot, then a run past what a stopped run's clone is kept for, before the reset
            self.tend(T0 + datetime.timedelta(days=days))
            state = upkeep.load(SLUG)
            self.assertEqual((state["phase"], state["launches"], self.starts), ("needs-you", 1, []))
            self.assertTrue(os.path.isdir(upkeep.clone_path(SLUG)))  # the retry runs in it
        self.tend(datetime.datetime(2026, 12, 10, 13, 5, tzinfo=UTC))
        self.assertEqual((upkeep.load(SLUG)["phase"], upkeep.load(SLUG)["launches"], len(self.starts)), ("implementing", 2, 1))

    def test_a_refused_push_needs_you_with_the_message_and_opens_no_pr(self):
        hook = self.remote / "hooks/pre-receive"
        hook.write_text("#!/bin/sh\necho 'protected: no bots here' >&2\nfor i in 1 2 3 4 5 6; do echo \"rule $i\" >&2; done\nexit 1\n")
        hook.chmod(0o755)
        self.start()
        self.finish()
        state = self.reviewed()
        self.assertEqual((state["phase"], state["reason"]), ("needs-you", "git push failed (exit 1)"))
        self.assertIn("protected: no bots here", Path(state["log"]).read_text())  # the command's output: in the run's log
        self.assertEqual((self.remote_branches(), self.gh_calls), (["main"], []))

    def test_a_gh_refusal_needs_you_with_its_message(self):
        self.gh_answer = (1, "GraphQL: Resource not accessible by personal access token")
        self.start()
        self.finish()
        state = self.reviewed()
        self.assertEqual((state["phase"], state["reason"]), ("needs-you", "gh pr create failed (exit 1)"))
        self.assertIn("Resource not accessible", Path(state["log"]).read_text())
        self.assertIsNone(state["pr"])

    def test_a_token_in_a_message_is_not_kept(self):
        self.gh_answer = (1, "bad credentials ghp_" + "a" * 30)
        self.start()
        self.finish()
        state = self.reviewed()
        self.assertNotIn("ghp_", state["reason"] + Path(state["log"]).read_text())

    def test_only_an_upkeep_branch_is_ever_pushed(self):
        self.start()
        self.finish()
        state = upkeep.load(SLUG)
        upkeep.save(SLUG, {**state, "branch": "main"})
        after = self.reviewed()
        self.assertEqual(after["phase"], "needs-you")
        self.assertEqual(self.git(self.remote, "log", "-1", "--format=%s", "main"), "first")

    def test_a_step_with_no_running_loop_or_a_running_agent_does_nothing(self):
        self.assertIsNone(self.advance())
        self.start()
        self.assertEqual(self.advance()["phase"], "implementing")  # no done file yet, and the process is "alive"
        self.assertEqual(self.gh_calls, [])

    def test_a_second_step_while_one_holds_the_repo_leaves_at_once(self):
        self.start()
        self.finish()
        with upkeep.lock(SLUG) as mine:
            self.assertTrue(mine)
            self.assertEqual(self.advance()["phase"], "implementing")
        self.assertEqual(self.gh_calls, [])

    def test_a_hook_the_agent_planted_in_its_clone_is_not_run(self):
        self.start()
        self.finish()
        marker = self.base / "ran"
        for name in ("pre-commit", "pre-push", "commit-msg"):
            hook = Path(upkeep.clone_path(SLUG)) / ".git/hooks" / name
            hook.write_text(f"#!/bin/sh\ntouch {marker}\n")
            hook.chmod(0o755)
        self.assertEqual(self.reviewed()["phase"], "draft")
        self.assertFalse(marker.exists())

    def test_a_filter_the_agent_planted_in_its_git_config_is_not_run(self):
        self.start()
        self.finish()
        marker = self.base / "filtered"
        clone = upkeep.clone_path(SLUG)
        self.git(clone, "config", "filter.planted.clean", f"touch {marker}; cat")
        (Path(clone) / ".gitattributes").write_text("*.py filter=planted\n")
        self.assertEqual(self.reviewed()["phase"], "draft")
        self.assertFalse(marker.exists())

    def test_a_link_the_agent_planted_for_the_config_copy_overwrites_nothing(self):
        self.start()
        self.finish()
        victim = self.base / "victim"
        victim.write_text("mine\n")
        link = Path(upkeep.clone_path(SLUG)) / ".git/config.trusted"
        link.symlink_to(victim)
        self.assertEqual(self.reviewed()["phase"], "draft")
        self.assertEqual(victim.read_text(), "mine\n")

    def test_a_git_folder_that_is_a_link_needs_you(self):
        self.start()
        self.finish()
        clone = Path(upkeep.clone_path(SLUG))
        (clone / ".git").rename(self.base / "moved-git")
        (clone / ".git").symlink_to(self.base / "moved-git")
        state = self.reviewed()
        self.assertEqual((state["phase"], state["reason"]), ("needs-you", "can't restore the clone's git config"))
        self.assertIn("not a plain folder", Path(state["log"]).read_text())
        self.assertEqual((self.remote_branches(), self.gh_calls), (["main"], []))

    def test_a_common_git_folder_the_agent_pointed_at_is_refused(self):
        self.start()
        self.finish()
        marker = self.base / "filtered"
        clone = Path(upkeep.clone_path(SLUG))
        common = self.base / "common-git"
        shutil.copytree(clone / ".git", common)
        self.git(common, "config", "filter.planted.clean", f"touch {marker}; cat")
        (clone / ".gitattributes").write_text("*.py filter=planted\n")
        (clone / ".git/commondir").write_text(f"{common}\n")
        state = self.reviewed()
        self.assertEqual((state["phase"], state["reason"]), ("needs-you", "can't restore the clone's git config"))
        self.assertIn("another common git folder", Path(state["log"]).read_text())
        self.assertFalse(marker.exists())
        self.assertEqual((self.remote_branches(), self.gh_calls), (["main"], []))

    def test_a_push_url_the_agent_planted_does_not_redirect_the_push(self):
        other = self.base / "other.git"
        self.git(self.base, "init", "-q", "--bare", "-b", "main", str(other))
        self.start()
        self.finish()
        self.git(upkeep.clone_path(SLUG), "config", "remote.origin.pushurl", f"file://{other}")
        state = self.reviewed()
        self.assertEqual(state["phase"], "draft")
        self.assertEqual(self.remote_branches(), ["main", state["branch"]])
        self.assertEqual(self.git(other, "for-each-ref", "--format=%(refname)"), "")

    def test_a_second_run_in_the_same_minute_gets_its_own_branch(self):
        self.start()
        self.finish()
        first = self.reviewed()["branch"]
        self.viewed = (0, '{"state": "CLOSED", "headRefOid": "abc"}')  # its draft PR is not open
        self.tend(T0 + datetime.timedelta(seconds=20), only=SLUG, force=True)
        second = upkeep.load(SLUG)["branch"]
        self.assertEqual(second, first + "-2")
        self.finish(summary="Second change")
        self.assertEqual(self.reviewed()["phase"], "draft")
        self.assertEqual(self.remote_branches(), ["main", first, second])

    def drafted(self):
        """A run that ended with its draft PR #12, then a Monday's slot (the next one) and its time."""
        self.start()
        self.finish()
        self.assertEqual(self.reviewed()["phase"], "draft")
        self.said.clear()
        self.starts.clear()
        return T0 + datetime.timedelta(days=4, hours=1)

    def test_a_repo_with_an_open_draft_pr_is_skipped_at_its_slot_and_on_run_now(self):
        monday = self.drafted()
        self.viewed = (0, '{"state": "OPEN", "headRefOid": "abc"}')
        self.assertEqual(self.tend(monday), [])
        self.assertEqual((upkeep.load(SLUG)["phase"], self.starts, self.said), ("draft", [], []))
        self.assertEqual(self.tend(monday, only=SLUG, force=True), [])
        self.assertEqual((upkeep.load(SLUG)["phase"], self.starts, self.said), ("draft", [], [f"upkeep {SLUG}: waiting on PR #12"]))

    def next_slot_after(self, found):
        monday = self.drafted()
        self.viewed = (0, json.dumps({"state": found, "headRefOid": "abc"}))
        self.assertEqual(self.tend(monday), [])
        state = upkeep.load(SLUG)
        self.assertEqual((state["phase"], state["folder"], len(self.starts)), ("implementing", "engine", 1))

    def test_once_the_pr_is_merged_the_next_slot_starts_a_run_on_the_next_folder(self):
        self.next_slot_after("MERGED")

    def test_once_the_pr_is_closed_the_next_slot_starts_a_run_on_the_next_folder(self):
        self.next_slot_after("CLOSED")

    def test_a_read_that_fails_leaves_the_repo_waiting(self):
        monday = self.drafted()
        self.assertEqual(len(self.tend(monday)), 1)  # the failed read is warned of
        self.assertEqual((upkeep.load(SLUG)["phase"], self.starts), ("draft", []))
        self.assertIn("PR #12", self.said[-1])
        self.viewed = (0, "not json")
        self.assertEqual(len(self.tend(monday, only=SLUG, force=True)), 1)
        self.assertEqual((upkeep.load(SLUG)["phase"], self.starts), ("draft", []))

    def test_a_pr_that_needs_you_still_holds_the_repos_slot(self):
        monday = self.drafted()
        self.viewed = (0, '{"state": "OPEN", "headRefOid": "abc"}')
        upkeep.save(SLUG, {**upkeep.load(SLUG), "phase": "needs-you", "reason": "PR #12: no checks ran"})
        self.assertEqual(self.tend(monday), [])
        self.assertEqual((upkeep.load(SLUG)["phase"], self.starts), ("needs-you", []))

    def test_a_closed_pr_the_owner_reopens_before_the_next_slot_holds_it_again(self):
        monday = self.drafted()
        self.viewed = (0, '{"state": "CLOSED", "headRefOid": "abc"}')
        self.tend(T0 + datetime.timedelta(days=1))
        self.assertEqual(upkeep.load(SLUG)["phase"], "closed")
        self.viewed = (0, '{"state": "OPEN", "headRefOid": "abc"}')
        self.assertEqual(self.tend(monday), [])
        self.assertEqual((upkeep.load(SLUG)["phase"], self.starts), ("draft", []))

    def test_a_repo_switched_off_keeps_its_state_while_its_pr_is_open_and_is_not_forgotten_when_on_again(self):
        monday = self.drafted()
        self.viewed = (0, '{"state": "OPEN", "headRefOid": "abc"}')
        config.set_upkeep_enabled(SLUG, False)
        self.tend(monday)
        self.assertEqual((upkeep.load(SLUG)["phase"], upkeep.load(SLUG)["folder"]), ("draft", "."))
        self.assertEqual(os.listdir(upkeep.named(SLUG, "")), ["state.json"])  # and nothing else of it
        config.set_upkeep_enabled(SLUG, True)
        self.assertEqual(self.tend(monday, only=SLUG, force=True), [])
        self.assertEqual((self.starts, self.said), ([], [f"upkeep {SLUG}: waiting on PR #12"]))
        self.viewed = (0, '{"state": "MERGED", "headRefOid": "abc"}')
        self.tend(monday)
        self.assertEqual((upkeep.load(SLUG)["phase"], upkeep.load(SLUG)["folder"], len(self.starts)), ("implementing", "engine", 1))

    def test_a_reviewer_that_opens_the_pr_after_the_timer_looked_still_holds_the_slot(self):
        monday = self.drafted()
        self.viewed = (0, '{"state": "OPEN", "headRefOid": "abc"}')
        drafted = upkeep.load(SLUG)
        upkeep.save(SLUG, {**drafted, "phase": "reviewing", "run": {"pid": os.getpid()}})
        with mock.patch.object(upkeep, "sweep", lambda at: upkeep.save(SLUG, drafted)):  # the reviewer ends between the two loops
            self.assertEqual(self.tend(monday), [])
        self.assertEqual((upkeep.load(SLUG)["phase"], self.starts), ("draft", []))

    def test_a_repo_switched_off_keeps_a_closed_pr_for_the_owner_may_reopen_it_and_the_timer_does_not_wait_on_it(self):
        monday = self.drafted()
        config.set_upkeep_enabled(SLUG, False)
        self.viewed = (0, '{"state": "CLOSED", "headRefOid": "abc"}')
        self.tend(monday)
        self.assertEqual((upkeep.load(SLUG)["phase"], upkeep.leftovers()), ("closed", []))
        config.set_upkeep_enabled(SLUG, True)
        self.viewed = (0, '{"state": "OPEN", "headRefOid": "abc"}')
        self.assertEqual(self.tend(monday, only=SLUG, force=True), [])
        self.assertEqual((upkeep.load(SLUG)["phase"], self.starts), ("draft", []))

    def test_a_repo_switched_off_is_swept_once_its_pr_is_merged(self):
        monday = self.drafted()
        config.set_upkeep_enabled(SLUG, False)
        self.viewed = (0, '{"state": "MERGED", "headRefOid": "abc"}')
        self.tend(monday)
        self.assertIsNone(upkeep.load(SLUG))

    def test_a_repo_after_the_one_that_starts_has_its_merged_pr_noted_all_the_same(self):
        monday = self.drafted()
        other = "me/zed"
        config.set_upkeep_enabled(other, True)
        upkeep.save(other, {**upkeep.load(SLUG), "pr": {"number": 5, "url": ""}})
        self.viewed = (0, '{"state": "MERGED", "headRefOid": "abc"}')
        self.assertEqual(self.tend(monday), [])
        self.assertEqual((len(self.starts), upkeep.load(SLUG)["phase"], upkeep.load(other)["phase"]), (1, "implementing", "merged"))

    def test_a_clone_kept_for_the_user_outlives_the_merge_of_its_pr_until_its_time_is_up(self):
        self.drafted()
        upkeep.save(SLUG, {**upkeep.load(SLUG), "phase": "needs-you", "reason": "PR #12: no checks ran"})
        os.makedirs(upkeep.clone_path(SLUG))
        self.viewed = (0, '{"state": "MERGED", "headRefOid": "abc"}')
        self.tend(T0 + datetime.timedelta(days=1))
        self.assertEqual((upkeep.load(SLUG)["phase"], os.path.lexists(upkeep.clone_path(SLUG))), ("merged", True))
        kept = datetime.timedelta(seconds=agents.KEPT)
        upkeep.sweep(T0 + datetime.timedelta(days=1) + kept + datetime.timedelta(days=1))
        self.assertFalse(os.path.lexists(upkeep.clone_path(SLUG)))

    def test_a_clone_kept_for_the_user_is_swept_when_its_pr_is_reopened_as_a_draft(self):
        self.drafted()
        upkeep.save(SLUG, {**upkeep.load(SLUG), "phase": "draft"})
        os.makedirs(upkeep.clone_path(SLUG))
        upkeep.sweep(T0 + datetime.timedelta(days=1))
        self.assertTrue(os.path.lexists(upkeep.clone_path(SLUG)))
        upkeep.sweep(T0 + datetime.timedelta(seconds=agents.KEPT) + datetime.timedelta(days=1))
        self.assertFalse(os.path.lexists(upkeep.clone_path(SLUG)))

    def test_a_pr_merged_before_its_slot_is_noted_and_the_slot_still_comes(self):
        self.drafted()
        self.viewed = (0, '{"state": "MERGED", "headRefOid": "abc"}')
        self.assertEqual(self.tend(T0 + datetime.timedelta(days=1)), [])  # not due: the phase moves on, no run
        self.assertEqual((upkeep.load(SLUG)["phase"], self.starts), ("merged", []))

    def test_the_fork_sweep_leaves_upkeeps_files(self):
        self.start()
        self.finish()
        self.advance()  # in review, with its clone
        before = sorted(p.name for p in Path(upkeep.upkeep_dir()).iterdir())
        self.assertIn("me.app", before)
        review.sweep()
        self.assertEqual(sorted(p.name for p in Path(upkeep.upkeep_dir()).iterdir()), before)


class Status(Remote):
    def entry(self):
        self.out, self.err = io.StringIO(), io.StringIO()
        return load_entry()

    def main(self, *argv):
        entry = self.entry()
        with redirect_stdout(self.out), redirect_stderr(self.err):
            return entry.main(list(argv))

    def test_status_gives_each_repo_its_phase_folder_pr_reason_log_and_at_or_nothing(self):
        answer = {"state": "ok", "login": "me", "message": "", "repos": [
            {"slug": SLUG, "private": False, "enabled": True, "merge": False},
            {"slug": "me/other", "private": False, "enabled": False, "merge": False},
        ]}  # fmt: skip
        self.tend()
        self.finish()
        upkeep.advance(SLUG, self.say, clock=lambda: T0)
        with mock.patch.object(github, "repo_list", lambda held: answer):
            self.assertEqual(self.main("--here", "upkeep", "status", "--json"), 0)
        repos = {repo["slug"]: repo for repo in json.loads(self.out.getvalue())["repos"]}
        state = upkeep.load(SLUG)
        self.assertEqual(repos[SLUG]["run"], {key: state[key] for key in ("phase", "folder", "pr", "reason", "log", "at", "findings")} | {"ci": {"failed": [], "log": ""}})
        self.assertEqual(repos[SLUG]["run"]["phase"], "reviewing")
        self.assertIsNone(repos["me/other"]["run"])

    def test_manually_merged_upkeep_prs_replace_the_changelog_after_releasing_the_summary(self):
        def repo_status():
            answer = {"state": "ok", "login": "me", "message": "", "repos": [{"slug": SLUG, "private": False, "enabled": True, "merge": False}]}
            with mock.patch.object(github, "repo_list", return_value=answer):
                self.assertEqual(self.main("--here", "upkeep", "status", "--json"), 0)
            return json.loads(self.out.getvalue())["repos"][0]

        self.assertIsNone(repo_status()["changelog"])
        for index, (summary, lines) in enumerate((
            ("# Changes\n- Share the parser.\n1. " + "x" * 310 + "\n- Three\n- Four\n- Five\n- Six\n",
             ["Share the parser.", "x" * 300, "Three", "Four", "Five"]),
            (None, ["Use the PR title"]),
        )):
            at = T0 + datetime.timedelta(days=7 * index)
            number, merged_at = 12 + index, (at + datetime.timedelta(hours=1)).isoformat()
            url = f"https://github.com/{SLUG}/pull/{number}"
            self.gh_answer = (0, url)
            self.tend(at)
            self.finish(summary=summary)
            self.assertEqual(upkeep.advance(SLUG, self.say, clock=lambda: at)["phase"], "reviewing")
            self.review_ends()
            self.assertEqual(upkeep.advance(SLUG, self.say, clock=lambda: at)["phase"], "draft")
            self.assertFalse(Path(upkeep.named(SLUG, "summary.md")).exists())
            self.viewed = (0, json.dumps({"state": "MERGED", "headRefOid": "abc", "title": "Use the PR title", "mergedAt": merged_at}))
            self.tend(at + datetime.timedelta(days=1))
            self.assertEqual(repo_status()["changelog"], {"pr": number, "url": url, "mergedAt": merged_at, "lines": lines})

    def test_the_plain_status_with_no_agent_still_lists_the_repos(self):
        config.set_upkeep_agent({})
        answer = {"state": "ok", "login": "me", "message": "", "repos": [{"slug": SLUG, "private": False, "enabled": True, "merge": False}]}
        with mock.patch.object(github, "repo_list", lambda held: answer):
            self.assertEqual(self.main("--here", "upkeep", "status"), 0, self.err.getvalue())
        self.assertIn("none installed", self.out.getvalue())
        self.assertIn("on   me/app", self.out.getvalue())

    def test_upkeep_run_now_needs_a_repo(self):
        with self.assertRaises(SystemExit), redirect_stderr(io.StringIO()):
            self.main("--here", "upkeep", "run", "--now")

    def test_upkeep_run_starts_a_due_repo_under_the_run_lock_and_says_so(self):
        entry = self.entry()
        with mock.patch.object(upkeep, "spawn", self.spawn), redirect_stdout(self.out):
            self.assertEqual(entry.main(["--here", "upkeep", "run", "--repo", SLUG, "--now"]), 0)
        self.assertEqual(upkeep.load(SLUG)["phase"], "implementing")
        self.assertIn(f"upkeep {SLUG}: started on .", self.out.getvalue())

    def test_the_timers_run_starts_one_due_repo_after_the_forks(self):
        entry = self.entry()
        with mock.patch.object(upkeep, "spawn", self.spawn), mock.patch.object(entry.sync, "run_forks", return_value=[]), \
                mock.patch.object(entry.schedule, "wanted", return_value=[SLUG]), mock.patch.object(entry.schedule, "refresh"), \
                redirect_stdout(self.out):  # fmt: skip
            self.assertEqual(entry.main(["--here", "run"]), 0)
        self.assertEqual(upkeep.load(SLUG)["phase"], "implementing")
        self.assertEqual(len(self.starts), 1)

    def test_dismiss_preserves_the_slot_and_folder_and_releases_the_clone(self):
        self.tend()
        self.finish(code=1)
        stopped = upkeep.advance(SLUG, self.say, clock=lambda: T0)
        self.assertEqual(stopped["phase"], "needs-you")
        self.assertEqual(self.main("--here", "upkeep", "dismiss", SLUG), 0, self.err.getvalue())
        after = upkeep.load(SLUG)
        self.assertEqual((after["phase"], after["reason"], after["run"]), ("dismissed", "", None))
        self.assertEqual((after["folder"], after["serviced"], after["log"]), (stopped["folder"], stopped["serviced"], stopped["log"]))
        self.assertFalse(Path(upkeep.clone_path(SLUG)).exists())
        self.assertFalse(Path(upkeep.trusted_config(SLUG)).exists())
        self.assertTrue(Path(after["log"]).exists())
        self.assertEqual((self.gh_calls, self.remote_branches()), ([], ["main"]))

    def test_retry_checks_the_state_and_uses_the_same_branch_without_committing_leftover_edits(self):
        self.tend()
        self.finish(code=1)
        stopped = upkeep.advance(SLUG, self.say, clock=lambda: T0)
        self.assertEqual(self.main("--here", "upkeep", "retry", SLUG), 0, self.err.getvalue())
        self.assertEqual(self.main("--here", "upkeep", "dismiss", SLUG), 1)
        resumed = upkeep.load(SLUG)
        self.assertEqual((resumed["phase"], resumed["reviewed"], resumed["branch"]), ("reviewing", stopped["base"], stopped["branch"]))
        self.assertIn("engine/new.py", self.git(upkeep.clone_path(SLUG), "status", "--porcelain"))
        self.assertIn("no stopped upkeep run", self.err.getvalue())

    @mock.patch("engine.notify.thread_id", return_value="dm")
    @mock.patch("engine.notify.alma", return_value="")
    def test_failed_retry_launch_notifies_once_for_the_same_run_and_reason(self, alma, _thread):
        self.tend()
        self.finish(code=1)
        stopped = upkeep.advance(SLUG, self.say, clock=lambda: T0)
        self.assertEqual(stopped["phase"], "needs-you")
        with mock.patch.object(upkeep, "start_reviewer", side_effect=agents.Error("can't start the reviewer")):
            for _ in range(2):
                with self.assertRaisesRegex(agents.Error, "can't start the reviewer"):
                    upkeep.manage_stop(SLUG, False, self.say, clock=lambda: T0)
        self.assertEqual(alma.call_count, 2)  # one agent failure and one failed reviewer launch
        self.assertEqual(alma.call_args.args, ("thread", "notify", "dm", f"{SLUG}: Upkeep needs you\n\ncan't start the reviewer"))

    def test_dry_run_does_not_step_upkeep_or_notify(self):
        self.tend()
        self.finish(code=1)
        entry = self.entry()
        with mock.patch("engine.notify.alma") as alma, redirect_stdout(self.out):
            self.assertEqual(entry.main(["--here", "run", "--dry-run"]), 0)
        self.assertEqual(upkeep.load(SLUG)["phase"], "implementing")
        alma.assert_not_called()

    def test_a_retry_forgets_the_rules_a_stopped_run_was_sent_back_for(self):
        self.tend()
        self.finish(audit=None)
        self.assertEqual(upkeep.advance(SLUG, self.say, clock=lambda: T0)["sent"], ["audit"])
        self.finish(code=1, edit=False)
        self.assertEqual(upkeep.advance(SLUG, self.say, clock=lambda: T0)["phase"], "needs-you")
        self.assertEqual(self.main("--here", "upkeep", "retry", SLUG), 0, self.err.getvalue())
        self.assertNotIn("sent", upkeep.load(SLUG))  # the next fix round is checked afresh

    def test_the_step_command_steps_the_repo(self):
        self.tend()
        self.finish(edit=False)
        entry = self.entry()
        with redirect_stdout(self.out):
            self.assertEqual(entry.main(["--here", "upkeep", "step", SLUG]), 0)
        self.assertEqual(upkeep.load(SLUG)["phase"], "nothing")

    def test_the_step_commands_warning_goes_to_stderr_where_the_runs_log_takes_it_from(self):
        entry, out, err = self.entry(), io.StringIO(), io.StringIO()
        with mock.patch.object(upkeep, "advance", side_effect=config.ConfigError("upkeep settings are broken")), \
                redirect_stdout(out), redirect_stderr(err):  # fmt: skip
            self.assertEqual(entry.main(["--here", "upkeep", "step", SLUG]), 1)
        self.assertIn("upkeep settings are broken", err.getvalue())
        self.assertEqual(out.getvalue(), "")


if __name__ == "__main__":
    unittest.main()

"""The agent that resolves a claimed conflict: which harness is installed, its command, the checkout it works in, the
prompt it gets and how it is started."""

# pyright: basic

import datetime
import io
import json
import os
import shlex
import stat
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
from engine import agents, config, review, schedule, sync
from support import ROOT, load_entry
from test_schedule import in_zone
from test_sync import SyncCase

UTC = datetime.timezone.utc


# Commands set-agent takes: every placeholder an argument of a program or a redirection's file.
ACCEPTED = (
    "my-job {prompt} {files} {pr} {fork}",
    "cd {checkout} && my-job {prompt} {files}",
    "echo {files} >/dev/null; my-job {prompt}",
    'my-job "$(cat {prompt})" {files}',
    "( my-job {prompt} {files} )",
    "{ my-job {prompt} {files}; }",
    "FOO=1 my-job {prompt} {files}",
    "exec my-job {prompt} {files}",
    "my-job {pr} {files} < {prompt}",
    "my-job {files} 2>&1 >{prompt}.out < {prompt}",
    "if my-job {files}; then my-job {prompt}; fi",
    "my-job --file={prompt} -- {files} | cat",
    "my-job <(cat {prompt}) {files}",
    "printf '%s\\n' {prompt} {files} {pr}; my-job {prompt}",
    "printf '%d %b %q\\n' {files} {files} {files} >/dev/null; my-job {prompt}",
    "printf '%s [%s]\\n' {prompt} {files}; printf \"<%s>\\n\" {files}; p\"rin\"tf %s {prompt}",
)


class Agents(SyncCase):
    def login_shell(self, *tools):
        """A login shell that finds only the given tools, as a user's would through mise, npm or the like."""
        bin_dir = Path(tempfile.mkdtemp(dir=self.base))
        for tool in tools:
            (bin_dir / tool).write_text("#!/bin/sh\n")
            (bin_dir / tool).chmod(0o755)
        shell = self.base / "shell"
        shell.write_text(f'#!/bin/sh\n[ "$1" = -lc ] || exit 64\nPATH="{bin_dir}" exec /bin/sh -c "$2"\n')
        shell.chmod(0o755)
        patch = mock.patch.dict(os.environ, {"SHELL": str(shell)})
        patch.start()
        self.addCleanup(patch.stop)
        return bin_dir

    # -- which harness

    def test_the_installed_presets_are_found_in_the_login_shell(self):
        bin_dir = self.login_shell("pi", "claude", "gemini")
        found = agents.installed()
        self.assertEqual([a["id"] for a in found], ["claude", "pi", "gemini"])  # the order of the table
        self.assertEqual(found[0], {"id": "claude", "name": "Claude Code", "path": str(bin_dir / "claude")})

    def test_the_agent_is_the_first_installed_preset(self):
        self.login_shell("gemini", "codex", "agy")
        self.assertEqual(agents.first().id, "codex")
        self.login_shell("claude")
        self.assertEqual(agents.first().id, "claude")

    def test_no_installed_preset_is_no_agent(self):
        self.login_shell()
        self.assertEqual((agents.installed(), agents.first()), ([], None))

    def test_a_login_shell_that_does_not_start_finds_nothing(self):
        with mock.patch.dict(os.environ, {"SHELL": str(self.base / "no-such-shell")}):
            self.assertEqual(agents.installed(), [])

    # -- the command

    def test_each_preset_reads_the_prompt_file_quoted(self):
        path = "/tmp/a b/it's.prompt.md"
        quoted = shlex.quote(path)
        self.assertEqual(
            {p.id: agents.command(p, path) for p in agents.PRESETS},
            {
                "claude": f"claude -p --dangerously-skip-permissions --output-format stream-json --verbose < {quoted}",
                "codex": f"codex exec --dangerously-bypass-approvals-and-sandbox - < {quoted}",
                "pi": f'pi -p "$(cat {quoted})"',
                "agy": f'agy -p --dangerously-skip-permissions "$(cat {quoted})"',
                "gemini": f'gemini --yolo -p "$(cat {quoted})"',
            },
        )

    def test_the_presets_are_in_the_order_of_the_spec(self):
        self.assertEqual([p.id for p in agents.PRESETS], ["claude", "codex", "pi", "agy", "gemini"])

    # -- the prompt

    def test_the_prompt_holds_the_facts_then_the_instructions(self):
        facts = agents.Facts("me/app", "main", "main", "abc123", ["README", "b.txt"], "sync/upstream", 7, "/state/agents/me-app")
        text = agents.prompt(facts, "THE INSTRUCTIONS\n")
        for fact in ("me/app", "`main`", "abc123", "README, b.txt", "sync/upstream", "#7", "/state/agents/me-app"):
            self.assertIn(fact, text)
        self.assertTrue(text.endswith("THE INSTRUCTIONS\n"))
        self.assertLess(text.index("README"), text.index("THE INSTRUCTIONS"))

    def test_the_prompt_names_the_merge_report_command_by_its_path(self):
        facts = agents.Facts("me/app", "main", "main", "abc123", ["README"], "sync/upstream", 7, "/state/agents/me-app")
        entry = str(ROOT / "omaintain")
        self.assertIn(f"- Merge report: `{entry} merge-report`", agents.prompt(facts, "THE INSTRUCTIONS\n").split("THE INSTRUCTIONS")[0])
        self.assertIn("Run in this checkout once the merge is committed", agents.instructions())

    def test_the_ci_prompt_holds_the_failed_checks_their_logs_and_the_fork_ci_rules(self):
        facts = agents.Facts("me/app", "main", "main", "abc123", [], "sync/upstream", 7, "/state/agents/me-app")
        text = agents.ci_prompt(facts, ["test", "lint"], "FAIL: test_x\n", "OWN RULES", review=True)
        for fact in ("me/app", "#7", "/state/agents/me-app", "test, lint", "FAIL: test_x", agents.NO_READY, "OWN RULES"):
            self.assertIn(fact, text)
        self.assertIn("Never delete, skip or weaken a test", text)
        self.assertIn("docs/fork.md", text)
        self.assertLess(text.index("test, lint"), text.index("# Fix the failing checks"))
        self.assertLess(text.index("# Fix the failing checks"), text.index("FAIL: test_x"))
        self.assertNotIn(agents.CI, agents.WHICH)  # the panel edits no copy of it

    def test_the_shipped_instructions_are_read(self):
        self.assertIn("## Review findings", agents.instructions())
        self.assertNotIn("BLOCKED:", agents.instructions())  # no exit: the loop runs until the review is clean

    def test_a_feature_upstream_took_gets_upstreams_behavior_not_the_forks(self):
        facts = agents.Facts("me/app", "main", "main", "abc123", ["README"], "sync/upstream", 7, "/state/agents/me-app")
        text = agents.prompt(facts, agents.instructions())
        self.assertNotIn("upstream now does the same thing", text)  # too narrow: it kept old fork defaults alive
        self.assertIn("use upstream's behavior, even where it differs from the fork's", text)
        self.assertIn("delete the fork's superseded copy", text)
        self.assertIn("Add no setting or migration to keep the fork's old behavior", text)

    # -- the checkout

    def test_the_checkout_is_made_anew_on_the_claim_with_upstream_and_the_gh_credentials(self):
        claim = self.commit_to(self.origin, "claim.txt", "x")
        stale = Path(agents.checkout_path("me/app"))
        stale.mkdir(parents=True)
        (stale / "left-over").write_text("from an earlier claim")
        made = agents.checkout("me/app", "up/app", "main", "main", claim)
        self.assertEqual(made, str(stale))
        self.assertFalse((stale / "left-over").exists())
        self.assertEqual(self.git("rev-parse", "HEAD", cwd=made), claim)
        self.assertEqual(self.git("branch", "--show-current", cwd=made), "main")
        self.assertEqual(self.git("remote", "get-url", "upstream", cwd=made), str(self.upstream))
        self.assertEqual(self.git("remote", "get-url", "origin", cwd=made), str(self.origin))
        got = subprocess.run(["git", "config", "--local", "--get-all", "credential.helper"], cwd=made, capture_output=True, text=True)
        helpers = got.stdout.splitlines()  # unstripped: the empty one is a line of its own
        self.assertEqual(helpers, ["", "!gh auth git-credential"])  # the empty one resets the user's own helpers
        self.assertTrue((Path(made) / "claim.txt").exists())

    def test_the_checkout_has_upstreams_branch_to_merge(self):
        self.commit_to(self.upstream, "u.txt", "1")
        claim = self.tip("main")
        made = agents.checkout("me/app", "up/app", "main", "main", claim)
        self.assertEqual(self.git("rev-parse", "upstream/main", cwd=made), self.tip_of(self.upstream, "main"))

    def tip_of(self, bare, branch):
        return self.git("rev-parse", f"refs/heads/{branch}", cwd=bare)

    def test_a_checkout_that_cannot_be_made_is_an_error(self):
        with self.assertRaises(agents.Error):
            agents.checkout("me/app", "up/app", "main", "main", "0" * 40)

    # -- the start

    def started(self, **overrides):
        """What `start` hands to spawn, and the log it made."""
        calls = []
        log = self.base / "state" / "agents" / "me-app.log"
        agents.start("echo hi", str(self.base), str(log), overrides.pop("env", {"A": "1"}), spawn=lambda *a, **k: calls.append((a, k)))
        return calls, log

    def test_the_agent_starts_detached_in_the_login_shell_in_its_checkout(self):
        self.login_shell()
        with mock.patch.dict(os.environ, {"INVOCATION_ID": ""}):
            calls, log = self.started()
        ((args, kwargs),) = calls
        self.assertEqual(args[0], [os.environ["SHELL"], "-lc", "echo hi"])
        self.assertEqual(kwargs["cwd"], str(self.base))
        self.assertEqual(kwargs["env"], {"A": "1"})
        self.assertTrue(kwargs["start_new_session"])
        self.assertEqual(kwargs["stdin"], subprocess.DEVNULL)
        self.assertEqual(kwargs["stderr"], subprocess.STDOUT)

    def test_the_log_is_private_to_the_user(self):
        self.login_shell()
        with mock.patch.dict(os.environ, {"INVOCATION_ID": ""}):
            _, log = self.started()
        self.assertEqual(stat.S_IMODE(log.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(log.parent.stat().st_mode), 0o700)

    def test_under_systemd_the_agent_gets_a_unit_the_services_end_does_not_stop(self):
        self.login_shell()
        with mock.patch.dict(os.environ, {"INVOCATION_ID": "abc"}), mock.patch.object(
            agents.shutil, "which", lambda name: "/usr/bin/systemd-run"
        ):
            calls, log = self.started(env={"GIT_AUTHOR_NAME": "x"})
        ((args, _),) = calls
        argv = args[0]
        self.assertEqual(argv[:3], ["systemd-run", "--user", "--collect"])
        self.assertIn("--expand-environment=no", argv[: argv.index("env")])  # its ${...} are the shell's, not systemd's
        self.assertIn(f"--working-directory={self.base}", argv)
        self.assertIn(f"--property=StandardOutput=truncate:{log}", argv)
        self.assertIn("--setenv=GIT_AUTHOR_NAME", argv)
        self.assertEqual(argv[-3:], [os.environ["SHELL"], "-lc", "echo hi"])

    def test_a_contained_run_gets_a_unit_whenever_the_user_has_a_systemd_session(self):
        self.login_shell()
        for contained, session, unit in ((True, True, True), (True, False, False), (False, True, False)):
            calls = []
            with mock.patch.dict(os.environ, {"INVOCATION_ID": ""}), mock.patch.object(agents, "user_session", lambda: session, create=True):
                found = agents.start("true", str(self.base), str(self.base / "x.log"), {}, spawn=lambda *a, **k: calls.append(a[0]), unit="u", contained=contained)
            self.assertEqual((calls[0][0] == "systemd-run", found), (unit, {"unit": "u"} if unit else {}))

    def test_a_run_with_a_limit_in_a_unit_has_the_unit_killed_at_it(self):
        self.login_shell()
        for session, service in ((True, ""), (False, ""), (False, "a-system-service")):  # a system service has no user manager
            calls = []
            with mock.patch.dict(os.environ, {"INVOCATION_ID": service}), mock.patch.object(agents, "user_session", lambda: session):
                found = agents.start("true", str(self.base), str(self.base / "x.log"), {}, spawn=lambda *a, **k: calls.append(a[0]), unit="u", contained=True, limit=60, tag="T=u")
            if session:  # the whole unit, killed, as a check that ignores SIGTERM would outlive it
                self.assertTrue({"--property=RuntimeMaxSec=60", "--property=KillSignal=SIGKILL", "--setenv=T"} <= set(calls[0][: calls[0].index("env")]))
            else:  # the run's own command holds its deadline
                self.assertEqual(calls[0][0], os.environ["SHELL"])
            self.assertEqual(found, {"unit": "u"} if session else {})

    def test_the_user_session_is_what_systemctl_says(self):
        for code, session in ((0, True), (1, False)):
            with mock.patch.object(agents.subprocess, "run", return_value=mock.Mock(returncode=code)) as ran:
                self.assertEqual(agents.user_session(), session)
            self.assertEqual(ran.call_args.args[0], ["systemctl", "--user", "show-environment"])
        self.assertFalse(agents.user_session())  # the tests' own systemctl: no session, as on CI

    def test_the_unit_gets_the_services_environment_without_its_secrets_on_the_command_line(self):
        self.login_shell()
        env = {"GH_TOKEN": "s3cret", "GIT_AUTHOR_NAME": "x", "CI": "true", "bad name": "1"}
        with mock.patch.dict(os.environ, {"INVOCATION_ID": "abc", "GH_TOKEN": "s3cret", "CI": "true"}), mock.patch.object(
            agents.shutil, "which", lambda name: "/usr/bin/systemd-run"
        ):
            calls, _ = self.started(env=env)
        ((args, kwargs),) = calls
        argv = args[0]
        self.assertIn("--setenv=GH_TOKEN", argv)  # its value comes from the environment of systemd-run, the spawn's
        self.assertEqual(kwargs["env"], env)
        self.assertNotIn("s3cret", " ".join(argv))
        self.assertIn("--setenv=GIT_AUTHOR_NAME", argv)
        self.assertNotIn("--setenv=CI", argv)
        self.assertFalse([a for a in argv if "bad name" in a])
        self.assertEqual(argv[-6:], ["env", "-u", "CI", os.environ["SHELL"], "-lc", "echo hi"])  # the manager's CI goes too

    def test_the_agent_gets_an_empty_temp_folder_of_its_own(self):
        self.login_shell()
        tmp, calls, env = Path(agents.tmp_dir("me/app")), [], {"A": "1", "TMPDIR": "/tmp"}
        (tmp / "old").mkdir(parents=True)
        with mock.patch.dict(os.environ, {"INVOCATION_ID": ""}):
            agents.start("echo hi", str(self.base), str(self.base / "x.log"), env, spawn=lambda *a, **k: calls.append(k), tmp=str(tmp))
        self.assertEqual(calls[0]["env"], {"A": "1", "TMPDIR": str(tmp), "TMP": str(tmp), "TEMP": str(tmp)})
        self.assertEqual((list(tmp.iterdir()), stat.S_IMODE(tmp.stat().st_mode)), ([], 0o700))

    # -- what the agents leave

    def left(self):
        return sorted(path.name for path in Path(agents.agents_dir()).iterdir())

    def test_forget_removes_what_a_forks_agents_left_but_the_last_log_and_the_verdict(self):
        agents.forget("me/app")  # nothing there yet
        root = Path(agents.agents_dir())
        for folder in ("me-app/.git", "me-app.review/src", "me-app.nvim", os.path.join(agents.tmp_dir("me/app"), "build")):
            (root / folder).mkdir(parents=True)
        files = ("prompt.md", "review.prompt.md", "verdict.md", "resolver-1.log", "resolver-1.done", "reviewer-1.log", "reviewer-1.done", "lock", "loop.json")
        for age, name in enumerate(reversed([f"me-app.{name}" for name in files] + ["me-app.nvim.prompt.md", ".runner.json"])):
            (root / name).write_text("x")
            os.utime(root / name, (1_000_000_000 - age, time.time() - age))
        kept = [".runner.json", "me-app.lock", "me-app.loop.json", "me-app.nvim", "me-app.nvim.prompt.md"]  # the loop's own, another fork's
        agents.forget("me/app")
        self.assertEqual(self.left(), sorted(kept + ["me-app.reviewer-1.log", "me-app.verdict.md"]))
        self.assertEqual(agents.last_log("me/app"), str(root / "me-app.reviewer-1.log"))  # what the panel opens
        agents.forget("me/app")  # a second time changes nothing
        self.assertEqual(self.left(), sorted(kept + ["me-app.reviewer-1.log", "me-app.verdict.md"]))
        for name in ("me-app.reviewer-1.log", "me-app.verdict.md"):
            os.utime(root / name, (0, time.time() - agents.KEPT - 60))
        agents.forget("me/app")  # a week on, nobody reads them any more
        self.assertEqual((self.left(), agents.last_log("me/app")), (kept, ""))

    def test_a_clone_named_as_a_loops_own_file_is_forgotten_and_that_loops_files_stay(self):
        root = Path(agents.agents_dir())
        for slug in ("me/app.lock", "me/app.loop.json"):
            (Path(agents.checkout_path(slug)) / ".git").mkdir(parents=True)
            for own in agents.LOOP:
                Path(agents.named(slug, own)).write_text("x")
            agents.forget(slug, keep=0)
        self.assertEqual(self.left(), ["me-app.lock.lock", "me-app.lock.loop.json", "me-app.loop.json.lock", "me-app.loop.json.loop.json"])

    def test_a_clone_is_its_forks_whatever_its_name_ends_in(self):
        root = Path(agents.agents_dir())
        clones = ["me-app.log", "me-app.review", "me-app.tmp"]  # of me/app.log, me/app.review and me/app.tmp
        for name in clones:
            (root / name / ".git").mkdir(parents=True)
        (root / "me-app.review.prompt.md").write_text("x")  # me/app's
        Path(agents.tmp_dir("me/app"), "build").mkdir(parents=True)
        self.assertEqual(sorted(agents.leftovers()), ["me-app"] + clones)
        agents.forget("me/app")
        self.assertEqual(self.left(), clones)

    def test_a_run_nothing_wakes_removes_its_temp_folder_as_it_exits(self):
        tmp = self.base / "its tmp"
        (tmp / "build").mkdir(parents=True)
        code = subprocess.run(["sh", "-c", agents.clearing("exit 3", str(tmp))]).returncode
        self.assertEqual((code, tmp.exists()), (3, False))

    def test_the_checkout_of_a_new_claim_starts_from_nothing_of_the_last_one(self):
        root = Path(agents.agents_dir())
        Path(agents.tmp_dir("me/app")).mkdir(parents=True)
        for name in ("me-app.reviewer-3.log", "me-app.verdict.md", "me-app.lock"):
            (root / name).write_text("x")
        agents.checkout("me/app", "up/app", "main", "main", self.tip("main"))
        self.assertEqual(self.left(), ["me-app", "me-app.lock"])

    def test_a_start_that_fails_is_an_error(self):
        def boom(*a, **k):
            raise OSError("no such shell")

        with self.assertRaises(agents.Error):
            agents.start("echo hi", str(self.base), str(self.base / "state" / "x.log"), {}, spawn=boom)


class Choice(SyncCase):
    """The agent the user chose, the custom command and the instructions they edited, as a run and the commands meet
    them."""

    login_shell = Agents.login_shell

    def setUp(self):
        super().setUp()
        self.spawned = []
        self.entry = load_entry()
        for patch in (
            mock.patch.object(sync, "spawn", lambda *a, **k: self.spawned.append((a, k))),
            mock.patch.object(schedule, "systemctl", lambda *args: (0, "")),
            mock.patch.dict(os.environ, {"INVOCATION_ID": ""}),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        config.set_review(enabled=False)  # the agent's own command, unwrapped: tests/test_claim.py has the review loop

    def main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = self.entry.main(list(argv))
        self.out, self.err = out.getvalue(), err.getvalue()
        return code

    def conflict(self, *names):
        """The fork and upstream change the same line of each file; the clock is now, as the claim's commit is."""
        self.clock = datetime.datetime.now(UTC)
        for name in names or ("README",):
            self.commit_to(self.origin, name, "the fork's line\n")
            self.commit_to(self.upstream, name, "their line\n")

    def agent_dir(self):
        return self.base / "state/omaintain/agents"

    def override(self):
        return self.base / "config/omaintain/fork-conflicts.md"

    def command_run(self):
        """The text the login shell got from the one agent started."""
        ((args, _),) = self.spawned
        self.assertEqual(args[0][-3:-1], [os.environ["SHELL"], "-lc"])  # under the layer that writes the log (runlog.py)
        return args[0][-1]

    def after_run(self):
        """What the run layer (runlog.py) was told to do once the one agent started has ended."""
        ((args, _),) = self.spawned
        return args[0][args[0].index("--after") + 1]

    # -- the choice

    def test_set_agent_saves_an_installed_preset_and_a_run_starts_it(self):
        self.login_shell("claude", "pi")
        self.assertEqual(self.main("set-agent", "pi"), 0, self.err)
        self.assertEqual(json.loads(self.base.joinpath("config/omaintain/config.json").read_text())["agent"], {"preset": "pi"})
        self.assertEqual(json.loads(self.out)["chosen"], {"preset": "pi"})  # the panel's answer
        self.conflict()
        self.assertEqual(self.run_forks(), [])
        prompt = self.agent_dir() / "me-app.prompt.md"
        ran = agents.clearing(f'pi -p "$(cat {prompt})"', agents.tmp_dir("me/app"))
        self.assertEqual(self.command_run(), ran)
        self.assertEqual(self.after_run(), review.ending(str(self.agent_dir() / "me-app.done"), "me/app"))
        self.assertIn("me/app: started pi (default model, default effort) on the conflicts, writing to " + str(self.agent_dir() / "me-app.log"), self.said)

    def test_set_agent_refuses_a_preset_that_is_not_installed_or_unknown(self):
        self.login_shell("claude")
        for name in ("codex", "nope", ""):
            self.assertEqual(self.main("set-agent", name), 2, name)
            self.assertEqual(len(self.err.splitlines()), 1, self.err)
        self.assertNotIn("agent", config.load())

    def test_a_chosen_preset_no_longer_installed_warns_and_claims_nothing(self):
        self.login_shell("codex", "claude")
        self.assertEqual(self.main("set-agent", "codex"), 0)
        self.login_shell("claude")
        self.conflict()
        before = self.refs()
        self.assertEqual(self.run_forks(), ["me/app: the chosen agent codex is not installed"])
        self.assertEqual((self.refs(), self.creates(), self.spawned), (before, [], []))

    def test_without_a_choice_the_first_installed_preset_is_the_agent(self):
        self.login_shell("pi", "gemini")
        self.assertEqual(agents.chosen().id, "pi")
        self.login_shell()
        self.assertIsNone(agents.chosen())

    # -- the review settings

    def test_set_review_saves_the_switch_and_the_reviewer(self):
        self.login_shell("claude", "pi")
        self.assertEqual(self.main("set-review", "on"), 0, self.err)
        self.assertEqual(json.loads(self.out), {"enabled": True, "agent": {}})
        self.assertEqual(self.main("set-review", "--agent", "pi"), 0, self.err)
        self.assertEqual(config.review(), {"enabled": True, "agent": {"preset": "pi"}})
        self.assertEqual(agents.chosen(config.review()["agent"], review=True).id, "pi")
        command = "my-review {prompt} --verdict {verdict} --sha {sha}"
        self.assertEqual(self.main("set-review", "--custom", command), 0, self.err)
        self.assertEqual(config.review()["agent"], {"custom": command})
        self.assertEqual(self.main("set-review", "--agent", "same", "off"), 0, self.err)
        self.assertEqual(config.review(), {"enabled": False, "agent": {}})

    def test_a_config_from_before_with_review_rounds_still_loads(self):
        data = config.load()
        data["review"] = {"enabled": True, "rounds": 3, "agent": {"preset": "pi"}}
        config.save(data)
        self.assertEqual(config.review(), {"enabled": True, "agent": {"preset": "pi"}})
        config.set_review(enabled=False)
        self.assertEqual(config.load()["review"], {"enabled": False, "agent": {"preset": "pi"}})  # dropped once saved

    def test_set_review_refuses_what_it_cant_keep(self):
        self.login_shell("claude")
        before = config.load()["review"]
        for argv in (("--agent", "codex"), ("--custom", "my-review"),
                     ("--custom", "my-review {prompt} {nope}"), ()):  # fmt: skip
            self.assertEqual(self.main("set-review", *argv), 2, argv)
            self.assertEqual(len(self.err.splitlines()), 1, self.err)
        self.assertEqual(config.load()["review"], before)

    def test_the_review_instructions_are_edited_shown_and_reset_apart(self):
        mine = self.base / "config/omaintain/review.md"
        self.assertEqual(self.main("instructions", "edit", "--review"), 0, self.err)
        self.assertEqual(self.out, f"{mine}\n")
        self.assertEqual(mine.read_text(), (ROOT / "prompts/review.md").read_text())
        mine.write_text("review mine\n")
        self.assertEqual(self.main("instructions", "show", "--review"), 0)
        self.assertEqual(self.out, f"user: {mine}\n\nreview mine\n")
        self.assertFalse(self.override().exists())  # the conflict's are not touched
        self.assertEqual(self.main("instructions", "reset", "--review"), 0)
        self.assertFalse(mine.exists())

    # -- the custom command

    def test_set_agent_custom_saves_the_command(self):
        self.login_shell()
        command = "my-job --task {prompt} --files {files} --home ${HOME}"
        self.assertEqual(self.main("set-agent", "--custom", command), 0, self.err)
        self.assertEqual(config.load()["agent"], {"custom": command})
        self.assertEqual(agents.chosen().command, command)

    def test_set_agent_custom_refuses_what_a_run_could_not_start(self):
        self.login_shell()
        for command in ("", "   ", "my-job", "my-job {prompt}\nrm -rf ~", "my-job {prompt} {nope}", "my-job {prompt} {Files}"):
            self.assertEqual(self.main("set-agent", "--custom", command), 2, command)
            self.assertEqual(len(self.err.splitlines()), 1, self.err)
        self.assertNotIn("agent", config.load())

    def test_set_agent_custom_refuses_a_placeholder_that_is_not_written_bare(self):
        """A value is quoted for the command; inside the user's own quotes, backticks or ${...} it would arrive wrong."""
        self.login_shell()
        for command in (
            "cat '{prompt}'",
            'my-job {prompt} "{files}"',
            "my-job {prompt} \"a $(echo 'x') {files}\"",
            "my-job `cat {prompt}`",
            "my-job \\{prompt}",
            "my-job ${X:-{prompt}}",
            "my-job $'{prompt}'",
        ):
            self.assertEqual(self.main("set-agent", "--custom", command), 2, command)
            self.assertIn("bare", self.err, command)
            self.assertEqual(len(self.err.splitlines()), 1, self.err)
        self.assertNotIn("agent", config.load())

    def test_set_agent_custom_takes_placeholders_written_bare_and_inside_a_command_substitution(self):
        self.login_shell()
        for command in ACCEPTED + (
            'pi -p "$(cat {prompt})"',
            "job --files {files} -- {prompt} 'literal {braces}' \"it's\" \\' {checkout}",
            "job $( (cat {prompt}) ) {fork}",
            *(preset.command.replace("{flags}", "") for preset in agents.PRESETS),
        ):
            self.assertEqual(agents.custom_problem(command), "", command)

    def test_set_agent_custom_refuses_a_placeholder_the_shell_would_evaluate(self):
        """Arithmetic, [[ ]], assignments and builtins such as let, declare, printf -v or eval read a value as code:
        a subscript in a file name upstream chose, x[$(cmd)], runs cmd even quoted."""
        self.login_shell()
        for command in (
            "printf '%s\\n' $(({files})) {prompt}",
            "my-job $(({files})) {prompt}",
            "my-job {prompt} $(( $(echo {files}) ))",
            "my-job {prompt} $[{pr}]",
            "(( {pr} )); my-job {prompt}",
            "[[ {pr} -eq 1 ]] && my-job {prompt}",
            "[ {pr} -eq 1 ] && my-job {prompt}",
            "let {pr}; my-job {prompt}",
            "declare -i n={pr}; my-job {prompt}",
            "printf -v {files} x; my-job {prompt}",
            "command -p let {pr}; my-job {prompt}",
            "eval {files}; my-job {prompt}",
            "x={files} my-job {prompt}",
            "a[{files}]=1; my-job {prompt}",
            "a=( {files} ); my-job {prompt}",
            "for f in {files}; do my-job {prompt}; done",
            "case {files} in *) my-job {prompt};; esac",
            "{prompt} --go",
            "$(cat {prompt}) --go",
            "exec {files} {prompt}",
            "echo {prompt}; {l,}et {files}",
            "{let,/bin/true} {files}; my-job {prompt}",
            "l?t {files}; my-job {prompt}",
            "[l]et {files}; my-job {prompt}",
            "printf {files}; my-job {prompt}",
            "printf -v x {files}; my-job {prompt}",
            "printf -- {files}; my-job {prompt}",
            "printf '-v' {files} {prompt}",
            "printf \"-v\" {files} {prompt}",
            "printf \\-v {files} {prompt}",
            "printf ''-v {files} {prompt}",
            "printf $'-v' {files} {prompt}",
            "printf \"$x\" {files}; my-job {prompt}",
            "printf %s[ab] {files}; my-job {prompt}",
            "'l'et {files}; my-job {prompt}",
            "printf \"$(cat {prompt})\" {files}",
        ):
            self.assertEqual(self.main("set-agent", "--custom", command), 2, command)
            self.assertIn("argument of a program", self.err, command)
            self.assertEqual(len(self.err.splitlines()), 1, self.err)
        self.assertNotIn("agent", config.load())

    def test_hostile_file_names_run_nothing_in_any_command_set_agent_takes(self):
        """Each accepted placement run by bash with names that are code in every shell context we know of."""
        names = ["x[$(touch pwned)]", "-v", "a[$(touch pwned)]", "$(touch pwned)", "`touch pwned`", "'; touch pwned; '"]
        bin_dir, checkout = self.base / "job-bin", self.base / "checkout"
        bin_dir.mkdir()
        checkout.mkdir()
        (bin_dir / "my-job").write_text('#!/bin/sh\nexit 0\n')
        (bin_dir / "my-job").chmod(0o755)
        facts = agents.Facts("me/app", "main", "main", "abc", names, "sync/upstream", 7, str(checkout), parent="up/app")
        prompt = self.base / "prompt.md"
        prompt.write_text("hi\n")
        for text in ACCEPTED:
            self.assertEqual(agents.custom_problem(text), "", text)
            line = agents.command(agents.Preset("custom", "the custom command", "", text), str(prompt), facts)
            env = {"PATH": f"{bin_dir}:/usr/bin:/bin"}
            subprocess.run(["bash", "-c", line], cwd=checkout, env=env, capture_output=True, check=False)
            self.assertFalse((checkout / "pwned").exists(), text)

    def test_a_stored_custom_command_with_a_quoted_placeholder_warns_and_claims_nothing(self):
        self.login_shell("claude")
        config.set_agent({"custom": "cat '{prompt}'"})  # saved by hand, or by an older engine
        self.conflict()
        before = self.refs()
        (warning,) = self.run_forks()
        self.assertTrue(warning.startswith("me/app: the custom agent command can't start: {prompt} "), warning)
        self.assertEqual((self.refs(), self.creates(), self.spawned), (before, [], []))

    def test_the_custom_command_gets_each_placeholder_as_one_quoted_argument(self):
        self.login_shell()
        names = ('"quoted".md', "$(touch pwned)", "a'b.md")
        command = "my-job --task {prompt} --files {files} --fork {fork} --upstream {upstream} --branch {branch} --pr {pr} --in {checkout}"
        self.assertEqual(self.main("set-agent", "--custom", command), 0, self.err)
        self.conflict(*names)
        self.assertEqual(self.run_forks(), [])
        bin_dir = self.base / "job-bin"
        bin_dir.mkdir()
        (bin_dir / "my-job").write_text('#!/bin/sh\nfor a in "$@"; do printf "%s\\0" "$a"; done > "$OUT"\n')
        (bin_dir / "my-job").chmod(0o755)
        here, out = self.base / "here", self.base / "args"
        here.mkdir()
        env = {"PATH": f"{bin_dir}:/usr/bin:/bin", "OUT": str(out)}
        subprocess.run(["/bin/sh", "-c", self.command_run()], cwd=here, env=env, check=True)
        got = out.read_text().split("\0")[:-1]
        checkout = str(self.agent_dir() / "me-app")
        prompt = str(self.agent_dir() / "me-app.prompt.md")
        self.assertEqual(
            got,
            ["--task", prompt, "--files", *names, "--fork", "me/app", "--upstream", "up/app", "--branch", "sync/upstream", "--pr", "1", "--in", checkout],
        )
        self.assertEqual(list(here.iterdir()), [])  # nothing a file name said was run
        self.assertIn("me/app: started the custom command (default model, default effort) on the conflicts, writing to " + str(self.agent_dir() / "me-app.log"), self.said)

    def test_a_plain_shell_command_resolves_and_pushes_a_scratch_conflict(self):
        """The custom command proven end to end on the bare repos: the engine claims, the command it would start runs
        as started (its cwd and env), gets each value as one argument, merges upstream and pushes the branch."""
        self.scratch_conflict(lambda argv, kwargs: ["/bin/sh", "-c", argv[-1]])

    def test_a_scheduled_run_starts_the_scratch_command_in_a_unit_of_its_own(self):
        """As a timer's run does: through systemd-run, whose own expansion of ${...} would empty each value. The
        stand-in of the tests runs it, which refuses a command systemd would expand. Not the wake at its exit, which
        tends the fork against GitHub itself once the command exited 0: the claim tests cover it."""
        at = lambda argv: argv.index("--after")  # noqa: E731
        self.scratch_conflict(lambda argv, kwargs: [argv[0], "--wait", *argv[1 : at(argv)], *argv[at(argv) + 2 :]], under_systemd=True)

    def scratch_conflict(self, run_as, under_systemd=False):
        self.login_shell()
        os.environ["SHELL"] = "/bin/sh" if under_systemd else os.environ["SHELL"]  # the unit's PATH, not the fixture's
        names = ("$(touch pwned)", "a'b.md", "two words.md")
        script = (
            'p=$1 c=$2 b=$3; shift 3; cd "$c" || exit 1; printf "%s\\0" "$p" "$c" "$b" "$@" > "$p.args"; '
            'git merge -q --no-edit upstream/main; for f in "$@"; do printf "both lines\\n" > "$f"; git add -- "$f"; done; '
            'git commit -q --no-edit && git push -q origin "HEAD:$b"'
        )
        command = f"sh -c '{script}' resolve {{prompt}} {{checkout}} {{branch}} {{files}}"
        self.assertEqual(self.main("set-agent", "--custom", command), 0, self.err)
        self.conflict(*names)
        with mock.patch.dict(os.environ, {"INVOCATION_ID": "run" if under_systemd else ""}):
            self.assertEqual(self.run_forks(), [])
        ((argv, kwargs),) = self.spawned
        self.assertEqual(argv[0][0], "systemd-run" if under_systemd else sys.executable)
        self.assertEqual(argv[0][-3:-1], [os.environ["SHELL"], "-lc"])
        done = subprocess.run(run_as(argv[0], kwargs), cwd=kwargs["cwd"], env=kwargs["env"], capture_output=True, text=True, timeout=120)
        self.assertEqual(done.returncode, 0, done.stderr)
        prompt, checkout = self.agent_dir() / "me-app.prompt.md", self.agent_dir() / "me-app"
        got = Path(f"{prompt}.args").read_text().split("\0")[:-1]
        self.assertEqual(got, [str(prompt), str(checkout), "sync/upstream", *names])
        self.assertFalse((checkout / "pwned").exists() or Path(kwargs["cwd"], "pwned").exists())
        tip = self.git("rev-parse", "refs/heads/sync/upstream", cwd=self.origin)
        theirs = self.git("rev-parse", "refs/heads/main", cwd=self.upstream)
        self.assertEqual(self.git("merge-base", "--is-ancestor", theirs, tip, cwd=self.origin), "")
        for name in names:
            self.assertEqual(self.git("show", f"{tip}:{name}", cwd=self.origin), "both lines")

    def test_file_names_reach_the_command_byte_for_byte(self):
        """git's names as git has them: leading blanks kept, bytes that aren't UTF-8 kept."""
        self.login_shell()
        names = ("  leading.txt", os.fsdecode(b"bad\xff.md"))
        self.assertEqual(self.main("set-agent", "--custom", "my-job {prompt} {files}"), 0, self.err)
        self.conflict(*names)
        self.assertEqual(self.run_forks(), [])
        out = self.base / "args"
        script = 'my-job() { for a in "$@"; do printf "%s\\0" "$a"; done > "$OUT"; }; '
        subprocess.run(["/bin/bash", "-c", script + self.command_run()], env={"OUT": str(out)}, check=True)
        got = out.read_bytes().split(b"\0")[:-1]
        self.assertEqual(got[1:], [os.fsencode(name) for name in names])
        prompt = (self.agent_dir() / "me-app.prompt.md").read_text()
        self.assertIn("  leading.txt, bad�.md", prompt)

    def test_a_placeholder_without_a_value_is_an_empty_argument(self):
        preset = agents.Preset("custom", "the custom command", "", "job {pr} {files}")
        facts = agents.Facts("me/app", "main", "main", "abc", [], "sync/upstream", None, "/c", parent="up/app")
        shell = agents.command(preset._replace(command="/usr/bin/printf '<%s>' {pr} {files}"), "/p", facts)
        self.assertEqual(subprocess.check_output(["/bin/sh", "-c", shell], text=True), "<>")

    def test_shell_braces_that_are_no_placeholder_are_left_as_they_are(self):
        preset = agents.Preset("custom", "the custom command", "", "job {prompt} ${HOME} {a,b} { x; }")
        self.assertTrue(agents.command(preset, "/p q").endswith('job "${__ofm_prompt_0}" ${HOME} {a,b} { x; }'))

    def test_a_value_runs_nothing_even_inside_quotes_set_agent_refuses(self):
        template = "/usr/bin/printf '<%s>' {files} \"{files}\" \"$(/usr/bin/printf %s {files})\" '{files}' {prompt}"
        name = "$(touch pwned)`touch pwned2`"
        facts = agents.Facts("me/app", "main", "main", "abc", [name], "sync/upstream", None, "/c")
        shell = agents.command(agents.Preset("custom", "the custom command", "", template), "/p", facts)
        here = self.base / "here"
        here.mkdir()
        out = subprocess.check_output(["/bin/sh", "-c", shell], cwd=here, text=True)
        self.assertEqual(list(here.iterdir()), [])
        self.assertTrue(out.startswith(f"<{name}>"), out)  # unquoted, as the README shows: one argument
        self.assertIn(f"<{name}>", out[len(name) + 2 :])  # inside $( ) too

    # -- the instructions

    def test_the_users_instructions_reach_the_agent(self):
        self.login_shell("claude")
        self.override().parent.mkdir(parents=True, exist_ok=True)
        self.override().write_text("Run make check\n")
        self.conflict()
        self.assertEqual(self.run_forks(), [])
        text = (self.agent_dir() / "me-app.prompt.md").read_text()
        self.assertIn("Run make check", text)
        self.assertNotIn("BLOCKED:", text)

    def test_an_empty_override_counts_as_missing(self):
        self.override().parent.mkdir(parents=True, exist_ok=True)
        self.override().write_text("  \n")
        self.assertIn("## Review findings", agents.instructions())
        self.assertEqual(agents.instructions_in_use(), ("shipped", str(ROOT / "prompts/fork-conflicts.md")))

    def test_instructions_edit_copies_the_shipped_file_once_and_prints_its_path(self):
        self.assertEqual(self.main("instructions", "edit"), 0, self.err)
        self.assertEqual(self.out, f"{self.override()}\n")
        self.assertEqual(self.override().read_text(), (ROOT / "prompts/fork-conflicts.md").read_text())
        self.override().write_text("mine\n")
        self.assertEqual(self.main("instructions", "edit"), 0)
        self.assertEqual(self.override().read_text(), "mine\n")  # an edited copy is kept
        self.assertEqual(agents.instructions(), "mine\n")

    def test_instructions_show_says_which_file_is_in_use(self):
        self.assertEqual(self.main("instructions", "show"), 0)
        self.assertTrue(self.out.startswith(f"shipped: {ROOT / 'prompts/fork-conflicts.md'}\n"), self.out)
        self.assertIn("## Review findings", self.out)
        self.override().parent.mkdir(parents=True, exist_ok=True)
        self.override().write_text("mine\n")
        self.assertEqual(self.main("instructions", "show"), 0)
        self.assertEqual(self.out, f"user: {self.override()}\n\nmine\n")

    def test_instructions_reset_falls_back_to_the_shipped_file(self):
        self.assertEqual(self.main("instructions", "edit"), 0)
        self.override().write_text("mine\n")
        self.assertEqual(self.main("instructions", "reset"), 0)
        self.assertFalse(self.override().exists())
        self.assertIn("## Review findings", agents.instructions())
        self.assertEqual(self.main("instructions", "reset"), 0)  # nothing to remove is no failure

    # -- status

    def status_agent(self):
        self.assertEqual(self.main("status", "--json"), 0, self.err)
        return json.loads(self.out)["agent"]

    def test_status_says_which_agent_and_instructions_a_run_uses(self):
        bin_dir = self.login_shell("claude", "pi")
        installed = [
            {"id": "claude", "name": "Claude Code", "path": str(bin_dir / "claude")},
            {"id": "pi", "name": "pi", "path": str(bin_dir / "pi")},
        ]
        self.assertEqual(self.status_agent(), {"chosen": {"preset": "claude"}, "installed": installed, "instructions": "shipped", "model": None, "effort": None})
        self.main("set-agent", "--custom", "job {prompt}")
        self.main("instructions", "edit")
        self.assertEqual(self.status_agent(), {"chosen": {"custom": "job {prompt}"}, "installed": installed, "instructions": "user", "model": None, "effort": None})

    def test_status_with_no_agent_has_none_chosen(self):
        self.login_shell()
        self.assertEqual(self.status_agent(), {"chosen": None, "installed": [], "instructions": "shipped", "model": None, "effort": None})


class Quota(unittest.TestCase):
    """A run that ended on its harness's usage limit, in one sentence with when the limit resets."""

    def test_each_harness_limit_is_one_sentence_with_its_reset(self):
        claude = "[session] model x · cwd /tmp/c · session_id 0f3a\n[tool] Bash ls\n[tool result]\nworking\n"
        logs = {
            claude + "[assistant] You've hit your 5-hour limit · resets 9:10pm (UTC)\n[result ERROR] success · 14 turns · $0.76\n":
                "Claude hit its usage limit, resets 9:10pm",
            claude + "[result ERROR] error · 1 turns\nWeekly limit reached ∙ resets Oct 6, 1pm\n": "Claude hit its usage limit, resets Oct 6, 1pm",
            "working\nClaude AI usage limit reached|1764738600\n": "Claude hit its usage limit",
            "working\n■ You've hit your usage limit. Upgrade to Pro (https://chatgpt.com/pricing) or try again at 9:10 PM.\n":
                "Codex hit its usage limit, resets 9:10 PM",
            "working\nYou've hit your usage limit. Try again in 2 days 3 hours.\n": "Codex hit its usage limit, resets in 2 days 3 hours",
            "working\nYou have exhausted your capacity on this model. Your quota will reset after 2h30m15s.\n":
                "Gemini hit its usage limit, resets in 2h30m15s",
            "working\nError: [429] RESOURCE_EXHAUSTED: Quota exceeded for quota metric\n": "Gemini hit its usage limit",
        }  # fmt: skip
        for log, said in logs.items():
            self.assertEqual(agents.quota(log), said, log)

    def test_any_other_failure_and_older_lines_are_no_limit(self):
        self.assertEqual(agents.quota(""), "")
        self.assertEqual(agents.quota("ls: cannot access 'node_modules': No such file or directory\n"), "")
        quoted = "[tool result]\nYou've hit your 5-hour limit · resets 9:10pm\n" + "more work\n" * 20 + "Error: the build broke\n"
        self.assertEqual(agents.quota(quoted), "")  # a test file the agent read, long before it failed

    def test_limit_words_in_a_tool_result_at_the_end_are_no_limit(self):
        read = "[tool] Read README.md\n[tool result]\nREADME: limit · resets tomorrow\nError: build failed\n"
        self.assertEqual(agents.quota("[assistant] Let me read it\n" + read), "")
        self.assertEqual(agents.quota(read + "[result ERROR] error · 3 turns · $0.10 · 5.0s\n"), "")
        self.assertEqual(agents.quota("README: limit · resets tomorrow\nError: build failed\n"), "")  # a plain harness's

    def test_reset_time_is_parsed_where_the_harness_says_it(self):
        now = datetime.datetime(2026, 12, 3, 7, 6, tzinfo=UTC)
        at = lambda *parts: datetime.datetime(*parts, tzinfo=UTC)  # noqa: E731
        logs = {
            "[assistant] You've hit your 5-hour limit · resets 7:20am (UTC)\n[result ERROR] error · 1 turns\n": at(2026, 12, 3, 7, 20),
            "[assistant] You've hit your 5-hour limit · resets 6am (UTC)\n": at(2026, 12, 4, 6, 0),  # tomorrow's
            "[result ERROR] error\nWeekly limit reached ∙ resets Dec 6, 1pm (UTC)\n": at(2026, 12, 6, 13, 0),
            "working\nYou've hit your usage limit. Try again in 2 days 3 hours.\n": at(2026, 12, 5, 10, 6),
            "working\nYour quota will reset after 2h30m15s. exhausted your capacity\n": None,  # no reset after the words
            "working\nYou have exhausted your capacity on this model. Your quota will reset after 2h30m15s.\n": at(2026, 12, 3, 9, 36, 15),
            "working\nClaude AI usage limit reached|1764738600\n": None,
            "Error: build failed\n": None,
            "[assistant] You've hit your 5-hour limit · resets 7:20am (PST)\n": None,  # a zone it can't read: the next hourly run
        }  # fmt: skip
        for log, when in logs.items():
            self.assertEqual(agents.resets(log, now), when, log)

    def test_local_reset_uses_the_offset_on_the_reset_date(self):
        in_zone(self, "America/New_York")
        now = datetime.datetime(2026, 10, 31, 18, tzinfo=UTC)  # 2pm EDT
        for clock, day in (("Nov 2, 1pm", 2), ("1pm", 1)):
            with self.subTest(clock=clock):
                log = f"[assistant] Weekly limit reached ∙ resets {clock}\n"
                self.assertEqual(agents.resets(log, now), datetime.datetime(2026, 11, day, 18, tzinfo=UTC))  # 1pm EST


if __name__ == "__main__":
    unittest.main()

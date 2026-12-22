"""With a fork's local checks on, its command on the runner says whether a commit passed, not GitHub's check runs: the
sync PR merges and the default branch is tagged by it."""

# pyright: basic

import os
import shlex
import stat
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.dont_write_bytecode = True
from engine import agents, changelog, checks, config, sync
from support import load_entry  # noqa: F401  (loads the stand-ins every test file needs)
from test_settings import SettingsCase

CONTEXT = "omaintain/local-checks"


class ChecksCase(SettingsCase):
    def setUp(self):
        super().setUp()
        self.children = []  # the checks started and not yet waited for

        def spawn(*args, **kwargs):
            self.children.append(subprocess.Popen(*args, **kwargs))
            return self.children[-1]

        patches = (
            mock.patch.object(sync, "spawn", spawn),
            mock.patch.dict(os.environ, {"SHELL": "/bin/sh"}),
            mock.patch.object(changelog, "start"),  # this case only starts real children for local checks
        )
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        self.addCleanup(self.finish)
        config.set_fork("me/app", "localChecks", True)
        config.set_setting("agent", False)  # real children run here: no agent takes a failing check
        config.set_check_command("me/app", "test -f README")
        self.gh.workflows, self.gh.default_runs = 1, []  # Actions is off: GitHub never runs a check
        self.gate = self.base / "gate"

    def waiting(self):
        """A command that runs until the gate is there."""
        config.set_check_command("me/app", f"while [ ! -e {self.gate} ]; do sleep 0.05; done")

    def finish(self):
        """Every check started so far has ended; how many there were."""
        self.gate.touch()
        count = len(self.children)
        for child in self.children:
            child.wait(30)
        self.children.clear()
        self.gate.unlink()
        return count

    def held(self, sha, suffix):
        return self.base / "state/omaintain/checks/me-app" / (sha + suffix)

    def posted(self, sha):
        return [state for commit, state, context in self.gh.posted if (commit, context) == (sha, CONTEXT)]

    def merges(self):
        return [call for call in self.gh.calls if call[:2] == ("pr", "merge")]


class Merging(ChecksCase):
    def test_the_check_starts_on_the_sync_prs_head_and_a_pass_merges_it(self):
        head = self.open_sync_pr()
        self.assertEqual(self.said[-2:], [f"me/app: local checks started on {head[:7]}", "me/app: sync PR #1 waits for its checks"])
        self.assertEqual((self.finish(), self.gh.prs[0]["number"]), (1, 1))
        self.assertEqual(self.run_forks(), [])
        self.assertIn("me/app: merged PR #1", self.said)
        self.assertEqual((self.gh.prs, self.posted(head), self.finish()), ([], ["pending", "success"], 0))
        self.assertEqual(self.merges(), [("pr", "merge", "1", "--merge", "--delete-branch", "--match-head-commit", head)])

    def test_a_failed_check_warns_and_does_not_merge(self):
        config.set_check_command("me/app", "echo broken; exit 3")
        head = self.open_sync_pr()
        self.finish()
        for _ in range(2):  # and a later run doesn't run it again
            self.assertEqual(self.run_forks(), ["me/app: sync PR #1 checks failed: local checks"])
        self.assertEqual((len(self.gh.prs), self.merges(), self.finish()), (1, [], 0))
        self.assertEqual(self.posted(head), ["pending", "failure"])
        self.assertEqual(self.held(head, ".log").read_text(), "broken\n")
        self.assertEqual(self.status_fork()["needsYou"], [{"kind": "checks-failed", "text": "sync PR #1 checks failed: local checks"}])

    def test_a_running_check_makes_the_run_wait(self):
        self.waiting()
        head = self.open_sync_pr()
        self.said.clear()
        self.assertEqual(self.run_forks(), [])
        self.assertEqual((self.said, len(self.children), self.merges()), (["me/app: sync PR #1 waits for its checks"], 1, []))
        fork = self.status_fork()
        self.assertEqual((fork["pr"]["checks"], fork["check"]), ("pending", {"sha": head, "state": "running", "log": str(self.held(head, ".log")), "timedOut": False}))
        self.assertEqual(self.posted(head), ["pending"])
        self.finish()
        fork = self.status_fork()
        self.assertEqual((fork["pr"]["checks"], fork["check"]["state"]), ("passed", "passed"))
        self.assertEqual(self.run_forks(), [])
        self.assertEqual(self.gh.prs, [])

    def test_required_checks_that_cannot_run_are_merged_past_as_admin(self):
        self.gh.required, self.gh.blocks = ["ci"], True
        head = self.open_sync_pr()
        self.finish()
        self.assertEqual(self.run_forks(), [])
        asked = ("pr", "merge", "1", "--merge", "--delete-branch", "--match-head-commit", head)
        self.assertEqual((self.merges(), self.gh.prs), ([asked, (*asked, "--admin")], []))

    def test_a_branch_that_requires_no_checks_is_not_merged_as_admin(self):
        self.gh.blocks = True  # its protection asks for a review, say
        self.open_sync_pr()
        self.finish()
        self.assertEqual(len(self.run_forks()), 1)
        self.assertEqual((len(self.merges()), len(self.gh.prs)), (1, 1))

    def test_without_local_checks_nothing_merges_as_admin(self):
        config.set_fork("me/app", "localChecks", False)
        self.gh.required, self.gh.blocks, self.gh.default_runs = ["ci"], True, ["completed success ci"]
        self.commit_to(self.upstream, "a.txt", "1")
        self.assertEqual(len(self.run_forks()), 1)
        self.assertEqual((len(self.merges()), len(self.gh.prs), self.finish(), self.gh.posted), (1, 1, 0, []))

    def test_a_result_is_of_its_commit(self):
        config.set_setting("merge", False)
        head = self.open_sync_pr()
        self.finish()
        self.assertEqual((self.run_forks(), self.finish()), ([], 0))  # passed, and left for the user to merge
        self.commit_to(self.origin, "own.txt", "1")
        self.assertEqual(self.run_forks(), [])  # the fork's own commit moves the branch
        moved = self.tip("sync/upstream")
        self.assertNotEqual(moved, head)
        self.assertEqual((self.finish(), self.posted(moved)), (1, ["pending"]))
        self.assertEqual((checks.state("me/app", head, "test -f README"), checks.state("me/app", moved, "test -f README")), ("passed", "passed"))
        self.assertEqual(checks.state("me/app", self.seed, "test -f README"), "")

    def test_the_check_runs_through_the_login_shell_at_the_root_of_a_clean_checkout(self):
        out = self.base / "out"
        out.mkdir()
        steps = f'pwd > {out}/where && git rev-parse HEAD > {out}/sha && git status --porcelain > {out}/dirty && echo "$TMPDIR" > {out}/tmp'
        config.set_check_command("me/app", f'{steps} && touch "$TMPDIR/junk" node_modules && for n in 1 2; do test -f a.txt || exit 1; done')
        head = self.open_sync_pr()
        self.assertEqual(self.children[0].args[:2], ["/bin/sh", "-lc"])
        deadline = shlex.join([checks.agents.DEADLINE, str(checks.LIMIT), f"{checks.TAG}={checks.record('me/app', head)['tag']}", str(self.held(head, ".timedout")), "/bin/sh", "-c"])
        self.assertIn(deadline, self.children[0].args[2])  # the check's own command, under its deadline
        self.finish()
        read = lambda name: (out / name).read_text().strip()
        self.assertEqual((read("where"), read("sha"), read("dirty")), (str(self.held(head, ".run") / "checkout"), head, ""))
        self.assertEqual(read("tmp"), str(self.held(head, ".run") / "tmp"))
        self.assertFalse(self.held(head, ".run").exists())  # its temp folder and its checkout went with it
        self.assertEqual(stat.S_IMODE(self.held(head, ".log").stat().st_mode), 0o600)
        self.assertEqual(checks.state("me/app", head, config.fork_options("me/app")["checkCommand"]), "passed")

    def test_a_check_that_ended_without_an_exit_code_runs_again(self):
        head = self.open_sync_pr()
        self.finish()
        self.held(head, ".done").unlink()  # as when the runner went down under it
        self.assertEqual((self.run_forks(), self.finish()), ([], 1))
        self.assertEqual(self.run_forks(), [])
        self.assertEqual(self.gh.prs, [])

    def test_a_changed_command_runs_on_the_same_commit_again(self):
        config.set_check_command("me/app", "exit 1")
        self.open_sync_pr()
        self.finish()
        config.set_check_command("me/app", "true")
        self.assertEqual((self.run_forks(), self.finish()), ([], 1))
        self.assertEqual(self.run_forks(), [])
        self.assertEqual(self.gh.prs, [])

    def test_sync_now_runs_a_failed_check_again(self):
        config.set_check_command("me/app", f"test -e {self.base}/fixed")
        head = self.open_sync_pr()
        self.finish()
        (self.base / "fixed").touch()
        self.assertEqual((len(self.run_forks()), self.finish()), (1, 0))
        self.assertEqual((self.run_forks(now=True), self.finish()), ([], 1))
        self.assertEqual(self.run_forks(), [])
        self.assertEqual((self.gh.prs, self.posted(head)), ([], ["pending", "failure", "pending", "success"]))

    def test_local_checks_without_a_command_need_the_user(self):
        config.set_check_command("me/app", "")
        self.commit_to(self.upstream, "a.txt", "1")
        self.assertEqual(self.run_forks(), ["me/app: local checks are on without a command: set the fork's check command"])
        self.assertEqual((len(self.gh.prs), self.finish()), (1, 0))

    def test_a_dry_run_and_a_status_start_no_check(self):
        config.set_fork("me/app", "localChecks", False)
        self.open_sync_pr()
        config.set_fork("me/app", "localChecks", True)
        self.assertEqual(self.run_forks(dry=True), [])
        self.assertEqual((self.status_fork()["pr"]["checks"], self.status_fork()["check"]), ("pending", None))
        self.assertEqual((self.finish(), self.gh.posted), (0, []))

    def test_a_status_github_refuses_is_a_warning_and_is_posted_by_the_next_run(self):
        self.gh.checks_down = True
        self.commit_to(self.upstream, "a.txt", "1")
        warnings, head = self.run_forks(), self.tip("sync/upstream")
        self.assertEqual(warnings, [f"me/app: posting the local checks of {head[:7]} to GitHub failed (exit 1): gh: Server Error (HTTP 502)"])
        self.gh.checks_down, self.gh.posted = False, []
        self.finish()
        self.assertEqual(self.run_forks(), [])
        self.assertEqual((self.posted(head), self.gh.prs), (["success"], []))

    def test_a_result_github_refused_is_posted_after_its_pr_merged(self):
        head = self.open_sync_pr()
        self.finish()
        self.gh.checks_down = True
        self.assertEqual(self.run_forks(), [f"me/app: posting the local checks of {head[:7]} to GitHub failed (exit 1): gh: Server Error (HTTP 502)"])
        self.assertEqual((self.gh.prs, self.posted(head)), ([], ["pending"]))
        self.gh.checks_down = False
        self.assertEqual(self.run_forks(), [])
        self.assertEqual(self.posted(head), ["pending", "success"])

    def test_a_check_that_ends_after_its_branch_moved_on_is_posted_too(self):
        self.waiting()
        head = self.open_sync_pr()
        self.commit_to(self.origin, "own.txt", "1")
        self.run_forks()
        self.assertNotEqual(self.tip("sync/upstream"), head)
        self.finish()
        config.set_fork("me/app", "localChecks", False)  # and whether or not the switch is still on
        self.run_forks()
        self.assertEqual(self.posted(head), ["pending", "success"])

    def test_workflows_github_turned_off_are_no_warning(self):
        self.gh.workflow_states = ["disabled_inactivity CI"]
        self.assertEqual(self.run_forks(), [])
        config.set_fork("me/app", "localChecks", False)
        self.assertEqual(len(self.run_forks()), 1)


class TimedOut(ChecksCase):
    def test_a_check_over_its_time_limit_is_stopped_with_all_it_started_and_fails(self):
        self.times_out("sleep 300 & echo $! > {started}; wait")

    def test_what_a_timed_out_check_started_in_a_session_of_its_own_is_stopped_too(self):
        self.times_out("setsid sleep 300 & echo $! > {started}; wait")

    def test_what_a_timed_out_check_left_to_init_is_stopped_too(self):
        self.times_out("(setsid sleep 300 & echo $! > {started}); sleep 300")

    def times_out(self, command):
        """A check whose command starts a `sleep` that writes its pid to {started}, over the limit."""
        started = self.base / "started"
        config.set_check_command("me/app", command.format(started=started))
        head = self.open_sync_pr()
        self.addCleanup(subprocess.run, ["pkill", "-KILL", "-g", str(self.children[0].pid)], check=False)  # when it fails
        for _ in range(200):
            if started.exists() and started.read_text().strip():
                break
            time.sleep(0.05)
        sleeper = int(started.read_text())
        self.addCleanup(subprocess.run, ["kill", "-KILL", str(sleeper)], check=False, stderr=subprocess.DEVNULL)
        with mock.patch.object(checks, "LIMIT", 0):
            self.assertEqual(self.run_forks(), ["me/app: sync PR #1 checks failed: local checks"])
        self.children[0].wait(10)  # the check's shell, and the sleep it started in the background
        for _ in range(100):
            if not Path(f"/proc/{sleeper}").exists():
                break
            time.sleep(0.05)
        self.assertFalse(Path(f"/proc/{sleeper}").exists())
        self.assertFalse(self.held(head, ".run").exists())  # its checkout goes as when it ends
        self.assertRegex(self.held(head, ".log").read_text(), r"\ntimed out after \d+ min: stopped\n$")
        self.assertEqual((self.status_fork()["check"]["state"], self.status_fork()["check"]["timedOut"]), ("failed", True))
        self.assertEqual(self.run_forks(), ["me/app: sync PR #1 checks failed: local checks"])  # not run again
        self.assertEqual((self.posted(head), len(self.children)), (["pending", "failure"], 1))


    def test_a_check_at_its_deadline_ends_as_timed_out_without_the_engine(self):
        config.set_check_command("me/app", "sleep 3")  # it would pass, after the limit
        with mock.patch.object(checks, "LIMIT", 1):
            head, began = self.open_sync_pr(), time.monotonic()
            self.children[0].wait(10)  # no run looks at it meanwhile
            self.assertLess(time.monotonic() - began, 2.5)
            # its record is whole before any run looks: failed, its log saying why, its checkout gone
            self.assertEqual(self.held(head, ".done").read_text(), "124\n")
            self.assertFalse(self.held(head, ".run").exists())
            self.assertRegex(self.held(head, ".log").read_text(), r"\ntimed out after \d+ min: stopped\n$")
            self.assertEqual(self.run_forks(), ["me/app: sync PR #1 checks failed: local checks"])
        self.assertEqual(self.status_fork()["check"]["timedOut"], True)

    def test_a_check_that_exits_124_itself_failed_but_did_not_time_out(self):
        config.set_check_command("me/app", "exit 124")
        self.open_sync_pr()
        self.finish()
        self.assertEqual(self.run_forks(), ["me/app: sync PR #1 checks failed: local checks"])
        self.assertEqual((self.status_fork()["check"]["state"], self.status_fork()["check"]["timedOut"]), ("failed", False))

    def test_a_check_found_dead_without_an_exit_code_runs_again_however_late(self):
        gone = subprocess.Popen(["true"])
        gone.wait()  # the runner went down a minute in, and the engine looks hours later
        done, log = self.held("a" * 40, ".done"), self.held("a" * 40, ".log")
        checks.save("me/app", {"pid": gone.pid, "sha": "a" * 40, "command": "true", "done": str(done), "log": str(log), "at": 0})
        self.assertEqual(checks.state("me/app", "a" * 40, "true"), "")
        self.assertFalse(done.exists())

    def test_a_check_killed_while_it_cleaned_up_after_its_deadline_still_timed_out(self):
        gone = subprocess.Popen(["true"])
        gone.wait()  # its deadline stopped it, then its unit was killed before the done file was written
        sha = "a" * 40
        done, run = self.held(sha, ".done"), self.held(sha, ".run")
        (run / "checkout").mkdir(parents=True)
        self.held(sha, ".timedout").write_text("")
        checks.save("me/app", {"pid": gone.pid, "sha": sha, "command": "true", "done": str(done), "log": str(self.held(sha, ".log")), "at": 0})
        self.assertEqual(checks.state("me/app", sha, "true"), "failed")
        self.assertEqual(done.read_text(), "124\n")
        self.assertFalse(run.exists())
        self.assertEqual(checks.latest("me/app", "true")["timedOut"], True)

    def test_what_a_check_started_outside_its_group_is_stopped_at_its_deadline_too(self):
        started = self.base / "started"
        config.set_check_command("me/app", f"setsid sleep 300 & echo $! > {started}; wait")
        with mock.patch.object(checks, "LIMIT", 1):
            self.open_sync_pr()
            self.children[0].wait(10)  # no run looks at it meanwhile
        sleeper = int(started.read_text())
        self.addCleanup(subprocess.run, ["kill", "-KILL", str(sleeper)], check=False, stderr=subprocess.DEVNULL)
        self.assertFalse(Path(f"/proc/{sleeper}").exists() and Path(f"/proc/{sleeper}/stat").read_text().split()[2] != "Z")

    def test_a_check_gets_a_unit_of_its_own_whenever_the_user_has_a_systemd_session(self):
        with mock.patch.object(agents, "user_session", lambda: True, create=True):
            head = self.open_sync_pr()  # the tests' systemd-run runs it in the foreground
        self.assertRegex(checks.record("me/app", head).get("unit", ""), r"^omaintain-me-app-checks-\d+$")

    def test_a_check_in_a_unit_is_stopped_by_its_unit_whatever_its_name(self):
        done, log = self.held("a" * 40, ".done"), self.held("a" * 40, ".log")
        checks.save("me/app", {"unit": "old-name-checks-1", "sha": "a" * 40, "command": "true", "done": str(done), "log": str(log), "at": 0})
        (self.held("a" * 40, ".run") / "checkout").mkdir(parents=True)
        with mock.patch.object(checks.subprocess, "run", return_value=mock.Mock(returncode=0)) as ran:
            self.assertEqual(checks.state("me/app", "a" * 40, "true"), "failed")
        stopped = [call.args[0] for call in ran.call_args_list if call.args[0][2] != "is-active"]
        self.assertEqual(stopped, [["systemctl", "--user", "kill", "--signal=SIGKILL", "old-name-checks-1"], ["systemctl", "--user", "stop", "old-name-checks-1"]])
        self.assertEqual((done.read_text(), self.held("a" * 40, ".run").exists()), ("124\n", False))

class Staleness(ChecksCase):
    def test_an_open_pr_takes_upstreams_news_before_its_checks_start(self):
        config.set_check_command("me/app", "exit 1")
        head = self.open_sync_pr()
        self.finish()
        news = self.commit_to(self.upstream, "b.txt", "2")
        self.run_forks()
        moved = self.tip("sync/upstream")
        self.assertEqual(self.git("rev-list", "--parents", "-n1", moved, cwd=self.origin).split(), [moved, head, news])
        self.assertEqual((self.finish(), self.posted(moved)), (1, ["pending"]))

    def test_a_check_running_on_the_head_or_passed_there_holds_the_branch_still(self):
        self.waiting()
        config.set_setting("merge", False)
        head = self.open_sync_pr()
        self.commit_to(self.upstream, "b.txt", "2")
        for _ in range(2):  # while it runs, and once it passed and waits for its merge
            self.said.clear()
            self.assertEqual(self.run_forks(), [])
            self.assertEqual((self.tip("sync/upstream"), self.said[0]), (head, "me/app: new upstream commits wait for the next sync"))
            self.finish()

    def test_without_local_checks_upstreams_news_wait_for_the_next_sync(self):
        config.set_fork("me/app", "localChecks", False)
        head = self.open_sync_pr()
        self.commit_to(self.upstream, "b.txt", "2")
        self.assertEqual(self.run_forks(), [])
        self.assertEqual((self.tip("sync/upstream"), self.finish()), (head, 0))
        self.assertIn("me/app: new upstream commits wait for the next sync", self.said)


class Tagging(ChecksCase):
    def test_the_default_branch_is_tagged_by_its_local_result(self):
        config.set_fork("me/app", "tags", True)
        self.gh.default_runs = ["completed failure ci"]  # GitHub's runs have no say
        self.assertEqual(self.run_forks(), [])
        self.assertEqual(self.said[-2:], [f"me/app: local checks started on {self.seed[:7]}", f"me/app: main {self.seed[:7]} waits for its checks; not tagging yet"])
        self.assertEqual((self.finish(), self.git("tag", "--list", cwd=self.origin)), (1, ""))
        self.assertEqual(self.run_forks(), [])
        self.assertEqual((self.git("tag", "--list", cwd=self.origin), self.posted(self.seed)), ("v2026.105.1", ["pending", "success"]))

    def test_a_default_branch_that_fails_its_local_checks_gets_no_tag(self):
        config.set_fork("me/app", "tags", True)
        config.set_check_command("me/app", "false")
        self.run_forks()
        self.finish()
        self.assertEqual(self.run_forks(), [f"me/app: checks fail on main {self.seed[:7]}, not tagging"])
        self.assertEqual(self.git("tag", "--list", cwd=self.origin), "")


class Kept(ChecksCase):
    def test_what_older_checks_left_goes_when_the_next_one_starts(self):
        head = self.open_sync_pr()
        self.finish()
        old = [self.held("0" * 40, suffix) for suffix in (".json", ".log", ".done", ".run")]
        for path in old[:3]:
            path.write_text("0\n")
        (old[3] / "tmp").mkdir(parents=True)  # of a check that was killed
        for path in old:
            os.utime(path, (0, 0))
        config.set_check_command("me/app", "true")
        self.run_forks()
        self.finish()
        self.assertEqual([path.exists() for path in old], [False] * 4)
        self.assertTrue(self.held(head, ".json").exists())


if __name__ == "__main__":
    unittest.main()

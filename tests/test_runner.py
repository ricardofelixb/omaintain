"""Choosing the machine that runs the maintenance, and the panel's commands forwarded to it over ssh.

ssh goes through one runner, `runner.run`, which these tests replace with a stand-in that runs the remote command in
a local shell, the way the far side's login shell would, under a home folder of its own with its own PATH. So the
engine really is copied, unpacked and run there, and the quoting is checked by what arrives, without a network."""

# pyright: basic

import io
import json
import os
import pwd
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.dont_write_bytecode = True
from engine import agents, config, runner, schedule, tailnet
from support import ROOT, load_entry

TIMER = "omaintain.timer"
VERSION = (ROOT / "VERSION").read_text().strip()
USER = pwd.getpwuid(os.getuid()).pw_name
TOOLS = ("sh", "python3", "git", "tar", "cat", "mkdir", "mktemp", "rm", "id", "env", "dirname")
FAKES = {  # the far side's own commands: each logs what it was asked
    "gh": '[ "$1 $2" = "auth status" ] && [ -e "$HOME/.gh-logged-in" ]',
    "systemctl": 'echo "$*" >> "$HOME/systemctl.log"',
    "loginctl": 'echo "$*" >> "$HOME/loginctl.log"; [ ! -e "$HOME/.linger-refused" ]',
    # as the real one: the command runs with its two streams where the unit's properties say, the journal otherwise
    "systemd-run": 'echo "$*" >> "$HOME/systemd-run.log"; out=/dev/null err=/dev/null\n'
    'while [ "$1" != -- ]; do case "$1" in StandardOutput=file:*) out=${1#*file:} ;; StandardError=file:*) err=${1#*file:} ;; esac; shift; done\n'
    'shift; "$@" >"$out" 2>"$err"',
}


class RunnerCase(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.desk = self.base / "desk"
        env = {
            "HOME": str(self.desk),
            "XDG_CONFIG_HOME": str(self.desk / "config"),
            "XDG_STATE_HOME": str(self.desk / "state"),
        }
        self.local_calls = []  # what this machine's systemctl was asked, without --user
        self.ssh_calls = []  # (target, remote command, stdin)
        self.down = set()  # the targets ssh can't reach
        self.out, self.err = io.StringIO(), io.StringIO()
        for patch in (
            mock.patch.dict(os.environ, env),
            mock.patch.object(runner, "run", self.ssh),
            mock.patch.object(schedule, "systemctl", lambda *args: (self.local_calls.append(args), (0, ""))[1]),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        self.entry = load_entry()
        self.vps = self.machine("vps")
        config.set_enabled("me/app", True)
        schedule.keep(config.enabled_slugs())  # this machine runs the maintenance until another is chosen
        self.local_calls.clear()

    def machine(self, name, logged_in=True):
        """A far machine's home, with the tools a runner needs on its PATH."""
        home = self.base / name
        tools = home / "bin"
        tools.mkdir(parents=True)
        (home / "tmp").mkdir()
        for tool in TOOLS:
            (tools / tool).symlink_to(shutil.which(tool))
        for tool, body in FAKES.items():
            (tools / tool).write_text(f"#!/bin/sh\n{body}\n")
            (tools / tool).chmod(0o755)
        if logged_in:
            (home / ".gh-logged-in").touch()
        return home

    def ssh(self, argv, data=None, stream=False):
        """ssh as `runner.run` gives it, the remote command run by a shell on that machine."""
        options = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=5", "-o", "ServerAliveInterval=5"]
        self.assertEqual(argv[:-2], ["ssh", *options, "--"])
        target, command = argv[-2], argv[-1]
        self.ssh_calls.append((target, command, data))
        if target in self.down:
            return 255, "ssh: connect to host vps port 22: Connection refused"
        home = self.base / target
        env = {"HOME": str(home), "PATH": str(home / "bin"), "PYTHONDONTWRITEBYTECODE": "1", "LANG": "C.UTF-8",
               "TMPDIR": str(home / "tmp")}
        done = subprocess.run(["/bin/sh", "-c", command], input=data or b"", env=env, capture_output=True, check=False)
        out, err = done.stdout.decode(), done.stderr.decode()
        if stream:
            sys.stdout.write(out)
            return done.returncode, err
        return done.returncode, out + err

    def main(self, *argv, stdin=b""):
        with redirect_stdout(self.out), redirect_stderr(self.err), mock.patch.object(sys, "stdin", io.TextIOWrapper(io.BytesIO(stdin))):
            return self.entry.main(list(argv))

    def use(self, target):
        return self.main("runner", "use", target)

    def panel(self):
        """panel.json, without its mark of which choice of a runner this is."""
        held = json.loads((self.desk / "config/omaintain/panel.json").read_text())
        self.assertRegex(held.pop("selection"), r"^[0-9a-f]{16}$")
        return held

    def log(self, home, tool):
        path = home / f"{tool}.log"
        return path.read_text().splitlines() if path.exists() else []


class Use(RunnerCase):
    def test_two_pushes_unpack_in_folders_of_their_own(self):
        """A second push, from another panel, must not remove the folder the first is extracting into."""
        used = self.vps / "unpacked"
        tar = self.vps / "bin/tar"
        real = tar.resolve()
        tar.unlink()
        tar.write_text(f'#!/bin/sh\nfor a; do last=$a; done; echo "$last" >> "$HOME/unpacked"\nexec {real} "$@"\n')
        tar.chmod(0o755)
        self.assertTrue(runner.copy_engine("vps"))
        runner.copy_engine("vps")
        folders = used.read_text().splitlines()
        self.assertEqual(len(folders), 2)
        self.assertNotEqual(folders[0], folders[1], "each push has a folder of its own")
        self.assertEqual(sorted(path.name for path in (self.vps / ".local/share").iterdir()), ["omaintain"],
                         "and removes only its own, leaving none behind")

    def test_moving_the_maintenance_to_a_vps(self):
        self.assertEqual(self.use("vps"), 0, self.err.getvalue())
        engine = self.vps / ".local/share/omaintain"
        self.assertEqual((engine / "VERSION").read_text().strip(), VERSION)
        self.assertTrue(os.access(engine / "omaintain", os.X_OK))
        self.assertFalse((self.vps / ".local/share/omaintain.incoming").exists())
        held = json.loads((self.vps / ".config/omaintain/config.json").read_text())
        self.assertEqual(held["forks"], {"me/app": {"enabled": True}})
        self.assertIn(f"--user enable --now {TIMER}", self.log(self.vps, "systemctl"))
        self.assertTrue((self.vps / f".config/systemd/user/{TIMER}").exists())
        self.assertEqual(self.log(self.vps, "loginctl"), ["enable-linger --no-ask-password"])
        self.assertEqual(self.local_calls, [("disable", "--now", TIMER)])
        self.assertTrue((self.desk / "config/omaintain/config.json").exists())  # kept here
        self.assertEqual(self.panel(), {"runner": "vps"})
        said = self.out.getvalue().splitlines()
        self.assertIn(f"copied engine {VERSION} to vps", said)
        self.assertIn("sent this machine's config to vps", said)
        self.assertEqual(said[-1], "vps runs the maintenance")

    def test_a_target_with_the_engine_before_this_one_gets_this_one(self):
        engine = self.vps / ".local/share/omaintain"
        engine.mkdir(parents=True)
        (engine / "VERSION").write_text("0.4.0\n")  # the release before runners: no `runner`, no `--here`
        (engine / "omaintain").write_text('#!/bin/sh\necho "usage: omaintain" >&2\nexit 2\n')
        (engine / "omaintain").chmod(0o755)
        self.assertEqual(self.use("vps"), 0, self.err.getvalue())
        self.assertEqual((engine / "VERSION").read_text().strip(), VERSION)
        self.assertIn("sent this machine's config to vps", self.out.getvalue().splitlines())
        self.assertEqual(self.main("set", "merge", "off"), 0, self.err.getvalue())

    def test_a_target_with_this_engine_already_is_not_said_to_get_a_copy(self):
        self.assertEqual(self.use("vps"), 0, self.err.getvalue())
        self.assertEqual(self.use("local"), 0, self.err.getvalue())
        self.out.truncate(0), self.out.seek(0)
        self.assertEqual(self.use("vps"), 0, self.err.getvalue())
        said = self.out.getvalue().splitlines()
        self.assertIn(f"vps already has engine {VERSION}", said)
        self.assertNotIn(f"copied engine {VERSION} to vps", said)

    def test_a_runner_without_gh_login_is_refused_and_nothing_changes(self):
        box = self.machine("box", logged_in=False)
        self.assertEqual(self.use("box"), 1)
        self.assertEqual(self.err.getvalue().strip(), "box: gh is not logged in, run gh auth login there")
        self.assertEqual(len(self.ssh_calls), 1)  # the check only
        self.assertFalse((box / ".local/share/omaintain").exists())
        self.assertEqual(self.local_calls, [])
        self.assertFalse((self.desk / "config/omaintain/panel.json").exists())

    def test_the_check_names_each_missing_tool_in_one_line(self):
        box = self.machine("box")
        (box / "bin/git").unlink()
        (box / "bin/python3").unlink()
        (box / "bin/python3").write_text("#!/bin/sh\necho 3.8\n")
        (box / "bin/python3").chmod(0o755)
        self.assertEqual(self.use("box"), 1)
        self.assertEqual(self.err.getvalue().strip(), "box: python3 is 3.8, 3.9 or later is needed; git is missing")

    def test_an_unreachable_target_changes_nothing(self):
        self.down.add("vps")
        self.assertEqual(self.use("vps"), 1)
        self.assertEqual(self.err.getvalue().strip(), "vps is unreachable over ssh")
        self.assertEqual(self.local_calls, [])

    def test_a_target_that_would_be_an_ssh_option_never_reaches_ssh(self):
        for target in ("-oProxyCommand=touch x", "", "a b", "box;id"):
            self.assertEqual(self.use(target), 2, target)
        self.assertEqual(self.ssh_calls, [])

    def test_a_runner_with_a_config_keeps_it(self):
        own = {"version": 1, "forks": {"me/other": {"enabled": True}}}
        (self.vps / ".config/omaintain").mkdir(parents=True)
        (self.vps / ".config/omaintain/config.json").write_text(json.dumps(own))
        self.assertEqual(self.use("vps"), 0, self.err.getvalue())
        self.assertEqual(json.loads((self.vps / ".config/omaintain/config.json").read_text()), own)
        self.assertIn("vps keeps its own config", self.out.getvalue().splitlines())

    def test_the_instructions_override_goes_with_the_config(self):
        Path(agents.user_instructions()).write_text("be careful\n")
        self.assertEqual(self.use("vps"), 0, self.err.getvalue())
        self.assertEqual((self.vps / ".config/omaintain/fork-conflicts.md").read_text(), "be careful\n")
        self.assertIn("sent this machine's config and instructions to vps", self.out.getvalue().splitlines())

    def test_the_instructions_override_goes_even_when_this_machine_has_no_config(self):
        Path(config.path()).unlink()
        Path(agents.user_instructions()).write_text("be careful\n")
        self.assertEqual(self.use("vps"), 0, self.err.getvalue())
        self.assertEqual((self.vps / ".config/omaintain/fork-conflicts.md").read_text(), "be careful\n")
        self.assertFalse((self.vps / ".config/omaintain/config.json").exists())
        self.assertIn("sent this machine's instructions to vps", self.out.getvalue().splitlines())

    def test_the_review_instructions_override_goes_too(self):
        Path(agents.user_instructions(review=True)).write_text("review closely\n")
        self.assertEqual(self.use("vps"), 0, self.err.getvalue())
        self.assertEqual((self.vps / ".config/omaintain/review.md").read_text(), "review closely\n")
        self.assertFalse((self.vps / ".config/omaintain/fork-conflicts.md").exists())
        self.assertIn("sent this machine's config and review instructions to vps", self.out.getvalue().splitlines())

    def test_a_refused_linger_says_the_line_to_run_there(self):
        (self.vps / ".linger-refused").touch()
        self.assertEqual(self.use("vps"), 0, self.err.getvalue())
        self.assertEqual(
            self.out.getvalue().splitlines()[-1],
            f"vps runs the maintenance; run sudo loginctl enable-linger {USER} there so its timer runs while you are logged out",
        )

    def test_choosing_local_starts_this_timer_and_stops_the_old_runners(self):
        self.use("vps")
        self.local_calls.clear()
        self.out = io.StringIO()
        self.assertEqual(self.use("local"), 0, self.err.getvalue())
        self.assertIn(("enable", "--now", TIMER), self.local_calls)
        self.assertEqual(self.panel(), {"runner": "local"})
        self.assertEqual(self.log(self.vps, "systemctl")[-1], f"--user disable --now {TIMER}")
        self.assertTrue((self.vps / ".config/omaintain/config.json").exists())
        self.assertEqual(self.out.getvalue().splitlines()[-1], "this machine runs the maintenance; vps's timer is stopped")

    def test_choosing_local_with_the_old_runner_unreachable_says_it_keeps_its_timer(self):
        self.use("vps")
        self.down.add("vps")
        self.out = io.StringIO()
        self.assertEqual(self.use("local"), 0)
        self.assertEqual(self.panel(), {"runner": "local"})
        self.assertEqual(
            self.out.getvalue().splitlines()[-1],
            "this machine runs the maintenance; vps is unreachable and still has its timer (harmless, GitHub is the lock)",
        )

    def test_moving_from_an_unreachable_runner_to_another_says_the_old_one_keeps_its_timer(self):
        self.use("vps")
        self.machine("box")
        self.down.add("vps")
        self.out = io.StringIO()
        self.assertEqual(self.use("box"), 0, self.err.getvalue())
        self.assertEqual(self.panel(), {"runner": "box"})
        self.assertEqual(
            self.out.getvalue().splitlines()[-1],
            "box runs the maintenance; vps is unreachable and still has its timer (harmless, GitHub is the lock)",
        )

    def test_moving_from_one_runner_to_another_stops_the_old_ones_timer(self):
        self.use("vps")
        self.machine("box")
        self.out = io.StringIO()
        self.assertEqual(self.use("box"), 0, self.err.getvalue())
        self.assertEqual(self.log(self.vps, "systemctl")[-1], f"--user disable --now {TIMER}")
        self.assertIn("stopped vps's timer", self.out.getvalue().splitlines())


class Forwarding(RunnerCase):
    def setUp(self):
        super().setUp()
        self.assertEqual(self.use("vps"), 0, self.err.getvalue())
        self.ssh_calls.clear()
        self.out, self.err = io.StringIO(), io.StringIO()

    def test_a_panel_command_runs_on_the_runner(self):
        self.assertEqual(self.main("set", "merge", "off"), 0, self.err.getvalue())
        self.assertEqual(json.loads(self.out.getvalue())["settings"]["merge"], False)
        held = json.loads((self.vps / ".config/omaintain/config.json").read_text())
        self.assertFalse(held["settings"]["merge"])
        self.assertNotIn("settings", config.load())  # this machine's config is untouched
        self.assertEqual(len(self.ssh_calls), 1)

    def test_every_argument_arrives_as_it_was_given(self):
        slug = "me/it's $(touch pwned) `id`"
        self.assertEqual(self.main("set", slug, "update-command", "make"), 2)
        self.assertEqual(self.err.getvalue().strip(), f"{slug} is not switched on yet; switch it on first")
        self.assertFalse(any(self.base.rglob("pwned")))

    def test_sync_now_runs_detached_there_and_its_words_and_exit_code_come_back(self):
        entry = self.vps / ".local/share/omaintain/omaintain"
        entry.write_text('#!/bin/sh\necho "ran $*"\necho "me/app: problems" >&2\nexit 3\n')
        self.assertEqual(self.main("run", "--fork", "me/app", "--now"), 3)
        self.assertEqual(self.out.getvalue(), "ran --here run --fork me/app --now\n")
        self.assertEqual(self.err.getvalue(), "me/app: problems\n")
        started = self.log(self.vps, "systemd-run")
        self.assertEqual(len(started), 1)
        self.assertTrue(started[0].startswith("--user --collect --quiet --wait "))
        self.assertTrue(started[0].endswith(f" -- {entry} --here run --fork me/app --now"))
        self.assertEqual(list((self.vps / "tmp").iterdir()), [])  # where the unit wrote them is gone

    def test_review_actions_upgrade_the_runner_and_run_there(self):
        engine = self.vps / ".local/share/omaintain"
        entry = engine / "omaintain"
        (engine / "VERSION").write_text("0.12.0\n")  # the last release without these commands
        entry.write_text('#!/bin/sh\necho "invalid choice" >&2\nexit 2\n')

        self.assertEqual(self.main("retry", "me/app"), 1, self.err.getvalue())
        self.assertEqual((engine / "VERSION").read_text().strip(), VERSION)
        self.assertIn("tar -xf -", self.ssh_calls[1][1])
        self.assertEqual(self.main("dismiss", "me/app"), 1, self.err.getvalue())
        self.assertEqual(self.out.getvalue().splitlines(), ["WARN me/app: no stopped review loop"] * 2)
        self.assertEqual(len(self.ssh_calls), 4)  # stale, copy, retry and dismiss
        started, = self.log(self.vps, "systemd-run")
        self.assertTrue(started.endswith(f" -- {entry} --here retry me/app"), started)
        self.assertIn(f'--here dismiss me/app', self.ssh_calls[-1][1])

    def test_an_older_engine_there_is_replaced_before_the_command_runs(self):
        engine = self.vps / ".local/share/omaintain"
        (engine / "VERSION").write_text("0.0.1\n")
        self.assertEqual(self.main("set", "merge", "off"), 0, self.err.getvalue())
        self.assertEqual((engine / "VERSION").read_text().strip(), VERSION)
        self.assertEqual(len(self.ssh_calls), 3)  # refused as stale, copied, then run
        self.assertIn("tar -xf -", self.ssh_calls[1][1])

    def test_an_unreachable_runner_is_exit_2(self):
        self.down.add("vps")
        self.assertEqual(self.main("status", "--json"), 2)
        self.assertEqual(self.err.getvalue().strip(), "the runner vps is unreachable")
        self.assertEqual(self.out.getvalue(), "")

    def test_a_runner_that_chose_a_runner_of_its_own_still_runs_what_it_is_sent(self):
        (self.vps / ".config/omaintain/panel.json").write_text('{"runner": "box"}\n')
        self.assertEqual(self.main("set", "merge", "off"), 0, self.err.getvalue())
        held = json.loads((self.vps / ".config/omaintain/config.json").read_text())
        self.assertFalse(held["settings"]["merge"])

    def test_the_timer_runs_on_the_machine_it_is_on(self):
        start = schedule.service_text().split("ExecStart=", 1)[1].splitlines()[0]
        self.assertTrue(start.endswith(" --here run"), start)
        self.assertEqual(self.main("--here", "set", "merge", "off"), 0, self.err.getvalue())
        self.assertFalse(config.load()["settings"]["merge"])  # this machine's, though vps is the runner
        self.assertEqual(self.ssh_calls, [])

    def test_the_machines_and_the_runner_choice_stay_here(self):
        with mock.patch.object(tailnet, "tailscale_status", lambda: None):
            self.assertEqual(self.main("machines", "--json"), 0)
        self.assertEqual(json.loads(self.out.getvalue())[0]["target"], "local")
        self.assertEqual(self.ssh_calls, [])


class Instructions(RunnerCase):
    def test_put_writes_the_users_instructions_here_when_this_machine_runs(self):
        self.assertEqual(self.main("instructions", "put", stdin=b"mine\n"), 0, self.err.getvalue())
        self.assertEqual(Path(agents.user_instructions()).read_text(), "mine\n")

    def test_put_sends_them_to_a_remote_runner(self):
        self.use("vps")
        self.assertEqual(self.main("instructions", "put", stdin=b"theirs\n"), 0, self.err.getvalue())
        self.assertEqual((self.vps / ".config/omaintain/fork-conflicts.md").read_text(), "theirs\n")

    def theirs(self, machine):
        return machine / ".config/omaintain/fork-conflicts.md"

    def edit(self):
        """`instructions edit` as the panel calls it: the file it opens in the editor."""
        self.out = io.StringIO()
        self.assertEqual(self.main("instructions", "edit"), 0, self.err.getvalue())
        return Path(self.out.getvalue().strip())

    def edit_on(self, name, machine, text):
        self.assertEqual(self.use(name), 0, self.err.getvalue())
        self.theirs(machine).write_text(text)
        opened = self.edit()
        self.assertEqual(opened.read_text(), text)
        return opened

    def editor_saves(self, opened, text):
        """An editor still open on that file saves it, making its folder again when it is gone."""
        opened.parent.mkdir(parents=True, exist_ok=True)
        opened.write_text(text)

    def panel_sends(self):
        """What the panel runs when the file it watches changes."""
        self.err = io.StringIO()
        return self.main("instructions", "put", "--edited")

    def test_edit_with_a_remote_runner_opens_a_copy_of_the_runners_file_kept_for_that_runner(self):
        Path(agents.user_instructions()).write_text("mine\n")
        opened = self.edit_on("vps", self.vps, "on the vps\n")
        self.assertEqual(opened.parent.parent, Path(runner.edit_dir()))
        self.assertEqual(os.stat(opened).st_mode & 0o777, 0o600)
        self.assertEqual(os.stat(opened.parent).st_mode & 0o777, 0o700)
        self.assertEqual(Path(agents.user_instructions()).read_text(), "mine\n")  # this machine's own stay as they are
        self.assertEqual(self.edit(), opened)  # the same file while that runner is the one

    def test_edit_with_a_remote_runner_without_its_own_starts_from_the_shipped_file(self):
        self.use("vps")
        self.assertEqual(self.edit().read_text(), (ROOT / "prompts/fork-conflicts.md").read_text())
        self.assertFalse(os.path.exists(agents.user_instructions()))

    def test_a_save_from_the_editor_reaches_the_runner_it_was_opened_from(self):
        opened = self.edit_on("vps", self.vps, "theirs\n")
        self.editor_saves(opened, "edited\n")
        self.assertEqual(self.panel_sends(), 0, self.err.getvalue())
        self.assertEqual(self.theirs(self.vps).read_text(), "edited\n")

    def test_the_review_instructions_are_edited_on_the_runner_beside_the_conflicts(self):
        conflicts = self.edit_on("vps", self.vps, "theirs\n")
        self.out = io.StringIO()
        self.assertEqual(self.main("instructions", "edit", "--review"), 0, self.err.getvalue())
        opened = Path(self.out.getvalue().strip())
        self.assertEqual((opened.name, opened.read_text()), ("review.md", (ROOT / "prompts/review.md").read_text()))
        self.editor_saves(opened, "review edited\n")
        self.err = io.StringIO()
        self.assertEqual(self.main("instructions", "put", "--edited", "--review"), 0, self.err.getvalue())
        self.assertEqual((self.vps / ".config/omaintain/review.md").read_text(), "review edited\n")
        self.editor_saves(conflicts, "edited\n")  # the conflict's copy stays open beside it
        self.assertEqual(self.panel_sends(), 0, self.err.getvalue())
        self.assertEqual(self.theirs(self.vps).read_text(), "edited\n")

    def test_an_editor_left_open_on_the_old_runner_changes_nothing_after_a_switch_to_another(self):
        Path(agents.user_instructions()).write_text("mine\n")
        old = self.edit_on("vps", self.vps, "theirs\n")
        box = self.machine("box")
        opened = self.edit_on("box", box, "box's\n")
        self.assertNotEqual(opened, old)
        self.editor_saves(old, "theirs, edited\n")
        self.assertEqual(self.panel_sends(), 0, self.err.getvalue())  # the file the panel watches is box's
        self.assertEqual(self.theirs(box).read_text(), "box's\n")
        self.assertEqual(self.theirs(self.vps).read_text(), "theirs\n")
        self.assertEqual(Path(agents.user_instructions()).read_text(), "mine\n")

    def test_an_editor_left_open_on_the_old_runner_changes_nothing_after_a_switch_back_here(self):
        Path(agents.user_instructions()).write_text("mine\n")
        old = self.edit_on("vps", self.vps, "theirs\n")
        self.assertEqual(self.use("local"), 0, self.err.getvalue())
        self.editor_saves(old, "theirs, edited\n")
        calls = len(self.ssh_calls)
        self.assertEqual(self.panel_sends(), 1)
        self.assertEqual(len(self.ssh_calls), calls)
        self.assertEqual(Path(agents.user_instructions()).read_text(), "mine\n")
        self.assertEqual(self.theirs(self.vps).read_text(), "theirs\n")

    def test_a_save_after_choosing_the_same_runner_again_reaches_no_runner(self):
        old = self.edit_on("vps", self.vps, "theirs\n")
        self.assertEqual(self.use("local"), 0, self.err.getvalue())
        self.use("vps")
        self.editor_saves(old, "theirs, edited\n")
        calls = len(self.ssh_calls)
        self.assertEqual(self.panel_sends(), 1)
        self.assertEqual(len(self.ssh_calls), calls)
        self.assertIn("Edit instructions", self.err.getvalue())
        self.assertEqual(self.theirs(self.vps).read_text(), "theirs\n")

    def meanwhile(self, step, act, after=False):
        """Another process does `act` just before this one's `step` of the engine, or just after it."""
        real, done = getattr(runner, step), []

        def late(*args, **kwargs):
            first = not done
            done.append(True)
            if first and not after:
                act()
            result = real(*args, **kwargs)
            if first and after:
                act()
            return result

        patch = mock.patch.object(runner, step, late)
        patch.start()
        self.addCleanup(patch.stop)

    def test_a_save_caught_by_a_switch_to_another_runner_sends_neither_runner_the_others(self):
        opened = self.edit_on("vps", self.vps, "theirs\n")
        self.editor_saves(opened, "theirs, edited\n")
        box = self.machine("box")
        self.meanwhile("forward", lambda: self.fail("sent"))
        step = "send_edited" if hasattr(runner, "send_edited") else "edited"
        self.meanwhile(step, lambda: self.edit_on("box", box, "box's\n"))  # after the save chose vps as its runner
        self.assertEqual(self.panel_sends(), 1)
        self.assertEqual(self.theirs(self.vps).read_text(), "theirs\n")
        self.assertEqual(self.theirs(box).read_text(), "box's\n")

    def test_a_switch_waits_for_a_save_under_way(self):
        opened = self.edit_on("vps", self.vps, "theirs\n")
        self.editor_saves(opened, "old pending\n")
        other = threading.Thread(target=lambda: runner.use("local", lambda line: None))  # as another process
        seen = []
        self.meanwhile("forward", lambda: (other.start(), other.join(0.3), seen.append(runner.current())))
        self.assertEqual(self.panel_sends(), 0, self.err.getvalue())
        other.join()
        self.assertEqual(seen, ["vps"])  # so no switch away and back, and no save after it, passes this save
        self.assertEqual(self.panel(), {"runner": "local"})
        self.assertEqual(self.theirs(self.vps).read_text(), "old pending\n")

    def test_an_edit_caught_by_a_switch_does_not_bring_the_old_runner_back(self):
        self.assertEqual(self.use("vps"), 0, self.err.getvalue())
        self.machine("box")
        self.meanwhile("call", lambda: self.use("box"))  # while the edit fetches vps's instructions
        self.err = io.StringIO()
        self.assertEqual(self.main("instructions", "edit"), 1)
        self.assertIn("vps", self.err.getvalue())
        self.assertEqual(self.panel(), {"runner": "box"})
        self.assertEqual(os.listdir(runner.edit_dir()) if os.path.isdir(runner.edit_dir()) else [], [])

    def test_an_edit_caught_by_a_switch_away_and_back_leaves_the_new_copy_alone(self):
        self.assertEqual(self.use("vps"), 0, self.err.getvalue())
        self.theirs(self.vps).write_text("old remote\n")
        new = []

        def away_and_back():
            self.assertEqual((self.use("local"), self.use("vps")), (0, 0), self.err.getvalue())
            self.theirs(self.vps).write_text("new remote\n")
            new.append(self.edit())

        self.meanwhile("call", away_and_back, after=True)  # once the edit has fetched "old remote"
        self.assertEqual(self.main("instructions", "edit"), 1)
        self.assertIn("choose Edit instructions again", self.err.getvalue())
        self.assertEqual(new[0].read_text(), "new remote\n")
        self.assertEqual(self.panel(), {"runner": "vps", "editing": str(new[0])})

    def test_edit_again_keeps_what_the_editor_saved_and_the_runner_does_not_have_yet(self):
        opened = self.edit_on("vps", self.vps, "remote original\n")
        self.editor_saves(opened, "new unsent work\n")
        calls = len(self.ssh_calls)
        self.assertEqual(self.edit(), opened)
        self.assertEqual(opened.read_text(), "new unsent work\n")
        self.assertEqual(len(self.ssh_calls), calls)  # so it opens with the runner unreachable too

    def test_edit_again_never_writes_the_open_copy_again(self):
        opened = self.edit_on("vps", self.vps, "theirs\n")
        self.theirs(self.vps).write_text("changed there\n")
        file = opened.stat().st_ino
        self.assertEqual(self.edit(), opened)
        self.assertEqual((opened.read_text(), opened.stat().st_ino), ("theirs\n", file))  # an editor may be saving to it

    def test_reset_closes_the_open_copy_so_that_edit_shows_the_shipped_instructions(self):
        opened = self.edit_on("vps", self.vps, "theirs\n")
        self.assertEqual(self.main("instructions", "reset"), 0, self.err.getvalue())
        self.assertFalse(self.theirs(self.vps).exists())
        self.assertEqual(self.panel(), {"runner": "vps"})
        again = self.edit()
        self.assertNotEqual(again, opened)
        self.assertEqual(again.read_text(), Path(ROOT, "prompts/fork-conflicts.md").read_text())

    def edit_whose(self, flag):
        self.out = io.StringIO()
        self.assertEqual(self.main("instructions", "edit", flag), 0, self.err.getvalue())
        return Path(self.out.getvalue().strip())

    def test_resetting_one_role_keeps_the_others_copies_open(self):
        conflicts = self.edit_on("vps", self.vps, "theirs\n")
        review, upkeep_review = self.edit_whose("--review"), self.edit_whose("--upkeep-review")
        upkeep_agent = self.edit_whose("--upkeep")
        self.assertEqual(upkeep_agent.read_text(), (ROOT / "prompts/upkeep.md").read_text())
        self.assertEqual(self.main("instructions", "reset", "--upkeep-review"), 0, self.err.getvalue())
        self.assertEqual(self.panel(), {"runner": "vps", "editing": str(conflicts), "editingReview": str(review),
                                        "editingUpkeep": str(upkeep_agent)})
        self.editor_saves(review, "review edited\n")
        self.assertEqual(self.main("instructions", "put", "--edited", "--review"), 0, self.err.getvalue())
        self.assertEqual((self.vps / ".config/omaintain/review.md").read_text(), "review edited\n")
        self.editor_saves(upkeep_agent, "upkeep edited\n")
        self.assertEqual(self.main("instructions", "put", "--edited", "--upkeep"), 0, self.err.getvalue())
        self.assertEqual((self.vps / ".config/omaintain/upkeep.md").read_text(), "upkeep edited\n")
        self.editor_saves(upkeep_review, "too late\n")
        self.assertEqual(self.main("instructions", "put", "--edited", "--upkeep-review"), 1)
        self.assertFalse((self.vps / ".config/omaintain/upkeep-review.md").exists())

    def test_an_edit_caught_by_a_reset_does_not_open_the_old_text_again(self):
        conflicts = self.edit_on("vps", self.vps, "theirs\n")
        theirs_review = self.vps / ".config/omaintain/review.md"
        theirs_review.write_text("old review\n")
        reset = []
        self.meanwhile("call", lambda: reset.append(self.main("instructions", "reset", "--review")), after=True)
        self.assertEqual(self.main("instructions", "edit", "--review"), 1)  # it had fetched "old review"
        self.assertEqual(reset, [0])
        self.assertIn("choose Edit instructions again", self.err.getvalue())
        self.assertFalse(theirs_review.exists())
        self.assertEqual(self.panel(), {"runner": "vps", "editing": str(conflicts)})  # the other copy stays open

    def test_a_reset_caught_by_a_switch_away_and_back_leaves_the_new_instructions_alone(self):
        self.edit_on("vps", self.vps, "theirs\n")
        new = []

        def away_and_back():
            self.assertEqual(self.use("local"), 0, self.err.getvalue())
            new.append(self.edit_on("vps", self.vps, "new remote\n"))

        self.meanwhile("reset_instructions", away_and_back)  # after the reset chose vps as its runner
        calls = []
        self.meanwhile("forward", lambda: calls.append(len(self.ssh_calls)))
        self.assertEqual(self.main("instructions", "reset"), 1)
        self.assertIn("reset them again", self.err.getvalue())
        self.assertEqual(calls, [])  # nothing was sent to the vps
        self.assertEqual(self.theirs(self.vps).read_text(), "new remote\n")
        self.assertEqual(new[0].read_text(), "new remote\n")
        self.assertEqual(self.panel(), {"runner": "vps", "editing": str(new[0])})

    def test_a_reset_caught_by_a_switch_to_another_runner_resets_neither(self):
        self.edit_on("vps", self.vps, "theirs\n")
        box, new = self.machine("box"), []
        self.meanwhile("reset_instructions", lambda: new.append(self.edit_on("box", box, "box's\n")))
        self.assertEqual(self.main("instructions", "reset"), 1)
        self.assertEqual(self.theirs(self.vps).read_text(), "theirs\n")
        self.assertEqual(self.theirs(box).read_text(), "box's\n")
        self.assertEqual(self.panel(), {"runner": "box", "editing": str(new[0])})

    def aged(self, opened, days):
        """A copy last written that many days ago."""
        then = time.time() - days * 24 * 3600
        os.utime(opened, (then, then))
        return opened

    def test_choosing_this_machine_keeps_an_edit_the_unreachable_runner_did_not_get(self):
        opened = self.edit_on("vps", self.vps, "theirs\n")
        self.editor_saves(opened, "edited while the vps is down\n")
        self.down.add("vps")
        self.assertEqual(self.panel_sends(), 2)
        self.out = io.StringIO()
        self.assertEqual(self.use("local"), 0, self.err.getvalue())
        self.assertEqual(opened.read_text(), "edited while the vps is down\n")
        self.assertEqual(os.stat(opened).st_mode & 0o777, 0o600)
        answer = self.out.getvalue().splitlines()[-1]  # the line the panel shows
        self.assertIn(f"vps did not get your edit of its instructions, kept in {opened}", answer)

    def test_choosing_another_runner_keeps_an_edit_the_panel_had_not_sent_yet(self):
        opened = self.edit_on("vps", self.vps, "theirs\n")
        self.editor_saves(opened, "saved a moment before the switch\n")
        box = self.machine("box")
        self.out = io.StringIO()
        self.assertEqual(self.use("box"), 0, self.err.getvalue())
        self.assertEqual(opened.read_text(), "saved a moment before the switch\n")
        self.assertIn(f"kept in {opened}", self.out.getvalue().splitlines()[-1])
        self.assertFalse(self.theirs(box).exists())  # it is vps's text, and goes to no other machine
        self.assertEqual(self.theirs(self.vps).read_text(), "theirs\n")

    def test_a_save_while_a_machine_is_being_chosen_stays_in_its_file(self):
        opened = self.edit_on("vps", self.vps, "theirs\n")
        for after in (False, True):  # the editor is no part of the lock: it saves whenever it does
            with self.subTest(after=after):
                self.assertEqual(self.use("vps"), 0, self.err.getvalue())
                opened = self.edit()
                text = f"saved just {'after' if after else 'before'} the choice was written\n"
                self.meanwhile("save", lambda: self.editor_saves(opened, text), after=after)
                self.assertEqual(self.use("local"), 0, self.err.getvalue())
                self.assertEqual(opened.read_text(), text)
                self.assertEqual(self.panel_sends(), 1)  # the save the panel saw: told that it reached no runner
                self.assertEqual(self.theirs(self.vps).read_text(), "theirs\n")

    def test_choosing_a_machine_says_nothing_of_a_copy_whose_runner_has_what_it_says(self):
        opened = self.edit_on("vps", self.vps, "theirs\n")
        self.editor_saves(opened, "theirs, edited\n")
        self.assertEqual(self.panel_sends(), 0, self.err.getvalue())
        self.out = io.StringIO()
        self.assertEqual(self.use("local"), 0, self.err.getvalue())
        self.assertNotIn("edit", self.out.getvalue())
        self.assertEqual(opened.read_text(), "theirs, edited\n")  # an editor may still be on it

    def test_an_editor_that_kept_a_closed_copy_open_still_saves_to_it_after_any_choice(self):
        opened = self.edit_on("vps", self.vps, "theirs\n")  # which vps has, so nothing is left to send
        self.aged(opened, 8)
        with open(opened, "r+") as held:  # an editor that writes through the file it opened, not by its path
            for target in ("local", "vps", "local"):
                self.assertEqual(self.use(target), 0, self.err.getvalue())
            held.write("saved through the open file\n")
            held.flush()
            os.fsync(held.fileno())
        self.assertEqual(opened.read_text(), "saved through the open file\n")
        self.assertEqual(os.listdir(runner.edit_dir()), [opened.parent.name])

    def test_a_new_runner_gets_this_machines_own_instructions_not_the_old_runners(self):
        Path(agents.user_instructions()).write_text("mine\n")
        self.edit_on("vps", self.vps, "theirs\n")
        box = self.machine("box")
        self.assertEqual(self.use("box"), 0, self.err.getvalue())
        self.assertEqual(self.theirs(box).read_text(), "mine\n")


if __name__ == "__main__":
    unittest.main()

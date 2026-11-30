"""Switching the first fork on schedules the runs, switching the last off unschedules them, and runs never overlap."""

# pyright: basic

import datetime
import fcntl
import io
import json
import os
import sys
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.dont_write_bytecode = True
from engine import config, schedule
from support import ROOT, load_entry
from test_sync import SyncCase

TIMER = "omarchy-fork-maintenance.timer"


class Texts(unittest.TestCase):
    def test_the_service_runs_the_installed_copy_once_per_start(self):
        text = schedule.service_text()
        self.assertIn("Type=oneshot\n", text)
        self.assertIn("ExecStart=%h/.local/share/omarchy-fork-maintenance/omarchy-fork-maintenance --here run\n", text)
        self.assertNotIn("[Install]", text)

    def test_the_timer_fires_every_six_hours_and_catches_up(self):
        text = schedule.timer_text()
        for line in ("OnCalendar=*-*-* 00/6:00:00", "Persistent=true", "RandomizedDelaySec=900", "WantedBy=timers.target"):
            self.assertIn(line + "\n", text)

    def test_the_manifest_and_the_engine_agree_on_the_version(self):
        manifest = json.loads((ROOT / "manifest.json").read_text())
        self.assertEqual((ROOT / "VERSION").read_text().strip(), manifest["version"])


class Schedule(SyncCase):
    def setUp(self):
        super().setUp()
        self.entry = load_entry()
        self.out, self.err = io.StringIO(), io.StringIO()
        self.calls = []  # what was asked of systemctl, without --user
        self.answers = {}  # the (code, output) systemctl gives, by its first words
        patch = mock.patch.object(schedule, "systemctl", self.systemctl)
        patch.start()
        self.addCleanup(patch.stop)
        self.units = self.base / "config/systemd/user"
        self.copy = self.base / ".local/share/omarchy-fork-maintenance"
        for slug in ("me/app", "me/two"):
            config.set_enabled(slug, False)
        self.listing.append(self.listing[0] | {"nameWithOwner": "me/two"})

    def systemctl(self, *args):
        self.calls.append(args)
        return self.answers.get(args[:2], self.answers.get(args[:1], (0, "")))

    def main(self, *argv):
        with redirect_stdout(self.out), redirect_stderr(self.err):
            return self.entry.main(list(argv))

    def test_switching_the_first_fork_on_installs_the_units_and_starts_the_timer(self):
        self.assertEqual(self.main("enable", "me/app"), 0)
        self.assertEqual((self.units / "omarchy-fork-maintenance.service").read_text(), schedule.service_text())
        self.assertEqual((self.units / TIMER).read_text(), schedule.timer_text())
        self.assertEqual(self.calls, [("daemon-reload",), ("enable", "--now", TIMER)])
        self.assertEqual(sorted(p.name for p in self.units.iterdir()), ["omarchy-fork-maintenance.service", TIMER])

    def test_the_copy_it_installs_runs_without_the_checkout(self):
        self.main("enable", "me/app")
        names = sorted(p.name for p in self.copy.iterdir())
        self.assertEqual(names, ["VERSION", "engine", "omarchy-fork-maintenance", "prompts", "skills"])
        self.assertTrue(os.access(self.copy / "omarchy-fork-maintenance", os.X_OK))
        self.assertEqual((self.copy / "VERSION").read_text(), (ROOT / "VERSION").read_text())
        self.assertEqual(sorted(p.name for p in (self.copy / "engine").glob("*.py")), sorted(p.name for p in (ROOT / "engine").glob("*.py")))

    def test_switching_a_second_fork_on_leaves_the_schedule_as_it_is(self):
        self.main("enable", "me/app")
        stamp = (self.units / TIMER).stat().st_mtime_ns
        self.calls.clear()
        self.assertEqual(self.main("enable", "me/two"), 0)
        self.assertEqual((self.units / TIMER).stat().st_mtime_ns, stamp)
        self.assertNotIn(("disable", "--now", TIMER), self.calls)

    def test_switching_one_of_two_forks_off_keeps_the_schedule_and_the_last_one_removes_it(self):
        self.main("enable", "me/app")
        self.main("enable", "me/two")
        self.calls.clear()
        self.assertEqual(self.main("disable", "me/app"), 0)
        self.assertEqual(self.calls, [("daemon-reload",), ("enable", "--now", TIMER)])  # still scheduled
        self.assertTrue((self.units / TIMER).exists())
        self.calls.clear()
        self.assertEqual(self.main("disable", "me/two"), 0)
        self.assertEqual(self.calls, [("disable", "--now", TIMER), ("daemon-reload",)])
        self.assertEqual(list(self.units.iterdir()), [])

    def test_nothing_else_in_the_users_systemd_dir_is_touched(self):
        self.units.mkdir(parents=True)
        (self.units / "mine.service").write_text("[Service]\n")
        self.main("enable", "me/app")
        self.main("disable", "me/app")
        self.assertEqual([p.name for p in self.units.iterdir()], ["mine.service"])

    def test_switching_the_only_fork_off_when_no_schedule_was_installed_asks_systemd_nothing(self):
        config.set_enabled("me/app", True)
        self.assertEqual(self.main("disable", "me/app"), 0)
        self.assertEqual(self.calls, [])

    def test_a_version_change_installs_the_copy_again(self):
        self.main("enable", "me/app")
        (self.copy / "VERSION").write_text("0.0.1\n")
        (self.copy / "engine/sync.py").write_text("# stale\n")
        (self.copy / "engine/gone.py").write_text("# removed upstream\n")
        self.main("enable", "me/two")
        self.assertEqual((self.copy / "VERSION").read_text(), (ROOT / "VERSION").read_text())
        self.assertEqual((self.copy / "engine/sync.py").read_text(), (ROOT / "engine/sync.py").read_text())
        self.assertFalse((self.copy / "engine/gone.py").exists())

    def test_a_copy_from_0_3_0_is_replaced_so_scheduled_runs_honour_the_agent_switch(self):
        """0.3.0 starts an agent on every conflict; the per fork agent switch came after it."""
        self.main("enable", "me/app")
        (self.copy / "VERSION").write_text("0.3.0\n")
        (self.copy / "engine/sync.py").write_text("# 0.3.0\n")
        self.main("enable", "me/two")
        self.assertEqual((self.copy / "engine/sync.py").read_text(), (ROOT / "engine/sync.py").read_text())

    def test_a_copy_from_0_7_0_is_replaced_so_scheduled_runs_update_the_users_copies(self):
        """0.7.0, model and effort per role, has no engine/copies.py: its runs never update the fork's copies."""
        self.main("enable", "me/app")
        (self.copy / "VERSION").write_text("0.7.0\n")
        (self.copy / "engine/copies.py").unlink()
        self.main("enable", "me/two")
        self.assertTrue((self.copy / "engine/copies.py").exists())

    def test_the_same_version_leaves_the_copy_alone(self):
        self.main("enable", "me/app")
        (self.copy / "engine/sync.py").write_text("# edited\n")
        self.main("enable", "me/two")
        self.assertEqual((self.copy / "engine/sync.py").read_text(), "# edited\n")

    def test_a_schedule_that_cannot_be_installed_is_said_on_stderr_and_the_switch_stays_on(self):
        self.answers[("daemon-reload",)] = (1, "Failed to connect to bus")
        self.assertEqual(self.main("enable", "me/app"), 0)
        self.assertIn("Failed to connect to bus", self.err.getvalue())
        self.assertEqual(config.enabled_slugs(), ["me/app"])

    def test_a_run_from_a_newer_checkout_brings_the_installed_copy_up_to_date(self):
        self.main("enable", "me/app")
        (self.copy / "VERSION").write_text("0.0.1\n")
        config.set_enabled("me/app", True)
        self.calls.clear()
        self.assertEqual(self.main("run"), 0)
        self.assertEqual((self.copy / "VERSION").read_text(), (ROOT / "VERSION").read_text())
        self.assertEqual(self.calls, [("daemon-reload",)])

    def test_a_plugin_update_brings_the_installed_copy_up_to_date_when_the_panel_lists_the_forks(self):
        self.main("enable", "me/app")
        (self.copy / "VERSION").write_text("0.0.1\n")
        self.assertEqual(self.main("forks", "--json"), 0)  # the panel, from the updated plugin's checkout
        self.assertEqual((self.copy / "VERSION").read_text(), (ROOT / "VERSION").read_text())

    def test_listing_the_forks_leaves_a_current_copy_and_a_schedule_with_no_fork_alone(self):
        self.main("forks", "--json")
        self.assertEqual(self.calls, [])
        self.main("enable", "me/app")
        (self.copy / "engine/sync.py").write_text("# edited\n")
        self.calls.clear()
        self.main("forks", "--json")
        self.assertEqual((self.calls, (self.copy / "engine/sync.py").read_text()), ([], "# edited\n"))

    def test_a_listing_that_finds_a_run_going_leaves_a_waiter_that_updates_the_copy_after_it(self):
        self.main("enable", "me/app")
        (self.copy / "VERSION").write_text("0.0.1\n")
        with mock.patch.object(self.entry.subprocess, "Popen") as popen, schedule.run_lock() as free:
            self.assertTrue(free)
            self.assertEqual(self.main("forks", "--json"), 0)  # a timer run holds the lock
            self.assertEqual((self.copy / "VERSION").read_text(), "0.0.1\n")
            command = popen.call_args.args[0]
            self.assertEqual(command[2:], ["schedule", "refresh"])
            waiter = threading.Thread(target=self.main, args=("schedule", "refresh"))
            waiter.start()
            waiter.join(0.5)
            self.assertTrue(waiter.is_alive())  # it waits for the run
            self.assertEqual((self.copy / "VERSION").read_text(), "0.0.1\n")
        waiter.join(10)  # the run is over
        self.assertFalse(waiter.is_alive())
        self.assertEqual((self.copy / "VERSION").read_text(), (ROOT / "VERSION").read_text())

    def test_a_dry_run_changes_no_schedule(self):
        self.main("enable", "me/app")
        (self.copy / "VERSION").write_text("0.0.1\n")
        self.calls.clear()
        self.assertEqual(self.main("run", "--dry-run"), 0)
        self.assertEqual(((self.copy / "VERSION").read_text(), self.calls), ("0.0.1\n", []))

    # -- schedule show

    def show(self):
        self.out.seek(0), self.out.truncate()
        self.assertEqual(self.main("schedule", "show", "--json"), 0)
        return json.loads(self.out.getvalue())

    def test_show_says_nothing_is_installed_before_the_first_switch(self):
        self.assertEqual(self.show(), {"installed": False, "active": False, "next": None, "version": None})

    def test_show_gives_the_next_run_and_the_installed_version(self):
        self.main("enable", "me/app")
        self.answers[("is-active", TIMER)] = (0, "active")
        self.answers[("show", "-p")] = (0, "@1796008620")
        self.assertEqual(
            self.show(),
            {
                "installed": True,
                "active": True,
                "next": datetime.datetime.fromtimestamp(1796008620, datetime.timezone.utc).isoformat(),
                "version": (ROOT / "VERSION").read_text().strip(),
            },
        )
        self.assertIn(("show", "-p", "NextElapseUSecRealtime", "--value", "--timestamp=unix", TIMER), self.calls)

    def test_show_of_a_timer_that_is_not_running_has_no_next_run(self):
        self.main("enable", "me/app")
        self.answers[("is-active", TIMER)] = (3, "inactive")
        self.answers[("show", "-p")] = (0, "")  # systemd has no next time for a timer that is not running
        shown = self.show()
        self.assertEqual((shown["installed"], shown["active"], shown["next"]), (True, False, None))


class OneRunAtATime(SyncCase):
    def setUp(self):
        super().setUp()
        self.entry = load_entry()
        self.out = io.StringIO()

    def test_a_second_run_while_one_holds_the_lock_says_so_and_does_nothing(self):
        self.commit_to(self.upstream, "a.txt", "1")
        lock = Path(schedule.run_lock_path())
        self.assertEqual(lock, self.base / "state/omarchy-fork-maintenance/run.lock")
        lock.parent.mkdir(parents=True)
        with open(lock, "w") as held:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with redirect_stdout(self.out):
                self.assertEqual(self.entry.main(["run"]), 0)
        self.assertEqual(self.out.getvalue(), "another run is going\n")
        self.assertEqual((self.gh.calls, self.cloned, self.account_calls), ([], [], []))
        self.assertEqual(self.gh.prs, [])

    def test_the_lock_is_free_again_after_a_run(self):
        with redirect_stdout(self.out):
            self.assertEqual(self.entry.main(["run"]), 0)
            self.assertEqual(self.entry.main(["run"]), 0)
        self.assertNotIn("another run is going", self.out.getvalue())


if __name__ == "__main__":
    unittest.main()

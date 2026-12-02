"""Switching the first fork on schedules the runs, switching the last off unschedules them, and runs never overlap.
All forks sync at one slot, the latest weekday and hour of the schedule on this machine's clock."""

# pyright: basic

import datetime
import errno
import fcntl
import io
import json
import os
import sys
import threading
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.dont_write_bytecode = True
from engine import agents, config, schedule
from support import ROOT, load_entry
from test_sync import JAN_5, SyncCase

TIMER = "omaintain.timer"
SLOT = schedule.slot  # the real one: SyncCase puts a stand-in in its place
WEEKLY = {"every": "week", "weekday": "monday", "hour": 3}


def utc(text):
    return datetime.datetime.fromisoformat(text).replace(tzinfo=datetime.timezone.utc)


def in_zone(case, name):
    """This machine's clock is the zone's until the test ends."""
    was = os.environ.get("TZ")
    case.addCleanup(time.tzset)
    case.addCleanup(lambda: os.environ.pop("TZ", None) if was is None else os.environ.update(TZ=was))
    os.environ["TZ"] = name
    time.tzset()


class Texts(unittest.TestCase):
    def test_the_service_runs_the_installed_copy_once_per_start(self):
        text = schedule.service_text()
        self.assertIn("Type=oneshot\n", text)
        self.assertIn("ExecStart=%h/.local/share/omaintain/omaintain --here run\n", text)
        self.assertNotIn("[Install]", text)

    def test_the_timer_fires_every_hour_and_catches_up(self):
        text = schedule.timer_text()
        for line in ("OnCalendar=hourly", "Persistent=true", "RandomizedDelaySec=900", "WantedBy=timers.target"):
            self.assertIn(line + "\n", text)

    def test_the_manifest_and_the_engine_agree_on_the_version(self):
        manifest = json.loads((ROOT / "manifest.json").read_text())
        self.assertEqual((ROOT / "VERSION").read_text().strip(), manifest["version"])


class Slot(unittest.TestCase):
    def setUp(self):
        in_zone(self, "America/Hermosillo")  # seven hours behind UTC the whole year: 03:00 there is 10:00 UTC

    def test_the_weekly_slot_is_the_latest_chosen_weekday_and_hour(self):
        for at, slot in (
            ("2026-01-05 10:00", "2026-01-05 10:00"),  # a Monday, at the hour itself
            ("2026-01-05 09:59", "2025-12-29 10:00"),
            ("2026-01-08 20:00", "2026-01-05 10:00"),
            ("2026-01-12 09:59", "2026-01-05 10:00"),
        ):
            self.assertEqual(SLOT(utc(at), WEEKLY), utc(slot), at)
        self.assertEqual(SLOT(utc("2026-01-05 10:00"), {**WEEKLY, "weekday": "sunday", "hour": 22}), utc("2026-01-05 05:00"))

    def test_the_daily_slot_is_the_latest_chosen_hour_whatever_the_weekday(self):
        daily = {**WEEKLY, "every": "day"}
        self.assertEqual(SLOT(utc("2026-01-07 09:59"), daily), utc("2026-01-06 10:00"))
        self.assertEqual(SLOT(utc("2026-01-07 10:00"), daily), utc("2026-01-07 10:00"))

    def test_the_hour_is_this_machines_local_one(self):
        in_zone(self, "UTC")
        self.assertEqual(SLOT(utc("2026-01-05 10:00"), WEEKLY), utc("2026-01-05 03:00"))
        in_zone(self, "Asia/Tokyo")  # nine hours ahead: its Monday starts on UTC's Sunday
        self.assertEqual(SLOT(utc("2026-01-04 18:00"), WEEKLY), utc("2026-01-04 18:00"))
        self.assertEqual(SLOT(utc("2026-01-04 17:59"), WEEKLY), utc("2025-12-28 18:00"))

    def test_a_skipped_hour_catches_up_and_a_repeated_hour_has_only_one_slot(self):
        in_zone(self, "America/Los_Angeles")
        daily = {**WEEKLY, "every": "day"}
        spring = {**daily, "hour": 2}
        self.assertEqual(SLOT(utc("2026-03-08 09:59"), spring), utc("2026-03-07 10:00"))
        self.assertEqual(SLOT(utc("2026-03-08 10:00"), spring), utc("2026-03-08 10:00"))
        autumn = {**daily, "hour": 1}
        self.assertEqual(SLOT(utc("2026-11-01 08:30"), autumn), utc("2026-11-01 08:00"))
        self.assertEqual(SLOT(utc("2026-11-01 09:30"), autumn), utc("2026-11-01 08:00"))


class Due(SyncCase):
    """Runs against the real slots: JAN_5 is the weekly one, Monday 03:00 in Hermosillo."""

    def setUp(self):
        super().setUp()
        in_zone(self, "America/Hermosillo")
        self.commit_to(self.upstream, "a.txt", "1")

    def slot(self, at, chosen=None):
        return SLOT(at, chosen)

    def synced_at(self, text):
        self.clock = utc(text)
        self.assertEqual(self.run_forks(), [])
        return self.has_branch("sync/upstream")

    def service_slot(self, at):
        self.assertTrue(self.synced_at(at))
        self.assertEqual(self.gh("me/app", "pr", "merge", "1", "--delete-branch")[0], 0)
        self.commit_to(self.upstream, "b.txt", "2")

    def test_a_fork_syncs_at_the_slot_however_lately_it_last_synced(self):
        self.service_slot("2026-01-02 12:00")
        self.assertFalse(self.synced_at("2026-01-05 09:59"))
        self.assertTrue(self.synced_at("2026-01-05 10:00"))

    def test_a_slot_missed_while_the_machine_was_off_is_caught_up_at_the_next_run(self):
        self.service_slot("2025-12-30 12:00")
        self.assertTrue(self.synced_at("2026-01-07 22:10"))

    def test_an_older_pr_merging_after_a_missed_slot_does_not_service_it(self):
        self.assertTrue(self.synced_at("2026-01-04 12:00"))
        before_slot = utc("2026-01-05 09:50").isoformat()
        with mock.patch.dict(os.environ, {"GIT_AUTHOR_DATE": before_slot, "GIT_COMMITTER_DATE": before_slot}):
            news = self.commit_to(self.upstream, "b.txt", "2")
        self.clock = utc("2026-01-05 10:10")
        self.assertEqual(self.gh("me/app", "pr", "merge", "1", "--delete-branch")[0], 0)
        self.assertTrue(self.synced_at("2026-01-05 11:00"))
        self.assertIn(news, self.merge_parents("sync/upstream"))

    def test_a_push_to_an_open_pr_after_a_missed_slot_does_not_service_it(self):
        self.assertTrue(self.synced_at("2026-01-04 12:00"))
        news = self.commit_to(self.upstream, "b.txt", "2")
        self.clock = utc("2026-01-05 10:03")
        pushed = self.commit_to(self.origin, "c.txt", "3", branch="sync/upstream")
        self.gh.pushes = [self.clock.strftime("%Y-%m-%dT%H:%M:%SZ")]

        self.assertTrue(self.synced_at("2026-01-05 11:00"))
        self.assertEqual(self.merge_parents("sync/upstream")[1:], [pushed, news])

    def test_a_fork_synced_since_the_slot_waits_for_the_next_one(self):
        self.service_slot("2026-01-05 10:20")
        self.assertFalse(self.synced_at("2026-01-08 10:00"))
        self.assertFalse(self.synced_at("2026-01-12 09:59"))
        self.assertTrue(self.synced_at("2026-01-12 10:00"))

    def test_a_fork_with_nothing_new_at_the_slot_waits_for_the_next_one_too(self):
        self.build("main", "main")  # upstream has nothing the fork lacks
        self.assertFalse(self.synced_at("2026-01-05 10:05"))
        self.commit_to(self.upstream, "a.txt", "1")
        self.assertFalse(self.synced_at("2026-01-05 11:05"))
        self.assertFalse(self.synced_at("2026-01-11 11:05"))
        self.assertTrue(self.synced_at("2026-01-12 10:05"))

    def test_a_dry_run_that_found_nothing_new_leaves_the_sync_due(self):
        self.build("main", "main")
        self.clock = JAN_5
        self.assertEqual(self.run_forks(dry=True), [])
        self.commit_to(self.upstream, "a.txt", "1")
        self.assertTrue(self.synced_at("2026-01-05 11:05"))

    def test_a_daily_schedule_syncs_at_its_hour_every_day(self):
        config.set_schedule(every="day")
        self.service_slot("2026-01-05 10:20")
        self.assertFalse(self.synced_at("2026-01-06 09:59"))
        self.assertTrue(self.synced_at("2026-01-06 10:00"))

    def test_sync_now_does_not_wait_for_the_slot(self):
        self.service_slot("2026-01-05 10:20")
        self.clock = utc("2026-01-06 12:00")
        self.assertEqual(self.run_forks(now=True), [])
        self.assertTrue(self.has_branch("sync/upstream"))

    def test_upstreams_news_since_the_slot_wait_on_an_open_branch_for_the_next_one(self):
        self.assertTrue(self.synced_at("2026-01-05 10:05"))
        head = self.tip("sync/upstream")
        self.commit_to(self.upstream, "b.txt", "2")
        self.assertTrue(self.synced_at("2026-01-11 10:05"))
        self.assertEqual(self.tip("sync/upstream"), head)
        self.assertIn("me/app: new upstream commits wait for the next sync", self.said)
        self.assertTrue(self.synced_at("2026-01-12 10:05"))
        self.assertNotEqual(self.tip("sync/upstream"), head)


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
        self.copy = self.base / ".local/share/omaintain"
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
        self.assertEqual((self.units / "omaintain.service").read_text(), schedule.service_text())
        self.assertEqual((self.units / TIMER).read_text(), schedule.timer_text())
        self.assertEqual(self.calls, [("daemon-reload",), ("enable", "--now", TIMER)])
        self.assertEqual(sorted(p.name for p in self.units.iterdir()), ["omaintain.service", TIMER])

    def test_the_copy_it_installs_runs_without_the_checkout(self):
        self.main("enable", "me/app")
        names = sorted(p.name for p in self.copy.iterdir())
        self.assertEqual(names, ["VERSION", "engine", "omaintain", "prompts", "skills"])
        self.assertTrue(os.access(self.copy / "omaintain", os.X_OK))
        self.assertEqual((self.copy / "VERSION").read_text(), (ROOT / "VERSION").read_text())
        self.assertEqual(sorted(p.name for p in (self.copy / "engine").glob("*.py")), sorted(p.name for p in (ROOT / "engine").glob("*.py")))

    def test_overlapping_installs_of_the_copy_take_turns_and_leave_one_clean_copy(self):
        results, errors = [], []
        start = threading.Barrier(6)

        def install():
            start.wait()
            try:
                results.append(schedule.install_copy())
            except Exception as error:  # noqa: BLE001 - the test reports whatever one of them raised
                errors.append(repr(error))

        threads = [threading.Thread(target=install) for _ in range(6)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(errors, [])
        self.assertEqual(results.count(True), 1, results)
        self.assertEqual(sorted(p.name for p in self.copy.parent.iterdir()), ["omaintain"])
        self.assertTrue(os.access(self.copy / "omaintain", os.X_OK))
        self.assertEqual((self.copy / "VERSION").read_text(), (ROOT / "VERSION").read_text())
        self.assertTrue(os.access(self.copy, os.R_OK | os.X_OK))
        self.assertEqual(self.copy.stat().st_mode & 0o777, 0o755)

    def seeded_copy(self):
        self.copy.mkdir(parents=True)
        (self.copy / "omaintain").write_text("#!/bin/sh\n")
        (self.copy / "VERSION").write_text("0.0.1\n")

    def test_an_older_installer_slipping_in_mid_swap_is_replaced_not_failed_on(self):
        self.seeded_copy()
        real, slipped = os.rename, []

        def rename(src, dst, *args, **kwargs):
            real(src, dst, *args, **kwargs)
            if str(src) == str(self.copy) and not slipped:  # the older one lands its own copy right after ours moved aside
                slipped.append(True)
                (self.copy / "engine").mkdir(parents=True)
                (self.copy / "VERSION").write_text("0.0.2\n")

        with mock.patch.object(os, "rename", rename):
            self.assertTrue(schedule.install_copy())
        self.assertEqual(slipped, [True])
        self.assertEqual((self.copy / "VERSION").read_text(), (ROOT / "VERSION").read_text())
        self.assertEqual(sorted(p.name for p in self.copy.parent.iterdir()), ["omaintain"])

    def test_an_older_installer_moving_the_engine_aside_first_does_not_fail_the_install(self):
        self.seeded_copy()
        real, moved = os.rename, []

        def rename(src, dst, *args, **kwargs):
            if str(src) == str(self.copy) and not moved:  # the older one moved it just before ours could
                moved.append(real(src, f"{src}.older"))
            return real(src, dst, *args, **kwargs)

        with mock.patch.object(os, "rename", rename):
            self.assertTrue(schedule.install_copy())
        self.assertEqual((self.copy / "VERSION").read_text(), (ROOT / "VERSION").read_text())
        self.assertEqual(sorted(p.name for p in self.copy.parent.iterdir()), ["omaintain", "omaintain.older"])

    def test_a_swap_that_fails_leaves_the_engine_that_was_installed(self):
        self.seeded_copy()
        real = os.rename

        def rename(src, dst, *args, **kwargs):
            if ".old" not in str(src) and str(dst) == str(self.copy):
                raise OSError(errno.EIO, "disk error")
            return real(src, dst, *args, **kwargs)

        with mock.patch.object(os, "rename", rename), self.assertRaises(schedule.Error) as raised:
            schedule.install_copy()
        self.assertIn("disk error", str(raised.exception))
        self.assertEqual((self.copy / "VERSION").read_text(), "0.0.1\n")
        self.assertEqual(sorted(p.name for p in self.copy.parent.iterdir()), ["omaintain"])

    def test_a_swap_that_fails_and_cannot_put_the_engine_back_keeps_it(self):
        self.seeded_copy()
        real = os.rename

        def rename(src, dst, *args, **kwargs):
            if str(dst) == str(self.copy):
                raise OSError(errno.EIO, "disk error")
            return real(src, dst, *args, **kwargs)

        with mock.patch.object(os, "rename", rename), self.assertRaises(schedule.Error) as raised:
            schedule.install_copy()
        kept = [p for p in self.copy.parent.iterdir() if ".old" in p.name]
        self.assertEqual(len(kept), 1)
        self.assertEqual((kept[0] / "VERSION").read_text(), "0.0.1\n")
        self.assertIn(str(kept[0]), str(raised.exception))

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

    def test_a_timer_kept_for_what_the_agents_left_says_so_and_goes_with_it(self):
        (Path(agents.checkout_path("me/app")) / ".git").mkdir(parents=True)
        self.assertEqual(self.main("schedule", "install"), 0)
        self.assertEqual(self.main("schedule", "show"), 0)
        self.assertEqual(self.out.getvalue().count("no fork is switched on: the timer stays until a run swept what the agents left"), 2)
        self.calls.clear()
        self.assertEqual(self.main("run"), 0)  # no fork to tend: it sweeps, and nothing is left to run for
        self.assertEqual(self.calls, [("disable", "--now", TIMER), ("daemon-reload",)])
        self.assertEqual((os.path.exists(agents.checkout_path("me/app")), list(self.units.iterdir())), (False, []))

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
        self.assertEqual(lock, self.base / "state/omaintain/run.lock")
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

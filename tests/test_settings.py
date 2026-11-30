"""The settings choose what a run does with the switched-on forks, one set for all of them; the schedule says when they sync."""

# pyright: basic

import datetime
import io
import json
import sys
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.dont_write_bytecode = True
from engine import config, schedule, sync
from support import ROOT, load_entry
from test_sync import JAN_5, SyncCase

TIMER = "omarchy-fork-maintenance.timer"
DEFAULTS = {"sync": True, "merge": True, "tags": False, "agent": True}
WEEKLY = {"every": "week", "weekday": "monday", "hour": 3}


class SettingsCase(SyncCase):
    def setUp(self):
        super().setUp()
        self.entry = load_entry()
        self.out, self.err = io.StringIO(), io.StringIO()
        self.calls = []
        patch = mock.patch.object(schedule, "systemctl", lambda *args: self.calls.append(args) or (0, ""))
        patch.start()
        self.addCleanup(patch.stop)

    def main(self, *argv):
        self.out.truncate(0), self.out.seek(0), self.err.truncate(0), self.err.seek(0)
        with redirect_stdout(self.out), redirect_stderr(self.err):
            return self.entry.main(list(argv))

    def config_file(self):
        return self.base / "config/omarchy-fork-maintenance/config.json"

    def timer(self):
        return (self.base / "config/systemd/user" / TIMER).read_text()

    def open_sync_pr(self):
        self.commit_to(self.upstream, "a.txt", "1")
        self.assertEqual(self.run_forks(), [])
        return self.tip("sync/upstream")

    def status_fork(self):
        self.main("status", "--json")
        return next(f for f in json.loads(self.out.getvalue())["forks"] if f["slug"] == "me/app")


class Settings(SettingsCase):
    def test_until_the_user_says_otherwise_forks_sync_and_merge_but_are_not_tagged(self):
        self.assertEqual(config.settings(), DEFAULTS)

    def test_a_config_without_settings_reads_as_the_defaults(self):
        self.config_file().write_text(json.dumps({"version": 1, "forks": {"me/app": {"enabled": True}}}))
        self.assertEqual(config.settings(), DEFAULTS)
        self.assertEqual(config.schedule(), WEEKLY)

    def test_what_was_chosen_is_kept_when_a_fork_is_switched_off_and_on(self):
        self.assertEqual(self.main("set", "tags", "on"), 0)
        self.assertEqual(self.main("set", "merge", "off"), 0)
        self.assertEqual(self.main("set", "agent", "off"), 0)
        config.set_enabled("me/app", False)
        config.set_enabled("me/app", True)
        self.assertEqual(config.settings(), {"sync": True, "merge": False, "tags": True, "agent": False})

    def test_set_answers_with_the_settings(self):
        self.assertEqual(self.main("set", "sync", "off"), 0)
        self.assertEqual(json.loads(self.out.getvalue()), {"settings": {**DEFAULTS, "sync": False}})

    def test_set_refuses_what_it_does_not_know_with_one_line_and_exit_2(self):
        # the last is how a fork's own switch was set before 0.10.0, as an older panel still asks
        for argv in (("colour", "on"), ("tags", "maybe"), ("tags",), ("me/app", "tags", "on")):
            self.assertEqual(self.main("set", *argv), 2, argv)
            self.assertEqual(len(self.err.getvalue().splitlines()), 1, self.err.getvalue())
        self.assertEqual(config.settings(), DEFAULTS)

    def test_status_carries_the_settings_once_for_all_forks(self):
        self.main("set", "tags", "on")
        self.assertNotIn("settings", self.status_fork())
        self.assertEqual(json.loads(self.out.getvalue())["settings"], {**DEFAULTS, "tags": True})

    def test_with_sync_off_no_pr_is_opened_and_with_verbose_the_run_says_so(self):
        self.main("set", "sync", "off")
        self.commit_to(self.upstream, "a.txt", "1")
        self.assertEqual(self.run_forks(), [])
        self.assertEqual((self.has_branch("sync/upstream"), self.creates()), (False, []))
        self.assertNotIn("me/app: sync is off: upstream's news not merged", self.said)
        self.assertEqual(self.run_forks(verbose=True), [])
        self.assertIn("me/app: sync is off: upstream's news not merged", self.said)

    def test_with_sync_off_an_open_pr_is_still_tended_but_gets_nothing_from_upstream(self):
        head = self.open_sync_pr()
        self.main("set", "sync", "off")
        mine = self.commit_to(self.origin, "mine.txt", "fork")
        theirs = self.commit_to(self.upstream, "b.txt", "2")
        self.assertEqual(self.run_forks(), [])
        parents = self.merge_parents("sync/upstream")
        self.assertIn(mine, parents)
        self.assertNotIn(theirs, self.git("rev-list", self.tip("sync/upstream"), cwd=self.origin).split())
        self.assertNotEqual(self.tip("sync/upstream"), head)

    def test_with_sync_off_sync_now_says_nothing_was_merged(self):
        self.main("set", "sync", "off")
        self.commit_to(self.upstream, "a.txt", "1")
        self.assertEqual(self.run_forks(now=True), [])
        self.assertFalse(self.has_branch("sync/upstream"))
        self.assertIn("me/app: sync is off; nothing merged from upstream", self.said)

    def test_with_merge_off_the_pr_stays_open_and_status_shows_it_as_ready(self):
        head = self.open_sync_pr()
        self.main("set", "merge", "off")
        self.assertEqual(self.status_fork()["pr"]["checks"], "pending")
        self.gh.runs[head] = ["completed success CI"]
        self.assertEqual(self.run_forks(), [])
        self.assertEqual((len(self.gh.prs), [c for c in self.gh.calls if c[:2] == ("pr", "merge")]), (1, []))
        self.assertEqual(self.status_fork()["pr"]["checks"], "ready")

    def test_with_merge_on_status_shows_passed_and_the_pr_is_merged(self):
        head = self.open_sync_pr()
        self.gh.runs[head] = ["completed success CI"]
        self.assertEqual(self.status_fork()["pr"]["checks"], "passed")
        self.assertEqual(self.run_forks(), [])
        self.assertEqual(self.gh.prs, [])

    def test_with_merge_off_failed_checks_are_still_a_warning_and_verbose_says_what_was_skipped(self):
        head = self.open_sync_pr()
        self.main("set", "merge", "off")
        self.gh.runs[head] = ["completed success CI"]
        self.assertEqual(self.run_forks(verbose=True), [])
        self.assertIn("me/app: merge is off: sync PR #1 left for you to merge", self.said)
        self.gh.runs[head] = ["completed failure CI"]
        self.assertEqual(self.run_forks(), ["me/app: sync PR #1 checks failed: CI"])

    def test_with_the_agent_off_a_conflict_is_not_claimed_and_status_lists_it_as_a_conflict(self):
        self.main("set", "agent", "off")
        self.commit_to(self.origin, "README", "the fork's line\n")
        self.commit_to(self.upstream, "README", "their line\n")
        before, spawned = self.refs(), []
        with mock.patch.object(sync, "spawn", lambda *a, **k: spawned.append(a)), mock.patch.object(
            sync.agents, "chosen", lambda: self.fail("the agent was looked for")
        ):
            warning = "me/app: upstream sync conflicts in README: resolve them by hand (agent off)"
            self.assertEqual(self.run_forks(), [warning])
        self.assertEqual((self.refs(), self.creates(), spawned), (before, [], []))
        needs = self.status_fork()["needsYou"]
        self.assertEqual(needs, [{"kind": "conflict", "text": "upstream sync conflicts in README: resolve them by hand (agent off)"}])


class Migration(SettingsCase):
    """Before 0.10.0 each fork held its own switches; they become the one set when the config is read."""

    def hold(self, forks, **more):
        self.config_file().write_text(json.dumps({"version": 1, "forks": forks, **more}))

    def test_a_switch_starts_on_when_any_switched_on_fork_had_it_on(self):
        self.hold({
            "me/app": {"enabled": True, "sync": False, "merge": False, "agent": False},
            "me/two": {"enabled": True, "merge": True, "agent": False},  # without a word on sync, it synced
        })
        self.assertEqual(config.settings(), {"sync": True, "merge": True, "tags": False, "agent": False})

    def test_tags_start_on_only_when_every_switched_on_fork_had_them_on(self):
        self.hold({"me/app": {"enabled": True, "tags": True}, "me/two": {"enabled": True}})
        self.assertFalse(config.settings()["tags"])
        self.hold({"me/app": {"enabled": True, "tags": True}, "me/two": {"enabled": True, "tags": True}})
        self.assertTrue(config.settings()["tags"])

    def test_a_switched_off_fork_has_no_say(self):
        self.hold({
            "me/app": {"enabled": True, "tags": True, "merge": False},
            "me/old": {"enabled": False, "tags": False, "merge": True},
        })
        self.assertEqual(config.settings(), {"sync": True, "merge": False, "tags": True, "agent": True})

    def test_with_no_fork_switched_on_the_switches_are_the_defaults(self):
        self.hold({"me/app": {"enabled": False, "sync": False, "tags": True}})
        self.assertEqual(config.settings(), DEFAULTS)

    def test_the_next_save_writes_the_one_set_and_keeps_what_else_each_fork_held(self):
        self.hold({"me/app": {"enabled": True, "tags": True, "merge": False, "updateCommand": "make"}})
        config.set_schedule(hour=4)
        self.assertEqual(json.loads(self.config_file().read_text()), {
            "version": 1,
            "schedule": {**WEEKLY, "hour": 4},
            "settings": {"sync": True, "merge": False, "tags": True, "agent": True},
            "forks": {"me/app": {"enabled": True, "updateCommand": "make"}},
        })  # fmt: skip

    def test_the_one_set_once_held_is_not_made_again_from_a_forks_own_switch(self):
        # as an engine from before 0.10.0, on another machine, may write one beside it
        self.hold({"me/app": {"enabled": True, "tags": True}}, settings={**DEFAULTS, "merge": False})
        self.assertEqual(config.settings(), {**DEFAULTS, "merge": False})

    def test_a_sync_every_day_becomes_the_daily_schedule_and_any_other_the_weekly_one(self):
        # before 0.11.0 each fork synced so many days after its own last sync, and the timer's hours were a setting
        for days, every in ((1, "day"), (2, "week"), (7, "week"), (30, "week"), ("x", "week")):
            self.hold({"me/app": {"enabled": True}}, syncEveryDays=days, runEveryHours=12)
            self.assertEqual(config.schedule(), {**WEEKLY, "every": every}, days)
        self.hold({"me/app": {"enabled": True}}, runEveryHours=1)
        self.assertEqual(config.schedule(), WEEKLY)

    def test_the_next_save_writes_the_schedule_and_drops_the_days_and_the_hours(self):
        self.hold({"me/app": {"enabled": True}}, syncEveryDays=1, runEveryHours=12)
        config.set_setting("tags", True)
        self.assertEqual(json.loads(self.config_file().read_text()), {
            "version": 1,
            "schedule": {**WEEKLY, "every": "day"},
            "settings": {**DEFAULTS, "tags": True},
            "forks": {"me/app": {"enabled": True}},
        })  # fmt: skip

    def test_a_schedule_once_held_is_not_made_again_from_the_days(self):
        # as an engine from before 0.11.0, on another machine, may write its days beside it
        self.hold({"me/app": {"enabled": True}}, syncEveryDays=1, schedule={**WEEKLY, "hour": 5})
        self.assertEqual(config.schedule(), {**WEEKLY, "hour": 5})

    def test_a_run_follows_the_migrated_switches(self):
        self.hold({"me/app": {"enabled": True, "sync": False}})
        self.commit_to(self.upstream, "a.txt", "1")
        self.assertEqual(self.run_forks(), [])
        self.assertFalse(self.has_branch("sync/upstream"))


class Upgrade(SettingsCase):
    def test_the_version_is_past_the_one_that_ignores_settings(self):
        # 0.2.0 was installed before the timer and config locks, 0.4.0 before runners and `--here`
        for older in ("0.1.0", "0.2.0", "0.4.0"):
            self.assertNotEqual((ROOT / "VERSION").read_text().strip(), older)
        self.assertEqual((ROOT / "VERSION").read_text().strip(), json.loads((ROOT / "manifest.json").read_text())["version"])

    def test_the_panels_own_commands_bring_an_older_installed_engine_up_to_date(self):
        copy = self.base / ".local/share/omarchy-fork-maintenance"
        self.main("enable", "me/app")
        (copy / "VERSION").write_text("0.1.0\n")
        for argv in (("status", "--json"), ("forks", "--json"), ("set", "tags", "on")):
            (copy / "VERSION").write_text("0.1.0\n")
            self.assertEqual(self.main(*argv), 0, argv)
            self.assertEqual((copy / "VERSION").read_text(), (ROOT / "VERSION").read_text(), argv)

    def test_a_failing_systemctl_during_the_upgrade_does_not_spoil_the_answer(self):
        copy = self.base / ".local/share/omarchy-fork-maintenance"
        self.main("enable", "me/app")
        (copy / "VERSION").write_text("0.1.0\n")
        with mock.patch.object(schedule, "systemctl", lambda *args: (1, "boom")):
            self.assertEqual(self.main("forks", "--json"), 0)
        self.assertEqual(json.loads(self.out.getvalue())["state"], "ok")
        self.assertIn("WARN schedule", self.err.getvalue())


class Races(SettingsCase):
    def test_a_setting_saved_while_the_schedule_is_saved_keeps_both(self):
        self.main("enable", "me/app")
        entered, release, setter = threading.Event(), threading.Event(), []
        real = config.load

        def slow():
            data = real()
            if threading.current_thread() is setter[0] and not entered.is_set():
                entered.set()
                release.wait(5)
            return data

        with mock.patch.object(config, "load", slow):
            setter.append(threading.Thread(target=lambda: config.set_setting("tags", True)))
            setter[0].start()
            self.assertTrue(entered.wait(5))
            changer = threading.Thread(target=lambda: config.set_schedule(hour=12))
            changer.start()
            changer.join(0.5)  # it has to wait for the setting
            release.set()
            setter[0].join(5)
            changer.join(5)
        self.assertEqual(config.schedule()["hour"], 12)
        self.assertTrue(config.settings()["tags"])

    def test_a_malformed_config_gets_the_commands_own_answer_not_a_traceback(self):
        self.main("enable", "me/app")
        self.config_file().write_text("{ not json")
        self.assertEqual(self.main("status", "--json"), 0)
        self.assertEqual(json.loads(self.out.getvalue())["state"], "error")
        self.assertEqual(self.main("set-schedule", "--hour", "12"), 2)
        self.assertEqual(len(self.err.getvalue().splitlines()), 1, self.err.getvalue())
        self.assertEqual(self.main("set", "tags", "on"), 2)
        self.assertEqual(self.main("forks", "--json"), 0)


class Schedule(SettingsCase):
    def setUp(self):
        super().setUp()
        self.main("enable", "me/app")
        self.calls.clear()

    def test_until_the_user_says_otherwise_forks_sync_on_monday_at_three(self):
        self.assertEqual(config.schedule(), WEEKLY)

    def test_the_schedule_is_saved_and_printed_and_the_timer_is_left_be(self):
        self.assertEqual(self.main("set-schedule", "--every", "week", "--weekday", "friday", "--hour", "17"), 0)
        chosen = {"every": "week", "weekday": "friday", "hour": 17}
        self.assertEqual((json.loads(self.out.getvalue()), config.schedule(), self.calls), (chosen, chosen, []))

    def test_what_is_not_named_stays_as_it_was(self):
        self.assertEqual(self.main("set-schedule", "--weekday", "sunday"), 0)
        self.assertEqual(self.main("set-schedule", "--every", "day"), 0)
        self.assertEqual(self.main("set-schedule", "--hour", "0"), 0)
        self.assertEqual(config.schedule(), {"every": "day", "weekday": "sunday", "hour": 0})

    def test_a_value_out_of_bounds_is_refused_with_one_line_and_nothing_is_saved(self):
        for argv in (
            ("--every", "month"),
            ("--weekday", "Lunes"),
            ("--hour", "24"),
            ("--hour", "-1"),
            ("--hour", "x"),
            ("--hour", "\u00b2"),
            ("--every", "day", "--hour", "99"),
        ):
            self.assertEqual(self.main("set-schedule", *argv), 2, argv)
            self.assertEqual(len(self.err.getvalue().splitlines()), 1, self.err.getvalue())
        self.assertEqual(config.schedule(), WEEKLY)

    def test_the_bounds_themselves_are_accepted(self):
        for argv in (("--hour", "0"), ("--hour", "23"), ("--weekday", "monday"), ("--weekday", "sunday")):
            self.assertEqual(self.main("set-schedule", *argv), 0, argv)

    def test_a_value_the_config_holds_wrong_reads_as_the_default(self):
        data = json.loads(self.config_file().read_text())
        for held, read in (
            ("daily", WEEKLY),
            ({"every": "month", "weekday": 1, "hour": True}, WEEKLY),
            ({"every": "day", "hour": 24}, {**WEEKLY, "every": "day"}),
        ):
            self.config_file().write_text(json.dumps({**data, "schedule": held}))
            self.assertEqual(config.schedule(), read, held)

    def test_status_carries_the_schedule(self):
        self.main("set-schedule", "--every", "day", "--hour", "9")
        self.main("status", "--json")
        self.assertEqual(json.loads(self.out.getvalue())["schedule"], {**WEEKLY, "every": "day", "hour": 9})

    def test_a_timer_from_before_the_one_schedule_becomes_the_hourly_check(self):
        (self.base / "config/systemd/user" / TIMER).write_text(self.timer().replace("OnCalendar=hourly", "OnCalendar=*-*-* 00/6:00:00"))
        schedule.refresh()
        self.assertIn("OnCalendar=hourly\n", self.timer())
        self.assertEqual(self.calls, [("daemon-reload",), ("restart", TIMER)])


if __name__ == "__main__":
    unittest.main()

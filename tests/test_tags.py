"""`run` pushes the next calendar release tag on a fork's default branch once its checks passed, when the fork's
`tags` setting is on."""

# pyright: basic

import datetime
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.dont_write_bytecode = True
from engine import config, github, sync
from test_sync import UTC, SyncCase


class Tags(SyncCase):
    def setUp(self):
        super().setUp()
        config.set_fork("me/app", "tags", True)

    def ready(self):
        self.gh.default_runs = ["completed success"]

    def tags(self):
        return self.git("tag", "--list", cwd=self.origin).split()

    def open_sync_pr(self):
        self.commit_to(self.upstream, "a.txt", "1")
        self.assertEqual(self.run_forks(), [])
        return self.tip("sync/upstream")

    def test_the_first_tag_is_the_utc_date_and_n_is_one(self):
        self.ready()
        self.assertEqual(self.run_forks(), [])
        self.assertEqual(self.tags(), ["v2026.105.1"])
        self.assertEqual(self.git("cat-file", "-t", "v2026.105.1", cwd=self.origin), "commit")  # lightweight
        self.assertEqual(self.git("rev-parse", "v2026.105.1", cwd=self.origin), self.seed)
        self.assertIn("me/app: tagged v2026.105.1", self.said)

    def test_tags_are_each_forks_own(self):
        config.set_enabled("me/two", True)
        config.set_fork("me/two", "tags", True)
        config.set_fork("me/app", "tags", False)
        self.ready()
        self.assertEqual(self.run_forks(), [])
        self.assertEqual(self.tags(), [])

    def test_a_fork_with_tags_off_gets_none(self):
        config.set_fork("me/app", "tags", False)
        self.ready()
        self.assertEqual(self.run_forks(), [])
        self.assertEqual(self.tags(), [])

    def test_n_counts_up_within_a_day_and_restarts_on_a_new_one(self):
        self.ready()
        self.run_forks()
        self.assertEqual(self.run_forks(), [])
        self.assertEqual(self.tags(), ["v2026.105.1"])  # nothing new: not ahead of its tag
        self.commit_to(self.origin, "a.txt", "1")
        self.run_forks()
        self.clock = datetime.datetime(2026, 1, 6, 0, 5, tzinfo=UTC)
        self.commit_to(self.origin, "b.txt", "2")
        self.run_forks()
        self.clock = datetime.datetime(2026, 12, 25, 23, 59, tzinfo=UTC)
        self.commit_to(self.origin, "c.txt", "3")
        self.run_forks()
        self.assertEqual(sorted(self.tags()), ["v2026.105.1", "v2026.105.2", "v2026.106.1", "v2026.1225.1"])

    def test_ten_comes_after_nine(self):
        self.ready()
        for n in range(1, 10):
            self.git("tag", f"v2026.105.{n}", self.seed, cwd=self.origin)
        self.commit_to(self.origin, "a.txt", "1")
        self.assertEqual(self.run_forks(), [])
        self.assertIn("v2026.105.10", self.tags())

    def test_the_latest_tag_is_found_by_number_not_by_name(self):
        self.ready()
        for n in range(1, 11):
            self.git("tag", f"v2026.105.{n}", self.seed, cwd=self.origin)
        self.commit_to(self.origin, "a.txt", "1")
        self.assertEqual(self.run_forks(), [])
        self.assertIn("v2026.105.11", self.tags())

    def test_other_tags_are_ignored_including_the_upstreams(self):
        self.ready()
        others = ["v0.9.9", "v1.2.3", "v2026.0105.1", "v2026.105.01", "v2026.105", "v2026.99.1", "release-2026.105.1"]
        for name in others:
            self.git("tag", name, self.seed, cwd=self.origin)
        self.git("tag", "v2026.105.7", self.seed, cwd=self.upstream)  # looks like ours, but is theirs
        self.commit_to(self.upstream, "a.txt", "1")  # so that the clone has something to fetch from upstream
        self.assertEqual(self.run_forks(), [])
        self.assertEqual(sorted(self.tags()), sorted([*others, "v2026.105.1"]))

    def test_checks_gate_the_tag(self):
        self.assertEqual(self.run_forks(), [])  # CI still running
        self.assertEqual(self.tags(), [])
        self.gh.default_runs = ["completed failure"]
        self.assertEqual(self.run_forks(), [f"me/app: checks fail on main {self.seed[:7]}, not tagging"])
        self.assertEqual(self.tags(), [])

    def test_only_the_required_checks_gate_the_tag(self):
        self.gh.required = ["Fast checks"]
        self.gh.runs[self.seed] = ["completed success Fast checks", "completed failure Slow browser"]
        self.assertEqual(self.run_forks(), [])
        self.assertEqual(self.tags(), ["v2026.105.1"])

    def test_a_tag_another_machine_pushed_first_is_not_an_error(self):
        self.ready()
        real = sync.Job.git

        def racing(job, *args):
            if args[:3] == ("push", "-q", "origin") and args[3].startswith("refs/tags/"):
                self.git("tag", args[3].removeprefix("refs/tags/"), self.seed, cwd=self.origin)
            return real(job, *args)

        with mock.patch.object(sync.Job, "git", racing):
            self.assertEqual(self.run_forks(), [])
        self.assertEqual(self.tags(), ["v2026.105.1"])

    def test_a_tag_that_does_not_lead_to_the_default_branch_is_a_warning(self):
        self.ready()
        tree = self.git("rev-parse", f"{self.seed}^{{tree}}", cwd=self.origin)
        orphan = self.git("commit-tree", "-m", "orphan", tree, cwd=self.origin)
        self.git("tag", "v2026.105.1", orphan, cwd=self.origin)
        self.commit_to(self.origin, "a.txt", "1")
        warnings = self.run_forks()
        self.assertEqual(len(warnings), 1)
        self.assertIn("latest tag v2026.105.1 isn't on main", warnings[0])
        self.assertEqual(self.tags(), ["v2026.105.1"])

    def test_a_tag_dated_after_today_is_a_warning_not_a_lower_tag(self):
        self.ready()
        self.git("tag", "v2027.101.1", self.seed, cwd=self.origin)
        self.commit_to(self.origin, "a.txt", "1")
        warnings = self.run_forks()
        self.assertEqual(len(warnings), 1)
        self.assertIn("latest tag v2027.101.1 is dated after today", warnings[0])
        self.assertEqual(self.tags(), ["v2027.101.1"])

    def test_a_future_dated_latest_tag_on_the_head_is_still_a_warning(self):
        self.ready()
        self.git("tag", "v2027.101.1", self.seed, cwd=self.origin)
        warnings = self.run_forks()
        self.assertEqual(len(warnings), 1)
        self.assertIn("latest tag v2027.101.1 is dated after today", warnings[0])

    def test_a_head_that_moves_while_its_checks_are_read_is_not_tagged_at_the_old_commit(self):
        self.ready()
        real = sync.Job.checks

        def moving(job, sha):
            answer = real(job, sha)
            if sha == self.seed:
                self.commit_to(self.origin, "late.txt", "pushed during the read")
            return answer

        with mock.patch.object(sync.Job, "checks", moving):
            self.assertEqual(self.run_forks(), [])
        self.assertEqual(self.tags(), [])
        self.assertIn("me/app: main moved while its checks were read; tagging waits for the next run", self.said)

    def test_the_tag_goes_on_the_head_a_merge_in_the_same_run_made(self):
        head = self.open_sync_pr()
        self.gh.runs[self.seed] = ["completed success"]
        self.gh.runs[head] = ["completed success"]
        self.assertEqual(self.run_forks(), [])
        self.assertEqual(self.tags(), [])  # main's head is the merge, and its checks have only started
        self.gh.default_runs = ["completed success"]
        self.assertEqual(self.run_forks(), [])
        self.assertEqual(self.git("rev-parse", "v2026.105.1", cwd=self.origin), self.tip("main"))
        self.assertEqual(len(self.merge_parents("main")), 3)

    def test_a_dry_run_says_what_it_would_tag_and_pushes_none(self):
        self.ready()
        self.assertEqual(self.run_forks(dry=True), [])
        self.assertIn(f"me/app: would push tag v2026.105.1 on {self.seed[:7]}", self.said)
        self.assertEqual(self.tags(), [])

    def test_one_tag_list_is_read_per_run(self):
        self.ready()
        listings = []
        real = github.run

        def spying(*args, **kwargs):
            if "ls-remote" in args and "--tags" in args:
                listings.append(args)
            return real(*args, **kwargs)

        with mock.patch.object(github, "run", spying):
            self.run_forks()
        self.assertEqual(len(listings), 1)


if __name__ == "__main__":
    unittest.main()

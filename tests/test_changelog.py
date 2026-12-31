"""What a fork's last sync brought in from upstream: the conflict agent's lines, else a short run's after a clean merge,
else upstream's commit titles."""

# pyright: basic

import datetime
import json
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.dont_write_bytecode = True
from engine import agents, changelog, config, sync
from test_sync import SyncCase

UTC = datetime.timezone.utc
FAR = datetime.datetime(2031, 1, 5, tzinfo=UTC)  # long after any commit these tests make

CLAUDE = {"id": "claude", "name": "Claude Code", "path": "/usr/bin/claude"}
START_LOOKUP = changelog.start_lookup


class Changelog(SyncCase):
    def setUp(self):
        super().setUp()
        self.lookups = []
        changelog.start_lookup.side_effect = lambda *args: START_LOOKUP(*args[:-1], self.spawn_lookup)

    def spawn_lookup(self, argv, *, cwd, **kwargs):
        self.lookups.append((argv, cwd))

    def finish_lookup(self):
        argv, work = self.lookups.pop()
        args = shlex.split(argv[-1])
        start = args.index("--lookup") + 1
        changelog.lookup(*args[start : start + 5])
        agents.remove(work)

    def open_sync_pr(self):
        self.clock = datetime.datetime.now(UTC)
        self.commit_to(self.upstream, "a.txt", "1")
        self.assertEqual(self.run_forks(), [])
        return self.tip("sync/upstream")

    def merges(self):
        return [c for c in self.gh.calls if c[:2] == ("pr", "merge")]

    def merge_pr(self, head):
        self.gh.runs[head] = ["completed success CI"]
        self.assertEqual(self.run_forks(), [])
        self.assertEqual(len(self.merges()), 1)

    def summary_runs(self):
        return [args[0] for args, _ in self.spawned if "changelog" in " ".join(args[0])]

    def summary_command(self, number=1):
        work = self.spawned[-1][1]["cwd"]
        with mock.patch.object(changelog.runlog, "main", return_value=0) as run:
            changelog.write_summary(work, changelog.summary_path("me/app", number))
        return run.call_args.args[0][-1] if run.called else ""

    def test_a_clean_merge_starts_the_forks_agent_at_its_lowest_effort_and_shows_titles_until_it_writes(self):
        config.set_agent({"preset": "claude", "model": "opus", "effort": "high"})
        old = Path(changelog.summary_path("me/app", 0))
        old.parent.mkdir(parents=True, exist_ok=True)
        old.write_text("- what the last sync brought\n")  # an older sync's: gone once a new one lands
        head = self.open_sync_pr()
        self.merge_pr(head)
        self.assertEqual(len(self.summary_runs()), 1)
        with mock.patch.object(agents, "installed", return_value=[CLAUDE]):
            self.assertIn("--model opus --effort low", self.summary_command())
        work = Path(self.spawned[0][1]["cwd"])
        prompt = (work / "prompt.md").read_text()
        self.assertIn("change a.txt", prompt)
        self.assertIn(str(work / "summary.md"), prompt)
        self.assertFalse(old.exists())
        shown = changelog.shown("me/app")
        self.assertEqual((shown["pr"], shown["lines"], shown["titles"]), (1, [], ["change a.txt"]))
        (work / "summary.md").write_text("- Still writing these lines.\n")
        self.assertEqual(changelog.shown("me/app")["titles"], ["change a.txt"])
        Path(changelog.summary_path("me/app", 1)).write_text("- Upstream reworked a.txt.\n- Nothing else changed.\n")
        self.assertEqual(changelog.shown("me/app")["lines"], ["Upstream reworked a.txt.", "Nothing else changed."])

    def summary_writer(self, exit_code):
        writer = self.base / "write_summary.py"
        writer.write_text(
            "import sys\n"
            "from pathlib import Path\n"
            "prompt = Path(sys.argv[1]).read_text()\n"
            "output = prompt.split('and nothing else, to ', 1)[1].split(', each line', 1)[0]\n"
            "Path(output).write_text('- Upstream added a feature.\\n')\n"
            f"sys.exit({exit_code})\n"
        )
        config.set_agent({agents.CUSTOM: shlex.join([sys.executable, str(writer)]) + " {prompt}"})

    def finish_writer(self):
        ((args, kwargs),) = self.spawned
        done = subprocess.run(args[0], cwd=kwargs["cwd"], env=kwargs["env"], capture_output=True, timeout=10)
        self.assertFalse(Path(kwargs["cwd"]).exists())
        return done.returncode

    def test_a_failed_summary_run_leaves_commit_titles_even_if_it_wrote_a_file(self):
        self.summary_writer(exit_code=1)
        head = self.open_sync_pr()
        with mock.patch.dict("os.environ", {"INVOCATION_ID": ""}):
            self.merge_pr(head)
        self.assertEqual(self.finish_writer(), 1)
        self.assertEqual(changelog.shown("me/app")["lines"], [])
        self.assertEqual(changelog.shown("me/app")["titles"], ["change a.txt"])

    def test_a_successful_summary_run_publishes_its_output(self):
        self.summary_writer(exit_code=0)
        head = self.open_sync_pr()
        with mock.patch.dict("os.environ", {"INVOCATION_ID": ""}):
            self.merge_pr(head)
        self.assertEqual(self.finish_writer(), 0)
        self.assertEqual(changelog.shown("me/app")["lines"], ["Upstream added a feature."])
        self.assertEqual(changelog.shown("me/app")["titles"], [])

    def test_with_no_agent_to_run_the_page_shows_upstreams_commit_titles(self):
        for name in "bcdefgh":
            self.commit_to(self.upstream, f"{name}.txt", name)
        head = self.open_sync_pr()
        self.merge_pr(head)
        with mock.patch.object(agents, "installed", return_value=[]):
            self.assertEqual(self.summary_command(), "")
        shown = changelog.shown("me/app")
        self.assertEqual(shown["lines"], [])
        self.assertEqual(shown["titles"], ["change a.txt", "change h.txt", "change g.txt", "change f.txt", "change e.txt"])
        self.assertEqual(shown["more"], 3)
        self.assertIn("mergedAt", shown)

    def test_the_first_conflict_agent_can_write_directly_to_its_changelog(self):
        self.clock = datetime.datetime.now(UTC)
        self.commit_to(self.origin, "README", "the fork's line\n")
        self.commit_to(self.upstream, "README", "their line\n")
        with mock.patch.object(agents, "installed", return_value=[CLAUDE]):
            self.assertEqual(self.run_forks(), [])
        prompt = Path(agents.named("me/app", ".prompt.md")).read_text()
        path = Path(prompt.split("- Changelog: ", 1)[1].split(", the file", 1)[0])
        path.write_text("- Upstream changed the README.\n")
        self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)

    def test_the_conflict_agents_lines_are_shown_and_no_run_starts(self):
        head = self.open_sync_pr()
        with tempfile.TemporaryDirectory() as tmp:  # the agent's work: a claim, then its merge on top
            work = Path(tmp) / "work"
            self.git("clone", "-q", "-b", "sync/upstream", str(self.origin), str(work), cwd=Path(tmp))
            self.git("commit", "-q", "--allow-empty", "-m", sync.CLAIM + "at x", cwd=work)
            self.git("commit", "-q", "--allow-empty", "-m", "fix: keep the fork's README", cwd=work)
            self.git("push", "-q", "origin", "HEAD", cwd=work)
            head = self.git("rev-parse", "HEAD", cwd=work)
        written = Path(agents.changelog_path("me/app", 1))
        written.parent.mkdir(parents=True, exist_ok=True)
        written.write_text("- Upstream made a.txt say 1.\n")
        self.clock = FAR
        with mock.patch.object(agents, "installed", lambda: [CLAUDE]):
            self.merge_pr(head)
        self.assertEqual(self.summary_runs(), [])
        self.assertEqual(changelog.shown("me/app")["lines"], ["Upstream made a.txt say 1."])
        self.assertFalse(written.exists())

    @mock.patch("engine.notify.thread_id", return_value="dm")
    @mock.patch("engine.notify.alma", return_value="")
    def test_immediate_and_discovered_merges_send_one_notice_per_pr(self, alma, _thread):
        head = self.open_sync_pr()
        self.merge_pr(head)
        self.assertEqual(self.run_forks(), [])
        self.finish_lookup()
        self.assertEqual(alma.call_count, 1)
        self.clock += datetime.timedelta(days=1)
        self.commit_to(self.upstream, "feature.txt", "2")
        self.assertEqual(self.run_forks(now=True), [])
        self.assertEqual(self.gh.merge(("pr", "merge", "2", "--delete-branch"))[0], 0)
        for _ in range(2):
            self.assertEqual(self.run_forks(), [])
            self.finish_lookup()
        self.assertEqual(alma.call_count, 2)
        for n, filename in ((1, "a.txt"), (2, "feature.txt")):
            args = alma.call_args_list[n - 1].args
            self.assertEqual(args[:3], ("thread", "notify", "dm"))
            self.assertIn(f"me/app: Fork sync merged\n\n{sync.TITLE}", args[3])
            self.assertIn(f"change {filename}", args[3])
            self.assertIn(f"[PR #{n}](https://github.com/me/app/pull/{n})", args[3])

    @mock.patch("engine.notify.thread_id", return_value="dm")
    @mock.patch("engine.notify.alma", return_value="")
    def test_discovery_ignores_a_historical_merge_with_an_empty_notice_ledger(self, alma, _thread):
        self.open_sync_pr()
        self.assertEqual(self.gh.merge(("pr", "merge", "1", "--delete-branch"))[0], 0)
        changelog.landed("me/app", "up/app", 1, "https://github.com/me/app/pull/1", ["change a.txt"], True, sync.spawn,
                         merged_at=self.gh.merged[-1])
        ledger = Path(config.state_dir()) / "notified.json"
        agents.write_private(str(ledger), "{}\n")
        for _ in range(2):
            self.assertEqual(self.run_forks(), [])
            self.finish_lookup()
        alma.assert_not_called()
        self.assertEqual(json.loads(ledger.read_text()), {})

    def test_a_manual_merge_replaces_the_previous_changelog_once(self):
        head = self.open_sync_pr()
        with mock.patch.object(agents, "installed", return_value=[]):
            self.merge_pr(head)
        self.clock += datetime.timedelta(days=1)
        self.commit_to(self.upstream, "feature.txt", "2")
        self.assertEqual(self.run_forks(now=True), [])
        self.assertEqual(self.gh.merge(("pr", "merge", "2", "--delete-branch"))[0], 0)
        self.assertEqual(self.run_forks(), [])
        next_conflict = Path(agents.changelog_path("me/app", 3))
        next_conflict.write_text("- For a sync that has not merged yet.\n")
        self.assertEqual(changelog.shown("me/app")["pr"], 1)
        self.finish_lookup()
        self.assertTrue(next_conflict.exists())
        shown = changelog.shown("me/app")
        self.assertEqual(shown["pr"], 2)
        self.assertEqual(shown["titles"], ["change feature.txt"])
        self.assertEqual(shown["mergedAt"], self.gh.merged[-1])
        self.assertEqual(shown["url"], "https://github.com/me/app/pull/2")
        self.assertEqual(len(self.summary_runs()), 2)
        started = len(self.spawned)
        self.assertEqual(self.run_forks(), [])
        self.finish_lookup()
        self.assertEqual(len(self.spawned), started)

    def test_a_manual_squash_reads_the_original_pr_head_after_branch_deletion(self):
        self.open_sync_pr()
        self.assertEqual(self.gh.merge(("pr", "merge", "1", "--squash", "--delete-branch"))[0], 0)
        config.set_setting("sync", False)  # a squash does not join the upstream history to the fork's
        self.assertEqual(self.run_forks(), [])
        self.finish_lookup()
        shown = changelog.shown("me/app")
        self.assertEqual((shown["pr"], shown["titles"]), (1, ["change a.txt"]))

    def test_a_pending_pr_keeps_its_included_revision_when_upstream_rewrites(self):
        head = self.open_sync_pr()
        included = self.git("rev-parse", f"{head}^2", cwd=self.origin)
        self.git("update-ref", "refs/heads/main", self.seed, cwd=self.upstream)
        self.commit_to(self.upstream, "rewritten.txt", "new upstream")
        config.set_setting("sync", False)
        self.merge_pr(head)
        self.assertEqual(changelog.shown("me/app")["titles"], ["change a.txt"])
        saved = json.loads(Path(changelog.record_path("me/app")).read_text())
        self.assertEqual(saved["revisions"], [included])

    def test_slugs_that_differ_in_separator_keep_separate_changelogs(self):
        changelog.landed("a-b/c", "up/c", 1, "url-1", ["first"], True, sync.spawn)
        changelog.landed("a/b-c", "up/b-c", 2, "url-2", ["second"], True, sync.spawn)
        self.assertEqual(changelog.shown("a-b/c")["url"], "url-1")
        self.assertEqual(changelog.shown("a/b-c")["url"], "url-2")

    def test_changelog_lowers_the_effort_embedded_in_model_ids(self):
        for number, name, model, expected in (
            (1, "pi", "openai/gpt-5:high", "openai/gpt-5:off"),
            (2, "agy", "gemini-4-carbon-high", "gemini-4-carbon-low"),
        ):
            with self.subTest(name=name):
                config.set_agent({"preset": name, "model": model})
                changelog.landed("me/app", "up/app", number, "url", ["first"], False, sync.spawn)
                with mock.patch.object(agents, "installed", return_value=[{"id": name}]):
                    self.assertIn(expected, self.summary_command(number))

    def test_sync_does_not_look_up_merged_prs_on_the_sync_path(self):
        head = self.open_sync_pr()
        self.gh.calls.clear()  # opening a PR reads the last merged one, to say if it was squashed
        self.merge_pr(head)
        lookups = [args for args in self.gh.calls if args[:2] == ("pr", "list") and "merged" in args]
        self.assertEqual(lookups, [])
        self.assertEqual(len(self.lookups), 1)  # the run handed the lookup to a detached process

    def test_sync_does_not_discover_the_summary_agent(self):
        head = self.open_sync_pr()
        config.set_agent({"preset": "claude", "model": "opus"})
        with mock.patch.object(agents, "installed", return_value=[CLAUDE]) as discover:
            self.merge_pr(head)
        discover.assert_not_called()
        self.assertEqual(changelog.shown("me/app")["titles"], ["change a.txt"])
        self.assertEqual(len(self.summary_runs()), 1)

    def test_the_conflict_agent_is_told_where_to_write_its_lines(self):
        facts = agents.Facts("me/app", "main", "main", "abc", ["README"], "sync/upstream", 1, "/tmp/x")
        self.assertIn(agents.changelog_path("me/app", 1), agents.prompt(facts, "text"))

    def test_landed_removes_pr_body_files_up_to_merged_pr(self):
        old_body = Path(agents.pr_body_path("me/app", 2))
        cur_body = Path(agents.pr_body_path("me/app", 3))
        next_body = Path(agents.pr_body_path("me/app", 4))
        cur_body.parent.mkdir(parents=True, exist_ok=True)
        for path in (old_body, cur_body, next_body):
            path.write_text("body")
        changelog.landed("me/app", "up/app", 3, "url-3", ["first"], True, sync.spawn)
        self.assertFalse(old_body.exists())
        self.assertFalse(cur_body.exists())
        self.assertTrue(next_body.exists())


if __name__ == "__main__":
    unittest.main()

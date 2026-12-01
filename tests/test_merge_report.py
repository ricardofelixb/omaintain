"""The merge report, on a throwaway fork built here: upstream and the fork changed the same files, and the merge resolved
one conflict by hand, took upstream's side whole for another, dropped one fork change and kept another."""

# pyright: basic

import collections
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.dont_write_bytecode = True
from engine import merge_report
from support import load_entry  # noqa: F401  (loads the stand-ins every test file needs)

TWENTY = [f"line {n}" for n in range(1, 21)]
QUICK = "# Fork\n\n## Quick checks\n\n```sh\nsh checks/both.sh\nsh checks/new.sh\nsh checks/pass.sh\n```\n\n## Known flaky tests\n\n- `false`\n"
CHECKS = {
    "checks/both.sh": 'echo both >> "$RUNS"\necho both is broken\nexit 1\n',
    "checks/new.sh": 'echo new >> "$RUNS"\ntest ! -e fork-only.txt\n',
    "checks/pass.sh": 'echo pass >> "$RUNS"\n',
}


def numbered(changes):
    return "".join(f"{changes.get(n, line)}\n" for n, line in enumerate(TWENTY, 1))


class MergeReport(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.repo, self.runs = self.base / "fork", self.base / "runs"
        env = {
            "XDG_STATE_HOME": str(self.base / "state"), "RUNS": str(self.runs), "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1", "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@t",
        }  # fmt: skip
        patch = mock.patch.dict(os.environ, env)
        patch.start()
        self.addCleanup(patch.stop)

    def git(self, *args, check=True):
        return subprocess.run(["git", "-C", str(self.repo), *args], check=check, capture_output=True, text=True).stdout.strip()

    def commit(self, message, files):
        for name, text in files.items():
            (self.repo / name).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / name).write_text(text)
        self.git("add", "-A")
        self.git("commit", "-qm", message)
        return self.git("rev-parse", "HEAD")

    def fork(self, own=None, more=None):
        """The fork after the agent's work: `sync/upstream` holds the merge of upstream, then a fix on top. `own` are
        the fork's own files beside its changes; `more` names further files both sides had, each with upstream's changes
        to it and the merge's (the fork changed line 2 of each)."""
        more = more or {}
        self.repo.mkdir()
        self.git("init", "-q", "-b", "main")
        shared = {name: numbered({}) for name in ("hand.txt", "whole.txt", "kept.txt", "dropped.txt", *more)}
        self.commit("base", {**shared, **CHECKS})
        self.git("checkout", "-qb", "up")
        self.upstream = self.commit("upstream", {name: numbered({2: "two upstream"}) for name in ("hand.txt", "whole.txt")}
                                    | {name: numbered({20: "twenty upstream"}) for name in ("kept.txt", "dropped.txt")}
                                    | {name: numbered(theirs) for name, (theirs, _) in more.items()})  # fmt: skip
        self.git("checkout", "-q", "main")
        self.commit("fork", {name: numbered({2: "two fork"}) for name in shared} | {"fork-only.txt": "x\n"}
                    | ({"docs/fork.md": QUICK} if own is None else own))  # fmt: skip
        self.git("checkout", "-qb", "sync/upstream")
        self.git("merge", "--no-ff", "up", check=False)  # hand.txt and whole.txt conflict
        self.merge = self.commit("Merge upstream", {
            "hand.txt": numbered({2: "two fork and upstream"}), "whole.txt": numbered({2: "two upstream"}),
            "dropped.txt": numbered({20: "twenty upstream"}), **{name: numbered(result) for name, (_, result) in more.items()},
        })  # fmt: skip
        self.commit("fix: a note", {"note.txt": "x\n"})
        return str(self.repo)

    def test_each_conflict_is_listed_with_its_resolution_and_one_taken_whole_is_flagged(self):
        report = merge_report.build(self.fork())
        self.assertEqual((report["merge"], report["upstream"], report["commitsAfter"]), (self.merge, self.upstream, 1))
        conflicts = {conflict["file"]: conflict for conflict in report["conflicts"]}
        self.assertEqual(sorted(conflicts), ["hand.txt", "whole.txt"])
        self.assertIsNone(conflicts["hand.txt"]["whole"])
        self.assertIn("+two fork and upstream", conflicts["hand.txt"]["diff"])
        self.assertEqual(conflicts["whole.txt"]["whole"], "upstream")

    def test_a_file_the_merge_took_whole_stays_flagged_when_a_later_commit_changes_it(self):
        repo = self.fork()
        self.commit("fix: two files", {"whole.txt": numbered({2: "two upstream", 10: "ten fixed"}), "hand.txt": numbered({2: "two upstream"})})
        conflicts = {c["file"]: (c["whole"], c["wholeAtHead"], c["changedLater"]) for c in merge_report.build(repo)["conflicts"]}
        self.assertEqual(conflicts, {"whole.txt": ("upstream", None, True), "hand.txt": (None, "upstream", True)})
        text = merge_report.render(merge_report.build(repo))
        self.assertIn("whole.txt: EQUALS UPSTREAM'S SIDE WHOLE in the merge", text)
        self.assertIn("hand.txt: resolved by hand, changed again after the merge: HEAD's copy EQUALS UPSTREAM'S SIDE WHOLE", text)

    def test_a_dropped_fork_change_beside_a_line_upstream_changed_is_a_candidate(self):
        report = merge_report.build(self.fork(more={"next.txt": ({3: "three upstream"}, {3: "three upstream"})}))
        self.assertIn("next.txt", [conflict["file"] for conflict in report["conflicts"]])  # git can't merge neighbours
        self.assertIn(("next.txt", 2, "added", ["two fork"]), [(d["file"], d["line"], d["kind"], d["lines"]) for d in report["dropped"]])

    def test_a_line_the_fork_replaced_that_is_back_beside_its_replacement_is_a_candidate(self):
        repo = self.fork(more={"same.txt": ({20: "line 2"}, {2: "two fork", 20: "line 2"})})  # upstream's own `line 2`
        self.commit("fix: both lines", {"kept.txt": numbered({2: "line 2\ntwo fork", 20: "twenty upstream"})})
        lost = [(d["file"], d["line"], d["kind"], d["lines"]) for d in merge_report.build(repo)["dropped"] if d["file"] != "dropped.txt"]
        self.assertEqual(lost, [("kept.txt", 2, "removed", ["line 2"])])

    def test_lines_the_fork_removed_that_are_back_in_place_are_candidates_though_upstreams_copies_of_them_are_gone(self):
        without = "".join(f"{line}\n" for line in TWENTY if line not in ("line 2", "line 3"))
        repo = self.fork({"docs/fork.md": QUICK, "pair.txt": without}, {"pair.txt": ({20: "line 20\nline 2\nline 3"}, {})})
        lost = [(d["kind"], d["lines"]) for d in merge_report.build(repo)["dropped"] if d["file"] == "pair.txt"]
        self.assertEqual(lost, [("removed", ["line 2", "line 3"])])  # as many of each line as a merge would hold

    def test_a_line_the_fork_moved_is_no_candidate_where_the_result_holds_it_once(self):
        moved = numbered({14: "line 15", 15: "new fork\nline 14"})  # `line 14` now below `line 15`, after a new line
        repo = self.fork({"docs/fork.md": QUICK, "moved.txt": moved}, {"moved.txt": ({15: "fifteen upstream"}, {14: "new fork\nline 14", 15: "fifteen upstream"})})
        self.assertEqual([d for d in merge_report.build(repo)["dropped"] if d["file"] == "moved.txt"], [])

    def test_a_fork_change_the_result_lost_is_a_candidate_and_one_it_kept_is_not(self):
        report = merge_report.build(self.fork())
        self.assertEqual([(d["file"], d["line"], d["lines"]) for d in report["dropped"]], [("dropped.txt", 2, ["two fork"])])
        self.commit("fix: carry the fork's line", {"dropped.txt": numbered({2: "two fork", 20: "twenty upstream"})})
        self.assertEqual(merge_report.build(str(self.repo))["dropped"], [])  # a fix after the merge restored it
        os.unlink(self.repo / "fork-only.txt")
        self.commit("fix: tidy", {})
        self.assertEqual([(d["file"], d["line"]) for d in merge_report.build(str(self.repo))["dropped"]], [("fork-only.txt", 1)])

    def test_of_a_block_the_fork_added_only_the_lines_the_result_lost_are_shown(self):
        repo = self.fork({"own.txt": numbered({})})  # a file of the fork's own, which upstream never had
        self.commit("fix: adapt the fork's file", {"own.txt": numbered({7: "seven adapted", 9: ""})})
        lost = [(d["line"], d["count"], d["lines"]) for d in merge_report.build(repo)["dropped"] if d["file"] == "own.txt"]
        self.assertEqual(lost, [(7, 2, ["line 7", "line 9"])])

    def ran(self):
        return dict(collections.Counter(self.runs.read_text().split()))

    def test_a_failing_check_is_new_or_also_fails_on_upstream_and_a_second_run_reuses_what_it_can(self):
        def marks(report):
            return {check["command"]: (check["status"], check.get("origin")) for check in report["checks"]["results"]}

        first = merge_report.build(self.fork())
        expected = {
            "sh checks/both.sh": ("fail", "also fails on upstream"), "sh checks/new.sh": ("fail", "new"),
            "sh checks/pass.sh": ("pass", None),
        }  # fmt: skip
        self.assertEqual((first["checks"]["source"], marks(first)), ("docs/fork.md", expected))  # not the flaky list's `false`
        self.assertIn("both is broken", first["checks"]["results"][0]["output"])
        self.assertEqual(self.ran(), {"both": 2, "new": 2, "pass": 1})  # a failing one at HEAD and at upstream
        again = merge_report.build(str(self.repo))
        self.assertEqual(marks(again), expected)
        both, _, passing = again["checks"]["results"]
        self.assertTrue(passing["cached"] and both["upstream"]["cached"] and not both["cached"])
        self.assertEqual(self.ran(), {"both": 3, "new": 3, "pass": 1})  # only what failed at HEAD ran, and only there
        (self.repo / "note.txt").write_text("not committed\n")
        self.assertTrue(merge_report.build(str(self.repo))["checks"]["dirty"])
        self.assertEqual(self.ran()["pass"], 2)  # HEAD's results say nothing of files that aren't HEAD's
        self.git("checkout", "--", "note.txt")
        merge_report.build(str(self.repo), fresh=True)
        self.assertEqual(self.ran(), {"both": 6, "new": 6, "pass": 3})
        self.assertEqual(len(self.git("worktree", "list").splitlines()), 1)  # upstream's worktree is gone
        self.assertEqual((self.git("status", "--porcelain"), self.git("rev-parse", "HEAD")), ("", first["head"]))

    def test_a_file_git_doesnt_track_keeps_a_remembered_pass_from_being_reused(self):
        repo = self.fork({"docs/fork.md": "## Quick checks\n\n- `test ! -e untracked-failure`\n"})
        self.assertEqual(merge_report.build(repo)["checks"]["results"][0]["status"], "pass")
        (self.repo / "untracked-failure").write_text("")
        checks = merge_report.build(repo)["checks"]
        self.assertEqual((checks["dirty"], checks["results"][0]["status"], checks["results"][0].get("origin")), (True, "fail", "new"))

    def test_the_report_is_made_when_nothing_can_be_remembered_or_upstream_cant_be_checked_out(self):
        repo = self.fork()
        (self.base / "state").write_text("")  # as in a sandbox that lets the agent write its checkout only
        first = merge_report.build(repo)["checks"]["results"]
        self.assertEqual([check.get("origin") for check in first], ["also fails on upstream", "new", None])
        with mock.patch.object(merge_report, "upstream_tree", side_effect=merge_report.Error("git worktree failed (exit 128): read-only")):
            both = merge_report.build(repo)["checks"]["results"][0]
        self.assertEqual((both["status"], both["origin"]), ("fail", "unknown: git worktree failed (exit 128): read-only"))

    def test_a_check_over_its_time_is_reported_as_a_timeout(self):
        repo = self.fork({"docs/fork.md": "## Quick checks\n\n- `sleep 30`\n"})
        check = merge_report.build(repo, limit=0.2)["checks"]["results"][0]
        self.assertEqual((check["command"], check["status"]), ("sleep 30", "timeout"))
        self.assertNotIn("upstream", check)

    def test_without_listed_checks_the_obvious_ones_are_found(self):
        scripts = {"lint": "x", "typecheck": "y", "deploy": "z"}
        own = {"package.json": json.dumps({"scripts": scripts}), "bun.lock": "", "Makefile": "check:\n\ttrue\n"}
        with mock.patch.object(merge_report, "run_check", return_value={"code": 0, "seconds": 0.0, "output": ""}):
            checks = merge_report.build(self.fork(own))["checks"]
        self.assertEqual(checks["source"], "package.json scripts, Makefile")
        self.assertEqual([check["command"] for check in checks["results"]], ["bun run typecheck", "bun run lint", "make check"])

    def test_upstream_is_checked_with_the_dependencies_installed_here(self):
        check = "test -e node_modules/tool && test ! -e fork-only.txt"
        repo = self.fork({"docs/fork.md": f"## Quick checks\n\n```\n{check}\n```\n", ".gitignore": "node_modules\n"})
        (self.repo / "node_modules").mkdir()
        (self.repo / "node_modules/tool").write_text("")
        self.assertEqual(merge_report.build(repo)["checks"]["results"][0]["origin"], "new")

    def test_upstreams_worktree_is_removed_when_the_run_is_interrupted(self):
        repo, real, seen = self.fork(), merge_report.run_check, []

        def interrupted(command, where, limit):
            if where == repo:
                return real(command, where, limit)
            seen.append(where)
            self.assertTrue(os.path.isdir(where))
            raise KeyboardInterrupt

        with mock.patch.object(merge_report, "run_check", interrupted), self.assertRaises(KeyboardInterrupt):
            merge_report.build(repo)
        self.assertFalse(os.path.exists(seen[0]))
        self.assertEqual(len(self.git("worktree", "list").splitlines()), 1)

    def said(self, *argv):
        """(exit code, stdout, stderr) of the command, run in the checkout as an agent runs it."""
        out, err, was = io.StringIO(), io.StringIO(), os.getcwd()
        os.chdir(self.repo)
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = load_entry().main(["merge-report", *argv])
        finally:
            os.chdir(was)
        return code, out.getvalue(), err.getvalue()

    def test_the_command_prints_the_report_for_people_and_as_json(self):
        self.fork()
        code, text, _ = self.said()
        self.assertEqual(code, 0)  # the report was made; what it flags is for the agent to judge
        for part in (
            f"merge {self.merge[:12]}", "1 commit after the merge", "hand.txt: resolved by hand", "+two fork and upstream",
            "whole.txt: EQUALS UPSTREAM'S SIDE WHOLE", "dropped.txt:2", "+two fork", "Checks (from docs/fork.md",
            "FAIL  sh checks/both.sh (exit 1): also fails on upstream", "both is broken", "FAIL  sh checks/new.sh (exit 1): new",
            "pass  sh checks/pass.sh",
        ):  # fmt: skip
            self.assertIn(part, text)
        code, text, _ = self.said("--json", "--merge", self.merge)
        report = json.loads(text)
        self.assertEqual((code, report["merge"], len(report["conflicts"]), len(report["dropped"])), (0, self.merge, 2, 1))
        self.assertIn("pass  sh checks/pass.sh (remembered)", self.said()[1])

    def test_the_command_refuses_a_checkout_without_a_merge(self):
        self.repo.mkdir()
        self.git("init", "-q", "-b", "main")
        self.commit("base", {"a.txt": "x\n"})
        code, out, err = self.said()
        self.assertEqual((code, out), (2, ""))
        self.assertIn("HEAD has no merge commit", err)


if __name__ == "__main__":
    unittest.main()

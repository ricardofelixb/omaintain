"""The merge report, on a throwaway fork built here: upstream and the fork changed the same files, and the merge resolved
one conflict by hand, took upstream's side whole for another, dropped one fork change and kept another."""

# pyright: basic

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
        self.base = Path(temp.name)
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

    def fork(self, own=None):
        """The fork after the agent's work: `sync/upstream` holds the merge of upstream, then a fix on top. `own` are
        the fork's own files beside its changes."""
        self.repo.mkdir()
        self.git("init", "-q", "-b", "main")
        shared = {name: numbered({}) for name in ("hand.txt", "whole.txt", "kept.txt", "dropped.txt")}
        self.commit("base", {**shared, **CHECKS})
        self.git("checkout", "-qb", "up")
        self.upstream = self.commit("upstream", {name: numbered({2: "two upstream"}) for name in ("hand.txt", "whole.txt")}
                                    | {name: numbered({20: "twenty upstream"}) for name in ("kept.txt", "dropped.txt")})  # fmt: skip
        self.git("checkout", "-q", "main")
        self.commit("fork", {name: numbered({2: "two fork"}) for name in shared} | {"fork-only.txt": "x\n"}
                    | ({"docs/fork.md": QUICK} if own is None else own))  # fmt: skip
        self.git("checkout", "-qb", "sync/upstream")
        self.git("merge", "--no-ff", "up", check=False)  # hand.txt and whole.txt conflict
        self.merge = self.commit("Merge upstream", {
            "hand.txt": numbered({2: "two fork and upstream"}), "whole.txt": numbered({2: "two upstream"}),
            "dropped.txt": numbered({20: "twenty upstream"}),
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

    def test_a_fork_change_the_result_lost_is_a_candidate_and_one_it_kept_is_not(self):
        report = merge_report.build(self.fork())
        self.assertEqual([(d["file"], d["line"], d["lines"]) for d in report["dropped"]], [("dropped.txt", 2, ["two fork"])])
        self.commit("fix: carry the fork's line", {"dropped.txt": numbered({2: "two fork", 20: "twenty upstream"})})
        self.assertEqual(merge_report.build(str(self.repo))["dropped"], [])  # a fix after the merge restored it
        os.unlink(self.repo / "fork-only.txt")
        self.commit("fix: tidy", {})
        self.assertEqual([(d["file"], d["line"]) for d in merge_report.build(str(self.repo))["dropped"]], [("fork-only.txt", 1)])


if __name__ == "__main__":
    unittest.main()

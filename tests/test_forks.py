"""`forks --json`, `enable` and `disable`: the account's forks and the switches that pick the ones to tend."""

# pyright: basic

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.dont_write_bytecode = True
from engine import config, github, schedule
from support import listed, load_entry

TOKEN = "github_pat_" + "x9Y8z7W6" * 4
HOST = {"state": "success", "active": True, "host": "github.com", "login": "me"}


class Forks(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.calls = []
        self.hosts = [HOST]
        self.auth = (0, None)  # exit code and text to answer `auth status` with, None for the hosts
        self.repos = [
            listed("me/zeta", "up/zeta"),
            listed("me/app", "up/application", default="trunk"),
            listed("me/old", "up/old", archived=True),
        ]
        self.list_answer = None  # (code, text) to answer `repo list` with instead of the repos
        # a switch installs the engine's copy and starts the timer: both stay in here, never on the real user's
        patch = mock.patch.dict(os.environ, {"HOME": str(self.base), "XDG_CONFIG_HOME": str(self.base / "config")})
        patch.start()
        self.addCleanup(patch.stop)
        self.systemctl = []
        patch = mock.patch.object(schedule, "systemctl", lambda *args: (self.systemctl.append(args), (0, ""))[1])
        patch.start()
        self.addCleanup(patch.stop)
        patch = mock.patch.object(github, "account", self.account)
        patch.start()
        self.addCleanup(patch.stop)
        self.entry = load_entry()
        self.out, self.err = io.StringIO(), io.StringIO()

    def account(self, *args, json_out=False):
        self.calls.append(args)
        if args[:2] == ("auth", "status"):
            code, text = self.auth
            return code, json.dumps({"hosts": {"github.com": self.hosts} if self.hosts else {}}) if text is None else text
        if args[:2] == ("repo", "list"):
            if self.list_answer:
                return self.list_answer
            return 0, json.dumps(self.repos)
        return 1, "unexpected"

    def main(self, *argv):
        with redirect_stdout(self.out), redirect_stderr(self.err):
            return self.entry.main(list(argv))

    def answer(self):
        self.main("forks", "--json")
        return json.loads(self.out.getvalue())

    def config_file(self):
        return self.base / "config/omarchy-fork-maintenance/config.json"

    # -- the list

    def test_the_forks_of_the_active_login_come_sorted_with_their_parent_and_branch(self):
        config.set_enabled("me/app", True)
        answer = self.answer()
        self.assertEqual((answer["state"], answer["login"], answer["message"]), ("ok", "me", ""))
        self.assertEqual(
            answer["forks"],
            [
                {"slug": "me/app", "parent": "up/application", "defaultBranch": "trunk", "archived": False, "enabled": True},
                {"slug": "me/old", "parent": "up/old", "defaultBranch": "main", "archived": True, "enabled": False},
                {"slug": "me/zeta", "parent": "up/zeta", "defaultBranch": "main", "archived": False, "enabled": False},
            ],
        )
        repo_list = next(c for c in self.calls if c[:2] == ("repo", "list"))
        self.assertEqual(repo_list[2], "me")  # the account's own forks, never an organization's
        self.assertIn("--fork", repo_list)
        self.assertEqual(repo_list[repo_list.index("--limit") + 1], "1000")

    def test_the_second_account_of_a_multi_account_gh_is_not_the_one_listed(self):
        self.hosts = [{**HOST, "active": False, "login": "other"}, HOST]
        self.assertEqual(self.answer()["login"], "me")

    def test_a_fork_whose_parent_or_branch_is_unknown_still_lists(self):
        self.repos = [{"nameWithOwner": "me/lone", "parent": None, "defaultBranchRef": None, "isArchived": False}]
        fork = self.answer()["forks"][0]
        self.assertEqual((fork["parent"], fork["defaultBranch"]), ("", ""))

    def test_no_github_login_is_a_state_with_the_message_to_sign_in(self):
        self.hosts = []
        self.assertEqual(self.main("forks", "--json"), 0)
        self.assertEqual(
            json.loads(self.out.getvalue()),
            {
                "state": "logged-out",
                "login": "",
                "message": "Sign in to GitHub with gh to see your forks.",
                "forks": [],
                "conventions": False,
            },
        )
        self.assertFalse([c for c in self.calls if c[:2] == ("repo", "list")])

    def test_a_login_gh_no_longer_accepts_is_logged_out_too(self):
        self.hosts = [{**HOST, "state": "error"}]
        self.assertEqual(self.answer()["state"], "logged-out")

    def test_a_missing_gh_is_a_state(self):
        self.auth = (127, "[Errno 2] No such file or directory: 'gh'")
        answer = self.answer()
        self.assertEqual((answer["state"], answer["forks"]), ("no-gh", []))
        self.assertIn("GitHub CLI", answer["message"])

    def test_a_failing_gh_is_an_error_with_tokens_redacted(self):
        self.list_answer = (1, f"first line\nHTTP 502: bad gateway {TOKEN}")
        self.assertEqual(self.main("forks", "--json"), 0)
        answer = json.loads(self.out.getvalue())
        self.assertEqual((answer["state"], answer["forks"]), ("error", []))
        self.assertNotIn(TOKEN, self.out.getvalue())
        self.assertIn("HTTP 502: bad gateway [redacted]", answer["message"])

    def test_an_unreadable_answer_is_an_error(self):
        self.list_answer = (0, "not json")
        self.assertEqual(self.answer()["state"], "error")

    def test_a_broken_config_is_an_error_not_a_crash(self):
        self.config_file().parent.mkdir(parents=True)
        self.config_file().write_text("{broken")
        answer = self.answer()
        self.assertEqual(answer["state"], "error")
        self.assertIn("config.json", answer["message"])

    def test_gh_tokens_of_every_kind_are_redacted(self):
        text = " ".join(f"{kind}_{'A1b2' * 9}" for kind in ("ghp", "gho", "ghu", "ghs", "ghr")) + f" {TOKEN} ok"
        self.assertEqual(github.redact(text), " ".join(["[redacted]"] * 6) + " ok")

    # -- the switches

    def test_a_switch_is_saved_in_the_config_and_answered_with_the_new_list(self):
        self.assertEqual(self.main("enable", "me/app"), 0)
        self.assertEqual(json.loads(self.config_file().read_text()), {"version": 1, "forks": {"me/app": {"enabled": True}}})
        answer = json.loads(self.out.getvalue())
        self.assertEqual({f["slug"]: f["enabled"] for f in answer["forks"]}, {"me/app": True, "me/old": False, "me/zeta": False})
        names = os.listdir(self.config_file().parent)  # the lock files beside it are all that is not the config
        self.assertEqual(sorted(n for n in names if not n.endswith(".lock")), ["config.json"])  # no temp file left
        self.assertIn(("enable", "--now", schedule.TIMER), self.systemctl)  # asked of the stand-in, not the user's

    def test_a_disabled_fork_keeps_its_entry_and_its_settings_return_when_switched_on_again(self):
        self.config_file().parent.mkdir(parents=True)
        self.config_file().write_text(json.dumps({"version": 1, "forks": {"me/app": {"enabled": True, "cadence": 3}}}))
        self.assertEqual(self.main("disable", "me/app"), 0)
        self.assertEqual(json.loads(self.config_file().read_text())["forks"], {"me/app": {"enabled": False, "cadence": 3}})
        self.assertEqual(self.main("enable", "me/app"), 0)
        self.assertEqual(json.loads(self.config_file().read_text())["forks"], {"me/app": {"enabled": True, "cadence": 3}})

    def test_a_slug_that_is_not_a_fork_of_the_account_is_refused_with_exit_2(self):
        for slug in ("me/unknown", "other/app", "../etc"):
            self.assertEqual(self.main("enable", slug), 2)
        self.assertFalse(self.config_file().exists())
        lines = self.err.getvalue().splitlines()
        self.assertEqual(len(lines), 3)
        self.assertIn("me/unknown is not one of the forks of me", lines[0])

    def test_an_archived_fork_is_refused_with_exit_2(self):
        self.assertEqual(self.main("enable", "me/old"), 2)
        self.assertEqual(self.err.getvalue().strip(), "me/old is archived on GitHub")
        self.assertFalse(self.config_file().exists())

    def test_a_fork_switched_on_and_archived_since_can_still_be_switched_off(self):
        config.set_enabled("me/old", True)
        self.assertEqual(self.main("disable", "me/old"), 0)
        self.assertFalse(config.enabled_slugs())

    def test_a_switch_is_refused_with_the_reason_when_the_list_is_not_there(self):
        self.hosts = []
        self.assertEqual(self.main("enable", "me/app"), 2)
        self.assertEqual(self.err.getvalue().strip(), "Sign in to GitHub with gh to see your forks.")
        self.assertFalse(self.config_file().exists())

    def test_the_forks_switched_on_are_the_enabled_entries_by_slug(self):
        for slug, on in (("me/b", True), ("me/a", True), ("me/c", False)):
            config.set_enabled(slug, on)
        self.assertEqual(config.enabled_slugs(), ["me/a", "me/b"])

    def test_a_config_of_another_version_is_refused_not_rewritten(self):
        self.config_file().parent.mkdir(parents=True)
        self.config_file().write_text(json.dumps({"version": 2, "forks": {}}))
        with self.assertRaises(config.ConfigError):
            config.set_enabled("me/app", True)
        self.assertEqual(json.loads(self.config_file().read_text())["version"], 2)

    def test_the_forks_command_without_json_lists_them_for_a_person(self):
        config.set_enabled("me/app", True)
        self.assertEqual(self.main("forks"), 0)
        self.assertEqual(self.out.getvalue().splitlines()[0], "on   me/app")


class RealRun(unittest.TestCase):
    """`gh` as a program on the PATH, the way the engine really meets it: its two streams stay apart."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.bin = Path(temp.name) / "bin"
        self.bin.mkdir()
        env = {"PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}", "HOME": temp.name,
               "XDG_CONFIG_HOME": str(Path(temp.name) / "config")}
        patch = mock.patch.dict(os.environ, env)
        patch.start()
        self.addCleanup(patch.stop)
        self.out = io.StringIO()

    def gh(self, script):
        path = self.bin / "gh"
        path.write_text("#!/bin/sh\n" + script)
        path.chmod(0o755)

    def answer(self):
        with redirect_stdout(self.out), redirect_stderr(io.StringIO()):
            load_entry().main(["forks", "--json"])
        return json.loads(self.out.getvalue())

    def test_a_logged_out_gh_that_notices_it_on_stderr_is_still_logged_out(self):
        self.gh("echo '{\"hosts\":{}}'\necho 'You are not logged into any GitHub hosts. To log in, run: gh auth login' >&2\n")
        answer = self.answer()
        self.assertEqual((answer["state"], answer["message"]), ("logged-out", "Sign in to GitHub with gh to see your forks."))

    def test_a_gh_too_old_to_print_json_says_which_version_to_update_to(self):
        self.gh("echo 'unknown flag: --json' >&2\nexit 1\n")
        answer = self.answer()
        self.assertEqual(answer["state"], "error")
        self.assertIn("2.81", answer["message"])


if __name__ == "__main__":
    unittest.main()

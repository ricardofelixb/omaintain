"""`upkeep`: the settings of the upkeep of the user's own repos, apart from the fork settings."""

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
from engine import agents, config, github, runner, schedule
from support import load_entry

HOST = {"state": "success", "active": True, "host": "github.com", "login": "me"}
TIMER = "omaintain.timer"
INSTALLED = [{"id": "claude", "name": "Claude Code", "path": "/bin/claude"}, {"id": "pi", "name": "Pi", "path": "/bin/pi"}]


def repo(slug, private=False, fork=False, archived=False, push=True):
    """One repo as `gh api user/repos` prints it, with the fields upkeep reads."""
    return {"full_name": slug, "private": private, "fork": fork, "archived": archived, "permissions": {"pull": True, "push": push}}


class Upkeep(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.calls = []
        self.repos = [repo("me/zeta", private=True), repo("me/app"), repo("me/omarchy", fork=True), repo("me/old", archived=True),
                      repo("them/shared"), repo("them/readonly", push=False)]  # what the user's own and shared repos list
        self.list_answer = None
        patch = mock.patch.dict(os.environ, {"HOME": str(self.base), "XDG_CONFIG_HOME": str(self.base / "config")})
        patch.start()
        self.addCleanup(patch.stop)
        self.systemctl = []
        for target, stand_in in (
            (schedule, ("systemctl", lambda *args: (self.systemctl.append(args), (0, ""))[1])),
            (github, ("account", self.account)),
            (agents, ("installed", lambda: INSTALLED)),
        ):
            patch = mock.patch.object(target, *stand_in)
            patch.start()
            self.addCleanup(patch.stop)
        self.entry = load_entry()
        self.out, self.err = io.StringIO(), io.StringIO()

    def account(self, *args, json_out=False):
        self.calls.append(args)
        if args[:2] == ("auth", "status"):
            return 0, json.dumps({"hosts": {"github.com": [HOST]}})
        if args[0] == "api":
            return self.list_answer or (0, json.dumps([self.repos[:3], self.repos[3:]]))  # --slurp: one array per page
        return 1, "unexpected"

    def main(self, *argv):
        self.out.truncate(0), self.out.seek(0), self.err.truncate(0), self.err.seek(0)
        with redirect_stdout(self.out), redirect_stderr(self.err):
            return self.entry.main(list(argv))

    def answer(self):
        return json.loads(self.out.getvalue())

    def config_file(self):
        return self.base / "config/omaintain/config.json"

    def saved(self):
        return json.loads(self.config_file().read_text())

    # -- R1: the section and its defaults

    def test_a_config_without_upkeep_reads_as_no_repos_monday_and_thursday_at_3_and_no_agent(self):
        self.config_file().parent.mkdir(parents=True)
        self.config_file().write_text(json.dumps({"version": 1, "forks": {}}))
        self.assertEqual(
            config.upkeep(),
            {"repos": {}, "schedule": {"weekdays": ["monday", "thursday"], "hour": 3}, "agent": {}, "reviewer": {}},
        )
        self.assertEqual(config.upkeep_slugs(), [])

    def test_the_defaults_show_in_the_status_with_the_first_installed_preset(self):
        self.assertEqual(self.main("upkeep", "status", "--json"), 0, self.err.getvalue())
        answer = self.answer()
        self.assertEqual((answer["state"], answer["login"]), ("ok", "me"))
        self.assertEqual(answer["schedule"], {"weekdays": ["monday", "thursday"], "hour": 3})
        self.assertEqual(answer["agent"]["chosen"], {"preset": "claude"})
        self.assertEqual([r["slug"] for r in answer["repos"]], ["me/app", "me/zeta", "them/shared"])

    def test_weekdays_are_kept_in_week_order_without_repeats(self):
        self.assertEqual(self.main("upkeep", "schedule", "--weekdays", "friday,monday,friday", "--hour", "22"), 0)
        self.assertEqual(self.answer(), {"weekdays": ["monday", "friday"], "hour": 22})
        self.assertEqual(self.saved()["upkeep"]["schedule"], {"weekdays": ["monday", "friday"], "hour": 22})

    def test_a_part_of_the_schedule_alone_keeps_the_rest(self):
        self.assertEqual(self.main("upkeep", "schedule", "--hour", "0"), 0)
        self.assertEqual(self.answer(), {"weekdays": ["monday", "thursday"], "hour": 0})
        self.assertEqual(self.main("upkeep", "schedule", "--weekdays", "sunday"), 0)
        self.assertEqual(self.answer(), {"weekdays": ["sunday"], "hour": 0})

    def test_a_schedule_that_is_not_possible_is_refused_with_exit_2_and_the_reason(self):
        for argv, said in (
            (("--weekdays", "funday"), "funday is not a weekday"),
            (("--weekdays", ""), "at least one weekday"),
            (("--weekdays", "monday,"), " is not a weekday"),
            (("--hour", "24"), "hour 24"),
            (("--hour", "-1"), "-1"),
            (("--hour", "x"), "x is not a whole number"),
        ):
            self.assertEqual(self.main("upkeep", "schedule", *argv), 2, argv)
            self.assertIn(said, self.err.getvalue())
        self.assertFalse(self.config_file().exists())

    # -- R2: the list

    def test_the_repos_are_the_non_archived_non_forks_the_login_can_push_to_owned_or_shared_sorted_with_their_switches(self):
        config.set_upkeep_enabled("me/app", True)
        self.assertEqual(self.main("upkeep", "repos", "--json"), 0)
        self.assertEqual(
            self.answer(),
            {
                "state": "ok", "login": "me", "message": "",
                "repos": [
                    {"slug": "me/app", "private": False, "enabled": True, "merge": False},
                    {"slug": "me/zeta", "private": True, "enabled": False, "merge": False},
                    {"slug": "them/shared", "private": False, "enabled": False, "merge": False},
                ],
            },
        )  # fmt: skip
        listed = next(c for c in self.calls if c[0] == "api")
        self.assertIn("user/repos?affiliation=owner,collaborator,organization_member&per_page=100", listed)
        self.assertIn("--paginate", listed)
        self.assertIn("--slurp", listed)

    def test_a_github_failure_is_an_error_with_a_redacted_message(self):
        token = "github_pat_" + "x9Y8z7W6" * 4
        self.list_answer = (1, f"boom {token}")
        self.assertEqual(self.main("upkeep", "repos", "--json"), 0)
        answer = self.answer()
        self.assertEqual((answer["state"], answer["repos"]), ("error", []))
        self.assertIn("boom", answer["message"])
        self.assertNotIn(token, answer["message"])

    # -- R3: the commands

    def test_switching_on_one_of_my_own_repos_holds_it_and_installs_the_timer_with_no_fork_on(self):
        self.assertEqual(self.main("upkeep", "on", "me/app"), 0, self.err.getvalue())
        self.assertEqual(self.saved()["upkeep"]["repos"], {"me/app": {"enabled": True, "merge": False}})
        self.assertEqual(self.answer()["repos"][0], {"slug": "me/app", "private": False, "enabled": True, "merge": False})
        self.assertEqual(config.enabled_slugs(), [])
        self.assertEqual((self.base / "config/systemd/user" / TIMER).exists(), True)
        self.assertIn(("enable", "--now", TIMER), self.systemctl)

    def test_switching_on_a_repo_shared_with_the_login_holds_it_under_its_owner(self):
        self.assertEqual(self.main("upkeep", "on", "them/shared"), 0, self.err.getvalue())
        self.assertEqual(self.saved()["upkeep"]["repos"], {"them/shared": {"enabled": True, "merge": False}})

    def test_on_is_refused_for_a_fork_an_archived_repo_a_read_only_one_or_one_not_listed(self):
        for slug in ("me/omarchy", "me/old", "them/readonly", "them/app"):  # the listing holds none of them
            self.assertEqual(self.main("upkeep", "on", slug), 2, slug)
            self.assertIn(f"{slug} is not one of the non-archived non-fork repos me can push to", self.err.getvalue())
        self.assertFalse(self.config_file().exists())

    def test_on_says_in_one_line_why_it_is_refused_when_github_cannot_be_read(self):
        self.list_answer = (1, "boom")
        self.assertEqual(self.main("upkeep", "on", "me/app"), 2)
        self.assertIn("boom", self.err.getvalue())

    def test_off_clears_a_repo_gone_from_github_and_the_last_one_removes_the_timer(self):
        config.set_upkeep_enabled("me/gone", True)
        schedule.keep(schedule.wanted())
        self.systemctl.clear()
        self.assertEqual(self.main("upkeep", "off", "me/gone"), 0, self.err.getvalue())
        self.assertEqual(self.saved()["upkeep"]["repos"]["me/gone"]["enabled"], False)
        self.assertIn(("disable", "--now", TIMER), self.systemctl)

    def test_off_is_refused_for_a_slug_neither_held_nor_listed(self):
        self.assertEqual(self.main("upkeep", "off", "me/nothing"), 2)
        self.assertIn("me/nothing", self.err.getvalue())

    def test_merge_is_only_for_a_repo_the_config_holds_and_is_kept_when_switched_off_and_on(self):
        self.assertEqual(self.main("upkeep", "merge", "me/app", "on"), 2)
        self.assertIn("me/app", self.err.getvalue())
        self.assertEqual(self.main("upkeep", "on", "me/app"), 0)
        self.assertEqual(self.main("upkeep", "merge", "me/app", "on"), 0, self.err.getvalue())
        self.assertEqual(self.answer(), {"slug": "me/app", "enabled": True, "merge": True})
        self.assertEqual(self.main("upkeep", "off", "me/app"), 0)
        self.assertEqual(self.main("upkeep", "on", "me/app"), 0)
        self.assertEqual(config.upkeep()["repos"]["me/app"], {"enabled": True, "merge": True})
        self.assertEqual(self.main("upkeep", "merge", "me/app", "maybe"), 2)

    def test_the_agent_is_saved_for_upkeep_apart_from_the_fork_agent(self):
        self.assertEqual(self.main("set-agent", "claude", "--model", "opus"), 0)
        self.assertEqual(self.main("upkeep", "agent", "pi", "--model", "m1"), 0, self.err.getvalue())
        self.assertEqual(self.answer()["chosen"], {"preset": "pi", "model": "m1"})
        self.assertEqual(self.saved()["agent"], {"preset": "claude", "model": "opus"})
        self.assertEqual(self.saved()["upkeep"]["agent"], {"preset": "pi", "model": "m1"})
        self.assertEqual(config.agent(), {"preset": "claude", "model": "opus"})

    def test_the_fork_agent_is_not_the_one_upkeep_describes(self):
        self.assertEqual(self.main("set-agent", "pi"), 0)
        self.assertEqual(self.main("upkeep", "status", "--json"), 0)
        self.assertEqual(self.answer()["agent"]["chosen"], {"preset": "claude"})

    def test_the_agent_is_checked_as_set_agent_checks(self):
        self.assertEqual(self.main("upkeep", "agent", "gemini"), 2)
        self.assertIn("gemini is not installed", self.err.getvalue())
        self.assertEqual(self.main("upkeep", "agent", "--custom", "rm -rf /; echo"), 2)
        self.assertEqual(self.main("upkeep", "agent"), 2)
        self.assertFalse(self.config_file().exists())

    def test_a_config_without_a_reviewer_reviews_with_the_agent_and_its_model_and_effort(self):
        self.assertEqual(self.main("upkeep", "agent", "pi", "--model", "m1"), 0, self.err.getvalue())
        self.assertEqual(self.main("upkeep", "status", "--json"), 0, self.err.getvalue())
        self.assertEqual(
            self.answer()["review"], {"agent": None, "model": "m1", "effort": None, "instructions": "shipped"}
        )

    def test_the_reviewer_round_trips_through_status_apart_from_the_fork_reviewer(self):
        self.assertEqual(self.main("upkeep", "review", "--agent", "pi", "--model", "r1"), 0, self.err.getvalue())
        self.assertEqual(self.answer()["review"]["agent"], {"preset": "pi", "model": "r1"})
        self.assertEqual(self.main("upkeep", "review", "--effort", "high"), 0, self.err.getvalue())
        self.assertEqual(self.main("upkeep", "status", "--json"), 0, self.err.getvalue())
        self.assertEqual(
            self.answer()["review"],
            {"agent": {"preset": "pi", "model": "r1", "effort": "high"}, "model": "r1", "effort": "high", "instructions": "shipped"},
        )
        self.assertEqual(config.review()["agent"], {})
        self.assertEqual(self.main("upkeep", "review", "--custom", "my-review {prompt} {verdict}"), 0, self.err.getvalue())
        self.assertEqual(self.answer()["review"]["agent"], {"custom": "my-review {prompt} {verdict}"})
        self.assertEqual(self.main("upkeep", "review", "--agent", "same"), 0, self.err.getvalue())
        self.assertEqual(self.answer()["review"]["agent"], None)
        self.assertEqual(self.saved()["upkeep"]["reviewer"], {})

    def test_the_reviewer_is_checked_as_set_review_checks(self):
        self.assertEqual(self.main("upkeep", "review", "--agent", "gemini"), 2)
        self.assertIn("gemini is not installed", self.err.getvalue())
        self.assertEqual(self.main("upkeep", "review", "--model", "m1"), 2)  # the agent's model, while it is the agent
        self.assertEqual(self.main("upkeep", "review", "--agent", "same", "--model", "m1"), 2)
        self.assertEqual(self.main("upkeep", "review", "--agent", "pi", "--custom", "x {prompt}"), 2)
        self.assertEqual(self.main("upkeep", "review"), 2)
        self.assertFalse(self.config_file().exists())

    def test_the_upkeep_review_instructions_are_the_users_own_once_edited_and_shipped_after_reset(self):
        self.assertEqual(self.main("instructions", "show", "--upkeep-review"), 0, self.err.getvalue())
        self.assertTrue(self.out.getvalue().startswith("shipped: "))
        self.assertIn("prompts/upkeep-review.md\n", self.out.getvalue())
        self.assertEqual(self.main("instructions", "edit", "--upkeep-review"), 0, self.err.getvalue())
        path = Path(self.out.getvalue().strip())
        self.assertEqual(path, self.base / "config/omaintain/upkeep-review.md")
        path.write_text("Mine.\n")
        self.assertEqual(self.main("upkeep", "status", "--json"), 0)
        self.assertEqual(self.answer()["review"]["instructions"], "user")
        self.assertFalse((self.base / "config/omaintain/review.md").exists())  # the fork reviewer's stay shipped
        self.assertEqual(self.main("instructions", "reset", "--upkeep-review"), 0)
        self.assertFalse(path.exists())

    def test_the_upkeep_agent_instructions_are_the_users_own_once_edited_and_shipped_after_reset(self):
        self.assertEqual(self.main("instructions", "show", "--upkeep"), 0, self.err.getvalue())
        self.assertIn("prompts/upkeep.md\n", self.out.getvalue())
        self.assertEqual(self.main("instructions", "edit", "--upkeep"), 0, self.err.getvalue())
        path = Path(self.out.getvalue().strip())
        self.assertEqual(path, self.base / "config/omaintain/upkeep.md")
        path.write_text("Mine.\n")
        self.assertEqual(self.main("upkeep", "status", "--json"), 0)
        self.assertEqual(self.answer()["agent"]["instructions"], "user")
        self.assertEqual(self.answer()["review"]["instructions"], "shipped")
        self.assertFalse((self.base / "config/omaintain/fork-conflicts.md").exists())  # the forks' stay shipped
        self.assertEqual(self.main("instructions", "reset", "--upkeep"), 0)
        self.assertFalse(path.exists())

    def test_the_plain_status_shows_the_schedule_and_the_agent_with_the_repos(self):
        self.assertEqual(self.main("upkeep", "schedule", "--weekdays", "friday", "--hour", "22"), 0)
        self.assertEqual(self.main("upkeep", "on", "me/app"), 0)
        self.assertEqual(self.main("upkeep", "status"), 0, self.err.getvalue())
        said = self.out.getvalue()
        self.assertIn("on   me/app", said)
        self.assertIn("friday at 22:00", said)
        self.assertIn("claude", said)
        self.assertEqual(self.main("upkeep", "repos"), 0)
        self.assertNotIn("22:00", self.out.getvalue())

    # -- R4: the timer

    def test_the_timer_is_wanted_with_only_an_upkeep_repo_on(self):
        self.assertEqual(schedule.wanted(), [])
        self.assertFalse(config.anything_on())
        config.set_upkeep_enabled("me/app", True)
        self.assertEqual(config.enabled_slugs(), [])
        self.assertEqual(schedule.wanted(), ["me/app"])
        self.assertTrue(config.anything_on())

    def test_a_fork_alone_is_still_anything_on(self):
        config.set_enabled("me/fork", True)
        self.assertTrue(config.anything_on())
        self.assertEqual(config.upkeep_slugs(), [])

    # -- R5: independence

    def test_no_upkeep_command_changes_the_fork_settings_and_no_fork_command_the_upkeep(self):
        config.set_enabled("me/fork", True)
        config.set_setting("merge", False)
        config.set_schedule(weekday="friday")
        self.assertEqual(self.main("set-agent", "claude"), 0)
        before = {k: v for k, v in self.saved().items() if k != "upkeep"}
        for argv in (
            ("on", "me/app"), ("merge", "me/app", "on"), ("schedule", "--hour", "9", "--weekdays", "tuesday"),
            ("agent", "pi"), ("off", "me/app"),
        ):
            self.assertEqual(self.main("upkeep", *argv), 0, (argv, self.err.getvalue()))
        self.assertEqual({k: v for k, v in self.saved().items() if k != "upkeep"}, before)
        held = self.saved()["upkeep"]
        self.assertEqual(self.main("set-agent", "pi"), 0)
        self.assertEqual(self.main("set-schedule", "--hour", "5"), 0)
        self.assertEqual(self.main("set", "sync", "off"), 0)
        config.set_enabled("me/other", True)
        self.assertEqual(self.saved()["upkeep"], held)

    def test_the_upkeep_section_travels_with_the_config_to_a_new_runner(self):
        config.set_upkeep_enabled("me/app", True)
        config.set_upkeep_schedule(["friday"], 7)
        sent = self.saved()
        self.config_file().unlink()
        payload = json.dumps({"config": sent}).encode()
        self.assertEqual(runner.receive(payload), "config")
        self.assertEqual(self.saved()["upkeep"], sent["upkeep"])
        self.assertEqual(config.upkeep_slugs(), ["me/app"])

    def test_upkeep_goes_to_the_runner_and_brings_the_installed_copy_up_to_date(self):
        self.assertIn("upkeep", self.entry.FORWARDED)
        self.assertIn("upkeep", self.entry.UPGRADES)


if __name__ == "__main__":
    unittest.main()

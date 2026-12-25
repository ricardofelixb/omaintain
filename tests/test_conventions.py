"""The "Recommended fork conventions" switch: the conflict prompt gains the omaintain-forks skill, and the skill is
copied into the skill folder of each AI harness found on this machine, which turning the switch off takes back."""

# pyright: basic

import hashlib
import io
import json
import os
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.dont_write_bytecode = True
import test_agents
import test_runner
from engine import agents, config, github, review, schedule, skills, sync
from support import ROOT, load_entry
from test_sync import SyncCase

SKILL = (ROOT / "skills/omaintain-forks/SKILL.md").read_text()
BODY = SKILL.split("\n---\n", 1)[1].lstrip("\n")  # without its front matter
UNATTENDED = "Nobody answers questions here, so where these conventions say to ask, choose what keeps the fork's behavior and say so in your report."
FACTS = agents.Facts("me/app", "main", "main", "abc123", ["README"], "sync/upstream", 7, "/state/agents/me-app")


class Case(SyncCase):
    """This machine: a home of its own, and a login shell that finds only the harnesses a test names."""

    login_shell = test_agents.Agents.login_shell
    conflict = test_agents.Choice.conflict

    def setUp(self):
        super().setUp()
        self.spawned = []
        self.entry = load_entry()
        for patch in (
            mock.patch.object(sync, "spawn", lambda *a, **k: self.spawned.append((a, k))),
            mock.patch.object(schedule, "systemctl", lambda *args: (0, "")),
            mock.patch.dict(os.environ, {"INVOCATION_ID": ""}),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = self.entry.main(list(argv))
        self.out, self.err = out.getvalue(), err.getvalue()
        return code

    def held(self):
        return json.loads((self.base / "config/omaintain/config.json").read_text())

    def claimed_prompt(self):
        """What the agent of a conflict claimed now is told."""
        self.conflict()
        self.assertEqual(self.run_forks(), [])
        text = (self.base / "state/omaintain/agents/me-app.prompt.md").read_text()
        told, found, _ = text.partition(review.FINDINGS)  # the review loop's own part comes last
        self.assertTrue(found, text[-400:])
        return told + "\n"


class Switch(Case):
    def test_a_fresh_install_has_it_off_and_a_neutral_prompt(self):
        self.login_shell("claude")
        self.assertEqual(self.main("status", "--json"), 0, self.err)
        self.assertIs(json.loads(self.out)["conventions"], False)
        text = self.claimed_prompt()
        before, sep, _ = text.partition("\n\n# Pull request format\n")
        self.assertTrue(sep)
        self.assertTrue(before.endswith(agents.instructions().rstrip()))  # facts, instructions, then PR format
        for words in ("# Fork conventions", UNATTENDED, "fork-owned folders", "inventory in `docs/fork.md`", "# Fork maintenance"):
            self.assertNotIn(words, text)

    def test_set_conventions_saves_it_and_status_says_so(self):
        self.login_shell()
        self.assertEqual(self.main("set-conventions", "on"), 0, self.err)
        self.assertEqual(json.loads(self.out), {"conventions": True})
        self.assertIs(self.held()["conventions"], True)
        self.assertTrue(self.held()["forks"]["me/app"]["enabled"])  # everything else is kept
        self.assertEqual(self.main("status", "--json"), 0, self.err)
        self.assertIs(json.loads(self.out)["conventions"], True)
        self.assertEqual(self.main("forks", "--json"), 0, self.err)
        self.assertIs(json.loads(self.out)["conventions"], True)  # the panel's first, light listing says it too
        self.assertEqual(self.main("set-conventions", "off"), 0, self.err)
        self.assertEqual(json.loads(self.out), {"conventions": False})
        self.assertIs(self.held()["conventions"], False)

    def test_the_listings_say_it_even_when_github_cant_be_read(self):
        self.assertEqual(self.main("set-conventions", "on"), 0, self.err)
        with mock.patch.object(github, "login", lambda: ("logged-out", "", github.SIGN_IN)):
            for listing in ("forks", "status"):  # the panel keeps the skill folders in step from either
                self.assertEqual(self.main(listing, "--json"), 0, self.err)
                self.assertEqual(json.loads(self.out)["state"], "logged-out")
                self.assertIs(json.loads(self.out)["conventions"], True)

    def test_a_config_that_cant_be_read_says_nothing_of_it(self):
        (self.base / "config/omaintain/config.json").write_text("{")
        self.assertEqual(self.main("forks", "--json"), 0, self.err)
        self.assertEqual(json.loads(self.out)["state"], "error")
        self.assertNotIn("conventions", json.loads(self.out))  # not known is not off: no copy is taken back for it

    def test_a_value_that_is_not_on_or_off_is_refused(self):
        self.assertEqual(self.main("set-conventions", "yes"), 2)
        self.assertEqual(self.err.strip(), "yes is not on or off")
        self.assertNotIn("conventions", self.held())

    def test_a_config_that_holds_it_wrong_reads_as_off(self):
        data = self.held()
        data["conventions"] = "on"
        config.save(data)
        self.assertIs(config.conventions(), False)
        self.assertEqual(agents.conventions(), "")

    def test_the_prompt_is_the_facts_the_instructions_then_the_conventions(self):
        text = agents.prompt(FACTS, "THE INSTRUCTIONS\n", BODY)
        self.assertEqual(text, agents.prompt(FACTS, "THE INSTRUCTIONS\n") + f"\n# Fork conventions\n\n{UNATTENDED}\n\n{BODY}")
        self.assertNotIn("license: MIT", text)  # the skill's front matter stays out

    def test_with_it_on_a_claimed_conflict_gets_the_whole_skill_after_the_shipped_instructions(self):
        self.login_shell("claude")
        self.assertEqual(self.main("set-conventions", "on"), 0, self.err)
        self.assertEqual(agents.conventions(), BODY)
        text = self.claimed_prompt()
        before, sep, _ = text.partition("\n\n# Pull request format\n")
        self.assertTrue(sep)
        shipped = (ROOT / "prompts/fork-conflicts.md").read_text()
        self.assertTrue(before.endswith(f"{shipped}\n# Fork conventions\n\n{UNATTENDED}\n\n{BODY}".rstrip()), before[-400:])
        self.assertIn("fork-owned folders", text)

    def test_with_it_on_the_users_instructions_come_before_the_conventions(self):
        self.login_shell("claude")
        override = self.base / "config/omaintain/fork-conflicts.md"
        override.write_text("Run make check\n")
        self.assertEqual(self.main("set-conventions", "on"), 0, self.err)
        text = self.claimed_prompt()
        before, sep, _ = text.partition("\n\n# Pull request format\n")
        self.assertTrue(sep)
        self.assertTrue(before.endswith(f"Run make check\n\n# Fork conventions\n\n{UNATTENDED}\n\n{BODY}".rstrip()), before[-400:])

    def test_the_installed_copy_carries_the_skill_for_the_timers_runs(self):
        self.assertTrue(schedule.install_copy())
        copy = self.base / ".local/share/omaintain/skills/omaintain-forks/SKILL.md"
        self.assertEqual(copy.read_text(), SKILL)


class Installed(Case):
    """`skills install|remove|status`, on this machine."""

    def setUp(self):
        super().setUp()
        self.claude = self.base / ".claude/skills/omaintain-forks"
        self.shared = self.base / ".agents/skills/omaintain-forks"  # Codex, pi and Gemini CLI read this one
        self.agy = self.base / ".gemini/config/skills/omaintain-forks"

    def record(self):
        return json.loads((self.base / "state/omaintain/skills.json").read_text())

    def status(self):
        self.assertEqual(self.main("skills", "status", "--json"), 0, self.err)
        return json.loads(self.out)

    def states(self):
        return {row["harness"]: row["state"] for row in self.status()}

    def install(self):
        self.assertEqual(self.main("skills", "install"), 0, self.err)
        return self.out.splitlines()

    def remove(self):
        self.assertEqual(self.main("skills", "remove"), 0, self.err)
        return self.out.splitlines()

    def newer(self, text="---\nname: omaintain-forks\n---\n\n# A newer skill\n"):
        """The plugin was updated: the skill it ships says something else."""
        folder = self.base / "newer/omaintain-forks"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "SKILL.md").write_text(text)
        patch = mock.patch.object(skills, "shipped", lambda: str(folder))
        patch.start()
        self.addCleanup(patch.stop)
        return text

    def test_one_copy_per_distinct_folder_of_the_harnesses_found(self):
        self.login_shell("claude", "codex", "pi")
        self.assertEqual(self.install(), [f"installed {self.claude}", f"installed {self.shared}"])
        for copy in (self.claude, self.shared):
            self.assertEqual([p.name for p in copy.iterdir()], ["SKILL.md"])
            self.assertEqual((copy / "SKILL.md").read_text(), SKILL)
            self.assertFalse(copy.is_symlink())
        self.assertFalse(self.agy.exists())  # Antigravity is not installed
        self.assertFalse((self.base / ".gemini").exists())
        self.assertFalse((self.base / ".pi").exists())  # a second copy there would show pi the skill twice
        held = self.record()
        self.assertEqual(held["version"], 1)
        self.assertEqual([copy["path"] for copy in held["copies"]], [str(self.claude), str(self.shared)])
        for copy in held["copies"]:
            self.assertEqual(sorted(copy), ["path", "sha256"])
            self.assertRegex(copy["sha256"], r"^[0-9a-f]{64}$")
        self.assertEqual(held["copies"][0]["sha256"], held["copies"][1]["sha256"])

    def test_each_harness_has_the_folder_its_docs_name(self):
        self.login_shell("claude", "codex", "pi", "agy", "gemini")
        self.install()
        self.assertEqual(
            [(row["harness"], row["path"], row["state"]) for row in self.status()],
            [
                ("Claude Code", str(self.claude), "installed"),
                ("Codex", str(self.shared), "installed"),
                ("pi", str(self.shared), "installed"),
                ("Antigravity", str(self.agy), "installed"),
                ("Gemini", str(self.shared), "installed"),
            ],
        )
        self.assertEqual(len(self.record()["copies"]), 3)

    def test_status_lists_only_the_harnesses_found_and_writes_nothing(self):
        self.login_shell("pi")
        self.assertEqual(self.status(), [{"harness": "pi", "path": str(self.shared), "state": "absent"}])
        self.assertFalse((self.base / ".agents").exists())
        self.assertFalse((self.base / "state/omaintain/skills.json").exists())
        self.assertEqual(self.main("skills", "status"), 0, self.err)
        self.assertEqual(self.out, f"pi  absent  {self.shared}\n")

    def test_with_no_harness_nothing_is_installed(self):
        self.login_shell()
        self.assertEqual(self.install(), [])
        self.assertEqual(self.status(), [])
        self.assertEqual(self.remove(), [])

    def test_a_folder_already_there_is_yours_and_untouched(self):
        self.login_shell("claude", "pi")
        self.shared.mkdir(parents=True)
        (self.shared / "SKILL.md").write_text(SKILL)  # even the same words: the record doesn't own it
        self.assertEqual(self.install(), [f"installed {self.claude}", f"yours, left as is: {self.shared}"])
        self.assertEqual(self.states(), {"Claude Code": "installed", "pi": "yours"})
        self.assertEqual([copy["path"] for copy in self.record()["copies"]], [str(self.claude)])
        self.assertEqual(self.remove(), [f"removed {self.claude}"])
        self.assertEqual((self.shared / "SKILL.md").read_text(), SKILL)
        self.assertFalse(self.claude.exists())

    def test_your_own_link_is_unchanged_by_on_and_off(self):
        self.login_shell("codex")
        own = self.base / "mine/omaintain-forks"
        own.mkdir(parents=True)
        (own / "SKILL.md").write_text("my own conventions\n")
        self.shared.parent.mkdir(parents=True)
        self.shared.symlink_to(own)
        self.assertEqual(self.install(), [f"yours, left as is: {self.shared}"])
        self.assertEqual(self.states(), {"Codex": "yours"})
        self.assertEqual(self.remove(), [])
        self.assertEqual(os.readlink(self.shared), str(own))
        self.assertEqual((own / "SKILL.md").read_text(), "my own conventions\n")

    def test_a_link_that_points_nowhere_and_a_plain_file_are_yours_too(self):
        self.login_shell("claude", "pi")
        self.claude.parent.mkdir(parents=True)
        self.claude.symlink_to(self.base / "gone")
        self.shared.parent.mkdir(parents=True)
        self.shared.write_text("a file, not a folder\n")
        self.assertEqual(self.install(), [f"yours, left as is: {self.claude}", f"yours, left as is: {self.shared}"])
        self.assertTrue(self.claude.is_symlink())
        self.assertEqual(self.shared.read_text(), "a file, not a folder\n")
        self.assertEqual(self.record()["copies"], [])

    def test_remove_deletes_the_unchanged_copies_and_empties_the_record(self):
        self.login_shell("claude", "pi")
        self.install()
        other = self.claude.parent / "another-skill"
        other.mkdir()
        self.assertEqual(self.remove(), [f"removed {self.claude}", f"removed {self.shared}"])
        self.assertFalse(self.claude.exists() or self.shared.exists())
        self.assertTrue(other.is_dir() and self.shared.parent.is_dir())  # the folders of the harnesses stay
        self.assertEqual(self.record(), {"version": 1, "copies": []})
        self.assertEqual(self.states(), {"Claude Code": "absent", "pi": "absent"})

    def test_a_copy_you_edited_is_kept_reported_and_no_longer_recorded(self):
        self.login_shell("claude", "pi")
        self.install()
        (self.claude / "SKILL.md").write_text(SKILL + "\nMy own rule.\n")
        self.assertEqual(self.states(), {"Claude Code": "edited", "pi": "installed"})
        self.assertEqual(self.install(), [f"edited, left as is: {self.claude}"])  # staying on doesn't overwrite it
        self.assertEqual(self.remove(), [f"edited, left as is: {self.claude}", f"removed {self.shared}"])
        self.assertEqual((self.claude / "SKILL.md").read_text(), SKILL + "\nMy own rule.\n")
        self.assertFalse(self.shared.exists())
        self.assertEqual(self.record()["copies"], [])
        self.assertEqual(self.states(), {"Claude Code": "yours", "pi": "absent"})  # it is yours from now on
        self.assertEqual(self.install(), [f"yours, left as is: {self.claude}", f"installed {self.shared}"])

    def test_a_file_you_added_to_a_copy_makes_it_edited(self):
        self.login_shell("claude")
        self.install()
        (self.claude / "notes.md").write_text("mine\n")
        self.assertEqual(self.remove(), [f"edited, left as is: {self.claude}"])
        self.assertEqual((self.claude / "notes.md").read_text(), "mine\n")

    def test_a_copy_you_replaced_by_a_link_is_never_followed(self):
        self.login_shell("claude")
        self.install()
        own = self.base / "mine"
        own.mkdir()
        (own / "SKILL.md").write_text(SKILL)  # the very words the record holds
        (self.claude / "SKILL.md").unlink()
        self.claude.rmdir()
        self.claude.symlink_to(own)
        self.assertEqual(self.states(), {"Claude Code": "edited"})
        self.assertEqual(self.remove(), [f"edited, left as is: {self.claude}"])
        self.assertTrue(self.claude.is_symlink())
        self.assertEqual((own / "SKILL.md").read_text(), SKILL)

    def linked_away(self, folder):
        """You moved a folder elsewhere and left a link to it in its place."""
        elsewhere = self.base / "elsewhere" / folder.name
        elsewhere.parent.mkdir(parents=True, exist_ok=True)
        folder.rename(elsewhere)
        folder.symlink_to(elsewhere)
        return elsewhere

    def test_a_copy_now_reached_through_a_link_is_not_removed(self):
        self.login_shell("claude")
        self.install()
        elsewhere = self.linked_away(self.claude.parent)  # behind the link, the very copy the record holds
        self.assertEqual(self.states(), {"Claude Code": "edited"})
        self.assertEqual(self.remove(), [f"reached through a link, left as is: {self.claude}"])
        self.assertEqual((elsewhere / "omaintain-forks/SKILL.md").read_text(), SKILL)
        self.assertEqual(self.record()["copies"], [])
        self.assertEqual(self.states(), {"Claude Code": "yours"})

    def test_a_copy_now_reached_through_a_link_is_not_updated(self):
        self.login_shell("claude")
        self.install()
        elsewhere = self.linked_away(self.base / ".claude")  # a link anywhere on the way counts
        self.newer()
        self.assertEqual(self.install(), [f"reached through a link, left as is: {self.claude}"])
        self.assertEqual((elsewhere / "skills/omaintain-forks/SKILL.md").read_text(), SKILL)

    def test_nothing_is_installed_through_a_link(self):
        self.login_shell("claude", "pi")
        self.claude.parent.mkdir(parents=True)
        elsewhere = self.linked_away(self.claude.parent)
        self.assertEqual(
            self.install(),
            [f"not installed, its folder is reached through a link: {self.claude}", f"installed {self.shared}"],
        )
        self.assertEqual(list(elsewhere.iterdir()), [])
        self.assertEqual([copy["path"] for copy in self.record()["copies"]], [str(self.shared)])
        self.assertEqual(self.states(), {"Claude Code": "absent", "pi": "installed"})

    def test_your_skill_behind_a_linked_folder_is_yours(self):
        self.login_shell("claude")
        self.claude.mkdir(parents=True)
        (self.claude / "SKILL.md").write_text(SKILL)
        elsewhere = self.linked_away(self.claude.parent)
        self.assertEqual(self.install(), [f"yours, left as is: {self.claude}"])
        self.assertEqual(self.states(), {"Claude Code": "yours"})
        self.assertEqual(self.remove(), [])
        self.assertEqual((elsewhere / "omaintain-forks/SKILL.md").read_text(), SKILL)

    def test_a_folder_swapped_for_a_link_while_a_copy_is_removed_loses_nothing_behind_the_link(self):
        self.login_shell("claude")
        self.install()
        other = self.base / "other/omaintain-forks"
        other.mkdir(parents=True)
        (other / "SKILL.md").write_text(SKILL)  # the very words the record holds
        digest = skills.digest

        def swapped_once_checked(*args):
            said = digest(*args)
            if not self.claude.parent.is_symlink():
                self.claude.parent.rename(self.base / "moved")
                self.claude.parent.symlink_to(other.parent)
            return said

        with mock.patch.object(skills, "digest", swapped_once_checked):
            self.remove()
        self.assertEqual((other / "SKILL.md").read_text(), SKILL)

    def saved_once_checked(self):
        """skills.digest, with your editor saving the copy right after it was first found to be as recorded."""
        digest, saved = skills.digest, []

        def saving(*args):
            said = digest(*args)
            if len(args) == 2 and not saved:  # the copy, not the shipped skill
                (self.claude / "SKILL.md").write_text("my edit\n")
                saved.append(True)
            return said

        return mock.patch.object(skills, "digest", saving)

    def test_a_copy_saved_while_it_is_removed_is_kept(self):
        self.login_shell("claude")
        self.install()
        with self.saved_once_checked():
            self.assertEqual(self.remove(), [f"edited, left as is: {self.claude}"])
        self.assertEqual((self.claude / "SKILL.md").read_text(), "my edit\n")
        self.assertEqual(os.listdir(self.claude.parent), ["omaintain-forks"])
        self.assertEqual(self.record()["copies"], [])

    def test_a_copy_saved_while_it_is_updated_is_kept(self):
        self.login_shell("claude")
        self.install()
        self.newer()
        with self.saved_once_checked():
            self.assertEqual(self.install(), [f"edited, left as is: {self.claude}"])
        self.assertEqual((self.claude / "SKILL.md").read_text(), "my edit\n")
        self.assertEqual(os.listdir(self.claude.parent), ["omaintain-forks"])
        self.assertEqual(self.states(), {"Claude Code": "edited"})

    def test_a_copy_saved_while_it_is_removed_is_kept_aside_when_its_place_is_taken(self):
        self.login_shell("claude")
        self.install()
        digest, calls = skills.digest, []

        def saving_then_taking_its_place(*args):
            said = digest(*args)
            calls.append(args)
            if len(calls) == 1:
                (self.claude / "SKILL.md").write_text("my edit\n")
            elif len(calls) == 2:  # the copy is aside by now
                self.claude.mkdir()
                (self.claude / "SKILL.md").write_text("another\n")
            return said

        with mock.patch.object(skills, "digest", saving_then_taking_its_place):
            self.assertEqual(self.main("skills", "remove"), 1)
        (kept,) = [name for name in os.listdir(self.claude.parent) if name != "omaintain-forks"]
        self.assertIn(f"it is kept as {self.claude.parent / kept}", self.err)
        self.assertEqual((self.claude.parent / kept / "SKILL.md").read_text(), "my edit\n")
        self.assertEqual((self.claude / "SKILL.md").read_text(), "another\n")

    def test_a_newer_shipped_skill_replaces_the_unchanged_copies_only(self):
        self.login_shell("claude", "pi")
        self.install()
        (self.shared / "SKILL.md").write_text("edited\n")
        before = self.record()["copies"]
        text = self.newer()
        self.assertEqual(self.install(), [f"updated {self.claude}", f"edited, left as is: {self.shared}"])
        self.assertEqual((self.claude / "SKILL.md").read_text(), text)
        self.assertEqual((self.shared / "SKILL.md").read_text(), "edited\n")
        after = self.record()["copies"]
        self.assertNotEqual(after[0]["sha256"], before[0]["sha256"])
        self.assertEqual(after[1], before[1])
        self.assertEqual(self.states(), {"Claude Code": "installed", "pi": "edited"})
        self.assertEqual(self.install(), [f"edited, left as is: {self.shared}"])  # nothing left to bring up to date
        self.assertEqual(self.remove(), [f"removed {self.claude}", f"edited, left as is: {self.shared}"])

    def test_a_harness_installed_later_gets_its_copy_on_the_next_install(self):
        self.login_shell("claude")
        self.assertEqual(self.install(), [f"installed {self.claude}"])
        self.login_shell("claude", "agy")
        self.assertEqual(self.install(), [f"installed {self.agy}"])
        self.assertEqual(self.states(), {"Claude Code": "installed", "Antigravity": "installed"})
        self.assertEqual(self.install(), [])

    def test_a_copy_of_a_harness_that_is_gone_is_still_removed(self):
        self.login_shell("claude", "pi")
        self.install()
        self.login_shell("claude")
        self.assertEqual(self.remove(), [f"removed {self.claude}", f"removed {self.shared}"])
        self.assertFalse(self.shared.exists())

    def test_a_copy_you_deleted_comes_back_while_the_switch_is_on(self):
        self.login_shell("claude")
        self.install()
        (self.claude / "SKILL.md").unlink()
        self.claude.rmdir()
        self.assertEqual(self.states(), {"Claude Code": "absent"})
        self.assertEqual(self.install(), [f"installed {self.claude}"])
        self.assertEqual(len(self.record()["copies"]), 1)

    def test_a_record_naming_a_folder_that_is_no_skill_folder_removes_nothing_there(self):
        self.login_shell("claude")
        self.install()
        elsewhere = self.base / "Documents/omaintain-forks"
        elsewhere.mkdir(parents=True)
        (elsewhere / "SKILL.md").write_text(SKILL)
        held = self.record()
        held["copies"].append({"path": str(elsewhere), "sha256": held["copies"][0]["sha256"]})
        (self.base / "state/omaintain/skills.json").write_text(json.dumps(held))
        self.newer()
        self.assertEqual(self.install(), [f"updated {self.claude}"])
        self.assertEqual((elsewhere / "SKILL.md").read_text(), SKILL)
        self.assertEqual(self.remove(), [f"removed {self.claude}"])
        self.assertEqual((elsewhere / "SKILL.md").read_text(), SKILL)

    def test_a_record_that_cant_be_read_owns_nothing(self):
        self.login_shell("claude")
        self.install()
        (self.base / "state/omaintain/skills.json").write_text("{not json")
        self.assertEqual(self.states(), {"Claude Code": "yours"})
        self.assertEqual(self.remove(), [])
        self.assertTrue((self.claude / "SKILL.md").exists())

    def test_the_home_folder_can_be_another(self):
        home = self.base / "elsewhere"
        found = [{"id": "pi", "name": "pi", "path": "/usr/bin/pi"}]
        self.assertEqual(skills.install(found, str(home)), [f"installed {home / '.agents/skills/omaintain-forks'}"])
        row = {"harness": "pi", "path": str(home / ".agents/skills/omaintain-forks"), "state": "installed"}
        self.assertEqual(skills.status(found, str(home)), [row])
        self.assertEqual(skills.status(found), [{**row, "path": str(self.shared), "state": "absent"}])
        self.assertEqual(skills.remove(str(home)), [f"removed {home / '.agents/skills/omaintain-forks'}"])

    def test_the_sha_is_of_the_copys_names_and_bytes(self):
        self.login_shell("claude")
        self.install()
        total = hashlib.sha256()
        total.update(b"SKILL.md\0" + str(len(SKILL.encode())).encode() + b"\0" + SKILL.encode())
        self.assertEqual(self.record()["copies"][0]["sha256"], total.hexdigest())

    def test_install_and_remove_answer_the_panel_with_the_states(self):
        self.login_shell("claude")
        self.assertEqual(self.main("skills", "install", "--json"), 0, self.err)
        self.assertEqual(json.loads(self.out), [{"harness": "Claude Code", "path": str(self.claude), "state": "installed"}])
        self.assertEqual(self.main("skills", "remove", "--json"), 0, self.err)
        self.assertEqual(json.loads(self.out), [{"harness": "Claude Code", "path": str(self.claude), "state": "absent"}])


class Remote(test_runner.RunnerCase):
    """With another machine as the runner: the switch is its config's, the skill folders are this machine's."""

    def setUp(self):
        super().setUp()
        self.assertEqual(self.use("vps"), 0, self.err.getvalue())
        self.ssh_calls.clear()
        self.out, self.err = io.StringIO(), io.StringIO()

    def test_the_engine_copied_to_a_runner_carries_the_skill(self):
        copy = self.vps / ".local/share/omaintain/skills/omaintain-forks/SKILL.md"
        self.assertEqual(copy.read_text(), SKILL)

    def test_set_conventions_goes_to_the_runner(self):
        self.assertEqual(self.main("set-conventions", "on"), 0, self.err.getvalue())
        self.assertEqual(json.loads(self.out.getvalue()), {"conventions": True})
        held = json.loads((self.vps / ".config/omaintain/config.json").read_text())
        self.assertIs(held["conventions"], True)
        self.assertNotIn("conventions", config.load())  # this machine's config is untouched
        self.assertEqual(len(self.ssh_calls), 1)

    def test_the_skill_folders_are_this_machines(self):
        found = [{"id": "claude", "name": "Claude Code", "path": "/usr/bin/claude"}]
        with mock.patch.object(agents, "installed", lambda: found):
            self.assertEqual(self.main("skills", "install"), 0, self.err.getvalue())
            self.assertEqual(self.main("skills", "remove"), 0, self.err.getvalue())
        mine = self.desk / ".claude/skills/omaintain-forks"
        self.assertEqual(self.out.getvalue(), f"installed {mine}\nremoved {mine}\n")
        self.assertEqual(self.ssh_calls, [])
        self.assertFalse((self.vps / ".claude").exists())


if __name__ == "__main__":
    unittest.main()

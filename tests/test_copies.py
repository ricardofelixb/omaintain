"""After a run, this machine's copies of each switched-on fork reach its head: plugin copies through Omarchy's own
`omarchy plugin update`, clean clones on the default branch by fast-forward, every other copy left alone with why."""

# pyright: basic

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.dont_write_bytecode = True
from engine import config, copies, github
from support import listed as repo_entry
from test_settings import SettingsCase

URL = "https://github.com/me/app.git"
PARENT_URL = "https://github.com/up/app.git"
# Omarchy's own command as far as a copy is concerned: what it was asked, then its fetch and fast-forward of origin's
# HEAD; it exits $OMARCHY_EXIT afterwards, as when the shell can't be told to reload. With $OMARCHY_INVALID it rolls
# back as Omarchy does when the new version fails validation: `reset --hard ORIG_HEAD`, local changes and all.
OMARCHY = r"""#!/bin/sh
printf '%s\n' "$*" >> "$OMARCHY_CALLS"
[ "$OMARCHY_SKIP" = yes ] && { echo "omarchy-plugin-update: cannot fast-forward '$3'; you have local changes" >&2; exit 1; }
dir="$HOME/.config/omarchy/plugins/$3"
git -C "$dir" fetch -q origin HEAD && git -C "$dir" merge -q --ff-only FETCH_HEAD || exit 1
[ "$OMARCHY_INVALID" = yes ] && { git -C "$dir" reset -q --hard ORIG_HEAD; echo "omarchy-plugin-update: update of '$3' failed validation; rolled back" >&2; exit 1; }
exit "${OMARCHY_EXIT:-0}"
"""


class CopiesCase(SettingsCase):
    def setUp(self):
        super().setUp()
        self.home = self.base
        tools = self.base / "tools"
        tools.mkdir()
        (tools / "omarchy").write_text(OMARCHY)
        (tools / "omarchy").chmod(0o755)
        self.omarchy_calls = self.base / "omarchy-calls"
        env = {
            "PATH": f"{tools}{os.pathsep}{os.environ['PATH']}",
            "OMARCHY_CALLS": str(self.omarchy_calls),
            "SHELL": "/bin/sh",
        }
        patch = mock.patch.dict(os.environ, env)
        patch.start()
        self.addCleanup(patch.stop)
        self.head_reads = []
        fake = self.gh

        def gh(slug, *args, json_out=False):
            endpoint = next((a for a in args if a.startswith("repos/")), "")
            if args[:1] == ("api",) and "/branches/" in endpoint:
                self.head_reads.append(endpoint)
                return 0, self.tip(endpoint.split("/branches/")[1])
            return fake(slug, *args, json_out=json_out)

        patch = mock.patch.object(github, "gh", gh)
        patch.start()
        self.addCleanup(patch.stop)

    def clone(self, where, url=URL, origin=None):
        """A clone of the fork's bare repo at `where`, its origin `url`, which git reaches the bare repo by."""
        path = self.home / where
        path.parent.mkdir(parents=True, exist_ok=True)
        self.git("clone", "-q", str(origin or self.origin), str(path), cwd=self.base)
        self.git("remote", "set-url", "origin", url, cwd=path)
        self.git("config", f"url.{origin or self.origin}.insteadOf", url, cwd=path)
        return path

    def parent_copy(self, where, url=PARENT_URL, fork_url=URL):
        path = self.clone(where, url=url, origin=self.upstream)
        self.git("config", "--add", f"url.{self.origin}.insteadOf", fork_url, cwd=path)
        return path

    def origin_url(self, path):
        return self.git("config", "remote.origin.url", cwd=path)

    def plugin(self, name="me.app"):
        return self.clone(f".config/omarchy/plugins/{name}")

    def break_fetch(self, path):
        """The clone's fork no longer reachable: any fetch fails."""
        self.git("config", "--remove-section", f"url.{self.origin}", cwd=path)
        self.git("config", f"url.{self.base / 'gone.git'}.insteadOf", URL, cwd=path)

    def head(self, path):
        return self.git("rev-parse", "HEAD", cwd=path)

    def moved(self):
        """The fork's default branch moves on; returns its new head."""
        self.moves = getattr(self, "moves", 0) + 1
        return self.commit_to(self.origin, "new.txt", f"new {self.moves}")

    def update(self, *slugs):
        self.said.clear()
        return sync_step(self, list(slugs or ["me/app"]))

    def record(self, path):
        entry = json.loads((self.base / "state/omaintain/copies.json").read_text())["forks"]["me/app"]
        return next(c for c in entry["copies"] if c["path"] == str(path))

    def log(self):
        return (self.base / "state/omaintain/updates.log").read_text()


def sync_step(case, slugs):
    from engine import sync

    return sync.update_copies(slugs, case.said.append)


class Urls(unittest.TestCase):
    def test_the_github_url_forms_name_the_same_fork_whatever_their_case(self):
        for url in (
            "https://github.com/me/app", "https://github.com/me/app.git", "https://github.com/Me/App.git",
            "git@github.com:me/app.git", "git@github.com:ME/app", "ssh://git@github.com/me/app.git",
            "ssh://git@github.com/me/app",
        ):  # fmt: skip
            self.assertEqual(copies.slug_of(url), "me/app", url)

    def test_other_urls_name_no_fork(self):
        for url in (
            "https://gitlab.com/me/app.git", "https://github.com/me/app/tree/main", "https://github.com/me",
            "https://github.com.evil.org/me/app", "/home/me/app", "git@example.com:me/app.git", "",
        ):  # fmt: skip
            self.assertIsNone(copies.slug_of(url), url)
        self.assertNotEqual(copies.slug_of("https://github.com/me/app-two"), "me/app")


class LeftAlone(unittest.TestCase):
    def test_the_reasons_a_clone_is_left_alone_come_from_gits_answers(self):
        reason = copies.left_alone
        self.assertEqual(reason("main", "main", "origin", "origin", "", False), "")
        self.assertEqual(reason("main", "main", "", "origin", "", False), "")  # no upstream: the fork's remote
        self.assertEqual(reason("feature", "main", "origin", "origin", "", False), "on branch feature")
        self.assertEqual(reason("", "main", "", "origin", "", False), "not on a branch")
        self.assertEqual(reason("main", "main", "mine", "origin", "", False), "tracks mine")
        self.assertEqual(reason("main", "main", "origin", "origin", "rebase", True), "rebase in progress")
        self.assertEqual(reason("main", "main", "origin", "origin", "", True), "uncommitted changes")


class Clones(CopiesCase):
    def test_a_parent_clone_switches_only_if_it_tracks_the_default_branch_on_origin(self):
        parent_ssh, fork_ssh = "git@github.com:Up/App.git", "git@github.com:me/app.git"
        clean = self.parent_copy("Work/clean", parent_ssh, fork_ssh)
        untracked = self.parent_copy("Work/no-tracking")
        other = self.parent_copy("Work/other-branch")
        blocked = self.parent_copy("Work/blocked")
        self.git("branch", "--unset-upstream", cwd=untracked)
        self.git("config", "branch.main.merge", "refs/heads/other", cwd=other)
        (blocked / "new.txt").write_text("mine\n")
        before, head = self.head(clean), self.moved()
        self.assertEqual(self.update(), [])
        self.assertEqual((self.origin_url(clean), self.head(clean)), (fork_ssh, head))
        self.assertEqual(self.record(clean)["switchedFrom"], "up/app")
        for path in (untracked, other, blocked):
            with self.subTest(path=path):
                self.assertEqual((self.origin_url(path), self.head(path)), (PARENT_URL, before))
                record = self.record(path)
                self.assertEqual(record["state"], "left-alone")
                self.assertTrue(record["reason"])
                self.assertNotIn("switchedFrom", record)

    def test_a_clean_clone_on_the_default_branch_fast_forwards_to_the_forks_head(self):
        clone = self.clone("Work/app")
        head = self.moved()
        self.assertEqual(self.update(), [])
        self.assertEqual(self.head(clone), head)
        self.assertEqual(self.record(clone), {"path": str(clone), "kind": "clone", "state": "updated", "reason": "", "command": None})
        self.assertIn("me/app: updated ~/Work/app", self.said)

    def test_a_clone_with_work_in_progress_is_left_alone_with_why(self):
        cases = {
            "on branch feature": lambda path: self.git("switch", "-q", "-c", "feature", cwd=path),
            "tracks mine": lambda path: (
                self.git("remote", "add", "mine", "https://github.com/someone/else.git", cwd=path),
                self.git("config", "branch.main.remote", "mine", cwd=path),
            ),
            "uncommitted changes": lambda path: (path / "README").write_text("mine\n"),
            "merge in progress": self.start_merge,
            "has commits the fork lacks": lambda path: self.commit_here(path, "mine.txt"),
        }
        made = {}
        for reason, make in cases.items():
            path = self.clone(f"Work/{reason.replace(' ', '-')}")
            make(path)
            made[reason] = (path, self.head(path))
        self.moved()
        self.update()
        for reason, (path, before) in made.items():
            self.assertEqual(self.head(path), before, reason)
            self.assertEqual(self.record(path)["state"], "left-alone", reason)
            self.assertEqual(self.record(path)["reason"], reason)
            self.assertIn(f"me/app: left alone ~/Work/{reason.replace(' ', '-')}: {reason}", self.said)

    def test_an_untracked_file_in_the_way_leaves_it_alone_and_one_out_of_the_way_does_not(self):
        blocked, free = self.clone("Work/blocked"), self.clone("Work/free")
        before = self.head(blocked)
        (blocked / "new.txt").write_text("mine\n")
        (free / "notes.txt").write_text("mine\n")
        head = self.moved()
        self.update()
        self.assertEqual((self.head(blocked), self.record(blocked)["state"]), (before, "left-alone"))
        self.assertIn("untracked", self.record(blocked)["reason"])
        self.assertEqual((self.head(free), self.record(free)["state"]), (head, "updated"))
        self.assertEqual((free / "notes.txt").read_text(), "mine\n")

    def test_an_ignored_file_the_fork_now_tracks_leaves_it_alone_and_keeps_the_file(self):
        clone = self.clone("Work/app")
        before = self.head(clone)
        (clone / ".git/info/exclude").write_text("new.txt\n")
        (clone / "new.txt").write_text("secret\n")
        self.moved()  # adds a tracked new.txt, which a default fast-forward would write over the ignored one
        self.update()
        self.assertEqual((clone / "new.txt").read_text(), "secret\n")
        self.assertEqual((self.head(clone), self.record(clone)["state"]), (before, "left-alone"))
        self.assertIn("untracked", self.record(clone)["reason"])

    def test_a_clone_goes_to_the_head_read_even_when_the_branch_moved_on_since(self):
        clone, gone = self.clone("Work/app"), self.clone("Work/gone")
        read = self.moved()
        self.moved()  # pushed after the head was read, before the fetch
        self.git("branch", "elsewhere", "main", cwd=self.origin)
        elsewhere = self.commit_to(self.origin, "x.txt", "x\n", branch="elsewhere")
        before = self.head(gone)

        def task(head):
            return {"kind": "fork", "slug": "me/app", "branch": "main", "head": head, "command": ""}

        found = copies.find([str(self.home / "Work")], ["me/app"])
        done = copies.run({"version": 1, "folders": [], "tasks": [task(read)]}, found=[c for c in found if c["path"] == str(clone)])
        self.assertEqual((self.head(clone), done["forks"]["me/app"]["copies"][0]["state"]), (read, "updated"))
        # a head the branch no longer leads to (a force push since): nothing to fast-forward to
        done = copies.run({"version": 1, "folders": [], "tasks": [task(elsewhere)]}, found=[c for c in found if c["path"] == str(gone)])
        self.assertEqual(self.head(gone), before)
        self.assertEqual(done["forks"]["me/app"]["copies"][0]["state"], "left-alone")
        self.assertEqual(done["forks"]["me/app"]["copies"][0]["reason"], "main moved since its head was read")

    def test_a_copy_at_the_head_fetches_nothing(self):
        clone = self.clone("Work/app")
        self.break_fetch(clone)
        self.assertEqual(self.update(), [])
        self.assertEqual(self.record(clone)["state"], "current")
        self.assertFalse([line for line in self.said if "~/Work/app" in line])  # nothing changed, nothing said

    def test_a_failed_fetch_is_a_warning_and_leaves_the_copy_for_the_next_run(self):
        clone = self.clone("Work/app")
        before = self.head(clone)
        self.break_fetch(clone)
        self.moved()
        warnings = self.update()
        self.assertEqual(self.head(clone), before)
        self.assertEqual((self.record(clone)["state"], self.record(clone)["reason"]), ("failed", "fetch failed"))
        self.assertEqual(warnings, ["me/app: failed ~/Work/app: fetch failed"])
        self.assertIn("WARN me/app: failed ~/Work/app: fetch failed", self.said)

    def start_merge(self, path):
        self.git("switch", "-q", "-c", "side", cwd=path)
        self.commit_here(path, "side.txt")
        self.git("switch", "-q", "main", cwd=path)
        self.git("merge", "-q", "--no-ff", "--no-commit", "side", cwd=path)

    def commit_here(self, path, name):
        (path / name).write_text("mine\n")
        self.git("add", name, cwd=path)
        self.git("commit", "-q", "-m", f"add {name}", cwd=path)


class Search(CopiesCase):
    def found(self):
        self.assertEqual(self.main("copies", "--json"), 0, self.err.getvalue())
        return {(c["fork"], c["path"], c["kind"]) for c in json.loads(self.out.getvalue())}

    def test_clones_are_found_by_remote_in_the_usual_folders_and_nowhere_else(self):
        found = [
            self.clone("Work/app"), self.clone("Projects/forks/app"), self.clone("Projects/a/b/app"),
            self.clone("app"), self.clone("code/app", url="git@github.com:Me/App"),
        ]  # fmt: skip
        hidden = [
            self.clone("Work/.hidden/app"), self.clone("Work/node_modules/app"), self.clone("Projects/a/b/c/app"),
            self.clone("deep/down/app"), self.clone("Mail/app"),
        ]  # fmt: skip
        self.git("worktree", "add", "-q", str(self.home / "Work/tree"), "-b", "tree", cwd=found[0])
        os.symlink(self.base / "Mail/app", self.home / "Work/link")
        self.clone("Work/other", url="https://github.com/me/other.git")
        self.assertEqual(self.found(), {("me/app", str(path), "clone") for path in found})
        self.assertTrue(hidden)

    def test_a_clone_with_remotes_for_two_switched_on_forks_is_a_copy_of_each(self):
        two = self.base / "two.git"
        self.git("clone", "-q", "--bare", str(self.origin), str(two), cwd=self.base)
        clone = self.clone("Work/app", url="https://github.com/me/one.git")
        self.git("remote", "add", "two", "https://github.com/me/two.git", cwd=clone)
        self.git("config", f"url.{two}.insteadOf", "https://github.com/me/two.git", cwd=clone)
        self.git("config", "branch.main.remote", "two", cwd=clone)
        head = self.commit_to(two, "two.txt", "two\n")
        found = copies.find([str(self.home / "Work")], ["me/one", "me/two"])
        self.assertEqual(sorted((c["fork"], c["remotes"]) for c in found), [("me/one", ["origin"]), ("me/two", ["two"])])
        tasks = [{"kind": "fork", "slug": slug, "branch": "main", "head": tip, "command": ""}
                 for slug, tip in (("me/one", self.tip("main")), ("me/two", head))]  # fmt: skip
        done = copies.run({"version": 1, "folders": [str(self.home / "Work")], "tasks": tasks})["forks"]
        self.assertEqual([c["state"] for c in done["me/two"]["copies"]], ["updated"])
        self.assertEqual(self.head(clone), head)
        # both forks move to the same commit: the second sees the folder the first already brought there
        later = self.commit_to(two, "later.txt", "later\n")
        self.git("push", "-q", str(self.origin), f"{later}:refs/heads/main", cwd=two)
        tasks = [dict(task, head=later) for task in reversed(tasks)]
        found = copies.find([str(self.home / "Work")], ["me/one", "me/two"])
        done = copies.run({"version": 1, "folders": [], "tasks": tasks}, found=found)["forks"]
        self.assertEqual([c["state"] for c in done["me/two"]["copies"]], ["updated"])
        self.assertEqual([c["state"] for c in done["me/one"]["copies"]], ["current"])

    def test_a_clone_inside_a_clone_is_not_looked_for(self):
        outer = self.clone("Work/app")
        self.clone("Work/app/vendor/app")
        self.assertEqual(self.found(), {("me/app", str(outer), "clone")})

    def test_the_folders_can_be_replaced_and_restored(self):
        elsewhere = self.clone("srv/code/app")
        self.clone("Work/app")
        self.assertEqual(self.main("updates", "folders", "~/srv/code"), 0, self.err.getvalue())
        self.assertEqual(config.load()["updates"]["folders"], ["~/srv/code"])
        self.assertEqual(self.found(), {("me/app", str(elsewhere), "clone")})
        self.assertEqual(self.main("updates", "folders", "default"), 0)
        self.assertNotIn("folders", config.load().get("updates", {}))
        self.assertEqual(self.found(), {("me/app", str(self.home / "Work/app"), "clone")})

    def test_a_folder_is_a_home_relative_or_absolute_path(self):
        for path in ("srv/code", "", "~/a\nb"):
            self.assertEqual(self.main("updates", "folders", path), 2, path)
        self.assertEqual(self.main("updates", "folders", "/srv/code", "~/missing"), 0)
        self.assertEqual(self.found(), set())

    def test_a_plugin_copy_is_found_by_origin_and_counted_once_when_it_links_to_a_clone(self):
        plugin = self.plugin()
        clone = self.clone("Projects/forks/linked")
        os.symlink(clone, self.home / ".config/omarchy/plugins/me.linked")
        self.clone(".config/omarchy/plugins/me.other", url="https://github.com/me/other.git")
        expected = {("me/app", str(plugin), "plugin"), ("me/app", str(self.home / ".config/omarchy/plugins/me.linked"), "plugin")}
        self.assertEqual(self.found(), expected)

    def test_only_switched_on_forks_are_listed_or_updated(self):
        self.listing.append(repo_entry("me/other", "up/other"))
        other = self.clone("Work/other", url="https://github.com/me/other.git")
        before = self.head(other)
        self.moved()
        self.assertEqual(self.found(), set())
        self.assertEqual(self.main("updates", "now"), 0, self.out.getvalue())
        self.assertEqual(self.head(other), before)
        self.assertEqual(self.head_reads, ["repos/me/app/branches/main"])  # read for the other machines all the same

    def test_copies_lists_without_changing_anything(self):
        clone = self.clone("Work/app")
        before = self.head(clone)
        self.moved()
        self.found()
        self.assertEqual(self.head(clone), before)
        self.assertEqual(json.loads(self.out.getvalue())[0]["at"], before)
        self.assertEqual(self.head_reads, [])


class Plugins(CopiesCase):
    def omarchy_called(self):
        return self.omarchy_calls.read_text().splitlines() if self.omarchy_calls.exists() else []

    def test_a_parent_plugin_is_found_switched_and_updated_through_omarchy(self):
        plugin = self.parent_copy(".config/omarchy/plugins/me.app")
        head = self.moved()
        self.assertEqual(self.main("copies", "--json"), 0, self.err.getvalue())
        self.assertEqual([(c["fork"], c["path"], c["kind"]) for c in json.loads(self.out.getvalue())],
                         [("me/app", str(plugin), "plugin")])
        self.assertEqual(self.origin_url(plugin), PARENT_URL)
        self.assertEqual(self.main("updates", "now", "--fork", "me/app"), 0, self.out.getvalue())
        self.assertIn("switched from up/app", self.out.getvalue())
        self.assertEqual((self.origin_url(plugin), self.head(plugin)), (URL, head))
        self.assertEqual(self.omarchy_called(), ["plugin update me.app --yes"])
        copy = self.status_fork()["copies"]["copies"][0]
        self.assertEqual((copy["state"], copy["switchedFrom"]), ("updated", "up/app"))

    def test_parent_plugins_that_cannot_update_keep_their_origin(self):
        diverged = self.parent_copy(".config/omarchy/plugins/me.diverged")
        dirty = self.parent_copy(".config/omarchy/plugins/me.dirty")
        invalid = self.parent_copy(".config/omarchy/plugins/me.invalid")
        self.commit_to(self.upstream, "upstream-only.txt", "upstream\n")
        self.git("pull", "-q", cwd=diverged)
        (dirty / "README").write_text("mine\n")
        before = {path: self.head(path) for path in (diverged, dirty, invalid)}
        self.moved()
        with mock.patch.dict(os.environ, {"OMARCHY_INVALID": "yes"}):
            self.assertEqual(self.update(), [])
        self.assertEqual(self.omarchy_called(), ["plugin update me.invalid --yes"])
        for path, reason in ((diverged, "has commits the fork lacks"), (dirty, "uncommitted changes"),
                             (invalid, "failed validation; rolled back")):
            with self.subTest(path=path):
                self.assertEqual((self.origin_url(path), self.head(path)), (PARENT_URL, before[path]))
                record = self.record(path)
                self.assertEqual(record["state"], "left-alone")
                self.assertIn(reason, record["reason"])
                self.assertNotIn("switchedFrom", record)

    def test_a_parent_plugin_already_at_the_forks_head_still_switches(self):
        plugin = self.parent_copy(".config/omarchy/plugins/me.app")
        before = self.head(plugin)
        self.assertEqual(self.update(), [])
        self.assertEqual((self.origin_url(plugin), self.head(plugin)), (URL, before))
        self.assertEqual(self.record(plugin)["switchedFrom"], "up/app")

    def test_a_plugin_copy_updates_through_omarchy_and_counts_by_its_head(self):
        plugin = self.plugin()
        head = self.moved()
        with mock.patch.dict(os.environ, {"OMARCHY_EXIT": "1"}):  # the shell's reload failed: the copy still moved
            self.assertEqual(self.update(), [])
        self.assertEqual(self.omarchy_called(), ["plugin update me.app --yes"])
        self.assertEqual(self.head(plugin), head)
        self.assertEqual(self.record(plugin)["state"], "updated")
        self.assertIn("me/app: updated ~/.config/omarchy/plugins/me.app", self.said)

    def test_a_plugin_omarchy_does_not_move_is_left_alone_with_its_last_error(self):
        plugin = self.plugin()
        before = self.head(plugin)
        self.moved()
        with mock.patch.dict(os.environ, {"OMARCHY_SKIP": "yes"}):
            self.update()
        self.assertEqual(self.head(plugin), before)
        record = self.record(plugin)
        self.assertEqual(record["state"], "left-alone")
        self.assertEqual(record["reason"], "omarchy-plugin-update: cannot fast-forward 'me.app'; you have local changes")

    def test_a_plugin_with_local_changes_is_left_alone_so_omarchys_rollback_cannot_wipe_them(self):
        plugin = self.plugin()
        before = self.head(plugin)
        (plugin / "README").write_text("mine\n")
        self.moved()  # touches another file, so Omarchy's fast-forward would go through
        with mock.patch.dict(os.environ, {"OMARCHY_INVALID": "yes"}):
            self.update()
        self.assertEqual(self.omarchy_called(), [])
        self.assertEqual((plugin / "README").read_text(), "mine\n")
        self.assertEqual(self.head(plugin), before)
        self.assertEqual((self.record(plugin)["state"], self.record(plugin)["reason"]), ("left-alone", "uncommitted changes"))

    def test_a_plugin_with_an_ignored_file_the_fork_now_tracks_is_left_alone_before_omarchy_runs(self):
        plugin = self.plugin()
        before = self.head(plugin)
        (plugin / ".git/info/exclude").write_text("new.txt\n")
        (plugin / "new.txt").write_text("secret\n")
        self.moved()  # Omarchy's fast-forward would write over it, and its rollback would then delete it
        with mock.patch.dict(os.environ, {"OMARCHY_INVALID": "yes"}):
            self.update()
        self.assertEqual(self.omarchy_called(), [])
        self.assertEqual((plugin / "new.txt").read_text(), "secret\n")
        self.assertEqual(self.head(plugin), before)
        self.assertEqual(self.record(plugin)["state"], "left-alone")
        self.assertIn("new.txt", self.record(plugin)["reason"])

    def test_an_ignored_file_whose_name_is_not_utf8_is_seen_in_the_way(self):
        name = os.fsdecode(b"secret\xff")
        plugin = self.plugin()
        (plugin / ".git/info/exclude").write_bytes(b"secret*\n")
        (plugin / name).write_text("mine\n")
        self.commit_to(self.origin, name, "theirs\n")
        with mock.patch.dict(os.environ, {"OMARCHY_INVALID": "yes"}):
            self.update()
        self.assertEqual(self.omarchy_called(), [])
        self.assertEqual((plugin / name).read_text(), "mine\n")
        self.assertEqual(self.record(plugin)["state"], "left-alone")

    def test_a_plugin_whose_origin_head_is_not_the_forks_head_is_left_alone(self):
        """Omarchy merges origin's HEAD: when that is not the head checked, the check proves nothing."""
        plugin = self.plugin()
        (plugin / ".git/info/exclude").write_text("other.txt\n")
        (plugin / "other.txt").write_text("secret\n")
        self.git("branch", "other", "main", cwd=self.origin)
        self.commit_to(self.origin, "other.txt", "theirs\n", branch="other")
        self.git("symbolic-ref", "HEAD", "refs/heads/other", cwd=self.origin)
        self.moved()
        with mock.patch.dict(os.environ, {"OMARCHY_INVALID": "yes"}):
            self.update()
        self.assertEqual(self.omarchy_called(), [])
        self.assertEqual((plugin / "other.txt").read_text(), "secret\n")
        self.assertEqual(self.record(plugin)["state"], "left-alone")

    def test_a_plugin_at_the_head_is_not_asked_to_update(self):
        self.plugin()
        self.update()
        self.assertEqual(self.omarchy_called(), [])

    def test_a_plugin_whose_name_omarchy_would_refuse_is_left_alone(self):
        plugin = self.plugin("-bad")
        self.moved()
        self.update()
        self.assertEqual(self.omarchy_called(), [])
        self.assertEqual(self.record(plugin)["state"], "left-alone")

    def test_one_laptop_no_setup_two_copies_updated(self):
        plugin, clone = self.plugin(), self.clone("Work/app")
        head = self.moved()
        self.assertEqual(self.main("updates", "now", "--fork", "me/app"), 0, self.out.getvalue())
        self.assertEqual((self.head(plugin), self.head(clone)), (head, head))
        self.main("status", "--json")
        fork = next(f for f in json.loads(self.out.getvalue())["forks"] if f["slug"] == "me/app")
        self.assertEqual([c["state"] for c in fork["copies"]["copies"]], ["updated", "updated"])
        self.assertEqual(fork["copies"]["head"], head)
        self.assertEqual(fork["needsYou"], [])


class PiPackages(CopiesCase):
    source = "git:github.com/me/app"

    def setUp(self):
        super().setUp()
        self.settings = self.home / ".pi/agent/settings.json"
        self.settings.parent.mkdir(parents=True)
        self.pi_calls = self.home / "pi-calls"
        self.pi = self.base / "tools/pi"
        self.pi.write_text(r'''#!/bin/sh
printf '%s\n' "$*" >> "$PI_CALLS"
[ "$1" = update ] || exit 2
agent="${PI_CODING_AGENT_DIR:-$HOME/.pi/agent}"
grep -qF "\"$2\"" "$agent/settings.json" || exit 3
repo="${2#git:github.com/}"
dir="$agent/git/github.com/$repo"
if [ ! -d "$dir" ]; then
    git clone -q "$PI_FORK_ORIGIN" "$dir" || exit 1
    url="https://github.com/$repo.git"
    git -C "$dir" remote set-url origin "$url"
    git -C "$dir" config "url.$PI_FORK_ORIGIN.insteadOf" "$url"
else
    git -C "$dir" fetch -q origin HEAD && git -C "$dir" reset -q --hard FETCH_HEAD || exit 1
fi
exit "${PI_EXIT:-0}"
''')
        self.pi.chmod(0o755)
        patch = mock.patch.dict(os.environ, {"PI_CALLS": str(self.pi_calls), "PI_CODING_AGENT_DIR": "",
                                            "PI_FORK_ORIGIN": str(self.origin)})
        patch.start()
        self.addCleanup(patch.stop)

    def write_settings(self, *packages, **other):
        self.settings.write_text(json.dumps({"packages": packages, **other}, indent=2) + "\n")

    def pi_called(self):
        return self.pi_calls.read_text().splitlines() if self.pi_calls.exists() else []

    def package(self, slug="me/app", origin=None):
        return self.clone(f".pi/agent/git/github.com/{slug}", f"https://github.com/{slug}.git", origin)

    def test_a_pi_package_updates_through_pi_and_counts_by_its_head(self):
        self.write_settings(self.source)
        checkout = self.package()
        head = self.moved()
        with mock.patch.dict(os.environ, {"PI_EXIT": "1"}):
            self.assertEqual(self.update(), [])
        self.assertEqual(self.pi_called(), [f"update {self.source}"])
        self.assertEqual(self.head(checkout), head)
        self.assertEqual((self.record(checkout)["kind"], self.record(checkout)["state"]), ("pi package", "updated"))
        self.update()
        self.assertEqual(self.record(checkout)["state"], "current")
        self.assertEqual(self.pi_called(), [f"update {self.source}"])

    def test_pi_updates_a_detached_checkout_with_a_modified_lockfile(self):
        self.write_settings(self.source)
        self.commit_to(self.origin, "package-lock.json", '{"lockfileVersion": 2}\n')
        checkout = self.package()
        self.git("checkout", "--detach", "HEAD", cwd=checkout)
        (checkout / "package-lock.json").write_text('{"lockfileVersion": 3}\n')
        head = self.moved()

        self.assertEqual(self.update(), [])
        self.assertEqual(self.record(checkout)["state"], "updated")
        self.assertEqual(self.pi_called(), [f"update {self.source}"])
        self.assertEqual(self.head(checkout), head)

    def test_a_parent_pi_package_switches_to_the_fork_and_keeps_settings(self):
        old = {"source": "git:github.com/up/app", "extensions": ["+use.ts"], "skills": [], "future": {"keep": True}}
        unrelated = {"source": "npm:other", "themes": []}
        self.write_settings(unrelated, old, "./local", theme="dark")
        parent = self.package("up/app", self.upstream)
        before = self.head(parent)
        head = self.moved()
        self.assertEqual(self.update(), [])
        self.assertEqual(json.loads(self.settings.read_text()),
                         {"packages": [unrelated, dict(old, source=self.source), "./local"], "theme": "dark"})
        self.assertEqual(self.pi_called(), [f"update {self.source}"])
        checkout = parent.parent.parent / "me/app"
        self.assertEqual(self.head(checkout), head)
        self.assertEqual(self.head(parent), before)
        self.assertEqual(self.record(checkout), {"path": str(checkout), "state": "updated", "kind": "pi package",
                                                "reason": "", "command": None, "switchedFrom": "up/app"})

    def test_a_streamed_job_switches_a_pi_package_declared_as_a_string(self):
        from engine import sync

        head = self.moved()
        self.assertEqual(self.update(), [])  # export is populated before the package exists on the other machine
        self.write_settings("git:github.com/up/app")

        def ssh(target, command, script, timeout):
            self.assertEqual(target, "vps")
            done = subprocess.run(["sh", "-c", command], input=script, capture_output=True, timeout=10, check=False)
            return done.returncode, done.stdout.decode()

        with mock.patch.object(sync.runner, "ssh", side_effect=ssh):
            sync.push_to("vps", sync.job(), self.said.append, self.fail)
        self.assertEqual(json.loads(self.settings.read_text())["packages"], [self.source])
        result = sync.load_copies()["machines"]["vps"]["forks"]["me/app"]
        row, = result["copies"]
        self.assertEqual((row["kind"], row["state"], row["switchedFrom"]), ("pi package", "updated", "up/app"))
        self.assertEqual(self.head(Path(row["path"])), head)

    def test_a_failed_pi_install_restores_the_parent_settings(self):
        self.write_settings("git:github.com/up/app", theme="dark")
        self.settings.chmod(0o600)
        before = self.settings.read_bytes()
        parent = self.package("up/app", self.upstream)
        with mock.patch.dict(os.environ, {"PI_FORK_ORIGIN": str(self.home / "missing.git")}):
            self.assertEqual(len(self.update()), 1)
        self.assertEqual(self.record(parent)["state"], "failed")
        self.assertEqual(self.pi_called(), [f"update {self.source}"])
        self.assertEqual(self.settings.read_bytes(), before)
        self.assertEqual(self.settings.stat().st_mode & 0o777, 0o600)
        self.assertFalse(self.settings.with_suffix(".json.lock").exists())

    def test_a_pinned_pi_package_stays_put_even_when_the_same_repo_is_also_unpinned(self):
        pinned = f"{self.source}@release/v1"
        self.write_settings(self.source, {"source": pinned, "extensions": []})
        before = self.settings.read_bytes()
        checkout = self.package()
        at = self.head(checkout)
        self.assertEqual(self.update(), [])  # a pin is reported even if the checkout already matches the fork
        self.assertEqual(self.record(checkout)["reason"], "pinned to release/v1")
        self.moved()
        self.assertEqual(self.update(), [])
        self.assertEqual(self.pi_called(), [])
        self.assertEqual(self.head(checkout), at)
        self.assertEqual(self.settings.read_bytes(), before)
        self.assertEqual(self.record(checkout)["state"], "left-alone")

    def test_pi_packages_are_not_discovered_without_pi_on_path(self):
        self.write_settings(self.source)
        self.package()
        with mock.patch.dict(os.environ, {"PATH": str(self.pi.parent / "missing")}):
            self.assertEqual(copies.find([], ["me/app"]), [])
        self.assertEqual(self.pi_called(), [])


class Command(CopiesCase):
    def test_the_update_command_runs_in_each_updated_copy_and_its_output_is_logged(self):
        self.assertEqual(self.main("set", "me/app", "update-command", "pwd; echo built"), 0, self.err.getvalue())
        self.assertEqual(json.loads(self.out.getvalue())["updateCommand"], "pwd; echo built")
        clone, current = self.clone("Work/app"), self.clone("Work/later")
        self.moved()
        self.git("pull", "-q", cwd=current)  # already at the head when the step comes: nothing to rebuild
        self.update()
        self.assertEqual(self.record(clone)["command"], "ok")
        self.assertIsNone(self.record(current)["command"])
        log = self.log()
        self.assertIn(f"{clone}\nbuilt", log)
        self.assertNotIn(str(current), log)
        self.update()  # nothing moved: the command doesn't run again
        self.assertEqual(self.log(), log)

    def test_a_failing_or_slow_update_command_is_recorded_on_the_copy_and_does_not_need_the_user(self):
        self.main("set", "me/app", "update-command", "exit 3")
        clone = self.clone("Work/app")
        self.moved()
        self.assertEqual(self.update(), ["me/app: ~/Work/app: update command failed (exit 3)"])
        self.assertEqual((self.record(clone)["state"], self.record(clone)["command"]), ("updated", "update command failed (exit 3)"))
        self.main("set", "me/app", "update-command", "sleep 5")
        self.moved()
        with mock.patch.object(copies, "COMMAND_TIMEOUT", 0.5):
            self.update()
        self.assertEqual(self.record(clone)["command"], "update command timed out")
        self.main("status", "--json")
        fork = next(f for f in json.loads(self.out.getvalue())["forks"] if f["slug"] == "me/app")
        self.assertEqual(fork["needsYou"], [])

    def test_the_update_command_is_one_line_and_none_removes_it(self):
        self.assertEqual(self.main("set", "me/app", "update-command", "make\ninstall"), 2)
        self.main("set", "me/app", "update-command", "make install")
        self.assertEqual(config.load()["forks"]["me/app"]["updateCommand"], "make install")
        self.assertEqual(self.main("set", "me/app", "update-command", "none"), 0)
        self.assertNotIn("updateCommand", config.load()["forks"]["me/app"])
        self.assertEqual(self.main("set", "me/other", "update-command", "make"), 2)


class Switch(CopiesCase):
    def test_turned_off_no_copy_is_touched(self):
        clone = self.clone("Work/app")
        before = self.head(clone)
        self.assertEqual(self.main("updates", "off"), 0)
        self.assertEqual(json.loads(self.out.getvalue())["enabled"], False)
        self.moved()
        self.assertEqual(self.run_forks(), [])
        self.assertEqual((self.head(clone), self.head_reads), (before, []))
        self.main("updates", "on")
        self.assertNotIn("enabled", config.load()["updates"])

    def test_a_run_updates_the_copies_after_tending_the_forks(self):
        clone = self.clone("Work/app")
        head = self.moved()
        self.assertEqual(self.run_forks(), [])
        self.assertEqual(self.head(clone), head)
        self.assertEqual(self.said[-1], "me/app: updated ~/Work/app")

    def test_a_dry_run_touches_no_copy(self):
        clone = self.clone("Work/app")
        before = self.head(clone)
        self.moved()
        self.run_forks(dry=True)
        self.assertEqual(self.head(clone), before)


if __name__ == "__main__":
    unittest.main()

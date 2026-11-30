"""The weekly upstream sync of each switched-on fork, carried over from the orchestrator's maintenance/forks.py.

A fork is tended in a throwaway clone with `origin` the fork and `upstream` its parent. When upstream's default
branch has commits the fork's lacks and the last sync PR was merged SYNC_EVERY or more UTC dates ago (GitHub says
when, so every machine agrees; a fork that never synced is due), upstream is merged onto `sync/upstream` with a merge
commit, never a rebase or a force push, and one PR titled TITLE is opened. An open sync PR is left as it is. Every
step is safe to repeat, and safe to race another machine on: GitHub is the lock."""

from __future__ import annotations

import datetime
import json
import os
import re
import shutil
import tempfile
import time
from typing import Callable, Dict, List, NamedTuple, Tuple

from engine import config, github

BRANCH = "sync/upstream"
TITLE = "chore(sync): merge upstream"  # the type(scope): summary form a fork's title check asks for
SYNC_EVERY = 7  # UTC dates between upstream syncs: a run earlier in the day than the last merge still waits
SLUG = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
STALE = 24 * 3600  # seconds after which a clone left by a killed run is removed
NOBODY = {
    "GIT_AUTHOR_NAME": "omarchy-fork-maintenance",
    "GIT_AUTHOR_EMAIL": "omarchy-fork-maintenance@users.noreply.github.com",
    "GIT_COMMITTER_NAME": "omarchy-fork-maintenance",
    "GIT_COMMITTER_EMAIL": "omarchy-fork-maintenance@users.noreply.github.com",
}  # for a machine whose git has no identity: the merge commit needs one


class Fork(NamedTuple):
    slug: str  # owner/repo of origin
    parent: str  # owner/repo of upstream


class Failed(Exception):
    """A step that went wrong; the message is the warning."""


def now() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


def days_since(when: datetime.datetime) -> int:
    """Whole UTC dates from when to today."""
    return (now().date() - when.astimezone(datetime.timezone.utc).date()).days


class Job:
    """One fork, tended in a throwaway repo."""

    def __init__(
        self, fork: Fork, work: str, dry: bool, say: Callable[[str], object], warn: Callable[[str], None]
    ) -> None:
        self.fork, self.work, self.dry, self.say, self.warn_line = fork, work, dry, say, warn
        self.base = ""  # the fork's default branch
        self.theirs = ""  # upstream's
        self.identity: Dict[str, str] = {}

    def log(self, line: str) -> None:
        self.say(f"{self.fork.slug}: {line}")

    def warn(self, line: str) -> None:
        self.warn_line(f"{self.fork.slug}: {line}")

    def git(self, *args: str) -> Tuple[int, str]:
        return github.run("git", *github.GIT_AUTH, "-C", self.work, *args, env=self.identity)

    def must(self, *args: str) -> str:
        code, out = self.git(*args)
        if code:
            raise Failed(f"git {args[0]} failed (exit {code}): {github.last(out)}")
        return out

    def rev(self, ref: str) -> str:
        """The commit a ref names, '' when there is none."""
        code, out = self.git("rev-parse", "-q", "--verify", f"{ref}^{{commit}}")
        return out if code == 0 else ""

    def is_ancestor(self, ancestor: str, descendant: str) -> bool:
        return self.git("merge-base", "--is-ancestor", ancestor, descendant)[0] == 0

    def tend(self) -> None:
        try:
            self.sync()
        except Failed as error:
            self.warn(str(error))

    def default_of(self, remote: str) -> str:
        code, out = self.git("ls-remote", "--symref", remote, "HEAD")
        match = re.match(r"ref: refs/heads/(\S+)\tHEAD", out)
        if not match:
            raise Failed(f"can't read the default branch of {remote} (exit {code}): {github.last(out)}")
        return match.group(1)

    def prepare(self) -> None:
        """An empty repo that has both remotes before any network call, then both default branches."""
        self.must("init", "-q")
        self.must("remote", "add", "origin", github.remote_url(self.fork.slug))
        self.must("remote", "add", "upstream", github.remote_url(self.fork.parent))
        if any(self.git("var", name)[0] for name in ("GIT_AUTHOR_IDENT", "GIT_COMMITTER_IDENT")):
            self.identity = NOBODY
        self.base, self.theirs = self.default_of("origin"), self.default_of("upstream")
        self.must("fetch", "-q", "--no-tags", "origin")
        self.must("fetch", "-q", "--no-tags", "upstream", f"+refs/heads/{self.theirs}:refs/remotes/upstream/{self.theirs}")

    def sync(self) -> None:
        if self.prs():
            return self.log("nothing to sync")  # an open PR is left as it is
        self.prepare()
        base, theirs, mine = f"origin/{self.base}", f"upstream/{self.theirs}", f"origin/{BRANCH}"
        news = int(self.must("rev-list", "--count", f"{base}..{theirs}"))
        tip = self.rev(mine)
        live = bool(tip) and not self.is_ancestor(mine, base)  # a branch already merged into base starts over
        if not news or not self.due():  # a branch left by a closed PR waits for the week too
            return self.log("nothing to sync")
        self.must("checkout", "-q", "-B", BRANCH, mine if live else base)
        for other in (base, theirs):  # the fork's own commits since the branch was cut first, then upstream's
            if not self.is_ancestor(other, "HEAD") and not self.merge_in(other):
                return
        if self.rev("HEAD") != tip:
            if self.prs():  # another machine opened its PR since the first look: its branch stays as it is
                return self.log("nothing to sync")
            self.push_branch()
        self.open_pr(news)

    def merge_in(self, other: str) -> bool:
        """Merge a ref in with a merge commit. False, after a warning naming the files and an abort, on a conflict."""
        code, out = self.git("merge", "--no-ff", "-m", f"Merge {other}", other)
        if code == 0:
            return True
        files = self.git("diff", "--name-only", "--diff-filter=U")[1].splitlines()
        self.git("merge", "--abort")
        if not files:
            raise Failed(f"git merge failed (exit {code}): {github.last(out)}")
        shown = ", ".join(files[:5]) + (f" and {len(files) - 5} more" if len(files) > 5 else "")
        self.warn(f"upstream conflicts with the fork in {shown}")
        return False

    def due(self) -> bool:
        """Whether a sync is due: the fork's last one, the merge of its latest sync PR as GitHub has it, is
        SYNC_EVERY days old, or there was none."""
        code, out = github.gh(self.fork.slug, "pr", "list", "--state", "merged", "--head", BRANCH, "--json", "mergedAt", json_out=True)
        try:
            merged = [datetime.datetime.fromisoformat(pr["mergedAt"].replace("Z", "+00:00")) for pr in json.loads(out)]
        except (ValueError, KeyError, TypeError, AttributeError):
            raise Failed(f"gh pr list failed (exit {code}): {github.last(out)}") from None
        return not merged or days_since(max(merged)) >= SYNC_EVERY

    def push_branch(self) -> None:
        """Push the branch, never forced. When another machine pushed its own first, its branch is as good as long
        as it has upstream's tip."""
        if self.dry:
            return self.log(f"would push {BRANCH}")
        code, out = self.git("push", "-q", "origin", f"{BRANCH}:refs/heads/{BRANCH}")
        if code == 0:
            return self.log(f"pushed {BRANCH}")
        self.git("fetch", "-q", "origin", f"+refs/heads/{BRANCH}:refs/remotes/origin/{BRANCH}")
        if not self.is_ancestor(f"upstream/{self.theirs}", f"origin/{BRANCH}"):
            raise Failed(f"push of {BRANCH} failed (exit {code}): {github.last(out)}")
        self.log(f"{BRANCH} was pushed by another machine")

    def prs(self) -> List[int]:
        """The numbers of the open sync PRs."""
        code, out = github.gh(self.fork.slug, "pr", "list", "--state", "open", "--head", BRANCH, "--json", "number,title", json_out=True)
        try:
            return [int(pr["number"]) for pr in json.loads(out)]
        except (ValueError, KeyError, TypeError):
            raise Failed(f"gh pr list failed (exit {code}): {github.last(out)}") from None

    def open_pr(self, news: int) -> None:
        if self.prs():
            return  # another machine opened it first
        if self.dry:
            return self.log(f'would open PR "{TITLE}" into {self.base}')
        body = f"Merges the {news} new commits of upstream's {self.theirs} into {self.base}."
        args = ["--head", BRANCH, "--base", self.base, "--title", TITLE, "--body", body]
        code, out = github.gh(self.fork.slug, "pr", "create", *args)
        if code == 0:
            urls = [line for line in out.splitlines() if line.startswith("https://")]
            self.log(f"opened PR {urls[0] if urls else ''}".rstrip())
        elif not self.prs():  # else another machine opened it first
            raise Failed(f"gh pr create failed (exit {code}): {github.last(out)}")


def clear_stale(root: str) -> None:
    """Clones a killed run left behind. Younger ones may be a run still going."""
    for name in os.listdir(root):
        path = os.path.join(root, name)
        try:
            if name.startswith("fork-") and time.time() - os.path.getmtime(path) > STALE:
                shutil.rmtree(path, ignore_errors=True)
        except FileNotFoundError:
            continue  # a run going at the same time removed it first


def run_forks(slugs: List[str], dry: bool, say: Callable[[str], object]) -> List[str]:
    """Tend each fork once; return a warning for each one that failed. The run never raises."""
    warnings: List[str] = []

    def warn(line: str) -> None:  # said at once: a run killed later still leaves it on record
        line = github.redact(line)
        say(f"WARN {line}")
        warnings.append(line)

    def tell(line: str) -> None:
        say(github.redact(line))

    if not slugs:
        return warnings
    answer = github.fork_list(())
    if answer["state"] != "ok":
        for slug in slugs:
            warn(f"{slug}: {answer['message']}")
        return warnings
    listed = {str(f["slug"]): f for f in answer["forks"]}
    root = config.work_dir()
    try:
        os.makedirs(root, exist_ok=True)
        clear_stale(root)
    except OSError as error:
        for slug in slugs:
            warn(f"{slug}: can't prepare {root}: {error.strerror or error}")
        return warnings
    for slug in slugs:
        entry = listed.get(slug)
        if not SLUG.match(slug) or not entry:
            warn(f"{slug}: not one of the forks of {answer['login']}")
        elif entry["archived"]:
            tell(f"{slug}: archived, left alone")
        elif not entry["parent"]:
            warn(f"{slug}: its upstream is unknown (no parent on GitHub)")
        else:
            try:
                with tempfile.TemporaryDirectory(prefix="fork-", dir=root) as work:
                    Job(Fork(slug, str(entry["parent"])), work, dry, tell, warn).tend()
            except Exception as error:  # noqa: BLE001 -- one fork going wrong never stops the others or the run
                warn(f"{slug}: {type(error).__name__}: {error}")
    return warnings

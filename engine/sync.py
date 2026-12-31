"""The upstream sync of each switched-on fork: upstream's news merged into one sync PR, merged once checks pass.

A fork is tended in a throwaway clone with `origin` the fork and `upstream` its parent. When upstream's default
branch has commits the fork's lacks and the runner hasn't serviced the schedule's latest slot for this fork,
upstream is merged onto `sync/upstream` with a merge commit, never a rebase or a force push, and one PR titled TITLE
is opened. The runner records when it synced upstream or found nothing to sync, not when the PR merged.

An open sync PR is merged, with a merge commit, once its checks passed. A push restarts a PR's checks and upstream
lands many commits a day, so once a slot is serviced, new upstream commits wait for the next slot. The fork's own
new commits go on at once, since the PR can't merge as the fork is without them. Only the checks required by the
branch protection count, or all checks if none are required. A workflow GitHub turned off is a warning.

The settings choose each fork's steps: `sync` (open the sync PR), `merge` (merge it once its checks pass), `tags`
(push the next calendar tag once the default branch's checks pass) and `agent` (claim upstream conflicts). With
`sync` off an open PR is still tended; with `merge` off it is left for the user.

`force` (sync now) treats the sync as due, even if the slot was already serviced.

Each run leaves a report, status.json, of what it said of each fork, saved after each one. Then, with "Update my
machines after a merge" on, this machine's copies of the forks are brought to their heads (engine/copies.py), and
what became of each is left in copies.json.

Every step is safe to repeat, and safe to race another machine on: GitHub is the lock."""

from __future__ import annotations

import datetime
import json
import os
import re
import shlex
import shutil
import socket
import subprocess
import tempfile
import time
from typing import Any, Callable, Dict, List, NamedTuple, Optional, Sequence, Set, Tuple
from urllib.parse import quote

from engine import agents, changelog, checks, ci, config, copies, github, notify, pr as pr_fmt, review, runner, schedule, seen, tags, watch
from engine.ci import GRACE, Failed, Run  # noqa: F401  (GRACE: the fork tests read sync.GRACE)

REPORT_VERSION = 1
BRANCH = "sync/upstream"
TITLE = "chore(sync): merge upstream"  # the type(scope): summary form a fork's title check asks for
SLUG = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
SHA = re.compile(r"^[0-9a-f]{40}$")
OFF = {"disabled_fork", "disabled_inactivity"}  # a workflow's states when GitHub turned it off
CLAIM, CLAIM_CI = review.CLAIMS  # the subjects of the commits that hand a conflict, or failing checks, to an agent
CI_TRIES = 3  # agents a sync PR's failing checks get before they are the user's
CLAIM_WAIT = review.CLAIM_WAIT  # seconds an agent has to push its merge onto its claim
HOST = "omaintain on "  # the claim body's first line, then the claimer's host name
REVIEW_ON = "review: on"  # the claim body's line that says only the claimer's review loop readies the PR
STALE = 24 * 3600  # seconds after which a clone left by a killed run is removed
NOBODY = {
    "GIT_AUTHOR_NAME": "omaintain",
    "GIT_AUTHOR_EMAIL": "omaintain@users.noreply.github.com",
    "GIT_COMMITTER_NAME": "omaintain",
    "GIT_COMMITTER_EMAIL": "omaintain@users.noreply.github.com",
}  # for a machine whose git has no identity: the merge commit needs one


def spawn(*args: Any, **kwargs: Any) -> Any:
    """How the agent is started; tests replace it."""
    return subprocess.Popen(*args, **kwargs)


class Fork(NamedTuple):
    slug: str  # owner/repo of origin
    parent: str  # owner/repo of upstream


class PR(NamedTuple):
    number: int
    head: str  # the commit its branch is at
    title: str
    url: str = ""
    draft: bool = False


def now() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


def missing_fix(slug: str) -> str:
    """What turns a fork's checks on, when none ran on its sync PR though it has workflows: local checks need their
    command first, when the fork has none."""
    turn_on = f"`omaintain set {slug} local-checks on`"
    if not config.fork_options(slug)["checkCommand"]:
        turn_on = f"`omaintain set {slug} check-command '<command>'` and {turn_on}"
    return f"enable Actions on the fork, or turn on local checks with {turn_on}"


class Job:
    """One fork, tended in a throwaway repo."""

    def __init__(
        self,
        fork: Fork,
        work: str,
        dry: bool,
        say: Callable[[str], object],
        warn: Callable[[str], None],
        force: bool = False,
        settings: Optional[Dict[str, bool]] = None,
        slot: Optional[datetime.datetime] = None,
        verbose: bool = False,
    ) -> None:
        self.fork, self.work, self.dry, self.say, self.warn_line = fork, work, dry, say, warn
        self.force = force  # sync now: the sync is due, and an open branch takes upstream's news at once
        # which steps the forks get, and what this one holds of its own
        self.settings: Dict[str, Any] = {**config.SETTINGS, **config.fork_options(fork.slug), **(settings or {})}
        self.slot = slot or schedule.slot(now())  # when all forks last were to sync
        self.verbose = verbose  # say which steps a setting skipped
        self.base = ""  # the fork's default branch
        self.theirs = ""  # upstream's
        self.identity: Dict[str, str] = {}
        self.required_checks: Optional[Set[str]] = None  # read once, when first needed
        self.agent: Optional[Dict[str, Any]] = None  # the agent this run saw at work or at its PR, for the report
        self.waiting: Optional[int] = None  # the PR that waits for its checks, watched (see watch)
        self.merged = False  # merge() read every PR and its review: else whether one waits is unknown
        self.landed_sync = False  # we already know which PR merged; no changelog lookup needed
        self.request_serviced = False  # the sync finished or a resolver took the request
        self.loop_said = False  # this run said the review loop needs the user

    def log(self, line: str) -> None:
        self.say(f"{self.fork.slug}: {line}")

    def skipped(self, setting: str, what: str) -> bool:
        """Whether the setting is off; with --verbose, a line says the step was skipped."""
        if self.settings[setting]:
            return False
        if self.verbose:
            self.log(f"{setting} is off: {what}")
        return True

    def warn(self, line: str) -> None:
        self.warn_line(f"{self.fork.slug}: {line}")

    def notify_stall(self, reason: str, detail: str, head: str, pr: Optional[PR] = None) -> None:
        if self.dry:
            return
        slug = self.fork.slug
        if pr is None:  # a conflict can precede the first PR or stall one that's already open
            try:
                pr = next(iter(self.prs()), None)
            except Failed:
                pass
        number = pr.number if pr else None
        notify.send(f"fork:needs-you:{slug}:{number or BRANCH}:{head}:{reason}", slug, "Fork sync needs you", detail,
                    number=number, url=pr.url if pr else "")

    def stalled(self, reason: str, detail: str, head: str, pr: Optional[PR] = None) -> None:
        self.warn(detail)
        self.notify_stall(reason, detail, head, pr)

    def git(self, *args: str, stdout_only: bool = False, raw: bool = False) -> Tuple[int, str]:
        return github.run("git", *github.GIT_AUTH, "-C", self.work, *args, env=self.identity, json_out=stdout_only, raw=raw)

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
        """Each step on its own, so that one going wrong holds up none of the others; a warning said once."""
        try:
            self.prepare()
        except Failed as error:
            return self.warn(str(error))
        said: Set[str] = set()
        for step in (self.report, self.actions, self.sync, self.merge, self.tag):
            try:
                step()
            except Failed as error:
                if str(error) not in said:
                    said.add(str(error))
                    self.warn(str(error))
        if not self.dry and not self.landed_sync:
            try:
                changelog.start_lookup(self.fork.slug, self.fork.parent, self.base, self.theirs, self.work, spawn)
            except (agents.Error, OSError) as error:
                self.log(f"couldn't start the changelog lookup: {error}")

    def report(self) -> None:
        """The results of the local checks that GitHub doesn't have yet, whether or not their commits are still read."""
        for problem in [] if self.dry else checks.report(self.fork.slug):
            self.warn(problem)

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
        base, theirs, mine = f"origin/{self.base}", f"upstream/{self.theirs}", f"origin/{BRANCH}"
        off = not self.settings["sync"]  # an open PR is still tended, but upstream's news aren't merged or opened
        dismissed, dismissed_claim = seen.dismissal(self.fork.slug)
        if dismissed and not self.force and self.rev(theirs) == dismissed:
            return self.log("review dismissed; waiting for upstream to move")
        if dismissed and not off and not self.dry:
            seen.put(self.fork.slug, dismissed="")
        if off and self.force:
            self.log("sync is off; nothing merged from upstream")
        elif off and self.verbose:
            self.log("sync is off: upstream's news not merged")
        news = int(self.must("rev-list", "--count", f"{base}..{theirs}"))
        tip = self.rev(mine)
        live = bool(tip) and not self.is_ancestor(mine, base)  # a branch already merged into base starts over
        open_pr = live and bool(self.prs())
        due = self.force or self.due() or (open_pr and self.stale(tip))
        if not open_pr and (off or not news or not due):  # a branch left by a closed PR waits too
            if not news:
                self.note_serviced()
            return self.log("nothing to sync")
        found = self.review_claim(tip) if live else None
        retired = bool(found and found[0] == dismissed_claim)
        if found and not retired and self.under_review(tip, *found):
            return  # the claimer's review loop, or another machine's, has the branch
        claimed = self.claimed(tip) if live and not retired else None
        claim = bool(claimed)  # an agent is to merge on this branch
        if claimed and now().timestamp() - claimed[1] < CLAIM_WAIT:
            return self.agent_works(tip, claimed[1])  # even forced, with its PR closed, and when upstream merges clean
        since = self.claimed_since(tip) if open_pr and not retired and not claim else None
        if since is not None and self.young(tip, since):
            return  # its agent may still push: the branch isn't moved under it, and merge says it waits
        # Don't retry a failed claim in the same slot. Ordinary pushes don't count as sync attempts.
        claimed_this_slot = claimed is not None and claimed[1] >= self.slot.timestamp()
        held = open_pr and not self.force and (not due or claimed_this_slot)
        self.must("checkout", "-q", "-B", BRANCH, mine if live else base)
        for other in (base, theirs):  # the fork's own commits since the branch was cut first, then upstream's
            if off and other == theirs:
                break
            if other == theirs and not claim and not due:
                if news and not self.is_ancestor(theirs, "HEAD"):
                    self.log("new upstream commits wait for the next sync")
                break  # a claim is still merged with upstream here, to see whether its conflicts hold
            if not self.is_ancestor(other, "HEAD"):
                files = self.merge_in(other)
                if files:
                    return self.resolve(tip if live else self.rev(base), files, news, held, retired)
        if self.rev("HEAD") != tip:
            if not live and self.prs():  # another machine opened its PR since the first look: its branch stays as it is
                return self.log("nothing to sync")
            if claim and held:  # the fork's own commits don't go on top of a claim: it stays as it is for its agent
                return self.log("an agent resolves the upstream sync conflicts")
            self.push_branch(base if held else "")
        if news and not off:
            self.open_pr(news)
        elif self.rev("HEAD") == tip:
            self.log("nothing to sync")
        if not news or (not off and self.is_ancestor(theirs, "HEAD")):
            self.note_serviced()

    def stale(self, tip: str) -> bool:
        """Whether the open sync PR takes upstream's news on this run, though its slot was serviced: with local checks
        no check of GitHub's starts over when the branch moves. A check that runs on its head, or passed there and
        waits for the merge, holds it still."""
        own = self.settings
        return bool(own["localChecks"]) and checks.state(self.fork.slug, tip, own["checkCommand"]) not in ("running", "passed")

    def first_seen(self, sha: str) -> datetime.datetime:
        """When the sync branch was last pushed at sha, by GitHub's events or this machine's notes: now, when
        neither says."""
        first, pushed = seen.since(self.fork.slug, sha), self.pushed_at(sha)
        if first is None or (pushed and pushed > first):  # a branch put back at sha by a later push counts from it
            first = pushed or now()
            self.note(sha, first)
        return first

    def pushed_at(self, sha: str) -> Optional[datetime.datetime]:
        """When GitHub's events say the branch was pushed at sha: the latest such push they still list. None when
        they list none (older than they go, or unreadable), which leaves the first sighting to count."""
        slug = self.fork.slug
        jq = f'.[] | select(.type == "PushEvent" and .payload.ref == "refs/heads/{BRANCH}" and .payload.head == "{sha}") | .created_at'
        code, out = github.gh(slug, "api", f"repos/{slug}/events?per_page=100", "--jq", jq, json_out=True)
        try:
            times = [datetime.datetime.fromisoformat(line.replace("Z", "+00:00")) for line in out.splitlines() if line] if code == 0 else []
        except ValueError:
            return None
        return max(times) if times else None

    def note(self, sha: str, when: datetime.datetime) -> None:
        if self.dry:
            return
        try:
            seen.note(self.fork.slug, sha, when)
        except OSError as error:
            self.warn(f"can't note when {BRANCH} was pushed: {error}")

    def merge_in(self, other: str) -> List[str]:
        """Merge a ref in with a merge commit. The conflicting files, after an abort, on a conflict."""
        code, out = self.git("merge", "--no-ff", "-m", f"Merge {other}", other)
        if code == 0:
            return []
        diff_code, paths = self.git("diff", "--name-only", "-z", "--diff-filter=U", stdout_only=True, raw=True)
        self.git("merge", "--abort")
        if diff_code or not paths:
            raise Failed(f"git merge failed (exit {code}): {github.last(out)}")
        return paths.removesuffix("\0").split("\0")

    def resolve(self, parent: str, files: List[str], news: int, held: bool, retired: bool) -> None:
        """Upstream and the fork changed the same lines: an agent merges them. The machine whose claim commit, on top of
        parent, lands on sync/upstream first opens the PR as a draft and starts the agent; later runs wait for it.
        An older claim is a warning until upstream moves and the slot allows another attempt."""
        theirs = self.rev(f"upstream/{self.theirs}")
        shown = ", ".join(map(agents.printable, files[:5])) + (f" and {len(files) - 5} more" if len(files) > 5 else "")
        tip = self.rev(f"origin/{BRANCH}")
        claimed = None if retired else self.claimed(tip)
        if claimed and now().timestamp() - claimed[1] < CLAIM_WAIT:
            return self.agent_works(tip, claimed[1])
        if claimed and (held or claimed[0] == theirs):  # its agent may still be merging an older upstream
            listed = self.prs()
            pr = f" (PR #{listed[0].number})" if listed else ""
            self.track(listed[0].number if listed else None, tip, claimed[1], True)
            if not listed:
                self.log(f"the sync PR was closed: upstream sync conflicts in {shown} wait for the next sync")
            elif self.loop_said:
                pass  # the review loop's warning says why
            else:
                self.stalled("conflicts-exhausted", f"upstream sync conflicts in {shown}: the agent didn't resolve them{pr}",
                             theirs, listed[0])
            return
        if not self.settings["agent"]:
            return self.stalled("conflicts-agent-off", f"upstream sync conflicts in {shown}: resolve them by hand (agent off)", theirs)
        if held:
            return self.log(f"upstream sync conflicts in {shown} wait for the next sync")
        try:
            preset = agents.chosen()
        except agents.Error as error:
            return self.stalled("conflicts-agent-unavailable", str(error), theirs)
        if not preset:
            return self.stalled("conflicts-agent-unavailable", f"upstream sync conflicts in {shown}: no agent is installed to resolve them", theirs)
        if self.dry:
            return self.log(f"conflicts in {shown}: would claim {BRANCH} and start an agent")
        with review.agent_slot() as free:
            if not free:
                self.agent = {"waiting": True, "force": self.force}
                return self.log("waiting for the agent")
            self.claim_for_agent(preset, parent, theirs, files, news, shown)

    def claim_for_agent(self, preset: agents.Preset, parent: str, theirs: str, files: List[str], news: int, shown: str) -> None:
        reviewed = config.review()["enabled"]
        if reviewed:  # an open PR the user may have readied goes back to draft: only the review readies it now
            for pr in self.prs():
                if pr.draft:
                    continue
                code, out = github.gh(self.fork.slug, "pr", "ready", "--undo", str(pr.number))
                if code:
                    return self.stalled("claim-draft-refused",
                        f"upstream sync conflicts in {shown} wait: sync PR #{pr.number} didn't go back to draft for "
                        f"its review (exit {code}): {github.last(out)}", theirs, pr)
                self.log(f"put sync PR #{pr.number} back to draft: an agent resolves its conflicts, then a review")
        host = f"omaintain on {socket.gethostname()}" + (f"\n{REVIEW_ON}" if reviewed else "")
        claim = self.must("commit-tree", f"{parent}^{{tree}}", "-p", parent, "-m", f"{CLAIM}{theirs}", "-m", host)
        code, out = self.git("push", "-q", "origin", f"{claim}:refs/heads/{BRANCH}")
        if code:
            self.git("fetch", "-q", "origin", f"+refs/heads/{BRANCH}:refs/remotes/origin/{BRANCH}")
            other = self.claimed(self.rev(f"origin/{BRANCH}"))
            if other and other[0] == theirs:
                return self.log("another machine claimed the upstream sync conflicts")
            detail = f"push of the claim on {BRANCH} failed (exit {code}): {github.last(out)}"
            self.notify_stall("conflict-claim-push", detail, theirs)
            raise Failed(detail)
        self.note(claim, now())
        self.log(f"claimed {BRANCH} for an agent: conflicts in {shown}")
        self.open_pr(news, draft=True, files=files)
        self.start_agent(preset, claim, theirs, files, not self.is_ancestor(f"origin/{self.base}", parent), reviewed)
        self.request_serviced = True  # the agent took the request; upstream is not synced yet

    def agent_works(self, tip: str, since: int) -> None:
        """The claim at tip is younger than CLAIM_WAIT: its agent has its time, and the branch stays as it is."""
        listed = self.prs()
        self.track(listed[0].number if listed else None, tip, since, True)
        self.log(f"an agent resolves the upstream sync conflicts{f' (PR #{listed[0].number})' if listed else ''}")

    def review_claim(self, sha: str) -> Optional[Tuple[str, str]]:
        """(claim, host) of the newest claim among the branch's own commits at sha when it says `review: on`: only
        the claimer's review loop readies its PR. None for a claim without the line, which keeps the agent's rules."""
        out = self.git("log", "--format=%H%x00%B%x1e", f"origin/{self.base}..{sha}")[1]
        for entry in out.split("\x1e"):
            commit, _, body = entry.strip().partition("\x00")
            if not body.startswith(review.CLAIMS):
                continue
            if REVIEW_ON not in body.splitlines():
                return None
            hosts = [line[len(HOST) :] for line in body.splitlines() if line.startswith(HOST)]
            return commit, hosts[0] if hosts else "another machine"
        return None

    def review_mark(self, number: int, claim: str) -> Optional[Tuple[str, str]]:
        """How the review of the claim ended, as the PR's comments say to every machine: ("clean", the head it approved),
        ("needs-you", "") or ("", "") when it said nothing, so a ready PR is the user's. None when GitHub can't say."""
        slug = self.fork.slug
        jq = ".[] | [.author_association, .body] | @json"
        code, out = github.gh(slug, "api", "--paginate", f"repos/{slug}/issues/{number}/comments", "--jq", jq, json_out=True)
        if code:
            return None
        try:
            said = [(str(who), str(body)) for who, body in (json.loads(line) for line in out.splitlines() if line.strip())]
        except (ValueError, TypeError):
            return None
        return review.last_mark(said, claim)

    def loop_of(self, claim: str) -> Optional[Dict[str, Any]]:
        """This machine's review loop of the claim, None when it runs none."""
        state = review.load(self.fork.slug)
        return state if state and state["claim"] == claim else None

    def under_review(self, tip: str, claim: str, host: str) -> bool:
        """Whether this review holds the branch, so upstream's news wait: this machine's while it resolves or reviews,
        another machine's always. A loop that needs the user says so, and e01's rules take the branch on from there."""
        listed = self.prs()
        number = listed[0].number if listed else None
        state = self.loop_of(claim)
        if state is None:
            self.track(number, tip, self.made(claim), tip == claim)
            self.log(f"the sync PR is under review on {host}")
            return True
        self.track(number, tip, self.made(claim), tip == claim, state)
        if state["phase"] in review.ACTIVE:
            doing = "reviewing" if state["phase"] == "reviewing" else "an agent resolves"
            self.log(f"{doing} the upstream sync conflicts (round {state['round']})")
            return True
        if state["phase"] == "needs-you":
            self.loop_said = True
            self.warn(review.WARNING + review.words(state))
        return "retry" in state  # a usage limit's stop starts again on its own claim and PR past the reset

    def claimed(self, sha: str, kind: str = CLAIM) -> Optional[Tuple[str, int]]:
        """(what it claims, time) of the claim commit of that kind sha is, None when it is none: a conflict claim's
        upstream commit, a CI claim's head whose checks failed."""
        if not sha:
            return None
        when, _, subject = self.git("show", "-s", "--format=%ct %s", sha)[1].partition(" ")
        if not subject.startswith(kind) or not when.isdigit():
            return None
        return subject[len(kind) :].strip(), int(when)

    def claimed_since(self, sha: str, base: str = "", kinds: Tuple[str, ...] = review.CLAIMS) -> Optional[int]:
        """When the newest claim commit (of those kinds) among the PR's own commits was made, None when the PR carries
        none: that is an agent's PR."""
        base = base or f"origin/{self.base}"
        out = self.must("log", "--format=%ct %s", f"{base}..{sha}")
        times = [int(when) for when, _, subject in (line.partition(" ") for line in out.splitlines()) if subject.startswith(kinds) and when.isdigit()]
        return max(times) if times else None

    def carries_claim(self, sha: str) -> Optional[bool]:
        """Whether the PR at sha has a claim among its commits, as GitHub has them (every page of the comparison): an
        agent's PR. For a read that has no clone. None when GitHub can't say."""
        slug = self.fork.slug
        jq = f'[.commits[].commit.message | select(startswith("{CLAIM}") or startswith("{CLAIM_CI}"))] | length'  # per page
        code, out = github.gh(slug, "api", "--paginate", f"repos/{slug}/compare/{self.base}...{sha}", "--jq", jq, json_out=True)
        counts = out.split()
        if code or not counts or not all(count.isdigit() for count in counts):
            return None
        return sum(int(count) for count in counts) > 0

    def made(self, sha: str) -> Optional[int]:
        """When a commit was made, in epoch seconds; None when git doesn't know it."""
        when = self.git("show", "-s", "--format=%ct", sha)[1]
        return int(when) if when.isdigit() else None

    def track(self, number: Optional[int], head: str, since: Optional[int], claim: bool, loop: Optional[Dict[str, Any]] = None) -> None:
        """What the report says of the agent: its PR and head, since when it has worked, its log if this machine has it
        (the current run's, with a review loop), and whether it still has to push its merge."""
        loop = loop if loop is not None else review.load(self.fork.slug)
        log = review.run_files(self.fork.slug, "", 0)[0] if loop else agents.named(self.fork.slug, ".log")  # the loop's, run or not
        when = datetime.datetime.fromtimestamp(since, datetime.timezone.utc).isoformat() if since else None
        self.agent = {"pr": number, "head": head, "since": when, "log": log if os.path.exists(log) else "", "claim": claim}

    def start_agent(
        self, preset: agents.Preset, claim: str, theirs: str, files: List[str], lacks_base: bool, reviewed: bool = False,
        fixing: Optional[Tuple[List[str], str]] = None,
    ) -> None:
        """The agent, in a checkout of its own, with the facts and the instructions as its prompt. lacks_base:
        the claim is on top of an older sync PR that lacks the fork's newest commits, which the agent merges too.
        reviewed: its review loop begins, and its exit wakes the loop. fixing: the failed checks and their logs, for
        the agent that fixes them instead of conflicts."""
        slug = self.fork.slug
        listed = self.prs()
        number = listed[0].number if listed else None
        prompt_path, log = agents.named(slug, ".prompt.md"), agents.named(slug, ".log")
        loop: Optional[Dict[str, Any]] = None
        if reviewed:
            known = {"base": self.base, "theirs": self.theirs, "sha": theirs, "files": files, "parent": self.fork.parent, "pr": number, "identity": self.identity}
            if fixing:
                known["checks"] = fixing[0]
            loop, _ = review.step(review.begin(claim, known), {"done": False}, now().timestamp())
            log = review.run_files(slug, "resolver", 1)[0]
        with review.lock(slug, review.WAKE_WAIT if reviewed else 0):  # its exit wake reads the loop once saved
            try:
                try:
                    if fixing:
                        raise OSError("not a conflict")  # the conflict agent's changelog stays as it wrote it
                    path = agents.changelog_path(slug, number)
                    body_path = agents.pr_body_path(slug, number)
                    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
                    agents.write_private(path, "")
                    agents.write_private(body_path, "")
                except OSError as error:
                    if not fixing:
                        self.log(f"couldn't prepare the conflict changelog: {error}")
                where = agents.checkout(slug, self.fork.parent, self.theirs, BRANCH, claim, self.identity)
                facts = agents.Facts(slug, self.base, self.theirs, theirs, files, BRANCH, number, where, lacks_base, self.fork.parent)
                agents.private(prompt_path)
                if fixing:
                    told = agents.ci_prompt(facts, *fixing, agents.conventions(), review=reviewed)
                else:
                    template = self.repo_template()
                    pr_format = pr_fmt.format_section(
                        template=template,
                        guide=pr_fmt.pr_skill(),
                        extra=(
                            "Include each conflict and how it was resolved, any fork change upstream replaced with its "
                            "upstream commit, the checks you ran and their results, and keep the note to merge by hand "
                            "with a merge commit (never squash or rebase)."
                        ),
                    )
                    told = agents.prompt(facts, agents.instructions(), agents.conventions(), review=reviewed, pr_format=pr_format)
                with open(prompt_path, "w") as f:
                    f.write(review.resolver_prompt(slug, told, loop) if loop is not None else told)
                env = {name: value for name, value in {**os.environ, **self.identity}.items() if name != "CI"}  # as a person runs
                if not fixing:
                    env["OMAINTAIN_PR_BODY"] = agents.pr_body_path(slug, number)
                if loop is None:
                    unit = f"{config.NAME}-{slug.replace('/', '-')}-resolver-{time.time_ns()}"
                    tmp, done = agents.tmp_dir(slug), agents.named(slug, ".done")
                    # no loop wakes at this run's exit: its command clears the temp folder, and the wake sweeps the rest
                    # when no run is to come
                    cmd = agents.clearing(agents.command(preset, prompt_path, facts), tmp)
                    found = agents.start(cmd, where, log, env, spawn=spawn, unit=unit, tmp=tmp, heading=agents.heading("resolver", preset), render=agents.renderer(preset), after=review.ending(done, slug))
                    review.remember_agent({**found, "done": done})
                else:
                    loop["run"] = review.launch(slug, loop, preset, agents.command(preset, prompt_path, facts), where, spawn)
            except (agents.Error, OSError, ValueError) as error:
                if loop is not None:  # its next step finds the run done and the branch unmoved: the user is told
                    loop["run"]["done"] = ""
                    self.save_loop(loop)
                raise Failed(f"claimed {BRANCH}, but {preset.name} didn't start: {error}") from None
            if loop is not None:
                self.save_loop(loop)
        self.track(number, claim, int(now().timestamp()), True, loop)
        self.log(f"started {agents.label(preset)} on the {'failing checks' if fixing else 'conflicts'}, writing to {log}")

    def save_loop(self, loop: Dict[str, Any]) -> None:
        try:
            review.save(self.fork.slug, loop)
        except OSError as error:
            self.warn(f"can't save the review loop: {error}")

    def due(self) -> bool:
        """A slot is due until this runner has synced upstream or found the fork current."""
        noted = seen.serviced(self.fork.slug)
        return noted is None or noted < self.slot

    def note_serviced(self) -> None:
        self.request_serviced = True
        if self.dry or not self.due():
            return
        try:
            seen.note_serviced(self.fork.slug, now())
        except OSError as error:
            self.warn(f"can't note that the sync slot was serviced: {error}")

    def push_branch(self, needs: str = "") -> None:
        """Push the branch, never forced. When another machine pushed its own first, its branch is as good as long
        as it has what this push brings: `needs`, upstream's tip unless said."""
        if self.dry:
            return self.log(f"would push {BRANCH}")
        code, out = self.git("push", "-q", "origin", f"{BRANCH}:refs/heads/{BRANCH}")
        if code == 0:
            self.note(self.rev("HEAD"), now())
            return self.log(f"pushed {BRANCH}")
        self.git("fetch", "-q", "origin", f"+refs/heads/{BRANCH}:refs/remotes/origin/{BRANCH}")
        if not self.is_ancestor(needs or f"upstream/{self.theirs}", f"origin/{BRANCH}"):
            raise Failed(f"push of {BRANCH} failed (exit {code}): {github.last(out)}")
        self.log(f"{BRANCH} was pushed by another machine")

    def prs(self, all_bases: bool = False) -> List[PR]:
        """The open PRs from this repo's own sync branch, normally into its default branch."""
        fields = "number,headRefOid,title,baseRefName,isCrossRepository,url,isDraft"
        code, out = github.gh(self.fork.slug, "pr", "list", "--state", "open", "--head", BRANCH, "--json", fields, json_out=True)
        if code:
            raise Failed(f"gh pr list failed (exit {code}): {github.last(out)}")
        try:
            return [
                PR(
                    int(pr["number"]),
                    str(pr["headRefOid"]),
                    str(pr.get("title", TITLE)),
                    str(pr.get("url", "")),
                    bool(pr.get("isDraft")),
                )
                for pr in json.loads(out)
                if not pr.get("isCrossRepository") and (all_bases or pr.get("baseRefName", self.base) == self.base)
            ]
        except (ValueError, KeyError, TypeError, AttributeError):
            raise Failed(f"gh pr list failed (exit {code}): {github.last(out)}") from None

    def close_review_draft(self, state: Dict[str, Any], keep: bool = False) -> str:
        """Remove only this loop's draft and branch: "removed"; "kept", with `keep`, when the draft is open on the loop's
        claim, for a retry to start again on; "" when another PR or branch is in the way."""
        slug, ref = self.fork.slug, f"refs/heads/{BRANCH}"
        self.base = state["facts"]["base"]
        self.must("init", "-q")
        self.must("remote", "add", "origin", github.remote_url(slug))
        self.must("fetch", "-q", "--no-tags", "origin")
        tip = self.rev(f"origin/{BRANCH}")
        listed = self.prs(all_bases=True)
        found = self.review_claim(tip) if tip else None
        ours = found is not None and found[0] == state["claim"]
        if listed:
            pr = listed[0]
            if not ours or len(listed) != 1 or pr.number != state["facts"].get("pr") or not pr.draft or pr.head != tip:
                return ""
            if keep:
                return "kept"
            state["closingHead"] = tip  # a second try can finish the deletion if only the close took
            review.save(slug, state)
            code, out = github.gh(slug, "pr", "close", str(pr.number))
            if code:
                raise Failed(f"closing sync PR #{pr.number} failed (exit {code}): {github.last(out)}")
            self.log(f"closed sync PR #{pr.number}")
        elif tip:
            # Without an open PR, a matching ancestor alone cannot vouch for a later push.
            closing = state.get("closingHead")
            known = (closing,) if closing else (state["claim"], state.get("base"), state.get("reviewed"))
            if not ours or tip not in known:
                return ""
        if tip:
            self.must("push", "-q", f"--force-with-lease={ref}:{tip}", "origin", f":{ref}")
        return "removed"

    def repo_template(self) -> Optional[Tuple[str, str]]:
        """Read the fork's PR template from origin/<base>; None when absent or unreadable."""
        try:
            return pr_fmt.read_template(lambda *a: self.git(*a, raw=True), f"origin/{self.base}")
        except OSError:
            return None

    def upstream_subjects(self) -> List[str]:
        """Commit subjects upstream brings relative to origin/<base>, newest first, capped at 50."""
        code, out = self.git("log", "--no-merges", "--format=%s", "-n", "50", f"origin/{self.base}..upstream/{self.theirs}")
        return [line.strip() for line in out.splitlines() if line.strip()] if code == 0 else []

    def open_pr(self, news: int, draft: bool = False, files: Sequence[str] = ()) -> None:
        if self.prs():
            return  # another machine opened it first
        self.squashed()
        if self.dry:
            return self.log(f'would open PR "{TITLE}" into {self.base}')
        body = pr_fmt.sync_body(
            parent=self.fork.parent,
            theirs=self.theirs,
            base=self.base,
            news=news,
            subjects=self.upstream_subjects(),
            draft=draft,
            files=files,
            local_checks=bool(self.settings["localChecks"]),
            template=self.repo_template(),
            guide=pr_fmt.pr_skill(),
        )
        args = ["--head", BRANCH, "--base", self.base, "--title", TITLE, "--body", body] + (["--draft"] if draft else [])
        code, out = github.gh(self.fork.slug, "pr", "create", *args)
        if code == 0:
            urls = [line for line in out.splitlines() if line.startswith("https://")]
            url = urls[0] if urls else ""
            self.log(f"opened PR {url}".rstrip())
            found = re.search(r"/pull/(\d+)$", url) if draft else None
            if found:
                slug, number = self.fork.slug, int(found[1])
                conflicts = ", ".join(agents.printable(name) for name in files[:5])
                detail = f"{TITLE} — conflicts in {conflicts}" if conflicts else TITLE
                notify.send(f"fork:draft:{slug}:{number}", slug, "Fork sync draft opened", detail, number=number, url=url)
        elif not self.prs():  # else another machine opened it first
            raise Failed(f"gh pr create failed (exit {code}): {github.last(out)}")

    def merge(self) -> None:
        unknown = False  # a PR whose review couldn't be read may still wait for its checks
        for pr in self.prs():
            if pr.title != TITLE:
                self.retitle(pr.number)
            if not self.rev(pr.head):  # pushed after this run fetched
                self.must("fetch", "-q", "origin", f"+refs/heads/{BRANCH}:refs/remotes/origin/{BRANCH}")
            if self.claimed(pr.head):  # its agent hasn't pushed a merge yet: sync says how that goes
                continue
            since = self.claimed_since(pr.head)
            agent = since is not None  # the agent's PR: its branch carries a claim
            found = self.review_claim(pr.head) if agent else None
            if found:  # only the claimer's loop readies it, on a clean review; one the user readied merges
                if pr.draft:
                    state = self.loop_of(found[0])
                    self.track(pr.number, pr.head, since, False, state)
                    self.log(f"sync PR #{pr.number} waits for its review" + ("" if state else f" on {found[1]}"))
                    continue
                self.track(pr.number, pr.head, since, False)
                approved = self.review_mark(pr.number, found[0])
                if approved is None:
                    unknown = True
                    self.log(f"sync PR #{pr.number} waits: its review comments can't be read")
                elif approved[0] == "clean" and approved[1] != pr.head:  # pushed after the review; its claimer drafts it
                    self.log(f"sync PR #{pr.number} waits: it moved after its clean review on {found[1]}")
                else:  # its clean review's head, or the user's ready
                    self.settle(pr, *self.checks(pr.head, agent))
                continue
            if agent:
                self.track(pr.number, pr.head, since, False)
                if self.young(pr.head, since) and not self.ci_agent_failed(pr, since):
                    self.log(f"sync PR #{pr.number} waits for its agent")
                    continue
            if pr.draft:
                self.ready(pr.number)
                continue  # the checks a draft skips start now: they are read on a later run
            self.settle(pr, *self.checks(pr.head, agent))
        self.merged = not unknown

    def ci_agent_failed(self, pr: PR, since: int) -> bool:
        """Whether the agent of the PR's newest claim, one that fixes its checks, failed on this machine: said at once,
        and its PR's checks are read, whatever it pushed before."""
        code = review.failed(self.fork.slug, since)
        if code is None or self.claimed_since(pr.head, kinds=(CLAIM_CI,)) != since:
            return False
        self.warn(f"sync PR #{pr.number}: the agent fixing its checks failed (exit {code})")
        return True

    def young(self, sha: str, since: int) -> bool:
        """Whether the agent of the claim made at `since` can still be working on the PR at sha: not once this machine's
        run of it exited 0; else while the branch's newest commit, past the engine's own merges onto it (merge_in's),
        is younger than CLAIM_WAIT; sha's own when it has none. A commit git doesn't know counts as new."""
        if review.resolved(self.fork.slug, since):
            return False
        ours = (f"Merge origin/{self.base}", f"Merge upstream/{self.theirs}")
        code, out = self.git("log", "--first-parent", "--format=%ct %s", f"origin/{self.base}..{sha}")
        found = (line.partition(" ") for line in out.splitlines()) if code == 0 else ()
        made = next((int(when) for when, _, subject in found if subject not in ours and when.isdigit()), self.made(sha))
        return made is None or now().timestamp() - made < CLAIM_WAIT

    def ready(self, number: int) -> None:
        """A draft that has waited out its agent: publish any PR description it wrote, then ready it so checks run."""
        if self.dry:
            return self.log(f"would mark sync PR #{number} ready")
        written_path = agents.pr_body_path(self.fork.slug, number)
        written = github.redact(pr_fmt.read_plain(written_path)).strip()
        if written:
            tmp_body = agents.named(self.fork.slug, ".body.md")
            try:
                agents.write_private(tmp_body, pr_fmt.ensure_merge_commit_note(written) + "\n")
                edit_code, _ = github.gh(self.fork.slug, "pr", "edit", str(number), "--body-file", tmp_body)
                if edit_code == 0:
                    agents.remove(written_path)
            except OSError:
                pass
            finally:
                agents.remove(tmp_body)
        code, out = github.gh(self.fork.slug, "pr", "ready", str(number))
        if code:
            raise Failed(f"marking sync PR #{number} ready failed (exit {code}): {github.last(out)}")
        self.waiting = number  # its checks start now
        self.log(f"marked sync PR #{number} ready: its agent stopped before doing it")

    def settle(self, pr: PR, state: str, failed: List[str]) -> None:
        """Merge the PR whose checks passed, but only at the head they passed at; say why the others wait."""
        number = pr.number
        if state == "failed":
            self.fix_checks(pr, failed)
        elif state == "missing":
            if self.required():
                self.stalled("missing-required-checks", f"sync PR #{number}: its required checks didn't all run", pr.head, pr)
            else:  # Actions is off on the fork, as GitHub leaves it on a new one, or no workflow runs on PRs
                detail = f"sync PR #{number}: no checks ran, though it has workflows: {missing_fix(self.fork.slug)}"
                self.stalled("missing-checks", detail, pr.head, pr)
        elif state == "pending":
            self.waiting = number
            self.log(f"sync PR #{number} waits for its checks")
        elif not self.current(pr):
            self.log(f"sync PR #{number} waits: it lacks the newest commits of {self.base}")
        elif self.skipped("merge", f"sync PR #{number} left for you to merge"):
            return
        elif self.dry:
            self.log(f"would merge PR #{number}")
        else:
            args = ("pr", "merge", str(number), "--merge", "--delete-branch", "--match-head-commit", pr.head)
            code, out = github.gh(self.fork.slug, *args)
            if code and self.settings["localChecks"] and self.required() - {checks.CONTEXT}:
                # the checks the branch requires can't run: its local ones passed, so it is merged past them
                code, out = github.gh(self.fork.slug, *args, "--admin")
            if code == 0:
                self.landed_sync = True
                review.end(self.fork.slug)
                self.log(f"merged PR #{number}")
                return self.changelog(pr)
            still = [open_pr for open_pr in self.prs() if open_pr.number == number]  # else merged by another machine
            if still and still[0].head != pr.head:
                self.log(f"sync PR #{number} moved on while its checks were read; the next run reads the new ones")
            elif still:
                detail = f"merge of sync PR #{number} failed (exit {code}): {github.last(out)}"
                self.notify_stall("merge-refused", detail, pr.head, pr)
                raise Failed(detail)

    def fix_checks(self, pr: PR, failed: List[str]) -> None:
        """The sync PR's checks failed: an agent fixes them, on a claim commit of its own on top of the PR's head. One
        agent per head, CI_TRIES per PR: past that, and with the agent off, they are the user's."""
        shown = f"sync PR #{pr.number} checks failed: {', '.join(failed)}"
        if not self.settings["agent"]:
            self.warn(shown)
            return self.notify_stall("checks-agent-off", f"{shown} (agent off)", pr.head, pr)
        tried = self.ci_claims(pr.head)
        if self.claimed(pr.head, CLAIM_CI) or pr.head in tried:  # its agent pushed nothing that passes
            return self.stalled("checks-exhausted", f"{shown}: the agent didn't fix them", pr.head, pr)
        if len(tried) >= CI_TRIES:
            return self.stalled("checks-exhausted", f"{shown}: {len(tried)} agents didn't fix them", pr.head, pr)
        try:
            preset = agents.chosen()
        except agents.Error as error:
            return self.stalled("checks-agent-unavailable", f"{shown}: {error}", pr.head, pr)
        if not preset:
            return self.stalled("checks-agent-unavailable", f"{shown}: no agent is installed to fix them", pr.head, pr)
        if self.dry:
            return self.log(f"{shown}: would claim {BRANCH} and start an agent")
        with review.agent_slot() as free:
            if not free:
                self.agent = {"waiting": True, "force": self.force}
                return self.warn(f"{shown}: an agent fixes them once the running one ends")
            self.claim_checks(preset, pr, failed, shown)

    def ci_claims(self, sha: str) -> List[str]:
        """The heads the CI claims among the PR's own commits at sha were made on: each one an agent's try."""
        out = self.must("log", "--format=%s", f"origin/{self.base}..{sha}")
        return [subject[len(CLAIM_CI) :].strip() for subject in out.splitlines() if subject.startswith(CLAIM_CI)]

    def claim_checks(self, preset: agents.Preset, pr: PR, failed: List[str], shown: str) -> None:
        """Hand the failing checks to an agent: their logs, a claim commit on the PR's head, and the agent on it; under
        review the PR goes back to draft, and a new loop reviews the fix (a fresh claim, so no earlier clean review
        counts)."""
        slug = self.fork.slug
        logs = self.failed_logs(pr, failed)
        reviewed = config.review()["enabled"]
        drafted = reviewed and not pr.draft
        if drafted:
            code, out = github.gh(slug, "pr", "ready", "--undo", str(pr.number))
            if code:
                detail = f"{shown}: the PR didn't go back to draft for its review (exit {code}): {github.last(out)}"
                return self.stalled("claim-draft-refused", detail, pr.head, pr)
            self.log(f"put sync PR #{pr.number} back to draft: an agent fixes its checks, then a review")
        host = f"omaintain on {socket.gethostname()}" + (f"\n{REVIEW_ON}" if reviewed else "")
        claim = self.must("commit-tree", f"{pr.head}^{{tree}}", "-p", pr.head, "-m", f"{CLAIM_CI}{pr.head}", "-m", host)
        code, out = self.git("push", "-q", "origin", f"{claim}:refs/heads/{BRANCH}")  # never forced: a moved head wins
        if code:
            self.git("fetch", "-q", "origin", f"+refs/heads/{BRANCH}:refs/remotes/origin/{BRANCH}")
            if self.rev(f"origin/{BRANCH}") != pr.head:
                return self.log(f"sync PR #{pr.number} moved on while its checks were read; the next run reads the new ones")
            detail = f"{shown}: push of the claim on {BRANCH} failed (exit {code}): {github.last(out)}"
            self.stalled("check-claim-push", detail, pr.head, pr)
            if drafted:  # nothing claimed it: it stays as the user left it, ready, not waiting on a review
                code, out = github.gh(slug, "pr", "ready", str(pr.number))
                if code:
                    self.warn(f"sync PR #{pr.number} stayed a draft (exit {code}): {github.last(out)}")
            return
        self.note(claim, now())
        self.log(f"claimed {BRANCH} for an agent: {shown}")
        review.end(slug)  # the loop of an earlier claim is over: its clean review was of another head
        theirs = self.rev(f"upstream/{self.theirs}")
        self.start_agent(preset, claim, theirs, [], False, reviewed, fixing=(failed, logs))

    def failed_logs(self, pr: PR, failed: List[str]) -> str:
        """The tail of the failed checks' logs: the local check's, else those of their GitHub Actions runs."""
        slug = self.fork.slug
        if self.settings["localChecks"]:
            path = checks.record(slug, pr.head).get("log") or checks.named(slug, pr.head, ".log")
            return review.tail(path, review.FINDINGS_MAX) or "(no log: the local check wrote none)"
        try:
            return ci.failures(slug, pr.number, failed)[0]
        except ci.Failed as error:
            return f"(no log: {error})"

    def last_merged(self) -> Optional[Dict[str, Any]]:
        """The sync PR merged last, as GitHub lists it; None when there is none or the list can't be read."""
        fields = "number,headRefOid,isCrossRepository,url,mergedAt,mergeCommit,title"
        code, out = github.gh(
            self.fork.slug, "pr", "list", "--state", "merged", "--base", self.base, "--head", BRANCH, "--json", fields,
            json_out=True,
        )
        if code:
            return None
        prs = [pr for pr in json.loads(out) if not pr["isCrossRepository"]]
        return max(prs, key=lambda pr: (pr["mergedAt"], pr["number"])) if prs else None

    def squashed(self) -> None:
        """Warn when the sync PR merged last was squashed or rebased: its merge commit has one parent, so upstream's
        commits it brought in aren't in the fork's history, and every sync after it merges them over again."""
        try:
            found = self.last_merged()
            merged = found["mergeCommit"]["oid"] if found else ""
            if not merged or not SHA.fullmatch(merged) or not self.rev(merged):
                return
            if len(self.must("show", "-s", "--format=%P", merged).split()) == 1:
                self.stalled("squashed-sync",
                    f"sync PR #{found['number']} was squashed or rebased, which dropped the link to upstream's history: "
                    "merge the next sync PR with a merge commit", merged,
                    PR(int(found["number"]), merged, found.get("title") or TITLE, found["url"]))
        except (Failed, ValueError, KeyError, TypeError, AttributeError) as error:
            self.log(f"couldn't read the last merged sync PR: {error}")

    def merged_changelog(self) -> None:
        """In the detached worker, catch a merge done by the owner or another runner."""
        slug = self.fork.slug
        try:
            found = self.last_merged()
            if not found:
                return
            number, head, when = int(found["number"]), found["headRefOid"], found["mergedAt"]
            pr = PR(number, head, found.get("title") or TITLE, found["url"])
            if not changelog.newer(slug, number, when):
                saved = changelog.shown(slug) or {}
                if saved.get("pr") == number:  # retry a notice that didn't take the first time
                    self.notify_merged(pr, saved.get("lines") or saved.get("titles") or [])
                return
            merged = found["mergeCommit"]["oid"]
            if not SHA.fullmatch(head) or not SHA.fullmatch(merged) or not self.rev(merged):
                return  # the fetch preceded the merge; the next run will have it
            if not self.rev(head):  # a squash or rebase can leave the original head reachable only by the PR ref
                self.must("fetch", "-q", "--no-tags", "origin", f"refs/pull/{number}/head")
            parents = self.must("show", "-s", "--format=%P", merged).split()
            base = parents[0] if len(parents) > 1 and head in parents[1:] else self.must("merge-base", head, merged)
            self.changelog(pr, base=base, merged_at=when)
        except (Failed, ValueError, KeyError, TypeError, AttributeError) as error:
            self.log(f"couldn't read the last merged sync PR: {error}")

    def notify_merged(self, pr: PR, highlights: Sequence[str]) -> None:
        if not self.dry:
            slug = self.fork.slug
            detail = " — ".join([pr.title or TITLE, "; ".join(highlights[:3])]).removesuffix(" — ")
            notify.send(f"fork:merged:{slug}:{pr.number}", slug, "Fork sync merged", detail, number=pr.number, url=pr.url)

    def changelog(self, pr: PR, *, base: str = "", merged_at: str = "") -> None:
        """What the merged PR brought in from upstream, for the fork's page; it never fails the sync."""
        highlights: List[str] = []
        try:
            base = base or f"origin/{self.base}"
            upstream = f"upstream/{self.theirs}" if self.theirs else ""
            revisions, messages = changelog.commits(self.git, base, pr.head, upstream)
            highlights = [message.splitlines()[0] for message in messages[:3]]
            agent_pr = self.claimed_since(pr.head, base, (CLAIM,)) is not None  # a conflict agent wrote its changelog
            if agent_pr:
                highlights = changelog.lines_of(agents.changelog_path(self.fork.slug, pr.number)) or highlights
            self.log(changelog.landed(self.fork.slug, self.fork.parent, pr.number, pr.url, messages, agent_pr, spawn,
                                      merged_at=merged_at or now().isoformat(), revisions=revisions))
        except Exception as error:  # noqa: BLE001 - whatever goes wrong, the merge stands
            self.log(f"no changelog for PR #{pr.number}: {error}")
        finally:
            self.notify_merged(pr, highlights)

    def current(self, pr: PR) -> bool:
        """Whether the PR's head has the default branch's newest commits, as GitHub has them now: the fork's own
        come onto the branch first, so that its checks cover them. A last look just before the merge; GitHub offers
        no way to make it atomic short of branch protection that requires an up-to-date branch."""
        self.must("fetch", "-q", "origin", f"+refs/heads/{self.base}:refs/remotes/origin/{self.base}")
        return self.is_ancestor(f"origin/{self.base}", pr.head)

    def tag(self) -> None:
        """Push the next calendar tag on the default branch's head once its checks passed, as the user: a tag pushed
        from here starts the fork's tag-triggered workflows. The head is read again, as a sync PR merged earlier in
        this run, here or on another machine, moved it."""
        if self.skipped("tags", "no tag pushed"):
            return
        head = self.fetch_head()
        code, out = self.git("ls-remote", "--tags", "origin")
        if code:
            raise Failed(f"git ls-remote failed (exit {code}): {github.last(out)}")
        found = tags.parse(out.splitlines())
        day = tags.day_of(now())
        if found:
            latest = tags.name(found[-1])
            self.must("fetch", "-q", "--no-tags", "origin", f"+refs/tags/{latest}:refs/tags/{latest}")
            if day < found[-1][:2]:
                raise Failed(f"latest tag {latest} is dated after today (UTC); not tagging")
            if self.rev(f"refs/tags/{latest}") == head:
                return
            if not self.is_ancestor(f"refs/tags/{latest}", head):
                return self.warn(f"latest tag {latest} isn't on {self.base}; not tagging")
        new = tags.next_after(found, day)
        state, _ = self.checks(head)
        if state == "pending":
            self.log(f"{self.base} {head[:7]} waits for its checks; not tagging yet")
        elif state == "failed":
            self.warn(f"checks fail on {self.base} {head[:7]}, not tagging")
        elif state == "missing":
            self.warn(f"required checks didn't run on {self.base} {head[:7]}, not tagging")
        elif self.dry:
            self.log(f"would push tag {new} on {head[:7]}")
        elif self.fetch_head() != head:  # the checks are of the commit read before them
            self.log(f"{self.base} moved while its checks were read; tagging waits for the next run")
        else:
            self.push_tag(new, head)

    def fetch_head(self) -> str:
        self.must("fetch", "-q", "--no-tags", "origin", f"+refs/heads/{self.base}:refs/remotes/origin/{self.base}")
        return self.rev(f"origin/{self.base}")

    def push_tag(self, new: str, head: str) -> None:
        """Push a lightweight tag, never forced. A tag another machine pushed first is as good."""
        self.must("tag", new, head)
        code, out = self.git("push", "-q", "origin", f"refs/tags/{new}")
        if code == 0:
            self.log(f"tagged {new}")
        elif self.git("ls-remote", "--exit-code", "--tags", "origin", f"refs/tags/{new}")[0] == 0:
            self.log(f"{new} was tagged by another machine")
        else:
            raise Failed(f"push of tag {new} failed (exit {code}): {github.last(out)}")

    def retitle(self, number: int) -> None:
        """The sync PR's title is what the repo's title check accepts, whatever an older copy set."""
        if self.dry:
            return self.log(f'would set the title of sync PR #{number} to "{TITLE}"')
        code, out = github.gh(self.fork.slug, "pr", "edit", str(number), "--title", TITLE)
        if code:
            raise Failed(f"setting the title of sync PR #{number} failed (exit {code}): {github.last(out)}")

    def required(self, agent: bool = False) -> Set[str]:
        """The checks the default branch's protection requires, bar the CLA's for an agent's PR."""
        if self.required_checks is None:
            self.required_checks = ci.required_checks(self.fork.slug, self.base)
        return ci.counted(self.required_checks, agent)

    def relevant(self, sha: str, agent: bool = False) -> List[Run]:
        return ci.relevant(self.fork.slug, sha, self.required(agent), agent)

    def checks(self, sha: str, agent: bool = False) -> Tuple[str, List[str]]:
        if self.settings["localChecks"]:
            return self.local(sha)
        return self.judge(sha, self.relevant(sha, agent), agent)

    def local(self, sha: str) -> Tuple[str, List[str]]:
        """A commit's checks as the fork's own command on this runner has them, instead of GitHub's runs: started in
        the background when the commit has none yet, and read on a later run. That it runs is posted to GitHub as a
        commit status here, and how it ended by `report`. Sync now runs a failed one again."""
        slug, command = self.fork.slug, str(self.settings["checkCommand"])
        if not command:
            raise Failed("local checks are on without a command: set the fork's check command")
        found = checks.state(slug, sha, command)
        if self.dry:
            return {"passed": "passed", "failed": "failed"}.get(found, "pending"), ["local checks"] * (found == "failed")
        if not found or (found == "failed" and self.force):
            env = {name: value for name, value in os.environ.items() if name != "CI"}  # as a person runs
            try:
                checks.start(slug, sha, command, github.remote_url(slug), env, spawn)
            except (agents.Error, OSError) as error:
                why = str(error).removeprefix("can't start the agent: ")
                raise Failed(f"can't start the local checks of {sha[:7]}: {why}") from None
            self.log(f"local checks started on {sha[:7]}")
            found = "running"
        problem = found == "running" and checks.post(slug, sha, found)
        if problem:
            self.warn(problem)
        return {"running": "pending"}.get(found, found), ["local checks"] * (found == "failed")

    def judge(self, sha: str, runs: List[Run], agent: bool = False) -> Tuple[str, List[str]]:
        """('passed' | 'pending' | 'failed' | 'missing', the names of the checks that failed) for a commit's relevant
        runs, as engine/ci.py judges them."""
        return ci.judge(self.fork.slug, sha, self.first_seen, not agent, required=self.required(agent), runs=runs, clock=now)

    def actions(self) -> None:
        """A fork's Actions stay off until enabled on GitHub: then no check runs, and nothing merges; unless its checks
        are local."""
        slug = self.fork.slug
        if self.settings["localChecks"]:
            return
        jq = r'.workflows[] | "\(.state) \(.name)"'
        code, out = github.gh(slug, "api", "--paginate", f"repos/{slug}/actions/workflows?per_page=100", "--jq", jq, json_out=True)
        if code:
            raise Failed(f"reading the workflows of {slug} failed (exit {code}): {github.last(out)}")
        off = [name for state, _, name in (line.partition(" ") for line in out.splitlines()) if state in OFF]
        if off:
            self.warn(f"GitHub turned off its workflows ({', '.join(off[:3])}): enable Actions on {slug}")


def clear_stale(root: str) -> None:
    """Clones a killed run left behind. Younger ones may be a run still going."""
    for name in os.listdir(root):
        path = os.path.join(root, name)
        try:
            if name.startswith("fork-") and time.time() - os.path.getmtime(path) > STALE:
                shutil.rmtree(path, ignore_errors=True)
        except FileNotFoundError:
            continue  # a run going at the same time removed it first


def report_path() -> str:
    return os.path.join(config.state_dir(), "status.json")


def load_report() -> Dict[str, Any]:
    """The last run's report: an empty one when there is none, or it can't be read or is of another version."""
    try:
        with open(report_path()) as f:
            data = json.load(f)
        if data["version"] == REPORT_VERSION and isinstance(data["forks"], dict):
            return data  # type: ignore[no-any-return]
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return {"version": REPORT_VERSION, "forks": {}}


class Report:
    """What a run says of each fork, saved after each one, so that a run killed later still leaves what it did. The
    last entry of a fork this run leaves out stays; a dry run leaves no report."""

    def __init__(self, dry: bool) -> None:
        self.dry = dry
        self.data = {**load_report(), "startedAt": now().isoformat(), "finishedAt": None}
        self.slug = ""
        self.lines: List[str] = []
        self.warnings: List[str] = []
        self.agent: Optional[Dict[str, Any]] = None

    def begin(self, slug: str) -> None:
        last = self.data["forks"].get(slug)
        agent = last.get("agent") if isinstance(last, dict) else None
        pending = isinstance(agent, dict) and agent.get("force") is True
        self.slug, self.lines, self.warnings = slug, [], []
        self.agent = {"waiting": True, "force": True} if pending else None

    def sync_result(self, job: Job) -> None:
        if job.request_serviced or self.agent is None:
            self.agent = job.agent
        elif job.agent is not None:
            self.agent = {**job.agent, "force": True}

    def add(self, line: str, warning: bool) -> None:
        """A line of the fork being tended, without its name: the report's key says whose it is."""
        prefix = f"{self.slug}: "
        (self.warnings if warning else self.lines).append(line[len(prefix) :] if line.startswith(prefix) else line)

    def save(self, done: bool = False) -> str:
        """Write the report atomically, with the fork being tended; '' or what went wrong."""
        if self.slug:
            self.data["forks"][self.slug] = {"at": now().isoformat(), "lines": self.lines, "warnings": self.warnings, "agent": self.agent}
        if done:
            self.data["finishedAt"] = now().isoformat()
        if self.dry:
            return ""
        try:
            os.makedirs(config.state_dir(), exist_ok=True)
            fd, temp = tempfile.mkstemp(prefix=".status-", dir=config.state_dir())
            with os.fdopen(fd, "w") as f:
                json.dump(self.data, f, indent=2)
                f.write("\n")
            os.replace(temp, report_path())
        except OSError as error:
            return str(error)
        return ""


def clear_review(slug: str, dismiss: bool, say: Callable[[str], object]) -> None:
    """Clear a stopped review or allow a dismissed fork to retry. The caller holds the run lock."""
    with review.lock(slug, review.WAKE_WAIT) as free:
        if not free:
            raise Failed("the review loop is busy")
        state = review.load(slug)
        if not state and not dismiss and seen.dismissal(slug)[0]:
            return  # the loop was already cleared; the forced sync overrides the dismissal
        if not state or state["phase"] != "needs-you":
            raise Failed("no stopped review loop")
        if state.get("run") and not review.finished(state["run"])[0]:
            raise Failed("the agent is still running")
        root = config.work_dir()
        os.makedirs(root, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="fork-", dir=root) as work:
            job = Job(Fork(slug, state["facts"]["parent"]), work, False, say, lambda line: None)
            removed = job.close_review_draft(state, keep=not dismiss)
            if not removed and not dismiss:
                raise Failed(f"{BRANCH} is not the stopped loop's draft")
        if dismiss:
            # A new upstream head is due even when the old one was dismissed in an already serviced slot.
            seen.put(slug, dismissed=state["facts"]["sha"], dismissedClaim="" if removed else state["claim"], serviced="")
        report = Report(dry=False)
        last = report.data["forks"].get(slug)
        if isinstance(last, dict):
            last["agent"] = None
            last["warnings"] = [line for line in last.get("warnings") or [] if not str(line).startswith(review.WARNING)]
            error = report.save(done=True)
            if error:
                raise Failed(f"can't write the report: {error}")
        review.remove_review(slug)
        if removed == "kept":  # the retry's resolver starts again on the same claim, PR and clone
            review.save(slug, review.begin(state["claim"], state["facts"]))
            return
        review.drop(slug)
        agents.forget(slug)


def run_forks(
    slugs: List[str], dry: bool, say: Callable[[str], object], force: bool = False, verbose: bool = False, wait: float = 0
) -> List[str]:
    """Tend each fork once; return a warning for each one that failed. The run never raises. `wait`: seconds to wait for
    a review step that holds a fork's loop (a watcher's wake: the event it brings, a moved head, is the loop's)."""
    warnings: List[str] = []
    report = Report(dry)

    def warn(line: str) -> None:  # said at once: a run killed later still leaves it on record
        line = github.redact(line)
        say(f"WARN {line}")
        warnings.append(line)
        report.add(line, True)

    def tell(line: str) -> None:
        say(github.redact(line))
        report.add(github.redact(line), False)

    if not slugs:
        if not dry:
            review.sweep()  # of the fork switched off last
        return warnings
    answer = github.fork_list(())
    listed = {str(f["slug"]): f for f in answer["forks"]}
    root = config.work_dir()
    try:
        os.makedirs(root, exist_ok=True)
        clear_stale(root)
        if not dry:
            review.sweep()
    except OSError as error:
        for slug in slugs:
            report.begin(slug)
            warn(f"{slug}: can't prepare {root}: {error.strerror or error}")
            report.save()
        report.save(done=True)
        return warnings
    unsaved = ""
    run_at, slot = now(), None
    for slug in sorted(slugs):
        report.begin(slug)
        sync_now = force or report.agent is not None
        entry = listed.get(slug)
        if answer["state"] != "ok":
            warn(f"{slug}: {answer['message']}")
        elif not SLUG.match(slug) or not entry:
            warn(f"{slug}: not one of the forks of {answer['login']}")
        elif entry["archived"]:
            tell(f"{slug}: archived, left alone")
        elif not entry["parent"]:
            warn(f"{slug}: its upstream is unknown (no parent on GitHub)")
        else:
            try:
                if not dry and review.load(slug):  # a reboot or a lost wrapper left the loop where it was
                    review.advance(slug, tell, spawn, lambda: now().timestamp(), wait=wait)
                slot = slot or schedule.slot(run_at)
                with tempfile.TemporaryDirectory(prefix="fork-", dir=root) as work:
                    job = Job(Fork(slug, str(entry["parent"])), work, dry, tell, warn, sync_now, config.settings(), slot, verbose)
                    try:
                        job.tend()
                        if not dry and job.merged:  # a run that couldn't read its PRs leaves the watcher be
                            watch.keep("fork", slug, job.waiting, tell, poll=bool(job.waiting) and bool(job.settings["merge"]))
                    finally:
                        report.sync_result(job)
            except Exception as error:  # noqa: BLE001 -- one fork going wrong never stops the others or the run
                warn(f"{slug}: {type(error).__name__}: {error}")
        unsaved = unsaved or report.save()
    if not dry:
        warnings += update_copies(slugs, say, answer)
    unsaved = unsaved or report.save(done=True)
    if unsaved:
        warnings.append(f"can't write the report: {unsaved}")
        say(f"WARN {warnings[-1]}")
    return warnings


def copies_path() -> str:
    return os.path.join(config.state_dir(), "copies.json")


def log_path() -> str:
    return os.path.join(config.state_dir(), "updates.log")


def load_copies() -> Dict[str, Any]:
    """What the last update step did with each fork's copies on this machine and on the machines listed, and the
    head each fork was brought to: {"heads", "forks", "machines"}; empty when it can't be read."""
    data: Dict[str, Any] = {}
    try:
        with open(copies_path()) as f:
            data = json.load(f)
        if data["version"] != copies.VERSION or not isinstance(data["forks"], dict):
            data = {}
    except (OSError, ValueError, KeyError, TypeError):
        data = {}
    for key in ("heads", "forks", "machines"):
        data[key] = data.get(key) if isinstance(data.get(key), dict) else {}
    return {**data, "version": copies.VERSION}


def change_copies(change: Callable[[Dict[str, Any]], None]) -> None:
    """copies.json read, changed and written whole, one writer at a time."""
    with config.locked("copies.lock"):
        data = load_copies()
        change(data)
        os.makedirs(config.state_dir(), exist_ok=True)
        fd, temp = tempfile.mkstemp(prefix=".copies-", dir=config.state_dir())
        with os.fdopen(fd, "w") as f:
            json.dump(data, f, indent=2)
            f.write("\n")
        os.replace(temp, copies_path())


def folders() -> List[str]:
    """The folders searched for clones: the user's, else the default list."""
    return config.updates()["folders"] or copies.DEFAULT_FOLDERS


def searched() -> List[str]:
    """The folders named as searched: the user's list as they gave it, else the usual places that exist here."""
    chosen = config.updates()["folders"]
    return chosen or [folder for folder in copies.DEFAULT_FOLDERS if os.path.isdir(os.path.expanduser(folder))]


def shown(path: str) -> str:
    """A path as the user would write it, ~ for the home folder."""
    home = os.path.expanduser("~")
    return "~" + path[len(home) :] if path == home or path.startswith(home + os.sep) else path


def copy_parents(slugs: List[str], answer: Optional[Dict[str, Any]] = None) -> Dict[str, str]:
    """Parents of the named forks. A standalone copy listing uses cached jobs when it can."""
    if not slugs:
        return {}
    if answer is None:
        held = load_copies()["heads"]
        cached = {slug: held[slug]["parent"] for slug in slugs
                  if isinstance(held.get(slug), dict) and isinstance(held[slug].get("parent"), str)}
        if len(cached) == len(slugs):
            return cached
        answer = github.fork_list(())
        if answer["state"] != "ok":
            return cached
    on = set(slugs)
    return {fork["slug"]: fork.get("parent") or "" for fork in answer["forks"] if fork["slug"] in on}


def heads(slugs: List[str], answer: Dict[str, Any], warn: Callable[[str], None]) -> Dict[str, Tuple[str, str]]:
    """(default branch, head) of each switched-on, unarchived fork named, one GitHub read each."""
    if answer["state"] != "ok":
        warn(f"updates: {answer['message']}")
        return {}
    listed = {str(f["slug"]): f for f in answer["forks"]}
    found = {}
    for slug in slugs:
        entry = listed.get(slug)
        if not entry or entry["archived"] or not entry["defaultBranch"]:
            continue
        branch = str(entry["defaultBranch"])
        code, out = github.gh(slug, "api", f"repos/{slug}/branches/{quote(branch, safe='/')}", "--jq", ".commit.sha", json_out=True)
        if code or not SHA.match(out.strip()):
            warn(f"{slug}: can't read the head of {branch}: {github.last(out)[:300]}")
            continue
        found[slug] = (branch, out.strip())
    return found


def copy_job(held: Dict[str, Any]) -> Dict[str, Any]:
    tasks = [{"kind": "fork", "slug": slug, "branch": head["branch"], "head": head["head"],
              "parent": head.get("parent", ""), "command": config.update_command(slug)}
             for slug, head in held.items() if isinstance(head, dict)]
    return {"version": copies.VERSION, "folders": folders(), "tasks": tasks}


def job() -> Dict[str, Any]:
    """The switched-on forks' heads and parents from the last run, plus settings. Reads no GitHub."""
    held, on = load_copies()["heads"], set(config.enabled_slugs())
    return copy_job({slug: head for slug, head in sorted(held.items()) if slug in on})


def counted(forks: Dict[str, Any]) -> str:
    """The copies of a result in a few words: "1 copy updated", "2 copies current, 1 left alone"."""
    states: Dict[str, int] = {}
    for result in forks.values():
        for copy in result.get("copies") or []:
            states[copy["state"]] = states.get(copy["state"], 0) + 1
    parts = [(states[state], state.replace("-", " ")) for state in COPY_STATES if state in states]
    if not parts:
        return "no copies of the forks"
    first = f"{parts[0][0]} {'copy' if parts[0][0] == 1 else 'copies'} {parts[0][1]}"
    return ", ".join([first] + [f"{count} {state}" for count, state in parts[1:]])


def tell_copies(results: Dict[str, Any], say: Callable[[str], object], warn: Callable[[str], None], where: str = "") -> None:
    """One line said for each copy that changed or was left alone, a warning for each that failed; `where` names
    another machine."""
    for slug, result in results["forks"].items():
        for copy in result["copies"]:
            at = f"{where}:{copy['path']}" if where else shown(copy["path"])
            if copy["state"] == "updated":
                parent = copy.get("switchedFrom")
                say(github.redact(f"{slug}: updated {at}" + (f", switched from {parent}" if parent else "")))
            elif copy["state"] == "left-alone":
                say(github.redact(f"{slug}: left alone {at}: {copy['reason']}"))
            elif copy["state"] == "failed":
                warn(f"{slug}: failed {at}: {copy['reason']}")
            if copy["command"] not in (None, "ok"):
                warn(f"{slug}: {at}: {copy['command']}")


def update_copies(slugs: List[str], say: Callable[[str], object], answer: Optional[Dict[str, Any]] = None) -> List[str]:
    """The run's last step: the heads of the forks named read and recorded, this machine's copies brought to them,
    then the machines listed pushed to. One line said for each copy that changed or was left alone, a warning for each
    that failed. Never raises."""
    warnings: List[str] = []

    def warn(line: str) -> None:
        line = github.redact(line)
        say(f"WARN {line}")
        warnings.append(line)

    try:
        if not slugs or not config.updates()["enabled"]:
            return warnings
        answer = answer if answer is not None else github.fork_list(())
        parents = copy_parents(slugs, answer)
        found = copies.find(folders(), slugs, parents)
        needed = {c["fork"] for c in found} | (set(slugs) if config.updates()["machines"] else set())

        def warn_needed(line: str) -> None:  # a head nothing here or listed waits on is read for plugin machines quietly
            if any(line.startswith(f"{slug}: ") for slug in needed) or (line.startswith("updates: ") and needed):
                warn(line)

        held = {slug: {"branch": branch, "head": head, "parent": parents.get(slug, "")}
                for slug, (branch, head) in heads(slugs, answer, warn_needed).items()}
        os.makedirs(config.state_dir(), exist_ok=True)
        results = copies.run(copy_job(held), log_path(), found)
        tell_copies(results, say, warn)
        on = set(config.enabled_slugs())

        def record(data: Dict[str, Any]) -> None:
            for slug in slugs:
                data["forks"].pop(slug, None)  # a fork without a copy here any more shows none
            data["forks"].update(results["forks"])
            data["heads"].update(held)
            data["heads"] = {slug: head for slug, head in data["heads"].items() if slug in on}

        change_copies(record)
        push(say, warn)
    except Exception as error:  # noqa: BLE001 -- the copies going wrong never stops the run
        warn(f"updates: {type(error).__name__}: {error}")
    return warnings


PUSH_TIMEOUT = 20 * 60  # seconds a listed machine has to update its copies


def due(listed: List[str], heads_: Dict[str, Any], records: Dict[str, Any]) -> List[str]:
    """The machines listed that a run pushes to: none while no head is known; else each never reached, unreachable
    or failed the last time, a copy there included, or whose last push used a different head or parent. A copy left
    alone waits for a changed job. A record of another shape is a failed push."""
    if not heads_:
        return []
    found = []
    for target in listed:
        record = records.get(target)
        if not isinstance(record, dict) or not well_formed(record.get("forks")):
            found.append(target)
            continue
        got = record["forks"]
        moved = any(slug not in got or got[slug]["head"] != head.get("head")
                    or got[slug].get("parent", "") != head.get("parent", "") for slug, head in heads_.items())
        failed = any(copy["state"] == "failed" for fork in got.values() for copy in fork["copies"])
        if record.get("reached") is not True or record.get("error") or moved or failed:
            found.append(target)
    return found


COPY_STATES = ("updated", "current", "left-alone", "failed")


def well_formed(forks: Any) -> bool:
    """Whether forks another machine answered have the shape `engine/copies.py` prints, so reading them can't fail."""
    def copy_ok(copy: Any) -> bool:
        return (isinstance(copy, dict) and copy.get("state") in COPY_STATES
                and all(isinstance(copy.get(key), str) for key in ("path", "kind", "reason"))
                and "command" in copy and (copy["command"] is None or isinstance(copy["command"], str)))  # fmt: skip

    return isinstance(forks, dict) and all(
        isinstance(slug, str) and isinstance(fork, dict) and isinstance(fork.get("head"), str)
        and isinstance(fork.get("copies"), list) and all(copy_ok(copy) for copy in fork["copies"])
        for slug, fork in forks.items())  # fmt: skip


def push(say: Callable[[str], object], warn: Callable[[str], None]) -> None:
    """The job pushed to each listed machine that is due, one at a time."""
    work = job()
    if not work["tasks"]:
        return
    listed = [m["target"] for m in config.updates()["machines"] if runner.valid(m["target"])]
    heads_ = {task["slug"]: task for task in work["tasks"]}
    for target in due(listed, heads_, load_copies()["machines"]):
        push_to(target, work, say, warn)


def push_to(target: str, work: Dict[str, Any], say: Callable[[str], object], warn: Callable[[str], None]) -> None:
    """`engine/copies.py` run there on stdin with the job as its one argument, what it did recorded and said."""
    with open(copies.__file__, "rb") as f:
        script = f.read()
    code, out = runner.ssh(target, f"python3 - {shlex.quote(json.dumps(work))}", script, timeout=PUSH_TIMEOUT)
    at = now().isoformat(timespec="seconds")
    results = None
    if code == 0:
        lines = [line for line in out.splitlines() if line.startswith("{")]
        try:
            results = json.loads(lines[0]) if lines else None
        except ValueError:
            pass
    error = "" if isinstance(results, dict) and well_formed(results.get("forks")) else (
        f"{github.last(out.strip())[:300] or 'no answer'}" if code else "its answer can't be read")
    reached = code != runner.UNREACHABLE

    def record(data: Dict[str, Any]) -> None:
        before = data["machines"].get(target)
        before = before if isinstance(before, dict) else {}
        held = {"at": at, "reached": reached, "error": "" if not reached else error,
                "forks": results["forks"] if not error else before["forks"] if well_formed(before.get("forks")) else {},
                "lastReached": at if reached else before.get("lastReached")}
        if not reached:
            held["unreachableSince"] = before.get("unreachableSince") if before.get("reached") is False else at
        data["machines"][target] = held

    change_copies(record)
    if not reached:
        warn(f"{target} unreachable, retried next run")
    elif error:
        warn(f"{target}: {error}")
    else:
        said = results.get("log") if isinstance(results, dict) else ""
        if isinstance(said, str) and said:
            with open(log_path(), "a") as f:
                f.write(f"==== {target}\n{said}")
        say(github.redact(f"{target}: {counted(results['forks'])}"))
        tell_copies(results, lambda line: None, warn, target)


def pull(target: str, say: Callable[[str], object]) -> None:
    """On a machine whose runner is another one: the runner's job, as `updates show --json` says it there, done with
    this machine's copies and recorded here. Raises runner.Error when the runner can't say it, changing nothing."""
    code, out = runner.call(target, ["updates", "show", "--json"])
    try:
        work = json.loads(out) if not code else None
        tasks = [task for task in work["tasks"] if isinstance(task, dict) and task.get("kind") == "fork"
                 and isinstance(task.get("slug"), str) and isinstance(task.get("branch"), str)
                 and isinstance(task.get("command", ""), str) and SHA.fullmatch(str(task.get("head")))]  # fmt: skip
        chosen = [folder for folder in work["folders"] if isinstance(folder, str) and not config.folder_problem(folder)]
        enabled = work["enabled"] is True
    except (ValueError, KeyError, TypeError):
        raise runner.Error(f"{target}: {github.redact(github.last(out.strip()))[:300] or 'no job'}") from None
    if not enabled:
        say(f"updates are off on {target}")
        return
    os.makedirs(config.state_dir(), exist_ok=True)
    results = copies.run({"version": copies.VERSION, "folders": chosen, "tasks": tasks}, log_path())

    def record(data: Dict[str, Any]) -> None:
        data["forks"] = results["forks"]  # the runner's switched-on forks, as it said them

    change_copies(record)
    tell_copies(results, say, lambda line: say(f"WARN {github.redact(line)}"))
    say(counted(results["forks"]))

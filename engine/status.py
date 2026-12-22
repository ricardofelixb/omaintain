"""`status --json`: for each fork how far behind upstream it is; for each switched-on fork also its open sync PR and
the state of its checks, what its last run said, and what needs the user.

GitHub is read when asked: one read of every fork's tips, then one PR list and one checks read per switched-on fork,
up to PARALLEL forks at a time. How far behind a fork is gets counted by a compare only when its tip or upstream's
moved since the last count, which `Behind` keeps. A read that fails leaves its field null. The checks that count are the ones a sync run
counts, so the panel and the merge agree. The pure parts take plain data, so that tests feed them JSON."""

from __future__ import annotations

import datetime
import json
import os
import re
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote

from engine import agents, changelog, checks, config, github, review, seen, sync

PARALLEL = 6
STUCK = re.compile(r"^upstream sync conflicts in .*: the agent didn't resolve them")  # see sync.Job.resolve
NO_AGENT = re.compile(r"^upstream sync conflicts in .*: no agent is installed")
BY_HAND = re.compile(r"^upstream sync conflicts in .*: resolve them by hand")  # the fork's agent is off
# a run's warning the PR's live checks say better: they failed, or didn't run
CHECKS_FAILED = re.compile(r"^sync PR #\d+( checks failed|: no checks ran|: its required checks didn't all run)")


def standing(warning: str) -> bool:
    """A fork's warning that says it waits for its owner, as every run says until they act: no failure of the run."""
    said = warning.split(": ", 1)[-1]
    return said.startswith(review.WARNING) or any(p.match(said) for p in (STUCK, NO_AGENT, BY_HAND, CHECKS_FAILED))


def behind(slug: str, branch: str, parent: str, theirs: Optional[str] = None) -> Optional[int]:
    """How many commits upstream's default branch (theirs, read when not given) has that the fork's lacks; None when
    GitHub can't say, as when a compare across a large gap times out."""
    if theirs is None:
        code, out = github.gh(parent, "api", f"repos/{parent}", "--jq", ".default_branch")
        if code or not out.strip():
            return None
        theirs = out.strip()
    head = quote(f"{parent.split('/')[0]}:{theirs}", safe="/:")
    code, out = github.gh(slug, "api", f"repos/{slug}/compare/{quote(branch, safe='/')}...{head}", "--jq", ".ahead_by")
    return int(out) if code == 0 and out.strip().isdigit() else None


def behind_path() -> str:
    return os.path.join(config.state_dir(), "behind.json")


class Behind:
    """How far behind each fork is, counted again only when its tip or upstream's moved: a count is kept with the two
    tips it was made at. Without tips, as when their read fails, every fork is compared."""

    def __init__(self, tips: Dict[str, Tuple[str, str, str]]) -> None:
        self.tips = tips
        try:
            with open(behind_path()) as f:
                held = json.load(f)
            self.held: Dict[str, Any] = held if isinstance(held, dict) else {}
        except (OSError, ValueError):
            self.held = {}
        self.counted: Dict[str, Dict[str, Any]] = {}

    def of(self, fork: Dict[str, Any]) -> Optional[int]:
        slug, parent, branch = str(fork["slug"]), str(fork["parent"]), str(fork["defaultBranch"])
        if not parent or not branch or fork["archived"]:
            return None
        if slug not in self.tips:
            return behind(slug, branch, parent)
        ours, theirs, upstream = self.tips[slug]
        held = self.held.get(slug)
        if isinstance(held, dict) and (held.get("ours"), held.get("upstream")) == (ours, upstream):
            count = held.get("behind")
            if isinstance(count, int) and not isinstance(count, bool):
                return count
        count = behind(slug, branch, parent, theirs)
        if count is not None:
            self.counted[slug] = {"ours": ours, "upstream": upstream, "behind": count}
        return count

    def save(self) -> None:
        """Keep the new counts; a count that can't be kept is only made again next time."""
        if not self.counted:
            return
        try:
            with seen.locked(behind_path()):
                try:
                    with open(behind_path()) as f:
                        held = json.load(f)
                except (OSError, ValueError):
                    held = {}
                kept = {slug: count for slug, count in held.items() if slug in self.tips} if isinstance(held, dict) else {}
                seen.write(behind_path(), {**kept, **self.counted})
        except OSError:
            pass


def observe(slug: str, sha: str) -> datetime.datetime:
    """When a run first saw the sync branch at sha, else when this read did: the grace period runs from there."""
    try:
        return seen.observe(slug, sha, sync.now())
    except OSError:
        return sync.now()


def pull_request(job: sync.Job) -> Optional[Dict[str, Any]]:
    """The open sync PR with its head commit and the state of its checks (passed, or ready when passed with the merge
    setting off, failed, pending, missing when checks the fork has didn't run, with what turns them on, none
    without any that count, or unknown when GitHub can't say); None when there is none
    or the list can't be read. An agent's PR, one with a claim among its commits, is judged by the agent's rules."""
    try:
        prs = job.prs()
    except sync.Failed:
        return None
    if not prs:
        return None
    pr = prs[0]
    observe(job.fork.slug, pr.head)  # first seen when read, not when judge happens to ask: it may not
    try:
        agent = job.carries_claim(pr.head)
        if agent is None:  # which rules apply is unknown
            raise sync.Failed("can't tell if the PR is an agent's")
        local = bool(job.settings["localChecks"])  # then the fork's own command says, as the dry job only reads it
        runs = [] if local else job.relevant(pr.head, agent)
        # empty runs too: the grace period of a new push is judge's to give
        state, failed = job.checks(pr.head) if local else job.judge(pr.head, runs, agent)
    except sync.Failed:
        return {"number": pr.number, "url": pr.url, "draft": pr.draft, "head": pr.head, "checks": "unknown", "failed": []}
    shown = "none" if state == "passed" and not runs and not local else state  # missing: checks the fork has didn't run
    if shown == "passed" and not job.settings["merge"]:
        shown = "ready"  # passed, and the user's to merge
    found = {"number": pr.number, "url": pr.url, "draft": pr.draft, "head": pr.head, "checks": shown, "failed": failed}
    return {**found, "fix": sync.missing_fix(job.fork.slug)} if shown == "missing" else found


def last_run(report: Dict[str, Any], slug: str) -> Optional[Dict[str, Any]]:
    entry = report.get("forks", {}).get(slug)
    if not isinstance(entry, dict) or not isinstance(entry.get("at"), str):
        return None
    lines, warnings = entry.get("lines"), entry.get("warnings")
    return {
        "at": entry["at"],
        "lines": [str(line) for line in lines] if isinstance(lines, list) else [],
        "warnings": [str(line) for line in warnings] if isinstance(warnings, list) else [],
    }


def agent_of(report: Dict[str, Any], slug: str) -> Optional[Dict[str, Any]]:
    """The agent working on the fork's claimed conflict as the last run saw it: since when, its log on this machine
    and whether it still has its time. None when there is none, or it has pushed its merge."""
    entry = report.get("forks", {}).get(slug)
    seen_agent = entry.get("agent") if isinstance(entry, dict) else None
    if isinstance(seen_agent, dict) and seen_agent.get("waiting") is True:
        return {"waiting": True}
    if not isinstance(seen_agent, dict) or not seen_agent.get("claim") or not isinstance(seen_agent.get("since"), str):
        return None
    try:
        since = datetime.datetime.fromisoformat(seen_agent["since"])
    except ValueError:
        return None
    log = seen_agent.get("log")
    working = (sync.now() - since).total_seconds() < sync.CLAIM_WAIT
    loop = review.load(slug) if working else None
    if loop and loop["claim"] == seen_agent.get("head"):
        working = loop["phase"] == "resolving" and not review.finished(loop.get("run") or {})[0]
    return {"since": seen_agent["since"], "log": log if isinstance(log, str) else "", "working": working}


def review_of(slug: str) -> Optional[Dict[str, Any]]:
    """The review loop of the fork's claimed conflict on this machine, None when it runs none."""
    state = review.load(slug)
    if not state:
        return None
    findings = state.get("findings")
    run = state.get("run") if isinstance(state.get("run"), dict) else {}
    log = run.get("log") or review.run_files(slug, "", 0)[0]  # a loop between runs has its log too
    return {
        "phase": state["phase"], "round": state.get("round"),
        "reason": review.words(state) if state["phase"] == "needs-you" else "",
        "findings": findings if isinstance(findings, str) else "", "log": log if isinstance(log, str) else "",
        **({"waiting": True} if state.get("waiting") else {}),
    }  # fmt: skip


def needs_you(
    pr: Optional[Dict[str, Any]], last: Optional[Dict[str, Any]], loop: Optional[Dict[str, Any]] = None
) -> List[Dict[str, str]]:
    """What the user must look at: the PR's failed checks as they are now, the review loop that stopped, and the last
    run's other warnings. The run's own words about failed checks are dropped while the PR is known, and about the
    review while the loop is: their live state says if they still hold."""
    found = []
    if pr and pr["checks"] == "failed":
        found.append({"kind": "checks-failed", "text": f"sync PR #{pr['number']} checks failed: {', '.join(pr['failed'])}"})
    if pr and pr["checks"] == "missing":
        found.append({"kind": "checks-missing", "text": f"sync PR #{pr['number']}: its checks didn't run: {pr['fix']}"})
    if loop and loop["phase"] == "needs-you":
        found.append({"kind": "review", "text": review.WARNING + loop["reason"]})
    for warning in last["warnings"] if last else []:
        if loop and warning.startswith(review.WARNING):
            continue
        if pr is None or not CHECKS_FAILED.match(warning):
            kinds = ((STUCK, "agent-stuck"), (NO_AGENT, "no-agent"), (BY_HAND, "conflict"))
            kind = next((name for pattern, name in kinds if pattern.match(warning)), "warning")
            found.append({"kind": kind, "text": warning})
    return found


def fork_state(fork: Dict[str, Any], report: Dict[str, Any], copies: Optional[Dict[str, Any]] = None,
               counts: Optional[Behind] = None) -> Dict[str, Any]:
    """What GitHub and the last run say of one switched-on fork, and what became of its copies on this machine."""
    slug, parent, branch = str(fork["slug"]), str(fork["parent"]), str(fork["defaultBranch"])
    away, pr = (counts or Behind({})).of(fork), None
    if parent and branch and not fork["archived"]:
        job = sync.Job(sync.Fork(slug, parent), "", True, lambda line: None, lambda line: None, settings=config.settings())
        job.base = branch
        job.first_seen = lambda sha: observe(slug, sha)  # a read only looks: it keeps its own notes
        pr = pull_request(job)
    last, loop, own = last_run(report, slug), review_of(slug), config.fork_options(slug)
    return {
        "behind": away, "pr": pr, "lastRun": last, "agent": agent_of(report, slug), "review": loop,
        "lastLog": "" if loop else agents.last_log(slug),  # of a loop that is over, kept a while to be read
        "needsYou": needs_you(pr, last, loop), "updateCommand": config.update_command(slug),
        **own, "check": checks.latest(slug, own["checkCommand"]) if own["localChecks"] else None,
        "copies": (copies or {}).get(slug),  # left alone or a failed command shows, but needs no one: the fork is fine
        "changelog": changelog.shown(slug),  # what its last sync brought in from upstream
    }  # fmt: skip


def off_state(fork: Dict[str, Any], counts: Optional[Behind] = None) -> Dict[str, Any]:
    """A switched-off fork: only how far behind upstream it is, so the list shows which ones are worth switching on."""
    return {"behind": (counts or Behind({})).of(fork)}


def build(answer: Dict[str, Any], report: Dict[str, Any]) -> Dict[str, Any]:
    """`forks --json` with the state of each switched-on fork and how far behind each other fork is, how many things
    need the user, and what is chosen for all forks."""
    held = sync.load_copies()["forks"]
    counts = Behind(github.heads([str(fork["slug"]) for fork in answer["forks"] if fork["parent"] and not fork["archived"]]))

    def state(fork: Dict[str, Any]) -> Dict[str, Any]:
        return fork_state(fork, report, held, counts) if fork["enabled"] else off_state(fork, counts)

    with ThreadPoolExecutor(PARALLEL) as pool:
        states = dict(zip((str(fork["slug"]) for fork in answer["forks"]), pool.map(state, answer["forks"])))
    counts.save()
    forks = [{"review": None, **fork, **states[str(fork["slug"])]} for fork in answer["forks"]]
    total = sum(len(state.get("needsYou", [])) for state in states.values())
    chosen = {"schedule": config.schedule(), "settings": config.settings()} if answer["state"] == "ok" else {}
    updates = {**config.updates(), "searched": sync.searched()} if answer["state"] == "ok" else {}
    if updates:  # each machine kept updated over ssh with what its last push did, null before the first
        records = sync.load_copies()["machines"]
        updates["machines"] = [{**machine, "record": records.get(machine["target"])} for machine in updates["machines"]]
    return {**answer, "forks": forks, "needsYouTotal": total, **chosen, **({"updates": updates} if updates else {})}


def line(fork: Dict[str, Any]) -> str:
    """One switched-on fork's state in a line, for a terminal."""
    away = "behind: unknown" if fork["behind"] is None else ("up to date" if not fork["behind"] else f"{fork['behind']} behind")
    pr = fork["pr"]
    request = f"PR #{pr['number']} checks {pr['checks']}" if pr else "no PR"
    needs = f", {len(fork['needsYou'])} need you" if fork["needsYou"] else ""
    return f"{fork['slug']}  {away}, {request}{needs}"

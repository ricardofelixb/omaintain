"""The review loop: after the resolver pushes its merge, a second agent reviews it; its findings go back to the
resolver until the review is clean, the resolver's 20 starts run out, or something fails and needs the user. `step` is
the state machine, pure; `advance` gathers what it needs, under a lock per fork, and does what it says."""

import contextlib
import datetime
import fcntl
import json
import os
import re
import shlex
import stat
import subprocess
import time
from typing import Any, Callable, ContextManager, Dict, Iterator, List, Optional, Tuple

from engine import agents, config, github, notify, pr as pr_fmt

BRANCH = "sync/upstream"
# the subjects of the commits that hand the branch to an agent: for upstream's conflicts, and for the failing checks of
# its PR (sync.CLAIM and sync.CLAIM_CI, which imports this module)
CLAIMS = ("Claim: an agent resolves the conflicts with upstream ", "Claim: an agent fixes failing checks on ")
CLAIM_WAIT = 6 * 3600  # seconds a run has before it needs the user; sync.CLAIM_WAIT, which imports this module
WAKE_WAIT = 600  # seconds an exit wake waits for the step that holds the loop's lock
FINDINGS_MAX = 8000  # characters of findings kept
LAUNCHES = 20  # resolver runs a loop gets, a run started again included, before it needs the user
VERDICT = re.compile(r"^\W*VERDICT:\s*(clean|findings)\b", re.IGNORECASE)
BLOCKED = re.compile(r"^\W*BLOCKED:", re.IGNORECASE)
BLOCKED_REASON = "the reviewer could not finish"
FINDINGS = "\n\n# Review findings (round "
FIX = (
    "Fix each finding and push to `sync/upstream`, or, where a finding is wrong, push nothing for it. Then write the "
    "reply file named below: for each finding, the commit that fixes it or why the merge is right as it is. The "
    "reviewer reads it with the merge again, also when you pushed nothing."
)
FIRST = (
    "No reviewer has seen your merge yet. Push it to `sync/upstream`, or, where the branch already holds the right merge "
    "and you push nothing, write why in the reply file named below: the reviewer reads it with the branch as it is."
)
AGAIN = "Your last run ended with neither a push nor the reply file: do one or the other, as said above."
UNAUDITED = (
    "Your last run ended without a self-audit. Audit your diff now (correctness, leftovers, scope, missing tests), "
    "fix and push what you find, and write your audit to the file named by `$OMAINTAIN_AUDIT`."
)
CONVENTIONS = (
    "The fork keeps a `docs/fork.md` inventory: every entry on the default branch must still be present after the "
    "merge and still true; a hook or fork-owned file that disappeared is a finding."
)
WARNING = "the review of the agent's merge needs you: "
REASONS = {
    "limit": f"still going after {LAUNCHES} rounds",
    "cap": "the reviewer still had findings",  # a loop from when the rounds were a setting
    "no-verdict": "the reviewer gave no verdict",
    "blocked": BLOCKED_REASON,
    "failed": "the agent failed or never started",
    "quota": "the agent hit its usage limit",  # its detail, the harness's own words, says it all
    "no-push": "the agent stopped without pushing",  # a loop from when a run that ended well could stop it
    "overrun": "an agent ran over 6 hours",
    "moved": "the branch moved during the review",
}
NUMBERED = re.compile(r"^[*_]*\d+[.)]", re.M)
ACTIVE = ("claimed", "resolving", "reviewing")  # the phases in which the loop still runs
WATCHED = ACTIVE + ("clean",)  # the phases a step moves on; a clean one until its PR merges
TRUSTED = ("OWNER", "MEMBER", "COLLABORATOR")
MARK = re.compile(r"<!-- omaintain review: (clean|needs-you) claim ([0-9a-f]{40})(?: ([0-9a-f]{40}))? -->")
ENTRY = agents.ENTRY


def begin(claim: str, facts: Dict[str, Any]) -> Dict[str, Any]:
    """A new loop for the claim: its first step starts the resolver. `facts` are the conflict's, for the prompts:
    base, theirs, sha, files, parent, pr."""
    return {
        "claim": claim, "phase": "claimed", "round": 0, "base": claim, "reviewed": "",
        "findings": "", "reason": "", "detail": "", "facts": dict(facts), "run": None,
    }  # fmt: skip


def verdict(text: Optional[str], limit: Optional[int] = FINDINGS_MAX) -> Tuple[Optional[str], str]:
    """Honor a blocker anywhere in the file; otherwise take the first verdict and its findings, cut at `limit`."""
    lines = (text or "").splitlines()
    if any(BLOCKED.match(line) for line in lines):
        return "blocked", ""
    for index, line in enumerate(lines):
        match = VERDICT.match(line)
        if match:
            return match.group(1).lower(), "\n".join(lines[index + 1 :]).strip()[:limit]
    return None, ""


def words(state: Dict[str, Any]) -> str:
    """Why the fork needs the user, in words."""
    reason = state.get("reason", "")
    said = disagree(state.get("findings", "")) if reason == "disagree" else REASONS.get(reason, "the review needs you")
    if reason == "quota" and state.get("detail"):
        return state["detail"]
    return f"{said}: {state['detail']}" if state.get("detail") else said


def disagree(findings: str) -> str:
    """Why a loop stops when the reviewer repeats its findings on a head the agent left as it was."""
    count = max(1, len(NUMBERED.findall(findings)))
    return f"the agent and the reviewer disagree on {count} finding{'' if count == 1 else 's'}"


def run(role: str, now: float) -> Dict[str, Any]:
    return {"role": role, "started": now}


def mark(kind: str, claim: str, sha: str = "") -> str:
    """The hidden line in the loop's PR comments that tells every machine how the review of a claim ended:
    `clean <sha>` lets that head merge; `needs-you` hands the PR to the user, whose ready then merges it."""
    return f"<!-- {config.NAME} review: {kind} claim {claim}{f' {sha}' if sha else ''} -->"


def last_mark(said: List[Tuple[str, str]], claim: str) -> Tuple[str, str]:
    """(kind, sha) of the claim's last mark in the PR's comments by the repo's owner or collaborators, ("", "") for
    none: anyone may comment on a public repo's PR, and only they may approve its head; an earlier claim's review
    says nothing of this one."""
    found = ("", "")
    for association, body in said:
        if association not in TRUSTED:
            continue
        for kind, of, sha in MARK.findall(body):
            if of == claim:
                found = (kind, sha)
    return found


def clean_text(state: Dict[str, Any]) -> str:
    return (
        f"The review of {state['reviewed']} is clean (round {state['round']}): this PR merges "
        f"once its checks pass.\n\n{mark('clean', state['claim'], state['reviewed'])}"
    )


REVIEWED = re.compile(r"^Reviewed by .* in \d+ rounds?: clean\.[ \t\r]*$\n?", re.M)


def review_line(who: Dict[str, str], rounds: int) -> str:
    """The PR's one line on its review: the reviewer's harness, model and effort (the last two when set) and the
    launches the loop took. `who` is {"name", "model", "effort"}."""
    name = " ".join(part for part in (who.get("name"), who.get("model")) if part)
    parts = [name, *([f"{who['effort']} effort"] if who.get("effort") else []), f"in {rounds} round{'' if rounds == 1 else 's'}"]
    return f"Reviewed by {', '.join(parts)}: clean."


def who_of(preset: agents.Preset) -> Dict[str, str]:
    return {"name": preset.name, "model": preset.model, "effort": preset.effort}


def who_from_label(label: str) -> Optional[Dict[str, str]]:
    """The reviewer a run's `agent` label (agents.label) names, for a loop saved before its reviewer was kept."""
    found = re.fullmatch(r"(.+) \((.*), (.*)\)", label or "")
    if not found:
        return None
    model, effort = (None if part.startswith("default ") else part for part in found.group(2, 3))
    return {"name": found.group(1), "model": model or "", "effort": effort or ""}


def with_review_line(body: str, line: str) -> str:
    """The PR body with `line` at its end, in place of an earlier review line."""
    return REVIEWED.sub("", body).rstrip() + "\n\n" + line + "\n"


def needs_text(state: Dict[str, Any]) -> str:
    text = f"The review loop stopped and needs you: {words(state)}."
    if state.get("findings"):
        text += f"\n\nOpen findings:\n\n{state['findings']}"
    return f"{text}\n\n{mark('needs-you', state['claim'])}"


def step(state: Dict[str, Any], seen: Dict[str, Any], now: float) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """The next state and what to do, from what the engine saw: whether the current run is done, its exit code, the
    branch's head on GitHub, the verdict file's text and the resolver's reply. The state given is left as it is. What
    the engine does on GitHub is taken as done (`told`, `marked`, `readied`); it says otherwise when it failed, and the
    next step does it again."""
    state = dict(state)
    phase = state["phase"]

    def needs_you(reason: str, detail: str = "") -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
        # a PR the loop may have readied goes back to draft first, whatever its ready request said
        drafting = bool(state.get("phase") == "clean" or state.get("readied") or state.get("drafting"))
        state.update(phase="needs-you", reason=reason, detail=detail, told=True, readied=False, drafting=drafting)
        undo = [{"do": "draft-pr"}] if drafting else []
        return state, undo + [{"do": "comment", "text": needs_text(state), "key": "told"}]

    def resolver() -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
        launched = state.get("launches", state["round"])  # a loop saved before the count: its rounds
        if launched >= LAUNCHES:
            return needs_you("limit")
        state.update(launches=launched + 1, run=run("resolver", now))
        return state, [{"do": "start-resolver"}]

    def resume() -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
        state.pop("retry", None)  # the usage limit reset: the run it stopped starts again, without the owner's Retry
        if (state.get("run") or {}).get("role") != "reviewer":
            state["phase"] = "resolving"
            started, actions = resolver()
            return started, [{**action, "reset": True} if action["do"] == "start-resolver" else action for action in actions]
        launched = state.get("launches", state["round"])
        if launched >= LAUNCHES:
            return needs_you("limit")
        state.update(phase="reviewing", launches=launched + 1, run=run("reviewer", now))
        return state, [{"do": "start-reviewer"}]

    if phase == "needs-you" and state.get("reason") == "quota" and now >= state.get("retry", now):
        return resume()
    if phase == "claimed":
        state.update(phase="resolving", round=1, base=state["claim"], launches=1, run=run("resolver", now))
        return state, [{"do": "start-resolver"}]
    if phase == "needs-you" and (state.get("drafting") or state.get("told") is False):
        actions = [{"do": "draft-pr"}] if state.get("drafting") else []
        if state.get("told") is False:
            actions.append({"do": "comment", "text": needs_text(state), "key": "told"})
        state["told"] = True
        return state, actions
    if phase == "clean":
        return settled(state, seen.get("head"), needs_you)
    if phase not in ("resolving", "reviewing"):
        return state, [{"do": "none"}]
    started = (state.get("run") or {}).get("started", now)
    if not seen.get("done"):
        if now - started < CLAIM_WAIT:
            return state, [{"do": "none"}]
        return needs_you("overrun" if phase == "resolving" else "no-verdict")
    limit = agents.quota(seen.get("log") or "") if seen.get("code") != 0 else ""
    if limit:  # retried on the first step past the reset; the next one when the harness doesn't say when
        ended = datetime.datetime.fromtimestamp(seen.get("ended") or now, datetime.timezone.utc)  # a wake can come late
        reset = agents.resets(seen["log"], ended)
        retry = reset.timestamp() if reset else ended.timestamp() + 60
        if retry <= now:
            return resume()
        stopped = needs_you("quota", limit)
        state["retry"] = retry
        return stopped
    head = seen.get("head")
    if not head:  # GitHub can't say: the next step looks again
        return state, [{"do": "none"}]
    if phase == "resolving":
        reply = (seen.get("reply") or "").strip()
        # a reply without a push, from a run that ended well, is a judgment for the reviewer: the merge is right as it is
        answered = seen.get("code") == 0 and bool(reply)
        if seen.get("code") != 0:  # it crashed or never started, whatever it pushed first: a failure for the user
            return needs_you("failed")
        if head == state["base"] and not answered:
            state["again"] = True  # it ended well, with nothing to review: once more
            return resolver()
        state.pop("again", None)
        audit = (seen.get("audit") or "").strip()
        if not state.get("reviewed") and not state.get("unaudited") and not audit:
            state["unaudited"] = True  # once, before the first review: its rules want its own look at the diff first
            return resolver()
        state.pop("unaudited", None)
        state.update(phase="reviewing", reviewed=head, answer=reply[:FINDINGS_MAX], audit=audit[:FINDINGS_MAX])
        state["run"] = run("reviewer", now)
        return state, [{"do": "start-reviewer"}]
    if head != state["reviewed"]:
        return needs_you("moved")
    kind, findings = verdict(seen.get("verdict"))
    if kind == "clean":
        saved = who_from_label((state.get("run") or {}).get("agent", ""))  # the run is cleared next: who ran it stays
        state.update(phase="clean", run=None, marked=False, readied=False, lined=False, reviewer=state.get("reviewer") or saved)
        return settled(state, head, needs_you)
    if kind == "blocked":
        return needs_you("blocked")
    if kind is None:
        return needs_you("no-verdict")
    state["findings"] = findings
    if state["round"] > 1 and head == state["base"]:  # the resolver answered without a push, and the reviewer holds
        return needs_you("disagree")
    state.update(phase="resolving", round=state["round"] + 1, base=head)
    return resolver()


def settled(state: Dict[str, Any], head: Optional[str], needs_you: Callable[..., Any]) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """A clean review stays watched until the PR merges: the mark that approves its head first, then the ready, each
    until it took; a push after the review puts the PR back to draft for the user."""
    if not head:
        return state, [{"do": "none"}]
    if head != state["reviewed"]:
        return needs_you("moved")
    actions: List[Dict[str, Any]] = []
    if not state.get("marked"):
        actions.append({"do": "comment", "text": clean_text(state), "key": "marked"})
    if not state.get("lined"):
        actions.append({"do": "review-line"})  # before the ready: a PR readied without it could merge before a retry
    if not state.get("readied"):
        actions.append({"do": "ready-pr"})
    state.update(marked=True, readied=True, lined=True)
    return state, actions or [{"do": "none"}]


def with_findings(prompt: str, round_: int, findings: str, reply_path: str = "", again: bool = False,
                  audit: bool = False) -> str:  # fmt: skip
    """The resolver's prompt for a round: the first round's, with this round's findings, if any yet, instead of earlier
    ones, the file its answer goes to, and, `again`, that its last run left neither a push nor an answer, or, `audit`,
    no self-audit."""
    head = prompt.split(FINDINGS, 1)[0].rstrip()
    reply = f"Reply file: {reply_path}\n\n" if reply_path else ""
    note = f"{AGAIN}\n\n" if again else f"{UNAUDITED}\n\n" if audit else ""
    return f"{head}{FINDINGS}{round_})\n\n{FIX if findings.strip() else FIRST}\n\n{reply}{note}{findings.strip()}".rstrip() + "\n"


def reviewer_prompt(slug: str, state: Dict[str, Any], base_sha: str, verdict_path: str) -> str:
    """What the reviewer is told: the facts of the merge under review, then the review prompt in use, then the
    conventions check when the user turned the conventions on."""
    facts = state["facts"]
    shown = ", ".join(map(agents.printable, facts.get("files") or []))
    lines = [
        "# The merge under review",
        "",
        f"- Fork: {slug}, default branch `{facts['base']}` at {base_sha}.",
        f"- Upstream: {facts.get('parent') or 'upstream'}, `upstream/{facts['theirs']}` at {facts['sha']}.",
        f"- Merge under review: {state['reviewed']}, on `{BRANCH}`.",
        f"- Checks that failed, which the other agent fixed: {', '.join(facts['checks'])}." if facts.get("checks")
        else f"- Files that conflicted: {shown}.",
        f"- Review round {state['round']}.",
        f"- Verdict file: {verdict_path}",
        agents.MERGE_REPORT,
    ]
    if state.get("findings"):
        lines += ["", "# The previous round's findings", "", state["findings"]]
    if state.get("answer"):
        about = "to them" if state.get("findings") else "on why it pushed no merge"
        lines += ["", f"# The other agent's answer {about}", "", state["answer"]]
    lines += ["", "# The other agent's self-audit", "", state.get("audit") or "(none)"]
    told = "\n".join(lines) + "\n\n" + agents.instructions(review=True)
    if config.conventions():
        told = f"{told.rstrip()}\n\n{CONVENTIONS}\n"
    return told


def ending(done: str, slug: str, engine: str = ENTRY) -> str:
    """What follows a run: its exit code into the done file, then the loop's next step."""
    return f"echo $? > {shlex.quote(done)}; exec {shlex.quote(engine)} step {shlex.quote(slug)}"


def wrap(cmd: str, done: str, slug: str, engine: str = ENTRY) -> str:
    """The run's command, then what follows it."""
    return f"(\n{cmd}\n); {ending(done, slug, engine)}"


def summary() -> Dict[str, Any]:
    """What status says of the review: its settings, and whose review instructions are in use."""
    try:
        held = config.review()
    except config.ConfigError:
        held = {"enabled": True, "agent": {}}  # status reports the broken config
    try:
        whose = agents.instructions_in_use(review=True)[0]
    except (OSError, ValueError):
        whose = "user"
    try:
        runs = held["agent"] or config.agent()  # the same agent as the resolver runs with its model and effort
    except config.ConfigError:
        runs = held["agent"]
    return {
        **held, "agent": held["agent"] or None, "instructions": whose, "model": runs.get("model"),
        "effort": runs.get("effort"),
    }  # fmt: skip


# -- files


def state_path(slug: str) -> str:
    return agents.named(slug, ".loop.json")


def load(slug: str) -> Optional[Dict[str, Any]]:
    """The fork's loop, None when it has none or it can't be read."""
    try:
        with open(state_path(slug)) as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    ok = isinstance(data, dict) and isinstance(data.get("claim"), str) and isinstance(data.get("phase"), str)
    return data if ok else None


def save(slug: str, state: Dict[str, Any]) -> None:
    agents.write_private(state_path(slug), json.dumps(state, indent=2) + "\n")


def drop(slug: str) -> None:
    with contextlib.suppress(FileNotFoundError):
        os.unlink(state_path(slug))


def lock(slug: str, wait: float = 0) -> ContextManager[bool]:
    """The fork's lock, as `hold` gives it."""
    return hold(agents.named(slug, ".lock"), wait)


@contextlib.contextmanager
def hold(path: str, wait: float = 0) -> Iterator[bool]:
    """Whether this step holds the lock file; a second step at the same time gets False and leaves at once, or
    after `wait` seconds of trying: an agent's exit wake waits, so that the step holding the lock, which may just
    have started that agent, saves its state before the wake reads it."""
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        deadline = time.monotonic() + wait
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    yield False
                    return
                time.sleep(0.2)
        yield True
    finally:
        os.close(fd)


def active_path() -> str:
    return agents.named(".runner", ".json")


def release_done(done: str) -> None:
    """Free the agent slot of a run that ended with its done file, before that file is removed: without it the record
    falls back to the run's pid, which a later process can hold."""
    with lock(".runner", 5) as mine:
        if not mine:
            return
        try:
            with open(active_path()) as f:
                active = json.load(f)
        except (OSError, ValueError):
            return
        if isinstance(active, dict) and active.get("done") == done and finished(active)[0]:
            agents.remove(active_path())


@contextlib.contextmanager
def agent_slot(owner: Optional[str] = None) -> Iterator[bool]:
    """Serialize the check, launch and registration across runs and review wakes on this machine. An upkeep run whose
    state is still active keeps the slot between its launches: free only to that run, `owner`."""
    with lock(".runner") as mine:
        if not mine:
            yield False
            return
        try:
            with open(active_path()) as f:
                active = json.load(f)
        except FileNotFoundError:
            active = {}
        yield not active or (finished(active)[0] and reserved(active) in (None, owner))


def reserved(active: Dict[str, Any]) -> Optional[str]:
    """The upkeep repo that keeps the slot after its agent ended: its run is still active. None when it ended, or its
    state is gone, so a reservation is never left behind."""
    from engine import upkeep  # upkeep imports this module

    slug = active.get("reserved")
    state = upkeep.load(slug) if isinstance(slug, str) and slug else None
    return slug if state and state.get("phase") in upkeep.ACTIVE else None


def remember_agent(run_: Dict[str, Any]) -> None:
    """Keep the process record even if its fork is disabled or a review's claim leaves the branch."""
    agents.write_private(active_path(), json.dumps(run_) + "\n")


def ended(run_: Dict[str, Any]) -> Optional[float]:
    """When the run ended, as its done file says; None when it has none."""
    try:
        return os.path.getmtime(run_.get("done") or "")
    except OSError:
        return None


def finished(run_: Dict[str, Any]) -> Tuple[bool, Optional[int]]:
    """(done, exit code): done when the done file exists, or its unit or process is gone; a missing done file then
    means the exit code is unknown."""
    done = run_.get("done") or ""
    try:
        with open(done) as f:
            text = f.read().strip()
        return True, int(text) if text.lstrip("-").isdigit() else None
    except (OSError, ValueError):
        pass
    if run_.get("unit"):
        try:
            active = subprocess.run(["systemctl", "--user", "is-active", "--quiet", run_["unit"]], check=False).returncode == 0
        except OSError:
            active = False
        return (False, None) if active else (True, None)
    if isinstance(run_.get("pid"), int):
        try:
            os.kill(run_["pid"], 0)
        except ProcessLookupError:
            return True, None
        except PermissionError:
            pass
        return False, None
    return True, None


def resolved(slug: str, since: float = 0) -> bool:
    """Whether the fork's last resolver without a loop on this machine exited 0, at `since` or later (its claim's
    time): its PR no longer waits for it. A run still going, failed, or of an earlier claim does not count."""
    run_ = {"done": agents.named(slug, ".done")}
    return finished(run_) == (True, 0) and (ended(run_) or 0) >= since


def failed(slug: str, since: float = 0) -> Optional[int]:
    """The exit code of the fork's last resolver without a loop on this machine, when it failed at `since` or later;
    None while it runs, when it ended well or with no code, or when it was of an earlier claim."""
    run_ = {"done": agents.named(slug, ".done")}
    done, code = finished(run_)
    return code if done and code and (ended(run_) or 0) >= since else None


def over(slug: str, state: Dict[str, Any]) -> None:
    """The loop is dropped, with what its agents left; under an agent that still runs the sweep removes that, once
    it exited. The caller holds the fork's lock."""
    if not (state.get("run") and not finished(state["run"])[0]):
        remove_review(slug)
        agents.forget(slug)
    drop(slug)


def end(slug: str) -> None:
    """The fork's branch is gone, merged: its loop is over for good. Nothing when another step holds the fork."""
    with lock(slug) as mine:
        state = load(slug) if mine else None
        if state is not None:
            over(slug, state)


def sweep() -> None:
    """What agents left of the forks that have no loop here: after a crash, an update in the middle of a run, a fork
    switched off or removed. A loop keeps what it holds, also when its fork is switched off: it goes on from that.
    No run steps that one, so its end is seen here: its PR closed or merged by hand, its fork gone from the config.
    Nothing is touched while an agent runs on this machine, or a step holds the fork."""
    try:
        forks = {os.path.basename(agents.named(slug)): slug for slug in config.load()["forks"]}
        on = config.enabled_slugs()
        with agent_slot() as free:
            for name in agents.leftovers() if free else ():
                with lock(name) as mine:
                    state, slug = load(name) if mine else None, forks.get(name)
                    if state and slug not in on and (slug is None or look(slug, state) is None):
                        state = None
                    if mine and state is None:
                        agents.forget(name)
                        drop(name)  # also one that can't be read
                        # no loop is left for a step that waited on this lock to act on, and none is made meanwhile:
                        # that takes the run lock, which this run holds
                        agents.remove(agents.named(name, ".lock"))
    except (OSError, ValueError, KeyError, config.ConfigError):
        pass  # the next run sweeps


def tail(path: str, size: int = 65536, begins: int = 0) -> str:
    """The end of a run's log, from `begins` at the earliest: the log holds the runs before it too."""
    try:
        with open(path, "rb") as f:
            f.seek(max(begins, os.path.getsize(path) - size))
            return f.read().decode("utf-8", "replace")
    except OSError:
        return ""


def read(path: str) -> Optional[str]:
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read(FINDINGS_MAX * 4)
    except OSError:
        return None


def read_verdict(path: str) -> Optional[str]:
    """Read the whole verdict for the log and judgment. The reviewer can write a file, not redirect the read."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, encoding="utf-8", errors="replace") as f:
            return f.read() if stat.S_ISREG(os.fstat(f.fileno()).st_mode) else None
    except OSError:
        return None


# -- the engine's side


def run_files(slug: str, role: str, round_: int) -> Tuple[str, str]:
    """(log, done file) of a run: every run of the loop writes the loop's one log."""
    return agents.named(slug, ".run.log"), agents.named(slug, f".{role}-{round_}.done")


def facts_of(slug: str, state: Dict[str, Any], checkout: str) -> agents.Facts:
    f = state["facts"]
    return agents.Facts(slug, f["base"], f["theirs"], f["sha"], f.get("files") or [], BRANCH, f.get("pr"), checkout, False, f.get("parent", ""))


def environment(state: Dict[str, Any]) -> Dict[str, str]:
    """As a person runs: the user's environment, the run's identity when its git had none, without CI."""
    return {k: v for k, v in {**os.environ, **(state["facts"].get("identity") or {})}.items() if k != "CI"}


def launch(slug: str, state: Dict[str, Any], preset: agents.Preset, cmd: str, where: str,
           spawn: Callable[..., Any]) -> Dict[str, Any]:  # fmt: skip
    """Start the run the state names, wrapped so that its exit wakes the loop; returns the run with how to find it."""
    role, round_ = state["run"]["role"], state["round"]
    log, done = run_files(slug, role, round_)
    for stale in (done, audit_file(slug)) if role == "resolver" else (done,):  # each resolver run writes its own audit
        with contextlib.suppress(FileNotFoundError):
            os.unlink(stale)
    env = {
        **environment(state),
        **({"OMAINTAIN_AUDIT": audit_file(slug)} if role == "resolver" else {}),
        **({"OMAINTAIN_PR_BODY": agents.pr_body_path(slug, state["facts"].get("pr"))} if role == "resolver" and not state["facts"].get("checks") else {}),
    }
    unit = re.sub(r"[^A-Za-z0-9_.-]", "-", f"{config.NAME}-{slug.replace('/', '-')}-{role}-{round_}-{time.time_ns()}")
    head = agents.heading(f"{role} round {round_}", preset)
    found = agents.start(
        cmd, where, log, env, spawn=spawn, unit=unit,
        tmp=agents.tmp_dir(slug), heading=head, render=agents.renderer(preset), after=ending(done, slug),
    )  # fmt: skip
    remember_agent({**found, "done": done})
    return {**state["run"], **found, "done": done, "log": log, "agent": agents.label(preset)}


def git(where: str, *args: str) -> Tuple[int, str]:
    return github.run("git", *github.GIT_AUTH, "-C", where, *args)


def start_resolver(slug: str, state: Dict[str, Any], spawn: Callable[..., Any]) -> Dict[str, Any]:
    """A round of the resolver: in its clone, which stays, with this round's findings, if any yet, in its prompt."""
    where, prompt_path = agents.checkout_path(slug), agents.named(slug, ".prompt.md")
    with open(prompt_path, encoding="utf-8") as f:
        agents.write_private(prompt_path, resolver_prompt(slug, f.read(), state))
    preset = agents.chosen()
    if not preset:
        raise agents.Error("no agent is installed")
    return launch(slug, state, preset, agents.command(preset, prompt_path, facts_of(slug, state, where)), where, spawn)


def resolver_prompt(slug: str, prompt: str, state: Dict[str, Any]) -> str:
    """The resolver's prompt for the state's round, the first one's too, with the reply file it names left empty: an
    earlier round's or loop's answer is not this one's (a run sent back for its audit keeps its own)."""
    if not state.get("unaudited"):
        with contextlib.suppress(FileNotFoundError):
            os.unlink(reply_file(slug))
    again, audit = bool(state.get("again")), bool(state.get("unaudited"))
    return with_findings(prompt, state["round"], state["findings"], reply_file(slug), again, audit)


def audit_file(slug: str) -> str:
    """Where the resolver writes its self-audit, read before the first review and shown to the reviewer."""
    return agents.named(slug, ".audit.md")


def reply_file(slug: str) -> str:
    """Where the resolver answers the findings, or says why it pushed nothing, for the reviewer."""
    return agents.named(slug, ".reply.md")


def review_dir(slug: str) -> str:
    return agents.named(slug, ".review")


def remove_review(slug: str) -> None:
    """The review worktree, gone, as git knows it too."""
    where = agents.checkout_path(slug)
    if not os.path.isdir(review_dir(slug)):
        return
    git(where, "worktree", "remove", "--force", review_dir(slug))
    git(where, "worktree", "prune")


def start_reviewer(slug: str, state: Dict[str, Any], spawn: Callable[..., Any]) -> Dict[str, Any]:
    """The reviewer, in a detached worktree of the resolver's clone at the merge under review."""
    clone, where, verdict_path = agents.checkout_path(slug), review_dir(slug), agents.named(slug, ".verdict.md")
    remove_review(slug)
    git(clone, "worktree", "prune")  # one whose folder went missing would block the add
    with contextlib.suppress(FileNotFoundError):
        os.unlink(verdict_path)
    base = state["facts"]["base"]
    for args in (("fetch", "-q", "origin", f"+refs/heads/{BRANCH}:refs/remotes/origin/{BRANCH}", f"+refs/heads/{base}:refs/remotes/origin/{base}"),
                 ("worktree", "add", "-q", "--detach", where, state["reviewed"])):  # fmt: skip
        code, out = git(clone, *args)
        if code:
            raise agents.Error(f"git {args[0]} failed (exit {code}): {github.last(out)}")
    base_sha = git(clone, "rev-parse", f"origin/{base}")[1]
    prompt_path = agents.named(slug, ".review.prompt.md")
    agents.write_private(prompt_path, reviewer_prompt(slug, state, base_sha, verdict_path))
    preset = agents.chosen(config.review()["agent"] or None, review=True)
    if not preset:
        raise agents.Error("no agent is installed")
    extra = {"verdict": verdict_path, "sha": state["reviewed"]}
    state["reviewer"] = who_of(preset)  # the line on the PR says who reviewed, as the setting was when it ran
    return launch(slug, state, preset, agents.command(preset, prompt_path, facts_of(slug, state, where), extra), where, spawn)


def look(slug: str, state: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """What step needs, None when the claim is no longer on the branch (or the branch is gone), or its PR not open."""
    run_ = state.get("run") or {}
    done, code = finished(run_) if run_ else (False, None)
    head: Optional[str] = None
    clone = agents.checkout_path(slug)
    pr = state["facts"].get("pr")
    listed = open_prs(slug) if pr and (done or not run_) else None  # an agent that still runs is left to end
    if listed is not None and int(pr) not in listed:
        return None  # closed, or merged by hand
    out_code, out = github.run("git", *github.GIT_AUTH, "ls-remote", github.remote_url(slug), f"refs/heads/{BRANCH}")
    if out_code == 0:
        if not out.strip():
            return None
        head = out.split()[0]
        if head != state["claim"] and os.path.isdir(clone):
            git(clone, "fetch", "-q", "origin", f"+refs/heads/{BRANCH}:refs/remotes/origin/{BRANCH}")
            if git(clone, "merge-base", "--is-ancestor", state["claim"], head)[0] == 1:
                return None
            later = git(clone, "log", "--format=%s", f"{state['claim']}..{head}")[1].splitlines()
            if any(subject.startswith(CLAIMS) for subject in later):
                return None  # a newer claim took the branch on: its own loop, or its own rules, decide now
    verdict_text = read_verdict(agents.named(slug, ".verdict.md")) if state["phase"] == "reviewing" and done else None
    reply = read(reply_file(slug)) if state["phase"] == "resolving" and done else None
    audit = read(audit_file(slug)) if state["phase"] == "resolving" and done else None
    said = tail(run_.get("log", ""), begins=run_.get("from", 0)) if done and code != 0 else ""  # for a usage limit
    return {"done": done, "running": bool(run_) and not done, "code": code, "head": head, "verdict": verdict_text,
            "reply": reply, "audit": audit, "log": said, "ended": ended(run_)}  # fmt: skip


def open_prs(slug: str) -> Optional[Dict[int, bool]]:
    """Whether each open PR of the sync branch is a draft, as GitHub says; None when it can't say."""
    code, out = github.gh(slug, "pr", "list", "--state", "open", "--head", BRANCH, "--json", "number,isDraft", json_out=True)
    try:
        return {int(p["number"]): bool(p.get("isDraft")) for p in json.loads(out)} if code == 0 else None
    except (ValueError, KeyError, TypeError, AttributeError):
        return None


def is_draft(slug: str, pr: int) -> bool:
    """Whether the PR is a draft, as GitHub says, or no longer open; False when GitHub can't say."""
    listed = open_prs(slug)
    return listed is not None and listed.get(int(pr), True)


def add_review_line(slug: str, pr: int, line: str, *, use_written: bool = True) -> bool:
    """Put `line` at the end of the sync PR's body, in place of an earlier one; whether it took. Uses the conflict
    agent's PR description file when `use_written` is true and it is non-empty."""
    written_path = agents.pr_body_path(slug, pr)
    written = github.redact(pr_fmt.read_plain(written_path)).strip() if use_written else ""
    if written:
        body: Optional[str] = pr_fmt.ensure_merge_commit_note(written)
    else:
        code, out = github.gh(slug, "pr", "view", str(pr), "--json", "body", json_out=True)  # JSON: its strip keeps the body's own blanks
        try:
            body = str(json.loads(out)["body"]) if code == 0 else None
        except (ValueError, KeyError, TypeError):
            body = None
    if body is None:
        return False
    path = agents.named(slug, ".body.md")
    agents.write_private(path, with_review_line(body, line))
    code = github.gh(slug, "pr", "edit", str(pr), "--body-file", path)[0]
    agents.remove(path)  # the body is the PR's, not a file to leave behind
    if written and code == 0:
        agents.remove(written_path)  # later CI-fix reviews read the live PR body instead of overwriting it
    return code == 0


def perform(slug: str, state: Dict[str, Any], actions: List[Dict[str, Any]], say: Callable[[str], object],
            spawn: Callable[..., Any]) -> Dict[str, Any]:  # fmt: skip
    pr = state["facts"].get("pr")
    for action in actions:
        if action["do"] == "start-resolver":
            said = ("no push and no reply, the resolver again" if state.get("again") else "no self-audit, the resolver again"
                    if state.get("unaudited") else "findings, back to the resolver")  # fmt: skip
            said = "the usage limit reset, the resolver again" if action.get("reset") else said
            say(f"{slug}: review: {said} (round {state['round']})")
            try:
                state["run"] = start_resolver(slug, state, spawn)
            except (agents.Error, OSError, ValueError) as error:
                say(f"{slug}: the resolver didn't start: {error}")
                state["run"]["done"] = ""  # read as done: the head didn't move, so the user is told
        elif action["do"] == "start-reviewer":
            try:
                state["run"] = start_reviewer(slug, state, spawn)
                say(f"{slug}: review round {state['round']} started with {state['run']['agent']}")
            except (agents.Error, OSError, ValueError) as error:
                say(f"{slug}: the reviewer didn't start: {error}")
                state["run"]["done"] = ""  # read as done: no verdict, so the user is told
        elif action["do"] == "ready-pr" and pr and not state.get("lined"):  # never readied without the line
            state["readied"] = False
        elif action["do"] == "ready-pr" and pr and not state.get("marked"):  # never readied before its mark is said
            state["readied"] = False
        elif action["do"] == "ready-pr" and pr:
            code, out = github.gh(slug, "pr", "ready", str(pr))
            if code:
                state["readied"] = False  # the next step tries again
                say(f"{slug}: marking sync PR #{pr} ready failed (exit {code}): {github.last(out)}")
            else:
                say(f"{slug}: review: clean")
        elif action["do"] == "review-line" and pr:
            who = state.get("reviewer")  # none for a loop saved before it was kept and cleared its run: no line, not a guess
            state["lined"] = not who or add_review_line(
                slug, pr, review_line(who, state.get("launches", state["round"])), use_written=not state["facts"].get("checks")
            )
            if not state["lined"]:
                say(f"{slug}: adding the review line to sync PR #{pr} failed")
        elif action["do"] == "draft-pr" and pr:
            code, out = github.gh(slug, "pr", "ready", "--undo", str(pr))
            state["drafting"] = not is_draft(slug, pr)  # what GitHub says it is, not what the request said
            if state["drafting"]:
                say(f"{slug}: putting sync PR #{pr} back to draft failed (exit {code}): {github.last(out)}")
        elif action["do"] == "comment" and pr and action["key"] == "told" and state.get("drafting"):
            state["told"] = False  # the needs-you mark hands a ready PR to the user: said once it is a draft
        elif action["do"] == "comment" and pr:
            code, out = github.gh(slug, "pr", "comment", str(pr), "--body", action["text"])
            if code:
                state[action["key"]] = False  # the next step says it again
                say(f"{slug}: commenting on sync PR #{pr} failed (exit {code}): {github.last(out)}")
    if state["phase"] == "needs-you":
        detail = words(state)
        notify.send(f"fork:review:needs-you:{slug}:{state['claim']}:{state['reason']}", slug, "Fork review needs you", detail, number=pr)
        if state.get("told") and any(action.get("key") == "told" for action in actions):
            say(f"{slug}: review: needs you ({detail})")
    return state


def told(log: str, say: Callable[[str], object]) -> Callable[[str], object]:
    """`say` that also writes each line it says, as the engine's, into the run's log."""

    def both(line: str) -> object:
        agents.note(log, f"[engine] {line}")
        return say(line)

    return both


def advance(
    slug: str, say: Callable[[str], object] = print, spawn: Callable[..., Any] = subprocess.Popen,
    clock: Callable[[], float] = time.time, wait: float = 0,
) -> Optional[Dict[str, Any]]:  # fmt: skip
    """One step of the fork's loop, when no other step holds it (within `wait` seconds); returns the state it left,
    None when there is none. A loop whose claim left the branch is dropped, whatever its phase."""
    with lock(slug, wait) as mine:
        if not mine:
            return load(slug)
        state = load(slug)
        if not state:
            return None
        seen = look(slug, state)
        if seen is None:
            over(slug, state)
            return None
        if not seen["running"]:
            agents.remove(agents.tmp_dir(slug))  # the run that ended leaves no scratch files
        log = run_files(slug, "", 0)[0]
        say = told(log, say)
        if seen["done"] and state.get("run") and not state.get("waiting") and not state["run"].get("noted"):
            state["run"]["noted"] = True  # once: a loop that waits for the user sees the same run every hour
            agents.note(log, f"[engine] {state['run'].get('role')} round {state['round']} exited with code {seen['code']}")
            if state["run"].get("role") == "reviewer":  # a reviewer may leave its verdict in its file alone
                agents.note(log, f"[engine] reviewer round {state['round']} verdict file:\n{seen.get('verdict') or '(none)'}")
        next_state, actions = step(state, seen, clock())
        starts_agent = any(action["do"] in ("start-resolver", "start-reviewer") for action in actions)
        with (agent_slot() if starts_agent else contextlib.nullcontext(True)) as free:
            if not free:
                state["waiting"] = True  # keep the completed run and its output for the next step
                save(slug, state)
                say(f"{slug}: waiting for the agent")
                return state
            next_state.pop("waiting", None)
            if next_state["phase"] != "reviewing" and not seen["running"]:  # a reviewer that ran over keeps its worktree
                remove_review(slug)
            next_state = perform(slug, next_state, actions, say, spawn)
            save(slug, next_state)
            return next_state

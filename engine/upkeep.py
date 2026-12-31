"""Upkeep of the repos the user can push to: on each scheduled day an agent simplifies the next folder in turn, in a
fresh clone, and the engine commits what it changed. A reviewer, the same agent, reads the change; its findings go back to the agent
until the review is clean, then the engine pushes a branch and opens the PR. The loop stops for the user after
MAX_LAUNCHES agent starts. The agent and the reviewer only edit files, and the reviewer not even that.

With "Merge when checks pass" on, the PR opens ready and its phase is `checks`: each timer run judges its head's checks
(engine/ci.py). Green ones squash-merge it; failed ones start the agent again, with the failed logs, until they pass or
MAX_LAUNCHES such starts, counted apart from the review loop's, have been made. When a loop is over its clone and
scratch files are released, and a sweep removes what a repo switched off, a week of waiting for the user or the logs'
age leave behind.

`step` is the state machine, pure: it decides from what the engine saw after the agent or the reviewer (its exit, its
log, whether anything changed, the verdict). `advance` gathers that under a lock per repo and `perform` does what `step`
says. The repo's files are in its own folder, <state>/upkeep/<owner>.<name>/: its state, its clone, one log and one
verdict per agent start, its summary and its temp folder. The fork agents' own folder is not touched by their sweep."""

from __future__ import annotations

import contextlib
import datetime
import json
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import time
from typing import Any, Callable, ContextManager, Dict, List, Optional, Sequence, Tuple

from engine import agents, changelog, ci, config, github, notify, pr, review, watch
from engine.sync import NOBODY

# Orchestrate's SOURCE, with its flags: the source files of a repo, not its tests, vendored, generated or built ones.
SOURCE = re.compile(
    r"^(?!.*(test|spec|generated|vendor|migration|docs?/|dist/|build/|node_modules|\.d\.ts\Z|\.min\.)).*\.(py|[jt]sx?|go|rs|swift|kt|rb)\Z",
    re.IGNORECASE,
)
# Today's /maintain prompt, word for word but for the rules' bug-fix exception, `{}` the folder.
MAINTAIN = (
    "Start from the folder `{}`: look over the files directly in it (subfolders get their own turn), pick the one or "
    "two spots most worth simplifying, and simplify them and the code they connect to (what they import, what calls "
    "them, and sibling files with the same patterns). Delete dead code and needless abstractions, merge duplication, cut "
    "lines, and remove clear waste such as repeated work and needless database queries or API calls. Keep the PR "
    "focused on those spots and make no comment-only cuts. No behavior change. The code must not grow. Only a bug "
    "fix and its test, as the rules above say, may do either. If nothing is worth changing, change nothing."
)
PASSES = {"simplify": MAINTAIN}
INSTALLED = ("node_modules", ".venv", "venv", "__pycache__", ".pnpm-store", ".bundle", "vendor/bundle")  # dependency folders
MAX_LAUNCHES = 20  # agent starts of a run, every reviewer and fixer included, before it needs the user; no setting
ACTIVE = ("implementing", "reviewing", "fixing", "fixing-ci")  # the phases in which an agent runs or is to start
LIVE = ACTIVE + ("checks",)  # the phases of a loop that is going on: the PR waits for its checks in the last
RELEASED = ("nothing", "draft", "merged", "closed", "dismissed")  # the phases in which a loop is over and its clone is let go
LIMIT = f"still going after {MAX_LAUNCHES} rounds"
FINDINGS = "\n\n# Review findings\n\n"
BUG = re.compile(r"^\W*BUG(?:\(([^)\n]*)\))?:(.*)", re.IGNORECASE | re.MULTILINE)  # a bug fix: BUG(name): what
TEST = re.compile(r"(^|/)(tests?|specs?|__tests__)/|(^|/)test_[^/]*$|_test\.\w+$|\.(test|spec)\.\w+$")  # a test file's path
NOTES = {  # why the agent is sent back before the review, once each
    "audit": "Your last run ended without a self-audit. Audit your diff now (correctness, leftovers, scope, missing "
    "tests), fix what you find, and write your audit to the file named by `$OMAINTAIN_AUDIT`.",
    "tests": "Your summary's `BUG(name):` line calls this a bug fix, but the first commit of this round does not hold only "
    "tests. Commit the test that fails without the fix on its own, before any other commit (`git add` and `git commit` "
    "of the test files only), or drop the `BUG(name):` line if it is no fix.",
}
FAILED = "\n\n# Failed checks\n\n"
BRANCH = "omaintain/upkeep-"  # before the date and time: the only branches the engine pushes
TITLE_MAX = pr.TITLE_MAX
CLOSING = "An Omaintain upkeep run made this change from folder `{}`."


def folders(files: Sequence[str]) -> List[str]:
    """The sorted unique parent folders of the source files, `.` for those at the root."""
    return sorted({os.path.dirname(file) or "." for file in files if SOURCE.match(file)})


def pick(names: Sequence[str], last: str) -> str:
    """The first folder whose name sorts after the one the last run started from, else the first: every folder gets its
    turn, and added or removed folders don't break it."""
    return next((name for name in names if name > last), names[0])


def now() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


def stamp(at: datetime.datetime) -> str:
    return at.isoformat(timespec="seconds")


def slot(at: datetime.datetime, chosen: Optional[Dict[str, Any]] = None) -> datetime.datetime:
    """The latest time at or before `at` that is one of upkeep's weekdays at its hour (the config's, unless given), on
    the runner's wall clock: a repo not serviced since is due, so a slot missed while the machine was off is caught up."""
    chosen = chosen or config.upkeep()["schedule"]
    days = {config.WEEKDAYS.index(day) for day in chosen["weekdays"]}
    local = at.astimezone().replace(tzinfo=None)
    wall = local.replace(hour=chosen["hour"], minute=0, second=0, microsecond=0)
    while wall > local or wall.weekday() not in days:
        wall -= datetime.timedelta(days=1)
    return wall.astimezone()


def due(state: Optional[Dict[str, Any]], at_slot: datetime.datetime) -> bool:
    """Whether the repo was last serviced before the slot; one never serviced is due."""
    try:
        return datetime.datetime.fromisoformat(state["serviced"]) < at_slot  # type: ignore[index]
    except (TypeError, KeyError, ValueError):
        return True


def whole(out: str) -> str:
    """A failed command's output in full and without tokens, for the run's log: the reason keeps only its first words."""
    return github.redact(out.strip())


def first_words(error: str) -> str:
    """A failed step's reason for the user: its message up to the detail, the command's output, which the run's log has."""
    return error.partition(": ")[0]


def failed(state: Dict[str, Any], error: Exception) -> None:
    """The repo needs the user for a step of the engine that failed: its first words are the reason, the whole message
    goes to the run's log."""
    text = github.redact(str(error))
    agents.note(state.get("log") or "", f"[engine] {text}")
    state.update(phase="needs-you", reason=first_words(text))


def shipped(name: str) -> str:
    with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "prompts", name), encoding="utf-8") as f:
        return f.read().rstrip()


def repo_template(where: str, ref: str = "HEAD") -> Optional[Tuple[str, str]]:
    """Read the repo's PR template from `ref` in `where`; None when absent or unreadable."""
    if not where or not os.path.isdir(where):
        return None
    try:
        return pr.read_template(lambda *a: git(where, *a, raw=True), ref)
    except OSError:
        return None


def prompt(
    pass_: str,
    folder: str,
    *,
    template: Optional[Tuple[str, str]] = None,
    guide: Optional[str] = None,
) -> str:
    """The unattended rules, the pass with the folder put in, and the PR format section."""
    resolved_guide = pr.pr_skill() if guide is None else guide
    scope = pr.scope_of(folder)
    kind_hint = f"`refactor({scope}): ...` for simplifications or `fix({scope}): ...` for a bug fix" if scope else "`refactor: ...` for simplifications or `fix: ...` for a bug fix"
    title_hint = (
        f"Line 1 of `$OMAINTAIN_SUMMARY` must be a Conventional Commits title (at most {TITLE_MAX} characters, lowercase subject, no trailing period): use {kind_hint}."
    )
    section = pr.format_section(template=template, guide=resolved_guide, title_hint=title_hint)
    return f"{agents.instructions(agents.UPKEEP).rstrip()}\n\n{PASSES[pass_].replace('{}', folder, 1)}\n\n{section}\n"


def with_findings(first: str, findings: str) -> str:
    """The first prompt with the reviewer's findings after it, in place of any earlier ones."""
    return f"{first.split(FINDINGS, 1)[0].rstrip()}{FINDINGS}{findings.strip()}\n"


def review_prompt(state: Dict[str, Any], summary: str, head: str, audit: str = "") -> str:
    """The reviewer's: the user's review rules (else the shipped ones), the change to read, the pass the agent had to keep, the agent's summary
    and self-audit, and the findings it answers, if any."""
    told = [
        agents.instructions(agents.UPKEEP_REVIEW).rstrip(), "",
        "# The change", "",
        f"- Read it with `git diff {state['base']}..HEAD`; the change is at {head}, the default branch is `{state['default']}`.",
        f"- Verdict file: {state['verdict']}", "",
        "# The pass", "", PASSES[state["pass"]].replace("{}", state["folder"], 1), "",
        "# The agent's summary", "", summary.strip() or "(none)", "",
        "# The agent's self-audit", "", audit.strip() or "(none)",
    ]  # fmt: skip
    if state.get("findings"):
        told += ["", "# The previous verdict's findings", "", state["findings"]]
    return "\n".join(told) + "\n"


def ci_prompt(state: Dict[str, Any]) -> str:
    """The CI agent's: the shipped rules, the names of the failed checks and the tail of their logs."""
    found = state.get("ci") or {}
    names = "\n".join(f"- {name}" for name in found.get("failed") or [])
    return f"{shipped('upkeep-ci.md')}{FAILED}{names}\n\n# Their logs\n\n{found.get('log') or '(none)'}\n"


def settle(state: Dict[str, Any], seen: Dict[str, Any]) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """The step of a PR waiting for its checks, from what the engine read of GitHub: the PR's state and head, the
    judgment of its checks with the failed names, their logs and run ids. Passed checks merge it, failed ones start the
    CI agent unless it has made MAX_LAUNCHES starts. A read that failed stays for the next run to try again, its first words
    the reason the panel shows until a read succeeds; the whole message goes to the run's log."""
    number = (state.get("pr") or {}).get("number")
    if seen.get("pushed"):
        state["pushed"] = seen["pushed"]
    if seen.get("error"):  # unread: its whole message, logged when it is new
        state.update(reason=f"PR #{number}: {first_words(seen['error'])}", unread=seen["error"])
        return state, []
    state.pop("unread", None)
    found = (seen.get("pr") or {}).get("state")
    if found in ("MERGED", "CLOSED"):  # someone else's doing
        state.update(phase=found.lower(), reason="")
        return state, []
    verdict = seen.get("checks")
    if verdict == "passed":
        state.update(phase="merged", reason="", ci={"failed": []})
        return state, [{"do": "merge", "head": seen["pr"]["head"]}]
    if verdict == "missing":
        state.update(phase="needs-you", reason=f"PR #{number}: {seen.get('ran')}")
        return state, []
    state["reason"] = ""
    if verdict != "failed":
        return state, []
    state["ci"] = {"failed": seen.get("failed") or [], "log": seen.get("log") or "", "runs": seen.get("runs") or []}
    if state.get("ci_launches", 0) >= MAX_LAUNCHES:
        state.update(phase="needs-you", reason=LIMIT)
        return state, []
    state["phase"] = "fixing-ci"
    return state, [{"do": "ci-fix"}]


RETRIED = {"implementing": "implement", "reviewing": "review", "fixing": "fix"}  # each phase's start, after a usage limit


def keeps_run(state: Optional[Dict[str, Any]]) -> bool:
    """Whether a loop keeps its run and clone: it is going on, or a usage limit stopped it until its retry."""
    return bool(state and (state.get("phase") in LIVE or (state.get("phase") == "needs-you" and state.get("retry"))))


def retry_due(state: Optional[Dict[str, Any]], at: datetime.datetime) -> bool:
    """Whether a repo stopped by its agent's usage limit is past the reset, when its run starts again by itself."""
    retry = (state or {}).get("retry")
    return bool(state and state.get("phase") == "needs-you" and retry and datetime.datetime.fromisoformat(retry["at"]) <= at)


def go(state: Dict[str, Any], phase: str, do: str) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """The agent's next start as `do`, unless the run has made its MAX_LAUNCHES: then the repo needs the user."""
    if state.get("launches", 1) >= MAX_LAUNCHES:
        state.update(phase="needs-you", reason=LIMIT)
        return state, []
    state.update(phase=phase, reason="")
    return state, [{"do": do}]


def unmet(state: Dict[str, Any], seen: Dict[str, Any]) -> str:
    """The rule the agent's change broke that has not sent it back since its last review, else "": no self-audit before
    the first review, or a bug fix its summary labels anew whose round did not start with a test-only commit."""
    sent = state.get("sent") or []
    if "audit" not in sent and not state.get("reviewed") and not (seen.get("audit") or "").strip():
        return "audit"
    if "tests" not in sent and new_bugs(state, seen.get("summary") or "") and not seen.get("tests_first"):
        return "tests"
    return ""


def bugs(summary: str) -> List[str]:
    """The names of the bug fixes the summary labels, one `BUG(name):` line each; a line with no name goes by its text."""
    return [(name or text).strip().lower() for name, text in BUG.findall(summary)]


def new_bugs(state: Dict[str, Any], summary: str) -> List[str]:
    """The summary's bug fixes that the last review did not see: a line said anew keeps its name, another bug has its own."""
    return [name for name in bugs(summary) if name not in (state.get("bugs") or [])]


def tests_first(where: str, start: str) -> bool:
    """Whether the first commit after `start` touches test files only: a bug fix's failing test, committed before its
    fix, which the engine commits. Raises agents.Error."""
    out = must(where, "log", "--reverse", "--format=%x01", "--name-only", f"{start}..HEAD")
    commits = [names for chunk in out.split("\x01") if (names := [name for name in chunk.splitlines() if name.strip()])]
    return bool(commits) and all(TEST.search(name) for name in commits[0])


def resume(state: Dict[str, Any]) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """The run a usage limit stopped starts again, as a launch of its own."""
    stopped = state.pop("retry")["phase"]
    if stopped != "fixing-ci":
        return go(state, stopped, RETRIED[stopped])
    if state.get("ci_launches", 0) >= MAX_LAUNCHES:
        state.update(phase="needs-you", reason=LIMIT)
        return state, []
    state.update(phase=stopped, reason="")
    return state, [{"do": "ci-fix"}]


def step(state: Dict[str, Any], seen: Dict[str, Any], now: datetime.datetime) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """The next state and what to do, from what the engine saw after the agent or the reviewer: whether it is done, its
    exit code and log, whether anything changed, the verdict's text, a git error, and whether the repo merges. The state
    given is left as it is. What `review`, `fix` and `publish` do is taken as done; `perform` says otherwise when one
    failed. A state counts `launches`, which `perform` adds to at each agent start."""
    state = dict(state)
    phase = state.get("phase")
    if retry_due(state, now):  # the usage limit that stopped it reset: the run it stopped starts again, as a launch
        return resume(state)
    if phase not in LIVE or not seen.get("done"):
        return state, []
    state["at"] = stamp(now)
    if seen.get("stop"):  # switched off: the loop ends where it is, an open PR is left as it is
        state.update(phase="nothing", reason=seen["stop"])
        return state, []
    if phase == "checks":
        return settle(state, seen)
    if seen.get("error"):  # the whole message is in the run's log
        reason = first_words(seen["error"])
    elif seen.get("code") != 0:  # one sentence: the run's log, which the panel opens, has the rest
        who = {"reviewing": "the reviewer", "fixing-ci": "the CI agent"}.get(phase, "the agent")
        limit = agents.quota(seen.get("log") or "")
        reason = limit or f"{who} stopped with an error"
        if limit:  # retried past the reset; on the next hourly run when the harness doesn't say when
            ended = datetime.datetime.fromtimestamp(seen["ended"], datetime.timezone.utc) if seen.get("ended") else now
            reset = agents.resets(seen["log"], ended) or ended + datetime.timedelta(minutes=1)
            state["retry"] = {"at": stamp(reset), "phase": phase}
            if reset <= now:  # seen late, after the reset
                state.update(phase="needs-you", reason=reason)
                return resume(state)
    elif phase == "fixing-ci":  # what it changed is pushed; nothing changed is a flaky check, which gets its rerun
        state.update(phase="checks", reason="")
        return state, [{"do": "push" if seen.get("changed") else "rerun"}]
    elif phase == "implementing" and not seen.get("changed"):
        state.update(phase="nothing", reason=f"nothing to change in {state['folder']}")
        return state, []
    elif phase != "reviewing":  # the agent's change, or its fix, goes to the reviewer, unless it broke a rule
        gate = unmet(state, seen)
        if gate:
            state["sent"] = [*state.get("sent", []), gate]
            return go(state, phase, "again")
        return go(state, "reviewing", "review")
    else:
        found, full = review.verdict(seen.get("verdict"), None)
        findings = full[:review.FINDINGS_MAX]
        if found == "blocked":
            state.update(phase="needs-you", reason=review.BLOCKED_REASON, findings="")
            return state, []
        if found == "clean" and seen.get("head") != state.get("reviewed"):
            return go(state, "reviewing", "review")  # the reviewer moved HEAD: what would be pushed was not reviewed
        if found == "clean":
            if state.get("pr"):  # a retry after publication goes back to the same PR
                state.update(phase="checks", reason="", findings="")
                pushed = (state.get("pushed") or {}).get("sha")
                return state, [{"do": "push", "reviewed": True}] if pushed != state["reviewed"] else []
            if state.get("base") and state.get("reviewed") == state["base"]:
                state.update(phase="nothing", reason=f"nothing to change in {state['folder']}", findings="")
                return state, []
            draft = not seen.get("merge")
            state.update(phase="draft" if draft else "checks", reason="", findings="")
            return state, [{"do": "publish", "draft": draft}]
        if found == "findings":
            if state.get("findings_on") == state["reviewed"]:  # the fixer left the head as it was, and the reviewer holds
                state.update(phase="needs-you", reason=review.disagree(full), findings=findings)
                return state, []
            state.update(findings=findings, findings_on=state["reviewed"])
            return go(state, "fixing", "fix")
        return go(state, "reviewing", "review")  # exit 0 and no verdict line: again
    state.update(phase="needs-you", reason=reason)
    return state, []


# -- files


def upkeep_dir() -> str:
    return os.path.join(config.state_dir(), "upkeep")


def stem(slug: str) -> str:
    """The name of the repo's folder in the upkeep folder, <owner>.<name>: GitHub allows no dot in an owner, so no two
    repos share it, as `my-org/app` and `my/org-app` would share <owner>-<name>. A stem is its own stem."""
    return slug.replace("/", ".")


def named(slug: str, name: str) -> str:
    """The path of the repo's file or folder `name`, in the repo's own folder: no name of one repo is another's."""
    return os.path.join(upkeep_dir(), stem(slug), name)


def clone_path(slug: str) -> str:
    return named(slug, "clone")


def tmp_dir(slug: str) -> str:
    return named(slug, "tmp")


def load(slug: str) -> Optional[Dict[str, Any]]:
    """The repo's state, None when it has none or it can't be read."""
    try:
        with open(named(slug, "state.json")) as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and isinstance(data.get("phase"), str) else None


def save(slug: str, state: Dict[str, Any]) -> None:
    agents.write_private(named(slug, "state.json"), json.dumps(state, indent=2) + "\n")


def lock(slug: str, wait: float = 0) -> ContextManager[bool]:
    return review.hold(named(slug, "lock"), wait)


def status_of(slug: str) -> Optional[Dict[str, Any]]:
    """What `upkeep status` says of the repo's run, None for a repo that has had none."""
    state = load(slug)
    if not state:
        return None
    found = state.get("ci") or {}
    shown = {"failed": found.get("failed") or [], "log": found.get("log", "")}
    return {**{key: state.get(key) for key in ("phase", "folder", "pr", "reason", "log", "at")}, "findings": state.get("findings", ""), "ci": shown}


def changelog_path(slug: str) -> str:
    # Keep it apart from the run files so a new run or a sweep does not remove it.
    return os.path.join(agents.changelog_dir(slug), "upkeep.json")


def changelog_of(slug: str) -> Optional[Dict[str, Any]]:
    """The last merged upkeep PR, if it has a record."""
    try:
        with open(changelog_path(slug)) as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def notify_pr(slug: str, event: str, label: str, pr: Dict[str, Any], title: str, lines: List[str]) -> None:
    number = pr["number"]
    detail = "; ".join([title, *(line for line in lines[:3] if line != title)])
    notify.send(f"upkeep:{event}:{slug}:{number}", slug, label, detail, number=number, url=pr.get("url") or "")


def notify_stall(slug: str, state: Dict[str, Any]) -> None:
    if state["phase"] != "needs-you":
        return
    pr = state.get("pr") or {}
    identity = state.get("started") or state.get("branch") or state.get("at", "")
    reason = state["reason"]
    notify.send(f"upkeep:needs-you:{slug}:{identity}:{reason}", slug, "Upkeep needs you", reason,
                number=pr.get("number"), url=pr.get("url") or "")


def record_merge(slug: str, state: Dict[str, Any], found: Dict[str, str], at: datetime.datetime) -> None:
    """Save the PR's summary before releasing the run. The record is best effort."""
    pr = state["pr"]
    number = pr["number"]
    url = pr.get("url") or f"https://github.com/{slug}/pull/{number}"
    lines = state.get("pr_summary")
    if lines is None:  # a run published before summaries were saved with the PR
        lines = [github.redact(line) for line in changelog.lines_of(named(slug, "summary.md"))]
    title = github.redact(found.get("title") or state.get("pr_title") or title_of("", state.get("folder", "")))[:changelog.LINE]
    record = {"pr": number, "url": url, "mergedAt": found.get("mergedAt") or stamp(at), "lines": lines or [title]}
    with contextlib.suppress(OSError):
        agents.write_private(changelog_path(slug), json.dumps(record, indent=2) + "\n")
    notify_pr(slug, "merged", "Upkeep merged", pr, title, lines)


def describe(slug: str) -> str:
    """The repo's run on one line for the plain `upkeep status`: its phase, its PR and, while checks fail, their names."""
    found = status_of(slug)
    if not found:
        return ""
    names = found["ci"]["failed"] if found["phase"] in ("checks", "fixing-ci", "needs-you") else []
    pr = found["pr"] or {}
    parts = [found["phase"], f"PR #{pr['number']}" if pr.get("number") else "", f"failed: {', '.join(names)}" if names else ""]
    return "  ".join(part for part in parts if part)


# -- the engine's side


# The agent can write anywhere in its clone, .git included: the engine's own git commands, which hold the user's
# credentials, don't run the hooks or the file monitor it may have planted.
SAFE = ("-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false")


def git(where: str, *args: str, raw: bool = False, env: Optional[Dict[str, str]] = None) -> Tuple[int, str]:
    return github.run("git", *SAFE, *github.GIT_AUTH, "-C", where, *args, json_out=raw, raw=raw, env=env)


def must(where: str, *args: str, raw: bool = False) -> str:
    code, out = git(where, *args, raw=raw)
    if code:
        raise agents.Error(f"git {args[0]} failed (exit {code}): {whole(out)}")
    return out


def identity(where: str) -> Dict[str, str]:
    """The run's own git identity on a machine whose git has none."""
    return NOBODY if any(git(where, "var", name)[0] for name in ("GIT_AUTHOR_IDENT", "GIT_COMMITTER_IDENT")) else {}


def free_branch(where: str, branch: str) -> str:
    """The branch name, with a number after it when a run of the same minute already pushed it: a second push would be
    refused as not a fast-forward."""
    taken = set(must(where, "for-each-ref", "--format=%(refname:short)", "refs/remotes/origin/").split())
    return next(name for name in (branch, *(f"{branch}-{n}" for n in range(2, 1000))) if f"origin/{name}" not in taken)


def trusted_config(slug: str) -> str:
    """Where the clone's config is kept as the engine set it: the agent can write the clone's own, and a filter, a push
    URL or an include there would make the engine's git commands run its code or push elsewhere."""
    return named(slug, "gitconfig")


def restore_config(slug: str) -> None:
    """Put the config the engine set back in the clone, replacing whatever the agent made of it. The new file is made
    exclusively under a name the agent can't know, and replaces `.git/config` itself, a link too, rather than being
    written through it; a clone or `.git` that is a link, or that names another common folder, is refused."""
    git_dir = os.path.join(clone_path(slug), ".git")
    temp = ""
    try:
        if os.path.islink(clone_path(slug)) or os.path.islink(git_dir) or not os.path.isdir(git_dir):
            raise OSError(f"{git_dir} is not a plain folder")
        if os.path.lexists(os.path.join(git_dir, "commondir")):  # git would read the config of the folder it names
            raise OSError(f"{git_dir} points at another common git folder")
        with open(trusted_config(slug), "rb") as f:
            kept = f.read()
        handle, temp = tempfile.mkstemp(dir=git_dir, prefix="config-")
        with os.fdopen(handle, "wb") as f:
            f.write(kept)
        os.replace(temp, os.path.join(git_dir, "config"))
    except OSError as error:
        if temp:
            with contextlib.suppress(OSError):
                os.unlink(temp)
        raise agents.Error(f"can't restore the clone's git config: {error}") from None


def clone(slug: str, branch: str) -> Tuple[str, str, str, List[str]]:
    """A fresh blobless clone of the default branch on the new branch, with the gh credential helper: (the branch's
    name, the default branch, its tip, the source folders)."""
    path = clone_path(slug)
    try:
        os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
        agents.remove(path)
    except OSError as error:
        raise agents.Error(f"can't make {path}: {error}") from None
    code, out = github.run("git", *github.GIT_AUTH, "clone", "-q", "--filter=blob:none", "--no-tags", github.remote_url(slug), path, cwd=upkeep_dir())
    if code:
        raise agents.Error(f"git clone failed (exit {code}): {whole(out)}")
    default, base = must(path, "symbolic-ref", "--short", "HEAD"), must(path, "rev-parse", "HEAD")
    branch = free_branch(path, branch)
    must(path, "checkout", "-q", "-b", branch)
    for helper in ("", "!gh auth git-credential"):  # the empty one resets the user's own helpers
        must(path, "config", "--local", "--add", "credential.helper", helper)
    must(path, "config", "--local", "commit.gpgsign", "false")
    try:
        shutil.copyfile(os.path.join(path, ".git", "config"), trusted_config(slug))
        os.makedirs(os.path.join(path, ".git", "info"), exist_ok=True)
        with open(os.path.join(path, ".git", "info", "exclude"), "a") as f:  # what an install leaves stays out of commits
            f.write("".join(f"{name}/\n" for name in INSTALLED))
    except OSError as error:
        raise agents.Error(f"can't set up the clone's git config: {error}") from None
    names = folders(must(path, "ls-tree", "-r", "--name-only", "-z", "HEAD", raw=True).split("\0"))
    return branch, default, base, names


def ending(done: str, slug: str) -> str:
    """What follows a run: its exit code into the done file, then the repo's next step, on this machine."""
    return f"echo $? > {shlex.quote(done)}; exec {shlex.quote(agents.ENTRY)} --here upkeep step {shlex.quote(slug)}"


def spawn(*args: Any, **kwargs: Any) -> Any:
    """How the agent is started; tests replace it."""
    return subprocess.Popen(*args, **kwargs)


def chosen(state: Dict[str, Any], review: bool = False) -> agents.Preset:
    """The agent of the run (its fixer's too), or with `review` its reviewer: resolved from the setting at the run's
    first launch and kept in the state as `choice` and `review_choice`, so a setting changed or an agent installed
    meanwhile changes nothing. No reviewer set is the agent. A state without one (made before this) takes the setting
    now. Raises agents.Error."""
    key = "review_choice" if review else "choice"
    if key in state:
        held = state[key]
    else:
        held = config.upkeep()["reviewer" if review else "agent"]
        if review and not held:
            chosen(state)
            held = state["choice"]
    preset = agents.chosen(held, review=review)
    if not preset:
        raise agents.Error("no agent is installed")
    kind, value = (agents.CUSTOM, preset.command) if preset.id == agents.CUSTOM else ("preset", preset.id)
    state[key] = {k: v for k, v in {kind: value, "model": preset.model, "effort": preset.effort}.items() if v}
    return preset


def review_summary(held: Dict[str, Any]) -> Dict[str, Any]:
    """What status says of upkeep's reviewer: its own choice (None for the agent), the model and effort it runs with,
    and whose review instructions are in use. `held` is config.upkeep()."""
    try:
        whose = agents.instructions_in_use(agents.UPKEEP_REVIEW)[0]
    except (OSError, ValueError):
        whose = "user"  # there, but unreadable: the run says why
    runs = held["reviewer"] or held["agent"]
    return {"agent": held["reviewer"] or None, "model": runs.get("model"), "effort": runs.get("effort"), "instructions": whose}


def start_agent(slug: str, state: Dict[str, Any], at: datetime.datetime, start: Callable[..., Any], role: str, text: str, extra: Optional[Dict[str, str]] = None) -> None:
    """Write the prompt and start the agent of the run's `role` (implement, review, fix or ci) in its clone, wrapped so
    that its exit wakes the repo's next step; `state` takes the run and one more launch, of the CI agent's own count for
    the role ci. Raises agents.Error."""
    preset, path, tmp = chosen(state, role == "review"), clone_path(slug), tmp_dir(slug)
    if role == "review":
        state["reviewer"] = review.who_of(preset)  # what the PR's line says, whatever is installed when it opens
    log, done = state.get("log") or named(slug, f"run-{at:%Y%m%d-%H%M%S}.log"), named(slug, f"{role}-{at:%Y%m%d-%H%M%S}.done")  # one log per run
    starts = state.setdefault("starts", {})
    starts[role] = starts.get(role, 0) + 1
    what = {"implement": "implement", "review": f"review round {starts[role]}", "fix": f"fix round {starts[role]}", "ci": f"CI fix round {starts[role]}"}[role]
    try:
        for stale in (done, tmp) if role == "review" else (done, tmp, named(slug, "audit.md")):  # each run audits anew
            agents.remove(stale)
        os.makedirs(tmp, mode=0o700)
        prompt_path = os.path.join(tmp, "prompt.md")
        agents.write_private(prompt_path, text)
    except OSError as error:
        raise agents.Error(f"can't prepare the run: {error}") from None
    facts = agents.Facts(slug, state["default"], "", "", [], state["branch"], None, path)
    own = {"OMAINTAIN_SUMMARY": named(slug, "summary.md"), "OMAINTAIN_AUDIT": named(slug, "audit.md")}
    own.update(TMPDIR=tmp, TMP=tmp, TEMP=tmp)
    env = {k: v for k, v in {**os.environ, **identity(path), **own}.items() if k != "CI"}
    unit = re.sub(r"[^A-Za-z0-9_.-]", "-", f"{config.NAME}-upkeep-{stem(slug)}-{time.time_ns()}")
    cmd = agents.command(preset, prompt_path, facts, extra)
    found = agents.start(cmd, path, log, env, spawn=start, unit=unit, heading=agents.heading(what, preset), render=agents.renderer(preset), after=ending(done, slug))
    review.remember_agent({**found, "done": done, "reserved": slug})  # the run keeps the agent slot between launches
    count = "ci_launches" if role == "ci" else "launches"
    state.update(run={**found, "done": done, "log": log, "agent": agents.label(preset)}, log=log, **{count: state.get(count, 0) + 1})


def launch(slug: str, state: Dict[str, Any], at: datetime.datetime, start: Callable[..., Any]) -> None:
    """Clone, pick the folder and start the first agent in the clone; `state` takes what is learned on the way, so that
    a failure leaves it as far as it got. Raises agents.Error."""
    chosen(state), chosen(state, review=True)  # before the clone: no agent, no run
    state["branch"] = f"{BRANCH}{at:%Y%m%d-%H%M}"
    state["branch"], state["default"], state["base"], names = clone(slug, state["branch"])
    if not names:
        raise agents.Error("no source files to upkeep")
    state["folder"] = pick(names, state["folder"])
    agents.remove(named(slug, "summary.md"))
    start_agent(slug, state, at, start, "implement", prompt(state["pass"], state["folder"], template=repo_template(clone_path(slug), state["base"])))


def commit(
    slug: str,
    state: Dict[str, Any],
    fallback: str = "",
    *,
    kind: Optional[str] = None,
    scope: Optional[str] = None,
) -> None:
    """Commit what the agent changed, with its summary's first line as the subject (`fallback` when it wrote none);
    nothing when it left nothing (an agent that committed itself too). Raises agents.Error."""
    where = clone_path(slug)
    if not must(where, "status", "--porcelain").strip():
        return
    text = github.redact(pr.read_plain(named(slug, "summary.md"))).strip()
    rest = pr.body_of(text)
    must(where, "add", "-A")
    git(where, "commit", "-q", "-m", title_of(text, state["folder"], fallback, kind=kind, scope=scope), *(["-m", rest] if rest else []), env=identity(where))
    if must(where, "status", "--porcelain").strip():
        raise agents.Error("git commit failed: the changes are still uncommitted")


def title_of(
    text: str,
    folder: str,
    fallback: str = "",
    *,
    kind: Optional[str] = None,
    scope: Optional[str] = None,
) -> str:
    """The summary's first line in Conventional Commits form, at most TITLE_MAX characters."""
    resolved_kind = kind or ("fix" if bugs(text) else "refactor")
    resolved_scope = pr.scope_of(folder) if scope is None else scope
    default_fallback = fallback or (f"simplify {folder}" if folder and folder != "." else "simplify root")
    return pr.conventional_title(text, kind=resolved_kind, scope=resolved_scope, fallback=default_fallback)


def start_reviewer(slug: str, state: Dict[str, Any], at: datetime.datetime, start: Callable[..., Any], keep_head: bool = False) -> None:
    """Start the reviewer in the same clone, committing the change unless this is a retry of the stopped head."""
    if not keep_head:
        commit(slug, state)
    state.pop("sent", None)  # each review starts the rules' send-backs afresh, a retry's too
    verdict_path = named(slug, f"verdict-{at:%Y%m%d-%H%M%S}.md")
    agents.remove(verdict_path)  # one from this second's earlier reviewer is not this one's
    state["verdict"] = verdict_path
    head = state["reviewed"] = must(clone_path(slug), "rev-parse", "HEAD").strip()
    summary = github.redact(review.read(named(slug, "summary.md")) or "")
    state["bugs"] = bugs(summary)  # what this review sees, so a fix dropped and another added later is new
    audit = github.redact(review.read(named(slug, "audit.md")) or "")
    start_agent(slug, state, at, start, "review", review_prompt(state, summary, head, audit), {"verdict": verdict_path, "sha": head})


def begin(state: Optional[Dict[str, Any]], at: datetime.datetime) -> Dict[str, Any]:
    """A new run, which counts as the repo's turn from its start; the folder of the last run stays until this one picks."""
    stamped = stamp(at)
    return {
        "pass": "simplify", "folder": (state or {}).get("folder", ""), "started": stamped, "serviced": stamped,
        "phase": "implementing", "branch": "", "base": "", "default": "", "pr": None, "reason": "", "log": "", "at": stamped,
        "run": None, "launches": 0, "findings": "", "verdict": "", "reviewed": "", "ci": {"failed": []}, "ci_launches": 0, "pushed": None,
    }  # fmt: skip


def waits(slug: str, state: Optional[Dict[str, Any]], warn: Callable[[str], object], wait: float = 0) -> str:
    """What a repo's last run left open, draft or ready, as the words for it ("PR #12"), else "". Its state is read from
    GitHub: a merged PR ends the wait for good, a closed one is read again for the owner may reopen it (it is a draft
    again then). A read that failed, or a repo another step holds, leaves
    it waiting, unless it lets go within `wait` seconds."""
    number, phase = ((state or {}).get("pr") or {}).get("number"), (state or {}).get("phase")
    if not number or phase == "merged":
        return ""
    label = f"PR #{number}"
    try:
        found = pr_view(slug, number)
    except agents.Error as error:
        warn(f"upkeep {slug}: {label}: {error}")
        return label
    status = found["state"]
    new = status.lower() if status in ("MERGED", "CLOSED") else ("draft" if phase == "closed" else phase)
    if new != phase:
        with lock(slug, wait) as mine:
            held = load(slug) or {}
            if not mine or (held.get("pr") or {}).get("number") != number or held.get("phase") in LIVE:  # or a run began since
                return label
            if held.get("phase") == "merged":
                return ""  # another step already recorded this merge
            if new == "merged":
                record_merge(slug, held, found, now())
            save(slug, {**held, "phase": new, "reason": ""})  # its `at` stays: a clone kept for the user goes when sweep says
    return "" if new in ("merged", "closed") else label


def tend(
    say: Callable[[str], object], spawn: Optional[Callable[..., Any]] = None, clock: Optional[Callable[[], datetime.datetime]] = None,
    only: Optional[str] = None, force: bool = False,
) -> List[str]:  # fmt: skip
    """After the forks: take the next step of each loop that waits for its checks or whose agent ended unseen, sweep what
    upkeep left behind, then start the agent on at most one due repo, in slug order, when the machine's one agent slot is
    free. `only` names the repo; `force` starts it whether due or not, unless its loop is live. Returns the warnings."""
    warnings: List[str] = []

    def warn(line: str) -> None:
        line = github.redact(line)
        say(f"WARN {line}")
        warnings.append(line)

    def said(line: object) -> None:  # the steps' own warnings count as this run's
        if str(line).startswith("WARN "):
            warnings.append(str(line)[5:])
        say(line)

    start = spawn or globals()["spawn"]  # the module's own, unless one is given
    clock = clock or now
    try:
        held, on = config.upkeep(), config.upkeep_slugs()
        if only and only not in on:
            warn(f"{only}: not switched on")
            return warnings
        at = clock()
        after = slot(at, held["schedule"])
        holding: Dict[str, str] = {}
        for slug in [only] if only else sorted(set(on) | set(held["repos"])):  # a repo switched off may have a loop to end
            state = load(slug)
            if state and (state.get("phase") == "checks" or (state.get("phase") in ACTIVE and review.finished(state.get("run") or {})[0]) or retry_due(state, at)):
                advance(slug, said, clock, start=start)  # its agent ended and its wake was lost, or its checks are due a look
            state = load(slug)
            if not (state and state.get("phase") in LIVE):
                holding[slug] = waits(slug, state, warn)  # read before the loop below, which stops at the first repo it starts
            watched(slug, load(slug), said)  # a watcher whose subscription ran out is started again
        if not only:
            sweep(at)
        for slug in [only] if only else on:
            state = load(slug)
            if keeps_run(state):
                continue
            label = holding[slug] if slug in holding else waits(slug, state, warn)  # its reviewer may have opened the PR since
            if label:  # one open PR per repo: the next run waits for the user to merge or close it
                if force:
                    say(f"upkeep {slug}: waiting on {label}")
                continue
            if not (force or due(state, after)):
                continue
            with review.agent_slot(slug) as free:
                if not free:
                    say("upkeep: waiting for the agent")
                    break
                with lock(slug) as mine:
                    if not mine:
                        continue
                    state = begin(load(slug), at)
                    state["log"] = named(slug, f"run-{at:%Y%m%d-%H%M%S}.log")  # before the clone, which can fail into it
                    try:
                        launch(slug, state, at, start)
                        say(f"upkeep {slug}: started on {state['folder']}")
                    except (agents.Error, OSError) as error:  # it was the repo's turn all the same
                        failed(state, error)
                        warn(f"upkeep {slug}: {state['reason']}")
                        state["run"] = None
                    save(slug, state)
                    notify_stall(slug, state)
                    break
    except (config.ConfigError, OSError) as error:
        warn(f"upkeep: {error}")
    return warnings


def look(slug: str, state: Dict[str, Any], at: datetime.datetime, stop: str = "") -> Dict[str, Any]:
    """What `step` needs: for a PR waiting for its checks, what `read_checks` has of GitHub; else whether the agent or the
    reviewer is done, its exit code and log, whether the agent left anything to commit, and the reviewer's verdict file.
    `stop` is why the loop is to end, when upkeep or its merge was switched off."""
    run_ = state.get("run") or {}
    if state.get("phase") == "checks":
        return {"done": True, "stop": stop} if stop else read_checks(slug, state, at)
    done, code = review.finished(run_)
    seen: Dict[str, Any] = {
        "done": done, "code": code, "log": review.tail(run_.get("log", ""), begins=run_.get("from", 0)) if done else "", "changed": False, "error": "", "verdict": None,
        "stop": stop, "ended": review.ended(run_),
    }  # fmt: skip
    if done and state.get("phase") == "reviewing":
        seen["verdict"] = review.read_verdict(state.get("verdict") or "")
    if done and code == 0:
        try:
            restore_config(slug)
            was = state.get("ci_from") if state.get("phase") == "fixing-ci" else state["base"]  # what the agent started from
            seen["changed"] = bool(must(clone_path(slug), "status", "--porcelain").strip()) or must(clone_path(slug), "rev-parse", "HEAD") != was
            if state.get("phase") == "reviewing":
                seen["head"] = must(clone_path(slug), "rev-parse", "HEAD").strip()
            elif state.get("phase") in ("implementing", "fixing"):  # for the rules checked before the review
                seen["summary"] = review.read(named(slug, "summary.md")) or ""
                seen["audit"] = review.read(named(slug, "audit.md")) or ""
                start = state.get("reviewed") or state["base"]  # what this round started from
                seen["tests_first"] = bool(new_bugs(state, seen["summary"])) and tests_first(clone_path(slug), start)
        except agents.Error as error:
            seen["error"] = str(error)
    return seen


def review_line_of(state: Dict[str, Any]) -> str:
    """The body's line on the review, with its blank line after: the reviewer as it launched, or for a run saved before
    that was kept, as its pinned choice resolves now; "" when no reviewer ran or none can be named."""
    who = state.get("reviewer")
    try:
        who = who or (review.who_of(chosen(state, review=True)) if "review_choice" in state else None)
    except agents.Error:
        who = None
    return review.review_line(who, state.get("launches", 1)) + "\n\n" if who else ""


def publish(slug: str, state: Dict[str, Any], draft: bool) -> Dict[str, Any]:
    """Push the branch, as the reviewer saw it, and open the PR; returns the PR. Raises agents.Error."""
    branch, folder, where = state["branch"], state["folder"], clone_path(slug)
    if not branch.startswith(BRANCH):
        raise agents.Error(f"won't push {branch}: only {BRANCH}* branches are pushed")
    text = github.redact(pr.read_plain(named(slug, "summary.md"))).strip()
    title = title_of(text, folder)
    description = pr.format_upkeep_body(
        pr.body_of(text),
        folder=folder,
        summary_line=title,
        template=repo_template(where, state.get("base") or "HEAD"),
        guide=pr.pr_skill(),
    )
    must(where, "push", "-q", github.remote_url(slug), f"HEAD:refs/heads/{branch}")  # plain: never forced, and to the repo's own URL
    tmp = tmp_dir(slug)
    os.makedirs(tmp, mode=0o700, exist_ok=True)
    body = os.path.join(tmp, "body.md")
    agents.write_private(body, f"{description}\n\n" + review_line_of(state) + CLOSING.format(folder) + "\n")
    args = ["pr", "create", "--base", state["default"], "--head", branch, "--title", title, "--body-file", body, *(["--draft"] if draft else [])]
    code, out = github.gh(slug, *args, json_out=True)
    found = re.search(r"/pull/(\d+)\s*$", out)
    if code or not found:
        raise agents.Error(f"gh pr create failed (exit {code}): {whole(out)}")
    state["pr_summary"] = changelog.plain_lines(text)  # release and CI fixes can both remove the original summary
    state["pr_title"] = title
    opened = {"number": int(found.group(1)), "url": out.strip().splitlines()[-1]}
    if draft:
        notify_pr(slug, "draft", "Upkeep draft opened", opened, title, state["pr_summary"])
    return opened


def pr_view(slug: str, number: int) -> Dict[str, str]:
    """The PR's state, head, title and merge date, as `gh pr view` has them. Raises agents.Error."""
    code, out = github.gh(slug, "pr", "view", str(number), "--json", "state,headRefOid,title,mergedAt", json_out=True)
    try:
        if code:
            raise ValueError(whole(out))
        found = json.loads(out)
        return {"state": str(found["state"]), "head": str(found["headRefOid"]), "title": str(found.get("title") or ""), "mergedAt": str(found.get("mergedAt") or "")}
    except (ValueError, KeyError, TypeError) as error:
        raise agents.Error(f"gh pr view failed (exit {code}): {error}") from None


def read_checks(slug: str, state: Dict[str, Any], at: datetime.datetime) -> Dict[str, Any]:
    """What `settle` needs of a PR waiting for its checks: its state and head, and while it is open the judgment of the
    head's checks, with the failed ones' logs. A read that failed is the `error`."""
    seen: Dict[str, Any] = {"done": True, "error": "", "pr": {}, "checks": "", "failed": [], "log": "", "runs": [], "ran": ""}
    number, base, pushed = (state.get("pr") or {}).get("number"), state.get("default", ""), state.get("pushed") or {}

    def first_seen(sha: str) -> datetime.datetime:
        return datetime.datetime.fromisoformat(pushed["at"])

    try:
        seen["pr"] = pr_view(slug, number)  # type: ignore[arg-type]
        if seen["pr"]["state"] != "OPEN":
            return seen
        head = seen["pr"]["head"]
        if pushed.get("sha") != head:  # one the engine didn't push: its first look is when it counts from, kept for the next
            pushed = seen["pushed"] = {"sha": head, "at": stamp(at)}
        seen["checks"], seen["failed"] = ci.judge(slug, head, first_seen, False, base=base, cla=True, clock=lambda: at)
        if seen["checks"] == "missing":
            seen["ran"] = "its required checks didn't all run" if ci.required_checks(slug, base) else "no checks ran, though it has workflows"
        elif seen["checks"] == "failed":
            seen["log"], seen["runs"] = ci.failures(slug, number, seen["failed"])  # type: ignore[arg-type]
    except ci.Failed as error:  # the reason's first words, then gh's whole answer
        seen["error"] = github.redact(f"{first_words(str(error))}: {error.output.strip()}" if error.output else str(error))
    except (agents.Error, ValueError, KeyError) as error:
        seen["error"] = github.redact(str(error))
    return seen


def push(slug: str, state: Dict[str, Any], at: datetime.datetime, reviewed: bool = False) -> None:
    """Push the reviewed commit or commit and push the CI agent's fix. Never force the PR's branch."""
    where, branch = clone_path(slug), state["branch"]
    if not branch.startswith(BRANCH):
        raise agents.Error(f"won't push {branch}: only {BRANCH}* branches are pushed")
    if not reviewed:
        failed_names = (state.get("ci") or {}).get("failed") or []
        fallback = f"fix failing checks: {', '.join(failed_names)}" if failed_names else "fix failing checks"
        commit(slug, state, fallback, kind="fix", scope="ci")
    head = state["reviewed"] if reviewed else must(where, "rev-parse", "HEAD").strip()
    must(where, "push", "-q", github.remote_url(slug), f"{head}:refs/heads/{branch}")
    state["pushed"] = {"sha": head, "at": stamp(at)}


def catch_up(slug: str, state: Dict[str, Any]) -> None:
    """Bring the run's clone to the PR head that was judged, which someone else may have pushed to, and keep it as the
    head the CI agent starts from. Raises agents.Error."""
    where, head = clone_path(slug), (state.get("pushed") or {}).get("sha") or ""
    if not head:
        raise agents.Error("there is no PR head to start the CI agent from")
    if must(where, "rev-parse", "HEAD").strip() != head:
        must(where, "fetch", "-q", github.remote_url(slug), f"refs/heads/{state['branch']}")
        must(where, "reset", "-q", "--hard", head)
    state["ci_from"] = head


def rerun(slug: str, state: Dict[str, Any]) -> None:
    """Run the failed jobs of the failed checks again, for a failure the agent found nothing to fix in. Raises agents.Error."""
    runs = (state.get("ci") or {}).get("runs") or []
    if not runs:
        raise agents.Error("the CI agent changed nothing and there is no failed run to run again")
    for run_id in runs:
        code, out = github.gh(slug, "run", "rerun", str(run_id), "--failed", json_out=True)
        if code:
            raise agents.Error(f"gh run rerun failed (exit {code}): {whole(out)}")


def merge(slug: str, state: Dict[str, Any], head: str) -> Optional[Dict[str, str]]:
    """Squash-merge the judged head and delete its branch. Return merge details if someone else merged it first, an
    empty dict on success, or None if the head moved and needs judging again. Raises agents.Error when GitHub refuses."""
    number = state["pr"]["number"]
    if not state["branch"].startswith(BRANCH):
        raise agents.Error(f"won't delete {state['branch']}: only {BRANCH}* branches are deleted")
    code, out = github.gh(slug, "pr", "merge", str(number), "--squash", "--delete-branch", "--match-head-commit", head, json_out=True)
    if not code:
        return {}
    try:
        found = pr_view(slug, number)
    except agents.Error:
        found = {"state": "OPEN", "head": head}
    if found["state"] == "MERGED":
        return found
    if found["head"] != head:
        return None
    raise agents.Error(f"gh pr merge failed (exit {code}): {whole(out)}")


def release(slug: str) -> None:
    """Let go of what a loop that is over used: its clone, scratch files, summary and kept git config. Its logs and
    verdicts stay for agents.KEPT."""
    for path in (clone_path(slug), tmp_dir(slug), named(slug, "summary.md"), named(slug, "audit.md"), trusted_config(slug)):
        agents.remove(path)


RUN = re.compile(r"(?:implement|review|fix|ci)-\d{8}-\d{6}\.(?:log|done)|run-\d{8}-\d{6}\.log|verdict-\d{8}-\d{6}\.md")  # the files of one agent start
OWN = re.compile(rf"state\.json|lock|summary\.md|gitconfig|clone|tmp|{RUN.pattern}")


def owned() -> Dict[str, List[str]]:
    """Upkeep's names in each repo's folder, by its stem: its files, its clone and its temp folder. Anything else in the
    upkeep folder is not upkeep's to remove."""
    found: Dict[str, List[str]] = {}
    try:
        stems = os.listdir(upkeep_dir())
    except OSError:
        return found
    for key in stems:
        names = mine_in(key)
        if names:
            found[key] = names
    return found


def mine_in(key: str) -> List[str]:
    """Upkeep's names in the folder of the repo with this stem, none when it is no folder of upkeep's."""
    folder = os.path.join(upkeep_dir(), key)
    if key.startswith(".") or os.path.islink(folder) or not os.path.isdir(folder):
        return []
    try:
        return [name for name in os.listdir(folder) if OWN.fullmatch(name)]
    except OSError:
        return []


def switched_on() -> set:
    return {stem(slug) for slug in config.upkeep_slugs()}


def leftovers() -> List[str]:
    """The repos switched off that still have files here, which only a run removes: what the timer stays for."""
    on = switched_on()
    return sorted(key for key, names in owned().items() if key not in on and not (names == ["state.json"] and (load(key) or {}).get("phase") == "closed"))


def sweep(at: Optional[datetime.datetime] = None) -> None:
    """Remove what upkeep left behind and nothing waits for: all the files of a repo switched off with no loop going (its
    state stays while a PR it left is not merged: it may be open, or reopened), a clone kept for the user once it is older than agents.KEPT, and the logs, verdicts and done files that old. A loop
    that is going on is left to its steps."""
    at = at or now()
    old = time.time() - agents.KEPT  # files age on the machine's clock, a repo waiting for the user on the loop's
    on = switched_on()
    for key, names in owned().items():
        state = load(key)
        if keeps_run(state):  # a usage limit's stop keeps its clone for the retry
            continue
        with lock(key) as mine:
            if not mine:
                continue
            where = lambda name: named(key, name)  # noqa: E731
            if key not in on:
                state = load(key) or {}
                for name in mine_in(key):  # the lock just taken too
                    if not (name == "state.json" and (state.get("pr") or {}).get("number") and state.get("phase") != "merged"):
                        if name.endswith(".done"):
                            review.release_done(where(name))
                        agents.remove(where(name))
                with contextlib.suppress(OSError):
                    os.rmdir(os.path.join(upkeep_dir(), key))  # once nothing is left in it
                continue
            try:
                waited = at - datetime.datetime.fromisoformat((state or {}).get("at", ""))
            except ValueError:
                waited = datetime.timedelta(0)
            if state and state.get("phase") in ("needs-you", "draft", "merged", "closed") and waited.total_seconds() > agents.KEPT:
                release(key)
            for name in names:
                with contextlib.suppress(OSError):
                    if RUN.fullmatch(name) and os.path.getmtime(where(name)) < old:
                        if name.endswith(".done"):
                            review.release_done(where(name))
                        agents.remove(where(name))


def perform(
    slug: str, state: Dict[str, Any], actions: List[Dict[str, Any]], at: datetime.datetime, start: Optional[Callable[..., Any]] = None,
    *, pr: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:  # fmt: skip
    """Do what `step` said: start the reviewer, the fixer or the CI agent, publish, push a CI fix, run failed jobs again or
    merge. A failure leaves the repo needing the user."""
    start = start or globals()["spawn"]  # the module's own, unless one is given
    for action in actions:
        try:
            if action["do"] == "publish":
                state["pr"] = publish(slug, state, action["draft"])
                state["pushed"] = {"sha": state["reviewed"], "at": stamp(at)}
            elif action["do"] == "implement":
                start_agent(slug, state, at, start, "implement", prompt(state["pass"], state["folder"], template=repo_template(clone_path(slug), state["base"])))
            elif action["do"] == "review":
                start_reviewer(slug, state, at, start)
            elif action["do"] == "fix":
                start_agent(slug, state, at, start, "fix", with_findings(prompt(state["pass"], state["folder"], template=repo_template(clone_path(slug), state["base"])), state["findings"]))
            elif action["do"] == "again":  # sent back before the review: its prompt, then the rule it broke
                role, text = "implement", prompt(state["pass"], state["folder"], template=repo_template(clone_path(slug), state["base"]))
                if state["phase"] == "fixing":
                    role, text = "fix", with_findings(text, state["findings"])
                note = NOTES[state["sent"][-1]]
                start_agent(slug, state, at, start, role, f"{text.rstrip()}\n\n# Before the review\n\n{note}\n")
            elif action["do"] == "ci-fix":
                agents.remove(named(slug, "summary.md"))  # the fix's own, not the change's
                catch_up(slug, state)
                start_agent(slug, state, at, start, "ci", ci_prompt(state))
            elif action["do"] == "push":
                push(slug, state, at, reviewed=action.get("reviewed", False))
            elif action["do"] == "rerun":
                rerun(slug, state)
            elif action["do"] == "merge":
                merged = merge(slug, state, action["head"])
                if merged is None:
                    state.update(phase="checks", reason="")
                else:
                    pr = {**(pr or {}), **merged}
        except (agents.Error, OSError) as error:
            failed(state, error)
    if state["phase"] == "merged":
        record_merge(slug, state, pr or {}, at)
    return state


def told(state: Dict[str, Any]) -> str:
    """What the engine says of the repo's state, for its log and the user."""
    number, ci_names = (state["pr"] or {}).get("number"), ", ".join((state.get("ci") or {}).get("failed") or [])
    return {
        "nothing": state["reason"],
        "needs-you": f"needs you: {state['reason']}",
        "implementing": f"the agent works on {state['folder']} again",
        "reviewing": f"the change from {state['folder']} is under review",
        "fixing": f"the agent fixes the findings on {state['folder']}",
        "fixing-ci": f"the CI agent fixes failed checks ({ci_names})",
        "checks": f"PR #{number} waits for its checks" + (f": {state['reason']}" if state["reason"] else ""),
        "merged": f"PR #{number} merged",
        "closed": f"PR #{number} was closed",
    }.get(state["phase"], f"PR #{number} opened as {state['phase']}, from {state['folder']}")


WAITING = ("checks", "draft")  # a PR waits on its checks, or on its owner to merge or close it


def watched(slug: str, state: Optional[Dict[str, Any]], say: Callable[[str], object]) -> None:
    """The watcher on the PR the repo waits on, if it is switched on and one does (see watch); else none."""
    waiting = state and state.get("phase") in WAITING and slug in config.upkeep_slugs()
    number = ((state or {}).get("pr") or {}).get("number") if waiting else None
    watch.keep("upkeep", slug, number, say, poll=bool(waiting) and (state or {}).get("phase") == "checks")  # merged once they pass


def manage_stop(
    slug: str, dismiss: bool, say: Callable[[str], object] = print, clock: Optional[Callable[[], datetime.datetime]] = None,
) -> Dict[str, Any]:
    """Dismiss a stopped run or give its current commit a fresh review, without taking another scheduled turn."""
    with lock(slug) as mine:
        if not mine:
            raise agents.Error("the upkeep run is busy")
        state = load(slug)
        if not state or state["phase"] != "needs-you":
            raise agents.Error("no stopped upkeep run")
        state.pop("retry", None)  # the owner's call, not the usage limit's
        at = (clock or now)()
        if dismiss:
            state.update(phase="dismissed", reason="", run=None, findings="", at=stamp(at))
            release(slug)
        else:
            if slug not in config.upkeep_slugs():
                raise agents.Error("upkeep is switched off")
            with review.agent_slot(slug) as free:
                if not free:
                    raise agents.Error("another agent is running")
                where = clone_path(slug)
                if not state.get("base") or not os.path.isdir(where):
                    raise agents.Error("the stopped run has no checkout to retry")
                restore_config(slug)
                if must(where, "symbolic-ref", "--short", "HEAD") != state["branch"]:
                    raise agents.Error("the stopped run is no longer on its branch")
                state.pop("findings_on", None)
                state.pop("unread", None)
                state.update(phase="reviewing", reason="", run=None, launches=0, ci_launches=0, at=stamp(at))
                try:
                    start_reviewer(slug, state, at, spawn, keep_head=True)
                except (agents.Error, OSError) as error:
                    failed(state, error)
                    agents.remove(tmp_dir(slug))
                save(slug, state)
                if state["phase"] == "needs-you":
                    notify_stall(slug, state)
                    raise agents.Error(state["reason"])
        if dismiss:
            save(slug, state)
            watched(slug, state, say)
        said = "dismissed the stopped run" if dismiss else "retrying the review"
        agents.note(state.get("log") or "", f"[engine] {said}")
        say(f"upkeep {slug}: {said}")
        return state


def wake(slug: str, say: Callable[[str], object]) -> None:
    """`watch`: the PR the repo waits on changed, or its watcher began: the step that reads it, after the step that may
    hold the repo; then the watcher it wants, which may be none."""
    state = advance(slug, say, wait=review.WAKE_WAIT)
    if state and state.get("phase") not in LIVE:
        waits(slug, state, lambda line: say(f"WARN {line}"), review.WAKE_WAIT)
    watched(slug, load(slug), say)


def advance(
    slug: str, say: Callable[[str], object] = print, clock: Optional[Callable[[], datetime.datetime]] = None, wait: float = 0,
    start: Optional[Callable[..., Any]] = None,
) -> Optional[Dict[str, Any]]:  # fmt: skip
    """The step after the repo's agent or reviewer, or the look at a PR's checks, when no other step holds the repo (within
    `wait` seconds); returns the state it left, None when the repo has none. A step that starts an agent waits, unsaved,
    for the machine's one agent slot, and the next tick takes it again."""
    with lock(slug, wait) as mine:
        state = load(slug)
        at = (clock or now)()
        retrying = retry_due(state, at) and slug in config.upkeep_slugs()
        if not mine or not state or (state.get("phase") not in LIVE and not retrying):
            return state
        stop = "" if slug in config.upkeep_slugs() else "upkeep was switched off"
        merging = config.upkeep()["repos"].get(slug, {}).get("merge") is True
        if state["phase"] == "checks" and not stop and not merging:
            stop = "merge was switched off"
        seen = {"done": True} if state["phase"] == "needs-you" else look(slug, state, at, stop)
        if not seen["done"]:
            return state
        log = state.get("log") or ""
        if state.get("run") and "code" in seen:  # the run's end and its verdict, in the log
            agents.note(log, f"[engine] {state['phase']}: the agent exited with code {seen['code']}")
            if state["phase"] == "reviewing":
                agents.note(log, f"[engine] verdict file:\n{seen['verdict'] or '(none)'}")
        was, reviewed = state.get("unread"), state["phase"] == "reviewing"
        after, actions = step(state, {**seen, "merge": merging}, at)
        if seen.get("error") and (after["phase"] == "needs-you" or after.get("unread") != was):  # a read failing alike, once
            agents.note(log, f"[engine] {seen['error']}")
        starts = any(action["do"] in ("implement", "review", "fix", "ci-fix", "again") for action in actions)
        before = starts and after["phase"] in ACTIVE  # said before the next agent's section, whose diagnostics are read from
        with review.agent_slot(slug) if starts else contextlib.nullcontext(True) as free:
            if not free:
                if "waiting for the agent" not in review.tail(log, 200):  # said once, not at each tick
                    agents.note(log, "[engine] waiting for the agent: the machine's one agent slot is taken")
                say("upkeep: waiting for the agent")
                if state["phase"] == "checks" and state.get("reason") and not after["reason"]:  # the read succeeded
                    state = {key: value for key, value in state.items() if key != "unread"}
                    state["reason"] = ""
                    save(slug, state)
                return state
            if before:
                agents.note(log, f"[engine] {told(after)}")
            state = perform(slug, after, actions, at, start, pr=seen.get("pr"))
            if reviewed and state["phase"] == "checks" and all(action["do"] in ("publish", "push") for action in actions):  # clean
                checked = look(slug, state, at, stop)
                if checked.get("checks") == "passed":  # its checks passed already: it merges now, not at the next run
                    state = perform(slug, *step(state, {**checked, "merge": merging}, at), at, start, pr=checked.get("pr"))
        if state["phase"] not in ACTIVE:
            agents.remove(tmp_dir(slug))  # the run that ended leaves no scratch files
        if state["phase"] in RELEASED:
            release(slug)
        save(slug, state)
        notify_stall(slug, state)
        watched(slug, state, say)
        warned = state["phase"] == "needs-you" or (state["phase"] == "checks" and state["reason"])
        said = told(state)
        if not (before and state["phase"] in ACTIVE):
            agents.note(log, f"[engine] {said}")
        say(f"{'WARN ' if warned else ''}upkeep {slug}: {github.redact(said)}")
        return state

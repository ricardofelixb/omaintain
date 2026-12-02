"""Upkeep of the user's own repos: on each scheduled day an agent simplifies the next folder in turn, in a fresh clone,
and the engine commits what it changed, pushes a branch and opens the PR. The agent only edits files.

`step` is the state machine, pure: it decides from what the engine saw after the agent (its exit, whether anything
changed, its log). `advance` gathers that under a lock per repo and `perform` does what `step` says. The repo's files
are under <state>/upkeep/, named <owner>-<name>: its state, its clone, one log per agent start, its summary and its
temp folder. The fork agents' own folder is not touched by their sweep."""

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

from engine import agents, config, github, review
from engine.sync import NOBODY

# Orchestrate's SOURCE, with its flags: the source files of a repo, not its tests, vendored, generated or built ones.
SOURCE = re.compile(
    r"^(?!.*(test|spec|generated|vendor|migration|docs?/|dist/|build/|node_modules|\.d\.ts\Z|\.min\.)).*\.(py|[jt]sx?|go|rs|swift|kt|rb)\Z",
    re.IGNORECASE,
)
# Today's /maintain prompt, word for word, `{}` the folder.
MAINTAIN = (
    "Start from the folder `{}`: look over the files directly in it (subfolders get their own turn), pick the one or "
    "two spots most worth simplifying, and simplify them and the code they connect to (what they import, what calls "
    "them, and sibling files with the same patterns). Delete dead code and needless abstractions, merge duplication, cut "
    "lines, and remove clear waste such as repeated work and needless database queries or API calls. Keep the PR "
    "focused on those spots and make no comment-only cuts. No behavior change. The code must not grow. If nothing is "
    "worth changing, change nothing."
)
PASSES = {"simplify": MAINTAIN}
BRANCH = "omaintain/upkeep-"  # before the date and time: the only branches the engine pushes
TITLE_MAX = 72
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


def brief(text: str, lines: int = 3) -> str:
    """The last non-blank lines of a log or a command's output, on one line and without tokens."""
    kept = [line.strip() for line in text.splitlines() if line.strip()][-lines:]
    return github.redact(" | ".join(kept))[:500]


def prompt(pass_: str, folder: str) -> str:
    """The unattended rules, then the pass with the folder put in."""
    with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "prompts", "upkeep.md"), encoding="utf-8") as f:
        rules = f.read()
    return f"{rules.rstrip()}\n\n{PASSES[pass_].replace('{}', folder, 1)}\n"


def step(state: Dict[str, Any], seen: Dict[str, Any], now: datetime.datetime) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """The next state and what to do, from what the engine saw after the agent: whether it is done, its exit code and
    log, whether anything changed, a git error, and whether the repo merges. The state given is left as it is. What
    `publish` does is taken as done; `perform` says otherwise when it failed."""
    state = dict(state)
    if state.get("phase") != "implementing" or not seen.get("done"):
        return state, []
    state["at"] = stamp(now)
    if seen.get("error"):
        reason = seen["error"]
    elif seen.get("code") != 0:
        code = seen.get("code")
        reason = f"the agent {'exited ' + str(code) if code is not None else 'stopped without an exit code'}: {brief(seen.get('log') or '')}"
    elif not seen.get("changed"):
        state.update(phase="nothing", reason=f"nothing to change in {state['folder']}")
        return state, []
    else:
        draft = not seen.get("merge")
        state.update(phase="draft" if draft else "open", reason="")
        return state, [{"do": "publish", "draft": draft}]
    state.update(phase="needs-you", reason=reason)
    return state, []


# -- files


def upkeep_dir() -> str:
    return os.path.join(config.state_dir(), "upkeep")


def named(slug: str, suffix: str = "") -> str:
    """The path of a file or folder of the repo, <owner>-<name> in the upkeep folder."""
    return os.path.join(upkeep_dir(), slug.replace("/", "-") + suffix)


def clone_path(slug: str) -> str:
    return named(slug)


def tmp_dir(slug: str) -> str:
    return os.path.join(upkeep_dir(), agents.TMP + slug.replace("/", "-"))


def load(slug: str) -> Optional[Dict[str, Any]]:
    """The repo's state, None when it has none or it can't be read."""
    try:
        with open(named(slug, ".json")) as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and isinstance(data.get("phase"), str) else None


def save(slug: str, state: Dict[str, Any]) -> None:
    agents.write_private(named(slug, ".json"), json.dumps(state, indent=2) + "\n")


def lock(slug: str, wait: float = 0) -> ContextManager[bool]:
    return review.hold(named(slug, ".lock"), wait)


def status_of(slug: str) -> Optional[Dict[str, Any]]:
    """What `upkeep status` says of the repo's run, None for a repo that has had none."""
    state = load(slug)
    return {key: state.get(key) for key in ("phase", "folder", "pr", "reason", "log", "at")} if state else None


# -- the engine's side


# The agent can write anywhere in its clone, .git included: the engine's own git commands, which hold the user's
# credentials, don't run the hooks or the file monitor it may have planted.
SAFE = ("-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false")


def git(where: str, *args: str, raw: bool = False, env: Optional[Dict[str, str]] = None) -> Tuple[int, str]:
    return github.run("git", *SAFE, *github.GIT_AUTH, "-C", where, *args, json_out=raw, raw=raw, env=env)


def must(where: str, *args: str, raw: bool = False) -> str:
    code, out = git(where, *args, raw=raw)
    if code:
        raise agents.Error(f"git {args[0]} failed (exit {code}): {brief(out, 5)}")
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
    return named(slug, ".gitconfig")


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
        os.makedirs(upkeep_dir(), mode=0o700, exist_ok=True)
        agents.remove(path)
    except OSError as error:
        raise agents.Error(f"can't make {path}: {error}") from None
    code, out = github.run("git", *github.GIT_AUTH, "clone", "-q", "--filter=blob:none", "--no-tags", github.remote_url(slug), path, cwd=upkeep_dir())
    if code:
        raise agents.Error(f"git clone failed (exit {code}): {brief(out, 5)}")
    default, base = must(path, "symbolic-ref", "--short", "HEAD"), must(path, "rev-parse", "HEAD")
    branch = free_branch(path, branch)
    must(path, "checkout", "-q", "-b", branch)
    for helper in ("", "!gh auth git-credential"):  # the empty one resets the user's own helpers
        must(path, "config", "--local", "--add", "credential.helper", helper)
    must(path, "config", "--local", "commit.gpgsign", "false")
    try:
        shutil.copyfile(os.path.join(path, ".git", "config"), trusted_config(slug))
    except OSError as error:
        raise agents.Error(f"can't keep the clone's git config: {error}") from None
    names = folders(must(path, "ls-tree", "-r", "--name-only", "-z", "HEAD", raw=True).split("\0"))
    return branch, default, base, names


def wrap(cmd: str, done: str, slug: str) -> str:
    """The run's command, then its exit code into the done file, then the repo's next step, on this machine."""
    return f"(\n{cmd}\n); echo $? > {shlex.quote(done)}; exec {shlex.quote(agents.ENTRY)} --here upkeep step {shlex.quote(slug)}"


def spawn(*args: Any, **kwargs: Any) -> Any:
    """How the agent is started; tests replace it."""
    return subprocess.Popen(*args, **kwargs)


def launch(slug: str, state: Dict[str, Any], at: datetime.datetime, start: Callable[..., Any]) -> None:
    """Clone, pick the folder, write the prompt and start the agent in the clone; `state` takes what is learned on the
    way, so that a failure leaves it as far as it got. Raises agents.Error."""
    preset = agents.chosen(config.upkeep()["agent"])
    if not preset:
        raise agents.Error("no agent is installed")
    state["branch"] = f"{BRANCH}{at:%Y%m%d-%H%M}"
    state["branch"], state["default"], state["base"], names = clone(slug, state["branch"])
    if not names:
        raise agents.Error("no source files to upkeep")
    state["folder"] = pick(names, state["folder"])
    path, tmp, summary = clone_path(slug), tmp_dir(slug), named(slug, ".summary.md")
    log, done = named(slug, f".implement-{at:%Y%m%d-%H%M%S}.log"), named(slug, f".implement-{at:%Y%m%d-%H%M%S}.done")
    try:
        for stale in (summary, done, tmp):
            agents.remove(stale)
        os.makedirs(tmp, mode=0o700)
        prompt_path = os.path.join(tmp, "prompt.md")
        agents.write_private(prompt_path, prompt(state["pass"], state["folder"]))
    except OSError as error:
        raise agents.Error(f"can't prepare the run: {error}") from None
    facts = agents.Facts(slug, state["default"], "", "", [], state["branch"], None, path)
    own = {"OMAINTAIN_SUMMARY": summary, "TMPDIR": tmp, "TMP": tmp, "TEMP": tmp}
    env = {k: v for k, v in {**os.environ, **identity(path), **own}.items() if k != "CI"}
    unit = re.sub(r"[^A-Za-z0-9_.-]", "-", f"{config.NAME}-upkeep-{slug.replace('/', '-')}-{time.time_ns()}")
    found = agents.start(wrap(agents.command(preset, prompt_path, facts), done, slug), path, log, env, spawn=start, unit=unit)
    review.remember_agent({**found, "done": done})
    state.update(run={**found, "done": done, "log": log, "agent": agents.label(preset)}, log=log)


def begin(state: Optional[Dict[str, Any]], at: datetime.datetime) -> Dict[str, Any]:
    """A new run, which counts as the repo's turn from its start; the folder of the last run stays until this one picks."""
    stamped = stamp(at)
    return {
        "pass": "simplify", "folder": (state or {}).get("folder", ""), "started": stamped, "serviced": stamped,
        "phase": "implementing", "branch": "", "base": "", "default": "", "pr": None, "reason": "", "log": "", "at": stamped,
        "run": None,
    }  # fmt: skip


def tend(
    say: Callable[[str], object], spawn: Optional[Callable[..., Any]] = None, clock: Optional[Callable[[], datetime.datetime]] = None,
    only: Optional[str] = None, force: bool = False,
) -> List[str]:  # fmt: skip
    """After the forks: start the agent on at most one due repo, in slug order, when the machine's one agent slot is free.
    `only` names the repo; `force` starts it whether due or not, unless its loop is active. Returns the warnings."""
    warnings: List[str] = []

    def warn(line: str) -> None:
        line = github.redact(line)
        say(f"WARN {line}")
        warnings.append(line)

    start = spawn or globals()["spawn"]  # the module's own, unless one is given
    clock = clock or now
    try:
        held, on = config.upkeep(), config.upkeep_slugs()
        if only and only not in on:
            warn(f"{only}: not switched on")
            return warnings
        at = clock()
        after = slot(at, held["schedule"])
        for slug in [only] if only else on:
            state = load(slug)
            if state and state.get("phase") == "implementing":
                if review.finished(state.get("run") or {})[0]:  # its agent ended and its wake was lost
                    state = advance(slug, say, clock)
                if state and state.get("phase") == "implementing":
                    continue
            if not (force or due(state, after)):
                continue
            with review.agent_slot() as free:
                if not free:
                    say("upkeep: waiting for the agent")
                    break
                with lock(slug) as mine:
                    if not mine:
                        continue
                    state = begin(load(slug), at)
                    try:
                        launch(slug, state, at, start)
                        say(f"upkeep {slug}: started on {state['folder']}")
                    except (agents.Error, OSError) as error:  # it was the repo's turn all the same
                        state.update(phase="needs-you", reason=github.redact(str(error)), run=None)
                        warn(f"upkeep {slug}: {state['reason']}")
                    save(slug, state)
                    break
    except (config.ConfigError, OSError) as error:
        warn(f"upkeep: {error}")
    return warnings


def look(slug: str, state: Dict[str, Any]) -> Dict[str, Any]:
    """What `step` needs: whether the agent is done, its exit code and log, and whether it left anything to publish."""
    run_ = state.get("run") or {}
    done, code = review.finished(run_)
    seen: Dict[str, Any] = {"done": done, "code": code, "log": review.tail(run_.get("log", "")) if done else "", "changed": False, "error": ""}
    if done and code == 0:
        try:
            restore_config(slug)
            seen["changed"] = bool(must(clone_path(slug), "status", "--porcelain").strip()) or must(clone_path(slug), "rev-parse", "HEAD") != state["base"]
        except agents.Error as error:
            seen["error"] = str(error)
    return seen


def publish(slug: str, state: Dict[str, Any], draft: bool) -> Dict[str, Any]:
    """Commit what the agent changed, push the branch and open the PR; returns the PR. Raises agents.Error."""
    branch, folder, where = state["branch"], state["folder"], clone_path(slug)
    if not branch.startswith(BRANCH):
        raise agents.Error(f"won't push {branch}: only {BRANCH}* branches are pushed")
    text = github.redact(review.read(named(slug, ".summary.md")) or "").strip()
    first, _, rest = text.partition("\n")
    title = (first.strip() or f"Simplify {folder}")[:TITLE_MAX]
    if must(where, "status", "--porcelain").strip():  # an agent that committed itself leaves nothing here
        must(where, "add", "-A")
        git(where, "commit", "-q", "-m", title, *(["-m", rest.strip()] if rest.strip() else []), env=identity(where))
        if must(where, "status", "--porcelain").strip():
            raise agents.Error("git commit failed: the changes are still uncommitted")
    must(where, "push", "-q", github.remote_url(slug), f"HEAD:refs/heads/{branch}")  # plain: never forced, and to the repo's own URL
    tmp = tmp_dir(slug)
    os.makedirs(tmp, mode=0o700, exist_ok=True)
    body = os.path.join(tmp, "body.md")
    agents.write_private(body, (f"{text}\n\n" if text else "") + CLOSING.format(folder) + "\n")
    args = ["pr", "create", "--base", state["default"], "--head", branch, "--title", title, "--body-file", body, *(["--draft"] if draft else [])]
    code, out = github.gh(slug, *args, json_out=True)
    found = re.search(r"/pull/(\d+)\s*$", out)
    if code or not found:
        raise agents.Error(f"gh pr create failed (exit {code}): {brief(out)}")
    return {"number": int(found.group(1)), "url": out.strip().splitlines()[-1]}


def perform(slug: str, state: Dict[str, Any], actions: List[Dict[str, Any]]) -> Dict[str, Any]:
    for action in actions:
        if action["do"] == "publish":
            try:
                state["pr"] = publish(slug, state, action["draft"])
            except (agents.Error, OSError) as error:
                state.update(phase="needs-you", reason=github.redact(str(error)))
    return state


def advance(
    slug: str, say: Callable[[str], object] = print, clock: Optional[Callable[[], datetime.datetime]] = None, wait: float = 0
) -> Optional[Dict[str, Any]]:  # fmt: skip
    """The step after the repo's agent, when no other step holds the repo (within `wait` seconds); returns the state it
    left, None when the repo has none."""
    with lock(slug, wait) as mine:
        state = load(slug)
        if not mine or not state or state.get("phase") != "implementing":
            return state
        seen = look(slug, state)
        if not seen["done"]:
            return state
        merge = config.upkeep()["repos"].get(slug, {}).get("merge") is True
        state, actions = step(state, {**seen, "merge": merge}, (clock or now)())
        state = perform(slug, state, actions)
        agents.remove(tmp_dir(slug))  # the run that ended leaves no scratch files
        save(slug, state)
        said = {
            "nothing": state["reason"],
            "needs-you": f"needs you: {state['reason']}",
        }.get(state["phase"], f"PR #{(state['pr'] or {}).get('number')} opened as {state['phase']}, from {state['folder']}")
        say(f"{'WARN ' if state['phase'] == 'needs-you' else ''}upkeep {slug}: {github.redact(said)}")
        return state

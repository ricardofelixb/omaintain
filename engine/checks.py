"""A fork's local checks: the user's command, run on the runner at the root of a clean checkout of a commit, for a
fork GitHub runs no checks of. One result per commit, kept in the state folder for every later run to read."""

from __future__ import annotations

import contextlib
import json
import os
import shlex
import signal
import subprocess
import sys
import time
from typing import Any, Callable, Dict, List, Optional

from engine import agents, config, deadline, github, review

CONTEXT = f"{config.NAME}/local-checks"  # the commit status a result is posted to GitHub as
POSTED = {"running": "pending", "passed": "success", "failed": "failure"}
LIMIT = 60 * 60  # seconds a check runs before it is stopped, and failed
GRACE = 60  # seconds past the limit its unit is killed after, should what stops it at the limit fail
TIMED_OUT = deadline.TIMED_OUT  # the exit code a stopped check is left with, as timeout(1) has
TAG = f"{config.NAME.upper()}_CHECK"  # in a check's environment, which all it starts inherits: what stop finds it by


def folder(slug: str) -> str:
    """Where a fork's checks are kept; not the agents' folder, which is cleared when its agent is done."""
    return os.path.join(config.state_dir(), "checks", slug.replace("/", "-"))


def named(slug: str, sha: str, suffix: str) -> str:
    return os.path.join(folder(slug), sha + suffix)


def record(slug: str, sha: str) -> Dict[str, Any]:
    """What is held of the commit's check: its command, log and done file, and how to tell it still runs; {} for none."""
    try:
        with open(named(slug, sha, ".json")) as f:
            held = json.load(f)
    except (OSError, ValueError):
        return {}
    return held if isinstance(held, dict) else {}


def state(slug: str, sha: str, command: str) -> str:
    """'running', 'passed' or 'failed'; '' for a commit to check: it has no check, or its check ended without an exit
    code (killed, or the runner went down), or ran another command than the fork's now. A check stops itself at the
    limit; one still running past it (started by an install from before, or its stop failed) is stopped here, and
    failed, as is one its deadline stopped that was killed before it wrote its exit code."""
    held = record(slug, sha)
    if not held:
        return ""
    done, code = review.finished(held)
    if not done and isinstance(held.get("at"), (int, float)) and time.time() - held["at"] >= LIMIT:
        stop(slug, held)
        done, code = True, TIMED_OUT
    elif done and code is None and os.path.exists(named(slug, sha, ".timedout")):
        agents.write_private(str(held["done"]), f"{TIMED_OUT}\n")  # its unit was killed while it cleaned up
        agents.remove(named(slug, sha, ".run"))
        code = TIMED_OUT
    if not done:
        return "running"
    if code is None or held.get("command") != command:
        return ""
    return "failed" if code else "passed"


def start(slug: str, sha: str, command: str, url: str, env: Dict[str, str], spawn: Callable[..., Any] = subprocess.Popen) -> None:
    """Run the command as the agents run: detached in the login shell, with a log and a temp folder of its own, and in
    a unit of its own whenever the user has a systemd session, so that stop can reach all it starts. It fetches its
    own checkout, so that no lock waits for it, and both folders go once it ended; its exit code is left in the done
    file."""
    prune(slug)
    run, log, done = named(slug, sha, ".run"), named(slug, sha, ".log"), named(slug, sha, ".done")
    where = os.path.join(run, "checkout")
    for left in (run, done, named(slug, sha, ".timedout")):
        agents.remove(left)
    os.makedirs(where, mode=0o700)
    fetch = f"{shlex.join(('git', *github.GIT_AUTH))} fetch -q --depth 1 {shlex.quote(url)} {shlex.quote(sha)}"
    checked = f"git init -q . && {fetch} && git checkout -q --detach FETCH_HEAD && (\n{command}\n)"
    unit = f"{config.NAME}-{slug.replace('/', '-')}-checks-{time.time_ns()}"
    # at the limit the deadline stops all it runs and exits 124, and the check ends as any does: recorded, folder gone
    limited = shlex.join([sys.executable, "-I", agents.DEADLINE, str(LIMIT), f"{TAG}={unit}", named(slug, sha, ".timedout"), agents.login_shell(), "-c", checked])
    cmd = f"(\n{agents.clearing(limited, run)}\n); echo $? > {shlex.quote(done)}"
    found = agents.start(cmd, where, log, env, spawn=spawn, unit=unit, tmp=os.path.join(run, "tmp"), contained=True, limit=LIMIT + GRACE, tag=f"{TAG}={unit}")
    save(slug, {**found, "sha": sha, "command": command, "done": done, "log": log, "at": time.time(), "tag": unit})


def stop(slug: str, held: Dict[str, Any]) -> None:
    """A check that ran over the limit, stopped with everything it started: its unit, else the session it was started
    in, and any process that left both but carries its tag; then ended as one that failed, its log saying why, and its
    folder gone as when a check ends."""
    if held.get("unit"):
        for verb in (("kill", "--signal=SIGKILL"), ("stop",)):  # the unit's processes, whatever group each is in
            with contextlib.suppress(OSError):
                subprocess.run(["systemctl", "--user", *verb, str(held["unit"])], check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    elif isinstance(held.get("pid"), int):
        with contextlib.suppress(OSError):
            os.killpg(held["pid"], signal.SIGKILL)  # it leads its own session: its group is all it started
    if held.get("tag"):
        deadline.kill_tagged(f"{TAG}={held['tag']}".encode())
    with contextlib.suppress(OSError), open(str(held.get("log") or os.devnull), "a") as log:
        log.write(f"\ntimed out after {LIMIT // 60} min: stopped\n")
    agents.write_private(named(slug, held["sha"], ".timedout"), "")
    agents.write_private(str(held["done"]), f"{TIMED_OUT}\n")
    agents.remove(named(slug, held["sha"], ".run"))


def save(slug: str, held: Dict[str, Any]) -> None:
    agents.write_private(named(slug, held["sha"], ".json"), json.dumps(held))


def post(slug: str, sha: str, found: str) -> str:
    """Post the check's state to GitHub as a commit status, which needs no Actions; once per state. '' or what went
    wrong, for the next run to try again."""
    held = record(slug, sha)
    if not held or held.get("posted") == found:
        return ""
    fields = (f"state={POSTED[found]}", f"context={CONTEXT}", f"description=Local checks {found} on the runner")
    code, out = github.gh(slug, "api", "-X", "POST", f"repos/{slug}/statuses/{sha}", *(part for field in fields for part in ("-f", field)))
    if code:
        return f"posting the local checks of {sha[:7]} to GitHub failed (exit {code}): {github.last(out)}"
    save(slug, {**held, "posted": found})
    return ""


def records(slug: str) -> List[Dict[str, Any]]:
    """What is held of each of the fork's checks."""
    with contextlib.suppress(OSError):
        held = [record(slug, name[: -len(".json")]) for name in os.listdir(folder(slug)) if name.endswith(".json")]
        return [one for one in held if isinstance(one.get("at"), (int, float)) and isinstance(one.get("sha"), str)]
    return []


def report(slug: str) -> List[str]:
    """Post each result GitHub doesn't have yet, whichever commit it is of: a run reads only the heads of now, and a
    result may be of a PR that merged since or of a branch that moved on. What went wrong, for the next run."""
    ended = [(one["sha"], state(slug, one["sha"], str(one.get("command")))) for one in records(slug)]
    return [problem for sha, found in ended if found in ("passed", "failed") and (problem := post(slug, sha, found))]


def latest(slug: str, command: str) -> Optional[Dict[str, str]]:
    """The fork's newest check, for the panel: its commit, state, log and whether it timed out; None when it has none."""
    held = records(slug)
    if not held:
        return None
    last = max(held, key=lambda one: one["at"])
    found = state(slug, last["sha"], command)  # which may stop it: what it holds is read after
    # stopped at the limit, by itself or here; not a command's own exit 124
    timed_out = found == "failed" and os.path.exists(named(slug, last["sha"], ".timedout"))
    return {"sha": last["sha"], "state": found, "log": str(last.get("log") or ""), "timedOut": timed_out}


def prune(slug: str, keep: float = agents.KEPT) -> None:
    """What the fork's checks of over a week ago left: results, logs, and the folders of one that was killed."""
    with contextlib.suppress(OSError):
        for name in os.listdir(folder(slug)):
            path = os.path.join(folder(slug), name)
            if time.time() - os.path.getmtime(path) > keep:
                agents.remove(path)

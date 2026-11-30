"""This machine's copies of the switched-on forks, brought to each fork's head.

A copy is a plugin copy, a direct child of Omarchy's plugins folder whose `origin` is the fork, updated with Omarchy's
own `omarchy plugin update <id> --yes`; or a clone, a git repository in the folders searched with a remote that is the
fork, fast-forwarded only when it is clean and on the fork's default branch. Any other copy is left alone with why:
nothing is ever reset, stashed, rebased or force-updated.

One job in, results out: `run(job)` takes {"version": 1, "folders": [...], "tasks": [{"kind": "fork", "slug",
"branch", "head", "command"}]}. The module uses the standard library alone and imports nothing of the engine, so that
the same file can be streamed to a machine without the plugin: `python3 - '<job>'` with this file on stdin prints the
results as one JSON line, the update commands' output under "log"."""

from __future__ import annotations

import datetime
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
from typing import Any, Dict, List, Optional, Tuple

VERSION = 1
PLUGINS = "~/.config/omarchy/plugins"
HOME = "~"  # searched one level down: a `git clone` run in the home folder
# Omarchy's own work folder first, then the usual homes of clones; each searched DEPTH levels down when it exists.
DEFAULT_FOLDERS = ["~/Work", "~/Projects", "~/projects", "~/Code", "~/code", "~/src", "~/dev", "~/git", "~/repos", HOME]
DEPTH = 3
SKIPPED = {"node_modules"}
FETCH_TIMEOUT = 60
PLUGIN_TIMEOUT = 300  # Omarchy's fetch has no timeout of its own
COMMAND_TIMEOUT = 900
PLUGIN_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")  # Omarchy's own, which also refuses ".."
GITHUB = re.compile(
    r"^(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(?:\.git)?/?$",
    re.IGNORECASE,
)
OPERATIONS = (("MERGE_HEAD", "merge"), ("rebase-merge", "rebase"), ("rebase-apply", "rebase"),
              ("CHERRY_PICK_HEAD", "cherry-pick"), ("REVERT_HEAD", "revert"))  # fmt: skip


def slug_of(url: str) -> Optional[str]:
    """The GitHub owner/repo a remote URL names, lower case; None for any other URL."""
    found = GITHUB.match(url.strip())
    return f"{found.group(1)}/{found.group(2)}".lower() if found else None


def git_env() -> Dict[str, str]:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    env.setdefault("GIT_SSH_COMMAND", "ssh -oBatchMode=yes")  # as Omarchy's plugin commands do
    return env


def git(path: str, *args: str, timeout: float = FETCH_TIMEOUT) -> Tuple[int, str]:
    """git in a copy, which never prompts: a credential it lacks fails instead of hanging the run."""
    try:
        done = subprocess.run(["git", "-C", path, *args], env=git_env(), stdin=subprocess.DEVNULL, capture_output=True,
                              timeout=timeout, check=False)  # fmt: skip
    except (OSError, subprocess.SubprocessError) as error:
        return 127, str(error)
    return done.returncode, (done.stdout.decode("utf-8", "replace") + done.stderr.decode("utf-8", "replace")).strip()


def out(path: str, *args: str) -> str:
    """What a git question answers, '' when it fails."""
    code, said = git(path, *args)
    return said if code == 0 else ""


def remotes(path: str) -> Dict[str, str]:
    """Each remote's fork, as its URL in the config says (before any insteadOf rewrite)."""
    found = {}
    for line in out(path, "config", "--get-regexp", r"^remote\..*\.url$").splitlines():
        key, _, url = line.partition(" ")
        slug = slug_of(url)
        if slug:
            found[key[len("remote.") : -len(".url")]] = slug
    return found


def is_clone(path: str) -> bool:
    """A repository's own folder; a linked worktree, whose .git is a file, is not: its main clone is the copy."""
    git_dir = os.path.join(path, ".git")
    return os.path.isdir(git_dir) and not os.path.islink(git_dir)


def search(folder: str) -> List[str]:
    """The clones in a folder, DEPTH levels down (the home folder one), following no symlink, skipping hidden
    folders and node_modules, and looking no further in a repository."""
    found: List[str] = []
    root = os.path.expanduser(folder)

    def visit(path: str, left: int) -> None:
        try:
            entries = sorted(os.scandir(path), key=lambda entry: entry.name)
        except OSError:
            return
        for entry in entries:
            if entry.name.startswith(".") or entry.name in SKIPPED or not entry.is_dir(follow_symlinks=False):
                continue
            if os.path.lexists(os.path.join(entry.path, ".git")):
                if is_clone(entry.path):
                    found.append(entry.path)
            elif left > 1:
                visit(entry.path, left - 1)

    if os.path.isdir(root) and not os.path.islink(root):
        visit(root, 1 if folder == HOME else DEPTH)
    return found


def find(folders: List[str], slugs: List[str]) -> List[Dict[str, Any]]:
    """The copies of the forks named: {"fork", "path", "kind", "remotes", "at"}, plugin copies first. A clone with
    remotes for two of them is a copy of each. A folder met twice for a fork (a plugin linked to a clone) counts once
    for it, as a plugin copy."""
    wanted = {slug.lower(): slug for slug in slugs}
    found: List[Dict[str, Any]] = []
    seen = set()
    plugins = os.path.expanduser(PLUGINS)
    try:
        names = sorted(os.listdir(plugins))
    except OSError:
        names = []
    candidates = [(os.path.join(plugins, name), "plugin") for name in names]
    for folder in folders:
        candidates += [(path, "clone") for path in search(folder)]
    for path, kind in candidates:
        real = os.path.realpath(path)
        if not os.path.isdir(os.path.join(path, ".git")):
            continue
        held = remotes(path)
        if kind == "plugin":
            held = {name: slug for name, slug in held.items() if name == "origin"}
        at = ""
        for fork in dict.fromkeys(wanted[slug] for slug in held.values() if slug in wanted):
            if (real, fork) in seen:
                continue
            seen.add((real, fork))
            at = at or out(path, "rev-parse", "HEAD")
            names_ = [name for name, slug in held.items() if wanted.get(slug) == fork]
            found.append({"fork": fork, "path": path, "kind": kind, "remotes": names_, "at": at})
    return found


def left_alone(current: str, branch: str, tracked: str, remote: str, operation: str, changed: bool) -> str:
    """Why a clone can't be fast-forwarded, from git's answers: its branch, the fork's default branch, the remote its
    branch tracks and the fork's remote, the operation in progress and whether tracked files changed; '' when it can."""
    if not current:
        return "not on a branch"
    if current != branch:
        return f"on branch {current}"
    if tracked and tracked != remote:
        return f"tracks {tracked}"
    if operation:
        return f"{operation} in progress"
    return "uncommitted changes" if changed else ""


def operation_of(path: str) -> str:
    git_dir = os.path.join(path, ".git")
    return next((name for marker, name in OPERATIONS if os.path.lexists(os.path.join(git_dir, marker))), "")


def why(said: str) -> str:
    """git's own words for a refusal: its first error, else its last line."""
    lines = said.splitlines()
    for line in lines:
        if line.startswith(("error: ", "fatal: ")):
            return line.split(": ", 1)[1].strip()
    return lines[-1].strip() if lines else ""


def update_clone(copy: Dict[str, Any], branch: str, head: str) -> Tuple[str, str]:
    """(state, reason) of a clone brought to its fork's head by fast-forward only: the head read, not a later one
    pushed since, so that what is reported is where the clone is."""
    path = copy["path"]
    current = out(path, "symbolic-ref", "--short", "-q", "HEAD")
    tracked = out(path, "config", f"branch.{current}.remote") if current else ""
    remote = tracked if tracked in copy["remotes"] else copy["remotes"][0]
    changed = bool(out(path, "status", "--porcelain", "--untracked-files=no"))
    reason = left_alone(current, branch, tracked, remote, operation_of(path), changed)
    if reason:
        return "left-alone", reason
    if git(path, "fetch", "--quiet", "--no-tags", remote, branch)[0]:
        return "failed", "fetch failed"
    if git(path, "merge-base", "--is-ancestor", head, "FETCH_HEAD")[0]:
        return "left-alone", f"{branch} moved since its head was read"
    if git(path, "merge-base", "--is-ancestor", "HEAD", head)[0]:
        return "left-alone", "has commits the fork lacks"
    code, said = git(path, "merge", "--ff-only", "--no-overwrite-ignore", "--quiet", head)
    return ("updated", "") if code == 0 else ("left-alone", why(said) or "git refused the merge")


def in_the_way(path: str, target: str) -> str:
    """Why a fast-forward to `target` would lose an untracked file, ignored ones too, by writing over it or deleting
    it; '' when none would. Git's own fast-forward overwrites ignored files, and Omarchy's cannot be told not to.
    Names stay git's bytes: a name that is not UTF-8 is a file all the same."""
    try:
        done = subprocess.run(["git", "-C", path, "diff", "--name-status", "--no-renames", "-z", "HEAD", target],
                              env=git_env(), stdin=subprocess.DEVNULL, capture_output=True, timeout=FETCH_TIMEOUT,
                              check=True)  # fmt: skip
    except (OSError, subprocess.SubprocessError):
        return "what the update brings could not be read"
    fields = done.stdout.split(b"\0")
    pairs = list(zip(fields[::2], fields[1::2]))
    gone = {name for status, name in pairs if status == b"D"}
    root = os.fsencode(path)
    for name in (name for status, name in pairs if status == b"A"):
        parts = name.split(b"/")
        for depth in range(1, len(parts) + 1):
            prefix = b"/".join(parts[:depth])
            where = os.path.join(root, prefix)
            # the file itself if anything is there; a folder on its way if it is a file or a symlink
            folder = depth < len(parts) and os.path.isdir(where) and not os.path.islink(where)
            if prefix not in gone and os.path.lexists(where) and not folder:
                return f"untracked {prefix.decode('utf-8', 'replace')} would be overwritten"
    return ""


def update_plugin(copy: Dict[str, Any], branch: str, head: str) -> Tuple[str, str]:
    """(state, reason) of a plugin copy after Omarchy's own update, judged by where its HEAD is: Omarchy's shell
    reload may fail where no shell runs, and the copy is updated all the same."""
    name = os.path.basename(copy["path"])
    if not PLUGIN_ID.match(name) or ".." in name:
        return "left-alone", "not a plugin id Omarchy accepts"
    # Omarchy rolls back a version that fails its validation with `reset --hard`, which would take the user's changes.
    if out(copy["path"], "status", "--porcelain", "--untracked-files=no"):
        return "left-alone", "uncommitted changes"
    # What Omarchy will merge is origin's HEAD: check that very commit, and only when it is the fork's head.
    if git(copy["path"], "fetch", "--quiet", "--no-tags", "origin", "HEAD")[0]:
        return "failed", "fetch failed"
    if out(copy["path"], "rev-parse", "FETCH_HEAD") != head:
        return "left-alone", f"origin's HEAD is not the head of {branch}"
    blocking = in_the_way(copy["path"], head)
    if blocking:
        return "left-alone", blocking
    try:
        done = subprocess.run(["omarchy", "plugin", "update", name, "--yes"], stdin=subprocess.DEVNULL,
                              capture_output=True, timeout=PLUGIN_TIMEOUT, check=False)  # fmt: skip
        said = (done.stdout + done.stderr).decode("utf-8", "replace")
    except (OSError, subprocess.SubprocessError) as error:
        said = str(error)
    if out(copy["path"], "rev-parse", "HEAD") == head:
        return "updated", ""
    lines = said.strip().splitlines()
    return "left-alone", lines[-1].strip() if lines else "omarchy plugin update did not reach the fork's head"


def run_command(command: str, path: str, slug: str, log: Optional[str]) -> str:
    """The fork's update command in a copy that just updated, through the user's login shell: "ok" or its failure.
    Its output goes to the log, or nowhere without one."""
    stamp = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
    try:
        sink = open(log, "a") if log else open(os.devnull, "w")
    except OSError as error:
        return f"update command failed ({error.strerror or error})"
    with sink:
        sink.write(f"== {stamp} {slug} {path}: {command}\n")
        sink.flush()
        try:
            process = subprocess.Popen([os.environ.get("SHELL") or "/bin/sh", "-lc", command], cwd=path,
                                       stdin=subprocess.DEVNULL, stdout=sink, stderr=subprocess.STDOUT,
                                       start_new_session=True)  # fmt: skip
        except OSError as error:
            sink.write(f"== {error}\n")
            return f"update command failed ({error.strerror or error})"
        try:
            code = process.wait(timeout=COMMAND_TIMEOUT)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)  # the command and anything it started
            process.wait()
            sink.write("== timed out\n")
            return "update command timed out"
        sink.write(f"== exit {code}\n")
    return "ok" if code == 0 else f"update command failed (exit {code})"


def run(job: Dict[str, Any], log: Optional[str] = None, found: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    """The job's tasks done: {"forks": {slug: {"head", "at", "copies": [{"path", "kind", "state", "reason",
    "command"}]}}}. `found` is what `find` already said of these forks."""
    tasks = [task for task in job["tasks"] if task.get("kind") == "fork"]
    if found is None:
        found = find(job["folders"], [task["slug"] for task in tasks])
    results: Dict[str, Any] = {"forks": {}}
    moved: Dict[str, str] = {}  # where a folder that is a copy of two forks went when the first one updated it
    for task in tasks:
        slug, head, command = task["slug"], task["head"], task.get("command") or ""
        done = []
        for copy in (copy for copy in found if copy["fork"] == slug):
            ran, real = None, os.path.realpath(copy["path"])
            if moved.get(real, copy["at"]) == head:
                state, reason = "current", ""
            elif copy["kind"] == "plugin":
                state, reason = update_plugin(copy, task["branch"], head)
            else:
                state, reason = update_clone(copy, task["branch"], head)
            if state == "updated":
                moved[real] = head
            if state == "updated" and command:
                ran = run_command(command, copy["path"], slug, log)
            done.append({"path": copy["path"], "kind": copy["kind"], "state": state, "reason": reason, "command": ran})
        at = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
        results["forks"][slug] = {"head": head, "at": at, "copies": done}
    return results


def main(argv: List[str]) -> int:
    """The job in the one argument done here, its results printed with what the update commands said, and nothing
    left behind."""
    with tempfile.TemporaryDirectory() as folder:
        log = os.path.join(folder, "updates.log")
        results = run(json.loads(argv[0]), log)
        try:
            with open(log, errors="replace") as f:
                results["log"] = f.read()
        except OSError:
            results["log"] = ""
    print(json.dumps(results))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

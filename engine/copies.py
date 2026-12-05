"""This machine's copies of the switched-on forks, brought to each fork's head.

An Omarchy plugin updates with `omarchy plugin update <id> --yes`. A clone fast-forwards on its default branch.
Both also match a fork by its parent at `origin`; they switch to the fork only after a safe update.

One job in, results out: `run(job)` takes {"version": 1, "folders": [...], "tasks": [{"kind": "fork", "slug",
"branch", "head", "parent", "command"}]}. The module uses the standard library alone and imports nothing of the engine, so that
the same file can be streamed to a machine without the plugin: `python3 - '<job>'` with this file on stdin prints the
results as one JSON line, the update commands' output under "log"."""

from __future__ import annotations

from contextlib import contextmanager
import datetime
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

VERSION = 1
PLUGINS = "~/.config/omarchy/plugins"
PI_AGENT = "~/.pi/agent"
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
    r"^(https://github\.com/|git@github\.com:|ssh://git@github\.com/)([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)(?:\.git)?/?$",
    re.IGNORECASE,
)
PI_REPO = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
PI_GIT = re.compile(
    r"^(?:git:)?(?:https?://github\.com/|ssh://git@github\.com/|git://github\.com/|"
    r"(?<=git:)(?:github\.com/|git@github\.com:))"
    r"(?P<repo>[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)(?:\.git)?/?(?:[@#](?P<ref>.+))?$",
    re.IGNORECASE,
)
OPERATIONS = (("MERGE_HEAD", "merge"), ("rebase-merge", "rebase"), ("rebase-apply", "rebase"),
              ("CHERRY_PICK_HEAD", "cherry-pick"), ("REVERT_HEAD", "revert"))  # fmt: skip


def slug_of(url: str) -> Optional[str]:
    """The GitHub owner/repo a remote URL names, lower case; None for any other URL."""
    found = GITHUB.match(url.strip())
    return found.group(2).lower() if found else None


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


def pi_copy_path(agent: str, repo: str) -> str:
    return os.path.join(agent, "git", "github.com", repo)


def pi_settings(raw: bytes) -> Dict[str, Any]:
    settings = json.loads(raw.decode("utf-8-sig"))
    return settings if isinstance(settings, dict) and isinstance(settings.get("packages"), list) else {}


def valid_pi_repo(repo: str) -> bool:
    return bool(PI_REPO.fullmatch(repo)) and not {".", ".."}.intersection(repo.split("/"))


def pi_source(entry: Any) -> Optional[re.Match[str]]:
    source = entry.get("source") if isinstance(entry, dict) else entry
    parsed = PI_GIT.fullmatch(source.strip()) if isinstance(source, str) else None
    return parsed if parsed and valid_pi_repo(parsed["repo"]) else None


def pi_paths(_folders: List[str]) -> List[str]:
    agent = os.environ.get("PI_CODING_AGENT_DIR", "").strip() or PI_AGENT
    return [os.path.abspath(os.path.expanduser(agent))]


def pi_sources(agent: str, slugs: List[str], parents: Dict[str, str]) -> List[Dict[str, Any]]:
    pi = shutil.which("pi")
    slugs = [slug for slug in slugs if valid_pi_repo(slug)]
    if not pi or not slugs:
        return []
    settings = os.path.join(agent, "settings.json")
    try:
        packages = pi_settings(Path(settings).read_bytes()).get("packages", [])
    except (OSError, ValueError):
        return []
    # Pi updates by repo identity, not by ref. One pinned declaration protects the whole checkout.
    sources: Dict[str, re.Match[str]] = {}
    for entry in packages:
        source = pi_source(entry)
        if source and (source["ref"] or source["repo"] not in sources):
            sources[source["repo"]] = source
    forks = {slug.lower(): slug for slug in slugs}
    found = []
    for repo, source in sources.items():
        direct = forks.get(repo.lower())
        matches = [direct] if direct else [fork for fork in slugs if parents.get(fork, "").lower() == repo.lower()]
        if not matches:
            continue
        path = pi_copy_path(agent, repo)
        at = out(path, "rev-parse", "HEAD") if is_clone(path) else ""
        for fork in matches:
            blocked = f"pinned to {source['ref']}" if source["ref"] else ""
            if not blocked and len(matches) > 1:
                blocked = "more than one switched-on fork has this parent"
            copy = {"fork": fork, "path": path, "at": at, "pi": os.path.abspath(pi), "settings": settings,
                    "source": source[0], "blocked": blocked}
            if not direct:
                copy.update(parent=parents[fork], destination=pi_copy_path(agent, fork), repo=repo)
            found.append(copy)
    return found


def plugin_paths(folders: List[str]) -> List[str]:
    root = os.path.expanduser(PLUGINS)
    try:
        return [os.path.join(root, name) for name in sorted(os.listdir(root))]
    except OSError:
        return []


def clone_paths(folders: List[str]) -> List[str]:
    return [path for folder in folders for path in search(folder)]


def find(folders: List[str], slugs: List[str], parents: Optional[Dict[str, str]] = None) -> List[Dict[str, Any]]:
    """The copies of the named forks. A folder met twice (a plugin linked to a clone) counts once per fork."""
    found = []
    seen = set()
    for kind, (paths, sources, _) in KINDS.items():
        for candidate in paths(folders):
            for copy in sources(candidate, slugs, parents or {}):
                path = copy.get("path", candidate)
                key = os.path.realpath(path), copy["fork"]
                if key not in seen:
                    seen.add(key)
                    found.append({**copy, "path": path, "kind": kind})
    return found


def git_sources(path: str, slugs: List[str], parents: Dict[str, str], plugin: bool) -> List[Dict[str, Any]]:
    if not os.path.isdir(os.path.join(path, ".git")):
        return []
    held = remotes(path)
    origin = held.get("origin")
    if plugin:
        held = {"origin": origin} if origin else {}
    at = None
    found = []
    for fork in slugs:
        names = [name for name, slug in held.items() if slug == fork.lower()]
        parent = parents.get(fork, "")
        follows_parent = origin and origin == parent.lower() and origin != fork.lower()
        if not (names or follows_parent):
            continue
        if at is None:
            at = out(path, "rev-parse", "HEAD")
        copy = {"fork": fork, "remotes": names, "at": at}
        if follows_parent:
            copy["parent"] = parent
            if sum(origin == other.lower() for other in parents.values()) > 1:
                copy["blocked"] = "more than one switched-on fork has this parent"
        found.append(copy)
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
    parent = copy.get("parent")
    remote = "origin" if parent else tracked if tracked in copy["remotes"] else copy["remotes"][0]
    code, status = git(path, "status", "--porcelain", "--untracked-files=no")
    if code:
        return "failed", "could not read git status"
    reason = left_alone(current, branch, tracked, remote, operation_of(path), bool(status))
    if reason:
        return "left-alone", reason
    old, new = "", ""
    if parent:
        if tracked != "origin" or out(path, "config", "--get-all", f"branch.{branch}.merge") != f"refs/heads/{branch}":
            return "left-alone", f"does not track origin/{branch}"
        old, new = fork_origin(path, copy["fork"], parent)
        if not new:
            return "left-alone", "origin is no longer a single URL for the parent"
    if git(path, "fetch", "--quiet", "--no-tags", new or remote, branch)[0]:
        return "failed", "fetch failed"
    if git(path, "merge-base", "--is-ancestor", head, "FETCH_HEAD")[0]:
        return "left-alone", f"{branch} moved since its head was read"
    if git(path, "merge-base", "--is-ancestor", "HEAD", head)[0]:
        return "left-alone", "has commits the fork lacks"
    code, said = git(path, "merge", "--ff-only", "--no-overwrite-ignore", "--quiet", head)
    return ("left-alone", why(said) or "git refused the merge") if code else switch_origin(path, old, new)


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


def fork_origin(path: str, fork: str, parent: str) -> Tuple[str, str]:
    """The old and new URLs for a switch, or empty strings when origin is no longer a single parent URL."""
    urls = out(path, "config", "--get-all", "remote.origin.url").splitlines()
    if len(urls) == 1 and slug_of(urls[0]) == parent.lower() and slug_of(f"https://github.com/{fork}.git"):
        found = GITHUB.fullmatch(urls[0].strip())
        if found:
            return urls[0], f"{found.group(1)}{fork}.git"
    return "", ""


def switch_origin(path: str, old: str, new: str) -> Tuple[str, str]:
    if old and (out(path, "config", "--get-all", "remote.origin.url") != old
                or git(path, "remote", "set-url", "origin", new)[0]):
        return "failed", "could not switch origin to the fork"
    return "updated", ""


def origin_override(url: str) -> Dict[str, str]:
    """Let Omarchy update from the fork without writing origin to disk before the update succeeds."""
    env = git_env()
    if url:
        count = int(env.get("GIT_CONFIG_COUNT") or "0")
        # remote.origin.url is multi-valued; an empty entry clears the preceding URLs.
        env.update({"GIT_CONFIG_COUNT": str(count + 2), f"GIT_CONFIG_KEY_{count}": "remote.origin.url",
                    f"GIT_CONFIG_VALUE_{count}": "", f"GIT_CONFIG_KEY_{count + 1}": "remote.origin.url",
                    f"GIT_CONFIG_VALUE_{count + 1}": url})
    return env


def update_plugin(copy: Dict[str, Any], branch: str, head: str) -> Tuple[str, str]:
    """(state, reason) of a plugin copy after Omarchy's own update, judged by where its HEAD is: Omarchy's shell
    reload may fail where no shell runs, and the copy is updated all the same."""
    path = copy["path"]
    name = os.path.basename(path)
    if not PLUGIN_ID.match(name) or ".." in name:
        return "left-alone", "not a plugin id Omarchy accepts"
    # Omarchy rolls back a version that fails its validation with `reset --hard`, which would take the user's changes.
    code, status = git(path, "status", "--porcelain", "--untracked-files=no")
    if code:
        return "failed", "could not read git status"
    if status:
        return "left-alone", "uncommitted changes"
    operation = operation_of(path)
    if operation:
        return "left-alone", f"{operation} in progress"
    old, new = "", ""
    if copy.get("parent"):
        old, new = fork_origin(path, copy["fork"], copy["parent"])
        if not new:
            return "left-alone", "origin is no longer a single URL for the parent"
    # What Omarchy will merge is origin's HEAD: check that very commit, and only when it is the fork's head.
    if git(path, "fetch", "--quiet", "--no-tags", new or "origin", "HEAD")[0]:
        return "failed", "fetch failed"
    if out(path, "rev-parse", "FETCH_HEAD") != head:
        return "left-alone", f"{'fork' if new else 'origin'}'s HEAD is not the head of {branch}"
    if new and git(path, "merge-base", "--is-ancestor", "HEAD", head)[0]:
        return "left-alone", "has commits the fork lacks"
    blocking = in_the_way(path, head)
    if blocking:
        return "left-alone", blocking
    if new and out(path, "rev-parse", "HEAD") == head:
        return switch_origin(path, old, new)
    try:
        done = subprocess.run(["omarchy", "plugin", "update", name, "--yes"], stdin=subprocess.DEVNULL, env=origin_override(new),
                              capture_output=True, timeout=PLUGIN_TIMEOUT, check=False)  # fmt: skip
        said = (done.stdout + done.stderr).decode("utf-8", "replace")
    except (OSError, subprocess.SubprocessError) as error:
        said = str(error)
    if out(path, "rev-parse", "HEAD") == head:
        return switch_origin(path, old, new)
    lines = said.strip().splitlines()
    return "left-alone", lines[-1].strip() if lines else "omarchy plugin update did not reach the fork's head"


@contextmanager
def pi_settings_lock(settings: str) -> Iterator[Path]:
    # Pi's settings manager also takes this directory lock. Never hold it while calling Pi.
    lock = settings + ".lock"
    os.mkdir(lock)
    try:
        yield Path(settings).resolve()
    finally:
        os.rmdir(lock)


def replace_pi_settings(path: Path, raw: bytes) -> None:
    mode = stat.S_IMODE(path.stat().st_mode)
    with tempfile.TemporaryDirectory(dir=path.parent) as folder:
        temp = Path(folder) / path.name
        temp.write_bytes(raw)
        temp.chmod(mode)
        os.replace(temp, path)


def switch_pi(copy: Dict[str, Any], source: str) -> Tuple[Optional[Tuple[bytes, bytes]], str]:
    """Switch only the matching unpinned entries. Save both snapshots in case Pi cannot install the fork."""
    with pi_settings_lock(copy["settings"]) as path:
        before = path.read_bytes()
        settings = pi_settings(before)
        packages = settings.get("packages", [])
        matches = []
        for index, entry in enumerate(packages):
            parsed = pi_source(entry)
            if not parsed or parsed["repo"] not in (copy["repo"], copy["fork"]):
                continue
            if parsed["ref"]:
                return None, f"{parsed['repo']} pinned to {parsed['ref']}"
            if parsed["repo"] == copy["repo"]:
                matches.append(index)
        if not matches:
            return None, "Pi settings no longer list the parent"
        for index in matches:
            entry = packages[index]
            packages[index] = {**entry, "source": source} if isinstance(entry, dict) else source
        after = (json.dumps(settings, indent=2, ensure_ascii=True, allow_nan=False) + "\n").encode("utf-8")
        replace_pi_settings(path, after)
        return (before, after), ""


def pi_checkout_block(path: str, fork: str, branch: str) -> str:
    if not os.path.lexists(path):
        return ""
    if os.path.islink(path) or not is_clone(path):
        return "not Pi's checkout of the fork"
    origin = pi_source("git:" + out(path, "config", "--get-all", "remote.origin.url"))
    if not origin or origin["repo"].lower() != fork.lower() or origin["ref"]:
        return "not Pi's checkout of the fork"
    code, status = git(path, "status", "--porcelain")
    if code:
        return "could not read git status"
    current = out(path, "branch", "--show-current")
    tracked = out(path, "rev-parse", "--abbrev-ref", "@{upstream}") if current else ""
    reason = left_alone(current, branch, tracked, f"origin/{branch}", operation_of(path), bool(status))
    if not reason and tracked and git(path, "merge-base", "--is-ancestor", "HEAD", "@{upstream}")[0]:
        return "has local commits ahead of its upstream"
    return reason


def call_pi_update(copy: Dict[str, Any], source: str) -> str:
    try:
        # A targeted Pi update still checks both scopes. An empty cwd keeps it out of project settings.
        with tempfile.TemporaryDirectory() as cwd:
            env = {**git_env(), "PI_CODING_AGENT_DIR": os.path.dirname(copy["settings"])}
            done = subprocess.run([copy["pi"], "update", source], cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                                  capture_output=True, timeout=COMMAND_TIMEOUT, check=False)  # fmt: skip
            return (done.stdout + done.stderr).decode("utf-8", "replace")
    except (OSError, subprocess.SubprocessError) as error:
        return str(error)


def update_pi(copy: Dict[str, Any], branch: str, head: str) -> Tuple[str, str]:
    path, source = copy.get("destination", copy["path"]), copy["source"]
    if blocked := pi_checkout_block(path, copy["fork"], branch):
        return "left-alone", blocked
    switched = None
    if copy.get("parent"):
        parsed = PI_GIT.fullmatch(source)
        assert parsed is not None  # Pi discovery supplied the validated source.
        source = source[:parsed.start("repo")] + copy["fork"] + source[parsed.end("repo"):]
        try:
            switched, reason = switch_pi(copy, source)
        except (OSError, ValueError) as error:
            return "failed", f"could not change Pi settings: {error}"
        if switched is None:
            return "left-alone", reason
    if is_clone(path) and out(path, "rev-parse", "HEAD") == head:
        return ("updated" if switched else "current"), ""
    said = call_pi_update(copy, source)
    if is_clone(path) and out(path, "rev-parse", "HEAD") == head:
        return "updated", ""
    reason = "pi update did not reach the fork's head" + (f": {why(said)}" if said.strip() else "")
    if switched:
        before, after = switched
        try:
            with pi_settings_lock(copy["settings"]) as settings:
                if settings.read_bytes() == after:
                    replace_pi_settings(settings, before)
        except OSError as error:
            reason += f"; could not restore Pi settings: {error}"
    return "failed", reason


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


# Each kind supplies its candidates, how they match forks, and how they follow one. Managed copies precede clones.
KINDS = {
    "plugin": (plugin_paths, lambda path, slugs, parents: git_sources(path, slugs, parents, True), update_plugin),
    "pi package": (pi_paths, pi_sources, update_pi),
    "clone": (clone_paths, lambda path, slugs, parents: git_sources(path, slugs, parents, False), update_clone),
}


def run(job: Dict[str, Any], log: Optional[str] = None, found: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    """Run each task and report its head, parent and copy results. `found` can reuse a local discovery pass."""
    tasks = [task for task in job["tasks"] if task.get("kind") == "fork"]
    parents = {task["slug"]: task["parent"] for task in tasks if isinstance(task.get("parent"), str)}
    if found is None:
        found = find(job["folders"], [task["slug"] for task in tasks], parents)
    results: Dict[str, Any] = {"forks": {}}
    moved: Dict[str, str] = {}  # where a folder that is a copy of two forks went when the first one updated it
    for task in tasks:
        slug, head, command = task["slug"], task["head"], task.get("command") or ""
        done = []
        for copy in (copy for copy in found if copy["fork"] == slug):
            path = copy["path"]
            ran, real = None, os.path.realpath(path)
            parent = copy.get("parent")
            before = moved.get(real, copy["at"])
            if copy.get("blocked"):
                state, reason = "left-alone", copy["blocked"]
            elif not parent and before == head:
                state, reason = "current", ""
            else:
                state, reason = KINDS[copy["kind"]][2](copy, task["branch"], head)
            if state == "updated":
                path = copy.get("destination", path)
                moved[os.path.realpath(path)] = head
                if command and before != head:
                    ran = run_command(command, path, slug, log)
            row = {"path": path, "kind": copy["kind"], "state": state, "reason": reason, "command": ran}
            if state == "updated" and parent:
                row["switchedFrom"] = parent
            done.append(row)
        at = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
        results["forks"][slug] = {"head": head, "parent": parents.get(slug, ""), "at": at, "copies": done}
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

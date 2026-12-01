"""The merge report: the facts of a merge of upstream that the resolver and the reviewer of a conflict both need, worked
out once by a command instead of by each agent by hand. Run in the agent's checkout, where HEAD is the merge or the
fixes on top of it, it says which files conflicted and how each was resolved, which of the fork's changes the result no
longer holds, and how the repo's quick checks do at HEAD and, for those that fail, at plain upstream. What it flags are
candidates for the agent to judge, not verdicts. It commits and pushes nothing."""

from __future__ import annotations

import collections
import contextlib
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
import time
from typing import Any, Dict, Iterator, List, Optional, Sequence, Tuple

from engine import config

DIFF_LINES = 60  # lines of a conflict's resolution shown; the rest is one git command away
WALKED = 50  # merges of HEAD's history looked at for the one of upstream
SIDES = (("fork", "^1"), ("upstream", "^2"))
HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)")
HUNK_LINES = 12  # lines of a dropped change shown
TIMEOUT = 600  # seconds a check may take
TAIL = 30  # lines of a check's output kept
KEPT = 30 * 86400  # seconds a check's result is remembered
HEADING = re.compile(r"^#{1,6}\s+(.*)")
ITEM = re.compile(r"[-*]\s+`([^`]+)`")
SCRIPTS = ("typecheck", "lint", "test:quick")  # the package.json scripts that are quick checks
RUNNERS = (("bun.lock", "bun"), ("bun.lockb", "bun"), ("pnpm-lock.yaml", "pnpm"), ("yarn.lock", "yarn"), ("", "npm"))


class Error(Exception):
    """The report can't be made; the message says why."""


def git(repo: str, *args: str, ok: Sequence[int] = (0,)) -> Tuple[int, str]:
    """git in the repo, with paths taken as written and no hook or LFS download run: its exit code, one of `ok`,
    and its stdout; bytes that aren't UTF-8 read as U+FFFD."""
    argv = ["git", "--literal-pathspecs", "-c", "core.hooksPath=/dev/null", "-C", repo, *args]
    try:
        done = subprocess.run(
            argv, env={**os.environ, "GIT_LFS_SKIP_SMUDGE": "1"}, stdin=subprocess.DEVNULL, capture_output=True, check=False
        )
    except OSError as error:
        raise Error(f"can't run git: {error}") from None
    if done.returncode not in ok:
        raise Error(f"git {args[0]} failed (exit {done.returncode}): {done.stderr.decode('utf-8', 'replace').strip()}")
    return done.returncode, done.stdout.decode("utf-8", "replace")


def find_merge(repo: str, named: Optional[str] = None) -> str:
    """The merge of upstream the report is about: the one named, else the newest merge on HEAD's own line whose second
    parent is upstream's (a commit of the `upstream` remote), else the newest merge there. Commits after it are fixes."""
    if named:
        merge = git(repo, "rev-parse", "--verify", "--quiet", f"{named}^{{commit}}", ok=(0, 1))[1].strip()
        if not merge or git(repo, "rev-parse", "--verify", "--quiet", f"{merge}^2", ok=(0, 1))[0]:
            raise Error(f"{named} is not a merge commit")
        if git(repo, "merge-base", "--is-ancestor", merge, "HEAD", ok=(0, 1))[0]:
            raise Error(f"{named} is not part of HEAD")
        return merge
    merges = git(repo, "rev-list", "--first-parent", "--merges", f"--max-count={WALKED}", "HEAD")[1].split()
    if not merges:
        raise Error("HEAD has no merge commit: merge upstream first")
    upstream = (m for m in merges if git(repo, "for-each-ref", "--count=1", "--contains", f"{m}^2", "refs/remotes/upstream")[1].strip())
    return next(upstream, merges[0])


def conflicts(repo: str, merge: str, head: str) -> List[Dict[str, Any]]:
    """Each file that conflicted when the merge is made again, with how the merge resolved it (the diff from the
    automatic merge and its conflict markers to the merge), whose side the merge's copy equals whole, whether a commit
    after the merge changed it, and whose side HEAD's copy equals whole once one did."""
    listed = git(repo, "merge-tree", "--write-tree", "--name-only", "--no-messages", "-z", f"{merge}^1", f"{merge}^2", ok=(0, 1))[1]
    found = []
    for file in sorted(set(filter(None, listed.split("\0")[1:]))):
        lines = git(repo, "show", "--remerge-diff", "--format=", merge, "--", file)[1].rstrip("\n").split("\n")
        if len(lines) > DIFF_LINES:
            more = f"... {len(lines) - DIFF_LINES} more lines: git show --remerge-diff {merge[:12]} -- {file}"
            lines = lines[:DIFF_LINES] + [more]
        whole, now = (
            next((side for side, parent in SIDES if not git(repo, "diff", "--quiet", merge + parent, at, "--", file, ok=(0, 1))[0]), None)
            for at in (merge, head)
        )
        later = bool(git(repo, "diff", "--quiet", merge, head, "--", file, ok=(0, 1))[0])
        found.append({"file": file, "whole": whole, "wholeAtHead": now if later else None, "changedLater": later, "diff": "\n".join(lines)})
    return found


def hunks(repo: str, old: str, new: str, file: str) -> List[Tuple[int, int, int, List[str], List[str]]]:
    """The changes to a file between two commits: where each starts in the old file and how many lines it replaces
    there, where it starts in the new one, the lines it removed and the lines it added."""
    found: List[Tuple[int, int, int, List[str], List[str]]] = []
    diff = git(repo, "diff", "-U0", "--no-renames", "--no-color", "--no-ext-diff", "--no-textconv", old, new, "--", file)[1]
    for line in diff.split("\n"):
        match = HUNK.match(line)
        if match:
            found.append((int(match[1]), int(match[2] or 1), int(match[3]), [], []))
        elif found and line.startswith(("-", "+")):
            found[-1][3 if line[0] == "-" else 4].append(line[1:])
    return found


def span(start: int, count: int) -> Tuple[int, int]:
    """The old file's lines a change covers, as [first, past the last]; an insertion is the empty span after `start`."""
    return (start, start + count) if count else (start + 1, start + 1)


def lines_at(repo: str, commit: str, file: str) -> List[str]:
    code, text = git(repo, "show", f"{commit}:{file}", ok=(0, 128))
    return [] if code else text.split("\n")


def meet(one: Tuple[int, int], other: Tuple[int, int]) -> bool:
    """Whether two spans of a file share a line. Neighbours share none, but an insertion meets the lines it is beside."""
    (first, last), (begin, end) = one, other
    return first < end and begin < last if first < last and begin < end else first <= end and begin <= last


def lands(changes: List[Tuple[int, int, int, List[str], List[str]]], at: int) -> int:
    """The line of the new file that line `at` of the old one became, or 0 when one of the changes removed it."""
    moved = 0
    for start, count, _, _, added in changes:
        first, last = span(start, count)
        if first <= at < last:
            return 0
        moved += len(added) - count if at >= last else 0
    return at + moved


def dropped(repo: str, base: str, fork: str, upstream: str, head: str) -> List[Dict[str, Any]]:
    """The fork's own changes (merge base to the fork's side) that HEAD no longer holds though upstream left their
    lines alone: of the lines the fork added, those the way from the fork's file to HEAD's removes, else of the lines
    the fork removed, those back in HEAD. A removed line is back when the way from the base's file to HEAD's keeps it
    and the way from the fork's file to HEAD's adds that very line (so the fork only moving it doesn't count), or when
    HEAD's file has it more often than a merge of the two sides would (as often as the fork's, and once more for each
    time upstream added the same line, a `}` say, anywhere), which finds one that is back some lines away. Where
    upstream changed the same lines the two sides conflicted, which `conflicts` reports."""
    def names(*revs: str) -> List[str]:
        return list(filter(None, git(repo, "diff", "--name-only", "-z", "--no-renames", *revs)[1].split("\0")))

    own = names(base, fork)
    found = []
    for file in own and names(fork, head, "--", *own):  # a file HEAD has as the fork had it lost nothing
        theirs = [span(start, count) for start, count, _, _, _ in hunks(repo, base, upstream, file)]
        was, ours, plain, result = (collections.Counter(lines_at(repo, at, file)) for at in (base, fork, upstream, head))
        since, ahead = hunks(repo, base, head, file), hunks(repo, fork, head, file)
        lost = {at + n for at, count, _, _, _ in ahead for n in range(count)}  # of the fork's file
        new = {at + n for _, _, at, _, added in ahead for n in range(len(added))}  # of HEAD's
        for start, count, line, removed, added in hunks(repo, base, fork, file):
            if any(meet(span(start, count), place) for place in theirs):
                continue
            gone = [n for n in range(len(added)) if line + n in lost and added[n].strip()]
            more = {text for text in removed if result[text] > ours[text] + plain[text] - was[text]}
            back = [] if gone else [text for n, text in enumerate(removed) if text.strip() and (lands(since, start + n) in new or text in more)]
            lines, kind, where = ([added[n] for n in gone], "added", line + gone[0]) if gone else (back, "removed", line)
            if lines:
                found.append({"file": file, "line": where, "kind": kind, "count": len(lines), "lines": lines[:HUNK_LINES]})
    return found


def listed_checks(text: str) -> List[str]:
    """The commands docs/fork.md lists under a heading that names the quick checks: each line of a code block there,
    and each list item that is one code span and nothing else."""
    found, listing, fenced = [], False, False
    for line in map(str.strip, text.split("\n")):
        heading, item = HEADING.match(line), ITEM.fullmatch(line)
        if line.startswith("```"):
            fenced = not fenced
        elif fenced:
            found += [line] if listing and line and not line.startswith("#") else []
        elif heading:
            listing = "quick check" in heading[1].lower()
        elif listing and item:
            found.append(item[1])
    return found


def obvious_checks(root: str) -> Tuple[List[str], str]:
    """The checks of a repo whose docs/fork.md lists none, and where they were found."""
    def read(name: str) -> str:
        try:
            with open(os.path.join(root, name), encoding="utf-8", errors="replace") as f:
                return f.read()
        except OSError:
            return ""

    found, sources = [], []
    try:
        scripts = json.loads(read("package.json") or "{}").get("scripts") or {}
    except (ValueError, AttributeError):
        scripts = {}
    runner = next(tool for lock, tool in RUNNERS if os.path.exists(os.path.join(root, lock)))
    for commands, source in (
        ([f"{runner} run {name}" for name in SCRIPTS if name in scripts], "package.json scripts"),
        (["make check"] if re.search(r"^check:", read("Makefile"), re.MULTILINE) else [], "Makefile"),
        (["ruff check ."] if "[tool.ruff" in read("pyproject.toml") else [], "pyproject.toml"),
    ):
        found += commands
        sources += [source] if commands else []
    return found, ", ".join(sources) or "none found"


def run_check(command: str, where: str, limit: float) -> Dict[str, Any]:
    """A check run by sh in `where`: its exit code (None when it ran over `limit` seconds and was killed, with all it
    started), the seconds it took and the end of its output."""
    started = time.monotonic()
    with tempfile.TemporaryFile() as out:
        child = subprocess.Popen(
            ["sh", "-c", command], cwd=where, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, start_new_session=True
        )
        try:
            code: Optional[int] = child.wait(limit)
        except subprocess.TimeoutExpired:
            code = None
        finally:  # an interrupted report leaves no check running either
            if child.poll() is None:
                with contextlib.suppress(OSError):
                    os.killpg(child.pid, signal.SIGKILL)
                child.wait()
        out.seek(0)
        lines = out.read().decode("utf-8", "replace").rstrip().split("\n")
    return {"code": code, "seconds": round(time.monotonic() - started, 1), "output": "\n".join(lines[-TAIL:]), "cached": False}


def cache_dir() -> str:
    return os.path.join(config.state_dir(), "checks")


def cache_path(tree: str, command: str) -> str:
    return os.path.join(cache_dir(), hashlib.sha256(f"{tree}\0{command}".encode()).hexdigest() + ".json")


def cached(tree: str, command: str) -> Optional[Dict[str, Any]]:
    """What the command did on that tree the last time, when a run remembered it."""
    try:
        with open(cache_path(tree, command), encoding="utf-8") as f:
            held = json.load(f)
    except (OSError, ValueError):
        return None
    return {**held, "cached": True} if isinstance(held, dict) and isinstance(held.get("code"), int) else None


def remember(tree: str, command: str, result: Dict[str, Any]) -> None:
    """Keep a result for the next round and the other agent, and forget those no run has written for a month. An
    agent whose sandbox lets it write its checkout only remembers nothing, and its report is made all the same."""
    path = cache_path(tree, command)
    with contextlib.suppress(OSError):
        os.makedirs(cache_dir(), mode=0o700, exist_ok=True)
        with open(f"{path}.{os.getpid()}", "w", encoding="utf-8") as f:
            json.dump(result, f)
        os.replace(f.name, path)
        for entry in os.scandir(cache_dir()):
            with contextlib.suppress(OSError):
                if entry.stat().st_mtime < time.time() - KEPT:
                    os.unlink(entry.path)


@contextlib.contextmanager
def upstream_tree(root: str, commit: str) -> Iterator[str]:
    """A temporary worktree at plain upstream, gone afterwards whatever happens. A check needs the repo's installed
    dependencies and none may fetch them, so this checkout's ignored `node_modules` folders are copied in."""
    holder = tempfile.mkdtemp(prefix=f"{config.NAME}-upstream-")
    tree = os.path.join(holder, "tree")
    try:
        git(root, "worktree", "add", "--quiet", "--detach", tree, commit)
        ignored = git(root, "ls-files", "-z", "--others", "--ignored", "--exclude-standard", "--directory")[1].split("\0")
        for folder in (path.rstrip("/") for path in ignored if os.path.basename(path.rstrip("/")) == "node_modules"):
            os.makedirs(os.path.dirname(os.path.join(tree, folder)), exist_ok=True)
            subprocess.run(["cp", "-a", os.path.join(root, folder), os.path.join(tree, folder)], capture_output=True, check=False)
        yield tree
    finally:
        shutil.rmtree(holder, ignore_errors=True)
        git(root, "worktree", "prune", ok=range(256))


def checks(root: str, fork: str, upstream: str, head: str, fresh: bool, limit: float) -> Dict[str, Any]:
    """The repo's quick checks, run in the checkout as it is: those the fork's own docs/fork.md lists (the fork's side
    of the merge, so nothing upstream wrote is run as a command), else the obvious ones. Each failing one also runs
    at plain upstream, which says whether the failure is new. A pass at HEAD and every result at upstream are
    remembered by tree and command; a failure at HEAD runs again each time, as does everything when `fresh` or, at
    HEAD, when the checkout holds changes that aren't committed, files git doesn't track among them. Where upstream can't be checked out (a sandbox that
    keeps the repo's git folder read-only), a failure's origin is unknown and says why."""
    commands, source = listed_checks(git(root, "show", f"{fork}:docs/fork.md", ok=(0, 128))[1]), "docs/fork.md"
    if not commands:
        commands, source = obvious_checks(root)
    dirty = bool(git(root, "status", "--porcelain")[1].strip())
    here, there = (git(root, "rev-parse", f"{commit}^{{tree}}")[1].strip() for commit in (head, upstream))
    results = []
    with contextlib.ExitStack() as stack:
        plain = ""
        for command in commands:
            held = None if fresh or dirty else cached(here, command)
            check = held if held and held["code"] == 0 else run_check(command, root, limit)
            if check["code"] == 0 and not held and not dirty:
                remember(here, command, check)
            check = {"command": command, "status": status(check), **check}
            if check["status"] == "fail":
                base = None if fresh else cached(there, command)
                try:
                    if not base:
                        plain = plain or stack.enter_context(upstream_tree(root, upstream))
                        base = run_check(command, plain, limit)
                        if base["code"] is not None:
                            remember(there, command, base)
                except (Error, OSError) as error:
                    check["origin"] = f"unknown: {error}"
                else:
                    check["upstream"] = {"status": status(base), **base}
                    check["origin"] = {"pass": "new", "fail": "also fails on upstream"}.get(status(base), "unknown: timed out on upstream")
            results.append(check)
    return {"source": source, "dirty": dirty, "results": results}


def status(check: Dict[str, Any]) -> str:
    return "timeout" if check["code"] is None else "fail" if check["code"] else "pass"


def build(where: str, merge: Optional[str] = None, fresh: bool = False, limit: float = TIMEOUT) -> Dict[str, Any]:
    """The report of the merge of upstream under HEAD, in the checkout `where` is in."""
    root = git(where, "rev-parse", "--show-toplevel")[1].strip()
    merge = find_merge(root, merge)
    fork, upstream, head = (git(root, "rev-parse", rev)[1].strip() for rev in (f"{merge}^1", f"{merge}^2", "HEAD"))
    base = git(root, "merge-base", fork, upstream)[1].strip()
    return {
        "merge": merge, "fork": fork, "upstream": upstream, "base": base, "head": head,
        "commitsAfter": int(git(root, "rev-list", "--count", f"{merge}..HEAD")[1]),
        "conflicts": conflicts(root, merge, head), "dropped": dropped(root, base, fork, upstream, head),
        "checks": checks(root, fork, upstream, head, fresh, limit),
    }  # fmt: skip


def indented(text: str) -> List[str]:
    return [f"    {line}".rstrip() for line in text.split("\n")] if text.strip() else []


def render(report: Dict[str, Any]) -> str:
    """The report for a person or an agent to read."""
    def short(name: str) -> str:
        return report[name][:12]

    after = report["commitsAfter"]
    lines = [
        f"Merge report: merge {short('merge')} of upstream {short('upstream')} into the fork's {short('fork')} (merge base "
        f"{short('base')}); HEAD {short('head')}, {after} commit{'' if after == 1 else 's'} after the merge.",
        "What is flagged below is a candidate for you to judge, not a verdict.",
        "",
        f"Conflicts ({len(report['conflicts'])}): how the merge resolved each, as `git show --remerge-diff` shows it",
    ]
    for conflict in report["conflicts"]:
        whole, now = conflict["whole"], conflict["wholeAtHead"]
        how = f"EQUALS {whole.upper()}'S SIDE WHOLE in the merge (nothing of the other side's change to it was left)" if whole else "resolved by hand"
        later = ", changed again after the merge" + (f": HEAD's copy EQUALS {now.upper()}'S SIDE WHOLE" if now else "")
        lines += [f"- {conflict['file']}: {how}{later if conflict['changedLater'] else ''}"]
        lines += indented(conflict["diff"])
    lines += ["", f"Dropped fork changes ({len(report['dropped'])}): changes of the fork HEAD no longer holds, where upstream left the lines alone"]
    for change in report["dropped"]:
        added = change["kind"] == "added"
        count, shown = change["count"], len(change["lines"])
        what = "the fork added, not in HEAD" if added else "the fork removed, back in HEAD"
        lines += [f"- {change['file']}:{change['line']}: {count} line{'' if count == 1 else 's'} {what}"]
        lines += [f"    {'+' if added else '-'}{line}" for line in change["lines"]] + ([f"    ... {count - shown} more"] if count > shown else [])
    checks_ = report["checks"]
    lines += ["", f"Checks (from {checks_['source']}), run at HEAD{' with its uncommitted changes' if checks_['dirty'] else ''}"]
    if not checks_["results"]:
        lines[-1] = "Checks: none found. docs/fork.md lists no quick checks, and the repo has none of the obvious ones."
    for check in checks_["results"]:
        mark = {"pass": "pass ", "fail": "FAIL ", "timeout": "TIMEOUT"}[check["status"]]
        detail = {"pass": "", "fail": f" (exit {check['code']}): {check.get('origin')}", "timeout": f" (stopped after {check['seconds']:.0f}s)"}
        lines += [f"- {mark} {check['command']}{detail[check['status']]}{' (remembered)' if check['cached'] else ''}"]
        lines += indented(check["output"]) if check["status"] != "pass" else []
    return "\n".join(lines) + "\n"

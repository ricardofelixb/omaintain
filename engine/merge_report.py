"""The merge report: the facts of a merge of upstream that the resolver and the reviewer of a conflict both need, worked
out once by a command instead of by each agent by hand. Run in the agent's checkout, where HEAD is the merge or the
fixes on top of it, it says which files conflicted and how each was resolved, which of the fork's changes the result no
longer holds, and how the repo's quick checks do at HEAD and, for those that fail, at plain upstream. What it flags are
candidates for the agent to judge, not verdicts. It commits and pushes nothing."""

from __future__ import annotations

import os
import re
import subprocess
from typing import Any, Dict, List, Optional, Sequence, Tuple

DIFF_LINES = 60  # lines of a conflict's resolution shown; the rest is one git command away
WALKED = 50  # merges of HEAD's history looked at for the one of upstream
SIDES = (("fork", "^1"), ("upstream", "^2"))
HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)")
HUNK_LINES = 12  # lines of a dropped change shown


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
    automatic merge and its conflict markers to the merge), whose side HEAD's copy equals whole, and whether a commit
    after the merge changed it."""
    listed = git(repo, "merge-tree", "--write-tree", "--name-only", "--no-messages", "-z", f"{merge}^1", f"{merge}^2", ok=(0, 1))[1]
    found = []
    for file in sorted(set(filter(None, listed.split("\0")[1:]))):
        lines = git(repo, "show", "--remerge-diff", "--format=", merge, "--", file)[1].rstrip("\n").split("\n")
        if len(lines) > DIFF_LINES:
            more = f"... {len(lines) - DIFF_LINES} more lines: git show --remerge-diff {merge[:12]} -- {file}"
            lines = lines[:DIFF_LINES] + [more]
        whole = next((side for side, parent in SIDES if not git(repo, "diff", "--quiet", merge + parent, head, "--", file, ok=(0, 1))[0]), None)
        later = bool(git(repo, "diff", "--quiet", merge, head, "--", file, ok=(0, 1))[0])
        found.append({"file": file, "whole": whole, "changedLater": later, "diff": "\n".join(lines)})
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


def times(block: List[str], lines: List[str]) -> int:
    return sum(lines[at : at + len(block)] == block for at in range(len(lines) - len(block) + 1))


def dropped(repo: str, base: str, fork: str, upstream: str, head: str) -> List[Dict[str, Any]]:
    """The fork's own changes (merge base to the fork's side) that HEAD no longer holds though upstream left their
    lines alone: lines the fork added that are not in HEAD's file as a block, or lines it removed that are back.
    Where upstream changed the same or the next lines the two sides conflicted, which `conflicts` reports."""
    def names(*revs: str) -> List[str]:
        return list(filter(None, git(repo, "diff", "--name-only", "-z", "--no-renames", *revs)[1].split("\0")))

    own = names(base, fork)
    found = []
    for file in own and names(fork, head, "--", *own):  # a file HEAD has as the fork had it lost nothing
        theirs = [span(start, count) for start, count, _, _, _ in hunks(repo, base, upstream, file)]
        result, before = lines_at(repo, head, file), lines_at(repo, fork, file)
        for start, count, line, removed, added in hunks(repo, base, fork, file):
            first, last = span(start, count)
            if any(first <= end and begin <= last for begin, end in theirs):
                continue
            gone = not times(added, result) if added else times(removed, result) > times(removed, before)
            if gone:
                kind = "added" if added else "removed"
                found.append({"file": file, "line": line, "kind": kind, "lines": (added or removed)[:HUNK_LINES]})
    return found


def build(where: str, merge: Optional[str] = None) -> Dict[str, Any]:
    """The report of the merge of upstream under HEAD, in the checkout `where` is in."""
    root = git(where, "rev-parse", "--show-toplevel")[1].strip()
    merge = find_merge(root, merge)
    fork, upstream, head = (git(root, "rev-parse", rev)[1].strip() for rev in (f"{merge}^1", f"{merge}^2", "HEAD"))
    base = git(root, "merge-base", fork, upstream)[1].strip()
    return {
        "merge": merge, "fork": fork, "upstream": upstream, "base": base, "head": head,
        "commitsAfter": int(git(root, "rev-list", "--count", f"{merge}..HEAD")[1]),
        "conflicts": conflicts(root, merge, head), "dropped": dropped(root, base, fork, upstream, head),
    }  # fmt: skip

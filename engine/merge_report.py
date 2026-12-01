"""The merge report: the facts of a merge of upstream that the resolver and the reviewer of a conflict both need, worked
out once by a command instead of by each agent by hand. Run in the agent's checkout, where HEAD is the merge or the
fixes on top of it, it says which files conflicted and how each was resolved, which of the fork's changes the result no
longer holds, and how the repo's quick checks do at HEAD and, for those that fail, at plain upstream. What it flags are
candidates for the agent to judge, not verdicts. It commits and pushes nothing."""

from __future__ import annotations

import os
import subprocess
from typing import Any, Dict, List, Optional, Sequence, Tuple

DIFF_LINES = 60  # lines of a conflict's resolution shown; the rest is one git command away
WALKED = 50  # merges of HEAD's history looked at for the one of upstream
SIDES = (("fork", "^1"), ("upstream", "^2"))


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


def build(where: str, merge: Optional[str] = None) -> Dict[str, Any]:
    """The report of the merge of upstream under HEAD, in the checkout `where` is in."""
    root = git(where, "rev-parse", "--show-toplevel")[1].strip()
    merge = find_merge(root, merge)
    fork, upstream, head = (git(root, "rev-parse", rev)[1].strip() for rev in (f"{merge}^1", f"{merge}^2", "HEAD"))
    return {
        "merge": merge, "fork": fork, "upstream": upstream, "head": head,
        "commitsAfter": int(git(root, "rev-list", "--count", f"{merge}..HEAD")[1]),
        "conflicts": conflicts(root, merge, head),
    }  # fmt: skip

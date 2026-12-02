"""gh and git as the engine meets them, and the account's list of forks."""

from __future__ import annotations

import json
import os
import re
import subprocess
from typing import Any, Dict, List, Optional, Sequence, Tuple

TIMEOUT = 600  # seconds any one command may take
# Both gh and git get the same account: the empty helper resets what the user's git config lists first.
GIT_AUTH = ("-c", "credential.helper=", "-c", "credential.helper=!gh auth git-credential")
TOKEN = re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9_]{20,}|github_pat_[A-Za-z0-9_]{20,})")
MIN_GH = "2.81"  # the first gh whose `auth status` prints JSON
SIGN_IN = "Sign in to GitHub with gh to see your forks."
INSTALL = "Install the GitHub CLI (gh) to see your forks."
OLD_GH = f"Update the GitHub CLI (gh) to {MIN_GH} or newer; this one can't say who is signed in."
FIELDS = "nameWithOwner,parent,defaultBranchRef,isArchived"
HEADS_PAGE = 50  # forks per GraphQL read of their tips
HEAD_FIELDS = "defaultBranchRef { target { oid } } parent { defaultBranchRef { name target { oid } } }"


def redact(text: str) -> str:
    """The text without any GitHub token in it."""
    return TOKEN.sub("[redacted]", text)


def last(out: str) -> str:
    return out.splitlines()[-1] if out else ""


def run(
    *args: str, cwd: str = "/", env: Optional[Dict[str, str]] = None, json_out: bool = False, raw: bool = False
) -> Tuple[int, str]:
    """Run a command; its exit code (127 when it can't start) and its output, which no prompt can hold up; bytes
    that aren't UTF-8 read as U+FFFD. With json_out the output of a command that succeeded is its stdout alone, for
    a program to parse: a notice on stderr is not part of the answer. With raw too, that stdout is as the command
    wrote it, blanks kept and other bytes as os.fsdecode keeps them, so a name read from it names the same file."""
    try:
        done = subprocess.run(
            args,
            cwd=cwd,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "GH_PROMPT_DISABLED": "1", **(env or {})},
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as error:
        return 127, str(error)
    if json_out and raw and done.returncode == 0:
        return 0, os.fsdecode(done.stdout)
    stdout, stderr = (out.decode("utf-8", "replace") for out in (done.stdout, done.stderr))
    if json_out and done.returncode == 0:
        return 0, stdout.strip()
    return done.returncode, (stdout + stderr).strip()


def account(*args: str, json_out: bool = False) -> Tuple[int, str]:
    """gh as the logged-in account, on no repo in particular."""
    return run("gh", *args, json_out=json_out)


def gh(slug: str, *args: str, json_out: bool = False) -> Tuple[int, str]:
    """gh on one repo: GH_REPO names it for every command, `api` included."""
    return run("gh", *args, env={"GH_REPO": slug}, json_out=json_out)


def remote_url(slug: str) -> str:
    return f"https://github.com/{slug}.git"


def login() -> Tuple[str, str, str]:
    """(state, login, message): `ok` with the active github.com login, else why there is none."""
    code, out = account("auth", "status", "--hostname", "github.com", "--json", "hosts", json_out=True)
    if code == 127:
        return "no-gh", "", INSTALL
    if code and "unknown flag" in out:
        return "error", "", OLD_GH
    try:
        hosts = json.loads(out)["hosts"].get("github.com", [])
        active = [h["login"] for h in hosts if h.get("active") and h.get("state") == "success"]
    except (ValueError, KeyError, TypeError, AttributeError):
        return "error", "", redact(last(out))[:300] or "gh did not say who is signed in."
    return ("ok", active[0], "") if active else ("logged-out", "", SIGN_IN)


def heads(slugs: Sequence[str]) -> Dict[str, Tuple[str, str, str]]:
    """Each fork's default branch tip, with its upstream's default branch and that branch's tip, by slug: one GraphQL
    read per HEADS_PAGE forks. A fork GitHub can't resolve is left out, and is read on its own; gh then exits 1 but
    prints the answer for the others first, so the answer is read up to its end."""
    found: Dict[str, Tuple[str, str, str]] = {}
    for start in range(0, len(slugs), HEADS_PAGE):
        page = slugs[start : start + HEADS_PAGE]
        aliases = " ".join(
            f"r{i}: repository(owner: {json.dumps(owner)}, name: {json.dumps(name)}) {{ {HEAD_FIELDS} }}"
            for i, (owner, _, name) in enumerate(slug.partition("/") for slug in page)
        )
        code, out = account("api", "graphql", "-f", f"query={{ {aliases} }}", json_out=True)
        try:
            data = json.JSONDecoder().raw_decode(out)[0]["data"] if out.startswith("{") else None
        except (ValueError, KeyError, TypeError):
            continue
        if not isinstance(data, dict):
            continue
        for i, slug in enumerate(page):
            try:
                repo = data[f"r{i}"]
                theirs = repo["parent"]["defaultBranchRef"]
                found[slug] = (repo["defaultBranchRef"]["target"]["oid"], theirs["name"], theirs["target"]["oid"])
            except (KeyError, TypeError):
                continue
    return found


def fork_list(enabled: Sequence[str]) -> Dict[str, Any]:
    """`forks --json`: the active login's own forks, sorted, each with whether the config switched it on."""
    state, who, message = login()
    answer: Dict[str, Any] = {"state": state, "login": who, "message": message, "forks": []}
    if state != "ok":
        return answer
    code, out = account("repo", "list", who, "--fork", "--limit", "1000", "--json", FIELDS, json_out=True)
    try:
        if code:
            raise ValueError(out)
        found: List[Dict[str, Any]] = []
        for repo in json.loads(out):
            parent = repo.get("parent")
            branch = repo.get("defaultBranchRef")
            found.append(
                {
                    "slug": repo["nameWithOwner"],
                    "parent": f"{parent['owner']['login']}/{parent['name']}" if parent else "",
                    "defaultBranch": branch["name"] if branch else "",
                    "archived": bool(repo.get("isArchived")),
                    "enabled": repo["nameWithOwner"] in enabled,
                }
            )
    except (ValueError, KeyError, TypeError, AttributeError):
        answer.update(state="error", message=redact(last(out))[:300] or "gh listed no forks.")
        return answer
    answer["forks"] = sorted(found, key=lambda fork: str(fork["slug"]))
    return answer


def repo_list(upkeep: Dict[str, Dict[str, bool]]) -> Dict[str, Any]:
    """`upkeep repos --json`: the non-archived repos that are not forks and the active login can push to, its own and
    those shared with it, sorted, each with its upkeep switches as the config holds them (`upkeep`, by slug)."""
    state, who, message = login()
    answer: Dict[str, Any] = {"state": state, "login": who, "message": message, "repos": []}
    if state != "ok":
        return answer
    code, out = account("api", "--hostname", "github.com", "--paginate", "--slurp", "user/repos?affiliation=owner,collaborator,organization_member&per_page=100", json_out=True)
    try:
        if code:
            raise ValueError(out)
        found = [
            {
                "slug": repo["full_name"],
                "private": bool(repo.get("private")),
                "enabled": upkeep.get(repo["full_name"], {}).get("enabled") is True,
                "merge": upkeep.get(repo["full_name"], {}).get("merge") is True,
            }
            for page in json.loads(out)
            for repo in page
            if not repo.get("fork") and not repo.get("archived") and (repo.get("permissions") or {}).get("push") is True
        ]
    except (ValueError, KeyError, TypeError, AttributeError):
        answer.update(state="error", message=redact(last(out))[:300] or "gh listed no repos.")
        return answer
    answer["repos"] = sorted(found, key=lambda repo: str(repo["slug"]))
    return answer

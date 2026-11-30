"""gh and git as the engine meets them, and the account's list of forks."""

from __future__ import annotations

import json
import os
import re
import subprocess
from typing import Dict, List, Optional, Sequence, Tuple

TIMEOUT = 600  # seconds any one command may take
# Both gh and git get the same account: the empty helper resets what the user's git config lists first.
GIT_AUTH = ("-c", "credential.helper=", "-c", "credential.helper=!gh auth git-credential")
TOKEN = re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9_]{20,}|github_pat_[A-Za-z0-9_]{20,})")
SIGN_IN = "Sign in to GitHub with gh to see your forks."
INSTALL = "Install the GitHub CLI (gh) to see your forks."
FIELDS = "nameWithOwner,parent,defaultBranchRef,isArchived"


def redact(text: str) -> str:
    """The text without any GitHub token in it."""
    return TOKEN.sub("[redacted]", text)


def last(out: str) -> str:
    return out.splitlines()[-1] if out else ""


def run(
    *args: str, cwd: str = "/", env: Optional[Dict[str, str]] = None
) -> Tuple[int, str]:
    """Run a command; its exit code (127 when it can't start) and its output, which no prompt can hold up."""
    try:
        done = subprocess.run(
            args,
            cwd=cwd,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "GH_PROMPT_DISABLED": "1", **(env or {})},
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as error:
        return 127, str(error)
    return done.returncode, (done.stdout + done.stderr).strip()


def account(*args: str) -> Tuple[int, str]:
    """gh as the logged-in account, on no repo in particular."""
    return run("gh", *args)


def gh(slug: str, *args: str) -> Tuple[int, str]:
    """gh on one repo: GH_REPO names it for every command, `api` included."""
    return run("gh", *args, env={"GH_REPO": slug})


def remote_url(slug: str) -> str:
    return f"https://github.com/{slug}.git"


def login() -> Tuple[str, str, str]:
    """(state, login, message): `ok` with the active github.com login, else why there is none."""
    code, out = account("auth", "status", "--hostname", "github.com", "--json", "hosts")
    if code == 127:
        return "no-gh", "", INSTALL
    try:
        hosts = json.loads(out)["hosts"].get("github.com", [])
        active = [h["login"] for h in hosts if h.get("active") and h.get("state") == "success"]
    except (ValueError, KeyError, TypeError, AttributeError):
        return "error", "", redact(last(out))[:300] or "gh did not say who is signed in."
    return ("ok", active[0], "") if active else ("logged-out", "", SIGN_IN)


def fork_list(enabled: Sequence[str]) -> Dict[str, object]:
    """`forks --json`: the active login's own forks, sorted, each with whether the config switched it on."""
    state, who, message = login()
    answer: Dict[str, object] = {"state": state, "login": who, "message": message, "forks": []}
    if state != "ok":
        return answer
    code, out = account("repo", "list", who, "--fork", "--limit", "1000", "--json", FIELDS)
    try:
        if code:
            raise ValueError(out)
        found: List[Dict[str, object]] = []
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

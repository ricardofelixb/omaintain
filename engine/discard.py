"""Trusted worker sent to the item's host. Requests arrive as data on stdin."""

import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import stat
import subprocess
import sys
import unicodedata


PROTOCOL = "git-drop-merged/discard-guarded/v1"
HEADS = "refs/heads/"
ORIGIN = "refs/remotes/origin/"
OID = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
RECOVERY = re.compile(r"refs/git-drop-merged/recovery/[0-9a-f]{32}\Z")
INSPECT_RECOVERY = "Inspect refs/git-drop-merged/recovery/ in the item's repository before retrying."


def run(*argv, timeout=8):
    return subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True,
                          text=True, encoding="utf-8", errors="strict", timeout=timeout)


def git(*args):
    done = run("git", "--no-lazy-fetch", "--no-replace-objects", "-c", "core.hooksPath=/dev/null", *args)
    if done.returncode or done.stderr:
        raise ValueError(f"Cannot verify Git state ({args[0]}): {done.stderr.strip()[:500]}")
    return done.stdout.removesuffix("\n")


def name_key(value):
    return unicodedata.normalize("NFD", value.casefold())


def displayable(value, limit):
    return 0 < len(value) <= limit and not any(unicodedata.category(c).startswith("C") or c in "\u2028\u2029"
                                               for c in value)


def direct_oid(ref):
    listing = git("for-each-ref", "--format=%(refname)%00%(objectname)%00%(symref)", "--", ref)
    matches = [line.split("\0") for line in listing.split("\n") if line.startswith(ref + "\0")]
    if not matches:
        return None
    if len(matches) != 1 or len(matches[0]) != 3:
        raise ValueError("Cannot identify an exact local ref")
    _, oid, symbolic = matches[0]
    if symbolic or not OID.fullmatch(oid) or not oid.strip("0"):
        raise ValueError("Unsupported symbolic ref or object ID")
    return oid


def installed_helper() -> list[str]:
    try:
        helper = (Path.home() / ".pi/agent/scripts/git-drop-merged").resolve(strict=True)
        if not stat.S_ISREG(helper.stat().st_mode) or not os.access(helper, os.X_OK):
            raise ValueError
        with helper.open("rb") as source:
            before = os.fstat(source.fileno())
            limit = 64 * 1024
            script = source.read(limit + 1)
            after = os.fstat(source.fileno())
        lines = script.split(b"\n")
        if (len(script) != before.st_size or len(script) > limit or b"\0" in script
                or before.st_ctime_ns != after.st_ctime_ns or before.st_mtime_ns != after.st_mtime_ns
                or lines[0] != b"#!/usr/bin/env bash" or ("# " + PROTOCOL).encode() not in lines[:-1]):
            raise ValueError
        # Execute exactly the bytes checked above, not a pathname that can be replaced.
        # The helper uses $0 to find its maintenance module; -p ignores BASH_ENV.
        return ["bash", "-p", "-c", script.decode("utf-8"), str(helper)]
    except (OSError, RuntimeError, ValueError):
        raise ValueError("The installed git-drop-merged helper does not support guarded discard") from None


def inspect(request, observed):
    # Confirm the observed host before interpreting any repository data.
    here = observed.get("Self") if isinstance(observed, dict) else None
    if not isinstance(here, dict) or not here.get("ID") or not isinstance(here.get("DNSName"), str):
        raise ValueError("Cannot verify the item's machine identity")
    machine = here["DNSName"].split(".")[0].lower()
    if here["ID"] != request["node"] or machine != request["machine"]:
        raise ValueError("The item's machine identity changed")

    ref = request["ref"]
    branch = ref.removeprefix(HEADS)
    if ref == branch or not displayable(branch, 256) or branch.startswith("-") or branch == "HEAD":
        raise ValueError("Expected an exact local branch ref")
    path = Path(request["path"]).expanduser() if request["path"].startswith("~/") else Path(request["path"])
    if (not path.is_absolute() or not displayable(str(path), 1024) or path.resolve(strict=True) != path
            or (request["oid"] is not None and request["path"] != str(path))):
        raise ValueError("Expected the canonical main checkout path")
    os.chdir(path)
    if git("rev-parse", "--show-toplevel") != str(path):
        raise ValueError("The path is not the repository root")
    gitdir = Path(git("rev-parse", "--absolute-git-dir")).resolve(strict=True)
    common = Path(git("rev-parse", "--path-format=absolute", "--git-common-dir")).resolve(strict=True)
    if gitdir != common or not common.is_dir():
        raise ValueError("The path is not the main checkout")

    git("check-ref-format", ref)
    oid = direct_oid(ref)
    expected = request["oid"]
    if expected is not None and oid != expected:
        raise ValueError("Branch tip changed since preview")
    if not oid or git("cat-file", "-t", oid) != "commit":
        raise ValueError("The exact branch tip is not a commit")
    default = git("symbolic-ref", "--no-recurse", ORIGIN + "HEAD")
    if not default.startswith(ORIGIN) or not git("config", "--get", "remote.origin.url").strip():
        raise ValueError("Cannot verify origin's cached default branch")
    default_oid = direct_oid(default)
    if not default_oid or git("cat-file", "-t", default_oid) != "commit":
        raise ValueError("Cannot verify origin's cached default branch")
    if name_key(ref) in {HEADS + "main", HEADS + "master", name_key(HEADS + default[len(ORIGIN):])}:
        raise ValueError("Cannot discard a protected or default branch")
    trees = git("worktree", "list", "--porcelain", "-z")
    if not trees.startswith("worktree " + str(path) + "\0") or not trees.endswith("\0\0"):
        raise ValueError("Cannot verify the main worktree registration")
    if any(name_key(field) == "branch " + name_key(ref) for field in trees.split("\0")):
        raise ValueError("This branch is checked out in a worktree")
    if not git("rev-list", "--max-count=1", oid, "--not", "--remotes"):
        raise ValueError("This branch has no known unpushed commits")

    def directory_id(directory):
        info = directory.stat()
        return (str(directory), info.st_dev, info.st_ino)

    binding = [here["ID"], machine, directory_id(Path.cwd()), directory_id(common), ref, oid]
    fingerprint = hashlib.sha256(json.dumps(binding).encode()).hexdigest()
    return {"machine": machine, "repo": str(path), "ref": ref, "oid": oid, "fingerprint": fingerprint}


def discard(request, observed):
    # Do not let inherited Git variables redirect either the read-only checks or the helper.
    for key in list(os.environ):
        if key.startswith("GIT_"):
            del os.environ[key]
    helper = installed_helper()
    target = inspect(request, observed)
    if request["oid"] is None:
        return target
    if request["fingerprint"] != target["fingerprint"]:
        raise ValueError("The branch, repository or machine does not match the preview")
    ref, oid = request["ref"], request["oid"]
    try:
        done = run(*helper, "--discard-guarded", ref, oid, timeout=55)
        if done.returncode:
            raise ValueError(done.stderr.strip()[:1500] or f"Guarded discard failed (exit {done.returncode})")
        info = json.loads(done.stdout)
        restore = shlex.join(["git", "branch", "--", ref[len(HEADS):], oid])
        recovery = info["recovery_ref"]
        if (info != dict(protocol=PROTOCOL, ref=ref, oid=oid, recovery_ref=recovery, restore=restore)
                or not RECOVERY.fullmatch(recovery) or direct_oid(recovery) != oid):
            raise ValueError("The helper did not return a matching recovery receipt")
    except (KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError) as failure:
        # A failure after the Git transaction doesn't mean the branch was left in place.
        raise ValueError(f"{str(failure)[:1500]}\n{INSPECT_RECOVERY}") from None
    return {**target, "recovery_ref": recovery, "restore": restore}


def main(read_status):
    try:
        request = json.load(sys.stdin)
        result = discard(request, read_status(require_success=True))
    except (KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError) as failure:
        result = {"error": str(failure)[:2000]}
    print("omaintain-discard:" + json.dumps(result))
    return int("error" in result)

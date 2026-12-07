"""Trusted worker sent to the item's host. Requests arrive as data on stdin."""

from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shlex
import stat
import subprocess
import sys
import time
import unicodedata


PROTOCOL = "git-drop-merged/discard-guarded/v2"
FLAG = "--discard-guarded-v2"
HEADS = "refs/heads/"
OID_PATTERN = r"[0-9a-f]{40}|[0-9a-f]{64}"
OID = re.compile(rf"(?:{OID_PATTERN})\Z")
FINGERPRINT = re.compile(r"[0-9a-f]{64}\Z")
RECOVERY_NAMESPACE = "refs/git-drop-merged/recovery-v2/"
RECOVERY_SECONDS = 7 * 86400
# Match the ref names Orchestrator's v2 expiry sweep recognizes.
RECOVERY = re.compile(re.escape(RECOVERY_NAMESPACE) + r"([1-9][0-9]{0,11})/"
                      r"[0-9a-f]{12}4[0-9a-f]{3}[89ab][0-9a-f]{15}/" + rf"({OID_PATTERN})")
INSPECT_RECOVERY = f"Check the checkout and {RECOVERY_NAMESPACE} in the item's repository before retrying."
PREVIEW_KEYS = {"protocol", "repo", "ref", "oid", "fingerprint", "switch_to"}
RECOVERY_KEYS = {"recovery_ref", "restore", "expires_at"}
MAX_RECEIPT = 24 * 1024


def run(*argv, timeout=8):
    return subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True,
                          text=True, encoding="utf-8", errors="strict", timeout=timeout)


def git(*args):
    done = run("git", "--no-lazy-fetch", "--no-replace-objects", "-c", "core.hooksPath=/dev/null", *args)
    if done.returncode or done.stderr:
        raise ValueError(f"Cannot verify Git state: {done.stderr.strip()[:500]}")
    return done.stdout.removesuffix("\n")


def displayable(value, limit):
    return isinstance(value, str) and 0 < len(value) <= limit and not any(
        unicodedata.category(c).startswith("C") or c in "\u2028\u2029" for c in value)


def local_ref(value):
    if not isinstance(value, str) or not value.startswith(HEADS):
        return False
    branch = value[len(HEADS):]
    return (displayable(branch, 256) and branch != "HEAD" and not branch.startswith("-")
            and not branch.endswith(".") and not re.search(r"[ ~^:?*\[\\]|\.\.|@\{", branch)
            and all(part and not part.startswith(".") and not part.endswith(".lock") for part in branch.split("/")))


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
        raise ValueError("Update Orchestrator on the item's machine: the installed git-drop-merged helper "
                         "must support guarded discard v2. No changes were made.") from None


def checked_root(request):
    raw = request["path"]
    path = Path(raw).expanduser() if raw.startswith("~/") else Path(raw)
    if (not path.is_absolute() or not displayable(str(path), 1024) or path.resolve(strict=True) != path
            or (request["oid"] is not None and raw != str(path))):
        raise ValueError("Expected the canonical checkout path")
    # Pin the directory before asking Git what it is. Never enter a parent repo,
    # a nested path or a replacement directory on the strength of that answer.
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        if (git("-C", str(path), "rev-parse", "--show-toplevel") != str(path)
                or not os.path.samestat(os.fstat(fd), path.stat()) or path.resolve(strict=True) != path):
            raise ValueError("The path is not a stable exact repository root")
        os.fchdir(fd)
        if os.getcwd() != str(path):
            raise ValueError("The repository root moved during inspection")
    finally:
        os.close(fd)
    return str(path)


def read_receipt(raw):
    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("Duplicate keys in Discard reply")
        return result

    if len(raw) > MAX_RECEIPT:
        raise ValueError("Oversized Discard reply")
    return json.loads(raw, object_pairs_hook=unique)


def validate_plan(plan, ref, repo):
    path = plan["repo"]
    switch_to = plan["switch_to"]
    if (plan["protocol"] != PROTOCOL or plan["ref"] != ref or not local_ref(ref)
            or not displayable(path, 1024) or not path.startswith("/")
            or (path != repo and not (repo.startswith("~/") and path.endswith(repo[1:])))
            or not OID.fullmatch(plan["oid"]) or not plan["oid"].strip("0")
            or not FINGERPRINT.fullmatch(plan["fingerprint"])
            or (switch_to is not None and (not local_ref(switch_to) or switch_to == ref))):
        raise ValueError("Invalid guarded discard plan")


def recovery_details(ref, oid, recovery, *, expiry_window=None):
    match = RECOVERY.fullmatch(recovery)
    if not match or match[2] != oid:
        raise ValueError("Invalid guarded discard recovery ref")
    expiry = int(match[1])
    if expiry_window is not None and not expiry_window[0] <= expiry <= expiry_window[1]:
        raise ValueError("The helper's recovery expiry does not match the seven-day undo window")
    expires = datetime.fromtimestamp(expiry, timezone.utc)
    return {"recovery_ref": recovery, "expires_at": expires.isoformat().replace("+00:00", "Z"),
            "restore": shlex.join(["git", "branch", "--", ref[len(HEADS):], oid])}


def validate_recovery(result, *, expiry_window=None):
    expected = recovery_details(result["ref"], result["oid"], result["recovery_ref"], expiry_window=expiry_window)
    expires = result["expires_at"]
    if (expires not in (expected["expires_at"], expected["expires_at"].replace("Z", "+00:00"))
            or result["restore"] != expected["restore"]):
        raise ValueError("Invalid guarded discard recovery details")


FAILURES = (KeyError, TypeError, ValueError, OSError, OverflowError, subprocess.SubprocessError)


def confirm(helper, plan, target):
    ref, oid = plan["ref"], plan["oid"]
    try:
        # Use the item host's clock and the same whole-second rounding as the helper.
        earliest_expiry = math.ceil(time.time()) + RECOVERY_SECONDS
        done = run(*helper, FLAG, "confirm", ref, oid, plan["fingerprint"], timeout=55)
        expiry_window = (earliest_expiry, math.ceil(time.time()) + RECOVERY_SECONDS)
        if done.returncode:
            error = done.stderr.strip() or f"Guarded discard failed (exit {done.returncode})"
            result = {"error": f"{error[:1500]}\n{INSPECT_RECOVERY}", "refresh": True}
            # The backend may name a transaction ref even if the transaction failed.
            # Offer undo on failure only if that exact ref actually holds the expected tip.
            match = re.search(r" \[transaction recovery ref: ([^\s\]]{1,160})\]\Z", error)
            if match:
                try:
                    details = recovery_details(ref, oid, match[1], expiry_window=expiry_window)
                    if direct_oid(match[1]) == oid:
                        result["recovery"] = {**target, **details}
                except FAILURES:
                    pass
            return result
        info = read_receipt(done.stdout)
        if (not isinstance(info, dict) or info.keys() != PREVIEW_KEYS | RECOVERY_KEYS
                or any(info[key] != plan[key] for key in PREVIEW_KEYS)):
            raise ValueError("The helper did not return a receipt matching the confirmed plan")
        validate_recovery(info, expiry_window=expiry_window)
        if direct_oid(info["recovery_ref"]) != oid:
            raise ValueError("The helper's recovery ref does not hold the previewed tip")
        return {**target, **{key: info[key] for key in RECOVERY_KEYS}}
    except FAILURES as failure:
        # A missing or invalid receipt does not mean nothing changed.
        return {"error": f"{str(failure)[:1500]}\n{INSPECT_RECOVERY}", "refresh": True}


def discard(request, observed):
    here = observed.get("Self") if isinstance(observed, dict) else None
    if not isinstance(here, dict) or not here.get("ID") or not isinstance(here.get("DNSName"), str):
        raise ValueError("Cannot verify the item's machine identity")
    machine = here["DNSName"].split(".")[0].lower()
    if here["ID"] != request["node"] or machine != request["machine"]:
        raise ValueError("The item's machine identity changed")
    # Do not let inherited Git variables redirect either the root check or the helper.
    for key in list(os.environ):
        if key.startswith("GIT_"):
            del os.environ[key]
    helper = installed_helper()
    ref = request["ref"]
    if not local_ref(ref):
        raise ValueError("Expected an exact local branch ref")
    repo = checked_root(request)
    done = run(*helper, FLAG, "preview", ref, timeout=20)
    if done.returncode:
        raise ValueError(done.stderr.strip()[:1500] or f"Guarded preview failed (exit {done.returncode})")
    plan = read_receipt(done.stdout)
    if not isinstance(plan, dict) or plan.keys() != PREVIEW_KEYS:
        raise ValueError("Invalid guarded discard preview")
    validate_plan(plan, ref, repo)
    # Bind every visible field as well as the opaque backend token to this observed node.
    approval = hashlib.sha256(json.dumps([here["ID"], machine, plan], sort_keys=True).encode()).hexdigest()
    target = {**plan, "machine": machine, "fingerprint": approval}
    if request["oid"] is None:
        return target
    if (request["oid"], request["fingerprint"]) != (plan["oid"], approval):
        raise ValueError("The branch, repository, checkout plan or machine does not match the preview")
    return confirm(helper, plan, target)


def main(read_status):
    try:
        request = json.load(sys.stdin)
        result = discard(request, read_status(require_success=True))
    except FAILURES as failure:
        result = {"error": str(failure)[:2000]}
    print("omaintain-discard:" + json.dumps(result))
    return int("error" in result)

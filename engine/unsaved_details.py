"""Read a bounded Git preview in the checkout that owns an Unsaved item."""

import json
import os
from pathlib import Path
import select
import subprocess
import sys
import time

MAX_OUTPUT = 64 * 1024
MAX_FILES = 200
PREFIX = "omaintain-details:"
GIT = ["git", "--no-optional-locks", "--no-lazy-fetch", "--no-replace-objects", "--literal-pathspecs",
       "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null"]
DIFF = ["diff", "--no-color", "--no-ext-diff", "--no-textconv", "--no-renames", "--ignore-submodules=all"]


def git(*args, allow_cut=False):
    deadline = time.monotonic() + 8
    with subprocess.Popen([*GIT, *args], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL) as proc:
        data = bytearray()
        try:
            while len(data) <= MAX_OUTPUT:
                available, _, _ = select.select([proc.stdout], [], [], max(0, deadline - time.monotonic()))
                if not available:
                    raise ValueError("Git took too long to read this checkout.")
                chunk = os.read(proc.stdout.fileno(), min(8192, MAX_OUTPUT + 1 - len(data)))
                if not chunk:
                    if proc.wait(timeout=max(0, deadline - time.monotonic())):
                        raise ValueError(f"Git could not read {args[0]} for this checkout.")
                    return bytes(data), False
                data.extend(chunk)
            if not allow_cut:
                raise ValueError("Too much Git output to read this checkout.")
            return bytes(data[:MAX_OUTPUT]), True
        finally:
            if proc.poll() is None:
                proc.kill()


def line(*args):
    return os.fsdecode(git(*args)[0]).removesuffix("\n")


def records(raw):
    # Ignore a partial trailing record when the output was capped.
    return raw.split(b"\0")[:-1]


def working_files():
    data, cut = git("status", "--porcelain=v1", "-z", "--no-renames", "--untracked-files=all",
                    "--ignore-submodules=all", allow_cut=True)
    files = [{"path": os.fsdecode(entry[3:]), "status": entry[:2].decode("ascii")}
             for entry in records(data)]
    return files, cut


def branch_files(tip):
    # The first-parent boundary is the newest ancestor reachable from a cached remote ref.
    history = line("rev-list", "--first-parent", "--boundary", tip, "--not", "--remotes")
    base = next((entry[1:] for entry in history.splitlines() if entry.startswith("-")), None)
    if not base:
        raise ValueError("No comparison commit in the saved remote refs.")
    data, cut = git(*DIFF, "--name-status", "-z", base, tip, "--", allow_cut=True)
    parts = records(data)
    files = [{"path": os.fsdecode(path), "status": status.decode("ascii")}
             for status, path in zip(parts[::2], parts[1::2])]
    return base, files, cut


def inspect(request):
    for key in list(os.environ):
        if key.startswith("GIT_"):
            del os.environ[key]
    path = Path(request["path"]).expanduser()
    if not path.is_absolute():
        raise ValueError("Expected an absolute checkout path.")
    path = path.resolve(strict=True)
    os.chdir(path)
    if line("rev-parse", "--show-toplevel") != str(path):
        raise ValueError("The path is not the checkout root.")

    # Status and working-tree diffs can otherwise call a configured clean filter.
    keys, _ = git("config", "--null", "--list", "--name-only")
    for driver in sorted({key.rsplit(".", 1)[0] for key in map(os.fsdecode, records(keys))
                          if key.startswith("filter.") and key.count(".") >= 2}):
        for key, value in (("process", ""), ("clean", ""), ("required", "false")):
            GIT.extend(["-c", f"{driver}.{key}={value}"])

    kind, branch = request["kind"], request["branch"]
    if kind not in {"uncommitted", "unpushed", "worktree"}:
        raise ValueError("Unknown Unsaved item.")
    if kind == "unpushed":
        if not branch:
            raise ValueError("No branch was recorded for this item.")
        tip = line("rev-parse", "--verify", "--end-of-options", f"refs/heads/{branch}^{{commit}}")
        base, files, cut = branch_files(tip)
    else:
        if branch and line("rev-parse", "--symbolic-full-name", "HEAD") != f"refs/heads/{branch}":
            raise ValueError("The checkout changed branches. Refresh Unsaved first.")
        files, cut = working_files()
        base = None
        if kind == "worktree" and not files and not cut:
            tip = line("rev-parse", "--verify", "HEAD")
            base, files, cut = branch_files(tip)

    truncated = cut or len(files) > MAX_FILES
    files = files[:MAX_FILES]
    selected = request["file"]
    if selected is None:
        return {"files": files, "base": base, "truncated": truncated}
    entry = next((row for row in files if row["path"] == selected), None)
    if entry is None:
        raise ValueError("This file is no longer in the preview. Reopen the item to refresh it.")
    if entry["status"] == "??":
        return {"untracked": True, "diffs": [], "truncated": False}

    checks = [("branch", [base, tip])] if base else [("staged", ["--cached"]), ("working", [])]
    diffs, truncated = [], False
    for name, args in checks:
        diff, cut = git(*DIFF, *args, "--", selected, allow_cut=True)
        if diff:
            diffs.append({"kind": name, "text": diff.decode("utf-8", errors="replace")})
        truncated |= cut
    return {"diffs": diffs, "truncated": truncated}


def main():
    try:
        result = inspect(json.load(sys.stdin))
    except (KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError) as failure:
        result = {"error": str(failure)[:500]}
    print(PREFIX + json.dumps(result))
    return int("error" in result)


if __name__ == "__main__":
    sys.exit(main())

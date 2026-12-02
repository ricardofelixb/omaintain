"""Run a command until a deadline: then kill its process group, and every process of the user's that carries its tag
in the environment, which leaving the group does not drop, but this one and those it runs in; say so on stderr, leave
the MARK file, which tells the end from the command's own exit 124, and exit 124, as timeout(1) does, so that what runs
it records the end. Standard library only, so that it runs as a script: deadline.py SECONDS NAME=VALUE MARK COMMAND..."""

from __future__ import annotations

import contextlib
import os
import signal
import subprocess
import sys
import time
from typing import List, Set

TIMED_OUT = 124


def kill_tagged(tag: bytes, passes: int = 20) -> None:
    """Kill every process of the user's whose environment holds `tag`, but this one and its ancestors, again until a
    pass finds none: one that forks while a pass runs is found by the next."""
    spared = ancestors()
    for _ in range(passes):
        found = [pid for pid in os.listdir("/proc") if pid.isdigit() and int(pid) not in spared and tagged(pid, tag)]
        for pid in found:
            with contextlib.suppress(OSError):
                os.kill(int(pid), signal.SIGKILL)
        if not found:
            return
        time.sleep(0.05)


def ancestors() -> Set[int]:
    """This process and those it runs under, up to init."""
    found, pid = set(), os.getpid()
    while pid > 1 and pid not in found:
        found.add(pid)
        try:
            with open(f"/proc/{pid}/stat") as f:
                pid = int(f.read().rsplit(")", 1)[1].split()[1])  # the name may hold spaces and parentheses
        except (OSError, ValueError, IndexError):
            break
    return found


def tagged(pid: str, tag: bytes) -> bool:
    try:
        with open(f"/proc/{pid}/environ", "rb") as f:
            return tag in f.read().split(b"\0")
    except OSError:  # gone, or another user's
        return False


def main(args: List[str]) -> int:
    seconds, tag, mark, command = int(args[0]), args[1], args[2], args[3:]
    child = subprocess.Popen(command, preexec_fn=os.setpgrp)  # a group of its own: all it starts, and not this one
    try:
        code = child.wait(seconds)
    except subprocess.TimeoutExpired:
        with contextlib.suppress(OSError):
            os.killpg(child.pid, signal.SIGKILL)
        if tag:
            kill_tagged(tag.encode())
        child.wait()
        if mark:
            with contextlib.suppress(OSError), open(mark, "w"):
                pass
        print(f"\ntimed out after {seconds // 60} min: stopped", file=sys.stderr, flush=True)
        return TIMED_OUT
    return code if code >= 0 else 128 - code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

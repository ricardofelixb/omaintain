"""Run a command until a deadline, for a run without a systemd unit: then kill its process group, and every process of
the user's that carries its tag in the environment, which leaving the group does not drop. Standard library only, so
that it runs as a script: deadline.py SECONDS NAME=VALUE COMMAND..."""

from __future__ import annotations

import contextlib
import os
import signal
import subprocess
import sys
import time
from typing import List


def kill_tagged(tag: bytes, passes: int = 20) -> None:
    """Kill every process of the user's whose environment holds `tag`, but this one, again until a pass finds none:
    one that forks while a pass runs is found by the next."""
    for _ in range(passes):
        found = [pid for pid in os.listdir("/proc") if pid.isdigit() and int(pid) != os.getpid() and tagged(pid, tag)]
        for pid in found:
            with contextlib.suppress(OSError):
                os.kill(int(pid), signal.SIGKILL)
        if not found:
            return
        time.sleep(0.05)


def tagged(pid: str, tag: bytes) -> bool:
    try:
        with open(f"/proc/{pid}/environ", "rb") as f:
            return tag in f.read().split(b"\0")
    except OSError:  # gone, or another user's
        return False


def main(args: List[str]) -> int:
    seconds, tag, command = int(args[0]), args[1], args[2:]
    child = subprocess.Popen(command)
    try:
        code = child.wait(seconds)
    except subprocess.TimeoutExpired:
        if tag:
            kill_tagged(tag.encode())
        os.killpg(os.getpgrp(), signal.SIGKILL)  # what is left of the group, this one included: no exit code is left
        raise
    return code if code >= 0 else 128 - code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

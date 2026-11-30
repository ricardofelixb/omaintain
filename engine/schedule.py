"""The schedule: a systemd user timer that starts `run` every few hours while any fork is switched on.

The units run a copy of the engine under ~/.local/share, not the plugin's own folder, so that a plugin update or a
moved checkout never leaves the timer pointing at nothing. The unit texts are pure functions and systemctl goes
through one runner, `systemctl`, so that the same units can be installed on another machine and tests need no systemd.
"""

from __future__ import annotations

import contextlib
import datetime
import fcntl
import os
import shutil
import tempfile
import threading
from typing import Any, Dict, Iterator, List, Optional, Tuple

from engine import config, github

SERVICE = f"{config.NAME}.service"
TIMER = f"{config.NAME}.timer"
COPIED = ("omarchy-fork-maintenance", "VERSION")  # the files of the engine's folder that make the installed copy
COPIED_FOLDERS = ("engine", "prompts")  # and its folders, when it has them


class Error(Exception):
    """The schedule can't be changed; the message says why."""


def service_text() -> str:
    return (
        "[Unit]\n"
        "Description=Keep the switched-on GitHub forks current with their upstream\n"
        "\n"
        "[Service]\n"
        "Type=oneshot\n"
        f"ExecStart=%h/.local/share/{config.NAME}/{config.NAME} run\n"
    )


def timer_text(hours: Optional[int] = None) -> str:
    """The timer: a run every `hours` hours of the UTC day's clock (the setting's, unless given); 24 is `daily`."""
    hours = hours or config.cadence()["runEveryHours"]
    return (
        "[Unit]\n"
        f"Description=Run omarchy-fork-maintenance every {hours} hours\n"
        "\n"
        "[Timer]\n"
        f"OnCalendar={'daily' if hours == 24 else f'*-*-* 00/{hours}:00:00'}\n"
        "Persistent=true\n"
        "RandomizedDelaySec=900\n"
        "\n"
        "[Install]\n"
        "WantedBy=timers.target\n"
    )


def systemctl(*args: str) -> Tuple[int, str]:
    """systemctl on the user's units; tests replace it."""
    return github.run("systemctl", "--user", *args)


def call(*args: str) -> None:
    code, out = systemctl(*args)
    if code:
        raise Error(f"systemctl {' '.join(args)} failed (exit {code}): {github.last(out)}")


def unit_dir() -> str:
    return os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"), "systemd", "user")


def install_dir() -> str:
    return os.path.expanduser(f"~/.local/share/{config.NAME}")


def run_lock_path() -> str:
    return os.path.join(config.state_dir(), "run.lock")


def version_of(folder: str) -> Optional[str]:
    try:
        with open(os.path.join(folder, "VERSION")) as f:
            return f.read().strip() or None
    except OSError:
        return None


def install_copy() -> bool:
    """Copy the engine, its entry script, `engine/`, `prompts/` and `VERSION`, to the install folder, unless that
    holds this very version already. True when it copied."""
    source = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
    target = install_dir()
    entry = os.path.join(target, config.NAME)
    if os.path.realpath(target) == source or (os.path.exists(entry) and version_of(target) == version_of(source)):
        return False
    staging, old = f"{target}.new", f"{target}.old"
    try:
        for leftover in (staging, old):
            shutil.rmtree(leftover, ignore_errors=True)
        os.makedirs(staging)
        for name in COPIED:
            if os.path.exists(os.path.join(source, name)):
                shutil.copy2(os.path.join(source, name), staging)
        for name in COPIED_FOLDERS:
            if os.path.isdir(os.path.join(source, name)):
                ignore = shutil.ignore_patterns("__pycache__")
                shutil.copytree(os.path.join(source, name), os.path.join(staging, name), ignore=ignore)
        if os.path.exists(target):
            os.rename(target, old)
        os.rename(staging, target)
        shutil.rmtree(old, ignore_errors=True)
    except OSError as error:
        raise Error(f"can't install the engine to {target}: {error}") from None
    return True


def write_units() -> bool:
    """Write the two units where they differ. True when it wrote any."""
    changed = False
    try:
        os.makedirs(unit_dir(), exist_ok=True)
        for name, text in ((SERVICE, service_text()), (TIMER, timer_text())):
            path = os.path.join(unit_dir(), name)
            try:
                with open(path) as f:
                    if f.read() == text:
                        continue
            except OSError:
                pass
            fd, temp = tempfile.mkstemp(prefix=".unit-", dir=unit_dir())
            with os.fdopen(fd, "w") as f:
                f.write(text)
            os.replace(temp, path)
            changed = True
    except OSError as error:
        raise Error(f"can't write the units in {unit_dir()}: {error}") from None
    return changed


def installed() -> bool:
    return all(os.path.exists(os.path.join(unit_dir(), name)) for name in (SERVICE, TIMER))


_held = threading.local()  # how deep this thread is in timer_lock, which may be asked for again inside itself


@contextlib.contextmanager
def timer_lock() -> Iterator[None]:
    """Held across everything that reads the cadence and applies it to the timer, in every process: a refresh that
    read the old hours can't write them over a change made meanwhile. Waits for its turn; asking again inside it
    is free."""
    depth = getattr(_held, "depth", 0)
    if depth:
        _held.depth = depth + 1
        try:
            yield
        finally:
            _held.depth -= 1
        return
    try:
        os.makedirs(config.state_dir(), exist_ok=True)
        lock = open(os.path.join(config.state_dir(), "timer.lock"), "a")
    except OSError as error:
        raise Error(f"can't open the timer lock in {config.state_dir()}: {error}") from None
    with lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        _held.depth = 1
        try:
            yield
        finally:
            _held.depth = 0


def keep(slugs: List[str]) -> None:
    """Bring the schedule in step with the switches: with any fork on, the engine's copy, the units and the started
    timer; with none, no timer and no units."""
    with timer_lock():
        if slugs:
            install_copy()
            write_units()
            call("daemon-reload")
            call("enable", "--now", TIMER)
        elif installed():
            call("disable", "--now", TIMER)
            for name in (SERVICE, TIMER):
                with contextlib.suppress(FileNotFoundError):
                    os.remove(os.path.join(unit_dir(), name))
            call("daemon-reload")


def unapplied_path() -> str:
    return os.path.join(config.state_dir(), "timer-unapplied")


def unapplied() -> bool:
    return os.path.exists(unapplied_path())


def mark_unapplied() -> None:
    """A unit was written that systemd hasn't loaded yet: kept on disk, so that a failed reload or restart is tried
    again by the next call instead of looking done."""
    try:
        os.makedirs(config.state_dir(), exist_ok=True)
        open(unapplied_path(), "a").close()
    except OSError as error:
        raise Error(f"can't write {unapplied_path()}: {error}") from None


def apply_units() -> None:
    """Load the written units and restart the timer, which then runs at the written hours."""
    call("daemon-reload")
    call("restart", TIMER)
    with contextlib.suppress(FileNotFoundError):
        os.remove(unapplied_path())


def retime() -> None:
    """The installed timer runs at the hours the config says now: rewritten, and restarted when it changed or an
    earlier change didn't take."""
    with timer_lock():
        if installed():
            if write_units():
                mark_unapplied()
            if unapplied():
                apply_units()


def refresh() -> None:
    """A newer engine than the installed copy brings the copy and the units up to date."""
    with timer_lock():
        if installed():
            copied = install_copy()
            if write_units():
                mark_unapplied()
            if unapplied():
                apply_units()
            elif copied:
                call("daemon-reload")


def show() -> Dict[str, Any]:
    """What `schedule show --json` prints."""
    answer: Dict[str, Any] = {
        "installed": installed(),
        "active": False,
        "next": None,
        "version": version_of(install_dir()),
    }
    if answer["installed"]:
        answer["active"] = systemctl("is-active", TIMER)[0] == 0
        code, out = systemctl("show", "-p", "NextElapseUSecRealtime", "--value", "--timestamp=unix", TIMER)
        if code == 0 and out.startswith("@") and out[1:].isdigit():
            answer["next"] = datetime.datetime.fromtimestamp(int(out[1:]), datetime.timezone.utc).isoformat()
    return answer


@contextlib.contextmanager
def run_lock(wait: bool = False) -> Iterator[bool]:
    """Held for the length of a run: False when another run on this machine holds it, unless `wait` holds on until
    that run is over."""
    try:
        os.makedirs(config.state_dir(), exist_ok=True)
        held = open(run_lock_path(), "a")
    except OSError as error:
        raise Error(f"can't open {run_lock_path()}: {error}") from None
    with held:
        try:
            fcntl.flock(held, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        except OSError:
            yield False
            return
        yield True

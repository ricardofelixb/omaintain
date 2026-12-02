"""The schedule: a systemd user timer that starts `run` every hour while any fork is switched on, and the slot, a
weekday and an hour the user chose, at which all forks sync.

The units run a copy of the engine under ~/.local/share, not the plugin's own folder, so that a plugin update or a
moved checkout never leaves the timer pointing at nothing. The unit texts are pure functions and systemctl goes
through one runner, `systemctl`, so that the same units can be installed on another machine and tests need no systemd.
"""

from __future__ import annotations

import contextlib
import datetime
import errno
import fcntl
import os
import shutil
import tempfile
from typing import Any, Dict, Iterator, List, Optional, Tuple

from engine import agents, config, github

SERVICE = f"{config.NAME}.service"
TIMER = f"{config.NAME}.timer"
COPIED = ("omaintain", "VERSION")  # the files of the engine's folder that make the installed copy
COPIED_FOLDERS = ("engine", "prompts", "skills")  # and its folders, when it has them


class Error(Exception):
    """The schedule can't be changed; the message says why."""


def service_text() -> str:
    return (
        "[Unit]\n"
        "Description=Keep the switched-on GitHub forks current with their upstream\n"
        "\n"
        "[Service]\n"
        "Type=oneshot\n"
        f"ExecStart=%h/.local/share/{config.NAME}/{config.NAME} --here run\n"
    )


def timer_text() -> str:
    """The timer: a run every hour, which advances merges, checks and agents, and syncs once the slot has passed."""
    return (
        "[Unit]\n"
        "Description=Run omaintain every hour\n"
        "\n"
        "[Timer]\n"
        "OnCalendar=hourly\n"
        "Persistent=true\n"
        "RandomizedDelaySec=900\n"
        "\n"
        "[Install]\n"
        "WantedBy=timers.target\n"
    )


def slot(at: datetime.datetime, chosen: Optional[Dict[str, Any]] = None) -> datetime.datetime:
    """The latest time at or before `at` that the schedule (the config's, unless given) names, by this machine's
    local clock: a fork that hasn't synced since is due, so a slot missed while the machine was off is caught up
    by its next run."""
    chosen = chosen or config.schedule()
    local = at.astimezone().replace(tzinfo=None)  # the wall clock, which the hour and the weekday are read on
    wall = local.replace(hour=chosen["hour"], minute=0, second=0, microsecond=0)
    if chosen["every"] == "week":
        wall -= datetime.timedelta(days=(wall.weekday() - config.WEEKDAYS.index(chosen["weekday"])) % 7)
    if wall > local:
        wall -= datetime.timedelta(days=7 if chosen["every"] == "week" else 1)
    return wall.astimezone()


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


SWAP_TRIES = 5


def restore_aside(target: str, asides: List[str]) -> str:
    """After a swap that failed: the copy moved aside last goes back where it was, so the timer still has an engine to
    run. The folders aside are deleted by the caller; one that can't go back is left out of that, and the words say where."""
    if not asides or os.path.exists(target):
        return ""
    last = asides.pop()
    try:
        os.rename(last, target)
    except OSError:
        return f" (the engine it replaced is kept in {last})"
    return ""


def install_copy() -> bool:
    """Copy the engine, its entry script, `engine/`, `prompts/`, `skills/` and `VERSION`, to the install folder, unless that
    holds this very version already. True when it copied. Installers in this version take turns on the timer lock, and
    each stages in a folder of its own, so an older one that doesn't take the lock can't share its folders either."""
    source = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
    target = install_dir()
    entry = os.path.join(target, config.NAME)
    if os.path.realpath(target) == source:
        return False
    with timer_lock():
        if os.path.exists(entry) and version_of(target) == version_of(source):
            return False
        staging, asides = "", []
        try:
            os.makedirs(os.path.dirname(target), exist_ok=True)
            staging = tempfile.mkdtemp(prefix=f"{os.path.basename(target)}.new.", dir=os.path.dirname(target))
            os.chmod(staging, 0o755)
            for name in COPIED:
                if os.path.exists(os.path.join(source, name)):
                    shutil.copy2(os.path.join(source, name), staging)
            for name in COPIED_FOLDERS:
                if os.path.isdir(os.path.join(source, name)):
                    ignore = shutil.ignore_patterns("__pycache__")
                    shutil.copytree(os.path.join(source, name), os.path.join(staging, name), ignore=ignore)
            # Moving the old copy aside and the new one in is two steps, and an installer of an older version, which
            # takes no lock, can slip its own copy in between: then the target is there again, and it is moved aside too.
            for attempt in range(SWAP_TRIES):
                if os.path.exists(target):
                    aside = f"{staging}.old{attempt}"
                    try:
                        os.rename(target, aside)
                        asides.append(aside)  # recorded once it exists: an older installer may have moved it first
                    except FileNotFoundError:
                        pass
                try:
                    os.rename(staging, target)
                    staging = ""
                    break
                except OSError as error:
                    if error.errno not in (errno.ENOTEMPTY, errno.EEXIST) or attempt == SWAP_TRIES - 1:
                        raise
        except OSError as error:
            kept = restore_aside(target, asides)
            raise Error(f"can't install the engine to {target}: {error}{kept}") from None
        finally:
            for leftover in [staging] + asides:
                if leftover:
                    shutil.rmtree(leftover, ignore_errors=True)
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


@contextlib.contextmanager
def timer_lock() -> Iterator[None]:
    """Held across everything that writes the units and tells systemd, in every process: two of them can't leave
    the timer half applied. Waits for its turn; asking again inside it is free."""
    try:
        lock = config.locked("timer.lock")
        lock.__enter__()
    except config.LockError as error:
        raise Error(str(error)) from None
    try:
        yield
    finally:
        lock.__exit__(None, None, None)


def wanted() -> List[str]:
    """What the timer runs for: the forks and the upkeep repos switched on and, with none, what the agents left, which
    only a run sweeps: the loop of a fork switched off until its PR is closed or merged, a last log until its week is
    over, the files of an upkeep repo switched off."""
    from engine import upkeep  # here: upkeep imports sync, which imports this module

    return config.enabled_slugs() + config.upkeep_slugs() or list(agents.leftovers()) + upkeep.leftovers()


def keep(slugs: List[str]) -> None:
    """Bring the schedule in step with what it runs for (`wanted`): with anything, the engine's copy, the units and
    the started timer; with nothing, no timer and no units."""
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


def rest() -> None:
    """No timer once it has nothing to run for. A fork switched on meanwhile keeps its timer: the two take turns."""
    with timer_lock():
        if not wanted():
            keep([])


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
    """Load the written units and restart the timer, which then runs as written."""
    call("daemon-reload")
    call("restart", TIMER)
    with contextlib.suppress(FileNotFoundError):
        os.remove(unapplied_path())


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

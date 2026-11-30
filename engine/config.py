"""The switches: `config.json` under $XDG_CONFIG_HOME, and the folder the run's clones live in."""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import tempfile
import threading
from typing import Any, Dict, Iterator, List, Optional

NAME = "omarchy-fork-maintenance"
VERSION = 1
SETTINGS = {"sync": True, "merge": True, "tags": False, "agent": True}  # what each fork does, until the user says otherwise
SYNC_DAYS = (1, 30)  # the days between upstream syncs the user may choose
RUN_HOURS = (1, 2, 3, 4, 6, 8, 12, 24)  # the hours between runs: each maps onto one OnCalendar expression
DEFAULT_SYNC_DAYS = 7
DEFAULT_RUN_HOURS = 6
REVIEW_ROUNDS = (1, 5)  # the review rounds the user may choose
DEFAULT_REVIEW_ROUNDS = 3


class ConfigError(Exception):
    """The config can't be read or understood; the message says what to do."""


def config_dir() -> str:
    return os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"), NAME)


def state_dir() -> str:
    return os.path.join(os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state"), NAME)


def work_dir() -> str:
    """Where a run's throwaway clones go."""
    return os.path.join(state_dir(), "work")


def path() -> str:
    return os.path.join(config_dir(), "config.json")


class LockError(Exception):
    """A lock file can't be opened; the message says where."""


_depth = threading.local()  # per lock name, how deep this thread is in it: asking again inside it is free


@contextlib.contextmanager
def locked(name: str) -> Iterator[None]:
    """Hold the named lock, a file beside the config, against every process; wait for its turn."""
    held = getattr(_depth, "held", None)
    if held is None:
        held = _depth.held = {}
    if held.get(name):
        held[name] += 1
        try:
            yield
        finally:
            held[name] -= 1
        return
    try:
        os.makedirs(config_dir(), exist_ok=True)
        lock = open(os.path.join(config_dir(), name), "a")
    except OSError as error:
        raise LockError(f"can't open the {name} lock in {config_dir()}: {error}") from None
    with lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        held[name] = 1
        try:
            yield
        finally:
            held[name] = 0


@contextlib.contextmanager
def transaction() -> Iterator[None]:
    """Every read-modify-write of the config happens in one, so that two writers (the panel's settings and cadence,
    a switch) can't each save what they read before the other's change."""
    try:
        lock = locked("config.lock")
        lock.__enter__()
    except LockError as error:
        raise ConfigError(str(error)) from None
    try:
        yield
    finally:
        lock.__exit__(None, None, None)


def load() -> Dict[str, Any]:
    """The config; an empty one when there is none yet."""
    try:
        with open(path()) as f:
            data = json.load(f)
    except FileNotFoundError:
        return {"version": VERSION, "forks": {}}
    except (OSError, ValueError) as error:
        raise ConfigError(f"{path()} can't be read ({error}); fix or remove it") from None
    if not isinstance(data, dict) or data.get("version") != VERSION or not isinstance(data.get("forks"), dict):
        raise ConfigError(f"{path()} is not a version {VERSION} config; this engine leaves it as it is")
    return data


def enabled_slugs() -> List[str]:
    forks = load()["forks"]
    return sorted(slug for slug, entry in forks.items() if isinstance(entry, dict) and entry.get("enabled") is True)


def settings(slug: str) -> Dict[str, bool]:
    """What a fork does: its settings, the default for each the config doesn't hold."""
    entry = load()["forks"].get(slug)
    held = entry if isinstance(entry, dict) else {}
    return {name: held[name] if isinstance(held.get(name), bool) else default for name, default in SETTINGS.items()}


def cadence() -> Dict[str, int]:
    """`syncEveryDays` and `runEveryHours`, for all forks; the default for one the config lacks or holds wrong."""
    data = load()
    days, hours = data.get("syncEveryDays"), data.get("runEveryHours")
    days_ok = type(days) is int and SYNC_DAYS[0] <= days <= SYNC_DAYS[1]
    return {
        "syncEveryDays": days if days_ok else DEFAULT_SYNC_DAYS,
        "runEveryHours": hours if type(hours) is int and hours in RUN_HOURS else DEFAULT_RUN_HOURS,
    }


def choice_of(held: Any) -> Dict[str, str]:
    """An agent's choice as the config holds it: {"preset": id} or {"custom": command}, with its "model" and "effort"
    when set; {} for none or one held wrong. A model or effort held wrong is left out: the harness's default."""
    if not isinstance(held, dict):
        return {}
    kinds = [kind for kind in ("preset", "custom") if kind in held]
    if len(kinds) != 1 or not isinstance(held[kinds[0]], str) or not held[kinds[0]]:
        return {}
    choice = {kinds[0]: held[kinds[0]]}
    for key in ("model", "effort"):
        value = held.get(key)
        if isinstance(value, str) and value.strip() and len(value) <= 200 and value.isprintable():
            choice[key] = value
    return choice


def agent() -> Dict[str, str]:
    """The agent the user chose for all forks: {"preset": id} or {"custom": command}, with its "model" and "effort";
    {} for none, or one the config holds wrong, which leaves the first installed preset."""
    return choice_of(load().get("agent"))


def conventions() -> bool:
    """Whether "Recommended fork conventions" is on, for all forks; off until the user turns it on."""
    return load().get("conventions") is True


def set_conventions(on: bool) -> None:
    with transaction():
        data = load()
        data["conventions"] = on
        save(data)


def review() -> Dict[str, Any]:
    """The review of the agent's merge, for all forks: {"enabled", "rounds", "agent"}, the default for each the
    config lacks or holds wrong; "agent" {} is the resolver's."""
    held = load().get("review")
    held = held if isinstance(held, dict) else {}
    rounds = held.get("rounds")
    return {
        "enabled": held.get("enabled") is not False,
        "rounds": rounds if type(rounds) is int and REVIEW_ROUNDS[0] <= rounds <= REVIEW_ROUNDS[1] else DEFAULT_REVIEW_ROUNDS,
        "agent": choice_of(held.get("agent")),
    }


def set_review(enabled: Optional[bool] = None, rounds: Optional[int] = None, choice: Optional[Dict[str, str]] = None) -> None:
    """Save what is given of the review, keeping the rest; `choice` {} is the resolver's agent."""
    if rounds is not None and not REVIEW_ROUNDS[0] <= rounds <= REVIEW_ROUNDS[1]:
        raise ConfigError(f"{rounds} review rounds is not possible; choose {REVIEW_ROUNDS[0]} to {REVIEW_ROUNDS[1]}")
    with transaction():
        data = load()
        held = {key: value for key, value in review().items() if key != "agent"}
        current = review()["agent"]
        if current:
            held["agent"] = current
        if enabled is not None:
            held["enabled"] = enabled
        if rounds is not None:
            held["rounds"] = rounds
        if choice is not None:
            held.pop("agent", None)
            if choice:
                held["agent"] = choice
        data["review"] = held
        save(data)


def set_agent(choice: Dict[str, str]) -> None:
    """Save the agent's choice, checked by its caller, keeping everything else."""
    with transaction():
        data = load()
        data["agent"] = choice
        save(data)


def save(data: Dict[str, Any]) -> None:
    """Write the config to a temp file and rename it over the old one."""
    os.makedirs(config_dir(), exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix=".config-", suffix=".tmp", dir=config_dir())
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(data, f, indent=2, sort_keys=True)
            f.write("\n")
        os.replace(temp, path())
    except BaseException:
        if os.path.exists(temp):
            os.unlink(temp)
        raise


def set_enabled(slug: str, enabled: bool) -> None:
    """Switch a fork on or off, keeping everything else the config holds, its settings included."""
    with transaction():
        data = load()
        entry = data["forks"].get(slug)
        data["forks"][slug] = {**(entry if isinstance(entry, dict) else {}), "enabled": enabled}
        save(data)


def set_setting(slug: str, name: str, on: bool) -> None:
    """Change one setting of a fork the config holds."""
    if name not in SETTINGS:
        raise ConfigError(f"{name} is not a setting; the settings are {', '.join(SETTINGS)}")
    with transaction():
        data = load()
        if not isinstance(data["forks"].get(slug), dict):
            raise ConfigError(f"{slug} is not switched on yet; switch it on first")
        data["forks"][slug] = {**settings(slug), **data["forks"][slug], name: on}
        save(data)


def set_cadence(sync_days: Optional[int], run_hours: Optional[int]) -> None:
    """Save the days between syncs and the hours between runs; the message says what a refused value may be."""
    if sync_days is not None and not SYNC_DAYS[0] <= sync_days <= SYNC_DAYS[1]:
        raise ConfigError(f"syncs every {sync_days} days is not possible; choose {SYNC_DAYS[0]} to {SYNC_DAYS[1]}")
    if run_hours is not None and run_hours not in RUN_HOURS:
        choices = ", ".join(map(str, RUN_HOURS))
        raise ConfigError(f"runs every {run_hours} hours is not possible; choose one of {choices}")
    with transaction():
        data = load()
        for key, value in (("syncEveryDays", sync_days), ("runEveryHours", run_hours)):
            if value is not None:
                data[key] = value
        save(data)

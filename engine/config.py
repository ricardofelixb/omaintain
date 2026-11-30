"""The switches: `config.json` under $XDG_CONFIG_HOME, and the folder the run's clones live in."""

from __future__ import annotations

import json
import os
import tempfile
from typing import Any, Dict, List, Optional

NAME = "omarchy-fork-maintenance"
VERSION = 1
SETTINGS = {"sync": True, "merge": True, "tags": False}  # what each fork does, until the user says otherwise
SYNC_DAYS = (1, 30)  # the days between upstream syncs the user may choose
RUN_HOURS = (1, 2, 3, 4, 6, 8, 12, 24)  # the hours between runs: each maps onto one OnCalendar expression
DEFAULT_SYNC_DAYS = 7
DEFAULT_RUN_HOURS = 6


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
    """What a fork does: the three settings, the default for each the config doesn't hold."""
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
    data = load()
    entry = data["forks"].get(slug)
    data["forks"][slug] = {**(entry if isinstance(entry, dict) else {}), "enabled": enabled}
    save(data)


def set_setting(slug: str, name: str, on: bool) -> None:
    """Change one setting of a fork the config holds."""
    if name not in SETTINGS:
        raise ConfigError(f"{name} is not a setting; the settings are {', '.join(SETTINGS)}")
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
    data = load()
    for key, value in (("syncEveryDays", sync_days), ("runEveryHours", run_hours)):
        if value is not None:
            data[key] = value
    save(data)

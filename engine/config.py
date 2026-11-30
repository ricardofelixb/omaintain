"""The switches: `config.json` under $XDG_CONFIG_HOME, and the folder the run's clones live in."""

from __future__ import annotations

import json
import os
import tempfile
from typing import Any, Dict, List

NAME = "omarchy-fork-maintenance"
VERSION = 1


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


def set_enabled(slug: str, enabled: bool) -> None:
    """Switch a fork on or off, keeping everything else the config holds. Written to a temp file and renamed."""
    data = load()
    entry = data["forks"].get(slug)
    data["forks"][slug] = {**(entry if isinstance(entry, dict) else {}), "enabled": enabled}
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

"""The switches: `config.json` under $XDG_CONFIG_HOME, and the folder the run's clones live in."""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import tempfile
import threading
from typing import Any, Dict, Iterator, List, Optional

NAME = "omaintain"
VERSION = 1
SETTINGS = {"sync": True, "merge": True, "agent": True}  # what the forks get, until the user says otherwise
FORK_SWITCHES = {"tags": "tags", "local-checks": "localChecks"}  # a fork's own switches as `set` names them, off until turned on
WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
SCHEDULE = {"every": "week", "weekday": "monday", "hour": 3}  # when all forks sync, on the runner's own clock
UPKEEP_SCHEDULE = {"weekdays": ["monday", "thursday"], "hour": 3}  # when upkeep runs, on the runner's own clock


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
    """Every read-modify-write of the config happens in one, so that two writers (the panel's settings and schedule,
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
    return migrated(rescheduled(data))


def rescheduled(data: Dict[str, Any]) -> Dict[str, Any]:
    """A config from before 0.11.0, when each fork synced `syncEveryDays` after its own last sync and the timer's
    hours were a setting, with the one schedule: daily for a sync every day, weekly for any other. The next save
    writes it so. A schedule the config already holds stays."""
    days = data.pop("syncEveryDays", None)
    data.pop("runEveryHours", None)
    if type(days) is int and days == 1 and not isinstance(data.get("schedule"), dict):
        data["schedule"] = {**SCHEDULE, "every": "day"}
    return data


def migrated(data: Dict[str, Any]) -> Dict[str, Any]:
    """A config from before 0.10.0, when each fork held its own settings, with them as the one set for all forks: a
    setting is on when any switched-on fork had it on. A set the config already holds stays. And one from 0.10.0 to
    0.16.0, when tags were in that set, with tags as each fork's own again: on for the forks switched on, when the
    one switch was. The next save writes it so."""
    entries = [entry for entry in data["forks"].values() if isinstance(entry, dict)]
    held = data.get("settings")
    if isinstance(held, dict) and "tags" in held:
        on = held.pop("tags") is True
        for entry in entries:
            entry.pop("tags", None)
            if on and entry.get("enabled") is True:
                entry["tags"] = True
    if not any(SETTINGS.keys() & entry.keys() for entry in entries):
        return data
    on = [entry for entry in entries if entry.get("enabled") is True]
    if on and not isinstance(data.get("settings"), dict):
        had = {name: [e[name] if isinstance(e.get(name), bool) else default for e in on] for name, default in SETTINGS.items()}
        data["settings"] = {name: any(values) for name, values in had.items()}
    for slug, entry in data["forks"].items():
        if isinstance(entry, dict):
            data["forks"][slug] = {key: value for key, value in entry.items() if key not in SETTINGS}
    return data


def enabled_slugs() -> List[str]:
    forks = load()["forks"]
    return sorted(slug for slug, entry in forks.items() if isinstance(entry, dict) and entry.get("enabled") is True)


def upkeep() -> Dict[str, Any]:
    """The upkeep of the user's own repos, apart from the fork settings: {"repos": {slug: {"enabled", "merge"}},
    "schedule": {"weekdays", "hour"}, "agent", "reviewer"}, the default for each the config lacks or holds wrong; agent
    {} is the first installed preset, reviewer {} the agent."""
    held = load().get("upkeep")
    held = held if isinstance(held, dict) else {}
    repos = held.get("repos") if isinstance(held.get("repos"), dict) else {}
    when = held.get("schedule") if isinstance(held.get("schedule"), dict) else {}
    days = when.get("weekdays")
    days_ok = isinstance(days, list) and bool(days) and all(day in WEEKDAYS for day in days)
    hour = when.get("hour")
    return {
        "repos": {
            slug: {"enabled": entry.get("enabled") is True, "merge": entry.get("merge") is True}
            for slug, entry in repos.items() if isinstance(entry, dict)
        },
        "schedule": {
            "weekdays": [day for day in WEEKDAYS if day in days] if days_ok else list(UPKEEP_SCHEDULE["weekdays"]),
            "hour": hour if type(hour) is int and 0 <= hour <= 23 else UPKEEP_SCHEDULE["hour"],
        },
        "agent": choice_of(held.get("agent")),
        "reviewer": choice_of(held.get("reviewer")),
    }


def upkeep_slugs() -> List[str]:
    return sorted(slug for slug, entry in upkeep()["repos"].items() if entry["enabled"])


def anything_on() -> bool:
    """Whether a fork or an upkeep repo is switched on: what the timer is for."""
    return bool(enabled_slugs() or upkeep_slugs())


def settings() -> Dict[str, bool]:
    """What the switched-on forks get, all of them alike: the default for each setting the config doesn't hold."""
    held = load().get("settings")
    held = held if isinstance(held, dict) else {}
    return {name: held[name] if isinstance(held.get(name), bool) else default for name, default in SETTINGS.items()}


def alma() -> Dict[str, str]:
    """Optional destinations for notices: an Alma thread ID or the bot whose DM thread to use."""
    held = load().get("alma")
    if not isinstance(held, dict):
        return {}
    return {key: held[key].strip() for key in ("threadId", "bot") if isinstance(held.get(key), str) and held[key].strip()}


def schedule() -> Dict[str, Any]:
    """When all forks sync: every `day` or `week`, on which `weekday` of a week, at which `hour`; the default for
    one the config lacks or holds wrong."""
    held = load().get("schedule")
    held = held if isinstance(held, dict) else {}
    ok = {
        "every": held.get("every") in ("day", "week"),
        "weekday": held.get("weekday") in WEEKDAYS,
        "hour": type(held.get("hour")) is int and 0 <= held["hour"] <= 23,
    }
    return {name: held[name] if ok[name] else default for name, default in SCHEDULE.items()}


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
    """The review of the agent's merge, for all forks: {"enabled", "agent"}, the default for each the config lacks or
    holds wrong; "agent" {} is the resolver's. A cap from when it was a setting is left unread."""
    held = load().get("review")
    held = held if isinstance(held, dict) else {}
    return {"enabled": held.get("enabled") is not False, "agent": choice_of(held.get("agent"))}


def set_review(enabled: Optional[bool] = None, choice: Optional[Dict[str, str]] = None) -> None:
    """Save what is given of the review, keeping the rest; `choice` {} is the resolver's agent."""
    with transaction():
        data = load()
        held = {key: value for key, value in review().items() if key != "agent"}
        current = review()["agent"]
        if current:
            held["agent"] = current
        if enabled is not None:
            held["enabled"] = enabled
        if choice is not None:
            held.pop("agent", None)
            if choice:
                held["agent"] = choice
        data["review"] = held
        save(data)


def updates() -> Dict[str, Any]:
    """"Update my machines after a merge" and the folders with the user's clones, for all forks: {"enabled",
    "folders", "machines"}, folders None for the default list, machines the other machines kept updated over ssh, each
    {"target"}."""
    held = load().get("updates")
    held = held if isinstance(held, dict) else {}
    folders = held.get("folders")
    ok = isinstance(folders, list) and all(isinstance(folder, str) and not folder_problem(folder) for folder in folders)
    return {"enabled": held.get("enabled") is not False, "folders": folders if ok else None, "machines": machines_of(held)}


def machines_of(held: Dict[str, Any]) -> List[Dict[str, str]]:
    listed = held.get("machines")
    found = [m for m in listed if isinstance(m, dict) and isinstance(m.get("target"), str)] if isinstance(listed, list) else []
    return [{"target": m["target"]} for m in found]


def set_machine(target: str, listed: bool) -> None:
    """Add a machine to keep updated, or take it out; adding one already there keeps it once."""
    with transaction():
        data = load()
        held = dict(data["updates"]) if isinstance(data.get("updates"), dict) else {}
        machines = [m for m in machines_of(held) if m["target"] != target or listed]
        if listed and {"target": target} not in machines:
            machines.append({"target": target})
        if machines:
            held["machines"] = machines
        else:
            held.pop("machines", None)
        data["updates"] = held
        save(data)


def folder_problem(folder: str) -> str:
    """Why a folder can't be searched for clones; '' when it can."""
    if not (folder == "~" or folder.startswith(("~/", "/"))) or not folder.isprintable():
        return f"{folder!r} is not a folder: give a path that starts with ~/ or /"
    return ""


UNSET = object()


def set_updates(enabled: Optional[bool] = None, folders: Any = UNSET) -> None:
    """Save the switch or the folders, keeping the rest; on and folders None are the defaults, saved as absent."""
    if folders is not UNSET and folders is not None:
        problem = next((folder_problem(folder) for folder in folders if folder_problem(folder)), "")
        if problem or not folders:
            raise ConfigError(problem or "name at least one folder, or default")
    with transaction():
        data = load()
        held = dict(data["updates"]) if isinstance(data.get("updates"), dict) else {}
        if enabled is True:
            held.pop("enabled", None)
        elif enabled is False:
            held["enabled"] = False
        if folders is None:
            held.pop("folders", None)
        elif folders is not UNSET:
            held["folders"] = list(folders)
        data["updates"] = held
        save(data)


def update_command(slug: str) -> str:
    """The command run in each copy of the fork that updated; '' for none."""
    entry = load()["forks"].get(slug)
    command = entry.get("updateCommand") if isinstance(entry, dict) else None
    return command if isinstance(command, str) else ""


def set_update_command(slug: str, command: str) -> None:
    """Save a fork's update command, one line; '' removes it."""
    set_fork(slug, "updateCommand", one_line(command, "update"))


def one_line(command: str, what: str) -> str:
    if not command.strip().isprintable():
        raise ConfigError(f"the {what} command is one line")
    return command.strip()


def fork_options(slug: str) -> Dict[str, Any]:
    """What a fork holds of its own: whether it gets release tags, and whether its checks run on the runner, with
    their command; off and '' for what the config lacks or holds wrong."""
    entry = load()["forks"].get(slug)
    entry = entry if isinstance(entry, dict) else {}
    command = entry.get("checkCommand")
    switches = {key: entry.get(key) is True for key in FORK_SWITCHES.values()}
    return {**switches, "checkCommand": command if isinstance(command, str) else ""}


def set_check_command(slug: str, command: str) -> None:
    """Save the command of a fork's local checks, one line; '' removes it."""
    set_fork(slug, "checkCommand", one_line(command, "check"))


def set_fork(slug: str, key: str, value: Any) -> None:
    """Save one thing a fork holds of its own; off or '' is left out of the config, as it is the default."""
    with transaction():
        data = load()
        if not isinstance(data["forks"].get(slug), dict):
            raise ConfigError(f"{slug} is not switched on yet; switch it on first")
        entry = {**data["forks"][slug], key: value}
        if not value:
            del entry[key]
        data["forks"][slug] = entry
        save(data)


def set_agent(choice: Dict[str, str]) -> None:
    """Save the agent's choice, checked by its caller, keeping everything else."""
    with transaction():
        data = load()
        data["agent"] = choice
        save(data)


def change_upkeep(change: Any) -> None:
    """Read the upkeep section, let `change` edit it, save it; nothing else the config holds is touched."""
    with transaction():
        data = load()
        held = upkeep()
        change(held)
        data["upkeep"] = held
        save(data)


def set_upkeep_enabled(slug: str, enabled: bool) -> None:
    """Switch an upkeep repo on or off, keeping its merge choice; merge is off until turned on."""
    def change(held: Dict[str, Any]) -> None:
        held["repos"][slug] = {**held["repos"].get(slug, {"merge": False}), "enabled": enabled}

    change_upkeep(change)


def set_upkeep_merge(slug: str, merge: bool) -> None:
    """Save a held repo's merge choice: on is a squash merge once checks pass, off a draft PR."""
    def change(held: Dict[str, Any]) -> None:
        if slug not in held["repos"]:
            raise ConfigError(f"{slug} is not held by upkeep; switch it on first")
        held["repos"][slug]["merge"] = merge

    change_upkeep(change)


def set_upkeep_schedule(weekdays: Optional[List[str]] = None, hour: Optional[int] = None) -> None:
    """Save the parts of upkeep's schedule that are given, the weekdays in week order without repeats."""
    if weekdays is not None:
        wrong = next((day for day in weekdays if day not in WEEKDAYS), None)
        if wrong is not None or not weekdays:
            raise ConfigError(f"{wrong} is not a weekday; choose from {', '.join(WEEKDAYS)}" if weekdays else "choose at least one weekday")
    if hour is not None and not 0 <= hour <= 23:
        raise ConfigError(f"upkeep at hour {hour} is not possible; choose 0 to 23")

    def change(held: Dict[str, Any]) -> None:
        if weekdays is not None:
            held["schedule"]["weekdays"] = [day for day in WEEKDAYS if day in weekdays]
        if hour is not None:
            held["schedule"]["hour"] = hour

    change_upkeep(change)


def set_upkeep_agent(choice: Dict[str, str]) -> None:
    """Save upkeep's agent choice, checked by its caller; the fork agent is not touched."""
    change_upkeep(lambda held: held.update(agent=choice))


def set_upkeep_reviewer(choice: Dict[str, str]) -> None:
    """Save upkeep's reviewer, checked by its caller; {} is upkeep's agent. The fork reviewer is not touched."""
    change_upkeep(lambda held: held.update(reviewer=choice))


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
    """Switch a fork on or off, keeping everything else the config holds."""
    with transaction():
        data = load()
        entry = data["forks"].get(slug)
        data["forks"][slug] = {**(entry if isinstance(entry, dict) else {}), "enabled": enabled}
        save(data)


def set_setting(name: str, on: bool) -> None:
    """Change one setting, for all forks."""
    if name not in SETTINGS:
        raise ConfigError(f"{name} is not a setting; the settings are {', '.join(SETTINGS)}")
    with transaction():
        data = load()
        data["settings"] = {**settings(), name: on}
        save(data)


def set_schedule(every: Optional[str] = None, weekday: Optional[str] = None, hour: Optional[int] = None) -> None:
    """Save the parts of the schedule that are given; the message says what a refused one may be."""
    if every is not None and every not in ("day", "week"):
        raise ConfigError(f"a sync every {every} is not possible; choose day or week")
    if weekday is not None and weekday not in WEEKDAYS:
        raise ConfigError(f"{weekday} is not a weekday; choose one of {', '.join(WEEKDAYS)}")
    if hour is not None and not 0 <= hour <= 23:
        raise ConfigError(f"a sync at hour {hour} is not possible; choose 0 to 23")
    given = {name: value for name, value in (("every", every), ("weekday", weekday), ("hour", hour)) if value is not None}
    with transaction():
        data = load()
        data["schedule"] = {**schedule(), **given}
        save(data)

"""A PR the engine waits on, watched: while an upkeep repo or a fork waits on its PR's checks or its owner, a transient
user unit runs `gh event listen` on that PR and wakes the repo's step at once when its checks, state or head change,
instead of at the next hourly run. Events from before it attached are not replayed, so attaching wakes the step too.
It holds no lock while it listens. Where it can't listen (no user session, a gh without events, the preview not on
for the account, another host) it says so once and the hourly run reads the PR as before; it is never retried for
that PR. One that timed out, whose subscription expired or that found the account's subscriptions all in use is
started again by the next hourly run. A wait that ends leaves its subscription to expire: GitHub hands the same one to
every client of that PR and those events, so deleting it could cut off another tool."""

from __future__ import annotations

import contextlib
import os
import queue
import shlex
import shutil
import subprocess
import sys
import threading
import time
from typing import Callable, List, Optional, Tuple

from engine import agents, config, github

PREFIX = f"{config.NAME}-watch-"
OWN = "OMAINTAIN_WATCH"  # the unit a watcher runs in, so that the step it wakes doesn't stop it under itself
EVENTS = (
    "com.github.pull_request.check_suite.status.changed.v1",
    "com.github.pull_request.state.changed.v1",
    "com.github.pull_request.head.changed.v1",
)
TIMEOUT = "23h"  # gh exits 8 then; a subscription lasts 24 hours
LIMIT = 24 * 3600
TIMED_OUT = 8
POLL = 300  # seconds between a poller's reads of a PR whose checks the engine waits on to merge it
FULL = "subscription limit exceeded"  # the account's subscriptions are all in use
ATTACHED = ("Listening for events", "read the current state now")
leaving = False  # set when the step a watcher woke ended its wait
own = ""  # the watcher's unit, in its process; out of the environment of the agents its steps start


def name(kind: str, slug: str, number: int) -> str:
    """The unit of the watcher of a fork's or an upkeep repo's PR; an owner holds no dot."""
    return f"{PREFIX}{kind}-{slug.replace('/', '.', 1)}-{number}.service"


def poller(kind: str, slug: str, number: int) -> str:
    """The unit that reads the PR every POLL seconds while the engine waits on its checks to merge it, events or none."""
    return name(kind, slug, number).removesuffix(".service") + ".poll.service"


def parse(unit: str) -> Optional[Tuple[str, str, int]]:
    """(kind, slug, number) of a watcher's or poller's unit or mark."""
    for tail in (".log", ".failed", ".service", ".poll"):  # the last ones only: a repo's name may hold ".service"
        unit = unit[: -len(tail)] if unit.endswith(tail) else unit
    rest = unit[len(PREFIX) :] if unit.startswith(PREFIX) else ""
    kind, _, rest = rest.partition("-")
    stem, _, number = rest.rpartition("-")
    if kind not in ("fork", "upkeep") or "." not in stem or not number.isdigit():
        return None
    return kind, stem.replace(".", "/", 1), int(number)


def folder() -> str:
    return os.path.join(config.state_dir(), "watch")


def marked(unit: str) -> str:
    """A watcher that couldn't listen: its PR isn't watched again."""
    return os.path.join(folder(), f"{unit}.failed")


def mark(unit: str, why: str) -> None:
    with contextlib.suppress(OSError):
        os.makedirs(folder(), mode=0o700, exist_ok=True)
        agents.write_private(marked(unit), why + "\n")


def systemctl(*args: str) -> Tuple[int, str]:
    """systemctl on the user's units; tests replace it."""
    return github.run("systemctl", "--user", *args)


def units() -> List[str]:
    code, out = systemctl("list-units", "--all", "--plain", "--no-legend", "--type=service", f"{PREFIX}*")
    found = [line.split() for line in out.splitlines()] if code == 0 else []
    return [words[0] for words in found if len(words) >= 3 and words[2] in ("active", "activating", "reloading")]


def stop(unit: str) -> None:
    """A watcher stopped. Its subscription is left to expire in 24 hours: GitHub hands the same one to every client of
    that PR and those events, so deleting it could cut off another tool's."""
    global leaving
    if unit == own:
        leaving = True  # the step this watcher woke: it ends itself once that step is done
    else:
        systemctl("stop", unit)


def usable() -> str:
    """Why `gh event listen` can't be had here, else ""."""
    host = os.environ.get("GH_HOST") or "github.com"
    if host != "github.com":
        return f"GitHub events are only on github.com, not {host}"
    if github.run("gh", "event", "listen", "--help")[0]:
        return "this gh has no `gh event listen` (gh 2.106 or newer)"
    return ""


def keep(kind: str, slug: str, number: Optional[int], say: Callable[[str], object], poll: bool = False) -> None:
    """The repo's watcher on its PR `number`, at most one, started if none runs, and with `poll` (its checks run and the
    engine merges it once they pass) its poller; its other watchers stopped and their files gone. None: no PR waits."""
    wanted = name(kind, slug, number) if number else ""
    polled = poller(kind, slug, number) if number and poll else ""
    live = units()  # none without a user session
    for unit in live:
        if unit not in (wanted, polled) and (parse(unit) or ("",))[:2] == (kind, slug):
            stop(unit)
    with contextlib.suppress(OSError):
        for left in os.listdir(folder()):
            if (parse(left) or ("",))[:2] == (kind, slug) and not (wanted and parse(left) == (kind, slug, number)):  # logs, marks
                os.remove(os.path.join(folder(), left))
    if not wanted or not (shutil.which("systemd-run") and agents.user_session()):
        return  # the hourly run reads the PR
    if polled and polled not in live:
        begin(polled, kind, slug, number, say, "--poll")
    if wanted in live or os.path.exists(marked(wanted)):
        return
    why = usable()
    if why:
        mark(wanted, why)
        say(f"{slug}: PR #{number} is read at each hourly run: {why}")
        return
    begin(wanted, kind, slug, number, say)


def begin(unit: str, kind: str, slug: str, number: int, say: Callable[[str], object], *flags: str) -> None:
    """The watcher, or with `--poll` the poller, `unit` of the PR started."""
    cmd = shlex.join([sys.executable, agents.ENTRY, "--here", "watch", *flags, kind, slug, str(number)])
    try:
        os.makedirs(folder(), mode=0o700, exist_ok=True)
        agents.start(cmd, folder(), os.path.join(folder(), f"{unit}.log"), {**os.environ, OWN: unit}, unit=unit, contained=True, limit=LIMIT)
    except (agents.Error, OSError) as error:
        say(f"{slug}: PR #{number} is read at each hourly run: its watcher didn't start: {error}")


def poll(kind: str, slug: str, number: int, wake: Callable[[], object], say: Callable[[str], object]) -> str:
    """Wake the step every POLL seconds until it ends the wait ("left"); LIMIT ends the unit."""
    global own
    own = os.environ.pop(OWN, "")
    while True:
        time.sleep(POLL)
        try:
            wake()
        except Exception as error:  # noqa: BLE001 -- a step that failed leaves the next read to try again
            say(f"WARN {slug}: PR #{number}: {type(error).__name__}: {error}")
        if leaving:
            return "left"


def sweep() -> None:
    """The watchers of repos switched off since, stopped, and their marks gone."""
    try:
        on = {"fork": set(config.enabled_slugs()), "upkeep": set(config.upkeep_slugs())}
    except config.ConfigError:
        return

    def gone(unit: str) -> bool:
        parsed = parse(unit)
        return bool(parsed) and parsed[1] not in on[parsed[0]]

    for unit in units():  # none without a user session
        if gone(unit):
            stop(unit)
    with contextlib.suppress(OSError):
        for left in os.listdir(folder()):
            if gone(left):
                os.remove(os.path.join(folder(), left))


def listen(kind: str, slug: str, number: int, wake: Callable[[], object], say: Callable[[str], object]) -> str:
    """Wake the step once attached and after each batch of events, until the step ends the wait ("left"), gh times out
    ("timeout"), the account's subscriptions are all in use ("full"), it couldn't attach ("failed": marked, so that it
    isn't started again) or it stopped after ("ended")."""
    global own
    own = os.environ.pop(OWN, "")
    unit, resource = name(kind, slug, number), f"https://github.com/{slug}/pull/{number}"
    argv = ["gh", "event", "listen", "--resource", resource, "--event", ",".join(EVENTS), "--follow", "--timeout", TIMEOUT]
    try:
        child = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    except OSError as error:
        mark(unit, str(error))
        say(f"{slug}: PR #{number} is read at each hourly run: {error}")
        return "failed"
    news: "queue.Queue[Tuple[str, Optional[str]]]" = queue.Queue()

    def read(stream, what: str) -> None:
        for line in stream:
            news.put((what, line.strip()))
        news.put((what, None))

    readers = [threading.Thread(target=read, args=pair, daemon=True) for pair in ((child.stdout, "event"), (child.stderr, "status"))]
    for reader in readers:
        reader.start()
    attached, joined, open_, last = False, False, 2, ""  # joined: the status lines of one attach read, one wake
    try:
        while open_:
            batch = [news.get()]
            while not news.empty():  # what came in during the last step: one step reads it all
                batch.append(news.get())
            woken = False
            for what, line in batch:
                if line is None:
                    open_ -= 1
                elif what == "event":
                    woken, joined = True, False
                elif any(text in line for text in ATTACHED):  # each time: what came while gh reconnected isn't replayed
                    woken = woken or ATTACHED[0] in line or not joined
                    attached, joined = True, ATTACHED[0] in line  # its second line is the same attach
                elif line:
                    last, joined = line, False
            if woken:
                try:
                    wake()
                except Exception as error:  # noqa: BLE001 -- a step that failed leaves the next event to try again
                    say(f"WARN {slug}: PR #{number}: {type(error).__name__}: {error}")
                if leaving:
                    return "left"
        code = child.wait()
    finally:
        if child.poll() is None:  # the step ended the wait
            child.kill()
            child.wait()
        for reader, stream in zip(readers, (child.stdout, child.stderr)):
            reader.join(5)
            if not reader.is_alive():  # else a process gh left holds the pipe: closing it would wait on the reader
                stream.close()
    if code == TIMED_OUT:
        say(f"{slug}: PR #{number}: no event in {TIMEOUT}; the next hourly run listens again")
        return "timeout"
    why = github.redact(last or f"gh exited with {code}")
    if not attached and FULL in why.lower():  # older subscriptions expire: not marked, so that the next run tries again
        say(f"{slug}: PR #{number}: can't listen for its events yet ({why}); the next hourly run listens again")
        return "full"
    if not attached:
        mark(unit, why)
        say(f"{slug}: PR #{number} is read at each hourly run: can't listen for its events: {why}")
        return "failed"
    say(f"{slug}: PR #{number}: stopped listening ({why}); the next hourly run listens again")
    return "ended"

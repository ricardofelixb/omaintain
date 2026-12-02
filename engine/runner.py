"""The machine that runs the maintenance: this one, or another the user reaches over ssh, which the panel's commands
are forwarded to.

Choosing another machine checks it, copies the engine there as a tar stream, hands it this machine's config when it
has none, installs the schedule there and stops this machine's timer, so that one machine runs. Only ssh with
BatchMode is used, with the user's own keys and ssh config; no credential is copied, the runner uses its own gh login.
Every remote command goes through `run`, so that tests check the commands and their quoting without a network."""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import re
import secrets
import shlex
import socket
import subprocess
import sys
import tarfile
import tempfile
from typing import Any, Callable, Iterator, List, Optional, Tuple

from engine import agents, config, github, schedule, tailnet

# The keepalive ends a connection that went silent, so a save under way can't hold back a switch for long.
SSH = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", "-o", "ServerAliveInterval=5"]
UNREACHABLE = 255  # what ssh exits with when it can't connect
TIMED_OUT = 124
STALE = 97  # what a forwarded call exits with when the runner's engine is not this one's version
MIN_PYTHON = (3, 9)
ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
FOLDER = f'"$HOME/.local/share/{config.NAME}"'  # the installed copy there, wherever that machine's home is
ENTRY = f'"$HOME/.local/share/{config.NAME}/{config.NAME}"'
TARGET = re.compile(r"^[A-Za-z0-9_.@:/\[\]%+][A-Za-z0-9_.@:/\[\]%+-]*$")  # a host, user@host or ssh:// address

CHECK = r"""printf 'python=%s\n' "$(python3 -c 'import sys; print("%d.%d" % sys.version_info[:2])' 2>/dev/null)"
command -v git >/dev/null 2>&1 && echo git=yes
command -v gh >/dev/null 2>&1 && echo gh=yes && gh auth status --hostname github.com >/dev/null 2>&1 && echo auth=yes
systemctl --user show-environment >/dev/null 2>&1 && echo systemd=yes
exit 0"""
# Unpacked beside the installed copy, in a folder of this push's own (another panel may be pushing too), then that
# copy's own `schedule install` puts itself in place, as at home.
COPY = (
    f'd="$HOME/.local/share"; mkdir -p "$d" && i="$(mktemp -d "$d/{config.NAME}.incoming.XXXXXX")" && tar -xf - -C "$i" && '
    f'"$i/{config.NAME}" schedule install; s=$?; [ -z "$i" ] || rm -rf "$i"; exit $s'
)
COPIED = "installed this engine"  # what `schedule install` says when it put its copy in place
LINGER = "loginctl enable-linger --no-ask-password >/dev/null 2>&1 || { id -un; exit 1; }"


class Error(Exception):
    """The runner can't be reached or set up; the message says why."""


class Unreachable(Error):
    """ssh can't connect to the runner."""


def run(argv: List[str], data: Optional[bytes] = None, stream: bool = False, timeout: Optional[float] = None) -> Tuple[int, str]:
    """ssh, the one way to the runner; tests replace it. With `stream` its stdout is this process's and what it
    returns is its stderr; otherwise both come back together. Past `timeout` seconds ssh is killed: exit 124."""
    try:
        done = subprocess.run(
            argv,
            input=data if data is not None else None,
            stdin=None if data is not None else subprocess.DEVNULL,
            stdout=None if stream else subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return TIMED_OUT, f"timed out after {round((timeout or 0) / 60)} minutes"
    except OSError as error:
        return 127, str(error)
    out = b"" if stream else done.stdout
    return done.returncode, (out + done.stderr).decode("utf-8", "replace")


def ssh(target: str, script: str, data: Optional[bytes] = None, stream: bool = False,
        timeout: Optional[float] = None) -> Tuple[int, str]:
    """A POSIX shell script run there: given to `sh -c`, so that the user's login shell there, whatever it is, only
    unquotes it."""
    argv = [*SSH, "--", target, f"sh -c {shlex.quote(script)}"]
    return run(argv, data, stream, timeout) if timeout else run(argv, data, stream)


def valid(target: str) -> bool:
    return bool(TARGET.match(target)) and target != tailnet.LOCAL


def names_here(target: str) -> bool:
    """Whether an ssh target names this machine by its hostname or its tailnet name, with or without a user."""
    host = target.rsplit("@", 1)[-1].lower()
    names = {"localhost", "127.0.0.1", "::1", socket.gethostname().lower(), socket.gethostname().split(".")[0].lower()}
    found = tailnet.self_name(tailnet.tailscale_status()) if host not in names else None
    return host in names or host.split(".")[0] == found


def version() -> str:
    return schedule.version_of(ROOT) or ""


def panel_path() -> str:
    return os.path.join(config.config_dir(), "panel.json")


def edit_dir() -> str:
    """Where a remote runner's instructions are copied for editing, a folder of its own for each time."""
    return os.path.join(config.state_dir(), "edit")


def panel() -> dict:
    try:
        with open(panel_path()) as f:
            held = json.load(f)
    except (OSError, ValueError):
        return {}
    return held if isinstance(held, dict) else {}


def choice() -> Tuple[str, str]:
    """The machine the panel's commands go to (`local`, or an ssh target) and which choice of a runner this is, read
    together: a new mark each time a machine is chosen, the same machine again too. What was read under one is not
    written under another."""
    held = panel()
    chosen, mark = held.get("runner"), held.get("selection")
    target = chosen if isinstance(chosen, str) and valid(chosen) else tailnet.LOCAL
    return target, mark if isinstance(mark, str) else ""


def current() -> str:
    return choice()[0]


def selection() -> str:
    return choice()[1]


# For each of agents.WHICH: its key in panel.json, its `instructions` flag, and its key in what hand_over sends.
EDITING_KEYS = {False: "editing", True: "editingReview", agents.UPKEEP: "editingUpkeep", agents.UPKEEP_REVIEW: "editingUpkeepReview"}
FLAGS = {False: "", True: "--review", agents.UPKEEP: "--upkeep", agents.UPKEEP_REVIEW: "--upkeep-review"}
HANDED = {False: "instructions", True: "review", agents.UPKEEP: "upkeep", agents.UPKEEP_REVIEW: "upkeepReview"}
TOOK = {False: "instructions", True: "review instructions", agents.UPKEEP: "upkeep instructions",
        agents.UPKEEP_REVIEW: "upkeep review instructions"}


def editing_key(review: agents.Which = False) -> str:
    return EDITING_KEYS[review]


def instructions_flags(review: agents.Which = False) -> List[str]:
    """The `instructions` flags that name whose instructions these are."""
    return [FLAGS[review]] if FLAGS[review] else []


def instructions_of(args: List[str]) -> agents.Which:
    """Whose instructions an `instructions` command line is about."""
    return next((which for which in agents.WHICH if FLAGS[which] in args), False)


def editing(review: agents.Which = False) -> str:
    """The copy of the runner's instructions (with `review` the reviewer's) that is open for editing; '' when none
    is, as after choosing a runner."""
    path = panel().get(editing_key(review))
    inside = isinstance(path, str) and os.path.dirname(os.path.dirname(path)) == edit_dir()
    return path if inside and os.path.isfile(path) else ""


@contextlib.contextmanager
def session() -> Iterator[None]:
    """Held by every process while it changes the runner or the copy open for editing, or reads them to act on: a
    switch can't land between an edit's or a save's look at the runner and what it does next."""
    try:
        lock = config.locked("panel.lock")
        lock.__enter__()
    except config.LockError as error:
        raise Error(str(error)) from None
    try:
        yield
    finally:
        lock.__exit__(None, None, None)


def save(target: str, opened: str = "", review: agents.Which = False, closed: bool = False) -> None:
    """The runner and the copy of its instructions open for editing. Without a copy this is a new choice of a runner:
    one opened before belongs to none, and what an editor still saves to it stays in it and goes nowhere. `review`
    says whose copy is `opened`, or with `closed` whose copy closes; the others' copies stay open. Closing marks a new
    choice too, so an edit that fetched the old text before can't open it after."""
    with session():
        held = {"runner": target, "selection": selection() if opened else secrets.token_hex(8)}
        for which in agents.WHICH if opened or closed else ():
            other = editing(which) if which != review else opened
            if other:
                held[editing_key(which)] = other
        os.makedirs(config.config_dir(), exist_ok=True)
        fd, temp = tempfile.mkstemp(prefix=".panel-", dir=config.config_dir())
        with os.fdopen(fd, "w") as f:
            json.dump(held, f)
            f.write("\n")
        os.replace(temp, panel_path())


def sent_mark(path: str) -> str:
    """Beside a copy open for editing: the digest of the text of it that its runner has."""
    return os.path.join(os.path.dirname(path), "sent")


def mark_sent(path: str, text: bytes) -> None:
    agents.write_private(sent_mark(path), hashlib.sha256(text).hexdigest())


def sent(path: str) -> bool:
    """Whether its runner has what this copy says now."""
    try:
        with open(path, "rb") as f:
            text = f.read()
        with open(sent_mark(path)) as f:
            return f.read() == hashlib.sha256(text).hexdigest()
    except OSError:
        return False


def choose(target: str) -> str:
    """A new choice of a runner, saved. The copy open for editing is closed and left where it is for good, as nothing
    says when its editor is done with it: its path is returned when it says what its runner does not have, as when
    the runner was unreachable or the choice came before the panel sent it, '' otherwise."""
    with session():
        paths = [path for path in map(editing, agents.WHICH) if path and not sent(path)]
        save(target)
        return " and ".join(paths)


def unsent(old: str, kept: str) -> str:
    return f"; {old} did not get your edit of its instructions, kept in {kept}" if kept else ""


def check(target: str, runs: bool = True) -> str:
    """What the target lacks to be a runner, or with `runs` False to have its copies kept updated (python3 and git),
    in one line naming the target; '' when it has it all."""
    code, out = ssh(target, CHECK)
    if code == UNREACHABLE:
        return f"{target} is unreachable over ssh"
    facts = dict(line.split("=", 1) for line in out.splitlines() if re.match(r"^(python|git|gh|auth|systemd)=", line))
    problems = []
    found = tuple(int(part) for part in facts.get("python", "").split(".") if part.isdigit())
    if len(found) != 2:
        problems.append("python3 is missing")
    elif found < MIN_PYTHON:
        problems.append(f"python3 is {found[0]}.{found[1]}, {MIN_PYTHON[0]}.{MIN_PYTHON[1]} or later is needed")
    if "git" not in facts:
        problems.append("git is missing")
    if runs and "gh" not in facts:
        problems.append("gh is missing")
    elif runs and "auth" not in facts:
        problems.append("gh is not logged in, run gh auth login there")
    if runs and "systemd" not in facts:
        problems.append("there is no systemd user session (systemctl --user)")
    return f"{target}: {'; '.join(problems)}" if problems else ""


def engine_tar() -> bytes:
    """The engine's files, and nothing else, as a tar stream."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as tar:
        for name in (*schedule.COPIED, *schedule.COPIED_FOLDERS):
            if os.path.exists(os.path.join(ROOT, name)):
                tar.add(os.path.join(ROOT, name), arcname=name,
                        filter=lambda info: None if "__pycache__" in info.name.split("/") else info)
    return buffer.getvalue()


def remote(target: str, script: str, doing: str, data: Optional[bytes] = None) -> str:
    """A step there that has to succeed: its output, or an Error saying what failed."""
    code, out = ssh(target, script, data)
    if code == UNREACHABLE:
        raise Unreachable(f"{target} is unreachable over ssh")
    if code:
        raise Error(f"{target}: can't {doing}: {github.redact(github.last(out.strip()))}")
    return out.strip()


def copy_engine(target: str) -> bool:
    """True when the target took the copy, False when it had this version already."""
    return COPIED in remote(target, COPY, "install the engine", engine_tar()).splitlines()


def hand_over(target: str) -> str:
    """This machine's config and its instructions override to a target that has no config; what it took."""
    try:
        with open(config.path()) as f:
            held: Any = json.load(f)
    except FileNotFoundError:
        held = None
    except (OSError, ValueError) as error:
        raise Error(f"{config.path()} can't be read ({error})") from None
    payload = json.dumps({"config": held, **{HANDED[which]: agents.own_instructions(which) or None for which in agents.WHICH}}).encode()
    answer = remote(target, f"{ENTRY} runner receive", "receive the config", payload).splitlines()
    return answer[-1] if answer else ""


def receive(raw: bytes) -> str:
    """`runner receive`, on the runner: the config and instructions sent, kept only when this machine has no config.
    Says what it took: `config`, `instructions`, both, `nothing`, or `kept` when it has a config of its own."""
    try:
        payload = json.loads(raw)
        held, texts = payload.get("config"), {which: payload.get(HANDED[which]) for which in agents.WHICH}
    except (ValueError, AttributeError):
        raise Error("the config sent is not JSON") from None
    with config.transaction():
        if os.path.exists(config.path()):
            return "kept"
        if held is not None and (not isinstance(held, dict) or held.get("version") != config.VERSION
                                 or not isinstance(held.get("forks"), dict)):
            raise Error(f"the config sent is not a version {config.VERSION} config")
        took = []
        if held is not None:
            config.save(held)
            took.append("config")
        for which, text in texts.items():  # even with no config sent: the user's instructions come before any fork
            if isinstance(text, str) and text.strip() and not agents.own_instructions(which):
                agents.put_instructions(text, which)
                took.append(TOOK[which])
    return " and ".join(took) or "nothing"


def stop_here() -> None:
    """Stop and disable this machine's timer, keeping its units and config, as another machine runs."""
    with schedule.timer_lock():
        if schedule.installed():
            schedule.call("disable", "--now", schedule.TIMER)


def stop_there(target: str) -> bool:
    """Stop the old runner's timer; False when it can't be reached or stopped."""
    try:
        remote(target, f"{ENTRY} schedule stop", "stop its timer")
    except Error:
        return False
    return True


def still_running(old: str) -> str:
    return f"{old} is unreachable and still has its timer (harmless, GitHub is the lock)"


def use(target: str, say: Callable[[str], None]) -> int:
    """`runner use`: make the target the machine that runs the maintenance, saying each step it did."""
    old = current()
    if target == tailnet.LOCAL:
        try:
            schedule.keep(schedule.wanted())
            kept = unsent(old, choose(tailnet.LOCAL))
        except (Error, schedule.Error, config.ConfigError, OSError) as error:
            print(github.redact(str(error)), file=sys.stderr)
            return 1
        if old == tailnet.LOCAL:
            say("this machine runs the maintenance")
        elif stop_there(old):
            say(f"this machine runs the maintenance; {old}'s timer is stopped{kept}")
        else:
            say(f"this machine runs the maintenance; {still_running(old)}{kept}")
        return 0
    if not valid(target):
        print(f"{target!r} is not an ssh host", file=sys.stderr)
        return 2
    problem = check(target)
    if problem:
        print(github.redact(problem), file=sys.stderr)
        return 1
    try:
        copied = copy_engine(target)
        say(f"copied engine {version()} to {target}" if copied else f"{target} already has engine {version()}")
        took = hand_over(target)
        if took == "kept":
            say(f"{target} keeps its own config")
        elif took != "nothing":
            say(f"sent this machine's {took} to {target}")
        say(f"{target}: {remote(target, f'{ENTRY} schedule install', 'install the schedule')}")
        code, user = ssh(target, LINGER)
        if code == UNREACHABLE:
            raise Unreachable(f"{target} is unreachable over ssh")
        stop_here()
        say("stopped this machine's timer")
        left = ""
        if old not in (tailnet.LOCAL, target):
            if stop_there(old):
                say(f"stopped {old}'s timer")
            else:
                left = f"; {still_running(old)}"
        left += unsent(old, choose(target))
    except (Error, schedule.Error, config.ConfigError, OSError) as error:
        print(github.redact(str(error)), file=sys.stderr)
        return 1
    named = github.last(user.strip())
    user = named if re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", named) else "<user>"
    refused = f"; run sudo loginctl enable-linger {user} there so its timer runs while you are logged out"
    say(f"{target} runs the maintenance{refused if code and user else ''}{left}")
    return 0


def call(target: str, args: List[str], data: Optional[bytes] = None, stream: bool = False,
         detach: bool = False) -> Tuple[int, str]:
    """The runner's engine with these arguments, each shell-quoted. An engine there of another version than this one
    is replaced first, so that a plugin update reaches the runner; `detach` runs it as a transient user unit, which
    outlives the ssh connection, and waits for it to end, so that the panel refreshes when the run is done. A unit's
    two streams go to the journal, so they are sent to files that are printed when it ends."""
    engine = f'"$d/{config.NAME}" --here {" ".join(shlex.quote(arg) for arg in args)}'
    if detach:
        engine = (
            'o=$(mktemp -d) || exit 1; systemd-run --user --collect --quiet --wait -p "StandardOutput=file:$o/out" '
            f'-p "StandardError=file:$o/err" -- {engine}; s=$?; cat "$o/out" 2>/dev/null; '
            'cat "$o/err" >&2 2>/dev/null; rm -rf "$o"; exit $s'
        )
    else:
        engine = f"exec {engine}"
    script = f'd={FOLDER}; [ "$(cat "$d/VERSION" 2>/dev/null)" = {shlex.quote(version())} ] || exit {STALE}; {engine}'
    code, out = ssh(target, script, data, stream)
    if code == STALE:
        copy_engine(target)
        code, out = ssh(target, script, data, stream)
        if code == STALE:
            raise Error(f"{target}: the engine there can't be brought to version {version()}")
    if code == UNREACHABLE:
        raise Unreachable(f"the runner {target} is unreachable")
    return code, out


def forward(target: str, args: List[str], data: Optional[bytes] = None, detach: bool = False) -> int:
    """A panel command run on the runner, its output and exit code passed through; 2 when it is unreachable."""
    try:
        code, err = call(target, args, data, stream=True, detach=detach)
    except Error as error:
        print(github.redact(str(error)), file=sys.stderr)
        return 2 if isinstance(error, Unreachable) else 1
    sys.stdout.flush()
    sys.stderr.write(err)
    return code


def pull_instructions(target: str, review: agents.Which = False) -> str:
    """`instructions edit` with a remote runner: the runner's instructions (its own or the shipped ones) copied to a
    file kept for this choice of that runner, which the panel opens and the service sends back on each change; returns
    its path. A copy already open is returned as it is and never written again, since an editor may be saving to it.
    This machine's own instructions are not touched. With `review` these are the reviewer's instructions."""
    with session():
        path, chosen = editing(review) if current() == target else "", selection()
    if path:
        return path
    code, out = call(target, ["instructions", "show", *instructions_flags(review)])
    if code:
        raise Error(github.redact(github.last(out.strip())) or f"{target} did not show its instructions")
    with session():  # the fetch took a while: a machine may have been chosen, this one again too
        if choice() != (target, chosen):
            raise Error(f"a machine was chosen while {target} showed its instructions: choose Edit instructions again")
        path = editing(review)
        if not path:  # else another edit opened one meanwhile
            os.makedirs(edit_dir(), mode=0o700, exist_ok=True)
            path = os.path.join(tempfile.mkdtemp(dir=edit_dir()), agents.instructions_name(review))
            text = out.split("\n\n", 1)[1] if "\n\n" in out else ""
            agents.write_private(path, text)
            mark_sent(path, text.encode())
            save(target, path, review)
    return path


def send_edited(target: str, args: List[str]) -> int:
    """`instructions put --edited`: what the copy of this runner's instructions open for editing says now, sent to
    it. Refused when this runner has none open, as when another was chosen since the caller read which one runs. The
    lock is kept until the runner has the text, so no switch and no later save can pass a save under way."""
    with session():
        path = editing(instructions_of(args)) if current() == target else ""
        if not path:
            raise Error(f"no instructions are open for {target}: choose Edit instructions again")
        with open(path, "rb") as f:
            text = f.read()
        code = forward(target, args, text)
        if not code:
            mark_sent(path, text)
        return code


def reset_instructions(chosen: Tuple[str, str], args: List[str]) -> int:
    """`instructions reset` with a remote runner, for the choice of it the caller read: the copy of these
    instructions open for editing is closed with it, so that Edit shows the shipped instructions next and an edit or a
    save under way can't bring the old text back; the other roles' copies stay open. Refused when a machine was chosen
    since, this one again too, as what is open now came after."""
    target = chosen[0]
    with session():
        if choice() != chosen:
            raise Error(f"a machine was chosen before {target}'s instructions were reset: reset them again")
        code = forward(target, args)
        if not code:
            save(target, review=instructions_of(args), closed=True)
        return code

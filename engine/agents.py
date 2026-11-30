"""The agent that resolves a claimed upstream conflict, on an AI harness installed on the runner.

A preset is the command of one harness, run unattended with its permissions bypassed, which reads a prompt file. The
agent works in a checkout of the fork the engine makes for it, not in one of the user's, with the gh credentials set in
that checkout's config, so its `git push` and `gh` need nothing else. It is started through the user's login shell, so
that a harness installed through mise, npm or the like is found as in a terminal, and detached from the run: under
systemd in a unit of its own, which the service's end doesn't stop. The prompt is the facts of the conflict followed by
the shipped instructions, prompts/fork-conflicts.md.

The flags are those of each harness's version on 2026-11-29; a harness that renames them breaks its preset until the
table is updated."""

from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
from typing import Any, Callable, Dict, List, NamedTuple, Optional, Sequence

from engine import config, github


class Error(Exception):
    """The agent can't be made ready or started; the message says why."""


class Preset(NamedTuple):
    id: str
    name: str
    binary: str  # what the login shell finds it as
    command: str  # {prompt} is the prompt file, shell-quoted


PRESETS = (  # the order they are tried in: the first installed one is the agent
    Preset("claude", "Claude Code", "claude", "claude -p --dangerously-skip-permissions < {prompt}"),
    Preset("codex", "Codex", "codex", "codex exec --dangerously-bypass-approvals-and-sandbox - < {prompt}"),
    Preset("pi", "pi", "pi", 'pi -p "$(cat {prompt})"'),
    Preset("agy", "Antigravity", "agy", 'agy -p --dangerously-skip-permissions "$(cat {prompt})"'),
    Preset("gemini", "Gemini", "gemini", 'gemini --yolo -p "$(cat {prompt})"'),
)
SETENV = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
FOUND = 30  # seconds the login shell has to say which harnesses it finds


class Facts(NamedTuple):
    slug: str
    base: str  # the fork's default branch
    theirs: str  # upstream's default branch
    sha: str  # upstream's tip
    files: Sequence[str]
    branch: str
    pr: Optional[int]
    checkout: str
    lacks_base: bool = False  # the branch lacks the fork's default branch's newest commits


def login_shell() -> str:
    return os.environ.get("SHELL") or "/bin/sh"


def installed() -> List[Dict[str, str]]:
    """The presets whose harness the login shell finds, in the table's order, with where it finds it."""
    script = "; ".join(f"printf '{p.id} %s\\n' \"$(command -v {p.binary})\"" for p in PRESETS)
    try:
        done = subprocess.run(
            [login_shell(), "-lc", script], capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=FOUND, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return []
    paths = dict(line.partition(" ")[::2] for line in done.stdout.splitlines())
    return [{"id": p.id, "name": p.name, "path": paths[p.id]} for p in PRESETS if paths.get(p.id, "").startswith("/")]


def first() -> Optional[Preset]:
    """The agent: the first installed preset, None when there is none."""
    found = {a["id"] for a in installed()}
    return next((p for p in PRESETS if p.id in found), None)


def command(preset: Preset, prompt_path: str) -> str:
    return preset.command.format(prompt=shlex.quote(prompt_path))


def instructions() -> str:
    """The shipped instructions, which the installed copy carries next to engine/."""
    with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "prompts", "fork-conflicts.md")) as f:
        return f.read()


def prompt(facts: Facts, text: str) -> str:
    """What the agent is told: the facts of this conflict, then the instructions."""
    pr = f"its draft PR is #{facts.pr}" if facts.pr else "its draft PR is the one open from it"
    shown = ", ".join(facts.files)
    lines = [
        "# The conflict",
        "",
        f"- Fork: {facts.slug}, default branch `{facts.base}`.",
        f"- Upstream: `upstream/{facts.theirs}`, at {facts.sha}.",
        f"- Conflicting files: {shown}.",
        f"- Branch: `{facts.branch}`, at a claim commit with the fork's own files; {pr}.",
        f"- Checkout: {facts.checkout} (remotes `origin`, the fork, and `upstream`).",
    ]
    if facts.lacks_base:
        lines.append(f"- The branch lacks the newest commits of the fork's `{facts.base}`: also merge `origin/{facts.base}` into it, before upstream.")
    return "\n".join(lines) + "\n\n" + text


def agents_dir() -> str:
    return os.path.join(config.state_dir(), "agents")


def named(slug: str, suffix: str = "") -> str:
    """The path of a file or folder of the agent of a fork, <owner>-<name> in the agents folder."""
    return os.path.join(agents_dir(), slug.replace("/", "-") + suffix)


def checkout_path(slug: str) -> str:
    return named(slug)


def checkout(slug: str, parent: str, theirs: str, branch: str, claim: str, env: Optional[Dict[str, str]] = None) -> str:
    """The agent's own clone of the fork, made anew: `branch` at the claim, the parent as `upstream` with its default
    branch fetched, and the gh credential helper in its config. Returns where it is."""
    path = checkout_path(slug)

    def git(*args: str, auth: bool = False) -> str:
        code, out = github.run("git", *(github.GIT_AUTH if auth else ()), "-C", path if args[0] != "clone" else ".", *args, env=env)
        if code:
            raise Error(f"git {args[0]} failed (exit {code}): {github.last(out)}")
        return out

    try:
        shutil.rmtree(path, ignore_errors=True)
        os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    except OSError as error:
        raise Error(f"can't make {path}: {error}") from None
    git("clone", "-q", "--no-tags", github.remote_url(slug), path, auth=True)
    git("checkout", "-q", "-B", branch, claim)
    git("branch", "-q", f"--set-upstream-to=origin/{branch}")
    git("remote", "add", "upstream", github.remote_url(parent))
    for helper in ("", "!gh auth git-credential"):  # the empty one resets the user's own helpers
        git("config", "--local", "--add", "credential.helper", helper)
    git("fetch", "-q", "--no-tags", "upstream", f"+refs/heads/{theirs}:refs/remotes/upstream/{theirs}", auth=True)
    return path


def private(path: str, mode: int = 0o600) -> None:
    """The file there, empty, for the user alone."""
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode))
    os.chmod(path, mode)


def start(
    cmd: str, where: str, log: str, env: Dict[str, str], spawn: Callable[..., Any] = subprocess.Popen
) -> None:
    """Run the command in the login shell in `where`, detached, its output in the log (for the user alone). Under
    systemd as a unit of its own; otherwise in a session of its own."""
    argv = [login_shell(), "-lc", cmd]
    try:
        private(log)
        if os.environ.get("INVOCATION_ID") and shutil.which("systemd-run"):
            # a bare --setenv=NAME takes its value from the environment of systemd-run, which is `env`: no secret is
            # on a command line; the user manager's own CI, which `env -u` removes, never reaches the agent
            sets = [f"--setenv={k}" for k in env if SETENV.match(k) and k != "CI"]
            argv = [
                "systemd-run", "--user", "--collect", "--quiet", f"--working-directory={where}",
                f"--property=StandardOutput=truncate:{log}", "--property=StandardError=inherit", *sets, "env", "-u", "CI", *argv,
            ]  # fmt: skip
        with open(log, "a") as out:
            spawn(argv, cwd=where, env=env, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, start_new_session=True)
    except (OSError, subprocess.SubprocessError) as error:
        raise Error(f"can't start the agent: {error}") from None

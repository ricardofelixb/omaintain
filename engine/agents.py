"""The agent that resolves a claimed upstream conflict, on an AI harness installed on the runner.

A preset is the command of one harness, run unattended with its permissions bypassed, which reads a prompt file. The
agent works in a checkout of the fork the engine makes for it, not in one of the user's, with the gh credentials set in
that checkout's config, so its `git push` and `gh` need nothing else. It is started through the user's login shell, so
that a harness installed through mise, npm or the like is found as in a terminal, and detached from the run: under
systemd in a unit of its own, which the service's end doesn't stop. The prompt is the facts of the conflict followed by
the instructions: the user's own, fork-conflicts.md beside the config, else the shipped prompts/fork-conflicts.md. With
"Recommended fork conventions" on, the omaintain-forks skill follows them.

The agent is the one the user chose (`set-agent`), a preset or a custom command of their own, else the first installed
preset. Each placeholder in a command is replaced by its value shell-quoted, a list of files by each one quoted: the
values come from repos the user doesn't control.

The flags are those of each harness's version on 2026-11-29; a harness that renames them breaks its preset until the
table is updated."""

from __future__ import annotations

import contextlib
import datetime
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import zoneinfo
from typing import Any, Callable, Dict, List, NamedTuple, Optional, Sequence, Tuple, Union

from engine import config, github, skills


class Error(Exception):
    """The agent can't be made ready or started; the message says why."""


class Preset(NamedTuple):
    id: str
    name: str
    binary: str  # what the login shell finds it as
    # {prompt} is the prompt file, shell-quoted, and {flags} where the model's and effort's flags go; a custom command
    # has the other PLACEHOLDERS instead of {flags}
    command: str
    model_flag: str = ""
    effort_flag: Tuple[str, ...] = ()  # its arguments, {} the level; () when the harness has no effort control
    efforts: Tuple[str, ...] = ()  # the levels, for the default model and one the listing doesn't give levels of
    level_suffix: str = ""  # what joins a level to a model id that carries it (pi's ":", agy's "-"); "" for none
    listing: Tuple[str, ...] = ()  # the command that lists its models, parsed by the parser of its id; () for none
    suggestions: Tuple[str, ...] = ()  # models to type, without a listing
    listing_input: str = ""  # what the listing command reads on its stdin
    model: str = ""  # the user's choice, "" for the harness's default
    effort: str = ""
    interactive: Tuple[str, ...] = ()  # Ask-only flags; never use the unattended command
    prompt_flag: str = ""  # a flag for the initial interactive prompt instead of a positional argument


LEVELS = ("low", "medium", "high", "xhigh", "max")
# Claude Code lists its models in the answer to the `initialize` request of its stream-json protocol: no session, no
# prompt and no tokens, and with the hooks and MCP servers off, so that nothing of the user's starts.
CLAUDE_LISTING = (
    "claude", "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose", "--strict-mcp-config",
    "--settings", '{"disableAllHooks":true}',
)  # fmt: skip
CLAUDE_REQUEST = '{"type":"control_request","request_id":"omaintain-models","request":{"subtype":"initialize"}}\n'
PRESETS = (  # the order they are tried in: the first installed one is the agent
    Preset(
        "claude", "Claude Code", "claude", "claude -p --dangerously-skip-permissions --output-format stream-json --verbose{flags} < {prompt}", "--model",
        ("--effort", "{}"), LEVELS, suggestions=("fable", "opus", "sonnet"),
        listing=CLAUDE_LISTING, listing_input=CLAUDE_REQUEST, interactive=("--permission-mode", "plan"),
    ),
    Preset(
        "codex", "Codex", "codex", "codex exec --dangerously-bypass-approvals-and-sandbox{flags} - < {prompt}", "-m",
        ("-c", 'model_reasoning_effort="{}"'), LEVELS, listing=("codex", "debug", "models"),
        interactive=("--sandbox", "read-only", "--ask-for-approval", "on-request"),
    ),
    Preset(
        "pi", "pi", "pi", 'pi -p{flags} "$(cat {prompt})"', "--model", ("--thinking", "{}"),
        ("off", "minimal") + LEVELS, ":", ("pi", "--list-models"),
        interactive=("--no-extensions", "--no-mcp", "--tools", "read,grep,find,ls"),
    ),
    Preset(
        "agy", "Antigravity", "agy", 'agy -p --dangerously-skip-permissions{flags} "$(cat {prompt})"', "--model",
        ("--effort", "{}"), LEVELS, "-", ("agy", "models"),
        interactive=("--mode", "plan"), prompt_flag="--prompt-interactive",
    ),
    Preset("gemini", "Gemini", "gemini", 'gemini --yolo -p{flags} "$(cat {prompt})"', "-m", listing=("gemini", "models"),
           interactive=("--approval-mode", "default"), prompt_flag="--prompt-interactive"),
)  # fmt: skip
CUSTOM = "custom"  # the id of the user's own command
MODEL_LENGTH = 200
LISTED = 20  # seconds a harness has to list its models
PLACEHOLDERS = ("prompt", "checkout", "fork", "upstream", "branch", "pr", "files", "model", "effort")
REVIEW_PLACEHOLDERS = PLACEHOLDERS + ("verdict", "sha")  # the reviewer's: its verdict file, the merge it reviews
PLACEHOLDER = re.compile(r"(?<!\$)\{([A-Za-z_][A-Za-z0-9_]*)\}")  # ${NAME} is the shell's
SETENV = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
FOUND = 30  # seconds the login shell has to say which harnesses it finds
KEPT = 7 * 24 * 3600  # seconds the last run's log and verdict stay to be read once their loop is over
LEFT = re.compile(  # what follows <owner>-<name> in the names of what a fork's agents and loop leave
    r"\.(review|log|done|run(-\d{8}-\d{6})?\.log|prompt\.md|review\.prompt\.md|verdict\.md|reply\.md|audit\.md|lock|loop\.json|(resolver|reviewer)-\d+\.(log|done))$"
)
DEADLINE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "deadline.py")  # a run's limit, inside its command
RUNLOG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "runlog.py")  # turns a run's output into its log's text
TMP = ".tmp-"  # before <owner>-<name>: a run's temp folder, a name no fork's clone or file has
LOOP = (".lock", ".loop.json")  # the review loop's own: review drops its state, and its sweep the lock
# Told to the resolver when a second agent reviews its merge: the engine readies the PR once the review is clean.
NO_READY = (
    "A second agent reviews your merge after you exit. Leave the PR a draft; do not run `gh pr ready`, whatever the "
    "instructions below say."
)
ENTRY = os.path.join(os.path.dirname(os.path.dirname(os.path.realpath(__file__))), config.NAME)
# A fact of both agents' prompts: the instructions say when to run it, by this name.
MERGE_REPORT = (
    f"- Merge report: `{shlex.quote(ENTRY)} merge-report`, run in the checkout once HEAD holds the merge (`--json` for "
    "JSON): the files that conflicted and how each was resolved, the fork changes the result lost, and the repo's quick "
    "checks, each failure marked new or also upstream's."
)
# The skill is written for an agent that someone answers; the one of a conflict has nobody.
UNATTENDED = (
    "Nobody answers questions here, so where these conventions say to ask, choose what keeps the fork's behavior and "
    "say so in your report."
)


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
    parent: str = ""  # upstream's owner/repo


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


def preset(id_: str) -> Optional[Preset]:
    return next((p for p in PRESETS if p.id == id_), None)


def model_problem(model: str, what: str = "model name") -> str:
    """Why a model name (or a custom command's effort) can't be passed, '' when it can: one line of printable text, at
    most MODEL_LENGTH long."""
    if not model.strip():
        return f"the {what} is empty"
    if len(model) > MODEL_LENGTH:
        return f"the {what} is longer than {MODEL_LENGTH} characters"
    if not model.isprintable():
        return f"the {what} must be one line without control characters"
    return ""


def carries_level(preset_: Preset, model: str) -> bool:
    """Whether the model id names its own level, as pi's provider/id:high and agy's gemini-4-hydrogen-high do."""
    suffix = preset_.level_suffix
    return bool(suffix and model) and any(model.endswith(suffix + level) for level in preset_.efforts)


def efforts_for(preset_: Preset, model: str, listed: Optional[List[Dict[str, Any]]] = None) -> List[str]:
    """The levels the effort may take with this model: those the listing gives for it, else the preset's; none when
    the harness has no effort control or the model carries its level."""
    if not preset_.effort_flag or carries_level(preset_, model):
        return []
    given = next((m.get("efforts") for m in listed or [] if model and m.get("id") == model), None)
    return list(given) if given else list(preset_.efforts)


def label(preset_: Preset) -> str:
    """The agent as a run's log names it: its name, model and effort."""
    return f"{preset_.name} ({preset_.model or 'default model'}, {preset_.effort or 'default effort'})"


QUOTAS = (  # each harness's words for its usage limit, as of 2026-12, with when it resets: at a time, or in a while
    ("Claude", re.compile(r"\blimit\b.*?[·∙•]\s*resets (?:at )?(?P<at>[^\n(|·]+?)\s*(?:\((?P<tz>[^)\n]*)|[|·]|$)|Claude AI usage limit reached", re.I | re.M)),
    ("Codex", re.compile(r"You've hit your usage limit\b(?:.*?try again (?:at (?P<at>[^\n|]+?)|in (?P<in>[^\n|]+?))\.?\s*$)?", re.I | re.M)),
    ("Gemini", re.compile(
        r"(?:exhausted your (?:daily )?(?:quota|capacity)|quota exceeded|RESOURCE_EXHAUSTED)(?:.*?reset (?:after|in) (?P<in>[0-9hms]+))?",
        re.I | re.M,
    )),
)  # fmt: skip


MARK = re.compile(r"^(?:\[(tool result|tool|assistant|result|thinking|user|session|event|engine)\b|=====)")  # runlog.py's
SAID = ("assistant", "result")  # what Claude Code itself says, not its tools
ENDS = ("tool result", "tool", "thinking", "user", "session", "=====")  # what came before its last words


def last_words(log: str) -> str:
    """What the harness itself said last in a run's log: in Claude Code's rendered events, its text and final result
    after its last tool call, thought or tool result, each block a marked line at the margin (runlog.py indents what is under
    it, so a quoted mark is no block); in a plain harness's output, the last line."""
    blocks: List[List[str]] = []  # [kind, text]: a marked line with the lines under it
    for line in log.splitlines():
        found = MARK.match(line)
        if found or not blocks:
            blocks.append([(found.group(1) or "=====") if found else "", line])
        else:
            blocks[-1][1] += "\n" + line
    if not any(kind in SAID + ENDS for kind, _ in blocks):
        kept = [line for kind, text in blocks if kind == "" for line in text.splitlines() if line.strip()]
        return kept[-1] if kept else ""
    said: List[str] = []
    for kind, text in reversed(blocks):
        if kind in ENDS:
            break
        if kind in SAID:
            said.insert(0, text)
    return "\n".join(said)


def said(log: str) -> Tuple[str, Dict[str, str]]:
    """The harness whose usage limit a run's last words name, with what they say of its reset; ("", {}) when none.
    Only its last words count: the agent may have read such words in a file or a command's output."""
    end = last_words(log)
    for name, pattern in QUOTAS:
        found = pattern.search(end)
        if found:
            return name, {key: value.strip() for key, value in found.groupdict().items() if value}
    return "", {}


def quota(log: str) -> str:
    """"Claude hit its usage limit, resets 9:10pm" when a failed run's harness ended saying it is out of usage, else ""."""
    name, words = said(log)
    when = words.get("at") or ("in " + words["in"] if words.get("in") else "")
    return f"{name} hit its usage limit" + (f", resets {when}" if 0 < len(when) <= 40 else "") if name else ""


CLOCK = re.compile(r"^(?:(?P<month>[A-Z][a-z]{2})[a-z]* (?P<day>\d{1,2}),? )?(?P<hour>\d{1,2})(?::(?P<minute>\d\d))?\s*(?P<half>[ap]m)?$", re.I)
SPAN = re.compile(r"(\d+)\s*(d|h|m|s)[a-z]*", re.I)
MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")


def resets(log: str, now: datetime.datetime) -> Optional[datetime.datetime]:
    """When the usage limit a failed run's harness ended on resets, after now (aware); None when it doesn't say in words
    this reads: "7:20am (UTC)", "Oct 6, 1pm", "9:10 PM" (the zone it names, else this machine's), "in 2 days 3 hours"."""
    _, words = said(log)
    if words.get("in"):
        spans = SPAN.findall(words["in"])
        units = {"d": 86400, "h": 3600, "m": 60, "s": 1}
        return now + datetime.timedelta(seconds=sum(int(n) * units[u.lower()] for n, u in spans)) if spans else None
    clock = CLOCK.match(words.get("at", ""))
    if not clock or (clock["month"] or "")[:3].lower() not in MONTHS + ("",):
        return None
    try:
        zone = zoneinfo.ZoneInfo(words["tz"]) if words.get("tz") else None
    except (ValueError, OSError, zoneinfo.ZoneInfoNotFoundError):
        return None  # a zone it can't read ("PST"): no guess, the next hourly run tries
    hour = int(clock["hour"]) % 12 + (12 if (clock["half"] or "").lower() == "pm" else 0) if clock["half"] else int(clock["hour"])
    local = now.astimezone(zone)
    if zone is None:
        local = local.replace(tzinfo=None)  # timestamp() uses the local offset at reset, not at exit
    try:
        when = local.replace(hour=hour, minute=int(clock["minute"] or 0), second=0, microsecond=0)
        if clock["month"]:
            when = when.replace(month=MONTHS.index(clock["month"][:3].lower()) + 1, day=int(clock["day"]))
        if when.timestamp() <= now.timestamp():
            when = when.replace(year=when.year + 1) if clock["month"] else when + datetime.timedelta(days=1)
        return datetime.datetime.fromtimestamp(when.timestamp(), datetime.timezone.utc)
    except ValueError:
        return None


def heading(what: str, preset_: Preset) -> str:
    """The line a section of a run's log starts with, naming the step, the agent and the time."""
    return f"===== {what} · {label(preset_)} · {time.strftime('%Y-%m-%d %H:%M:%S')} ====="


def renderer(preset_: Preset) -> str:
    """How runlog.py turns the harness's output into the log's text."""
    return "claude" if preset_.id == "claude" else "plain"


def note(log: str, text: str) -> None:
    """A line the engine adds to a run's log, with nothing a token is left in; the log can be gone or unwritable."""
    if log and text:
        with contextlib.suppress(OSError), open(log, "a", encoding="utf-8", errors="replace") as out:
            out.write(github.redact(text).rstrip("\n") + "\n")


def parse(parser: str, text: str) -> List[Dict[str, Any]]:
    """The models a harness's listing names, [] when it names none or isn't what the parser knows."""
    found: List[Dict[str, Any]] = []
    if parser == "codex":
        try:
            for model in json.loads(text)["models"]:
                if model.get("visibility") == "hide":
                    continue  # codex's own helpers, which its picker hides too
                levels = [level["effort"] for level in model.get("supported_reasoning_levels") or []]
                found.append({"id": model["slug"], "name": model.get("display_name") or model["slug"], "efforts": levels or None})
        except (ValueError, KeyError, TypeError, AttributeError):
            return []
        return [m for m in found if isinstance(m["id"], str) and m["id"] and all(isinstance(e, str) for e in m["efforts"] or [])]
    if parser == "claude":
        for line in text.splitlines():
            try:
                said = json.loads(line)
            except ValueError:
                continue  # a banner the login shell printed
            try:
                if said["type"] != "control_response" or said["response"]["subtype"] != "success":
                    continue
                for model in said["response"]["response"]["models"]:
                    levels = model.get("supportedEffortLevels")
                    levels = levels if isinstance(levels, list) and all(isinstance(e, str) for e in levels) else None
                    if isinstance(model["value"], str) and model["value"] != "default":  # `default` is choosing none
                        found.append({"id": model["value"], "name": model.get("displayName") or model["value"], "efforts": levels or None})
            except (KeyError, TypeError, AttributeError):
                if not isinstance(said, dict) or said.get("type") != "control_response":
                    continue  # a line of JSON that is no answer
                return []
            break  # the answer to the request; no other line is
        return [m for m in found if not model_problem(m["id"])]
    lines = text.splitlines()
    if parser == "pi":
        header = next((i for i, line in enumerate(lines) if line.split()[:2] == ["provider", "model"]), None)
        rows = [line.split() for line in lines[header + 1 :]] if header is not None else []
        found = [{"id": f"{row[0]}/{row[1]}", "name": f"{row[0]}/{row[1]}", "efforts": None} for row in rows if len(row) >= 2]
    elif parser == "agy":
        pairs = [line.split("\t", 1) for line in lines if "\t" in line]
        found = [{"id": id_.strip(), "name": name.strip() or id_.strip(), "efforts": None} for id_, name in pairs if id_.strip()]
    elif parser == "gemini":
        found = [{"id": line.split()[0], "name": line.split()[0], "efforts": None} for line in lines if line.strip()]
    return [m for m in found if not model_problem(m["id"])]


def listed_models(preset_: Preset, *, argv=None) -> List[Dict[str, Any]]:
    """List models through the login shell or an explicit argv for a different host."""
    if not preset_.listing:
        return []
    try:
        done = subprocess.run(
            argv if argv is not None else [login_shell(), "-lc", shlex.join(preset_.listing)], capture_output=True, text=True,
            input=preset_.listing_input, timeout=LISTED, check=False,
        )  # fmt: skip
    except (OSError, subprocess.SubprocessError, ValueError):
        return []
    return parse(preset_.id, done.stdout) if done.returncode == 0 else []


def model_catalog(preset_: Preset, found: List[Dict[str, Any]]) -> Dict[str, Any]:
    return {
        "preset": preset_.id, "listed": bool(found), "models": found, "efforts": efforts_for(preset_, ""),
        "suggestions": list(preset_.suggestions), "level_suffix": preset_.level_suffix,
    }  # fmt: skip


def models(id_: str) -> Dict[str, Any]:
    """`models --json`: the models the harness lists, and the levels of its default model."""
    preset_ = preset(id_)
    if preset_ is None:
        raise Error(f"{id_} is not a preset; they are " + ", ".join(p.id for p in PRESETS))
    return model_catalog(preset_, listed_models(preset_))


def gives_levels(preset_: Preset) -> bool:
    """Whether its listing gives the levels of each model: Codex's and Claude Code's do."""
    return preset_.id in ("codex", "claude")


def effort_problem(preset_: Preset, model: str, effort: str) -> str:
    """Why the effort can't go with this preset and model, '' when it can."""
    if not preset_.effort_flag:
        return f"{preset_.name} has no effort control on its command line"
    if carries_level(preset_, model):
        return f"the model {model} carries its own level"
    levels = efforts_for(preset_, model, listed_models(preset_) if model and gives_levels(preset_) else None)
    if effort not in levels:
        return f"{effort} is not a level of {preset_.name}" + (f" with {model}" if model else "") + "; choose " + ", ".join(levels)
    return ""


DEFAULT = "default"  # what --model and --effort take to go back to the harness's own


def settle(
    current: Dict[str, str], choice: Optional[Dict[str, str]], model: Optional[str], effort: Optional[str]
) -> Tuple[Dict[str, str], str]:
    """A role's choice after the user's change: another harness (`choice`) starts from its defaults, the same one keeps
    its model and effort; then the model, then the effort, DEFAULT removing either. An effort the new model doesn't
    offer, or any with a model that carries its level, goes. Returns (the choice, '' or why it is refused)."""
    held = dict(current)
    if choice is not None:
        same = choice and {k: v for k, v in current.items() if k in ("preset", CUSTOM)} == choice
        held = dict(current) if same else dict(choice)
    if not held and (model is not None or effort is not None):
        return held, "choose the agent first"
    preset_ = preset(held["preset"]) if "preset" in held else None
    for key, value in (("model", model), ("effort", effort)):
        if value == DEFAULT:
            held.pop(key, None)
        elif value is not None:
            problem = model_problem(value, "model name" if key == "model" else key)
            if problem:
                return held, problem
            held[key] = value
    if preset_:
        if effort not in (None, DEFAULT):
            problem = effort_problem(preset_, held.get("model", ""), held["effort"])
            if problem:
                return held, problem
        elif "effort" in held and model is not None:
            listed = listed_models(preset_) if gives_levels(preset_) and held.get("model") else None
            if held["effort"] not in efforts_for(preset_, held.get("model", ""), listed):
                held.pop("effort")
    return held, ""


def first() -> Optional[Preset]:
    """The agent: the first installed preset, None when there is none."""
    found = {a["id"] for a in installed()}
    return next((p for p in PRESETS if p.id in found), None)


def chosen(choice: Optional[Dict[str, str]] = None, review: bool = False) -> Optional[Preset]:
    """The agent a run starts: the custom command, the chosen preset, else the first installed one; None when there is
    none. An Error says why the chosen one can't start. `choice` is another choice than the resolver's, the reviewer's."""
    choice = config.agent() if choice is None else choice
    if CUSTOM in choice:
        problem = custom_problem(choice[CUSTOM], review)
        if problem:
            raise Error(f"the custom agent command can't start: {problem}")
        custom = Preset(CUSTOM, "the custom command", "", choice[CUSTOM])
        return custom._replace(model=choice.get("model", ""), effort=choice.get("effort", ""))
    if "preset" in choice:
        found = {a["id"] for a in installed()}
        held = next((p for p in PRESETS if p.id == choice["preset"] and p.id in found), None)
        if not held:
            raise Error(f"the chosen agent {choice['preset']} is not installed")
        return held._replace(model=choice.get("model", ""), effort="" if not held.effort_flag else choice.get("effort", ""))
    return first()


def printable(name: str) -> str:
    """A file name to show, on one line: bytes that aren't UTF-8 as U+FFFD, a newline as \\n."""
    return os.fsencode(name).decode("utf-8", "replace").replace("\n", "\\n")


# Bash's builtins and reserved words. A placeholder is a value only as an argument of a program: these read their
# arguments as names, numbers or code (let, declare, printf -v, test -v, eval, [[ -eq ]]), where a subscript in a file
# name upstream chose, x[$(cmd)], runs cmd however it is quoted. cd and echo only take their arguments as text, and so
# does printf after a literal format that is no option: -v names a variable, its subscript evaluated.
SHELL_WORDS = frozenset(
    ". : [ alias bg bind break builtin caller cd command compgen complete compopt continue declare dirs disown echo "
    "enable eval exec exit export false fc fg getopts hash help history jobs kill let local logout mapfile popd printf "
    "pushd pwd read readarray readonly return set shift shopt source suspend test times trap true type typeset ulimit "
    "umask unalias unset wait ! [[ ]] case coproc do done elif else esac fi for function if in select then time until "
    "while { }".split()
)
TEXT_BUILTINS = frozenset({"cd", "echo", "printf"})
LEADING = frozenset({"!", "{", "}", "if", "then", "else", "elif", "fi", "do", "done", "while", "until", "time", "exec", "command"})
ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(\[|\+?=)")
WORD_PART = re.compile(r"'([^']*)'|\"((?:[^\"\\$`]|\\.)*)\"|\\(.)|([^'\"\\$`{}*?\[\]~]+)", re.S)


def literal(raw: str) -> Optional[str]:
    """The word Bash makes of raw after quote removal, or None when it could expand: a parameter, a substitution,
    braces, a glob or a tilde outside quotes, so a name like {l,}et or l?t can't become a builtin's."""
    out, at = [], 0
    while at < len(raw):
        part = WORD_PART.match(raw, at)
        if not part:
            return None
        single, double, escaped, bare = part.groups()
        if double is not None:
            out.append(re.sub(r'\\([$`"\\\n])', r"\1", double))
        else:
            out.append(next(x for x in (single, escaped, bare) if x is not None))
        at = part.end()
    return "".join(out)


class Frame:
    """One context of the command line: shell code (the top, a subshell, $( ) or <( )), a quote, backticks, ${...} or
    arithmetic. ok: every context around it lets a placeholder be a value."""

    def __init__(self, kind: str, ok: bool) -> None:
        self.kind, self.ok, self.depth = kind, ok, 0
        self.word: Optional[int] = None  # where the word being read began
        self.program: Optional[bool] = None  # the simple command's program takes values as text; None before it
        self.redirect = self.options = self.sticky = False
        self.name, self.arguments = "", 0

    def value_here(self) -> bool:
        """Whether the word being read is a value: an argument of a program, or the file of a redirection."""
        if not self.ok or self.sticky:
            return False
        return self.redirect or bool(self.program) and not (self.name == "printf" and self.arguments == 0)

    def end_word(self, text: str, at: int) -> None:
        if self.word is None:
            return
        raw, self.word = text[self.word : at], None
        if self.redirect:
            self.redirect = False
        elif self.program is not None:
            self.arguments += 1
            if self.name == "printf" and self.arguments == 1 and (literal(raw) or "-").startswith("-"):
                self.program = False  # an option such as -v, or a format that isn't literal
        elif self.program is None:
            plain = literal(raw)
            if raw in LEADING:
                self.options = raw in ("time", "exec", "command")
            elif not (self.options and raw.startswith("-")) and not ASSIGNMENT.match(raw):
                self.program = plain is not None and (plain not in SHELL_WORDS or plain in TEXT_BUILTINS)
                self.name, self.arguments = plain or "", 0
                self.sticky = self.sticky or plain == "case"  # its patterns' ) can't be told from a subshell's

    def end_command(self, text: str, at: int) -> None:
        self.end_word(text, at)
        self.program, self.redirect, self.options, self.name = None, False, False, ""


def placeholders(text: str) -> List[Tuple[re.Match[str], bool, bool]]:
    """Each {name} in a command line; whether it is a value there, an argument of a program or a redirection's file in
    shell code, so that its quoted value arrives as one argument and is never read as code; and whether it is in code
    at all (not in quotes or after a backslash), where an unknown name is a mistake rather than text."""
    found: List[Tuple[re.Match[str], bool, bool]] = []
    stack, i = [Frame("code", True)], 0
    while i < len(text):
        top, char, two = stack[-1], text[i], text[i : i + 2]
        code = top.kind == "code"
        if code and top.word is None and not char.isspace() and char not in ";&|<>()":
            if char == "#":
                break  # a comment: nothing after it runs
            top.word = i
        match = PLACEHOLDER.match(text, i)
        if match:
            found.append((match, code and top.value_here(), top.kind in ("code", "arith")))
            i = match.end()
            continue
        quoted = top.kind in ("'", "$'")
        if char == "\\" and top.kind != "'":
            escaped = PLACEHOLDER.match(text, i + 1)
            if escaped:
                found.append((escaped, False, False))
            i = escaped.end() if escaped else i + 2
        elif quoted:
            stack.pop() if char == "'" else None
            i += 1
        elif top.kind == '"' and char == '"' or top.kind == "`" and char == "`" or top.kind == "${" and char == "}":
            stack.pop()
            i += 1
        elif text.startswith("$((", i) or (code and two == "((" and top.word is None and top.program is None) or two == "$[":
            stack.append(Frame("arith" if two != "$[" else "$[", False))
            i += 3 if text.startswith("$((", i) else 2
        elif two in ("$(", "<(", ">(") and top.kind not in ("'", "$'"):
            stack.append(Frame("code", (top.value_here() if code else top.ok) and top.kind in ("code", '"')))
            i += 2
        elif two in ("${", "$'") and top.kind != '"' or two == "${" or char in "`\"'" and top.kind != '"' or char == "`":
            kind = two if two in ("${", "$'") else char
            stack.append(Frame(kind, code and top.value_here() and kind == '"'))
            i += len(kind)
        elif top.kind in ("arith", "$["):
            if char in "([":
                top.depth += 1
            elif char in ")]" and top.depth:
                top.depth -= 1
            elif char == "]" and top.kind == "$[" or two == "))" and top.kind == "arith":
                stack.pop()
                i += 1 if char == "]" else 2
                continue
            i += 1
        elif not code:
            i += 1
        elif char.isspace():
            top.end_word(text, i)
            i += 1
        elif char in ";&|" and not (char == "&" and text.startswith(">", i + 1)):
            top.end_command(text, i)
            i += 1
        elif char in "<>&":
            digits = top.word is not None and text[top.word : i].isdigit()
            top.word = None if digits else top.word
            top.end_word(text, i)
            while i < len(text) and text[i] in "<>&|":
                i += 1
            top.redirect = True
        elif char == "(":
            # a subshell where a command begins; else an array or a function: no values there
            starts = top.word is None and top.program is None and not top.options
            stack.append(Frame("code", top.ok and not top.sticky and starts))
            top.word = None
            i += 1
        elif char == ")" and len(stack) > 1:
            top.end_command(text, i)
            stack.pop()
            i += 1
        else:
            i += 1
    return found


def custom_problem(text: str, review: bool = False) -> str:
    """Why a custom command can't be the agent (the reviewer, with `review`), '' when it can."""
    names = REVIEW_PLACEHOLDERS if review else PLACEHOLDERS
    if not text.strip():
        return "the command is empty"
    if len(text.splitlines()) != 1 or text != text.splitlines()[0] or "\0" in text:
        return "the command must be one line without NULs"
    found = [(match.group(1), value, code) for match, value, code in placeholders(text)]
    unknown = [name for name, _, code in found if code and name not in names]
    if unknown:
        return f"{{{unknown[0]}}} is not a placeholder; they are " + ", ".join(f"{{{name}}}" for name in names)
    misplaced = [name for name, value, _ in found if not value and name in names]
    if misplaced:
        return (
            f"{{{misplaced[0]}}} is not written bare as an argument of a program (it is in quotes, arithmetic, [[ ]], "
            "an assignment, a command's name or a shell builtin's arguments): each value is quoted for you"
        )
    if "prompt" not in [name for name, _, _ in found]:
        return "the command needs {prompt}, the prompt file"
    return ""


def command(preset: Preset, prompt_path: str, facts: Optional[Facts] = None, extra: Optional[Dict[str, str]] = None) -> str:
    """The agent's command line, each bare placeholder replaced by its value shell-quoted: {files} by each file
    quoted, a value that isn't known by an empty argument. Braces custom_problem would refuse are left as written.
    `extra` holds the reviewer's own values, {verdict} and {sha}."""
    if preset.id != CUSTOM:
        flags = [preset.model_flag, preset.model] if preset.model else []
        if preset.effort and preset.effort_flag and not carries_level(preset, preset.model):
            flags += [part.replace("{}", preset.effort) for part in preset.effort_flag]
        text = preset.command.replace("{flags}", "".join(" " + shlex.quote(flag) for flag in flags))
        return text.replace("{prompt}", shlex.quote(prompt_path))
    values: Dict[str, Sequence[str]] = {"prompt": [prompt_path], "model": [preset.model], "effort": [preset.effort]}
    if facts:
        values.update(
            checkout=[facts.checkout], fork=[facts.slug], upstream=[facts.parent], branch=[facts.branch],
            pr=[str(facts.pr) if facts.pr else ""], files=facts.files,
        )  # fmt: skip
    names = REVIEW_PLACEHOLDERS if extra is not None else PLACEHOLDERS
    values.update({name: [value] for name, value in (extra or {}).items() if name in REVIEW_PLACEHOLDERS})

    # The values are bound to shell variables, quoted once, and the command line sees only "${var}": a quoted value
    # placed straight into the text could be re-read by the shell (inside backticks, say).
    bindings: Dict[str, str] = {}

    def value(name: str) -> str:
        refs = []
        for index, part in enumerate(values.get(name, [""])):
            key = f"__ofm_{name}_{index}"
            bindings[key] = shlex.quote(part)
            refs.append(f'"${{{key}}}"')
        return " ".join(refs)

    pieces, at = [], 0
    for match, is_value, _ in placeholders(preset.command):
        if is_value and match.group(1) in names:
            pieces += [preset.command[at : match.start()], value(match.group(1))]
            at = match.end()
    text = "".join(pieces) + preset.command[at:]
    return "".join(f"{key}={word}; " for key, word in bindings.items()) + text


# Whose instructions: False the conflict agent's, True the fork reviewer's, UPKEEP upkeep's agent's, UPKEEP_REVIEW
# upkeep's reviewer's.
UPKEEP, UPKEEP_REVIEW = "upkeep", "upkeep-review"
CI = "fork-ci"  # the agent that fixes a sync PR's failing checks: not in WHICH, the panel edits no copy of it
Which = Union[bool, str]
WHICH: Tuple[Which, ...] = (False, True, UPKEEP, UPKEEP_REVIEW)
FILES: Dict[Which, str] = {
    False: "fork-conflicts.md", True: "review.md", UPKEEP: "upkeep.md", UPKEEP_REVIEW: "upkeep-review.md", CI: "fork-ci.md",
}


def instructions_name(review: Which = False) -> str:
    """The file name of these instructions, shipped and the user's."""
    return FILES[review]


def shipped_instructions(review: Which = False) -> str:
    """The shipped instructions, which the installed copy carries next to engine/."""
    return os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "prompts", instructions_name(review))


def user_instructions(review: Which = False) -> str:
    return os.path.join(config.config_dir(), instructions_name(review))


def own_instructions(review: Which = False) -> str:
    """The user's instructions, '' when they have none: no file, or one with nothing in it. One that can't be read is
    an OSError or a ValueError, not a reason to fall back on the shipped ones."""
    try:
        with open(user_instructions(review), encoding="utf-8") as f:
            text = f.read()
    except FileNotFoundError:
        return ""
    return text if text.strip() else ""


def instructions_in_use(review: Which = False) -> Tuple[str, str]:
    """("user" | "shipped", the path of the instructions a run gives the agent)."""
    return ("user", user_instructions(review)) if own_instructions(review) else ("shipped", shipped_instructions(review))


def instructions(review: Which = False) -> str:
    """The instructions a run gives the agent: the user's own, else the shipped ones."""
    own = own_instructions(review)
    if own:
        return own
    with open(shipped_instructions(review), encoding="utf-8") as f:
        return f.read()


def edit_instructions(review: Which = False) -> str:
    """The user's instructions file, a copy of the shipped one when they have none yet; returns where it is."""
    path = user_instructions(review)
    if not own_instructions(review):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        shutil.copyfile(shipped_instructions(review), path)
    return path


def put_instructions(text: str, review: Which = False) -> None:
    """`instructions put`: the user's instructions become this text; none at all is a reset."""
    if not text.strip():
        reset_instructions(review)
        return
    write_private(user_instructions(review), text)


def write_private(path: str, text: str) -> None:
    """The file becomes this text at once, readable by this user only."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix=".instructions-", dir=os.path.dirname(path))  # mode 0600
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(temp, path)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.remove(temp)
        raise


def reset_instructions(review: Which = False) -> None:
    """Back to the shipped instructions: the user's file is removed."""
    try:
        os.unlink(user_instructions(review))
    except FileNotFoundError:
        pass


def summary(found: List[Dict[str, str]], choice: Optional[Dict[str, str]] = None, which: Which = False) -> Dict[str, Any]:
    """What status says of the agent: the choice a run makes (the first installed preset when the user made none),
    the installed presets, and whose instructions are in use. `choice` is the one to describe, upkeep's, not the
    forks'."""
    try:
        choice = config.agent() if choice is None else choice
    except config.ConfigError:
        choice = {}  # status already reports the broken config
    if not choice and found:
        choice = {"preset": found[0]["id"]}
    try:
        whose = instructions_in_use(which)[0]
    except (OSError, ValueError):
        whose = "user"  # there, but unreadable: a run says why
    return {
        "chosen": choice or None, "installed": found, "instructions": whose, "model": choice.get("model"),
        "effort": choice.get("effort"),
    }  # fmt: skip


def conventions() -> str:
    """The fork conventions a run adds to the prompt, the shipped skill without its front matter; '' while the switch
    is off."""
    return skills.body() if config.conventions() else ""


def prompt(facts: Facts, text: str, conventions: str = "", review: bool = False, pr_format: str = "") -> str:
    """What the agent is told: the facts of this conflict, then the instructions, then the fork conventions when the
    user turned them on, then the PR format section when given. With `review`, a second agent reviews the merge, and
    the PR is left a draft for the engine."""
    pr = f"its draft PR is #{facts.pr}" if facts.pr else "its draft PR is the one open from it"
    shown = ", ".join(map(printable, facts.files))
    lines = [
        "# The conflict",
        "",
        f"- Fork: {facts.slug}, default branch `{facts.base}`.",
        f"- Upstream: `upstream/{facts.theirs}`, at {facts.sha}.",
        f"- Conflicting files: {shown}.",
        f"- Branch: `{facts.branch}`, at a claim commit with the fork's own files; {pr}.",
        f"- Checkout: {facts.checkout} (remotes `origin`, the fork, and `upstream`).",
        MERGE_REPORT,
        f"- Changelog: {changelog_path(facts.slug, facts.pr)}, the file to write what upstream changed to.",
        f"- PR description: {pr_body_path(facts.slug, facts.pr)}, the file to write the updated PR description to.",
    ]
    if facts.lacks_base:
        lines.append(f"- The branch lacks the newest commits of the fork's `{facts.base}`: also merge `origin/{facts.base}` into it, before upstream.")
    if review:
        lines.append(f"- {NO_READY}")
    told = "\n".join(lines) + "\n\n" + text
    if conventions:
        told = f"{told.rstrip()}\n\n# Fork conventions\n\n{UNATTENDED}\n\n{conventions}"
    if pr_format:
        told = f"{told.rstrip()}\n\n{pr_format.rstrip()}"
    return told


def ci_prompt(facts: Facts, failed: List[str], logs: str, conventions: str = "", review: bool = False) -> str:
    """What the agent that fixes a sync PR's failing checks is told: the facts of the PR and its failed checks, the
    tail of their logs, then the instructions, then the fork conventions when the user turned them on."""
    pr = f"PR #{facts.pr}" if facts.pr else "the PR open from it"
    lines = [
        "# The failing checks",
        "",
        f"- Fork: {facts.slug}, default branch `{facts.base}`; upstream's `upstream/{facts.theirs}` is merged in.",
        f"- Branch: `{facts.branch}`, at a claim commit on top of the head whose checks failed; {pr}.",
        f"- Checkout: {facts.checkout} (remotes `origin`, the fork, and `upstream`).",
        f"- Failed checks: {', '.join(map(printable, failed))}.",
    ]
    if review:
        lines.append(f"- {NO_READY}")
    told = "\n".join(lines) + f"\n\n{instructions(CI)}".rstrip() + f"\n\n# Their logs\n\n{logs.strip() or '(none)'}\n"
    if conventions:
        told = f"{told.rstrip()}\n\n# Fork conventions\n\n{UNATTENDED}\n\n{conventions}"
    return told


def agents_dir() -> str:
    return os.path.join(config.state_dir(), "agents")


def named(slug: str, suffix: str = "") -> str:
    """The path of a file or folder of the agent of a fork, <owner>-<name> in the agents folder."""
    return os.path.join(agents_dir(), slug.replace("/", "-") + suffix)


def changelog_dir(slug: str) -> str:
    return os.path.join(config.state_dir(), "changelogs", slug)


def changelog_path(slug: str, number: Optional[int] = None) -> str:
    """The conflict agent's summary for this PR, not the next one it might already be working on."""
    return os.path.join(changelog_dir(slug), f"conflict-{number}.md" if number else "conflict.md")


def pr_body_path(slug: str, number: Optional[int] = None) -> str:
    """The conflict agent's PR description for this PR, not the next one it might already be working on."""
    return os.path.join(changelog_dir(slug), f"pr-body-{number}.md" if number else "pr-body.md")


def checkout_path(slug: str) -> str:
    return named(slug)


def tmp_dir(slug: str) -> str:
    """The temp folder of the fork's run: made empty when a run starts, removed once it ended."""
    return os.path.join(agents_dir(), TMP + slug.replace("/", "-"))


def clearing(cmd: str, tmp: str) -> str:
    """The command of a run no loop removes the temp folder of, then that folder gone; its exit code stays."""
    return f"(\n{cmd}\n); code=$?; rm -rf -- {shlex.quote(tmp)}; exit $code"


def leftovers() -> Dict[str, List[str]]:
    """What is in the agents folder, by the <owner>-<name> it is of; not the machine's own record of its agent.
    A clone is its fork's whatever its name ends in: me/app.log's is not me/app's log."""
    found: Dict[str, List[str]] = {}
    with contextlib.suppress(FileNotFoundError):
        for name in sorted(os.listdir(agents_dir())):
            path = os.path.join(agents_dir(), name)
            if name.startswith(TMP):
                found.setdefault(name[len(TMP) :], []).append(path)
            elif not name.startswith("."):
                clone = os.path.isdir(os.path.join(path, ".git"))  # a review's worktree has a file there
                found.setdefault(name if clone else LEFT.sub("", name), []).append(path)
    return found


def last_log(slug: str) -> str:
    """The log of the fork's last run on this machine, '' when it has none (or no longer)."""

    def written(path: str) -> float:
        with contextlib.suppress(OSError):
            return os.path.getmtime(path)
        return 0.0  # gone since it was listed

    logs = [path for path in leftovers().get(slug.replace("/", "-"), []) if path.endswith(".log") and not path.endswith(".changelog.log") and os.path.isfile(path)]
    return max(logs, key=written, default="")


def remove(path: str) -> None:
    """The file or folder, gone; nothing when it isn't there."""
    if os.path.isdir(path) and not os.path.islink(path):
        shutil.rmtree(path, ignore_errors=True)
    else:
        with contextlib.suppress(OSError):
            os.unlink(path)


def forget(slug: str, keep: float = KEPT) -> None:
    """What the fork's agents left is removed: the clone with its worktrees, the temp folder and each run's files.
    The last run's log, the verdict and the exit code of a run without a loop, which frees its PR, stay until `keep`
    seconds after they were written, to be read. The caller knows that no agent runs there; a second call, or one
    with nothing there, does nothing."""

    last, own = last_log(slug), [named(slug, suffix) for suffix in LOOP]
    for path in leftovers().get(slug.replace("/", "-"), []):
        read = path in (last, named(slug, ".done")) or (path.endswith(".verdict.md") and os.path.isfile(path))
        with contextlib.suppress(OSError):
            if read and time.time() - os.path.getmtime(path) < keep:
                continue
        if path not in own:  # not the clone of a fork named as one of them
            remove(path)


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
        forget(slug, keep=0)  # nothing of an earlier claim's agents, their logs included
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


def private(path: str, mode: int = 0o600, keep: bool = False) -> None:
    """The file there, empty unless `keep`, for the user alone."""
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    os.close(os.open(path, os.O_WRONLY | os.O_CREAT | (0 if keep else os.O_TRUNC), mode))
    os.chmod(path, mode)


def user_session() -> bool:
    """Whether the user's systemd manager answers, so that a run can have a unit of its own."""
    try:
        argv = ["systemctl", "--user", "show-environment"]
        return subprocess.run(argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False, timeout=FOUND).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def start(
    cmd: str, where: str, log: str, env: Dict[str, str], spawn: Callable[..., Any] = subprocess.Popen, unit: str = "",
    tmp: str = "", contained: bool = False, limit: int = 0, tag: str = "", heading: str = "", render: str = "plain",
    after: str = "",
) -> Dict[str, Any]:  # fmt: skip
    """Run the command in the login shell in `where`, detached, its output in the log (for the user alone). Under
    systemd as a unit of its own, named `unit` when given; a `contained` run instead whenever, and only when, the user
    has a systemd session: its unit's cgroup holds all it starts. Otherwise in a session of its own. `tag`, NAME=VALUE, is set in
    its environment. One in a unit with a `limit` has that unit killed after that many seconds. `tmp` is made its temp
    folder, empty, so that what its tools write there goes with the run. Returns how to tell it still runs:
    {"unit": name} or {"pid": pid}, and, with a heading (its output then rendered as `render` says), "from", the log's size when the run began. A run with a `heading` adds a section
    to the log, which a run before it may have written: the log is kept, and the heading is its first line. `after` is
shell text that runs once the command has ended, with `$?` its exit code: with a heading, once its output is all in the log."""
    argv = [login_shell(), "-lc", cmd if heading or not after else f"(\n{cmd}\n); {after}"]
    if heading:  # everything the login shell writes goes through runlog.py, redacted, into the log (see there)
        argv = [sys.executable, "-I", RUNLOG, render, log, *(["--after", after] if after else []), "--", *argv]
    limited = [f"--property=RuntimeMaxSec={limit}", "--property=KillSignal=SIGKILL"] if limit else []  # not SIGTERM
    if tag:
        env = {**env, tag.split("=", 1)[0]: tag.split("=", 1)[1]}
    try:
        private(log, keep=bool(heading))
        if heading:
            sep = "\n" if os.path.getsize(log) else ""
            note(log, sep + heading)
        begun = {"from": os.path.getsize(log)} if heading else {}  # where the run's own output starts
        if tmp:
            remove(tmp)
            os.makedirs(tmp, mode=0o700)
            env = {**env, "TMPDIR": tmp, "TMP": tmp, "TEMP": tmp}
        # a system service has INVOCATION_ID too but no user manager: a contained run asks for the session itself
        if (user_session() if contained else os.environ.get("INVOCATION_ID")) and shutil.which("systemd-run"):
            # a bare --setenv=NAME takes its value from the environment of systemd-run, which is `env`: no secret is
            # on a command line; the user manager's own CI, which `env -u` removes, never reaches the agent
            sets = [f"--setenv={k}" for k in env if SETENV.match(k) and k != "CI"]
            argv = [
                # systemd would expand the command's ${...} itself, emptying the values the shell is to read there
                "systemd-run", "--user", "--collect", "--quiet", "--expand-environment=no", f"--working-directory={where}",
                f"--property=StandardOutput={'append' if heading else 'truncate'}:{log}", "--property=StandardError=inherit", *sets,
                *limited, *([f"--unit={unit}"] if unit else []), "env", "-u", "CI", *argv,
            ]  # fmt: skip
        with open(log, "a") as out:
            child = spawn(argv, cwd=where, env=env, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, start_new_session=True)
    except (OSError, subprocess.SubprocessError) as error:
        raise Error(f"can't start the agent: {error}") from None
    pid = getattr(child, "pid", None)
    if argv[0] == "systemd-run" and unit:
        # The launcher exits after systemd starts the unit, not after the agent exits. Until then is-active can lie.
        if isinstance(pid, int) and child.wait():
            raise Error(f"can't start the agent: {unit} failed to launch; see {log}")
        return {"unit": unit, **begun}
    return {"pid": pid, **begun} if isinstance(pid, int) else begun

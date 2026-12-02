"""The log of an agent's run: its session as readable text, appended to the run's log file as it happens.

Run as a script, standard library and github.redact only: runlog.py FORMAT LOG [--after SHELL] [-- COMMAND...]. It runs
COMMAND with its stderr joined to its stdout (or reads its own stdin without one), turns each line into log text,
flushes it at once and exits with the command's exit code. With `--after` it then runs that shell text, with `$?` the
command's exit code, its errors redacted into the log too and what it prints dropped (the engine's own lines in the log
say as much, and the next agent's section is not to hold them): so what follows a run (its done file, the wake of the
loop) never comes before the run's output. FORMAT is `claude` for Claude Code's `--output-format stream-json --verbose`,
whose events become the assistant's text, each tool call with its input, each tool result in full, and the final result
with its cost and turns, each block's lines under its marked first line indented; or `plain` for a harness that prints
its own steps, whose lines go through as they are. A line that isn't JSON passes through, an event of a type this
doesn't know is printed compactly, and nothing is written that github.redact would change."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from typing import Any, Dict, Iterable, List, Optional, TextIO

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # run as a script, with -I
from engine import github  # noqa: E402

QUIET = {  # events that say nothing of what the agent did
    "system": {"hook_started", "hook_response", "thinking_tokens", "commands_changed", "status", "compact_boundary"},
    "rate_limit_event": set(),
}
COMPACT = 300  # characters of an event this doesn't know


def compact(event: Dict[str, Any]) -> str:
    text = json.dumps(event, ensure_ascii=False, default=str)
    return text if len(text) <= COMPACT else text[:COMPACT] + "..."


def indented(text: str, by: str = "    ") -> str:
    return "\n".join(by + line if line else line for line in text.rstrip("\n").split("\n"))


def hung(text: str) -> str:
    """A block of the log: its first line, the one with its [mark], then the rest indented, so that no text the agent or
    a tool wrote passes for a block of its own (agents.last_words reads the blocks)."""
    head, _, rest = text.partition("\n")
    return head + ("\n" + indented(rest) if rest.strip() else "")


LEADS = ("file_path", "path", "pattern", "url", "skill")  # what a tool call works on


def fields(args: Dict[str, Any], by: str = "") -> List[str]:
    """Each argument of a tool call in full, a text of lines under its name, a list of calls (a multi-edit's) by item."""
    out: List[str] = []
    for key, value in args.items():
        if isinstance(value, str) and "\n" in value:
            out.append(f"{by}{key}:\n{indented(value, by + '    ')}")
        elif isinstance(value, list) and value and all(isinstance(item, dict) for item in value):
            out.append(f"{by}{key}:")
            for index, item in enumerate(value):
                out += [f"{by}  [{index}]"] + fields(item, by + "    ")
        else:
            out.append(f"{by}{key}: {value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)}")
    return out


def tool_input(args: Any) -> str:
    """The call a tool use makes, in full: the command, or the path it works on, then every other argument."""
    if not isinstance(args, dict):
        return compact({"input": args})
    first = "command" if isinstance(args.get("command"), str) else next((k for k in LEADS if isinstance(args.get(k), (str, int))), "")
    lead = ("$ " if first == "command" else "") + str(args[first]) if first else ""
    return "\n".join(([lead] if lead else []) + fields({k: v for k, v in args.items() if k != first})) or "{}"


def result_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            str(part.get("text", "")) if isinstance(part, dict) and part.get("type") == "text" else f"[{part.get('type', 'content') if isinstance(part, dict) else 'content'}]"
            for part in content
        )
    return "" if content is None else json.dumps(content, ensure_ascii=False, default=str)


def blocks(event: Dict[str, Any]) -> List[str]:
    message = event.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if isinstance(content, str):
        return [f"[{event['type']}] {content}"]
    out: List[str] = []
    for block in content if isinstance(content, list) else []:
        kind = block.get("type") if isinstance(block, dict) else None
        if kind == "text" and str(block.get("text", "")).strip():
            out.append(f"[{event['type']}] {block['text'].rstrip()}")
        elif kind == "thinking" and str(block.get("thinking", "")).strip():
            out.append(f"[thinking] {block['thinking'].rstrip()}")
        elif kind == "tool_use":
            out.append(f"[tool] {block.get('name', '?')} {tool_input(block.get('input'))}")
        elif kind == "tool_result":
            text = result_text(block.get("content")).rstrip("\n")
            out.append(f"[tool result{' ERROR' if block.get('is_error') else ''}]" + (f"\n{text}" if text else " (empty)"))
        elif kind not in ("thinking", "text"):
            out.append(f"[{event['type']}] {compact(block)}")
    return out


def finish(event: Dict[str, Any], said: str = "") -> str:
    """The final result: its cost and turns, then the agent's last message unless the log has just said it: a failed
    run's reason is read from the end of the log."""
    facts = [str(event.get("subtype") or ("error" if event.get("is_error") else "result"))]
    if event.get("num_turns") is not None:
        facts.append(f"{event['num_turns']} turns")
    if isinstance(event.get("total_cost_usd"), (int, float)):
        facts.append(f"${event['total_cost_usd']:.4f}")
    if isinstance(event.get("duration_ms"), (int, float)):
        facts.append(f"{event['duration_ms'] / 1000:.1f}s")
    text = event.get("result")
    shown = isinstance(text, str) and text.strip() and text.strip() != said.strip()
    return f"[result{' ERROR' if event.get('is_error') else ''}] " + " · ".join(facts) + (f"\n{text.rstrip()}" if shown else "")


class Claude:
    """Claude Code's stream-json as log text, one line at a time; remembers the last thing the assistant said."""

    said = ""

    def __call__(self, line: str) -> Optional[str]:
        text = claude(line, self.said)
        if text and text.startswith("[assistant] "):
            self.said = text[len("[assistant] ") :].split("\n[", 1)[0].replace("\n    ", "\n")
        return text


def claude(line: str, said: str = "") -> Optional[str]:
    """What a line of Claude Code's stream-json says as log text, None when it says nothing; a line that isn't an
    event passes through."""
    try:
        event = json.loads(line)
    except ValueError:
        return line
    if not isinstance(event, dict) or not isinstance(event.get("type"), str):
        return line
    kind, sub = event["type"], event.get("subtype")
    if kind in QUIET and (not QUIET[kind] or sub in QUIET[kind]):
        return None
    if kind in ("assistant", "user"):
        found = blocks(event)
        return "\n".join(map(hung, found)) if found else None
    if kind == "system" and sub == "init":
        return "[session] " + " · ".join(f"{k} {event[k]}" for k in ("model", "cwd", "session_id") if event.get(k))
    if kind == "result":
        return hung(finish(event, said))
    return f"[event] {compact(event)}"


FORMATS = {"claude": Claude, "plain": lambda: lambda line: line}


def render(lines: Iterable[str], out: TextIO, format_: str = "claude") -> None:
    """Each line as log text in `out`, flushed at once, with nothing a GitHub token is left in."""
    convert = FORMATS[format_]()
    for line in lines:
        text = convert(line.rstrip("\r\n"))
        if text is not None:
            out.write(github.redact(text) + "\n")
            out.flush()


def main(args: List[str]) -> int:
    after = ""
    if len(args) > 3 and args[2] == "--after":
        after, args = args[3], args[:2] + args[4:]
    if len(args) < 2 or args[0] not in FORMATS or (len(args) > 2 and args[2] != "--"):
        print("usage: runlog.py claude|plain LOG [--after SHELL] [-- COMMAND...]", file=sys.stderr)
        return 2
    format_, path, command = args[0], args[1], args[3:]
    with open(path, "a", encoding="utf-8", errors="replace") as out:
        if not command:
            render(sys.stdin, out, format_)
            return 0
        child = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        assert child.stdout is not None
        render((raw.decode("utf-8", "replace") for raw in child.stdout), out, format_)
        code = child.wait()
        code = code if code >= 0 else 128 - code  # the signal's, as the shell says it
        if after:  # only now, with all of the command's output in the log: its `$?` is the command's exit code
            follow = subprocess.Popen(
                ["/bin/sh", "-c", f"(exit {code}); {after}"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE
            )  # fmt: skip
            assert follow.stderr is not None
            render((raw.decode("utf-8", "replace") for raw in follow.stderr), out, "plain")  # redacted as well
            code = follow.wait()
            code = code if code >= 0 else 128 - code
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

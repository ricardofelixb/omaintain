"""Best-effort Alma notices. No agent is called, and only successful sends are remembered."""

import functools
import json
import os
import re
import shutil
import subprocess
from typing import Optional
from urllib.parse import quote

from engine import agents, config, github, seen

TIMEOUT = 15
KEPT = 500


def alma(*args: str) -> str:
    path = shutil.which("alma")
    command = [path] if path else [agents.login_shell(), "-lc", 'exec alma "$@"', "alma"]
    return subprocess.run([*command, *args], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=TIMEOUT, check=True).stdout


@functools.lru_cache(maxsize=16)
def bot_thread(slug: str) -> str:
    bot = json.loads(alma("bot", "show", slug))
    thread = bot.get("dmThreadId") if isinstance(bot, dict) else None
    if not isinstance(thread, str) or not thread.strip():
        raise ValueError("Alma bot has no DM thread")
    return thread.strip()


def thread_id() -> str:
    thread = os.environ.get("OMAINTAIN_ALMA_THREAD_ID", "").strip()
    if thread:
        return thread
    held = config.alma()
    return held.get("threadId") or bot_thread(os.environ.get("OMAINTAIN_ALMA_BOT", "").strip() or held.get("bot") or "maintainer")


def message(slug: str, event: str, detail: str, number: Optional[int], url: str) -> str:
    title = f"{slug}: {event}"
    plain = " ".join(github.redact(detail).split())
    plain = re.sub(r"([\\`*_{}\[\]<>])", r"\\\1", plain)
    plain = plain if len(plain) <= 380 else plain[:379].rstrip("\\ ") + "…"
    if number is not None:
        target = quote(url, safe=":/%?&=#+@,;~!$")
        if not target.startswith("https://") or len(target) > 200:
            target = f"https://github.com/{slug}/pull/{number}"
        link = f"[PR #{number}]({target})"
    else:
        link = ""
    return "\n\n".join(part for part in (title, plain, link) if part)


def send(key: str, slug: str, event: str, detail: str = "", *, number: Optional[int] = None, url: str = "") -> None:
    """Send once per event key, even when another run or watcher is sending at the same time."""
    stem = os.path.join(config.state_dir(), "notified")
    path = stem + ".json"
    try:
        with seen.locked(stem):
            try:
                with open(path, encoding="utf-8") as file:
                    sent = json.load(file)
            except FileNotFoundError:
                sent = {}
            if not isinstance(sent, dict) or key in sent:
                return
            alma("thread", "notify", thread_id(), message(slug, event, detail, number, url))
            sent[key] = True
            agents.write_private(path, json.dumps(dict(list(sent.items())[-KEPT:])) + "\n")
    except (config.ConfigError, OSError, ValueError, subprocess.SubprocessError):
        pass  # Alma and its ledger must never stop maintenance.

"""The fork-maintenance skill for the user's everyday agents: copied into the user-level skill folder of each AI harness
found on this machine while "Recommended fork conventions" is on, and taken back when it is turned off.

Copies, not links: a link into the plugin's folder would dangle once the plugin is removed. A copy is the plugin's
while skills.json records it and its content still has the SHA-256 recorded. Anything else at that path (the user's
own skill, a link, a copy they edited) is never written and never removed.

The folders are those each harness documented on 2026-11-29; a harness that moves its folder needs the table
updated."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
from typing import Dict, List, Optional

from engine import config

NAME = "fork-maintenance"
FOLDERS = {  # by preset id (agents.PRESETS), under the home folder
    "claude": ".claude/skills",  # code.claude.com/docs/en/skills, "personal" skills
    "codex": ".agents/skills",  # learn.chatgpt.com/docs/build-skills, the user location
    "pi": ".agents/skills",  # pi's docs/skills.md; a second copy in ~/.pi/agent/skills would show it the skill twice
    "agy": ".gemini/config/skills",  # antigravity.google/docs/skills, global
    "gemini": ".agents/skills",  # gemini-cli's docs/cli/skills.md; ~/.gemini/skills is left alone for the same reason
}
FRONT_MATTER = re.compile(r"\A---\r?\n.*?\r?\n---\r?\n+", re.DOTALL)


def shipped() -> str:
    """The skill's folder, which the installed copy carries next to engine/."""
    return os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "skills", NAME)


def body() -> str:
    """What the skill says, without its front matter."""
    with open(os.path.join(shipped(), "SKILL.md"), encoding="utf-8") as f:
        return FRONT_MATTER.sub("", f.read())


def record_path() -> str:
    return os.path.join(config.state_dir(), "skills.json")


def folder_of(harness: str, home: Optional[str]) -> str:
    """Where a harness reads this skill from."""
    return os.path.join(home or os.path.expanduser("~"), FOLDERS[harness], NAME)


def digest(folder: str) -> Optional[str]:
    """The SHA-256 of a skill folder: the name and bytes of each file in it, in name order. None for what is no real
    folder of plain files: nothing there, a file, a link, a folder with a link in it or one that can't be read."""
    total = hashlib.sha256()

    def add(path: str, name: str) -> bool:
        if os.path.islink(path):
            return False
        if os.path.isdir(path):
            total.update(os.fsencode(name) + b"/\0" if name else b"")
            return all(add(os.path.join(path, entry), f"{name}/{entry}" if name else entry) for entry in sorted(os.listdir(path)))
        if not os.path.isfile(path):
            return False
        with open(path, "rb") as f:
            data = f.read()
        total.update(os.fsencode(name) + b"\0" + str(len(data)).encode() + b"\0" + data)
        return True

    try:
        return total.hexdigest() if os.path.isdir(folder) and add(folder, "") else None
    except OSError:
        return None


def recorded(home: Optional[str]) -> Dict[str, str]:
    """The copies the record owns, path to SHA-256: only paths this module installs to, so that a record naming any
    other folder gets nothing written or removed there. A record that can't be read owns nothing."""
    try:
        with open(record_path()) as f:
            held = json.load(f)
        copies = held["copies"] if held.get("version") == 1 else []
    except (OSError, ValueError, AttributeError, KeyError):
        return {}
    known = {folder_of(harness, home) for harness in FOLDERS}
    return {
        copy["path"]: copy["sha256"]
        for copy in (copies if isinstance(copies, list) else [])
        if isinstance(copy, dict) and copy.get("path") in known and isinstance(copy.get("sha256"), str)
    }


def record(owned: Dict[str, str]) -> None:
    os.makedirs(config.state_dir(), exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix=".skills-", dir=config.state_dir())
    try:
        with os.fdopen(fd, "w") as f:
            json.dump({"version": 1, "copies": [{"path": path, "sha256": sha} for path, sha in owned.items()]}, f, indent=2)
            f.write("\n")
        os.replace(temp, record_path())
    except BaseException:
        if os.path.exists(temp):
            os.unlink(temp)
        raise


def put(path: str, replace: bool) -> None:
    """The shipped skill at path, whole or not at all: copied beside it, then moved into place."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    staging = tempfile.mkdtemp(prefix=f".{NAME}-", dir=os.path.dirname(path))
    try:
        shutil.copytree(shipped(), staging, dirs_exist_ok=True)
        os.chmod(staging, 0o755)
        if replace:
            shutil.rmtree(path)
        os.rename(staging, path)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise


def install(found: List[Dict[str, str]], home: Optional[str] = None) -> List[str]:
    """`skills install`: a copy in the folder of each harness found (agents.installed()), once per folder, and each
    recorded copy still as recorded brought up to the shipped skill. What is already there and not recorded is the
    user's, and so is a recorded copy they changed. Returns what it did and what it left, a line each."""
    said: List[str] = []
    with config.locked("skills.lock"):
        owned, newest = recorded(home), digest(shipped())
        if newest is None:
            raise OSError(f"the shipped skill is missing from {shipped()}")
        wanted = [folder_of(agent["id"], home) for agent in found if agent["id"] in FOLDERS]
        try:
            for path in dict.fromkeys([*wanted, *owned]):
                have = digest(path)
                if path in owned and have == owned[path]:
                    if have != newest:
                        put(path, replace=True)
                        owned[path] = newest
                        said.append(f"updated {path}")
                elif os.path.lexists(path):
                    said.append(f"{'edited' if path in owned else 'yours'}, left as is: {path}")
                elif path in wanted:
                    put(path, replace=False)
                    owned[path] = newest
                    said.append(f"installed {path}")
                else:
                    del owned[path]  # gone, and so is its harness
        finally:
            record(owned)
    return said


def remove(home: Optional[str] = None) -> List[str]:
    """`skills remove`: each recorded copy still as recorded is deleted, and nothing else; one the user changed is
    left, said and theirs from now on. A link is never followed: it is not what was recorded."""
    said: List[str] = []
    with config.locked("skills.lock"):
        owned = recorded(home)
        try:
            for path, sha in list(owned.items()):
                if digest(path) == sha:
                    shutil.rmtree(path)
                    said.append(f"removed {path}")
                elif os.path.lexists(path):
                    said.append(f"edited, left as is: {path}")
                del owned[path]
        finally:
            record(owned)
    return said


def status(found: List[Dict[str, str]], home: Optional[str] = None) -> List[Dict[str, str]]:
    """`skills status`: for each harness found, where it reads the skill from and whose is there: `installed` (the
    plugin's copy), `yours` (not the plugin's), `edited` (the plugin's, changed since) or `absent`."""
    owned = recorded(home)
    rows = []
    for agent in found:
        if agent["id"] not in FOLDERS:
            continue
        path = folder_of(agent["id"], home)
        if path in owned and digest(path) == owned[path]:
            state = "installed"
        elif os.path.lexists(path):
            state = "edited" if path in owned else "yours"
        else:
            state = "absent"
        rows.append({"harness": agent["name"], "path": path, "state": state})
    return rows

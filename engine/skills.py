"""The fork-maintenance skill for the user's everyday agents: copied into the user-level skill folder of each AI harness
found on this machine while "Recommended fork conventions" is on, and taken back when it is turned off.

Copies, not links: a link into the plugin's folder would dangle once the plugin is removed. A copy is the plugin's
while skills.json records it and its content still has the SHA-256 recorded. Anything else at that path (the user's
own skill, a link, a copy they edited) is never written and never removed.

No link is followed on the way from the home folder to a copy either: its folder is opened one name at a time, and
what is checked, written and removed is in that open folder, whatever becomes of its path meanwhile.

A copy that is to go is first moved aside, under a name of its own in the same folder, and checked again there: one
saved between the check and the move is back in its place, kept.

The folders are those each harness documented on 2026-11-29; a harness that moves its folder needs the table
updated."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import secrets
import shutil
import stat
import tempfile
from typing import Dict, Iterator, List, Optional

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
FOLDER = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC  # a folder opened as itself, never a link to one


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


def digest(folder: str, within: Optional[int] = None) -> Optional[str]:
    """The SHA-256 of a skill folder, a path or a name in the open folder `within`: the name and bytes of each file in
    it, in name order. None for what is no real folder of plain files: nothing there, a file, a link, a folder with a
    link in it or one that can't be read."""
    total = hashlib.sha256()

    def inside(name: str, fd: Optional[int], prefix: str) -> bool:
        inner = os.open(name, FOLDER, dir_fd=fd)
        try:
            return all(add(entry, inner, prefix + entry) for entry in sorted(os.listdir(inner)))
        finally:
            os.close(inner)

    def add(name: str, fd: int, said: str) -> bool:
        mode = os.stat(name, dir_fd=fd, follow_symlinks=False).st_mode
        if stat.S_ISDIR(mode):
            total.update(os.fsencode(said) + b"/\0")
            return inside(name, fd, said + "/")
        if not stat.S_ISREG(mode):
            return False
        with os.fdopen(os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=fd), "rb") as f:
            data = f.read()
        total.update(os.fsencode(said) + b"\0" + str(len(data)).encode() + b"\0" + data)
        return True

    try:
        return total.hexdigest() if inside(folder, within, "") else None
    except OSError:
        return None


def linked(name: str, fd: int) -> bool:
    try:
        return stat.S_ISLNK(os.stat(name, dir_fd=fd, follow_symlinks=False).st_mode)
    except OSError:
        return False


def reach(path: str, home: Optional[str], make: bool) -> Optional[int]:
    """The folder a copy is in, opened from the home folder down one name at a time. None when a link stands on the
    way, or when a folder is missing and not to be made."""
    root = home or os.path.expanduser("~")
    if make:
        os.makedirs(root, exist_ok=True)
    try:
        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)  # the home folder itself may be a link
    except FileNotFoundError:
        return None
    for name in os.path.relpath(os.path.dirname(path), root).split(os.sep):
        try:
            if make:
                with contextlib.suppress(FileExistsError):
                    os.mkdir(name, dir_fd=fd)
            inner = os.open(name, FOLDER, dir_fd=fd)
        except OSError as error:
            gone = not make and isinstance(error, (FileNotFoundError, NotADirectoryError))
            if gone or linked(name, fd):
                return None
            raise  # it can't be made, or a file stands there
        finally:
            os.close(fd)
        fd = inner
    return fd


@contextlib.contextmanager
def parent(path: str, home: Optional[str], make: bool = False) -> Iterator[Optional[int]]:
    """reach(), held open for as long as the copy is checked, written or removed."""
    fd = reach(path, home, make)
    try:
        yield fd
    finally:
        if fd is not None:
            os.close(fd)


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


def copy(source: str, name: str, fd: int) -> None:
    """The folder `source` and all in it, as the new folder `name` in the open folder."""
    os.mkdir(name, 0o755, dir_fd=fd)
    inner = os.open(name, FOLDER, dir_fd=fd)
    try:
        for entry in os.scandir(source):
            if entry.is_dir():
                copy(entry.path, entry.name, inner)
                continue
            flags, mode = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC, stat.S_IMODE(entry.stat().st_mode)
            new = os.open(entry.name, flags, mode, dir_fd=inner)
            with open(entry.path, "rb") as f, os.fdopen(new, "wb") as out:
                shutil.copyfileobj(f, out)
    finally:
        os.close(inner)


def clear(name: str, fd: int) -> None:
    """The folder `name` in the open folder goes, with all in it; a link in it goes as a link."""
    inner = os.open(name, FOLDER, dir_fd=fd)
    try:
        for entry in os.listdir(inner):
            if stat.S_ISDIR(os.stat(entry, dir_fd=inner, follow_symlinks=False).st_mode):
                clear(entry, inner)
            else:
                os.unlink(entry, dir_fd=inner)
    finally:
        os.close(inner)
    os.rmdir(name, dir_fd=fd)


def aside() -> str:
    """A name of its own beside a copy, for what is on its way in or out."""
    return f".{NAME}-{secrets.token_hex(4)}"


def taken(fd: int, path: str, sha: str) -> Optional[str]:
    """The copy in the open folder, moved aside while it is still as recorded, and the name it has there: nothing
    reaches it by its path from then on, so what was checked is what goes. None, with the copy back in its place,
    when it was changed since it was first checked, and None when it is gone."""
    name = aside()
    try:
        os.rename(NAME, name, src_dir_fd=fd, dst_dir_fd=fd)
    except FileNotFoundError:
        return None
    if digest(name, fd) == sha:
        return name
    try:
        os.rename(name, NAME, src_dir_fd=fd, dst_dir_fd=fd)
    except OSError:
        kept = os.path.join(os.path.dirname(path), name)
        raise OSError(f"{path} changed while it was checked and its place is now taken: it is kept as {kept}") from None
    return None


def put(fd: int, path: str, was: Optional[str] = None) -> bool:
    """The shipped skill in the open folder, whole or not at all: copied beside its place, then moved into it. With
    `was`, in the place of the copy recorded so; False, and nothing changed, when that copy is no longer as recorded."""
    ours = [aside()]
    try:
        copy(shipped(), ours[0], fd)
        if was is not None:
            old = taken(fd, path, was)
            if old is None:
                return False
            ours.append(old)
        os.rename(ours[0], NAME, src_dir_fd=fd, dst_dir_fd=fd)
        del ours[0]
    finally:  # what is left beside the copy: the old one once the new is in, all of it when the new didn't get in
        for name in ours:
            with contextlib.suppress(OSError):
                clear(name, fd)
    return True


def dropped(fd: int, path: str, sha: str) -> bool:
    """The copy in the open folder goes, when it is as recorded and still is once moved aside."""
    name = taken(fd, path, sha) if digest(NAME, fd) == sha else None
    if name is not None:
        clear(name, fd)
    return name is not None


def whose(owned: bool, fd: Optional[int]) -> str:
    """What stands where a copy would be and is not the plugin's to touch."""
    return "yours" if not owned else "edited" if fd is not None else "reached through a link"


def install(found: List[Dict[str, str]], home: Optional[str] = None) -> List[str]:
    """`skills install`: a copy in the folder of each harness found (agents.installed()), once per folder, and each
    recorded copy still as recorded brought up to the shipped skill. What is already there and not recorded is the
    user's, and so is a recorded copy they changed; nothing is written where a link is on the way. Returns what it did
    and what it left, a line each."""
    said: List[str] = []
    with config.locked("skills.lock"):
        owned, newest = recorded(home), digest(shipped())
        if newest is None:
            raise OSError(f"the shipped skill is missing from {shipped()}")
        wanted = [folder_of(agent["id"], home) for agent in found if agent["id"] in FOLDERS]
        try:
            for path in dict.fromkeys([*wanted, *owned]):
                with parent(path, home, make=path in wanted) as fd:
                    if fd is not None and path in owned and digest(NAME, fd) == owned[path]:
                        if owned[path] == newest:
                            continue
                        if put(fd, path, owned[path]):
                            owned[path] = newest
                            said.append(f"updated {path}")
                        else:
                            said.append(f"{whose(True, fd)}, left as is: {path}")
                    elif os.path.lexists(path):
                        said.append(f"{whose(path in owned, fd)}, left as is: {path}")
                    elif path not in wanted:
                        del owned[path]  # gone, and so is its harness
                    elif fd is None:
                        owned.pop(path, None)
                        said.append(f"not installed, its folder is reached through a link: {path}")
                    else:
                        put(fd, path)
                        owned[path] = newest
                        said.append(f"installed {path}")
        finally:
            record(owned)
    return said


def remove(home: Optional[str] = None) -> List[str]:
    """`skills remove`: each recorded copy still as recorded is deleted, and nothing else; one the user changed is
    left, said and theirs from now on. A link is never followed, the copy's own or one on the way to it: behind it
    is not what was recorded. With nothing recorded nothing is written, as the panel asks whenever the switch is off."""
    said: List[str] = []
    with config.locked("skills.lock"):
        owned = recorded(home)
        if not owned:
            return said
        try:
            for path, sha in list(owned.items()):
                with parent(path, home) as fd:
                    if fd is not None and dropped(fd, path, sha):
                        said.append(f"removed {path}")
                    elif os.path.lexists(path):
                        said.append(f"{whose(True, fd)}, left as is: {path}")
                del owned[path]
        finally:
            record(owned)
    return said


def status(found: List[Dict[str, str]], home: Optional[str] = None) -> List[Dict[str, str]]:
    """`skills status`: for each harness found, where it reads the skill from and whose is there: `installed` (the
    plugin's copy), `yours` (not the plugin's), `edited` (the plugin's, changed since or now behind a link) or
    `absent`."""
    owned = recorded(home)
    rows = []
    for agent in found:
        if agent["id"] not in FOLDERS:
            continue
        path = folder_of(agent["id"], home)
        with parent(path, home) as fd:
            mine = fd is not None and path in owned and digest(NAME, fd) == owned[path]
        if mine:
            state = "installed"
        elif os.path.lexists(path):
            state = "edited" if path in owned else "yours"
        else:
            state = "absent"
        rows.append({"harness": agent["name"], "path": path, "state": state})
    return rows

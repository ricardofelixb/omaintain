"""When this machine first saw each fork's sync branch at its present commit.

GitHub's branch API doesn't say when a branch was pushed, and a commit's own date says when it was made, not when it
was pushed. Its events list does, for pushes in its last 90 days, and the engine asks it first (`Job.pushed_at`). For
a push older than that, or unreadable, the engine notes the commit it pushed or found, and when: the branch has gone
that long without a push for as long as it is still at that commit. Per machine and only a note: with none, the
branch counts as pushed at the first sighting, which makes upstream's news wait, never hurries them."""

from __future__ import annotations

import contextlib
import datetime
import fcntl
import json
import os
import tempfile
from typing import Dict, Iterator, Optional

from engine import config


def path() -> str:
    return os.path.join(config.state_dir(), "sync-branches.json")


def load() -> Dict[str, Dict[str, str]]:
    try:
        with open(path()) as f:
            notes = json.load(f)
        return {k: v for k, v in notes.items() if isinstance(v, dict)}
    except (OSError, ValueError, AttributeError):
        return {}


def since(slug: str, sha: str) -> Optional[datetime.datetime]:
    """When the branch was first seen at sha; None when it wasn't, or was seen at another commit since."""
    note = load().get(slug, {})
    try:
        return datetime.datetime.fromisoformat(note["at"]) if note.get("sha") == sha else None
    except (KeyError, ValueError, TypeError):
        return None


@contextlib.contextmanager
def locked() -> Iterator[None]:
    """The notes file's lock, on a file of its own: forks are tended in parallel, and a run and a status read may
    change the notes at the same time, in this process or another."""
    os.makedirs(config.state_dir(), exist_ok=True)
    with open(path() + ".lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def store(slug: str, sha: str, when: datetime.datetime) -> None:
    notes = load()
    notes[slug] = {"sha": sha, "at": when.isoformat()}
    fd, temp = tempfile.mkstemp(prefix=".seen-", dir=config.state_dir())
    with os.fdopen(fd, "w") as f:
        json.dump(notes, f)
    os.replace(temp, path())


def note(slug: str, sha: str, when: datetime.datetime) -> None:
    """Remember that the fork's branch is at sha as of `when`. Raises OSError when it can't be written."""
    with locked():
        store(slug, sha, when)


def note_if_unseen(slug: str, sha: str, when: datetime.datetime) -> None:
    """Note the branch only when nothing is noted for the fork. A reader that saw a head some time ago may find a run
    has pushed a newer one since, and its note must not replace the run's."""
    with locked():
        if slug not in load():
            store(slug, sha, when)

"""When this machine first saw each fork's sync branch at its present commit.

GitHub's branch API doesn't say when a branch was pushed, and a commit's own date says when it was made, not when it
was pushed. Its events list does, for pushes in its last 90 days, and the engine asks it first (`Job.pushed_at`). For
a push older than that, or unreadable, the engine notes the commit it pushed or found, and when: the branch has gone
that long without a push for as long as it is still at that commit. Per machine and only a note: with none, the
branch counts as pushed at the first sighting, which makes upstream's news wait, never hurries them.

Beside it, when this machine last synced a fork with upstream or found nothing to sync. The time a PR merged
cannot tell us whether it carried the upstream work due at that slot."""

from __future__ import annotations

import contextlib
import datetime
import fcntl
import json
import os
import tempfile
from typing import Dict, Iterator, Optional, Tuple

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
def locked(file: str) -> Iterator[None]:
    """A notes file's lock, on a file of its own: forks are tended in parallel, and a run and a status read may change
    the notes at the same time, in this process or another."""
    os.makedirs(config.state_dir(), exist_ok=True)
    with open(file + ".lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def write(file: str, notes: object) -> None:
    fd, temp = tempfile.mkstemp(prefix=".seen-", dir=config.state_dir())
    with os.fdopen(fd, "w") as f:
        json.dump(notes, f)
    os.replace(temp, file)


def note(slug: str, sha: str, when: datetime.datetime) -> None:
    """Remember that the fork's branch is at sha as of `when`. Raises OSError when it can't be written."""
    put(slug, sha=sha, at=when.isoformat())


def serviced(slug: str) -> Optional[datetime.datetime]:
    """When this machine last synced the fork or found it current."""
    try:
        found = datetime.datetime.fromisoformat(load().get(slug, {})["serviced"])
    except (KeyError, ValueError, TypeError):
        return None
    return found if found.tzinfo else None


def note_serviced(slug: str, when: datetime.datetime) -> None:
    """Remember that the fork was synced or already current at `when`."""
    put(slug, serviced=when.isoformat())


def dismissal(slug: str) -> Tuple[str, str]:
    """The dismissed upstream head and any dismissed claim left on the branch."""
    note = load().get(slug, {})
    return note.get("dismissed", ""), note.get("dismissedClaim", "")


def put(slug: str, **said: str) -> None:
    with locked(path()):
        notes = load()
        notes[slug] = {**notes.get(slug, {}), **said}
        write(path(), notes)


KEPT = 5  # the heads of a fork a status read remembers


def observed_path() -> str:
    return os.path.join(config.state_dir(), "sync-branches-observed.json")


def observe(slug: str, sha: str, when: datetime.datetime) -> datetime.datetime:
    """When the branch at sha was first seen by this machine, for a read that only looks, as the panel's status: the
    run's own note when it holds that commit, else the read's own, made now when there is none yet. It is kept apart
    from the run's notes, which only a run changes, and per commit, so a head a run pushed since can't be replaced."""
    noted = since(slug, sha)
    if noted is not None:
        return noted
    with locked(observed_path()):
        try:
            with open(observed_path()) as f:
                seen = json.load(f)
            heads = seen[slug] if isinstance(seen.get(slug), dict) else {}
        except (OSError, ValueError, AttributeError):
            seen, heads = {}, {}
        try:
            return datetime.datetime.fromisoformat(heads[sha])
        except (KeyError, ValueError, TypeError):
            pass
        seen[slug] = dict(list(heads.items())[-(KEPT - 1):], **{sha: when.isoformat()})
        write(observed_path(), seen)
    return when

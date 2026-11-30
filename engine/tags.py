"""The calendar release tags, carried over from the orchestrator's maintenance/forks.py: `v<year>.<month*100+day>.<n>`
(UTC date, no leading zeros, n counting up per day). The rules are pure, so that tests need no repo; the step that
reads the fork's tags, checks its head and pushes the next one is `sync.Job.tag`. A tag is never moved or deleted.

Only tags that match CALENDAR count, upstream's included: a fork's tags are read from the fork alone."""

from __future__ import annotations

import datetime
import re
from typing import Iterable, List, Tuple

CALENDAR = re.compile(r"^v(20\d\d)\.([1-9]\d{2,3})\.([1-9]\d*)$")

Number = Tuple[int, int, int]  # year, month*100+day, n: the order of calendar tags, whatever their names sort as


def name(number: Number) -> str:
    return f"v{number[0]}.{number[1]}.{number[2]}"


def day_of(when: datetime.datetime) -> Tuple[int, int]:
    """The (year, month*100+day) of a time, in UTC."""
    utc = when.astimezone(datetime.timezone.utc)
    return utc.year, utc.month * 100 + utc.day


def parse(refs: Iterable[str]) -> List[Number]:
    """The calendar tags among the lines of `git ls-remote --tags`, a peeled `^{}` line counting once."""
    found = set()
    for line in refs:
        match = CALENDAR.match(line.rpartition("\t")[2].removeprefix("refs/tags/").removesuffix("^{}"))
        if match:
            found.add((int(match[1]), int(match[2]), int(match[3])))
    return sorted(found)


def next_after(found: List[Number], day: Tuple[int, int]) -> str:
    """The tag for today: n counts up from the highest of today's, and starts at 1 on a new day."""
    return name((*day, 1 + max((n for year, month_day, n in found if (year, month_day) == day), default=0)))


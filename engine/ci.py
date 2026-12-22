"""Whether a commit's checks on GitHub passed: one judgment for a fork's sync PR and an upkeep PR.

`judge` says 'passed', 'pending', 'failed' or 'missing' for a commit of `slug`, with the names of the failed checks.
A commit's check runs count by their newest run, and the required checks of the default branch may be posted as
commit statuses. A commit with no runs, or without a required one, is pending for GRACE seconds after it was
pushed, then 'missing' when the repo has workflows or requires checks: Actions is off, or no workflow checks it."""

from __future__ import annotations

import datetime
import json
import re
from typing import Callable, Dict, List, NamedTuple, Optional, Set, Tuple

from engine import github, review

PASSED = {"success", "neutral", "skipped"}  # the conclusions of a check run that passed
GRACE = 900  # seconds a commit may go without check runs before having none counts as passing
CLA = re.compile(r"\bcla\b", re.IGNORECASE)  # the CLA check, which fails over 100 commits and means nothing to a fork
# GitHub's answer, undocumented as of 2026-12, for the protection of a private repo whose plan has none (its docs: protected
# branches are for public repos only on GitHub Free): "Upgrade to GitHub Pro or make this repository public ..." (HTTP 403)
NO_PLAN = re.compile(r"Upgrade to GitHub \w+ or make this repository public to enable this feature\.? \(HTTP 403\)")


class Run(NamedTuple):
    status: str
    conclusion: str
    name: str


class Failed(Exception):
    """A read that went wrong; the message is the warning, `output` gh's whole answer."""

    def __init__(self, message: str, output: str = "") -> None:
        super().__init__(message)
        self.output = output


def now() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


def required_checks(slug: str, base: str) -> Set[str]:
    """The checks the protection of branch `base` requires; none when it has no protection (a 404), or its repo is
    private on a plan without protection (a 403 that says so)."""
    endpoint = f"repos/{slug}/branches/{base}/protection/required_status_checks"
    code, out = github.gh(slug, "api", endpoint, "--jq", ".contexts // [] | .[]", json_out=True)
    if code and "HTTP 404" not in out and not NO_PLAN.search(out):
        raise Failed(f"reading the required checks of {base} failed (exit {code}): {github.last(out)}", out)
    return set() if code else {line.strip() for line in out.splitlines() if line.strip()}


def counted(required: Set[str], agent: bool = False, cla: bool = False) -> Set[str]:
    """The required checks that count, bar the CLA's for an agent's PR in a fork, unless `cla` counts it."""
    return {name for name in required if not (agent and not cla and CLA.search(name))}


def check_runs(slug: str, sha: str) -> List[Run]:
    """The check runs of a commit, a check that ran again counting by its newest run, as `gh pr checks` has it."""
    jq = r'.check_runs[] | "\(.id) \(.status) \(.conclusion) \(.name)"'
    endpoint = f"repos/{slug}/commits/{sha}/check-runs?per_page=100"
    code, out = github.gh(slug, "api", "--paginate", endpoint, "--jq", jq, json_out=True)
    if code:
        raise Failed(f"reading the check runs of {sha[:7]} failed (exit {code}): {github.last(out)}", out)
    newest: Dict[str, Tuple[int, Run]] = {}
    for number, line in enumerate(out.splitlines()):
        ident, status, conclusion, name = (line.strip().split(" ", 3) + ["", "", ""])[:4]
        key = name or f"\0{number}"  # a run without a name stands alone
        if ident.isdigit() and (key not in newest or int(ident) > newest[key][0]):
            newest[key] = (int(ident), Run(status, conclusion, name))
    return [run for _, run in newest.values()]


def statuses(slug: str, sha: str, contexts: Set[str]) -> List[Run]:
    """The latest commit status of each of the given contexts, as check runs: an integration may post a required
    check that way."""
    jq = r'.statuses[] | "\(.state) \(.context)"'
    endpoint = f"repos/{slug}/commits/{sha}/status?per_page=100"
    code, posted = github.gh(slug, "api", "--paginate", endpoint, "--jq", jq, json_out=True)
    if code:
        raise Failed(f"reading the statuses of {sha[:7]} failed (exit {code}): {github.last(posted)}", posted)
    as_run = {"success": ("completed", "success"), "pending": ("in_progress", "null")}
    lines = (line.partition(" ") for line in posted.splitlines() if line.strip())
    return [Run(*as_run.get(state, ("completed", "failure")), name) for state, _, name in lines if name in contexts]


def relevant(slug: str, sha: str, required: Set[str], agent: bool = False, cla: bool = False) -> List[Run]:
    """The runs of a commit that count: the required checks when the default branch requires some, else every
    check run. An agent's PR counts every check run but the CLA's (unless `cla` counts it), and the required statuses
    besides."""
    runs = check_runs(slug, sha)
    if agent and not cla:
        runs = [run for run in runs if not CLA.search(run.name)]
    if required:
        runs = (runs if agent else [run for run in runs if run.name in required]) + statuses(slug, sha, required)
    return runs


def failures(slug: str, number: int, names: List[str]) -> Tuple[str, List[str]]:
    """Redacted log tails and run IDs for failed Actions checks. `gh pr checks` exits non-zero while a check
    fails, its JSON is on stdout all the same; output with no JSON is a failed read."""
    code, out = github.gh(slug, "pr", "checks", str(number), "--json", "name,link", json_out=True)
    try:
        rows = json.JSONDecoder().raw_decode(out[out.index("[") :])[0]
    except ValueError:
        raise Failed(f"gh pr checks failed (exit {code}): {github.redact(out.strip())}") from None
    groups: Dict[str, List[str]] = {}
    for row in rows if isinstance(rows, list) else []:
        found = re.search(r"/runs/(\d+)", str(row.get("link") or "")) if isinstance(row, dict) else None
        if found and row.get("name") in names:
            groups.setdefault(found.group(1), []).append(str(row["name"]))
    if not groups:
        return "(no log: the failed checks are not runs of GitHub Actions)", []
    each = max(500, review.FINDINGS_MAX // len(groups) - 200)
    parts = []
    for run_id, who in groups.items():
        code, out = github.gh(slug, "run", "view", run_id, "--log-failed", json_out=True)
        if code:
            raise Failed(f"gh run view {run_id} failed (exit {code}): {github.redact(out.strip())}")
        parts.append(f"## {', '.join(who)} (run {run_id})\n\n{github.redact(out).strip()[-each:]}")
    return "\n\n".join(parts)[-review.FINDINGS_MAX :], list(groups)


def workflows(slug: str) -> int:
    code, out = github.gh(slug, "api", f"repos/{slug}/actions/workflows", "--jq", ".total_count", json_out=True)
    if code or not out.strip().isdigit():
        raise Failed(f"reading the workflows of {slug} failed (exit {code}): {github.last(out)}", out)
    return int(out.strip())


def judge(
    slug: str,
    sha: str,
    first_seen: Callable[[str], datetime.datetime],
    required_only: bool = False,
    *,
    base: str = "",
    required: Optional[Set[str]] = None,
    runs: Optional[List[Run]] = None,
    cla: bool = False,
    clock: Optional[Callable[[], datetime.datetime]] = None,
) -> Tuple[str, List[str]]:
    """('passed' | 'pending' | 'failed' | 'missing', the names of the checks that failed) for a commit.

    `required_only` is a fork's judgment: the required checks when the default branch `base` requires some. Else
    every check run counts bar the CLA's, as an agent's PR in a fork has it; `cla` counts the CLA's too (an upkeep PR is the
    user's own). `first_seen(sha)` says when the commit was pushed,
    as pushed and not as made. The required checks (already counted) and the runs are read unless given."""
    if required is None:
        required = counted(required_checks(slug, base), not required_only, cla)
    if runs is None:
        runs = relevant(slug, sha, required, not required_only, cla)
    done = [run for run in runs if run.status == "completed"]
    failed = [run.name or "a check" for run in done if run.conclusion not in PASSED]
    if failed:
        return "failed", failed
    if len(done) < len(runs):
        return "pending", []
    if not runs or required - {run.name for run in runs}:
        if ((clock or now)() - first_seen(sha)).total_seconds() < GRACE:
            return "pending", []
        if required or workflows(slug):
            return "missing", []
    return "passed", []

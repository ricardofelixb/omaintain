"""Read-only drift reports from this machine and the raw tailnet peers."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import tempfile

from .tailnet import resolve_ssh, self_name, shell_path, ssh_aliases, tailnet_peers, tailscale_status

ORCHESTRATOR = "~/Projects/orchestrator"
DRIFT = f"{ORCHESTRATOR}/maintenance/drift.py"
SSH = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", "--"]


def run_scan(command):
    try:
        done = subprocess.run(command, capture_output=True, text=True, errors="replace", timeout=60,
                              stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode:  # partial output can omit repos that couldn't be read; that is not a clean report
        return None
    for candidate in [done.stdout, *reversed(done.stdout.splitlines())]:  # SSH may print a login banner
        try:
            report = json.loads(candidate)
        except ValueError:
            continue
        if isinstance(report, dict) and isinstance(report.get("repos"), list):
            return report
    return None


def rows(value):
    return [row for row in value if isinstance(row, dict)] if isinstance(value, list) else []


def text(value):
    return value if isinstance(value, str) and value else None


def count(value):
    try:
        return max(0, int(value))
    except (TypeError, ValueError, OverflowError):
        return 0


def plural(number, word):
    return f"{number} {word}" + ("" if number == 1 else "s")


def items_from(report):
    """Use the legacy row shape on disk, including full warning text and the repo/worktree locations."""
    items = []
    for problem in rows(report.get("needs_you")):
        if message := text(problem.get("message")):
            job = text(problem.get("job"))
            items.append({"kind": "needs_you", "repo": f"{job} maintenance" if job else "maintenance",
                          "repo_path": ORCHESTRATOR, "path": ORCHESTRATOR, "job": job,
                          "since": text(problem.get("since")), "text": message})
    for repo in rows(report["repos"]):
        if not (path := text(repo.get("path"))):
            continue
        base = {"repo": text(repo.get("name")) or os.path.basename(path.rstrip("/")),
                "repo_path": path, "path": path, "idle_days": count(repo.get("idle_days"))}
        if files := count(repo.get("uncommitted")):
            branch = text(repo.get("branch"))
            where = f"on {branch}" if branch else "(detached HEAD)"
            items.append({**base, "kind": "uncommitted", "branch": branch, "count": files,
                          "text": f"{plural(files, 'uncommitted file')} {where}"})
        for ahead in rows(repo.get("unpushed")):
            branch, commits = text(ahead.get("branch")), count(ahead.get("commits"))
            if branch and commits:
                items.append({**base, "kind": "unpushed", "branch": branch, "count": commits,
                              "text": f"{plural(commits, 'commit')} not on GitHub on {branch}"})
        for tree in rows(repo.get("stale_worktrees")):
            if tree_path := text(tree.get("path")):
                branch, days = text(tree.get("branch")), count(tree.get("idle_days"))
                reason = text(tree.get("reason")) or "idle"
                name = branch or os.path.basename(tree_path.rstrip("/"))
                items.append({**base, "kind": "worktree", "path": tree_path, "branch": branch, "reason": reason,
                              "idle_days": days, "text": f"worktree {name}: {reason}, idle {plural(days, 'day')}"})
    return items


def load_cache(path, legacy):
    try:
        try:
            raw = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            raw = legacy.read_text(encoding="utf-8")
        data = json.loads(raw)
    except (OSError, ValueError):
        return {}
    return {name: entry for name, entry in data.items() if isinstance(entry, dict)} if isinstance(data, dict) else {}


def save_cache(path, cache):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as temp:
        try:
            json.dump(cache, temp)
            temp.close()
            os.replace(temp.name, path)  # the new file has mode 0600
        finally:
            Path(temp.name).unlink(missing_ok=True)


def machine_view(name, local, target, status, entry):
    items = rows(entry.get("items"))
    return {"name": name, "local": local, "ssh": target, "status": status, "seen_at": entry.get("seen_at"),
            "items": [item for item in items if item.get("kind") != "needs_you"],
            "maintenance": [item for item in items if item.get("kind") == "needs_you"]}


def fetch(drift):
    base = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    path = base / "omaintain" / "unsaved.json"
    cache = load_cache(path, base / "omarchy-unsaved-work" / "machines.json")
    status = tailscale_status()
    peers = {peer["name"]: peer for peer in tailnet_peers(status)}
    aliases = ssh_aliases() if peers else {}
    targets = {name: resolve_ssh(peer, aliases) for name, peer in peers.items()}
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    online = [name for name, peer in peers.items() if peer["online"]]
    with ThreadPoolExecutor(max_workers=1 + len(online)) as pool:
        local = pool.submit(run_scan, ["python3", os.path.expanduser(drift)])
        remote = {name: pool.submit(run_scan, [*SSH, targets[name], f"python3 {shell_path(drift)}"])
                  for name in online}

    report = local.result()
    old_name = next((name for name, entry in cache.items() if entry.get("local")), None)
    here = self_name(status) or text((report or {}).get("host")) or old_name or "this machine"
    last_local = cache.get(old_name, {})
    # If discovery listed no peers, retain the old names without guessing that they are offline.
    cache = {name: entry for name, entry in cache.items() if not entry.get("local") and (not peers or name in peers)}
    if report is not None:
        last_local = {"local": True, "ssh": None, "seen_at": now, "items": items_from(report)}
    if last_local:
        cache[here] = last_local
    machines = [machine_view(here, True, None, "ok" if report is not None else "failed", last_local)]
    for name in sorted((cache.keys() | peers.keys()) - {here}):
        entry = cache.get(name, {})
        target = targets.get(name, entry.get("ssh"))
        report = remote[name].result() if name in remote else None
        if report is not None:
            entry = cache[name] = {"ssh": target, "seen_at": now, "items": items_from(report)}
            state = "ok"
        else:
            state = "failed" if name in remote else "offline" if name in peers else "unknown"
        machines.append(machine_view(name, False, target, state, entry))
    try:
        save_cache(path, cache)
    except OSError:
        pass  # the report is still useful when the cache cannot be written
    return {"fetched_at": now, "total": sum(len(machine["items"]) for machine in machines), "machines": machines}

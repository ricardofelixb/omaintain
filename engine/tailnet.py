"""The machines that can run the maintenance: this one and the Tailscale peers, each with what to give ssh for it.

The peer names, the ssh alias resolution and the quoting are omarchy-unsaved-work's, unchanged: a peer is called by
its MagicDNS label, and an ssh-config alias that names it or resolves to it wins, since that is where the right user
and port live."""

from __future__ import annotations

import json
import shlex
import shutil
import socket
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

LOCAL = "local"  # the target that means this machine
MAC_APP = Path("/Applications/Tailscale.app/Contents/MacOS/Tailscale")


def node_name(node: Dict[str, Any]) -> str:
    """The MagicDNS label of a tailscale node: what ssh, the ssh config and people call the machine."""
    return str(node.get("DNSName") or "").rstrip(".").split(".")[0].lower()


def self_name(status: Any) -> Optional[str]:
    node = status.get("Self") if isinstance(status, dict) else None
    return node_name(node) or None if isinstance(node, dict) else None


def tailnet_peers(status: Any) -> List[Dict[str, Any]]:
    """The other machines of `tailscale status --json`, online or not."""
    nodes = status.get("Peer") if isinstance(status, dict) else None
    peers = []
    for node in nodes.values() if isinstance(nodes, dict) else []:
        name = node_name(node) if isinstance(node, dict) else ""
        if name:
            ips = [ip for ip in node.get("TailscaleIPs") or [] if isinstance(ip, str)]
            peers.append({"name": name, "dns": str(node["DNSName"]).rstrip("."), "ips": ips,
                          "online": node.get("Online") is True, "os": str(node.get("OS") or "")})
    return peers


def tailscale_status(*, require_success: bool = False) -> Any:
    """`tailscale status --json`, None when tailscale is missing or stopped."""
    try:
        # The macOS app exposes the CLI without installing a shell command on PATH.
        cli = str(MAC_APP) if sys.platform == "darwin" and not shutil.which("tailscale") else "tailscale"
        done = subprocess.run([cli, "status", "--json"], capture_output=True, text=True, timeout=15,
                              stdin=subprocess.DEVNULL)
        return None if require_success and done.returncode else json.loads(done.stdout)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def hostname_of(alias: str) -> str:
    try:
        done = subprocess.run(["ssh", "-G", "--", alias], capture_output=True, text=True, timeout=10,
                              stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return ""
    return next((line.split(None, 1)[1].strip() for line in done.stdout.splitlines()
                 if line.startswith("hostname ")), "")


def ssh_aliases(config: Optional[Path] = None) -> Dict[str, str]:
    """The `Host` aliases of the ssh config (wildcard patterns left out), each with the hostname ssh resolves it to."""
    try:
        lines = (config or Path.home() / ".ssh" / "config").read_text().splitlines()
    except OSError:
        return {}
    names: List[str] = []
    for line in lines:
        words = line.split("#")[0].split()
        if len(words) > 1 and words[0].lower() == "host":
            names += [word for word in words[1:] if not set(word) & set("*?!")]
    return {name: hostname_of(name) for name in dict.fromkeys(names)}


def resolve_ssh(peer: Dict[str, Any], aliases: Dict[str, str]) -> str:
    """What to give ssh for a peer: an ssh-config alias that names it or resolves to its address, else its MagicDNS
    label."""
    known = {peer["name"], peer["dns"].lower(), *peer["ips"]}
    for alias, host in aliases.items():
        if alias.lower() == peer["name"] or host.lower() in known:
            return alias
    return peer["name"]


def shell_path(path: str) -> str:
    """A path for a shell on the machine it names, with a leading ~/ left for that shell to expand."""
    return "~/" + shlex.quote(path[2:]) if path.startswith("~/") else shlex.quote(path)


OPERATING_SYSTEMS = {"linux": "linux", "macOS": "macos"}  # tailscale's names of the systems a fork's copies are kept on


def this_os(status: Any) -> str:
    node = status.get("Self") if isinstance(status, dict) else None
    named = str(node.get("OS") or "") if isinstance(node, dict) else ""
    return OPERATING_SYSTEMS.get(named) or ("macos" if sys.platform == "darwin" else sys.platform)


def machines(status: Any, aliases: Dict[str, str], any_os: bool = False) -> List[Dict[str, Any]]:
    """`machines --json`: this machine first, then the Linux peers by name, offline ones included; a runner needs a
    systemd user session, so phones, Macs and Windows are left out. `any_os` adds the macOS peers, which can be kept
    updated, and says each machine's system."""
    here = self_name(status) or socket.gethostname().split(".")[0].lower()
    kept = OPERATING_SYSTEMS if any_os else {"linux": "linux"}
    peers = sorted((p for p in tailnet_peers(status) if p["os"] in kept), key=lambda p: p["name"])
    found = [{"name": here, "target": LOCAL, "online": True, "self": True}] + [
        {"name": p["name"], "target": resolve_ssh(p, aliases), "online": p["online"], "self": False} for p in peers
    ]
    if any_os:
        for machine, system in zip(found, [this_os(status)] + [kept[p["os"]] for p in peers]):
            machine["os"] = system
    return found

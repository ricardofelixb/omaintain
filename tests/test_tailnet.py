"""The machines that can run the maintenance: this one, then the Tailscale peers, each by the name ssh reaches it by.

Ported from omarchy-unsaved-work, whose peer names and ssh alias resolution these helpers carry unchanged."""

# pyright: basic

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.dont_write_bytecode = True
from engine import tailnet
from support import ROOT

TAILSCALE = json.loads((ROOT / "tests/fixtures/tailscale-status.json").read_text())


def peer(name, online=True, ips=()):
    return {"name": name, "dns": f"{name}.example.ts.net", "ips": list(ips), "online": online, "os": "linux"}


class TailnetPeers(unittest.TestCase):
    def test_lists_peers_without_self_by_dns_label(self):
        peers = {p["name"]: p for p in tailnet.tailnet_peers(TAILSCALE)}
        self.assertNotIn("omarchy", peers)
        # HostName is "Ricardo’s Mac mini"; the DNS label is what ssh and humans use.
        self.assertTrue(peers["ricardos-mac-mini"]["online"])
        self.assertFalse(peers["omarchybook"]["online"])
        self.assertEqual(peers["orgo-desktop"]["dns"], "orgo-desktop.example.ts.net")
        self.assertIn("100.81.118.60", peers["orgo-desktop"]["ips"])
        self.assertEqual(peers["xiaomi-18-fold-1"]["os"], "android")

    def test_self_name(self):
        self.assertEqual(tailnet.self_name(TAILSCALE), "omarchy")

    def test_garbage_status_gives_no_peers(self):
        for status in (None, [], {}, {"Peer": None}, {"Peer": {"k": "nope"}}, {"Peer": {"k": {}}}):
            self.assertEqual(tailnet.tailnet_peers(status), [])


class ResolveSsh(unittest.TestCase):
    ALIASES = {"orgo": "100.81.118.60", "ricardos-mac-mini": "ricardos-mac-mini", "work": "work.example.com"}

    def test_alias_that_resolves_to_the_peer_ip_wins_over_the_bare_name(self):
        self.assertEqual(tailnet.resolve_ssh(peer("orgo-desktop", ips=["100.81.118.60"]), self.ALIASES), "orgo")

    def test_alias_named_like_the_peer(self):
        self.assertEqual(tailnet.resolve_ssh(peer("ricardos-mac-mini"), self.ALIASES), "ricardos-mac-mini")

    def test_alias_that_resolves_to_the_magicdns_name(self):
        self.assertEqual(tailnet.resolve_ssh(peer("box"), {"b": "box.example.ts.net"}), "b")

    def test_no_alias_falls_back_to_the_magicdns_label(self):
        self.assertEqual(tailnet.resolve_ssh(peer("omarchybook"), self.ALIASES), "omarchybook")


class SshAliases(unittest.TestCase):
    def test_host_lines_without_wildcards_each_with_its_hostname(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "config"
            path.write_text("Host vps box # two\n  HostName 1.2.3.4\nHost *.lan !x\nhost orgo\n")
            with mock.patch.object(tailnet, "hostname_of", lambda alias: f"{alias}.resolved"):
                self.assertEqual(tailnet.ssh_aliases(path), {a: f"{a}.resolved" for a in ("vps", "box", "orgo")})

    def test_no_ssh_config_has_no_aliases(self):
        self.assertEqual(tailnet.ssh_aliases(Path("/nonexistent/ssh/config")), {})


class ShellPath(unittest.TestCase):
    def test_a_home_path_leaves_the_tilde_to_the_far_shell(self):
        self.assertEqual(tailnet.shell_path("~/a b/c"), "~/'a b/c'")

    def test_any_other_path_is_quoted_whole(self):
        self.assertEqual(tailnet.shell_path("/x y"), "'/x y'")


class Machines(unittest.TestCase):
    def test_this_machine_first_then_the_linux_peers_offline_ones_included(self):
        found = tailnet.machines(TAILSCALE, {"orgo": "100.81.118.60"})
        self.assertEqual(found[0], {"name": "omarchy", "target": "local", "online": True, "self": True})
        self.assertEqual(
            found[1:],
            [
                {"name": "agents-runtime-la", "target": "agents-runtime-la", "online": True, "self": False},
                {"name": "omarchybook", "target": "omarchybook", "online": False, "self": False},
                {"name": "orgo-desktop", "target": "orgo", "online": True, "self": False},
            ],
        )

    def test_without_tailscale_only_this_machine_by_its_hostname(self):
        with mock.patch.object(tailnet.socket, "gethostname", lambda: "Desk.lan"):
            self.assertEqual(tailnet.machines(None, {}), [{"name": "desk", "target": "local", "online": True, "self": True}])


if __name__ == "__main__":
    unittest.main()

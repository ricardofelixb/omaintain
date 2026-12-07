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


class TailscaleStatus(unittest.TestCase):
    def test_mac_app_cli_works_without_tailscale_on_path(self):
        with tempfile.TemporaryDirectory() as folder:
            app = Path(folder) / "Tailscale.app" / "Contents" / "MacOS" / "Tailscale"
            app.parent.mkdir(parents=True)
            app.write_text('#!/bin/sh\n[ "$*" = "status --json" ] && printf \'%s\\n\' \'{"Self":{"ID":"mac"}}\'\n')
            app.chmod(0o755)
            with mock.patch.object(sys, "platform", "darwin"), mock.patch.dict("os.environ", {"PATH": folder}), \
                 mock.patch.object(tailnet, "MAC_APP", app, create=True):
                self.assertEqual(tailnet.tailscale_status(require_success=True), {"Self": {"ID": "mac"}})
            with mock.patch.object(sys, "platform", "linux"), mock.patch.dict("os.environ", {"PATH": folder}), \
                 mock.patch.object(tailnet, "MAC_APP", app, create=True):
                self.assertIsNone(tailnet.tailscale_status(require_success=True))


class TailnetPeers(unittest.TestCase):
    def test_lists_peers_without_self_by_dns_label(self):
        peers = {p["name"]: p for p in tailnet.tailnet_peers(TAILSCALE)}
        self.assertNotIn("laptop", peers)
        # HostName is "Family’s Mac"; the DNS label is what ssh and humans use.
        self.assertTrue(peers["mac"]["online"])
        self.assertFalse(peers["desktop"]["online"])
        self.assertEqual(peers["workstation"]["dns"], "workstation.example.ts.net")
        self.assertIn("100.81.118.60", peers["workstation"]["ips"])
        self.assertEqual(peers["phone-1"]["os"], "android")

    def test_self_name(self):
        self.assertEqual(tailnet.self_name(TAILSCALE), "laptop")

    def test_garbage_status_gives_no_peers(self):
        for status in (None, [], {}, {"Peer": None}, {"Peer": {"k": "nope"}}, {"Peer": {"k": {}}}):
            self.assertEqual(tailnet.tailnet_peers(status), [])


class ResolveSsh(unittest.TestCase):
    ALIASES = {"ws": "100.81.118.60", "mac": "mac", "work": "work.example.com"}

    def test_alias_that_resolves_to_the_peer_ip_wins_over_the_bare_name(self):
        self.assertEqual(tailnet.resolve_ssh(peer("workstation", ips=["100.81.118.60"]), self.ALIASES), "ws")

    def test_alias_named_like_the_peer(self):
        self.assertEqual(tailnet.resolve_ssh(peer("mac"), self.ALIASES), "mac")

    def test_alias_that_resolves_to_the_magicdns_name(self):
        self.assertEqual(tailnet.resolve_ssh(peer("box"), {"b": "box.example.ts.net"}), "b")

    def test_no_alias_falls_back_to_the_magicdns_label(self):
        self.assertEqual(tailnet.resolve_ssh(peer("desktop"), self.ALIASES), "desktop")


class SshAliases(unittest.TestCase):
    def test_host_lines_without_wildcards_each_with_its_hostname(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "config"
            path.write_text("Host vps box # two\n  HostName 1.2.3.4\nHost *.lan !x\nhost ws\n")
            with mock.patch.object(tailnet, "hostname_of", lambda alias: f"{alias}.resolved"):
                self.assertEqual(tailnet.ssh_aliases(path), {a: f"{a}.resolved" for a in ("vps", "box", "ws")})

    def test_no_ssh_config_has_no_aliases(self):
        self.assertEqual(tailnet.ssh_aliases(Path("/nonexistent/ssh/config")), {})


class ShellPath(unittest.TestCase):
    def test_a_home_path_leaves_the_tilde_to_the_far_shell(self):
        self.assertEqual(tailnet.shell_path("~/a b/c"), "~/'a b/c'")

    def test_any_other_path_is_quoted_whole(self):
        self.assertEqual(tailnet.shell_path("/x y"), "'/x y'")


class Machines(unittest.TestCase):
    def test_this_machine_first_then_the_linux_peers_offline_ones_included(self):
        found = tailnet.machines(TAILSCALE, {"ws": "100.81.118.60"})
        self.assertEqual(found[0], {"name": "laptop", "target": "local", "online": True, "self": True})
        self.assertEqual(
            found[1:],
            [
                {"name": "build-server", "target": "build-server", "online": True, "self": False},
                {"name": "desktop", "target": "desktop", "online": False, "self": False},
                {"name": "workstation", "target": "ws", "online": True, "self": False},
            ],
        )

    def test_without_tailscale_only_this_machine_by_its_hostname(self):
        with mock.patch.object(tailnet.socket, "gethostname", lambda: "Desk.lan"):
            self.assertEqual(tailnet.machines(None, {}), [{"name": "desk", "target": "local", "online": True, "self": True}])


if __name__ == "__main__":
    unittest.main()

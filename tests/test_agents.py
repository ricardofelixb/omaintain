"""The agent that resolves a claimed conflict: which harness is installed, its command, the checkout it works in, the
prompt it gets and how it is started."""

# pyright: basic

import os
import shlex
import stat
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.dont_write_bytecode = True
from engine import agents
from test_sync import SyncCase


class Agents(SyncCase):
    def login_shell(self, *tools):
        """A login shell that finds only the given tools, as a user's would through mise, npm or the like."""
        bin_dir = self.base / "bin"
        bin_dir.mkdir(exist_ok=True)
        for tool in tools:
            (bin_dir / tool).write_text("#!/bin/sh\n")
            (bin_dir / tool).chmod(0o755)
        shell = self.base / "shell"
        shell.write_text(f'#!/bin/sh\n[ "$1" = -lc ] || exit 64\nPATH="{bin_dir}" exec /bin/sh -c "$2"\n')
        shell.chmod(0o755)
        patch = mock.patch.dict(os.environ, {"SHELL": str(shell)})
        patch.start()
        self.addCleanup(patch.stop)
        return bin_dir

    # -- which harness

    def test_the_installed_presets_are_found_in_the_login_shell(self):
        bin_dir = self.login_shell("pi", "claude", "gemini")
        found = agents.installed()
        self.assertEqual([a["id"] for a in found], ["claude", "pi", "gemini"])  # the order of the table
        self.assertEqual(found[0], {"id": "claude", "name": "Claude Code", "path": str(bin_dir / "claude")})

    def test_the_agent_is_the_first_installed_preset(self):
        self.login_shell("gemini", "codex", "agy")
        self.assertEqual(agents.first().id, "codex")
        self.login_shell("claude")
        self.assertEqual(agents.first().id, "claude")

    def test_no_installed_preset_is_no_agent(self):
        self.login_shell()
        self.assertEqual((agents.installed(), agents.first()), ([], None))

    def test_a_login_shell_that_does_not_start_finds_nothing(self):
        with mock.patch.dict(os.environ, {"SHELL": str(self.base / "no-such-shell")}):
            self.assertEqual(agents.installed(), [])

    # -- the command

    def test_each_preset_reads_the_prompt_file_quoted(self):
        path = "/tmp/a b/it's.prompt.md"
        quoted = shlex.quote(path)
        self.assertEqual(
            {p.id: agents.command(p, path) for p in agents.PRESETS},
            {
                "claude": f"claude -p --dangerously-skip-permissions < {quoted}",
                "codex": f"codex exec --dangerously-bypass-approvals-and-sandbox - < {quoted}",
                "pi": f'pi -p "$(cat {quoted})"',
                "agy": f'agy -p --dangerously-skip-permissions "$(cat {quoted})"',
                "gemini": f'gemini --yolo -p "$(cat {quoted})"',
            },
        )

    def test_the_presets_are_in_the_order_of_the_spec(self):
        self.assertEqual([p.id for p in agents.PRESETS], ["claude", "codex", "pi", "agy", "gemini"])

    # -- the prompt

    def test_the_prompt_holds_the_facts_then_the_instructions(self):
        facts = agents.Facts("me/app", "main", "main", "abc123", ["README", "b.txt"], "sync/upstream", 7, "/state/agents/me-app")
        text = agents.prompt(facts, "THE INSTRUCTIONS\n")
        for fact in ("me/app", "`main`", "abc123", "README, b.txt", "sync/upstream", "#7", "/state/agents/me-app"):
            self.assertIn(fact, text)
        self.assertTrue(text.endswith("THE INSTRUCTIONS\n"))
        self.assertLess(text.index("README"), text.index("THE INSTRUCTIONS"))

    def test_the_shipped_instructions_are_read(self):
        self.assertIn("BLOCKED:", agents.instructions())

    # -- the checkout

    def test_the_checkout_is_made_anew_on_the_claim_with_upstream_and_the_gh_credentials(self):
        claim = self.commit_to(self.origin, "claim.txt", "x")
        stale = Path(agents.checkout_path("me/app"))
        stale.mkdir(parents=True)
        (stale / "left-over").write_text("from an earlier claim")
        made = agents.checkout("me/app", "up/app", "main", "main", claim)
        self.assertEqual(made, str(stale))
        self.assertFalse((stale / "left-over").exists())
        self.assertEqual(self.git("rev-parse", "HEAD", cwd=made), claim)
        self.assertEqual(self.git("branch", "--show-current", cwd=made), "main")
        self.assertEqual(self.git("remote", "get-url", "upstream", cwd=made), str(self.upstream))
        self.assertEqual(self.git("remote", "get-url", "origin", cwd=made), str(self.origin))
        got = subprocess.run(["git", "config", "--local", "--get-all", "credential.helper"], cwd=made, capture_output=True, text=True)
        helpers = got.stdout.splitlines()  # unstripped: the empty one is a line of its own
        self.assertEqual(helpers, ["", "!gh auth git-credential"])  # the empty one resets the user's own helpers
        self.assertTrue((Path(made) / "claim.txt").exists())

    def test_the_checkout_has_upstreams_branch_to_merge(self):
        self.commit_to(self.upstream, "u.txt", "1")
        claim = self.tip("main")
        made = agents.checkout("me/app", "up/app", "main", "main", claim)
        self.assertEqual(self.git("rev-parse", "upstream/main", cwd=made), self.tip_of(self.upstream, "main"))

    def tip_of(self, bare, branch):
        return self.git("rev-parse", f"refs/heads/{branch}", cwd=bare)

    def test_a_checkout_that_cannot_be_made_is_an_error(self):
        with self.assertRaises(agents.Error):
            agents.checkout("me/app", "up/app", "main", "main", "0" * 40)

    # -- the start

    def started(self, **overrides):
        """What `start` hands to spawn, and the log it made."""
        calls = []
        log = self.base / "state" / "agents" / "me-app.log"
        agents.start("echo hi", str(self.base), str(log), overrides.pop("env", {"A": "1"}), spawn=lambda *a, **k: calls.append((a, k)))
        return calls, log

    def test_the_agent_starts_detached_in_the_login_shell_in_its_checkout(self):
        self.login_shell()
        with mock.patch.dict(os.environ, {"INVOCATION_ID": ""}):
            calls, log = self.started()
        ((args, kwargs),) = calls
        self.assertEqual(args[0], [os.environ["SHELL"], "-lc", "echo hi"])
        self.assertEqual(kwargs["cwd"], str(self.base))
        self.assertEqual(kwargs["env"], {"A": "1"})
        self.assertTrue(kwargs["start_new_session"])
        self.assertEqual(kwargs["stdin"], subprocess.DEVNULL)
        self.assertEqual(kwargs["stderr"], subprocess.STDOUT)

    def test_the_log_is_private_to_the_user(self):
        self.login_shell()
        with mock.patch.dict(os.environ, {"INVOCATION_ID": ""}):
            _, log = self.started()
        self.assertEqual(stat.S_IMODE(log.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(log.parent.stat().st_mode), 0o700)

    def test_under_systemd_the_agent_gets_a_unit_the_services_end_does_not_stop(self):
        self.login_shell()
        with mock.patch.dict(os.environ, {"INVOCATION_ID": "abc"}), mock.patch.object(
            agents.shutil, "which", lambda name: "/usr/bin/systemd-run"
        ):
            calls, log = self.started(env={"GIT_AUTHOR_NAME": "x"})
        ((args, _),) = calls
        argv = args[0]
        self.assertEqual(argv[:3], ["systemd-run", "--user", "--collect"])
        self.assertIn(f"--working-directory={self.base}", argv)
        self.assertIn(f"--property=StandardOutput=truncate:{log}", argv)
        self.assertIn("--setenv=GIT_AUTHOR_NAME", argv)
        self.assertEqual(argv[-3:], [os.environ["SHELL"], "-lc", "echo hi"])

    def test_the_unit_gets_the_services_environment_without_its_secrets_on_the_command_line(self):
        self.login_shell()
        env = {"GH_TOKEN": "s3cret", "GIT_AUTHOR_NAME": "x", "CI": "true", "bad name": "1"}
        with mock.patch.dict(os.environ, {"INVOCATION_ID": "abc", "GH_TOKEN": "s3cret", "CI": "true"}), mock.patch.object(
            agents.shutil, "which", lambda name: "/usr/bin/systemd-run"
        ):
            calls, _ = self.started(env=env)
        ((args, kwargs),) = calls
        argv = args[0]
        self.assertIn("--setenv=GH_TOKEN", argv)  # its value comes from the environment of systemd-run, the spawn's
        self.assertEqual(kwargs["env"], env)
        self.assertNotIn("s3cret", " ".join(argv))
        self.assertIn("--setenv=GIT_AUTHOR_NAME", argv)
        self.assertNotIn("--setenv=CI", argv)
        self.assertFalse([a for a in argv if "bad name" in a])
        self.assertEqual(argv[-6:], ["env", "-u", "CI", os.environ["SHELL"], "-lc", "echo hi"])  # the manager's CI goes too

    def test_a_start_that_fails_is_an_error(self):
        def boom(*a, **k):
            raise OSError("no such shell")

        with self.assertRaises(agents.Error):
            agents.start("echo hi", str(self.base), str(self.base / "state" / "x.log"), {}, spawn=boom)


if __name__ == "__main__":
    unittest.main()

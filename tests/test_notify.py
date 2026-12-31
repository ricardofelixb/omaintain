"""Alma delivery with the CLI and state directory isolated from this machine."""

import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.dont_write_bytecode = True
from engine import config, notify
from support import ROOT


class Delivery(unittest.TestCase):
    def setUp(self):
        notify.bot_thread.cache_clear()
        self.addCleanup(notify.bot_thread.cache_clear)
        base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(mock.patch.dict(os.environ, {
            "XDG_CONFIG_HOME": str(base / "config"), "XDG_STATE_HOME": str(base / "state"),
            "OMAINTAIN_ALMA_THREAD_ID": "", "OMAINTAIN_ALMA_BOT": "",
        }))
        self.ledger = Path(config.state_dir()) / "notified.json"
        self.which = self.enterContext(mock.patch("engine.notify.shutil.which", return_value="/bin/alma"))
        self.run = self.enterContext(mock.patch("engine.notify.subprocess.run", side_effect=self.alma))
        self.commands = []

    def alma(self, command, **options):
        self.commands.append(command)
        self.assertLessEqual(options["timeout"], 15)
        if "bot" in command:
            return subprocess.CompletedProcess(command, 0, json.dumps({"dmThreadId": f"dm-{command[-1]}"}))
        return subprocess.CompletedProcess(command, 0, "")

    def send(self, key="merged", detail=""):
        notify.send(key, "me/app", "Upkeep merged", detail, number=12, url="https://github.com/me/app/pull/12")

    def test_thread_override_uses_env_then_config_and_bypasses_bot_lookup(self):
        config.save({"version": config.VERSION, "forks": {}, "alma": {"threadId": "config-thread", "bot": "unused"}})
        with mock.patch.dict(os.environ, {"OMAINTAIN_ALMA_THREAD_ID": " env-thread "}):
            self.send("env")
        self.send("config")
        self.assertEqual([cmd[:4] for cmd in self.commands], [
            ["/bin/alma", "thread", "notify", "env-thread"],
            ["/bin/alma", "thread", "notify", "config-thread"],
        ])

    def test_bot_lookup_uses_default_config_or_env_slug_and_caches_the_thread(self):
        self.send("default")
        config.save({"version": config.VERSION, "forks": {}, "alma": {"bot": "configured-bot", "threadId": 25}})
        self.send("configured")
        with mock.patch.dict(os.environ, {"OMAINTAIN_ALMA_BOT": "env-bot"}):
            self.send("bot-env")
            self.send("another-event")
        self.assertEqual([cmd[1:] for cmd in self.commands if cmd[1] == "bot"], [
            ["bot", "show", "maintainer"], ["bot", "show", "configured-bot"], ["bot", "show", "env-bot"],
        ])
        self.assertEqual([cmd[3] for cmd in self.commands if cmd[1] == "thread"], [
            "dm-maintainer", "dm-configured-bot", "dm-env-bot", "dm-env-bot",
        ])

    def test_login_shell_fallback_passes_every_argument_literally(self):
        self.which.return_value = None
        shell = mock.Mock(return_value="/bin/bash")
        with mock.patch("engine.notify.agents.login_shell", shell), mock.patch.dict(os.environ, {"OMAINTAIN_ALMA_BOT": "odd; $(exit 1)"}):
            self.send(detail='Some "quotes"; $(exit 1)')
        prefix = ["/bin/bash", "-lc", 'exec alma "$@"', "alma"]
        self.assertEqual(self.commands[0], [*prefix, "bot", "show", "odd; $(exit 1)"])
        self.assertEqual(self.commands[1][:-1], [*prefix, "thread", "notify", "dm-odd; $(exit 1)"])
        self.assertIn('Some "quotes"; $(exit 1)', self.commands[1][-1])

    def test_direct_and_login_shell_commands_do_not_inherit_stdin(self):
        self.send("direct")
        self.which.return_value = None
        with mock.patch.dict(os.environ, {"OMAINTAIN_ALMA_BOT": "shell-bot"}):
            self.send("shell")
        self.assertEqual([call.kwargs.get("stdin") for call in self.run.call_args_list], [subprocess.DEVNULL] * 4)

    def test_bot_lookup_errors_leave_nothing_sent_or_recorded(self):
        with mock.patch.dict(os.environ, {"OMAINTAIN_ALMA_BOT": "failing-bot"}):
            for error in (FileNotFoundError(), subprocess.TimeoutExpired("alma", 15), subprocess.CalledProcessError(127, "alma")):
                with self.subTest(error=error):
                    self.run.side_effect = error
                    self.send()
            self.run.side_effect = None
            for output in ("broken json", "[]", "{}", '{"dmThreadId": " "}', '{"dmThreadId": 123}'):
                with self.subTest(output=output):
                    self.run.reset_mock()
                    self.run.return_value = subprocess.CompletedProcess([], 0, output)
                    self.send()
                    self.run.assert_called_once()
            self.assertFalse(self.ledger.exists())

    def test_failed_notify_is_retried_but_success_is_never_resent_from_disk(self):
        with mock.patch.dict(os.environ, {"OMAINTAIN_ALMA_THREAD_ID": "dm"}):
            self.run.side_effect = subprocess.CalledProcessError(1, "alma")
            self.send()
            self.assertFalse(self.ledger.exists())
            self.run.side_effect = self.alma
            self.send(detail="Try again")
            self.send(detail="Discovered later")
        self.assertEqual(list(json.loads(self.ledger.read_text())), ["merged"])
        self.assertEqual(len(self.commands), 1)
        self.assertIn("Try again", self.commands[0][-1])
        self.assertTrue(self.ledger.with_name("notified.lock").exists())

    def test_state_errors_do_not_send_or_escape(self):
        self.ledger.parent.mkdir(parents=True)
        self.ledger.write_text("incomplete{")
        self.send()
        self.assertEqual(self.commands, [])
        self.ledger.unlink()
        self.ledger.with_name("notified.lock").unlink()
        self.ledger.parent.rmdir()
        self.ledger.parent.write_text("not a directory")
        self.send()
        self.assertEqual(self.commands, [])

    def test_two_overlapping_senders_deliver_once(self):
        entered, finish, started = threading.Event(), threading.Event(), threading.Event()

        def slow(command, **options):
            entered.set()
            finish.wait(2)
            return self.alma(command, **options)

        def second():
            started.set()
            self.send()

        self.run.side_effect = slow
        with mock.patch.dict(os.environ, {"OMAINTAIN_ALMA_THREAD_ID": "dm"}):
            first, follower = threading.Thread(target=self.send), threading.Thread(target=second)
            first.start()
            self.assertTrue(entered.wait(2))
            follower.start()
            try:
                self.assertTrue(started.wait(2))
                follower.join(0.1)
                self.assertTrue(follower.is_alive())
                self.run.assert_called_once()
            finally:
                finish.set()
                first.join(2)
                follower.join(2)
        self.assertFalse(first.is_alive() or follower.is_alive())
        self.assertEqual(len(self.commands), 1)

    def test_ledger_keeps_only_recent_keys_and_long_detail_does_not_cut_the_link(self):
        self.ledger.parent.mkdir(parents=True)
        self.ledger.write_text(json.dumps({f"old-{n}": True for n in range(500)}))
        with mock.patch.dict(os.environ, {"OMAINTAIN_ALMA_THREAD_ID": "dm"}):
            self.send(detail="Some update\n" + "long text " * 500)
            notify.send("without-pr", "me/app", "Fork sync needs you", "Resolve the conflicts")
        keys = list(json.loads(self.ledger.read_text()))
        self.assertEqual((len(keys), keys[0], keys[-2:]), (500, "old-2", ["merged", "without-pr"]))
        message = self.commands[0][-1]
        self.assertLessEqual(len(message), 700)
        self.assertIn("me/app: Upkeep merged", message)
        self.assertIn("Some update long text", message)
        self.assertTrue(message.endswith("[PR #12](https://github.com/me/app/pull/12)"))
        self.assertNotIn("[PR #", self.commands[1][-1])

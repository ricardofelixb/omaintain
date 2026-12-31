"""The tests leave the machine they run on alone: none starts a unit in its systemd."""

# pyright: basic

import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.dont_write_bytecode = True
from support import STAND_INS


class Hermetic(unittest.TestCase):
    def test_systemd_run_is_the_stand_in_and_nothing_says_a_unit_runs_the_tests(self):
        self.assertEqual(shutil.which("systemd-run"), str(STAND_INS / "systemd-run"))
        found = subprocess.run(["/bin/sh", "-c", "command -v systemd-run"], capture_output=True, text=True, check=False)
        self.assertEqual(found.stdout.strip(), str(STAND_INS / "systemd-run"))  # what a program a test starts finds
        self.assertNotIn("INVOCATION_ID", os.environ)

    def test_alma_is_the_stand_in_even_in_a_child_process(self):
        self.assertEqual(shutil.which("alma"), str(STAND_INS / "alma"))
        done = subprocess.run(["alma", "bot", "show", "maintainer"], capture_output=True, check=False)
        self.assertEqual((done.returncode, done.stdout, done.stderr), (127, b"", b""))

    def test_every_test_file_loads_the_stand_in(self):
        for path in sorted(Path(__file__).parent.glob("test_*.py")):
            self.assertRegex(path.read_text(), r"(?m)^from (support|test_sync) import ", path.name)

    def test_the_stand_in_runs_the_command_here_and_refuses_one_systemd_would_expand(self):
        run = ["systemd-run", "--user", "--collect", "--quiet"]
        done = subprocess.run([*run, "--expand-environment=no", "echo", "${HOME}"], capture_output=True, text=True, check=False)
        self.assertEqual((done.returncode, done.stdout), (0, "${HOME}\n"))
        self.assertEqual(subprocess.run([*run, "true"], capture_output=True, check=False).returncode, 64)

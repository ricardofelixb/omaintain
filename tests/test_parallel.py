"""The parallel unittest runner preserves discovery, sharding, isolation, and failures."""

# pyright: basic

import os
import resource
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.dont_write_bytecode = True
import parallel
from support import ROOT  # noqa: F401  (loads the stand-ins every test file needs)

RUNNER = ROOT / "tests/parallel.py"


class ParallelRunner(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name).resolve()

    def write(self, name, body):
        path = self.dir / name
        path.write_text(body)
        return path

    def run_runner(self, *args, env=None):
        run_env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
        if env is not None:
            run_env.update(env)
        return subprocess.run(
            [sys.executable, "-I", str(RUNNER), "-s", str(self.dir), *args],
            env=run_env,
            capture_output=True,
            text=True,
            check=False,
        )

    def test_discovery_matches_unittest_and_is_sorted(self):
        self.write(
            "test_beta.py",
            "import unittest\nclass B(unittest.TestCase):\n"
            "    def test_two(self): pass\n"
            "    def test_one(self): pass\n",
        )
        self.write(
            "test_alpha.py",
            "import unittest\nclass A(unittest.TestCase):\n"
            "    def test_z(self): pass\n"
            "    def test_a(self): pass\n",
        )
        expected = [
            "test_alpha.A.test_a",
            "test_alpha.A.test_z",
            "test_beta.B.test_one",
            "test_beta.B.test_two",
        ]
        done = self.run_runner("-j", "2", "-v")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        ran_ids = sorted(
            line.split(" ... ", 1)[0]
            for line in done.stderr.splitlines()
            if " ... " in line
        )
        self.assertEqual(ran_ids, expected)
        self.assertIn("Ran 4 tests in ", done.stderr)

    def test_sharding_is_disjoint_complete_and_rejects_bad_specs(self):
        self.write(
            "test_many.py",
            "import unittest\nclass M(unittest.TestCase):\n"
            + "".join(f"    def test_{i:02d}(self): pass\n" for i in range(11)),
        )
        seen = []
        for k in range(1, 5):
            done = self.run_runner("-j", "2", "--shard", f"{k}/4", "-v")
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            ids = [
                line.split(" ... ", 1)[0]
                for line in done.stderr.splitlines()
                if " ... " in line
            ]
            seen.extend(ids)
        self.assertEqual(len(seen), 11)
        self.assertEqual(len(set(seen)), 11)
        self.assertEqual(sorted(seen), [f"test_many.M.test_{i:02d}" for i in range(11)])

        for bad in ("0/4", "5/4", "abc", "1/0", "1/2/3"):
            with self.subTest(shard=bad):
                done = self.run_runner("--shard", bad)
                self.assertNotEqual(done.returncode, 0)

    def test_stdout_noise_and_raw_fd1_do_not_break_protocol(self):
        self.write(
            "test_noisy.py",
            "import os, sys, unittest\n"
            "class N(unittest.TestCase):\n"
            "    def test_prints(self):\n"
            "        print('not json {broken')\n"
            "        sys.stdout.flush()\n"
            "        os.write(1, b'raw fd noise\\n')\n"
            "        self.assertTrue(True)\n",
        )
        done = self.run_runner("-j", "2", "-v")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("test_noisy.N.test_prints ... ok", done.stderr)
        self.assertIn("Ran 1 test in ", done.stderr)

    def test_preserves_failure_error_subtest_unexpected_success_and_skip(self):
        self.write(
            "test_fail.py",
            "import unittest\nclass F(unittest.TestCase):\n"
            "    def test_assertion(self): self.assertEqual(1, 2)\n",
        )
        done = self.run_runner("-j", "1")
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("FAIL: test_assertion (test_fail.F.test_assertion)", done.stderr)
        self.assertIn("AssertionError", done.stderr)

        (self.dir / "test_fail.py").unlink()
        self.write(
            "test_err.py",
            "import unittest\nclass E(unittest.TestCase):\n"
            "    def test_boom(self): raise RuntimeError('kaboom')\n",
        )
        done = self.run_runner("-j", "1")
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("ERROR: test_boom (test_err.E.test_boom)", done.stderr)
        self.assertIn("kaboom", done.stderr)

        (self.dir / "test_err.py").unlink()
        self.write(
            "test_sub.py",
            "import unittest\nclass S(unittest.TestCase):\n"
            "    def test_sub(self):\n"
            "        for x in (1, 2):\n"
            "            with self.subTest(x=x):\n"
            "                self.assertEqual(x, 1)\n",
        )
        done = self.run_runner("-j", "1")
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("FAIL: test_sub (test_sub.S.test_sub) (x=2)", done.stderr)

        (self.dir / "test_sub.py").unlink()
        self.write(
            "test_xpass.py",
            "import unittest\nclass X(unittest.TestCase):\n"
            "    @unittest.expectedFailure\n"
            "    def test_unexpected(self): self.assertTrue(True)\n",
        )
        done = self.run_runner("-j", "1")
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("unexpected successes=1", done.stderr)

        (self.dir / "test_xpass.py").unlink()
        self.write(
            "test_ok_modes.py",
            "import unittest\nclass O(unittest.TestCase):\n"
            "    @unittest.skip('later')\n"
            "    def test_skip(self): self.fail('nope')\n"
            "    @unittest.expectedFailure\n"
            "    def test_xfail(self): self.fail('expected')\n",
        )
        done = self.run_runner("-j", "1", "-v")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("skipped=1", done.stderr)
        self.assertIn("expected failures=1", done.stderr)

    def test_import_error_fails_on_every_shard(self):
        self.write("test_good.py", "import unittest\nclass G(unittest.TestCase):\n    def test_ok(self): pass\n")
        self.write("test_broken.py", "raise SyntaxError('broken import')\n")
        for k in range(1, 3):
            with self.subTest(shard=k):
                done = self.run_runner("-j", "1", "--shard", f"{k}/2")
                self.assertNotEqual(done.returncode, 0)
                self.assertIn("test_broken", done.stderr)

    def test_crashing_worker_fails_with_output(self):
        self.write(
            "test_crash.py",
            "import os, sys, unittest\n"
            "class C(unittest.TestCase):\n"
            "    def test_die(self):\n"
            "        sys.stderr.write('fatal worker crash\\n')\n"
            "        sys.stderr.flush()\n"
            "        os._exit(2)\n",
        )
        done = self.run_runner("-j", "1")
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("fatal worker crash", done.stderr)

    def test_worker_preserves_isolated_mode_and_dont_write_bytecode(self):
        self.write(
            "test_flags.py",
            "import os, sys, unittest\n"
            "class Flags(unittest.TestCase):\n"
            "    def test_env(self):\n"
            "        self.assertEqual(sys.flags.isolated, 1)\n"
            "        self.assertTrue(sys.dont_write_bytecode)\n"
            "        self.assertEqual(os.environ.get('PYTHONDONTWRITEBYTECODE'), '1')\n",
        )
        done = self.run_runner("-j", "1")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    def test_multiple_patterns_deduplicate_ids(self):
        self.write("test_dup.py", "import unittest\nclass D(unittest.TestCase):\n    def test_one(self): pass\n")
        done = self.run_runner("-p", "test_*.py", "-p", "test_dup.py", "-j", "2", "-v")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("Ran 1 test in ", done.stderr)

    def test_worker_startup_failure_fails_instead_of_reporting_ok(self):
        self.write("test_good.py", "import unittest\nclass G(unittest.TestCase):\n    def test_ok(self): pass\n")
        for target in ("os.pipe", "subprocess.Popen"):
            with self.subTest(target=target):
                err = StringIO()
                with mock.patch(target, side_effect=OSError(24, "Too many open files")), redirect_stderr(err):
                    rc = parallel.main(["-s", str(self.dir), "-j", "1"])
                self.assertNotEqual(rc, 0, err.getvalue())
                self.assertIn("ERROR", err.getvalue())
                self.assertIn("FAILED", err.getvalue())
                self.assertNotIn("\nOK\n", err.getvalue())

        def limit_fds():
            resource.setrlimit(resource.RLIMIT_NOFILE, (9, 9))

        done = subprocess.run(
            [sys.executable, "-I", str(RUNNER), "-s", str(self.dir), "-j", "1"],
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
            capture_output=True,
            text=True,
            check=False,
            preexec_fn=limit_fds,
        )
        self.assertNotEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("ERROR", done.stderr)
        self.assertIn("FAILED", done.stderr)
        self.assertNotIn("\nOK\n", done.stderr)


if __name__ == "__main__":
    unittest.main()

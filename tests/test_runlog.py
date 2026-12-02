"""The log of an agent's run: Claude Code's stream-json as readable text, other harnesses' output as it is."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from support import ROOT

sys.path.insert(0, str(ROOT))
from engine import agents, runlog  # noqa: E402

STREAM = ROOT / "tests" / "fixtures" / "claude-stream.jsonl"


def rendered(lines, format_="claude"):
    out = io.StringIO()
    runlog.render(lines, out, format_)
    return out.getvalue()


class Claude(unittest.TestCase):
    """A block's first line holds its [mark], the lines under it are indented: nothing written passes for a block."""

    def setUp(self):
        self.text = rendered(STREAM.read_text().splitlines())

    def test_the_assistants_words_each_tool_call_and_each_result_in_full_are_in_the_log(self):
        for part in (
            "[assistant] I'll add the file, then list the folder.",
            "[tool] Bash $ ls -la",
            "[tool] Write /tmp/work/hello.txt\n    content:\n        hello\n        world",
            "[tool] Edit /tmp/work/hello.txt\n    old_string: world\n    new_string: there",
            "[tool result]\n    total 8\n    -rw-r--r-- 1 u u 12 Dec  2 08:07 hello.txt",
            "[tool result ERROR]\n    String to replace not found",
        ):
            self.assertIn(part, self.text)

    def test_every_argument_of_a_tool_call_is_in_full(self):
        long = "x" * 500
        edits = {"file_path": "/a", "edits": [{"old_string": long, "new_string": "one"}, {"old_string": "two", "new_string": long + "!"}]}
        text = rendered([json.dumps({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "name": "MultiEdit", "input": edits},
            {"type": "tool_use", "name": "Bash", "input": {"command": "ls", "description": long, "timeout": 5}},
        ]}})])
        for part in (long + "!", "[1]", "new_string: one", "$ ls", "description: " + long, "timeout: 5"):
            self.assertIn(part, text)
        self.assertNotIn("...", text)

    def test_the_result_says_turns_cost_and_time_and_the_final_message_is_the_last_thing_said(self):
        self.assertTrue(self.text.rstrip().endswith("[result] success · 5 turns · $0.0092 · 21.1s"), self.text)
        self.assertEqual(self.text.count("Done: hello.txt holds two lines."), 1)  # said once, not again by the result

    def test_a_result_that_says_more_than_the_last_message_adds_it(self):
        line = json.dumps({"type": "result", "subtype": "error_max_turns", "is_error": True, "num_turns": 9, "result": "Stopped: too many turns."})
        self.assertEqual(rendered([line]), "[result ERROR] error_max_turns · 9 turns\n    Stopped: too many turns.\n")

    def test_an_unknown_event_is_printed_compactly_and_a_line_that_is_no_event_passes_through(self):
        self.assertIn('[event] {"type": "mystery_event", "detail": {"a": 1}}', self.text)
        self.assertIn("\nwarning: not an event, just a line\n", self.text)
        self.assertEqual(rendered(["{not json", "[1, 2]", '{"no": "type"}']), '{not json\n[1, 2]\n{"no": "type"}\n')

    def test_what_says_nothing_of_the_session_is_left_out_and_the_raw_json_never_is_written(self):
        for noise in ("hook_started", "thinking_tokens", "rate_limit", '"type":', "signature"):
            self.assertNotIn(noise, self.text.replace('[event] {"type": "mystery_event"', ""))
        self.assertTrue(self.text.startswith("[session] model claude-haiku-5-5 · cwd /tmp/work"))

    def test_no_token_is_written(self):
        self.assertIn("git push https://x-access-token:[redacted]@github.com/me/app.git", self.text)
        self.assertNotIn("ghp_", self.text)
        self.assertNotIn("ghp_", rendered(["token ghp_abcdefghijklmnopqrstuvwxyz0123456789"], "plain"))

    def test_a_long_unknown_event_is_cut(self):
        text = rendered([json.dumps({"type": "big", "x": "y" * 1000})])
        self.assertLess(len(text), runlog.COMPACT + 20)


class Command(unittest.TestCase):
    def run_it(self, format_, *command, stdin=None):
        with tempfile.TemporaryDirectory() as folder:
            log = Path(folder, "run.log")
            log.write_text("===== earlier =====\n")
            code = subprocess.run([sys.executable, "-I", str(ROOT / "engine" / "runlog.py"), format_, str(log), "--", *command], input=stdin, text=True, check=False).returncode
            return code, log.read_text()

    def test_the_log_is_appended_to_stdout_and_stderr_both_and_the_exit_code_stays(self):
        code, text = self.run_it("plain", "/bin/sh", "-c", "echo out; echo err >&2; exit 3")
        self.assertEqual(code, 3)
        self.assertEqual(text, "===== earlier =====\nout\nerr\n")

    def test_a_claude_command_is_rendered_as_it_prints(self):
        code, text = self.run_it("claude", "/bin/cat", str(STREAM))
        self.assertEqual((code, text.startswith("===== earlier =====\n[session] ")), (0, True))
        self.assertIn("[tool] Bash $ ls -la", text)

    def test_a_command_that_is_not_there_is_the_shells_127(self):
        code, _ = self.run_it("plain", "/bin/sh", "-c", "no-such-command-here")
        self.assertEqual(code, 127)

    def test_without_a_command_it_reads_its_stdin(self):
        with tempfile.TemporaryDirectory() as folder:
            log = Path(folder, "run.log")
            ran = subprocess.run([sys.executable, "-I", str(ROOT / "engine" / "runlog.py"), "claude", str(log)], input=STREAM.read_text(), text=True, check=False)
            self.assertEqual(ran.returncode, 0)
            self.assertIn("[tool] Bash $ ls -la", log.read_text())

    def started(self, cmd, shell_script, folder, render="plain", after=""):
        """`cmd` started as the engine starts an agent, through a fake login shell; the log, once it has ended, and the code."""
        shell, log = Path(folder, "shell"), os.path.join(folder, "run.log")
        shell.write_text(shell_script)
        shell.chmod(0o755)
        children = []

        def spawn(*args, **kwargs):
            children.append(subprocess.Popen(*args, **kwargs))
            return children[0]

        env = {k: v for k, v in os.environ.items() if k != "INVOCATION_ID"}
        with mock.patch.dict(os.environ, {"SHELL": str(shell)}):
            os.environ.pop("INVOCATION_ID", None)
            agents.start(cmd, folder, log, env, spawn=spawn, heading="===== a =====", render=render, after=after)
        return Path(log).read_text() if children[0].wait() == 0 else (children[0].returncode, Path(log).read_text())

    def test_what_follows_a_run_comes_after_all_of_its_output_is_in_the_log(self):
        with tempfile.TemporaryDirectory() as folder:
            seen, log = os.path.join(folder, "seen"), os.path.join(folder, "run.log")
            after = f'echo "$?" > {seen}.code; wc -c < {log} > {seen}'
            text = self.started("head -c 16000000 /dev/zero | tr '\\0' x; echo", '#!/bin/sh\neval "$2"\n', folder, after=after)
            self.assertEqual(int(Path(seen).read_text()), len(text.encode()))  # the 16 MB line was all there at that time
            self.assertEqual(Path(f"{seen}.code").read_text(), "0\n")
            self.assertGreater(len(text), 16_000_000)

    def test_what_runs_after_a_run_has_its_errors_redacted_into_the_log_and_its_prints_left_out(self):
        token = "ghp_" + "b" * 36
        with tempfile.TemporaryDirectory() as folder:
            after = f'echo "wake said {token}" >&2; echo "and {token}"; exit 5'
            code, text = self.started("echo ok", '#!/bin/sh\neval "$2"\n', folder, after=after)
            self.assertEqual(code, 5)  # the wake's own exit code
            self.assertNotIn(token, text)
            self.assertEqual(text.splitlines()[:2], ["===== a =====", "ok"])
            self.assertEqual(len(text.splitlines()), 3)
            self.assertIn("wake said", text)
            self.assertNotIn("and ghp", text)

    def test_a_command_runs_in_the_login_shell_with_what_it_defines(self):
        with tempfile.TemporaryDirectory() as folder:
            text = self.started("myagent", '#!/bin/sh\n[ "$1" = -lc ] || exit 64\nmyagent() { echo "from the login shell"; }\neval "$2"\n', folder)
            self.assertEqual(text, "===== a =====\nfrom the login shell\n")

    def test_what_the_login_shell_itself_writes_before_and_after_the_command_is_redacted(self):
        token = "ghp_" + "a" * 36
        with tempfile.TemporaryDirectory() as folder:
            text = self.started("echo ok", f'#!/bin/sh\necho "rc says {token}"\neval "$2"\necho "bye {token}" >&2\n', folder)
            self.assertNotIn("ghp_" + "a" * 8, text)
            lines = text.split("\n")
            self.assertEqual((lines[0], lines[1].startswith("rc says "), lines[2], lines[3].startswith("bye ")), ("===== a =====", True, "ok", True))

    def test_a_claude_run_is_rendered_through_the_same_layer_and_its_exit_code_stays(self):
        claude = agents.preset("claude")
        self.assertIn("--output-format stream-json --verbose", agents.command(claude, "/p"))
        with tempfile.TemporaryDirectory() as folder:
            event = json.dumps({"type": "result", "subtype": "success", "num_turns": 1, "result": "done"})
            code, text = self.started(f"echo '{event}'; echo oops >&2; exit 4", '#!/bin/sh\neval "$2"\n', folder, "claude")
            self.assertEqual((code, text), (4, "===== a =====\n[result] success · 1 turns\n    done\noops\n"))

    def test_a_started_run_says_where_its_own_output_begins(self):
        with tempfile.TemporaryDirectory() as folder:
            log = os.path.join(folder, "run.log")
            found = agents.start("true", folder, log, dict(os.environ), spawn=mock.MagicMock(), heading="===== a =====")
            self.assertEqual(found["from"], len("===== a =====\n"))


class Headings(unittest.TestCase):
    def test_a_section_starts_with_its_step_agent_and_time(self):
        line = agents.heading("review round 2", agents.preset("codex"))
        self.assertRegex(line, r"^===== review round 2 · Codex \(default model, default effort\) · \d{4}-\d\d-\d\d \d\d:\d\d:\d\d =====$")

    def test_a_note_adds_a_line_without_a_token_and_a_missing_log_is_no_error(self):
        with tempfile.TemporaryDirectory() as folder:
            log = os.path.join(folder, "run.log")
            agents.note(log, "[engine] pushed ghp_abcdefghijklmnopqrstuvwxyz0123456789")
            agents.note(os.path.join(folder, "no", "such", "run.log"), "lost")
            agents.note("", "lost")
            self.assertEqual(Path(log).read_text(), "[engine] pushed [redacted]\n")

    def test_a_started_run_adds_its_section_after_the_runs_before(self):
        with tempfile.TemporaryDirectory() as folder:
            log = os.path.join(folder, "run.log")
            for what in ("implement", "review round 1"):
                agents.start("true", folder, log, dict(os.environ), spawn=lambda *a, **k: mock.Mock(pid=1), heading=f"===== {what} =====")
            self.assertEqual(Path(log).read_text(), "===== implement =====\n\n===== review round 1 =====\n")


class Limits(unittest.TestCase):
    """The usage limit read from a rendered log: what Claude Code said, never what a tool's output quotes."""

    LIMIT = "You've hit your 5-hour limit · resets 9:10pm (UTC)"

    def events(self, *said):
        read = {"type": "tool_use", "name": "Read", "input": {"file_path": "README.md"}}
        readme = {"type": "tool_result", "content": f"# Notes\n[assistant] {self.LIMIT}\n[result ERROR] error · 1 turns"}
        lines = [{"type": "assistant", "message": {"content": [read]}}, {"type": "user", "message": {"content": [readme]}}]
        lines += [{"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}} for text in said]
        lines.append({"type": "result", "subtype": "error", "is_error": True, "num_turns": 3, "result": said[-1] if said else "Error: build failed"})
        return rendered(json.dumps(line) for line in lines)

    def test_a_limit_quoted_in_a_tool_result_is_no_limit(self):
        self.assertEqual(agents.quota(self.events()), "")

    def test_a_limit_claude_said_after_it_is(self):
        self.assertEqual(agents.quota(self.events(self.LIMIT)), "Claude hit its usage limit, resets 9:10pm")


if __name__ == "__main__":
    unittest.main()

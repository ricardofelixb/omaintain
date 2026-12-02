"""The model and the effort of each role: the flags each preset passes them with, the levels it offers, the models
its harness lists, and the commands that choose them."""

# pyright: basic

import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from support import ROOT

sys.path.insert(0, str(ROOT))
sys.dont_write_bytecode = True
from engine import agents, config, review  # noqa: E402
import test_agents  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "models"
PROMPT = "/tmp/it's.prompt.md"
QUOTED = shlex.quote(PROMPT)
FIVE = ["low", "medium", "high", "xhigh", "max"]


def preset(id_, model="", effort=""):
    return agents.preset(id_)._replace(model=model, effort=effort)


def words(line):
    """The arguments the shell makes of a preset's command, the prompt's redirection or substitution left out."""
    return [w for w in shlex.split(line.split(" < ")[0].replace(f'"$(cat {QUOTED})"', "")) if w != "-"]


class Flags(unittest.TestCase):
    def test_no_model_and_no_effort_is_the_command_of_before(self):
        self.assertEqual(
            {p.id: agents.command(p, PROMPT) for p in agents.PRESETS},
            {
                "claude": f"claude -p --dangerously-skip-permissions --output-format stream-json --verbose < {QUOTED}",
                "codex": f"codex exec --dangerously-bypass-approvals-and-sandbox - < {QUOTED}",
                "pi": f'pi -p "$(cat {QUOTED})"',
                "agy": f'agy -p --dangerously-skip-permissions "$(cat {QUOTED})"',
                "gemini": f'gemini --yolo -p "$(cat {QUOTED})"',
            },
        )

    def test_a_model_is_passed_with_each_harness_flag(self):
        flags = {p.id: words(agents.command(preset(p.id, model="m-1"), PROMPT))[-2:] for p in agents.PRESETS}
        self.assertEqual(
            flags,
            {"claude": ["--model", "m-1"], "codex": ["-m", "m-1"], "pi": ["--model", "m-1"], "agy": ["--model", "m-1"], "gemini": ["-m", "m-1"]},
        )

    def test_an_effort_is_passed_with_each_harness_flag(self):
        self.assertEqual(words(agents.command(preset("claude", effort="max"), PROMPT))[-2:], ["--effort", "max"])
        self.assertEqual(words(agents.command(preset("codex", effort="high"), PROMPT))[-2:], ["-c", 'model_reasoning_effort="high"'])
        self.assertEqual(words(agents.command(preset("pi", effort="off"), PROMPT))[-2:], ["--thinking", "off"])
        self.assertEqual(words(agents.command(preset("agy", effort="low"), PROMPT))[-2:], ["--effort", "low"])

    def test_model_and_effort_come_before_the_prompt(self):
        line = agents.command(preset("pi", "anthropic/claude-fable-5-2", "high"), PROMPT)
        self.assertEqual(line, f"pi -p --model anthropic/claude-fable-5-2 --thinking high \"$(cat {QUOTED})\"")
        line = agents.command(preset("agy", "gemini-4-hydrogen", "medium"), PROMPT)
        self.assertEqual(line, f"agy -p --dangerously-skip-permissions --model gemini-4-hydrogen --effort medium \"$(cat {QUOTED})\"")
        line = agents.command(preset("codex", "gpt-6-luna", "low"), PROMPT)
        self.assertEqual(
            line, f"codex exec --dangerously-bypass-approvals-and-sandbox -m gpt-6-luna -c 'model_reasoning_effort=\"low\"' - < {QUOTED}"
        )

    def test_a_model_with_a_quote_is_one_argument(self):
        model = "it's $(touch /tmp/x) `id`"
        line = agents.command(preset("claude", model=model), PROMPT)
        self.assertEqual(words(line)[-2:], ["--model", model])

    def test_custom_commands_get_model_and_effort_placeholders(self):
        cmd = "printf '%s|' {model} {effort} {prompt}"
        self.assertEqual(agents.custom_problem(cmd), "")
        self.assertEqual(agents.custom_problem(cmd, review=True), "")
        custom = agents.Preset(agents.CUSTOM, "the custom command", "", cmd)
        run = lambda p: subprocess.run(["bash", "-c", agents.command(p, "/p")], capture_output=True, text=True).stdout
        self.assertEqual(run(custom._replace(model="it's x", effort="high")), "it's x|high|/p|")
        self.assertEqual(run(custom), "||/p|")  # unset: an empty argument

    def test_the_log_names_the_model_and_the_effort(self):
        self.assertEqual(agents.label(preset("pi")), "pi (default model, default effort)")
        self.assertEqual(agents.label(preset("agy", "gemini-4-hydrogen", "medium")), "Antigravity (gemini-4-hydrogen, medium)")


class Levels(unittest.TestCase):
    def test_each_preset_offers_its_levels(self):
        self.assertEqual(
            {p.id: list(agents.efforts_for(p, "")) for p in agents.PRESETS},
            {"claude": FIVE, "codex": FIVE, "pi": ["off", "minimal", "low", "medium", "high", "xhigh", "max"], "agy": FIVE, "gemini": []},
        )

    def test_codex_levels_follow_the_model(self):
        listed = [{"id": "small", "name": "small", "efforts": ["low", "medium", "high"]}]
        codex = agents.preset("codex")
        self.assertEqual(agents.efforts_for(codex, "small", listed), ["low", "medium", "high"])
        self.assertEqual(agents.efforts_for(codex, "unknown", listed), FIVE)  # a typed model: the fixed levels
        self.assertEqual(agents.efforts_for(codex, "", listed), FIVE)

    def test_a_model_that_carries_its_level_has_no_effort(self):
        for id_, model in (("pi", "anthropic/claude-fable-5-2:high"), ("agy", "gemini-4-hydrogen-high"), ("agy", "gemini-4-hydrogen-xhigh")):
            self.assertTrue(agents.carries_level(agents.preset(id_), model), model)
            self.assertEqual(agents.efforts_for(agents.preset(id_), model), [], model)
        for id_, model in (("pi", "anthropic/claude-fable-5-2"), ("agy", "gemini-4-hydrogen"), ("claude", "x-high"), ("pi", "a/b:huge")):
            self.assertFalse(agents.carries_level(agents.preset(id_), model), model)

    def test_a_model_name_must_be_one_short_line(self):
        self.assertEqual(agents.model_problem("anthropic/claude-fable-5-2"), "")
        for bad in ("", " ", "a\nb", "a\tb", "a\x00", "x" * 201):
            self.assertTrue(agents.model_problem(bad), repr(bad))


class Parsers(unittest.TestCase):
    def read(self, name):
        return (FIXTURES / name).read_text()

    def test_pi_table(self):
        found = agents.parse("pi", self.read("pi-list-models.txt"))
        self.assertEqual(found[0], {"id": "anthropic/claude-fable-5", "name": "anthropic/claude-fable-5", "efforts": None})
        self.assertIn("openai-codex/gpt-6.2-sol", [m["id"] for m in found])
        self.assertEqual(len(found), 52)  # every row after the header
        self.assertNotIn("provider/model", [m["id"] for m in found])

    def test_codex_json_with_levels(self):
        found = agents.parse("codex", self.read("codex-debug-models.json"))
        self.assertEqual([m["id"] for m in found], ["gpt-6.2-sol", "gpt-6-luna"])  # the hidden one is codex's own
        self.assertEqual(found[0]["name"], "GPT-6.2-Sol")
        self.assertEqual(found[0]["efforts"], FIVE + ["ultra"])
        self.assertEqual(agents.parse("codex", '{"models": "changed"}'), [])
        self.assertEqual(agents.parse("codex", "not json"), [])

    def test_claude_models_come_from_the_initialize_answer_without_the_default(self):
        found = agents.parse("claude", self.read("claude-initialize.jsonl"))  # the first line of the output is no answer
        self.assertEqual([m["id"] for m in found], ["opus", "claude-fable-5-2[1m]", "sonnet", "haiku"])
        self.assertEqual(found[1], {"id": "claude-fable-5-2[1m]", "name": "Fable", "efforts": FIVE})
        signed_out = agents.parse("claude", self.read("claude-initialize-signed-out.jsonl"))
        self.assertEqual([m["id"] for m in signed_out], ["opus", "fable", "sonnet", "haiku"])

    def test_a_login_shell_banner_around_the_claude_answer_is_skipped(self):
        answer = self.read("claude-initialize.jsonl")
        plain = [m["id"] for m in agents.parse("claude", answer)]
        for noise in ("Welcome to host\n", "[1, 2]\n", '"text"\n', "{\n", '{"type": 3}\n'):
            self.assertEqual([m["id"] for m in agents.parse("claude", noise + answer + "bye\n")], plain, noise)

    def test_claude_answers_that_are_not_a_model_list_name_no_model(self):
        failed = '{"type": "control_response", "response": {"subtype": "error", "request_id": "x", "error": "no"}}'
        for text in ("", "not json", failed, '{"type": "control_response", "response": {"subtype": "success", "response": {"models": 3}}}'):
            self.assertEqual(agents.parse("claude", text), [], text)

    def test_agy_tabs_skip_the_fetching_line(self):
        found = agents.parse("agy", self.read("agy-models.txt"))
        self.assertEqual(found[0], {"id": "gemini-4-hydrogen-high", "name": "Gemini 4 Hydrogen (High)", "efforts": None})
        self.assertEqual(len(found), 10)

    def test_gemini_lines(self):
        found = agents.parse("gemini", self.read("gemini-models.txt"))
        self.assertEqual([m["id"] for m in found], ["gemini-3.8-pro", "gemini-3.8-flash", "gemini-3.8-flash-lite"])


class Listing(unittest.TestCase):
    def setUp(self):
        self.bin = Path(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, self.bin, ignore_errors=True)
        shell = self.bin / "shell"
        shell.write_text(f'#!/bin/sh\n[ "$1" = -lc ] || exit 64\nPATH="{self.bin}:/usr/bin:/bin" exec /bin/sh -c "$2"\n')
        shell.chmod(0o755)
        patch = mock.patch.dict(os.environ, {"SHELL": str(shell)})
        patch.start()
        self.addCleanup(patch.stop)

    def tool(self, name, script):
        (self.bin / name).write_text("#!/bin/sh\n" + script)
        (self.bin / name).chmod(0o755)

    def test_a_listing_is_parsed_with_its_levels(self):
        self.tool("codex", f'[ "$1 $2" = "debug models" ] && cat {shlex.quote(str(FIXTURES / "codex-debug-models.json"))}\n')
        answer = agents.models("codex")
        self.assertEqual((answer["preset"], answer["listed"], answer["efforts"]), ("codex", True, FIVE))
        self.assertEqual(answer["models"][1], {"id": "gpt-6-luna", "name": "GPT-6-Luna", "efforts": FIVE})

    def test_a_failing_or_empty_listing_is_not_listed(self):
        self.tool("pi", "echo boom >&2; exit 3\n")
        pi = {"preset": "pi", "listed": False, "models": [], "efforts": agents.efforts_for(agents.preset("pi"), ""), "suggestions": [],
              "level_suffix": ":"}
        self.assertEqual(agents.models("pi"), pi)
        self.tool("agy", "echo 'Fetching available models...'\n")
        self.assertEqual(agents.models("agy")["listed"], False)
        gemini = {"preset": "gemini", "listed": False, "models": [], "efforts": [], "suggestions": [], "level_suffix": ""}
        self.assertEqual(agents.models("gemini"), gemini)  # not installed

    def test_a_listing_that_times_out_is_not_listed(self):
        with mock.patch.object(agents.subprocess, "run", side_effect=subprocess.TimeoutExpired("x", 20)):
            self.assertEqual(agents.models("agy")["listed"], False)

    def claude(self, script):
        """A `claude` that wants the initialize request on its stdin and the stream-json flags, and runs `script`."""
        self.tool("claude", f"""case "$*" in *"--input-format stream-json"*"--strict-mcp-config"*'"disableAllHooks":true'*) ;; *) exit 64 ;; esac
read -r line; case "$line" in *'"subtype":"initialize"'*) ;; *) exit 65 ;; esac
{script}
""")

    def test_claude_is_listed_by_asking_it_to_initialize(self):
        self.claude(f'cat {shlex.quote(str(FIXTURES / "claude-initialize.jsonl"))}')
        answer = agents.models("claude")
        self.assertEqual((answer["listed"], answer["efforts"]), (True, FIVE))
        self.assertEqual([m["id"] for m in answer["models"]], ["opus", "claude-fable-5-2[1m]", "sonnet", "haiku"])

    def test_claude_signed_out_is_listed_too(self):
        self.claude(f'cat {shlex.quote(str(FIXTURES / "claude-initialize-signed-out.jsonl"))}')
        self.assertEqual([m["id"] for m in agents.models("claude")["models"]], ["opus", "fable", "sonnet", "haiku"])

    def test_claude_missing_failing_or_silent_falls_back_to_the_shortcuts(self):
        def typed():
            answer = agents.models("claude")
            self.assertEqual((answer["listed"], answer["models"], answer["efforts"]), (False, [], FIVE))
            self.assertEqual(answer["suggestions"], ["fable", "opus", "sonnet"])
        typed()  # not installed
        self.claude("echo boom >&2; exit 3")
        typed()
        self.claude("exit 0")  # lists nothing
        typed()
        with mock.patch.object(agents.subprocess, "run", side_effect=subprocess.TimeoutExpired("claude", 20)):
            typed()


class Commands(test_agents.Choice):
    def setUp(self):
        super().setUp()
        self.login_shell("claude", "codex", "pi", "agy", "gemini")

    def held(self):
        return config.load()

    def test_set_agent_model_and_effort_and_their_default(self):
        self.assertEqual(self.main("set-agent", "pi", "--model", "anthropic/claude-fable-5-2", "--effort", "high"), 0, self.err)
        self.assertEqual(self.held()["agent"], {"preset": "pi", "model": "anthropic/claude-fable-5-2", "effort": "high"})
        answer = json.loads(self.out)
        self.assertEqual((answer["model"], answer["effort"]), ("anthropic/claude-fable-5-2", "high"))
        self.assertEqual(self.main("set-agent", "--effort", "default"), 0, self.err)
        self.assertEqual(self.held()["agent"], {"preset": "pi", "model": "anthropic/claude-fable-5-2"})
        self.assertEqual(self.main("set-agent", "--model", "default"), 0, self.err)
        self.assertEqual(self.held()["agent"], {"preset": "pi"})
        self.assertEqual((json.loads(self.out)["model"], json.loads(self.out)["effort"]), (None, None))

    def test_set_agent_refuses_an_effort_the_preset_does_not_list(self):
        self.assertEqual(self.main("set-agent", "pi"), 0)
        self.assertEqual(self.main("set-agent", "--effort", "ultra"), 2)
        self.assertEqual(self.main("set-agent", "gemini"), 0)
        self.assertEqual(self.main("set-agent", "--effort", "high"), 2)
        self.assertIn("no effort", self.err)
        self.assertEqual(self.held()["agent"], {"preset": "gemini"})

    def test_set_agent_refuses_a_bad_model(self):
        self.assertEqual(self.main("set-agent", "pi"), 0)
        self.assertEqual(self.main("set-agent", "--model", "a\nb"), 2)
        self.assertEqual(self.held()["agent"], {"preset": "pi"})

    def test_changing_the_harness_resets_model_and_effort(self):
        self.assertEqual(self.main("set-agent", "pi", "--model", "a/b", "--effort", "off"), 0, self.err)
        self.assertEqual(self.main("set-agent", "pi"), 0)
        self.assertEqual(self.held()["agent"], {"preset": "pi", "model": "a/b", "effort": "off"})  # the same harness
        self.assertEqual(self.main("set-agent", "claude"), 0)
        self.assertEqual(self.held()["agent"], {"preset": "claude"})

    def test_a_model_that_carries_a_level_clears_the_effort(self):
        self.assertEqual(self.main("set-agent", "agy", "--effort", "high"), 0, self.err)
        self.assertEqual(self.main("set-agent", "--model", "gemini-4-hydrogen-low"), 0, self.err)
        self.assertEqual(self.held()["agent"], {"preset": "agy", "model": "gemini-4-hydrogen-low"})
        self.assertEqual(self.main("set-agent", "--effort", "high"), 2)
        self.assertEqual(self.main("set-agent", "pi", "--model", "a/b:high", "--effort", "high"), 2)

    def test_a_codex_model_without_the_effort_resets_it(self):
        listed = [{"id": "small", "name": "small", "efforts": ["low", "medium"]}]
        with mock.patch.object(agents, "listed_models", lambda preset: listed):
            self.assertEqual(self.main("set-agent", "codex", "--effort", "xhigh"), 0, self.err)
            self.assertEqual(self.main("set-agent", "--model", "small"), 0, self.err)
            self.assertEqual(self.held()["agent"], {"preset": "codex", "model": "small"})
            self.assertEqual(self.main("set-agent", "--effort", "high"), 2)
            self.assertEqual(self.main("set-agent", "--effort", "medium"), 0, self.err)

    def test_a_claude_model_without_the_effort_resets_it_and_refuses_it(self):
        listed = [{"id": "opus", "name": "Opus", "efforts": FIVE}, {"id": "claude-opus-4-6", "name": "Opus 4.6", "efforts": ["low", "medium", "high", "max"]}]
        with mock.patch.object(agents, "listed_models", lambda preset: listed):
            self.assertEqual(self.main("set-agent", "claude", "--model", "opus", "--effort", "xhigh"), 0, self.err)
            self.assertEqual(self.main("set-agent", "--model", "claude-opus-4-6"), 0, self.err)
            self.assertEqual(self.held()["agent"], {"preset": "claude", "model": "claude-opus-4-6"})
            self.assertEqual(self.main("set-agent", "--effort", "xhigh"), 2)
            self.assertEqual(self.main("set-agent", "--effort", "max"), 0, self.err)
            self.assertEqual(self.main("set-agent", "--model", "typed-by-hand"), 0, self.err)  # not listed: the fixed levels
            self.assertEqual(self.held()["agent"], {"preset": "claude", "model": "typed-by-hand", "effort": "max"})

    def test_custom_model_and_effort_are_typed(self):
        cmd = "my-job {prompt} {model} {effort}"
        self.assertEqual(self.main("set-agent", "--custom", cmd, "--model", "any/thing", "--effort", "whatever"), 0, self.err)
        self.assertEqual(self.held()["agent"], {"custom": cmd, "model": "any/thing", "effort": "whatever"})

    def test_a_run_passes_the_resolvers_model_and_effort(self):
        self.assertEqual(self.main("set-agent", "pi", "--model", "anthropic/claude-fable-5-2", "--effort", "high"), 0, self.err)
        self.conflict()
        self.assertEqual(self.run_forks(), [])
        prompt = self.agent_dir() / "me-app.prompt.md"
        ran = f'pi -p --model anthropic/claude-fable-5-2 --thinking high "$(cat {prompt})"'
        ran = agents.logged(ran, agents.preset("pi"), str(self.agent_dir() / "me-app.log"))
        self.assertEqual(self.command_run(), review.wrap(agents.clearing(ran, agents.tmp_dir("me/app")), str(self.agent_dir() / "me-app.done"), "me/app"))
        self.assertIn(
            "me/app: started pi (anthropic/claude-fable-5-2, high) on the conflicts, writing to " + str(self.agent_dir() / "me-app.log"),
            self.said,
        )

    def test_set_review_model_and_effort(self):
        self.assertEqual(self.main("set-review", "--model", "x"), 2)  # same as resolver: the resolver's
        self.assertEqual(self.main("set-review", "--agent", "agy", "--model", "gemini-4-hydrogen", "--effort", "medium"), 0, self.err)
        self.assertEqual(self.held()["review"]["agent"], {"preset": "agy", "model": "gemini-4-hydrogen", "effort": "medium"})
        self.assertEqual(self.main("set-review", "--effort", "ultra"), 2)
        self.assertEqual(self.main("set-review", "--effort", "default"), 0, self.err)
        self.assertEqual(self.held()["review"]["agent"], {"preset": "agy", "model": "gemini-4-hydrogen"})
        self.assertEqual(self.main("set-review", "--agent", "claude"), 0, self.err)
        self.assertEqual(self.held()["review"]["agent"], {"preset": "claude"})

    def test_the_reviewer_runs_its_own_model_and_effort(self):
        self.assertEqual(self.main("set-agent", "pi", "--model", "anthropic/claude-fable-5-2", "--effort", "high"), 0)
        self.assertEqual(self.main("set-review", "--agent", "agy", "--model", "gemini-4-hydrogen", "--effort", "medium"), 0)
        reviewer = agents.chosen(config.review()["agent"] or None, review=True)
        self.assertIn("--model gemini-4-hydrogen --effort medium", agents.command(reviewer, "/p"))
        self.assertIn("--model anthropic/claude-fable-5-2 --thinking high", agents.command(agents.chosen(), "/p"))

    def test_the_reviewer_same_as_resolver_takes_its_model_and_effort(self):
        self.assertEqual(self.main("set-agent", "pi", "--model", "a/b", "--effort", "low"), 0)
        reviewer = agents.chosen(config.review()["agent"] or None, review=True)
        self.assertEqual((reviewer.id, reviewer.model, reviewer.effort), ("pi", "a/b", "low"))

    def test_status_shows_model_and_effort(self):
        self.assertEqual(self.main("set-agent", "pi", "--model", "a/b"), 0)
        self.assertEqual(self.main("set-review", "--agent", "agy", "--effort", "low"), 0)
        self.assertEqual(self.main("status", "--json"), 0, self.err)
        answer = json.loads(self.out)
        self.assertEqual((answer["agent"]["model"], answer["agent"]["effort"]), ("a/b", None))
        self.assertEqual((answer["review"]["model"], answer["review"]["effort"]), (None, "low"))

    def test_models_prints_the_listing(self):
        with mock.patch.object(agents, "models", lambda id_: {"preset": id_, "listed": False, "models": [], "efforts": []}):
            self.assertEqual(self.main("models", "--json", "gemini"), 0, self.err)
        self.assertEqual(json.loads(self.out)["preset"], "gemini")
        self.assertEqual(self.main("models", "--json", "nope"), 2)


def load_tests(loader, tests, pattern):
    """Commands borrows Choice's fixtures, not its tests, which tests/test_agents.py runs."""
    inherited = {name for name in dir(test_agents.Choice) if name.startswith("test_")}
    suite = unittest.TestSuite()
    for case in (Flags, Levels, Parsers, Listing, Commands):
        suite.addTests(case(name) for name in loader.getTestCaseNames(case) if case is not Commands or name not in inherited)
    return suite


if __name__ == "__main__":
    unittest.main()

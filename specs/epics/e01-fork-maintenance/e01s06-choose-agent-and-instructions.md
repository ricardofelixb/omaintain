# e01s06 — Choose the conflict agent and edit its instructions

## 1. Story

As a user, I pick which agent resolves my forks' conflicts from the harnesses installed on the runner, or type my own
command, switch the agent off for a fork I'd rather merge by hand, and edit or replace the instructions the agent
gets, so the maintenance works with the tools and rules I already use.

## 2. Type, risk, context

**type:** feat · **risk:** P1 (the custom command is a shell string the engine runs) · **context:** engine agent
config, panel agent settings · **repo:** this plugin's repo, `omarchy-fork-maintenance` · **stack:** stacks on e01s05

Expected size: about 330 changed lines without tests.

Accepted limits:

- One agent for all forks; the per fork choice is only on or off.
- The instructions are one file for all forks; a fork's own `AGENTS.md` or `docs/fork.md` is read by the agent as the
  instructions tell it, not merged in by the engine. The fork-maintenance conventions are e01s08's switch, appended
  after whichever instructions are in use.
- Editing the instructions opens the file in the user's editor on this machine; for a remote runner the file is
  copied there on save in e01s07.

## 3. Context

e01s05 starts the first installed preset with the shipped `prompts/fork-conflicts.md`. Owner decision 5: presets
for the installed harnesses, a custom command, and editable instructions; the owner keeps their orchestrate job
through the custom command, so nothing of it is in the plugin.

## 4. Zoom-out (existing modules)

- **`engine/agents.py`** (e01s05): preset table, `agents --json`, `start`. This story adds the chosen agent, the
  custom command and the instructions override.
- **`engine/config.py`** (e01s04): per fork `sync`, `merge`, `tags`. This story adds `agent` (default on) and the
  top-level `agent` choice.
- **`Panel.qml`** (e01s04): settings card and cadence section. This story adds the agent switch and an Agent section.

## 5. Requirements

#### ADDED: R1 Choice

`config.json` gains `agent`: `{"preset": "<id>"}` or `{"custom": "<command>"}`; absent means e01s05's first installed
preset. `set-agent <id>` accepts only an installed preset; `set-agent --custom '<command>'` accepts a non-empty
single-line command holding `{prompt}`. When the chosen preset is no longer installed at a run, the run warns
`<slug>: the chosen agent <id> is not installed` and claims nothing.

#### ADDED: R2 Custom command

The custom command runs through the login shell in the agent checkout, as presets do, with placeholders replaced by
shell-quoted values: `{prompt}` (prompt file), `{checkout}`, `{fork}` (slug), `{upstream}` (parent slug), `{branch}`
(`sync/upstream`), `{pr}` (draft PR number), `{files}` (conflicting files, space-separated). An unknown placeholder is
refused by `set-agent`. The README shows a custom command that wraps a preset in a sandbox.

#### ADDED: R3 Per fork switch

Each fork entry gains `agent` (default `true` on first switch-on; kept across off and on). With it off, a conflict is
not claimed: the run warns `<slug>: upstream sync conflicts in <files>: resolve them by hand (agent off)` and status
lists it with kind `conflict`.

#### ADDED: R4 Instructions override

When `$XDG_CONFIG_HOME/omarchy-fork-maintenance/fork-conflicts.md` exists, the prompt uses it instead of the shipped
`prompts/fork-conflicts.md`. `instructions edit` copies the shipped file there when it is missing and prints its
path; `instructions reset` removes it; `instructions show` prints the file in use and which one it is. An empty file
counts as missing.

#### ADDED: R5 Panel

- Settings card: a fourth switch, "Agent resolves conflicts".
- An Agent section: the installed presets as choices, each named with its harness, a "Custom command" choice with a
  text field and the placeholders listed under it, the current choice marked; no installed preset and no custom
  command shows "No agent installed: conflicts wait for you".
- "Edit instructions" runs `instructions edit` and opens the path with `omarchy-launch-editor`; "Reset to shipped"
  runs `instructions reset` after a confirm; a label says whether the shipped or the user's file is in use.

## 6. In scope

`engine/agents.py`, `engine/config.py`, `engine/sync.py`, `omarchy-fork-maintenance`, `Panel.qml`, `Service.qml`,
`Model.js`, `README.md`, `tests/test_agents.py`, `tests/test_settings.py`.

## 7. Out of scope

Per fork agents, prompt templating beyond the facts block, the agent's model or effort (that is the harness's own
setting or the custom command's).

## 8. Data and contracts

`config.json` version 1 gains `agent` and per fork `agent`; status gains top-level `agent` `{"chosen", "installed":
[...], "instructions": "shipped" | "user"}` and per fork `settings.agent`.

## 9. Design

The command is built as a list (`[$SHELL, -lc, text]`) with the placeholders substituted through `shlex.quote` into
the text before it is handed over, never through string formatting of untrusted values unquoted. Fork slugs, files
and the PR number come from GitHub and git, so they are quoted like any other value.

## 10. Security

security: high. The custom command is the user's own and runs as them, like a cron line they wrote; it is never read
from a fork or from GitHub. Placeholder values come from repos the user doesn't control (file names upstream chose):
each is shell-quoted, and a test feeds a file named `$(touch pwned)` and `a'b`.

## 11. Dependencies

`omarchy-launch-editor` [OK] (Omarchy ships it; the panel only runs on Omarchy).

## 12. Stack layer

Stacks on e01s05.

## 13. Steps

1. Failing tests: chosen preset used; uninstalled choice warns and claims nothing; custom command placeholders
   quoted, including hostile file names; unknown placeholder refused; agent off warns and claims nothing; override
   file used, empty override ignored, reset falls back → verify: `python3 -I -m unittest discover -s tests -p 'test_agents.py' -v` fails first.
2. Choice, custom command and override in `engine/agents.py`, `set-agent` and `instructions` → verify: `python3 -I -m unittest discover -s tests -p 'test_agents.py' -v`
3. Per fork `agent` setting in config and the claim path → verify: `python3 -I -m unittest discover -s tests -p 'test_settings.py' -v`
4. Panel agent switch, Agent section, edit and reset → verify: `tests/run.sh`
5. On this machine → verify: `./omarchy-fork-maintenance status --json | jq -e '.agent | has("chosen") and has("installed") and (.instructions == "shipped" or .instructions == "user")'`

## 14. Tests

`tests/test_agents.py` and `tests/test_settings.py` as steps 1 and 3.

## 15. Observability

`instructions show` and status say which instructions and which agent a run will use.

## 16. Performance

Detection runs one login shell per call of `agents --json`; the panel calls it when the Agent section opens.

## 17. Acceptance criteria

```gherkin
Scenario: Only installed harnesses are offered
  Given Claude Code and pi are installed on the runner and Codex is not
  When the user opens the Agent section
  Then it offers Claude Code, pi and Custom command

Scenario: A custom command gets quoted values
  Given the agent is the custom command "my-job --task {prompt} --files {files}"
  And upstream's conflicting file is named "a'b.md"
  When the engine claims the conflict
  Then my-job gets the prompt path and "a'b.md" as single arguments

Scenario: Agent off for a fork
  Given me/app has the agent switched off
  When its upstream merge conflicts
  Then nothing is claimed and status lists me/app with kind "conflict"

Scenario: Edited instructions reach the agent
  Given the user edited their instructions to add "Run make check"
  When the engine claims a conflict
  Then the prompt file holds "Run make check"
```

## 18. Verification Script

1. `tests/run.sh`
2. Pick pi in the Agent section; `jq .agent ~/.config/omarchy-fork-maintenance/config.json` shows `{"preset":"pi"}`.
3. Press "Edit instructions": the editor opens the user's copy; "Reset to shipped" removes it.

## 19. Risks

- A custom command that blocks on input hangs its own unit, not the run: it runs detached and its stdin is
  `/dev/null`.

## 20. Done when

All step verifies pass, and a plain shell command set as the custom command resolves and pushes a scratch conflict
in a throwaway local repo (bare repos, as the tests use; no real fork touched), its placeholders arriving quoted.
The plugin is plug and play with its own resolve and review loop, so its proof can't depend on the owner's
orchestrate setup.

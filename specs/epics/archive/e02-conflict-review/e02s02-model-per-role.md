# e02s02 — Choose the model and effort for the resolver and the reviewer

## 1. Story

As a user who picks the agents that resolve and review my forks' conflicts, I want to pick each role's model and its
effort or thinking level too, from what the detected harness offers, so the reviewer can be a different model family
from the resolver, a hard merge can get more thinking, and none of it needs a custom command.

## 2. Type, risk, context

**type:** feat · **risk:** P2 (a wrong model or level makes a run fail, which the loop already reports) ·
**context:** preset model and effort flags, model listing, settings, panel · **repo:**
`ricardofelixb/omarchy-fork-maintenance` · **stack:** stacks on e02s01

Expected size: about 350 changed lines without tests.

Accepted limits:

- Claude Code has no command that lists models (anthropics/claude-code#12612, open on 2026-11-29): its model is typed,
  with the aliases its `--help` names (`fable`, `opus`, `sonnet`) offered as suggestions.
- Codex's list and its per model effort levels come from `codex debug models`, a debugging command; when it fails or
  its JSON changes, Codex falls back to a typed model and the fixed levels of section 3.
- Gemini CLI lists models from v0.67.0 (`gemini models`, google-gemini/gemini-cli#29880); an older Gemini CLI gets a
  typed name. Gemini CLI has no effort or thinking flag on its command line (its docs on 2026-11-29 set thinking only
  through `modelConfigs` in `~/.gemini/settings.json`, which the plugin does not write), so it shows no effort field.
- Effort levels are each harness's fixed list from its `--help` on 2026-11-29, except Codex's per model list; a
  harness that adds or renames a level needs its row in `engine/agents.py` updated.
- A model or level that the harness rejects at run time is not caught beforehand: the run fails, and the loop of
  e02s01 shows it as needing the user, with the log.
- Model lists are fetched when the panel's Agent section opens, not cached; a slow harness shows "listing models…"
  for up to 20 seconds.
- A custom command gets the model and effort only through its own `{model}` and `{effort}` placeholders, typed by the
  user; it is the user's command.

## 3. Context

e01s05's presets run each harness with its default model and effort; e01s06 lets the user pick the resolver's
harness or a custom command; e02s01 adds the reviewer with a harness of its own, behind its own switch. This story
completes the plug-and-play setup: harnesses are detected, and for each role the user picks the model and the effort
the detected harness supports, or leaves both on the harness's default.

Each harness's model and effort controls, checked on 2026-11-29 against `--help` on the owner's machine (Claude Code,
Codex, pi, Antigravity) and against the docs for Gemini CLI, which is not installed there:

| preset | model flag | model listing (parse) | effort flag | effort levels |
|---|---|---|---|---|
| `claude` | `--model <m>` | none (typed) | `--effort <e>` | low, medium, high, xhigh, max |
| `codex` | `-m <m>` (on `exec`) | `codex debug models` (JSON `.models[].slug`) | `-c model_reasoning_effort="<e>"` (on `exec`) | the model's `.supported_reasoning_levels[].effort`; with the default model or no listing: low, medium, high, xhigh, max |
| `pi` | `--model <m>` (`provider/id`) | `pi --list-models` (table, `provider/model` per row after the header) | `--thinking <e>` | off, minimal, low, medium, high, xhigh, max |
| `agy` | `--model <m>` | `agy models` (tab-separated `id\tname`, lines without a tab skipped) | `--effort <e>` | low, medium, high, xhigh, max |
| `gemini` | `-m <m>` | `gemini models` (one id per line, first word) | none | none |

A model id can already carry a level: pi's `provider/id:<thinking>` and Antigravity's tier ids such as
`gemini-4-hydrogen-high`. Passing an effort beside it would leave the harness to pick one, so such a model hides the
effort field (R3).

## 4. Zoom-out (existing modules)

- **`engine/agents.py`** (e01s05–e02s01): preset table, commands for resolver and reviewer. This story adds the model
  and effort flags, the levels and the listing per preset.
- **`engine/config.py`** (e01s06, e02s01): `agent`, `review.agent`. This story adds `model` and `effort` to both.
- **`Panel.qml`** (e01s06, e02s01): Agent section with the resolver's choice and, when the review switch is on, the
  reviewer's. This story adds a model field and an effort field under each.

## 5. Requirements

#### ADDED: R1 Model and effort per role

`agent` and `review.agent` gain optional `model` (a non-empty single-line string without control characters, at
most 200 characters) and optional `effort` (one of the preset's levels for that model, section 3). `review.agent`
absent ("same as resolver") uses the resolver's harness, model and effort. Commands: `set-agent --model <m>|default`,
`set-agent --effort <e>|default`, and the same on `set-review`; `default` removes the key. `set-*` refuses an effort the
preset doesn't list for the model, and any effort for a preset without effort control. Status `agent` and `review`
show `model` and `effort` (or `null`).

#### ADDED: R2 Passed with the harness's flags

With a model set, the preset's command gains its model flag and the shell-quoted model; with an effort set, its
effort flag and level; both before the prompt, from the table in section 3. With neither, the command is exactly
e01s05's. Custom commands get `{model}` and `{effort}` as placeholders (an empty quoted string when unset), typed in
two text fields under the command.

#### ADDED: R3 Consistency of a role's choice

Changing a role's harness resets its model and effort to default. Choosing a model whose levels don't include the
current effort (Codex) resets the effort to default. A model that already carries a level (pi's id ending in
`:<level>` of pi's list, Antigravity's id ending in `-<level>` of agy's list) clears the effort and hides the effort
field.

#### ADDED: R4 Models and levels listed

`models --json <preset>` prints `{"preset", "listed": true|false, "models": [{"id", "name", "efforts": [...] | null}],
"efforts": [...]}`: the harness's own listing through the login shell with a 20 second timeout, parsed as in section 3;
`efforts` at the top is the levels for the harness's default model (empty for Gemini CLI), and per model `efforts` is
set where the listing gives it (Codex). `listed: false` with no models when the preset has no listing, the command
fails, times out or parses to nothing. It runs on the runner and is forwarded like the other commands (e01s07).

#### ADDED: R5 Panel

Under the resolver's choice, and under the reviewer's when the review switch is on and the reviewer is not "same as
resolver":

- a model field: a list with "Harness default" first, then the listed models; when `listed` is false, a text field
  ("Model name, passed to <harness> as is") with the preset's suggestions where it has any;
- an effort field beside it, shown only when the harness has effort control and the model carries no level: a list
  with "Harness default" first, then the levels for the chosen model.

A line under the reviewer suggests a different model family for a second opinion.

#### ADDED: R6 README

The README's agent section documents the model and effort per role and, per harness, where models are listed from and
which levels it offers.

## 6. In scope

`engine/agents.py`, `engine/config.py`, `engine/status.py`, `engine/runner.py`, `omarchy-fork-maintenance`,
`Panel.qml`, `Service.qml`, `Model.js`, `README.md`, `tests/test_models.py`.

## 7. Out of scope

Checking a model's or level's availability before a run; per fork models or efforts; writing a harness's own settings
files (Gemini CLI's `modelConfigs`) to reach a control its command line lacks.

## 8. Data and contracts

`agent.model`, `agent.effort`, `review.agent.model` and `review.agent.effort` in `config.json`, for example
`{"agent": {"preset": "pi", "model": "anthropic/claude-fable-5-2", "effort": "high"}, "review": {"enabled": true,
"rounds": 3, "agent": {"preset": "agy", "effort": "medium"}}}`; `models --json` as in R4; status `agent.model`,
`agent.effort`, `review.model`, `review.effort`.

## 9. Design

Each preset row gains `model_flag`, `effort_flag` (or none), `efforts` (fixed levels), `level_suffix` (how a model id
carries a level, or none) and `list` (`argv`, parser name), so adding a harness stays one row. Parsers are pure
functions over the listing's text, tested with captured outputs.

## 10. Security

security: low. The model is user input placed into a shell command: always `shlex.quote`d, single line, length capped.
The effort is checked against the preset's levels, then quoted as well. Listings are parsed as data, never run.

## 11. Dependencies

None new.

## 12. Stack layer

Stacks on e02s01.

## 13. Steps

1. Failing tests: each preset's command with no model and effort (unchanged), a model, an effort, both; a model with
   a quote is one argument; Codex's effort is one `-c model_reasoning_effort="<e>"` argument; an effort outside the
   preset's levels and any effort for Gemini CLI are refused; Codex levels follow the chosen model; a pi model ending
   in `:high` and an agy model ending in `-high` clear the effort; reviewer "same as resolver" takes the resolver's
   model and effort; changing the harness resets both; `{model}` and `{effort}` in a custom command; each parser on a
   captured listing (pi table, codex JSON with levels, agy tabs with the "Fetching…" line, gemini lines), a failing or
   empty listing is `listed: false` → verify: `python3 -I -m unittest discover -s tests -p 'test_models.py' -v` fails first.
2. Model and effort flags, levels, listing and the `set-agent`/`set-review --model|--effort` commands → verify:
   `python3 -I -m unittest discover -s tests -p 'test_models.py' -v`
3. Panel model and effort fields and README → verify: `tests/run.sh`
4. Every installed preset answers the listing → verify: `for p in $(./omarchy-fork-maintenance agents --json | jq -r '.[].id'); do ./omarchy-fork-maintenance models --json "$p" | jq -e 'has("listed") and (.models | type == "array") and (.efforts | type == "array")' >/dev/null || { echo "models failed: $p"; exit 1; }; done`
5. Each preset's model and effort flags are still the harness's own on this machine → verify: `for c in "claude --help:--model" "claude --help:--effort" "codex exec --help:--model" "codex exec --help:--config" "pi --help:--model" "pi --help:--thinking" "agy --help:--model" "agy --help:--effort"; do set -- ${c%%:*}; command -v "$1" >/dev/null || continue; "$@" 2>&1 | grep -q -- "${c##*:}" || { echo "stale flag: $c"; exit 1; }; done`

## 14. Tests

`tests/test_models.py` as step 1, with listings captured from the harnesses on 2026-11-29 as fixtures.

## 15. Observability

The run log's "started <preset> …" line names the model and effort, or "default model" and "default effort".

## 16. Performance

One listing per installed harness when the Agent section opens; nothing at run time.

## 17. Acceptance criteria

```gherkin
Scenario: Defaults mean no flags
  Given the resolver is pi with no model and no effort
  When a conflict is claimed
  Then the command is e01s05's pi command unchanged

Scenario: A different model family reviews, with its own effort
  Given the resolver is pi with model "anthropic/claude-fable-5-2" and effort "high"
  And the reviewer is agy with model "gemini-4-hydrogen" and effort "medium"
  When a review round starts
  Then agy runs with --model 'gemini-4-hydrogen' --effort medium
  And the resolver's runs use pi with --model 'anthropic/claude-fable-5-2' --thinking high

Scenario: Codex effort follows the model
  Given the resolver is codex with a model whose listed levels are low, medium and high
  When the user opens the resolver's effort field
  Then it offers Harness default, low, medium and high

Scenario: Harness without effort control
  Given Gemini CLI is the reviewer
  When the user opens the Agent section
  Then the reviewer has a model field and no effort field

Scenario: A model that carries its own level
  Given the reviewer is agy with effort "high"
  When the user picks the model "gemini-4-hydrogen-low"
  Then the reviewer's effort is cleared and its effort field is hidden

Scenario: Harness without a model listing
  Given Claude Code is the reviewer
  When the user opens the Agent section
  Then the reviewer's model is a text field suggesting fable, opus and sonnet
  And its effort field offers Harness default, low, medium, high, xhigh and max
```

## 18. Verification Script

1. `tests/run.sh`
2. In the Agent section pick pi for the resolver: the model list shows pi's models with "Harness default" first, and
   the effort list shows off to max. Pick one of each; `jq .agent ~/.config/omarchy-fork-maintenance/config.json`
   shows its `model` and `effort`.

## 19. Risks

- A harness renames its model or effort flag or its listing: step 5 and the fallbacks catch it; the table is one row
  per harness.

## 20. Done when

All step verifies pass and each role runs the chosen harness with the chosen model and effort, or the harness's
defaults.

# e04s01 — Upkeep settings: switch on any of your own repos, with a schedule and an agent of its own

## 1. Story

As an Omaintain user, I want to switch upkeep on for any of my own repos that is not a fork, with one schedule and
one agent (model, effort) for upkeep that work without my touching them, and a merge choice per repo, so that the
runner can keep those repos simple without my fork settings changing.

## 2. Type, risk, context

**type:** feat · **risk:** P2 (settings and listing only; nothing runs an agent yet) · **context:** config, GitHub
listing, CLI, timer, runner hand-over · **repo:** `ricardofelixb/omaintain` · **stack:** on main

Expected size: about 300 changed lines without tests.

Accepted limits:

- Only the login's own repos are listed (`gh repo list <login> --source --no-archived`), not an organisation's or a
  collaborator's.
- Up to 1000 repos are listed, as forks are.
- A repo switched on that is later archived, made a fork's parent, or deleted stays in the config until switched off;
  `upkeep off` takes any slug the config holds, as `disable` does for forks.
- Switching a repo on installs the timer, but no run happens until e04s02.

## 3. Context

Owner's decisions for e04: upkeep has settings of its own, fully independent of the fork settings. Those are its own
repos (the user's own non-archived repos that are not forks; forks never get upkeep), one shared schedule (weekdays
plus an hour, Monday and Thursday 03:00 by default), its own agent, model and effort, and per repo "Merge when checks
pass" (on is a squash merge, off a draft PR, like `/maintain --no-merge`). Zero setup beyond switching a repo on.

Today (engine/config.py) the config holds `forks`, `settings`, `schedule`, `agent`, `review`, `conventions` and
`updates`. The timer is installed while `schedule.wanted()` is non-empty (engine/schedule.py:174, `config.enabled_slugs()
or list(agents.leftovers())`). The panel's commands run on the runner the panel chose through `FORWARDED` in
`omaintain`. When the runner changes, the whole config is sent and kept (engine/runner.py:288 `receive`).

## 4. Zoom-out (existing modules)

- `engine/config.py`: `load()`, `save()`, `transaction()`, `enabled_slugs()`, `WEEKDAYS`, `set_agent()`; the new
  `upkeep` section and its setters go here.
- `engine/github.py:117` `fork_list(enabled)`: the model for `repo_list(enabled)`.
- `engine/agents.py`: `installed()`, `settle(current, choice, model, effort)`, `custom_problem()`, `summary(found)`,
  `chosen(choice)`; `summary` reads `config.agent()` and has to take the upkeep choice instead when asked.
- `omaintain`: `parser()`, `choose_agent()`, `FORWARDED`, `UPGRADES`, `refresh_schedule()`, `wait_and_refresh()`,
  `install_schedule()`, `step()`'s sweep, `show_schedule()`. Each gates the timer on `config.enabled_slugs()`.
- `engine/schedule.py:174` `wanted()`.

## 5. Requirements

#### ADDED: R1 — the upkeep section

The config holds `upkeep: {"repos": {"<owner>/<name>": {"enabled": bool, "merge": bool}}, "schedule": {"weekdays":
[...], "hour": int}, "agent": {...}}`. A config without it reads as no repos, weekdays `["monday", "thursday"]`, hour
3, and agent `{}` (the first installed preset, as for forks). Weekdays are names from `config.WEEKDAYS`, at least one,
kept in week order without repeats. The hour is 0 to 23. A repo's merge is off until turned on.

#### ADDED: R2 — the repo list

`omaintain upkeep repos --json` prints `{"state", "login", "message"?, "repos": [{"slug", "private", "enabled",
"merge"}]}`. The repos are the login's own non-archived non-fork repos, sorted by slug, each with its switches as the
config holds them. A GitHub failure gives `state: "error"` with a redacted message, as `forks --json` does.

#### ADDED: R3 — the commands

- `omaintain upkeep on|off <slug>`: on only for a slug in R2's list, off for any slug the config holds or lists.
  Answered with R2's answer.
- `omaintain upkeep merge <slug> on|off`: only for a repo the config holds. Answered with `{"slug", "enabled", "merge"}`.
- `omaintain upkeep schedule [--weekdays monday,thursday] [--hour 3]`: answered with the schedule.
- `omaintain upkeep agent [<preset> | --custom COMMAND] [--model M] [--effort E]`: checked as `set-agent` checks,
  saved to `upkeep.agent` only. Answered with the upkeep agent's summary.
- `omaintain upkeep status --json`: `{"state", "login", "repos", "schedule", "agent"}`, where repos is R2's list.

A refused value exits 2 with the reason on stderr, as the fork commands do. Every `upkeep` action is forwarded to the
chosen runner, and the panel's run of one brings the installed copy up to date (`UPGRADES`).

#### ADDED: R4 — the timer keeps running for upkeep

`schedule.wanted()` also counts the repos with upkeep on. With no fork on and one upkeep repo on, the timer is
installed. Every place that gates the timer or the copy refresh on `config.enabled_slugs()` uses a new
`config.anything_on()` (forks or upkeep repos on).

#### ADDED: R5 — independence

No `upkeep` command changes `forks`, `settings`, `schedule`, `agent` or `review`. No fork command changes `upkeep`. The
`upkeep` section travels with the config when the runner changes.

## 6. In scope

`engine/config.py`, `engine/github.py`, `engine/agents.py` (`summary` takes the choice it describes), `engine/schedule.py`,
`omaintain`, `tests/test_upkeep_settings.py`, VERSION, manifest.json.

## 7. Out of scope

Running anything (e04s02), the panel (e04s05, e04s06), forks as upkeep repos.

## 8. Data and contracts

```json
{"upkeep": {"repos": {"me/app": {"enabled": true, "merge": true}},
            "schedule": {"weekdays": ["monday", "thursday"], "hour": 3},
            "agent": {"preset": "claude", "model": "default", "effort": "default"}}}
```

`upkeep status --json` → `{"state": "ok", "login": "me", "repos": [{"slug": "me/app", "private": false, "enabled":
true, "merge": true}], "schedule": {...}, "agent": {...agents.summary shape...}}`.

## 9. Design

Upkeep's commands live under one `upkeep` subcommand with actions, so the fork CLI keeps its names. The agent setter
shares `choose_agent`'s checks through a parameter naming where the choice is saved. The repo list reuses
`github.account("repo", "list", login, "--source", "--no-archived", ...)` with the same error shape as `fork_list`.

## 10. Security

Slugs come from GitHub's listing or the config; nothing is shell-built from them. No credentials are stored. A custom
command goes through `agents.custom_problem`, as for forks.

## 11. Dependencies

`gh` (already required). No new packages.

## 12. Stack layer

Engine and CLI, on main.

## 13. Steps

1. Failing tests for R1 to R5 in tests/test_upkeep_settings.py, with gh and the agents listing stubbed as the fork tests stub them → verify: `python3 -I -m unittest discover -s tests -p 'test_upkeep_settings.py' -v`
2. engine/config.py: the `upkeep` section, its defaults and setters, `upkeep_slugs()` and `anything_on()` → verify: `python3 -I -m unittest discover -s tests -p 'test_upkeep_settings.py' -v`
3. engine/github.py `repo_list`, and agents.summary taking the choice it describes → verify: `python3 -I -m unittest discover -s tests -p 'test_upkeep_settings.py' -v`
4. `omaintain upkeep` with its actions, `FORWARDED`, `UPGRADES`, the timer gates through `anything_on()`, `schedule.wanted()` → verify: `python3 -I -m unittest discover -s tests -p 'test_*.py'`
5. Bump VERSION and manifest.json together → verify: `tests/run.sh`

## 14. Tests

tests/test_upkeep_settings.py covers the defaults, refused weekdays and hours, `on` refused for a fork, an archived
repo or another account's repo, `off` for a repo gone from GitHub, merge only for a held repo, the agent saved apart
from the fork agent, the timer wanted with only an upkeep repo on, and the section kept through `runner.receive`.

## 15. Observability

`upkeep status` and `upkeep repos` show what is held. A refusal says why on stderr.

## 16. Performance

One `gh repo list` per listing, as for forks.

## 17. Acceptance criteria

```gherkin
Scenario: switching on one of my own repos
  Given "me/app" is one of my own non-archived repos and not a fork
  When I run "omaintain upkeep on me/app"
  Then the config holds me/app with enabled true and merge false
  And the timer is installed although no fork is on
  And the fork settings are unchanged

Scenario: a fork is refused
  Given "me/omarchy" is a fork
  When I run "omaintain upkeep on me/omarchy"
  Then it exits 2 saying me/omarchy is not one of my own non-fork repos

Scenario: upkeep's defaults
  Given a config without an upkeep section
  When I run "omaintain upkeep status --json"
  Then the schedule is monday and thursday at 3 and the agent is the first installed preset
```

## 18. Verification Script

```bash
python3 -I -m unittest discover -s tests -p 'test_upkeep_settings.py' -v
tests/run.sh
```

## 19. Risks

- `gh repo list --source` semantics change: the test pins the arguments, and the live listing is checked by the
  tasks file.
- A config written by this version and read by an older runner: older engines ignore unknown keys. The runner guard
  (engine/runner.py `STALE`) sends the newer engine anyway.

## 20. Done when

R1 to R5 hold, tests/run.sh passes, and `omaintain upkeep status --json` on this machine lists the login's own repos.

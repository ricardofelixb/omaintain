# e04s02 — An upkeep run simplifies the next folder in turn and opens its PR

## 1. Story

As the owner with upkeep on for a repo, I want the runner, on each scheduled day, to have the agent simplify the
folder after the one the last run started from, with today's `/maintain` prompt, and open a PR with the change, so
my repos keep getting simpler without the mac mini's LaunchAgents.

## 2. Type, risk, context

**type:** feat · **risk:** P1 (an agent changes code and the engine pushes a branch and opens a PR on the user's
repo) · **context:** rotation, the run's checkout, agent start, the loop's first step, push, PR · **repo:**
`ricardofelixb/omaintain` · **stack:** on e04s01

Expected size: about 400 changed lines without tests.

Accepted limits:

- The PR opens right after the agent's change. The review before it comes in e04s03, and CI, merge and the release
  of the checkout in e04s04. Until then a ready PR is left open, and the checkout stays until the repo's next run
  makes it anew.
- Each run makes a fresh blobless clone (`--filter=blob:none`) of the repo's default branch, as the fork agents get a
  fresh clone. There is no cached copy between runs.
- On a due day the hourly timer starts one repo whenever the one-agent slot is free, so three repos may take three
  timer ticks.
- A run that fails (the agent process crashed or hit its quota, or a git or GitHub error) still counts as the repo's turn on that folder. The next
  run takes the next folder, as `/maintain` did.
- A custom upkeep command gets `{prompt}`, `{checkout}`, `{fork}` (the repo), `{branch}`, `{model}` and `{effort}`.
  `{upstream}`, `{pr}` and `{files}` are empty.
- When the agent changes nothing, there is no PR and no note beyond the repo's state "nothing to change in <folder>".

## 3. Context

Today (~/Projects/orchestrator/pi/extensions/orchestrate.ts:1800 `maintain()`) each run fetches, lists the files of
the default branch that match SOURCE (:121), takes their folders sorted by name, and picks the first folder whose
name is after the one the project's last run started from, else the first. It then runs an implement job in a
worktree with MAINTAIN (:114), the folder put in for `{}`. Owner's decisions: port it as it runs today, same
rotation and same prompt. Orchestrate's PR-size rule (MAX_LINES, UNCOUNTED) is its own and does not carry over: the
plugin counts no lines.

In the plugin, fork agents start through `agents.chosen`, `agents.command` and `agents.start`. One agent runs per
machine (`review.agent_slot()`), and an agent's exit wakes the loop's next step (`review.wrap` → `omaintain step
<slug>`). The timer runs `omaintain --here run` hourly under the run lock (`schedule.run_lock`).

## 4. Zoom-out (existing modules)

- `engine/agents.py`: `chosen(choice)`, `command(preset, prompt_path, facts, extra)`, `Facts`, `start(cmd, where,
  log, env, spawn, unit, tmp)`, `clearing()`, `GIT_AUTH` use in `checkout()`, `KEPT`.
- `engine/review.py`: `agent_slot()`, `wrap()` (a fork's wake; upkeep needs its own that runs `upkeep step`),
  `remember_agent()`, `finished()`, `tail()`.
- `engine/github.py`: `run()`, `gh(slug, ...)`, `GIT_AUTH`, `redact()`.
- `engine/schedule.py:58` `slot(at, chosen)`: the model for the upkeep slot over a set of weekdays.
- `omaintain`: `tend()`, `run()`, `with_run_lock()`, `FORWARDED`, `on_runner()`'s detach for `run --now`.

## 5. Requirements

#### ADDED: R1 — the rotation, as today

`engine/upkeep.py` holds `SOURCE`, the Python form of orchestrate's SOURCE with its flags. `folders(files)` gives the
sorted unique parent folders of the matching files, `"."` for files at the root. `pick(folders, last)` gives the first
folder whose name sorts after `last`, else the first. With no matching file the run stops with "no source files to
upkeep".

#### ADDED: R2 — the pass and its prompt

`PASSES = {"simplify": ...}` holds today's MAINTAIN text word for word, with `{}` for the folder. The prompt file the
agent gets is `prompts/upkeep.md` (the unattended rules) followed by the pass text with the folder filled in. The rules:
nobody answers, so decide and carry on; with nothing worth changing, change nothing. Edit files only, with no commit, push or gh. Run only the repo's own
checks and tests. Keep scratch files under `$TMPDIR`. Write two to five lines saying what changed and why to
`$OMAINTAIN_SUMMARY`, the first line a PR title of at most 72 characters.

#### ADDED: R3 — due, one repo at a time

The upkeep slot is the latest time at or before now on one of `upkeep.schedule.weekdays` at `upkeep.schedule.hour`,
on the runner's wall clock. A repo with upkeep on is due when its state's `serviced` is before the slot and its loop
is not active. The timer's `omaintain --here run`, after the forks, starts at most one due repo, in slug order, when
`review.agent_slot()` is free, and marks it serviced at the start. `omaintain upkeep run [--repo SLUG] [--now]` does
the same under the run lock. `--now` needs `--repo` and starts it whether due or not, unless its loop is active. On
another runner, the panel's `upkeep run --now` is forwarded detached, as `run --now` is.

#### ADDED: R4 — the run's checkout and the agent

All of a repo's run files live under `$XDG_STATE_HOME/omaintain/upkeep/`, named by `<owner>-<name>`:

- the state, `<owner>-<name>.json`;
- the clone, `<owner>-<name>/`, a blobless clone of the default branch with the credential helper fork agents get,
  on the new branch `omaintain/upkeep-<YYYYMMDD>-<HHMM>`;
- the logs, `<owner>-<name>.<role>-<YYYYMMDD-HHMMSS>.log`, one per agent start;
- the summary file;
- the temp folder, `.tmp-<owner>-<name>`.

The agent is `agents.chosen(config.upkeep()["agent"])` with its model and effort. It starts with `agents.start` in the
clone, under the slot, and its exit runs `omaintain upkeep step <slug>`.

#### ADDED: R5 — the step after the agent

`omaintain upkeep step <slug>`, under the repo's lock:

- An agent process that exited non-zero (a crash, a quota or auth refusal) makes the repo need the user, with the
  log's tail as the reason. That and git or GitHub errors are the only failures that stop a run. The agent has no way
  to stop the loop itself.
- Otherwise the engine commits everything the agent changed (`git add -A`), with the summary's first line as the
  subject, or `Simplify <folder>` without one.
- With no change, the state is `nothing` and the loop is over.
- Otherwise the engine pushes the branch and opens a PR into the default branch: a draft when the repo's merge is off,
  with the summary as the body and a closing line saying an Omaintain upkeep run made it from folder `<folder>`.

The state holds `pass`, `folder`, `started`, `serviced`, `phase` (`implementing`, `nothing`, `needs-you`, `draft`,
`open`), `branch`, `base`, `pr` (number and url), `reason`, `log` and `at`.

#### ADDED: R6 — status

`upkeep status --json` gives each repo its state's `phase`, `folder`, `pr`, `reason`, `log` and `at`, or nothing for a
repo that has had no run.

## 6. In scope

`engine/upkeep.py` (new), `prompts/upkeep.md` (new), `omaintain` (`upkeep run`, `upkeep step`, the timer's run, status
fields, `schedule.install_copy` already copies `prompts/`), `tests/test_upkeep_run.py`, VERSION, manifest.json.

## 7. Out of scope

Review (e04s03), CI, merge, release (e04s04), the panel (e04s05), passes other than simplify.

## 8. Data and contracts

`$XDG_STATE_HOME/omaintain/upkeep/me-app.json`:

```json
{"pass": "simplify", "folder": "engine", "started": "2026-12-03T03:04:00+00:00", "serviced": "2026-12-03T03:04:00+00:00",
 "phase": "draft", "branch": "omaintain/upkeep-20261203-0304", "base": "<sha>", "pr": {"number": 12, "url": "https://github.com/me/app/pull/12"},
 "reason": "", "log": ".../upkeep/me-app.implement-1.log", "at": "2026-12-03T03:31:00+00:00"}
```

## 9. Design

A pure `step(state, seen, now)` decides from what the step saw (agent exit, whether anything changed, push and PR results) and
`perform()` acts, so the decisions are tested without git or gh, as in engine/review.py. The engine does the git and gh
work, so the agent's rights stay at editing its clone. The prompt file is assembled per run under the temp folder.
MAINTAIN lives as a constant so a test compares it to today's text.

## 10. Security

The agent gets no push or gh instruction. The engine pushes only `omaintain/upkeep-*` branches with a plain push, never
forced. Slugs and folder names reach git and gh as arguments, never through a shell. The summary is the PR body,
passed through a file (`--body-file`), not a shell. Text in the repo is data, which the unattended rules say.

## 11. Dependencies

e04s01's config and commands.

## 12. Stack layer

Engine, on e04s01.

## 13. Steps

1. Failing tests for SOURCE, folders, pick and wrap-around, the upkeep slot and due, one start per tick, the prompt's MAINTAIN text verbatim, and the step's outcomes (agent crashed, nothing, draft, open, push refused) with git, gh and the agent stubbed → verify: `python3 -I -m unittest discover -s tests -p 'test_upkeep_run.py' -v`
2. engine/upkeep.py rotation, slot, state and the pure step → verify: `python3 -I -m unittest discover -s tests -p 'test_upkeep_run.py' -v`
3. The clone, the prompt file and the agent start under the slot; prompts/upkeep.md → verify: `python3 -I -m unittest discover -s tests -p 'test_upkeep_run.py' -v`
4. perform(): commit, push, PR; `upkeep step`, `upkeep run`, the timer's run after the forks; status fields; VERSION and manifest.json → verify: `tests/run.sh`

## 14. Tests

tests/test_upkeep_run.py runs `folders` and `pick` against orchestrate's own cases: names in order, a removed folder
skipped, wrap to the first, and the root as `"."`. It checks SOURCE against test, vendor, docs, `dist/`, `.d.ts` and
`.min.` paths and each listed extension. A temp git repo with a stub agent runs the step end to end, with gh stubbed by `spawn`.

## 15. Observability

The repo's state and the agent log path are in `upkeep status`. The timer's run says `upkeep <slug>: started on
<folder>`, and the step says what it did, in the run's output as fork lines are.

## 16. Performance

One blobless clone and one agent per run. `ls-tree` is local.

## 17. Acceptance criteria

```gherkin
Scenario: the next folder in turn
  Given me/app's last run started from "engine"
  And its source folders are ".", "engine", "tests-helpers"
  When a run starts
  Then it starts from "tests-helpers"
  And the run after it starts from "."

Scenario: a draft PR when merge is off
  Given me/app has upkeep on and merge off
  And the agent changed two files
  When the agent exits 0
  Then the engine commits, pushes omaintain/upkeep-<date>, and opens a draft PR with the agent's summary

Scenario: the agent crashed
  Given the agent exited 1 with "usage limit reached" at the end of its log
  When its step runs
  Then no branch is pushed and me/app needs you with that log line
```

## 18. Verification Script

```bash
python3 -I -m unittest discover -s tests -p 'test_upkeep_run.py' -v
tests/run.sh
```

## 19. Risks

- The fork sweep removing upkeep's files: they live outside `agents_dir()`, and a test runs `review.sweep()` with an
  upkeep clone present.
- `review.wrap` and `agent_slot` are being changed by omaintain-f9ca9b: use the names on main when this lands.
- A repo whose default branch protects pushes from bots: the push is to a new branch, which protection rarely covers.
  A refused push needs the user, with gh's message.

## 20. Done when

R1 to R6 hold, tests/run.sh passes, and `omaintain --here upkeep run --repo <an own repo> --now` on this machine opens a
draft PR from the next folder with merge off.

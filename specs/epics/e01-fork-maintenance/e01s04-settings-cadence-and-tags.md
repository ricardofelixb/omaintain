# e01s04 — Per fork settings, cadence and calendar release tags

## 1. Story

As a user, I choose per fork what the maintenance does (open the weekly sync PR, merge it when checks pass, push
calendar release tags), with sensible defaults the moment I switch a fork on, and I set how often syncs and runs
happen.

## 2. Type, risk, context

**type:** feat · **risk:** P1 (tags trigger release workflows) · **context:** engine config and tag rules, panel
settings · **repo:** this plugin's repo, `omarchy-fork-maintenance` · **stack:** stacks on e01s03

Expected size: about 400 changed lines without tests.

Accepted limits:

- The cadence is one setting for all forks, not per fork.
- The "agent resolves conflicts" setting arrives with the agent choice in e01s06.
- The run interval is one of 1, 2, 3, 4, 6, 8, 12 or 24 hours, so it maps onto one `OnCalendar` expression.

## 3. Context

forks.py's step 3 (Tag, every run): when the default branch is ahead of its latest calendar tag and the checks on its
head passed, push the next calendar tag `v<year>.<month*100+day>.<n>` (UTC date, no leading zeros, n counting up per
day) with the user's own credentials, so tag-triggered workflows run. Every other tag, upstream's included, is
ignored. Today every fork gets it; here it is a per fork choice, off by default (owner decision 4).

## 4. Zoom-out (existing modules)

- **`engine/config.py`** (e01s01): `config.json` version 1 with `enabled` per fork. Callers: `enable`, `disable`,
  `run`, `status`. This story adds settings and cadence; version 1 files without them read as the defaults.
- **`engine/schedule.py`** (e01s02): unit texts with a fixed 6 hour `OnCalendar`. This story makes it the setting.
- **`engine/sync.py`**: `Job.tend` runs sync then merge; this story adds tag after merge, and each step obeys its
  setting.

## 5. Requirements

#### ADDED: R1 Per fork settings

Each fork entry holds `sync`, `merge` and `tags` booleans. Switching a fork on for the first time sets `sync: true`,
`merge: true`, `tags: false`; switching it off and on again keeps what was chosen. `set <slug> <sync|merge|tags>
<on|off>` changes one. A run skips the steps whose setting is off: with `sync` off no new upstream merge is pushed (an
open PR is still tended); with `merge` off the PR is left for the user, and status lists it as `ready` once its checks
pass; with `tags` off no tag is pushed.

#### ADDED: R2 Cadence

`config.json` holds `syncEveryDays` (1–30, default 7) and `runEveryHours` (one of 1, 2, 3, 4, 6, 8, 12, 24, default
6). `set-cadence [--sync-days N] [--run-hours H]` validates and saves them and rewrites the timer
(`OnCalendar=*-*-* 00/H:00:00`; 24 is `daily`), then `systemctl --user daemon-reload` and restart of the timer.

#### ADDED: R3 Calendar release tags

Carried over from forks.py with its `CALENDAR` pattern: next tag after the latest by number, not by name; n restarts
each UTC day; ten comes after nine; only tags matching the pattern count; the tag goes on the head a merge in the same
run made; it needs the head's checks passed (e01s02's rules); pushed through the gh credential helper as the user. A
tag another machine pushed first is not an error. A latest tag that doesn't lead to the default branch, and one dated
after today, are WARNs and no tag is pushed.

#### ADDED: R4 Panel settings

Each switched-on fork's row opens a settings card with three switches (Weekly upstream sync PR, Merge when checks
pass, Release tags). A cadence section holds the two cadence values as number fields. Each change calls the engine and
shows its answer; a refused value shows the engine's one-line reason.

## 6. In scope

`engine/config.py`, `engine/schedule.py`, `engine/sync.py`, `engine/tags.py`, `omarchy-fork-maintenance`,
`Panel.qml`, `Service.qml`, `Model.js`, `README.md`, `tests/test_settings.py`, `tests/test_tags.py`.

## 7. Out of scope

The agent setting and agent choice (e01s06), per fork cadence, release notes or GitHub releases.

## 8. Data and contracts

`config.json` stays version 1 with added keys: `syncEveryDays`, `runEveryHours`, and per fork `sync`, `merge`,
`tags`. Status adds per fork `settings` and `pr.checks` gains `ready` only when `merge` is off.

## 9. Design

Tag rules go in `engine/tags.py`. Reason for depth: they share nothing with the PR flow but the checks reader, and keep
`engine/sync.py` near its forks.py size. Defaults are applied when reading, so old config files need no migration.

## 10. Security

security: medium. Tags trigger the fork's release workflows; they are pushed only on a head whose checks passed and
never moved or deleted.

## 11. Dependencies

None new.

## 12. Stack layer

Stacks on e01s03.

## 13. Steps

1. Port the tag tests: first tag is the UTC date with n 1, n counts up within a day and restarts on a new one, ten
   after nine, latest by number, other tags ignored including upstream's, checks gate the tag, another machine first,
   a tag not leading to the default branch and one dated after today are WARNs, the tag goes on the head a merge in
   the same run made → verify: `python3 -I -m unittest discover -s tests -p 'test_tags.py' -v` fails first.
2. `engine/tags.py` and the tag step behind its setting → verify: `python3 -I -m unittest discover -s tests -p 'test_tags.py' -v`
3. Settings defaults, `set`, steps obeying settings, cadence validation and timer rewrite → verify: `python3 -I -m unittest discover -s tests -p 'test_settings.py' -v`
4. Panel settings card and cadence fields → verify: `tests/run.sh`
5. On this machine → verify: `./omarchy-fork-maintenance status --json | jq -e '.forks | map(select(.enabled)) | all(.settings | has("sync") and has("merge") and has("tags"))'`

## 14. Tests

`tests/test_tags.py` as step 1. `tests/test_settings.py`: defaults on first switch-on, kept across off/on, each setting
off skips its step, cadence bounds, timer text for 6, 24 and 1 hours.

## 15. Observability

Status shows each fork's settings; `run` says which steps a setting skipped only with `--verbose`.

## 16. Performance

One tag list per tagging fork per run (`git ls-remote --tags`).

## 17. Acceptance criteria

```gherkin
Scenario: Defaults when a fork is switched on
  When the user switches on me/app for the first time
  Then its settings are sync on, merge on, tags off

Scenario: The first calendar tag
  Given me/app has tags turned on, no calendar tag, and its main's checks passed on 2026-01-05
  When the engine runs
  Then tag v2026.105.1 is pushed on main's head

Scenario: Merge off leaves the PR for the user
  Given me/app has merge off and its sync PR's checks passed
  When the engine runs
  Then the PR stays open and status shows it as ready

Scenario: Cadence change moves the timer
  When the user sets runs every 12 hours
  Then the timer's OnCalendar is "*-*-* 00/12:00:00"
```

## 18. Verification Script

1. `tests/run.sh`
2. Switch on a fork: its settings card shows sync and merge on, tags off.
3. Set runs every 12 hours; `systemctl --user cat omarchy-fork-maintenance.timer` shows `00/12`.

## 19. Risks

- A fork with an existing non-calendar release scheme gets calendar tags if the user turns tags on; the switch's
  description says what the tags look like.

## 20. Done when

All step verifies pass and settings changed in the panel change what the next run does.

# e01s02 — Merge the sync PR when its checks pass, on a schedule

## 1. Story

As a user who switched on a fork, I do nothing more: every few hours the maintenance runs by itself, and the sync PR
merges with a merge commit once the checks that count have passed, then the next one comes a week later.

## 2. Type, risk, context

**type:** feat · **risk:** P1 (merges into the user's default branch) · **context:** engine merge rules, systemd
user timer · **repo:** `ricardofelixb/omarchy-fork-maintenance` · **stack:** stacks on e01s01

Expected size: about 380 changed lines without tests.

Accepted limits:

- The schedule is installed on this machine only; other machines are e01s07.
- The run interval is fixed at 6 hours here; e01s04 makes it and the weekly interval configurable.
- PRs whose head carries a claim commit (the agent's) are e01s05; until then every sync PR follows the rules below.
- The once-a-day stamp of forks.py is dropped: every run tends every switched-on fork, since each step is safe to
  repeat and merges land sooner.
- A push to the default branch in the instant between the engine's last look at it and `gh pr merge` merges without
  its checks having run on that commit: the same as GitHub's own merge on any repo without "require branches to be
  up to date". The merge commit still holds both sides, and the fork's own CI runs on the default branch afterwards.
- GitHub keeps no push time for a branch. The engine reads it from the repo's push events (`Job.pushed_at`, the last 90
  days, when they list it) and else counts the week from the machine's first sighting of the branch at that commit:
  upstream's news can wait one week more for a PR first seen by a machine, never less. The PR still merges on its
  checks and the fork's own commits still go on at once.
- The first merge from a timer-fired run is confirmed in the epic's last story (e01s09), when the remaining forks are
  switched on and the timer does their first sync and merge unattended. Here the merge was made by the service unit
  the timer starts, which no eligible PR could wait for: the next sync on the fork is 7 days off.

## 3. Context

forks.py's step 2 (Merge, every run) and the part of step 1 that tends an open PR. A push restarts a PR's checks and
upstream lands many commits a day, so an open PR is brought up to date with upstream only once it has gone a week
without a push, while the fork's own new commits go onto it at once (it cannot merge without them). The checks that
count are those the default branch's protection requires, when it requires any; else every check run counts.

## 4. Zoom-out (existing modules)

- **`engine/sync.py`** (e01s01): `Job` with `prepare`, `due`, `sync`, `push_branch`, `prs`, `open_pr`. Callers: the
  `run` command. Contract: GitHub is the lock; nothing force-pushes; output lines are `WARN`-prefixed failures.
- **`engine/config.py`**: `enable`/`disable` (e01s01); this story makes them keep the schedule in step.
- forks.py's `merge`, `retitle`, `required`, `checks`, `workflows`, `actions` are the source.

## 5. Requirements

#### ADDED: R1 Tend the open sync PR

- The open PR from `sync/upstream` is merged with a merge commit (`gh pr merge --merge --delete-branch`) once its head's
  checks passed, as pushed, even when upstream moved on meanwhile. Checks pending: left for the next run. A check that
  failed: `WARN <slug>: sync PR #<n> checks failed: <names>`.
- A PR another machine merged first is not an error.
- The fork's own new commits are merged onto `sync/upstream` at once; upstream's news go onto an open PR only once the
  branch has gone `SYNC_EVERY` days without a push.
- A PR title that isn't `TITLE` is set back to it.

#### ADDED: R2 Which checks count

Carried over from forks.py: the default branch protection's required contexts
(`gh api repos/<slug>/branches/<branch>/protection/required_status_checks`), matched against check runs and commit
statuses of the head; without required checks every check run counts and commit statuses don't. Only the latest run
of each check counts. Passed means `success`, `neutral` or `skipped`. A head with no check runs passes once it is
`GRACE` (900) seconds old, unless the repo has workflows, which is a WARN instead of a merge. A required check that
never ran is a WARN once the head is `GRACE` old. A workflow GitHub turned off (`disabled_fork`, or a schedule idle
too long) is a WARN.

#### ADDED: R3 Schedule

`enable` of the first fork installs, and `disable` of the last removes, the systemd user units
`omarchy-fork-maintenance.service` (`Type=oneshot`, `ExecStart=%h/.local/share/omarchy-fork-maintenance/omarchy-fork-maintenance run`)
and `omarchy-fork-maintenance.timer` (`OnCalendar=*-*-* 00/6:00:00`, `Persistent=true`, `RandomizedDelaySec=900`),
in `$XDG_CONFIG_HOME/systemd/user/`, then `systemctl --user daemon-reload` and `enable --now` / `disable --now` of the
timer. Before that, the engine copies itself (entry script, `engine/`, `prompts/` once it exists, `VERSION`) to
`~/.local/share/omarchy-fork-maintenance/` and does so again whenever its `VERSION` differs from the installed copy.
`omarchy-fork-maintenance schedule show --json` prints `{"installed", "active", "next", "version"}`.

#### ADDED: R4 One run at a time per machine

`run` takes an exclusive `flock` on `$XDG_STATE_HOME/omarchy-fork-maintenance/run.lock`; a second run while one holds
it prints `another run is going` and exits 0.

## 6. In scope

`engine/sync.py`, `engine/schedule.py`, `omarchy-fork-maintenance`, `VERSION`, `README.md`, `tests/test_sync.py`,
`tests/test_merge.py`, `tests/test_schedule.py`.

## 7. Out of scope

Claim-commit PRs and the CLA exemption (e01s05), configurable intervals (e01s04), other machines (e01s07), showing
check state in the panel (e01s03).

## 8. Data and contracts

- Unit files as in R3; nothing else in the user's systemd dir is touched.
- `schedule show --json` fields as in R3.
- `VERSION` holds the manifest's version; the engine and manifest agree (checked in `tests/run.sh` with jq).

## 9. Design

`engine/schedule.py` builds the unit texts as pure functions and runs `systemctl` through one injectable runner, so
tests check the texts and the calls without systemd. Reason for depth: e01s07 installs the same units on another
machine over SSH, so the texts must not live inside the local install path. The merge rules extend `Job` in
`engine/sync.py` with `merge`, `retitle`, `required`, `checks`, `workflows`, `actions`.

## 10. Security

security: medium. Merges only PRs whose head is `sync/upstream` and whose title or branch the engine made; never merges
with failed or missing required checks; never enables auto-merge.

## 11. Dependencies

systemd user session [OK] (Omarchy and Debian both ship it), `flock` via Python's `fcntl` [OK].

## 12. Stack layer

Stacks on e01s01's branch.

## 13. Steps

1. Port the merge tests: merged once checks pass and branch deleted, merges as pushed though upstream moved on, pending
   left, failed is a WARN, no check runs only once old enough, no runs with workflows is a WARN, another machine merged
   first, required checks only, required commit status counts, statuses only for required contexts, a replaced run
   doesn't count, required check never ran is a WARN, Actions left off is a WARN, title set back, own commit reaches
   the open PR while upstream's news wait, a week-old open PR is brought up to date → verify: `python3 -I -m unittest discover -s tests -p 'test_merge.py' -v` fails first.
2. Merge and check rules in `engine/sync.py` → verify: `python3 -I -m unittest discover -s tests -p 'test_merge.py' -v`
3. Self-install, unit texts, enable/disable keep the schedule, run lock → verify: `python3 -I -m unittest discover -s tests -p 'test_schedule.py' -v`
4. On this machine, with one fork switched on → verify: `systemctl --user is-enabled omarchy-fork-maintenance.timer`

## 14. Tests

`tests/test_merge.py` as step 1. `tests/test_schedule.py`: unit texts; first enable installs and starts, last disable
stops and removes; a version change reinstalls the copy; a second run under the lock exits 0 without work.

## 15. Observability

`journalctl --user -u omarchy-fork-maintenance` holds each run's lines. `schedule show` gives the next run.

## 16. Performance

Per fork per run: one PR list, one check-run and status read of the head, one protection read.

## 17. Acceptance criteria

```gherkin
Scenario: A sync PR merges once its checks pass
  Given a sync PR whose head's required checks all succeeded
  When the engine runs
  Then the PR is merged with a merge commit and sync/upstream is deleted

Scenario: Failed checks hold the PR and warn
  Given a sync PR with a failed required check "test"
  When the engine runs
  Then the PR stays open and the output has "WARN me/app: sync PR #1 checks failed: test"

Scenario: Upstream news wait a week on an open PR, the fork's own do not
  Given a sync PR pushed 2 days ago, new commits on upstream and one new commit on the fork's main
  When the engine runs
  Then sync/upstream gets the fork's commit and not upstream's new ones

Scenario: Switching on the first fork schedules the runs
  Given no fork is switched on
  When the user switches one on
  Then omarchy-fork-maintenance.timer is enabled and active in the user's systemd
```

## 18. Verification Script

1. `tests/run.sh`
2. Switch on a fork; `systemctl --user list-timers omarchy-fork-maintenance.timer` shows the next run.
3. After a run with green checks, the fork's sync PR is merged on GitHub.

## 19. Risks

- Protection API needs admin rights: the user owns the fork, so it has them; a 404 means no protection, every check
  run counts.

## 20. Done when

All step verifies pass and a real sync PR merged by the service unit the timer starts. [x] Done:
`ricardofelixb/omarchy_ytmusic` PR #1 was merged at 2026-11-30T02:38:51Z (merge commit `f24075fb`,
`sync/upstream` deleted); `journalctl --user -u omarchy-fork-maintenance` shows
`ricardofelixb/omarchy_ytmusic: merged PR #1` from `omarchy-fork-maintenance.service`; the timer is enabled and active,
next fire Mon 2026-11-30 00:12:23 MST.

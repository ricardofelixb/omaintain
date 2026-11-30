# e01s03 — Fork state in the panel and sync now

## 1. Story

As a user with forks switched on, I glance at the bar to see whether any fork needs me, and the panel tells me for
each fork how far behind upstream it is, its open sync PR and the state of its checks, what went wrong in the last
run, and lets me sync one now without waiting for the week.

## 2. Type, risk, context

**type:** feat · **risk:** P2 (mostly display; "sync now" pushes, under the same rules) · **context:** engine status,
panel · **repo:** this plugin's repo, `omarchy-fork-maintenance` · **stack:** stacks on e01s02

Expected size: about 380 changed lines without tests.

Accepted limits:

- Reads state from this machine's engine; another machine as the runner is e01s07.
- "Needs you" covers failed checks, a conflict and any other run warning; the agent's stuck claim joins it in e01s05.
- The panel reads GitHub when it opens or after an action, not on a timer. The bar badge comes from the last run's
  report, which the panel watches as a file, so it changes when a run ends, not when GitHub changes.

## 3. Context

forks.py says what happened only as log lines and `WARN` lines in the owner's maintenance warnings log. The panel replaces
that: the user sees per fork what the maintenance did and what it cannot do alone.

GitHub's compare API, `GET /repos/{owner}/{repo}/compare/{base}...{head}`, compares across repositories of the same
network with `head` as `<owner>:<branch>`; its `ahead_by` is how many commits the head has that the base lacks, so
`repos/<fork>/compare/<branch>...<parent-owner>:<parent-branch>` gives how far the fork is behind upstream in one
request.

## 4. Zoom-out (existing modules)

- **`engine/sync.py`** (e01s01–s02): `run` and its lines. Contract kept: `WARN` lines, exit 1 on any warning. This
  story makes `run` also write a report file.
- **`Service.qml` / `Panel.qml`** (e01s01): fork list and switches. This story adds state rows and the badge.

## 5. Requirements

#### ADDED: R1 Run report

`run` writes `$XDG_STATE_HOME/omarchy-fork-maintenance/status.json` atomically after each fork:
`{"version": 1, "startedAt", "finishedAt", "forks": {"<slug>": {"at", "lines": [...], "warnings": [...]}}}`, keeping
the last entry of forks not in this run.

#### ADDED: R2 Status

`omarchy-fork-maintenance status --json` prints the `forks --json` fields and, per switched-on fork, `behind` (from
the compare API; `null` when it fails), `pr` (`null` or `{"number", "url", "draft", "checks": "passed" | "failed" |
"pending" | "none" | "unknown", "failed": [names]}`, using e01s02's rules for which checks count; `unknown` when the PR is known but reading its checks failed, which adds no needs-you row), `lastRun` (from the report) and
`needsYou`: a list of `{"kind", "text"}` with kinds `checks-failed`, `conflict` and `warning`, from the PR's checks and
the last run's warnings. `needsYouTotal` sums them.

#### ADDED: R3 Sync now

`run --fork <slug> --now` tends one fork treating the sync as due: upstream's news are merged onto `sync/upstream` and
pushed now, onto the open PR or into a new one, whatever the week says. Everything else follows the usual rules,
including the run lock.

#### ADDED: R4 Panel

- Needs-you rows first, each naming the fork and the reason, with a button that opens the PR or the fork on GitHub.
- Each switched-on fork's row shows "up to date" or "N behind upstream", its open PR as "#N checks passing / failing /
  running / none" (opens in the browser) and the last run's time, with a "Sync now" button that starts
  `run --fork <slug> --now` detached and refreshes the row when it ends.
- Switched-off forks stay listed below with their switch.
- The bar badge shows `needsYouTotal` from the report and lights while it is above zero; the service watches
  `status.json` (`FileView` with `watchChanges`) to update it without polling.

## 6. In scope

`engine/status.py`, `engine/sync.py` (report, `--now`), `omarchy-fork-maintenance`, `Service.qml`, `Panel.qml`,
`Model.js`, `README.md`, `tests/test_status.py`, `tests/test_sync.py`.

## 7. Out of scope

Settings per fork (e01s04), the agent's claim state (e01s05), remote runners (e01s07), notifications.

## 8. Data and contracts

`status.json` version 1 and `status --json` as above; later stories add fields only.

## 9. Design

`engine/status.py` builds the status from gh answers and the report as plain functions, so tests feed it JSON.
`Model.js` turns status into rows (pure, as omarchy-unsaved-work's `Model.js`). URLs shown come from GitHub and open
only when they start with `https://github.com/`.

## 10. Security

security: low. Read-only except "sync now", which runs the same rules as a scheduled run. Engine text is untrusted:
plain text only, URLs checked before opening.

## 11. Dependencies

None new.

## 12. Stack layer

Stacks on e01s02.

## 13. Steps

1. Failing tests: report written per fork and kept for forks not in the run; status from fixtures (behind, PR checks
   passed/failed/pending, needs-you from warnings); `--now` pushes upstream's news onto a PR pushed 2 days ago →
   verify: `python3 -I -m unittest discover -s tests -p 'test_status.py' -v` fails first.
2. Report and `--now` in `engine/sync.py` → verify: `python3 -I -m unittest discover -s tests -p 'test_sync.py' -v`
3. `engine/status.py` and `status --json` → verify: `python3 -I -m unittest discover -s tests -p 'test_status.py' -v`
4. Panel rows, needs-you, sync now, badge from the watched report → verify: `tests/run.sh`
5. On this machine → verify: `./omarchy-fork-maintenance status --json | jq -e '.forks | map(select(.enabled)) | all(has("behind") and has("pr") and has("needsYou"))'`

## 14. Tests

`tests/test_status.py` as step 1. `tests/test_sync.py` gains the `--now` case and the report case.

## 15. Observability

The report is the record of the last run per fork, readable with `jq`.

## 16. Performance

Per switched-on fork on panel open: one compare, one PR list, one checks read. Forty forks stay within a few seconds;
the engine runs them in parallel (up to 6 at a time).

## 17. Acceptance criteria

```gherkin
Scenario: A fork behind upstream with a PR whose checks failed
  Given fork me/app is 12 commits behind upstream and its sync PR #4 has a failed check "lint"
  When the panel opens
  Then the needs-you rows hold "me/app: sync PR #4 checks failed: lint"
  And me/app's row shows "12 behind upstream" and "#4 checks failing"

Scenario: Sync now skips the week
  Given me/app's sync PR was pushed 2 days ago and upstream has new commits
  When the user presses "Sync now" on me/app
  Then sync/upstream gets upstream's new commits as a merge commit, without force

Scenario: The badge follows the runs
  Given the last run warned for 2 forks
  Then the bar badge shows 2 without the panel being opened
```

## 18. Verification Script

1. `tests/run.sh`
2. Open the panel: each switched-on fork shows behind count, PR and checks.
3. Press "Sync now" on a fork with upstream news; its PR gains the merge.

## 19. Risks

- Compare across a large gap times out on GitHub's side: `behind` is `null` and the row says "behind: unknown".

## 20. Done when

All step verifies pass and the owner sees their forks' real state in the panel.

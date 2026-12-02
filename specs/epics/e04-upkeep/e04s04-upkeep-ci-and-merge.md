# e04s04 — Upkeep PRs merge once CI is green, failing CI fixed by the agent

## 1. Story

As the owner with "Merge when checks pass" on for a repo, I want its upkeep PR's failing CI fixed by the agent and
the PR squash-merged once CI is green, and what the run left on the runner released when it is over, so a run ends
merged, as `/maintain` runs do, and leaves nothing behind.

## 2. Type, risk, context

**type:** feat · **risk:** P1 (merges into the user's default branch) · **context:** CI judging shared with forks,
the CI phase of the upkeep loop, squash merge, release and sweep · **repo:** `ricardofelixb/omaintain` · **stack:**
on e04s03

Expected size: about 400 changed lines without tests, about 120 of them moved from engine/sync.py.

Accepted limits:

- CI is read when the hourly timer runs and after each fix agent's exit, so a green PR merges up to an hour after its
  checks pass.
- CI fixes are not reviewed again. The review was of the change, and the fix answers checks, as in orchestrate's jobs.
- A merge GitHub refuses (required reviews, a branch rule, a conflict with the default branch) needs the user, with
  gh's message. There is no `--admin` retry, as upkeep repos have no local checks.
- A draft PR (merge off) ends the loop when it opens. Its CI is not fixed, as `/maintain --no-merge` left a draft.
- A repo that needs the user keeps its clone until its next run, until upkeep is switched off for it, or for 7 days,
  whichever is first.
- The CI fix loop has a baked-in limit and no setting: it stops after 20 agent launches, counting every launch (each
  CI fix agent start, and no other). The repo then needs the user with the latest failed checks and the reason "still
  going after 20 rounds", as the fork review does, and the PR stays open. The review loop's launches (e04s03) are
  counted apart. A failure the change didn't cause holds the one-agent slot only until then, or until the user
  switches the repo off (R4).

## 3. Context

Today (orchestrate.ts:1837) a run marks its PR ready, has CI fixed until green, and squash-merges it unless
`--no-merge`. Its worktree is released once GitHub has the work. Owner's decision for e04: the same agent fixes
failing CI until the checks pass, within `MAX_LAUNCHES = 20` of e04s03. Nothing on the agent's side stops it before
that. Only real
failures (the agent process crashing, quota, a git or GitHub error) surface in the panel. Owner's later decision: the
loop is limited to 20 agent launches, baked in with no setting, as the fork review's is now. The plugin judges a commit's checks inside the fork
job: `Job.checks` → `judge`, `relevant`, `check_runs`, `statuses`, `required`, `workflows` and `first_seen`
(engine/sync.py:260 and :762 to :870), `GRACE` (:48). Those return `passed`, `pending`, `failed` or `missing` with
the failed names. Forks merge with `gh pr merge N --merge --delete-branch --match-head-commit`. The fork sweep
(`review.sweep`, `agents.leftovers`) never sees `upkeep/`, so upkeep needs its own sweep.

## 4. Zoom-out (existing modules)

- `engine/sync.py`: the judging methods above, used by `Job.settle` and the claim and review paths; `Job.local` stays
  in the job (local checks are the forks').
- `engine/upkeep.py`: the loop from e04s02 and e04s03.
- `engine/schedule.py:174` `wanted()`: kept while what upkeep left needs a sweep.
- `omaintain`: the timer's `run`.

## 5. Requirements

#### ADDED: R1 — CI judging shared

The GitHub side of `Job.checks` moves to `engine/ci.py` as functions of a slug and a sha: `judge(slug, sha,
first_seen, required_only=False)` and the helpers it needs, with `GRACE`. `sync.Job` calls them and behaves exactly as
before, and the existing fork tests pass unchanged. `Job.local` stays in engine/sync.py.

#### ADDED: R2 — the CI phase

After a ready PR opens, the phase is `checks`. Each timer run, before starting due repos, and each fix agent's
exit judge the PR's head:

- `pending` waits.
- `passed` merges: `gh pr merge N --squash --delete-branch --match-head-commit <sha>`, then the phase is `merged`.
- `failed` starts the agent in the run's clone with `prompts/upkeep-ci.md`. That prompt names the failed checks and
  gives the tail of `gh run view <id> --log-failed` for each, capped at `review.FINDINGS_MAX` in all. Its rule: fix
  the code so the checks pass with no behavior change. Its step commits, pushes plainly and goes back to `checks`.
  This repeats until the limit of R5.
- When the CI agent changes nothing, the engine reruns the failed jobs (`gh run rerun <id> --failed`) and goes back
  to `checks`, so a flaky check gets its rerun and a real failure goes back to the agent.
- A CI agent process that exits non-zero makes the repo need the user with the log's tail, and the PR stays open.
- `missing` needs the user with the same words the fork job uses.
- A PR closed or merged by someone else ends the loop as `closed` or `merged`.
- A merge GitHub refuses needs the user with gh's message.

#### ADDED: R3 — release and sweep

When a loop is over (`nothing`, `draft`, `merged`, `closed`), the run's clone, prompt files and temp folder go. Logs
and verdicts stay for `agents.KEPT` (7 days). Each timer run sweeps `upkeep/`:

- the files of a repo with upkeep off and no active loop;
- a needs-you clone older than 7 days;
- logs past `KEPT`.

A new run of a repo first removes that repo's earlier clone. `schedule.wanted()` also counts the repos whose files the
sweep still has to remove, so the timer stays until they are gone.

#### ADDED: R4 — switched off mid-run

With upkeep switched off for a repo, its next step ends the loop where it is. An open PR is left as it is, and the
clone is released. A running agent is not killed and its exit ends the loop.

#### ADDED: R5 — the limit

The state counts `ci_launches`: every CI fix agent start adds one (a rerun of failed jobs with `gh run rerun` is not a
launch). It starts at 0 when the PR opens. When the loop would start a 21st, it starts nothing: the repo needs the user
with `reason` "still going after 20 rounds", `ci` holding the latest failed check names and their log tail, and the PR
left open. The limit is `upkeep.MAX_LAUNCHES`, with no setting in the config or the panel.

## 6. In scope

`engine/ci.py` (new), `engine/sync.py` (the move), `engine/upkeep.py`, `engine/schedule.py`, `prompts/upkeep-ci.md`
(new), `omaintain`, `tests/test_upkeep_ci.py`, VERSION, manifest.json.

## 7. Out of scope

The panel (e04s05), local checks for upkeep repos, `--admin` merges.

## 8. Data and contracts

Phases added: `checks`, `fixing-ci`, `merged`, `closed`. State adds `"ci": {"failed": ["name", ...]}` and `"ci_launches": <int, 0 to 20>`, with no
round field and no setting for the limit.

## 9. Design

Moving the judging to a module of its own lets one implementation decide when a fork's and an upkeep PR's checks have
passed. It is a move, with `self` turned into arguments, and no change in what it decides. The CI phase is more
`step()` and `perform()` cases. The timer's run calls `upkeep.advance()` for every loop in `checks` before it starts a
due repo.

## 10. Security

The merge is pinned to the judged head (`--match-head-commit`), so a push after the judgment can't merge unjudged.
CI logs are text in a prompt file, and the limit bounds how long an agent holds the clone and the user's quota. Only `omaintain/upkeep-*` branches are pushed and deleted.

## 11. Dependencies

e04s03. omaintain-f9ca9b merged (it changes engine/checks.py, which the fork job's local checks use).

## 12. Stack layer

Engine, on e04s03.

## 13. Steps

1. Failing tests for the CI phase (pending, passed → squash merge, failed → fix → passed, failed → fix → failed → fix → passed, the 21st fix start refused, a fix that changed nothing (failed jobs rerun, not counted), a crashed CI agent, missing, closed by hand, merge refused), release, the sweep and the timer kept for it, switched off mid-run → verify: `python3 -I -m unittest discover -s tests -p 'test_upkeep_ci.py' -v`
2. engine/ci.py with sync.Job calling it, fork tests unchanged → verify: `python3 -I -m unittest discover -s tests -p 'test_sync.py' -v && python3 -I -m unittest discover -s tests -p 'test_merge.py' -v`
3. The CI phase, merge, release and sweep in engine/upkeep.py; prompts/upkeep-ci.md; the timer's run advances loops in `checks`; schedule.wanted → verify: `python3 -I -m unittest discover -s tests -p 'test_upkeep_ci.py' -v`
4. VERSION and manifest.json → verify: `tests/run.sh`

## 14. Tests

tests/test_upkeep_ci.py drives the loop with ci.judge and gh stubbed, and a temp state folder for the release and
sweep. The existing tests/test_sync.py and tests/test_merge.py guard the move.

## 15. Observability

`upkeep status` shows `checks` and `fixing-ci` with the failed names, then `merged` with the PR. The
timer's output says `upkeep <slug>: PR #N merged` or why it waits.

## 16. Performance

One judgment per waiting loop per hour: a check-runs read, as for each fork PR.

## 17. Acceptance criteria

```gherkin
Scenario: green and merged
  Given me/app has merge on and its upkeep PR #12 is open with checks passed at its head
  When the timer runs
  Then PR #12 is squash-merged with its branch deleted
  And me/app's clone and temp folder are gone

Scenario: CI fixed
  Given PR #12's check "test" failed
  When the timer runs
  Then the agent runs with the failed check's log
  And its change is committed and pushed to the PR's branch
  And the loop waits for checks again

Scenario: CI fixing stops after 20 launches
  Given the CI agent has started 20 times for PR #12 and its checks failed again
  When the timer runs
  Then no agent starts and PR #12 stays open
  And me/app needs you with the reason "still going after 20 rounds" and the failed check names

Scenario: the fork job is unchanged
  When the fork tests run
  Then they pass without edits
```

## 18. Verification Script

```bash
python3 -I -m unittest discover -s tests -p 'test_upkeep_ci.py' -v
tests/run.sh
```

## 19. Risks

- The move changing fork merges: it is a pure move and the fork tests are not edited. A reviewer checks the diff of
  engine/sync.py reads as removals plus calls.
- A merge race with the user: `--match-head-commit` refuses, and the next run judges again.

## 20. Done when

R1 to R5 hold, tests/run.sh passes with tests/test_sync.py and tests/test_merge.py unedited, and an own repo with merge
on gets its upkeep PR squash-merged after CI on this machine.

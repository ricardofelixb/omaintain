# e04s03 — The upkeep agent reviews its change before the PR opens

## 1. Story

As the owner, I want each upkeep change reviewed before its PR opens, for behavior kept, code not grown and a focused
diff, with findings going back to the agent until the review is clean or the loop reaches its fixed limit, so that what reaches my repo has passed the
same review `/maintain`'s jobs had.

## 2. Type, risk, context

**type:** feat · **risk:** P1 (decides what reaches a PR) · **context:** the upkeep loop's review phase · **repo:**
`ricardofelixb/omaintain` · **stack:** on e04s02, after omaintain-f9ca9b merges

Expected size: about 220 changed lines without tests.

Accepted limits:

- The reviewer is the upkeep agent with the same model and effort, as the owner decided. A second agent family can
  come in a later epic if wanted.
- The loop has a baked-in limit and no setting: it stops after 20 agent launches, counting every launch (the run's
  first agent start, each reviewer start, each fixer start, and a reviewer started again for want of a verdict). The
  repo then needs the user with the latest findings and the reason "still going after 20 rounds", as the fork review
  does. The agent and the reviewer have no way to give up before it. A loop that has not settled keeps the one-agent
  slot until then, so forks' conflict agents wait behind it. The user can also end it by switching the repo off
  (e04s04 R4).
- Otherwise only real failures stop the loop: an agent or reviewer process that exits non-zero (a crash, a quota or
  auth refusal), and git or GitHub errors.
- The reviewer prompt is shipped and not editable from the panel.

## 3. Context

Orchestrate's implement job goes implement, then review, then PR, with review findings going back to the implementer
until the review is clean. Owner's decisions for e04:

- The reviewer is the upkeep agent with its own model and effort.
- The self-review loops until the reviewer says clean, within a limit of 20 agent launches that is baked in, with no
  setting, as the fork review's now is (owner's later decision). Past it, and on real failures (the agent process
  crashing, quota, a git or GitHub error), the repo needs the user in the panel.

In the plugin, the fork loop's reviewer writes a verdict file whose first line is `VERDICT: clean|findings`, parsed by
`review.verdict()` (engine/review.py:55, `VERDICT` :21, findings capped at `FINDINGS_MAX` :20). The fork loop's
round limit (`rounds`, `round`, `with_findings(prompt, round_, findings)` :187) is a setting of the forks'. Upkeep's
limit is its own constant, `MAX_LAUNCHES = 20` in engine/upkeep.py, with no setting, so this story uses none of
those. Another job (omaintain-f9ca9b) is changing engine/review.py now. This story uses `verdict()` and `FINDINGS_MAX`
as they are on main when it starts.

## 4. Zoom-out (existing modules)

- `engine/upkeep.py` (e04s02): the pure `step()` and `perform()`, the state, the agent start, `upkeep step`.
- `engine/review.py`: `verdict()`, `FINDINGS_MAX`, `tail()`, nothing round-related (upkeep counts its own launches).
- `engine/agents.py`: `command(preset, prompt_path, facts, extra)` with `extra` `{verdict}` and `{sha}` for a
  reviewer's custom command.

## 5. Requirements

#### MODIFIED: R5 of e04s02 — the step after the agent

**Before:** a change is pushed and its PR opened at once.
**After:** a change goes to review (phase `reviewing`). The PR opens only on a clean verdict.

#### ADDED: R1 — the reviewer

The reviewer runs in the run's clone with `prompts/upkeep-review.md` and the pass text, so it knows the rules the
change had to keep. It reviews `git diff <base>..HEAD` for:

- behavior changed;
- the code grown;
- changes outside the chosen spots and the code they connect to;
- comment-only cuts;
- anything broken that the repo's own checks show.

It does not edit, commit or push. Its verdict file's first line is `VERDICT: clean` or `VERDICT: findings`, followed
by the findings. Its exit runs `omaintain upkeep step <slug>`.

#### ADDED: R2 — the loop

- A clean verdict pushes the branch and opens the PR (e04s02's draft or ready).
- Findings start the agent again in the same clone. Its prompt is the first prompt plus a "Review findings" section
  that holds this verdict's findings in place of any earlier ones. Its rule: fix each finding, or say in the summary
  why a finding is wrong. Its step commits and the reviewer runs again. This repeats until the limit of R4.
- A reviewer that exits 0 without a verdict line is run again.
- An agent or reviewer process that exits non-zero makes the repo need the user with the log's tail. The clone is
  kept.
- A fix that changes nothing is reviewed again. The reviewer sees the agent's summary saying why.

#### ADDED: R3 — status

`upkeep status --json` adds `findings` (the latest verdict's, capped at `FINDINGS_MAX`) to a repo's state, and the
reviewer's log as `log` while it runs.

#### ADDED: R4 — the limit

`MAX_LAUNCHES = 20` in engine/upkeep.py, with no setting in the config or the panel. The state counts `launches`: every
agent start of the run adds one (the first agent, each reviewer, each fixer, a reviewer started again with no
verdict). When the loop would start a 21st, it starts nothing: the repo needs the user with `reason` "still going after
20 rounds", `findings` holding the latest verdict's findings, and the clone kept. No PR opens, since no clean
verdict was given. The counter belongs to the run and starts at 0 with each new run.

## 6. In scope

`engine/upkeep.py`, `prompts/upkeep-review.md` (new), `prompts/upkeep.md` (the findings section),
`tests/test_upkeep_review.py`, VERSION, manifest.json.

## 7. Out of scope

CI and merge (e04s04), a reviewer choice of its own, editable prompts, any setting for the limit.

## 8. Data and contracts

State fields added: `"findings": "<text, at most FINDINGS_MAX chars>"`, `"launches": <int, 0 to 20>`, `"phase":
"reviewing" | "fixing"`. Verdict file `upkeep/<owner>-<name>.verdict-<YYYYMMDD-HHMMSS>.md`, one per reviewer start.
There is no `round` or `rounds` field and no setting for the limit.

## 9. Design

The phases extend the pure `step()` of e04s02: `implementing → reviewing → (fixing → reviewing)* → PR`, with `needs-you` only on a process or git/GitHub failure, or when the next start would be the 21st of the run (R4).
Verdict parsing comes from `review.verdict()`, not a copy, so one format holds for both loops. The findings section of
the prompt is upkeep's own, so it doesn't depend on the fork loop's round-numbered `with_findings`.

## 10. Security

The reviewer has no push or gh instruction. The findings are text in a prompt file, never a shell argument. The limit bounds how long an agent holds the repo's
clone and the user's agent quota.

## 11. Dependencies

e04s02. omaintain-f9ca9b merged. It does not depend on the job removing the fork review's round limit, and doesn't
conflict with it.

## 12. Stack layer

Engine, on e04s02.

## 13. Steps

1. Failing tests for: clean (the PR opens); findings, then clean after the fix; findings again after a fix that changed nothing; no verdict (the reviewer runs again); a crashed reviewer and a crashed fixer (needs you); the 21st start refused with the reason and the latest findings; and a state with no round field → verify: `python3 -I -m unittest discover -s tests -p 'test_upkeep_review.py' -v`
2. The reviewing and fixing phases in step() and perform(), the reviewer start, prompts/upkeep-review.md, the findings section → verify: `python3 -I -m unittest discover -s tests -p 'test_upkeep_review.py' -v`
3. Status fields; VERSION and manifest.json → verify: `tests/run.sh && ! grep -nEiw 'rounds?' prompts/upkeep.md prompts/upkeep-review.md engine/config.py`

## 14. Tests

tests/test_upkeep_review.py drives step() through each path with stub verdict files. One test runs five
findings-then-fix cycles and checks the loop is still going and does not need the user, and one runs findings until
the 20th launch and checks the 21st start does not happen: the repo needs you with "still going after 20 rounds" and
the latest findings. One end-to-end path
runs in a temp repo with stub agents, the same harness as tests/test_upkeep_run.py.

## 15. Observability

The phase, the latest findings and each agent's log path show in `upkeep status`.

## 16. Performance

Each review and each fix waits for the one-agent slot. At most 20 agent starts hold it for one run.

## 17. Acceptance criteria

```gherkin
Scenario: findings fixed
  Given the agent's change of me/app is under review
  When the reviewer writes "VERDICT: findings" with one finding
  Then the agent runs again with that finding
  And after its change the reviewer runs again
  And on "VERDICT: clean" the PR opens

Scenario: findings keep the loop going within the limit
  Given the reviewer has written findings five times
  When it writes "VERDICT: findings" again
  Then the agent runs again with those findings

Scenario: the loop stops after 20 launches
  Given the run has started its agents 20 times and the 20th reviewer wrote "VERDICT: findings"
  When its step runs
  Then no agent starts and no PR opens
  And me/app needs you with the reason "still going after 20 rounds" and those findings

Scenario: the reviewer crashed
  When the reviewer exits 1 with "usage limit reached"
  Then no PR opens and me/app needs you with that log line
```

## 18. Verification Script

```bash
python3 -I -m unittest discover -s tests -p 'test_upkeep_review.py' -v
tests/run.sh
```

## 19. Risks

- engine/review.py renames from omaintain-f9ca9b, or the round-limit removal: this story uses only `verdict()` and
  `FINDINGS_MAX`, and starts after omaintain-f9ca9b merges.
- A reviewer and agent that never agree hold the one-agent slot for up to 20 launches, then the repo needs the user.
  The prompts make that rare: the reviewer judges only the five points of R1, and the agent may answer a wrong
  finding in its summary. The user can also switch the repo off.

## 20. Done when

R1 to R4 hold, tests/run.sh passes, and the limit is a constant with no setting.

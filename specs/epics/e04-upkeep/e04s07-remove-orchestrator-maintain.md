# e04s07 — Remove /maintain and its LaunchAgents once the plugin runs upkeep

## 1. Story

As the owner, I want `/maintain` gone from the orchestrator and its LaunchAgents gone from the mac mini once Omaintain
runs upkeep for agents-app, exac and nsc, so that each repo's upkeep runs once, from one place.

## 2. Type, risk, context

**type:** chore · **risk:** P2 (removal; a missed LaunchAgent would run a removed command and fail harmlessly) ·
**context:** the orchestrator pi extension, its tests and docs, the mac mini's LaunchAgents · **repo:**
`ricardofelixb/orchestrator` (code) and the mac mini (LaunchAgents, not in any repo) · **stack:** after e04s06 is
released

Expected size: about 350 removed lines, nothing added but doc lines.

Accepted limits:

- The LaunchAgents live only on the mac mini (`~/Library/LaunchAgents`), so their removal is a step on that machine
  and is checked over ssh. No repo change records it.
- The three repos move to the plugin's one shared upkeep schedule (Monday and Thursday 03:00 by default) and leave
  their own days (agents-app Mon+Thu, exac Tue+Sat, nsc Wed), as the owner decided for one shared schedule.
- Jobs that `/maintain` started and that are still open in the orchestrator's state are left for its usual cleanup.

## 3. Context

Today `pi -p --no-session "/maintain"` is run by LaunchAgents on the mac mini: agents-app Mon+Thu 03:00, exac Tue+Sat
03:00, and nsc Wed 03:00 with `--no-merge`. In ~/Projects/orchestrator:

- pi/extensions/orchestrate.ts: the header comment at :36; the Job field `maintain?: string` at :100; its use at :1462
  (`const synced = job.maintain ? "left as it is" : await sync(...)`); `MAINTAIN` at :114, `SOURCE` at :121; the
  `UNCOUNTED` and `MAX_LINES` at :127 and :133, which implement's size check also uses; `maintain()` at :1800;
  `pi.registerCommand("maintain", ...)` at :2059.
- tests/orchestrate-maintain.test.mjs, and the /maintain test at tests/orchestrate-story.test.mjs:58.
- pi/README.md:49-53 (Scheduled upkeep), and lines 3-10 of the docs folder's task list, the section "Replace
  overnight-agents with a nightly maintain run".

CI runs `node --test tests/orchestrate-*.test.mjs`.

## 4. Zoom-out (existing modules)

orchestrate.ts's job model and implement flow stay. Only what serves `/maintain` goes. `MAX_LINES` (:127, used at
:1586 and :1610) and `UNCOUNTED` (:133, used at :1077 and :1079) stay, as implement's size check uses them.

## 5. Requirements

#### REMOVED: `/maintain`

`maintain()`, `MAINTAIN`, `SOURCE`, the `maintain` command, the Job's `maintain` field and its branch at :1462 (the
sync then always runs), the header comment's `/maintain` line, tests/orchestrate-maintain.test.mjs and the /maintain
test in tests/orchestrate-story.test.mjs. pi/README.md's paragraph becomes one line pointing to Omaintain's Upkeep,
and the task list's "Replace overnight-agents with a nightly maintain run" section goes.

#### REMOVED: the LaunchAgents

The mac mini's LaunchAgents that run `/maintain` are unloaded (`launchctl bootout gui/$(id -u) <plist>`) and their
plists deleted.

#### ADDED: R1 — the gate

Nothing is removed until the plugin shows, for agents-app, exac and nsc, upkeep switched on with at least one run, and
merge on for agents-app and exac and off for nsc, as `/maintain` had them.

## 6. In scope

The orchestrator files above; the mac mini's `~/Library/LaunchAgents`.

## 7. Out of scope

Anything in Omaintain; the orchestrator's other commands and the mac mini's other LaunchAgents.

## 8. Data and contracts

None.

## 9. Design

A pure removal. If a test outside the two named files exercises `job.maintain`, it goes with that branch.

## 10. Security

Nothing new. Fewer scheduled agents with push rights on the mac mini.

## 11. Dependencies

e04s01 to e04s06 released, and the gate (R1) met on the plugin's runner.

## 12. Stack layer

Orchestrator repo and the mac mini, after e04s06.

## 13. Steps

1. Check the gate on the plugin's runner → verify: `"${OMAINTAIN:-$HOME/.local/share/omaintain/omaintain}" upkeep status --json | jq -e '[.repos[] | select(.enabled and .phase != null and ((.slug | test("/(agents-app|exac)$")) and .merge or (.slug | test("/nsc$")) and (.merge | not)))] | length == 3'`
2. Remove `/maintain` from orchestrate.ts, its tests and docs → verify: `cd "${ORCHESTRATOR_REPO:?path to the orchestrator checkout}" && ! git grep -n '"/maintain\|registerCommand("maintain"' -- ':!specs' && test ! -e tests/orchestrate-maintain.test.mjs && node --test tests/orchestrate-*.test.mjs`
3. Unload and delete the LaunchAgents on the mac mini → verify: `ssh "${MAC_MINI:?ssh host of the mac mini}" 'test -d ~/Library/LaunchAgents && ! grep -ls /maintain ~/Library/LaunchAgents/*.plist && ! launchctl list | grep -qi maintain'`

## 14. Tests

The orchestrator's test suite passes without the /maintain tests. The gate and the ssh check are the checks for the
parts outside the repo.

## 15. Observability

None new.

## 16. Performance

None.

## 17. Acceptance criteria

```gherkin
Scenario: one place runs upkeep
  Given the plugin has run upkeep for agents-app, exac and nsc
  When /maintain and its LaunchAgents are removed
  Then the orchestrator's tests pass
  And the mac mini has no LaunchAgent naming /maintain
```

## 18. Verification Script

```bash
cd "${ORCHESTRATOR_REPO:?path to the orchestrator checkout}"
! git grep -n '"/maintain\|registerCommand("maintain"' -- ':!specs'
node --test tests/orchestrate-*.test.mjs
ssh "${MAC_MINI:?ssh host of the mac mini}" 'test -d ~/Library/LaunchAgents && ! grep -ls /maintain ~/Library/LaunchAgents/*.plist'
```

## 19. Risks

- Removing before the plugin has run: the gate is the first task and blocks the rest.
- A LaunchAgent with another name: the check greps the plists' content, not their names.

## 20. Done when

The gate held, the orchestrator's PR removing `/maintain` is merged with green CI, and the mac mini has no /maintain
LaunchAgent.

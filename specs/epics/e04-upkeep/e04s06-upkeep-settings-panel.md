# e04s06 — The gear opens the Upkeep settings: weekdays, hour, agent, model and effort

## 1. Story

As an Omaintain user on the Upkeep tab, I want the gear to turn the card to the upkeep settings: the weekday chips,
the hour, and the upkeep agent with its model and effort. Then I can change when and with what upkeep runs without
touching my fork settings, and the README should tell me what Upkeep does.

## 2. Type, risk, context

**type:** feat · **risk:** P2 (panel and docs) · **context:** Panel.qml back, Service.qml, Model.js, README.md ·
**repo:** `ricardofelixb/omaintain` · **stack:** on e04s05

Expected size: about 250 changed lines without tests.

Accepted limits:

- The upkeep settings have no tabs of their own. Schedule and agent sit on one page.
- There is no setting for how long review or CI fixing goes on: each loop stops after 20 agent launches, baked in.
- The machine choice stays in the fork settings' Machines tab, as one runner serves both.

## 3. Context

Owner's decisions for e04: the gear flips to the settings of whichever front tab shows. On Forks that is today's
settings tabs (sync, agent, review, machines; ButtonGroup at Panel.qml:891, `view.tab`). On Upkeep it is the upkeep
settings: the schedule (weekdays plus an hour, as day chips; Monday and Thursday 03:00 by default) and the agent,
model and effort, fully independent of the fork settings. Today the back holds the fork schedule rows (`syncEvery`,
`syncWeekday`, `syncHour`, around Panel.qml:963), the `harness` and `tuning` components (:102, :169) used by the agent
and review sections, and Service.qml's `setAgent`, `setCustomAgent`, `setTuning(forReview, flag, value)`,
`setSchedule(field, value)` and `listRoles()` with the models listing.

## 4. Zoom-out (existing modules)

- `Panel.qml`: `view` (:376) with `flipped` and `tab`, the back column, `harness`, `tuning`, `agentSection`.
- `Service.qml`: `change()`, `note()`, the agent setters, `listRoles()`, `upkeep` (e04s05).
- `Model.js`: `WEEKDAYS`, `weekdayLabel`, `hourOptions`, `settingsPlaceholder`.
- `README.md`: sections from "## Conflicts" to "## Development".

## 5. Requirements

#### MODIFIED: the gear

**Before:** the gear always turns the card to the fork settings.
**After:** the gear turns the card to the settings of the front tab showing. Forks shows the fork settings unchanged,
and Upkeep shows the upkeep settings. The back's title says which ("Fork settings", "Upkeep settings").

#### ADDED: R1 — the upkeep schedule

There are 7 day chips (Monday to Sunday, in `Model.WEEKDAYS` order), the chosen ones marked, and an hour choice
(00:00 to 23:00). A chip click saves `upkeep schedule --weekdays <the new set>`. The last chosen chip can't be
cleared. The hour saves `upkeep schedule --hour H`. A refused save shows the engine's reason under the row, as fork
settings do.

#### ADDED: R2 — the upkeep agent

The agent choice, model and effort work as the fork agent's do (installed harnesses, a custom command, the models
listing), saving through `upkeep agent ...`. They show the upkeep agent's summary from `upkeep status --json`. A change
here leaves the fork agent and the reviewer as they are.

#### ADDED: R3 — the README

A "## Upkeep" section says:

- what a run does: the folder rotation, the simplify prompt, review until clean, draft or merge, CI fixed until green, and that only process or git/GitHub failures need the user;
- which repos it lists (the user's own non-fork repos) and why forks are left out;
- the schedule and agent defaults, and the `omaintain upkeep` commands;
- that the run is the scheduled code upkeep formerly run as `/maintain`.

## 6. In scope

`Panel.qml` (back), `Service.qml`, `Model.js`, `README.md`, `tests/panel/shell.qml`, `tests/panel/helper`, VERSION,
manifest.json.

## 7. Out of scope

Any setting for the loop limit; a separate upkeep runner.

## 8. Data and contracts

Service.qml gains `setUpkeepWeekdays(list)`, `setUpkeepHour(h)`, `setUpkeepAgent(id)`,
`setUpkeepCustomAgent(command)` and `setUpkeepTuning(flag, value)`, each through `change()` with targets
`upkeep-schedule` and `upkeep-agent`. Model.js gains `toggledWeekdays(chosen, day)`, which returns the new set in week
order, or the same set when the day is the last one chosen.

## 9. Design

The agent rows reuse `harness` and `tuning` with a parameter for where they save, so the upkeep agent is no copy of the
fork agent's QML. The weekday chips are new; the hour reuses `Model.hourOptions`.

## 10. Security

Values reach the helper as list arguments. A custom command is checked by the engine (`agents.custom_problem`).

## 11. Dependencies

e04s05.

## 12. Stack layer

Panel and docs, on e04s05.

## 13. Steps

1. Failing panel tests for `toggledWeekdays`, the commands each setter sends, and a refused save shown → verify: `tests/run.sh`
2. Service.qml setters and Model.js `toggledWeekdays` → verify: `tests/run.sh`
3. Panel.qml: the gear by front tab, the upkeep page with chips, hour and the shared agent rows → verify: `tests/run.sh`
4. README "## Upkeep"; VERSION and manifest.json → verify: `grep -q '^## Upkeep' README.md && tests/run.sh`

## 14. Tests

tests/panel/shell.qml with the stub helper checks the commands and the saved answers shown. qmllint covers Panel.qml.
The owner checks the page by eye on this machine.

## 15. Observability

A refused save shows the engine's words under its row.

## 16. Performance

Nothing new beyond one save per click.

## 17. Acceptance criteria

```gherkin
Scenario: the gear follows the tab
  Given the Upkeep tab shows
  When I click the gear
  Then the card shows "Upkeep settings" with chips Mon and Thu chosen and 03:00

Scenario: adding a day
  When I click the Sat chip
  Then "upkeep schedule --weekdays monday,thursday,saturday" runs
  And the fork schedule is unchanged

Scenario: the last day stays
  Given only Mon is chosen
  When I click Mon
  Then nothing is saved and Mon stays chosen
```

## 18. Verification Script

```bash
grep -q '^## Upkeep' README.md
tests/run.sh
```

## 19. Risks

- Sharing `harness` and `tuning` could change the fork agent rows: the existing panel tests guard them, unedited.

## 20. Done when

R1 to R3 and the modified gear hold, tests/run.sh prints "panel: ok", and the owner sees the upkeep settings page on
this machine.

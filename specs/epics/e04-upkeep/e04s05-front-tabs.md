# e04s05 — The panel's front has Forks and Upkeep tabs, with the rows that are off folded away

## 1. Story

As an Omaintain user, I want the panel's front to have a Forks tab and an Upkeep tab. Each should list the rows that
are on first and fold the rest into one closed "Off <count>" row. An upkeep row should open a strip with "Merge when
checks pass" and Run now. Then I can switch upkeep on for one of my repos with one click and see how its runs go,
and the panel stays quiet.

## 2. Type, risk, context

**type:** feat · **risk:** P2 (panel only; the engine commands exist) · **context:** Panel.qml front, Service.qml,
Model.js · **repo:** `ricardofelixb/omaintain` · **stack:** on e04s04, after omaintain-f9ca9b's fork row changes merge

Expected size: about 400 changed lines without tests (Panel.qml about 200, Service.qml about 130, Model.js about 70).

Accepted limits:

- The Upkeep tab lists the repos when it is first shown and on each refresh, not live.
- The "Off <count>" fold is closed whenever the panel opens. It does not remember being opened.
- An upkeep row shows the state of the repo's last loop only, not a history of runs.
- The upkeep strip has no "Stop" for a running loop. Switching the repo off ends it at its next step (e04s04 R4).
- The front tab is kept while the panel is open, and Forks shows each time the panel opens.

## 3. Context

Owner's decisions for e04 (the front): two tabs at the top, "Forks" and "Upkeep". Forks lists the forks as today.
Upkeep lists the user's own non-archived repos that are not forks (`omaintain upkeep status --json`, e04s01 R3 and
e04s02 R6). In both tabs the rows that are on sit at the top. Every row that is off folds into one collapsed "Off
<count>" row at the bottom, closed by default. Clicking a row opens its strip: a fork's sync options as today, and for
an upkeep repo "Merge when checks pass" (on is a squash merge, off a draft PR). There is no "Add repo" dropdown.

Today the front (Panel.qml:449) is a `PanelHero`, the needs-you rows (`needRow`, :526) and one Repeater of fork rows
over `root.rowSlugs` (:561). A fork row has a `ToggleSwitch` calling `forks.setEnabled` and opens its `strip` (:711)
only when enabled. `Model.ordered(forks)` (Model.js:89) puts enabled forks first. Service.qml lists with `forks --json`
or `status --json` (`refresh(detailed)` :173, `apply` :208) and switches through a queue (`setEnabled` :252,
`nextSwitch`, `switched`). Settings changes go through `change(command, target)` (:317). The badge counts
`Model.badgeTotal(report, slugs)` (:209). omaintain-f9ca9b is changing the fork rows now, so this story starts after
it merges and keeps the fork rows as they are then.

## 4. Zoom-out (existing modules)

- `Panel.qml`: `view` (:376), the front column, `forkRow`, `strip`, `root.expandedSlug`, `root.rowSlugs`.
- `Service.qml`: `refresh`, `apply`, `setEnabled`, the switch queue, `change`, `badgeCount`.
- `Model.js`: `ordered`, `forkOf`, `switchable`, `summary`, `badgeTotal`.
- `tests/panel/shell.qml` and `tests/panel/helper`: the Model and Service tests with a stub helper.

## 5. Requirements

#### MODIFIED: the front

**Before:** the front lists the forks, the enabled first, every fork a full row.
**After:** under the hero a two-button tab bar, "Forks" and "Upkeep", shows one list:

- Forks lists the forks as before, but only those on are full rows.
- Upkeep lists the upkeep repos, those on as full rows.

In both, the rows that are off sit under one row "Off <count>", closed by default, whose click opens or closes them.
With no row off, there is no fold. Switching a row on moves it up, and switching one off moves it into the fold.

#### ADDED: R1 — upkeep rows

An upkeep row shows the repo's slug, its switch, and its state, made from `upkeep status`:

- on, never run: "next run <weekday> <hh>:00";
- implementing, reviewing, checks, fixing: "working on `<folder>`" and the phase;
- draft, open or merged: "PR #N" with a link;
- nothing: "nothing worth changing in `<folder>`";
- needs-you: the reason, in the urgent colour.

The switch calls `omaintain upkeep on|off <slug>` through the same queue fork switches use, so switches stay in click
order.

#### ADDED: R2 — the upkeep strip

Clicking an upkeep row that is on opens its strip, one strip open at a time across both tabs. The strip holds:

- "Merge when checks pass", calling `upkeep merge <slug> on|off`;
- Run now, calling `upkeep run --repo <slug> --now`, disabled while its loop is active;
- the PR link and the log path when there are any.

#### ADDED: R3 — the badge and the hero

Upkeep repos that need the user count in the badge, and they show among the needs-you rows with the reason and a link
to the Upkeep tab. The hero's summary for the Upkeep tab counts the repos on and those that need the user.

## 6. In scope

`Panel.qml` (front only), `Service.qml`, `Model.js`, `tests/panel/shell.qml`, `tests/panel/helper`, VERSION,
manifest.json.

## 7. Out of scope

The gear and the Upkeep settings (e04s06), engine changes.

## 8. Data and contracts

Service.qml gains `upkeep` (the last `upkeep status --json` answer), `upkeepFailed`, `setUpkeep(slug, on)`,
`setUpkeepMerge(slug, on)`, `runUpkeep(slug)`. Model.js gains `split(rows) → {on: [...], off: [...]}`,
`upkeepLine(repo, schedule)` and `upkeepNeeds(upkeep)`. Panel.qml holds `view.front` (`"forks" | "upkeep"`) and
`view.offOpen`.

## 9. Design

The two tabs share one row shape (switch, title, line, strip) and the fold, so `split` and the fold row are written
once and fed the forks or the upkeep repos. The upkeep listing is a second Process beside `listProcess`, run when the
Upkeep tab first shows and on each refresh after, so the Forks tab's listing is unchanged.

## 10. Security

Slugs reach the helper as list arguments, never through a shell. Links are GitHub URLs built from the slug and PR
number.

## 11. Dependencies

e04s01 to e04s04 (the commands and status fields). omaintain-f9ca9b's fork row changes merged.

## 12. Stack layer

Panel, on e04s04.

## 13. Steps

1. Failing panel tests: `split`, `upkeepLine` for each state, the badge counting upkeep needs, the switch queue sending `upkeep on`, and the merge and Run now commands → verify: `tests/run.sh`
2. Model.js `split`, `upkeepLine`, `upkeepNeeds`; Service.qml upkeep listing and setters → verify: `tests/run.sh`
3. Panel.qml front tabs, the shared fold, upkeep rows and strip, needs-you rows for upkeep → verify: `tests/run.sh`
4. VERSION and manifest.json → verify: `tests/run.sh`

## 14. Tests

tests/panel/shell.qml adds Model expectations and Service calls against tests/panel/helper answering `upkeep status
--json` with fixtures for each state. qmllint covers Panel.qml. A look at the panel on this machine checks the tabs,
the fold and the strip by eye.

## 15. Observability

The upkeep row's line and its log path are the user's window into a run.

## 16. Performance

One more helper call per refresh while the Upkeep tab has been shown.

## 17. Acceptance criteria

```gherkin
Scenario: switching a repo on
  Given the Upkeep tab lists me/app under "Off 5", closed
  When I open the fold and switch me/app on
  Then me/app moves above the fold, which reads "Off 4"
  And its line reads "next run Monday 03:00"

Scenario: the strip
  When I click me/app's row
  Then its strip shows "Merge when checks pass", off
  And switching it on runs "upkeep merge me/app on"

Scenario: forks fold too
  Given 3 forks on and 12 off
  Then the Forks tab shows 3 rows and "Off 12", closed
```

## 18. Verification Script

```bash
tests/run.sh
```

## 19. Risks

- Conflicts with omaintain-f9ca9b's row work: the story starts after it merges.
- Panel.qml growth: the shared row and fold keep the tabs from doubling the row code.

## 20. Done when

R1 to R3 and the modified front hold, tests/run.sh prints "panel: ok", and the owner sees the tabs, the fold and the
upkeep strip in the panel on this machine.

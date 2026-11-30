# e03s01 — After a merge, the fork's copies on this machine update themselves

## 1. Story

As someone with one Omarchy laptop who switched a fork on, I want the copies of that fork on my laptop (an Omarchy
plugin I installed from it, a clone I work in) to update themselves after its sync PR merges, with nothing to set up,
so the loop from upstream's change to the code I run is automatic.

## 2. Type, risk, context

**type:** feat · **risk:** P1 (it moves the user's own working copies; fast-forward only, and only when clean) ·
**context:** finding copies by remote URL, plugin update, fast-forward, the run, settings, panel · **repo:**
`ricardofelixb/omarchy-fork-maintenance` · **stack:** stacks on e02s02

Expected size: about 400 changed lines without tests.

Accepted limits:

- Clones are looked for only in the folders of R2, not across the whole home folder; a clone kept elsewhere is found
  once its folder is added to the list.
- A copy is updated by the run on the machine that runs the maintenance; another machine is e03s02's.
- A merge made outside the plugin (by hand on GitHub, or a push) reaches the copies at the next run, not at once:
  the run is the scheduled exception to reacting to events.
- A linked git worktree (`.git` file) is skipped; its main clone is the copy.
- The fork's update command runs once in each copy that updated, so a fork with a plugin copy and a clone runs it
  twice, each in its own folder.
- A copy left alone or a failed update command shows on the fork's card but is not counted as needing the user: the
  fork itself is fine.
- After an update, Omarchy's own `omarchy plugin update` reloads the shell's plugins; a running plugin process that
  needs more than that (a daemon it started) needs the fork's update command.
- A push to the fork's default branch landing between the plugin copy's check and Omarchy's own fetch is merged
  unchecked, and loses a file only if it also adds a path matching an ignored local file: it needs a push to the
  user's own fork in those seconds, and closing it would replace Omarchy's own update with its internal commands.

## 3. Context

e01 merges each switched-on fork's sync PR on the runner, e02 lets an agent resolve and a second agent review the
conflicts; the merged code still has to reach the user's machines by hand. The owner's decisions 1 to 3 for e03: the
plugin finds what came from a switched-on fork by remote URL, with nothing listed by hand; an Omarchy plugin installed
from the fork updates with Omarchy's own `omarchy plugin update <id>`; a clone fast-forwards only when clean and on
its default branch, else it is shown as left alone with the reason; each fork may have one optional update command;
one switch, "Update my machines after a merge", on by default. Owner's guardrail: a user with one Omarchy laptop gets
the full value with zero setup, and every setting needs a reason a typical user would change it.

Omarchy's plugin CLI on this machine (2026-11-29, `omarchy plugin --help` and `/usr/share/omarchy/bin/omarchy-plugin-update`):
`omarchy plugin update [id] [--yes]` updates a git-managed plugin in `~/.config/omarchy/plugins/<id>`: `git fetch
origin HEAD`, `merge --ff-only FETCH_HEAD`, runs `omarchy-plugin-validate` and rolls back with `reset --hard
ORIG_HEAD` when the new version fails it, then `omarchy-shell shell rescanPlugins`. It refuses without a terminal
unless `--yes` is given, and refuses a plugin with local changes. Omarchy's installer creates `~/Work`
(`/usr/share/omarchy/install/user/mise-work.sh`), Omarchy's own place for work folders.

**Where clones are looked for.** Omarchy names one work folder, `~/Work`, and has no projects folder beyond it; users
keep clones in a handful of usual places. The default list is `~/Work` first, then the usual clone homes that exist:
`~/Projects`, `~/projects`, `~/Code`, `~/code`, `~/src`, `~/dev`, `~/git`, `~/repos`, each searched up to three levels
down (`~/Projects/forks/<repo>` is two), plus the home folder's direct children (`git clone` run in `~`). The search
follows no symlinks, skips hidden folders and `node_modules`, and stops at a repository's root. Measured here: under a
tenth of a second for 362 folders. A whole-home scan would walk caches, mail and media and find the engine's own
throwaway clones; the list is short, names no one's layout, and finds the owner's clones (`~/Projects/forks/*`,
`~/Projects/omarchy_ytmusic`) without being told. One setting, "Folders with your clones", replaces the list for a
user who keeps clones elsewhere (for example `/srv/code`), the one reason to change it.

## 4. Zoom-out (existing modules)

- **`engine/sync.py`** (e01s01–e02s01): `run_forks` tends each switched-on fork and leaves the report `status.json`.
  This story adds an update step after all forks are tended.
- **`engine/config.py`** (e01s01–e02s02): `SETTINGS` per fork (booleans), cadence, agent, review. This story adds the
  `updates` section and the per fork `updateCommand`.
- **`engine/status.py`** (e01s03): what the panel shows per fork. This story adds each fork's copies here.
- **`Panel.qml`**, **`Service.qml`**, **`Model.js`** (e01s03–e02s02): fork cards, settings. This story adds the
  Updates section and each card's copies line.

## 5. Requirements

#### ADDED: R1 Copies of a fork

A copy of a switched-on fork on this machine is either:

- a **plugin copy**: a direct child of `~/.config/omarchy/plugins` that is a git checkout whose `origin` is the fork;
- a **clone**: a git repository found in the folders of R2 with a remote whose URL is the fork.

URLs match on GitHub's `owner/repo`, case-insensitively, from the `https://github.com/o/r(.git)`,
`git@github.com:o/r(.git)` and `ssh://git@github.com/o/r(.git)` forms. A clone under the Omarchy plugins folder counts
once, as a plugin copy.

#### ADDED: R2 Folders with your clones

`updates.folders` in `config.json`, absent by default: absent means the default list of section 3. Each entry is a
`~/`-relative or absolute path; a missing folder is skipped. `updates folders <path>…` sets the list, `updates folders
default` removes it.

#### ADDED: R3 Updating a copy

Given the fork's default branch and its head on GitHub, for each copy whose `HEAD` is not already that head:

- **plugin copy**: `omarchy plugin update <id> --yes`. The copy is updated when its `HEAD` equals the head afterwards
  (whatever the command's exit code, so a shell reload that can't run does not count as a failure); else it is left
  alone with the command's last error line.
- **clone**: left alone, with its reason, when it is on another branch (`on branch <b>`), when its branch tracks
  another remote (`tracks <remote>`), when tracked files have changes (`uncommitted changes`), or when a merge, rebase,
  cherry-pick or revert is in progress (`<operation> in progress`). Else `git fetch <remote> <branch>` and `git merge
  --ff-only FETCH_HEAD`; a merge git refuses leaves it alone with `has commits the fork lacks` or git's own last line
  (an untracked file in the way).

Git runs with `GIT_TERMINAL_PROMPT=0` and `GIT_SSH_COMMAND="ssh -oBatchMode=yes"`, as Omarchy's own plugin commands
do, and a 60 second timeout per fetch; a failed fetch leaves the copy for the next run with `fetch failed`. Nothing
is ever reset, stashed, rebased or force-updated.

#### ADDED: R4 The fork's update command

`set <slug> update-command "<command>"` stores a single-line command in the fork's settings (`updateCommand`); `set
<slug> update-command none` removes it; none by default. After a copy updates (not when it was current or left alone)
the command runs in the copy's folder through the user's login shell (`$SHELL -lc`), with a 15 minute timeout, its
output appended to `updates.log` in the state folder. A non-zero exit or a timeout is recorded on that copy as
`update command failed (exit N)` or `update command timed out`.

#### ADDED: R5 The switch and the run's step

`updates.enabled`, absent means on; `updates on|off` sets it. With it on, each run, after all forks are tended,
updates this machine's copies of every switched-on, unarchived fork: one `gh api` read per fork for its default
branch's head, then R3 for each copy not at it. A copy at the head costs no network. The step's lines go into the
run's log and its failures are WARN lines, like the rest of the run. `updates now [--fork <slug>]` runs the step
alone.

`copies --json` prints, without changing anything, `[{"fork", "path", "kind": "plugin"|"clone", "at": <sha>}]` for
this machine's copies of the switched-on forks. Each run's step writes `copies.json` in the state folder: per fork
`{"head", "at", "copies": [{"path", "kind", "state": "updated"|"current"|"left-alone"|"failed", "reason",
"command": null|"ok"|<failure>}]}`; `status --json` gives each fork its `copies` from it.

#### ADDED: R6 Panel

- An Updates section with the switch "Update my machines after a merge" and one line naming the folders searched, with
  "Change" opening a text field for R2 (empty restores the default).
- Each fork card shows its copies here in one line ("2 copies updated", "1 copy left alone") that expands to each
  copy's path, kind, state and reason; a fork with no copy shows nothing.
- Each fork's settings gain a field "After an update, run" (empty means nothing), with a hint that it runs in each
  updated copy's folder.

#### ADDED: R7 README

A section "Your machines stay updated" says what counts as a copy, where clones are looked for and how to change it,
when a clone is left alone and why, what the update command is for (a rebuild or reinstall), and that it works with
no setup.

## 6. In scope

`engine/copies.py` (new), `engine/sync.py`, `engine/config.py`, `engine/status.py`, `omarchy-fork-maintenance`,
`Panel.qml`, `Service.qml`, `Model.js`, `README.md`, `tests/test_copies.py`.

## 7. Out of scope

Other machines (e03s02); stashing, resetting or rebasing a copy to update it; updating copies of forks that are not
switched on; updating Omarchy itself or anything other than a fork's copies.

## 8. Data and contracts

`config.json`: `"updates": {"enabled": false, "folders": ["~/Work", "/srv/code"]}` (both keys absent by default),
`"forks": {"<slug>": {…, "updateCommand": "make install"}}`. `copies --json` and `copies.json` as in R5.

## 9. Design

`engine/copies.py` uses the standard library only and imports nothing else from the engine, and takes one job
`{"version": 1, "folders": [...], "tasks": [{"kind": "fork", "slug", "branch", "head", "command"}]}` and returns
the results of R5: the run builds the job, so e03s02 can stream the same file to a machine without the plugin, and a
later task kind can be added without a rewrite. URL matching, the clone checks and the left-alone reasons are pure
functions over git's answers, tested on throwaway repositories.

## 10. Security

security: medium. The update command is the user's own, from their config, run as them; it is never built from
GitHub data. Paths and reasons are shown as text. Git never prompts (no hang on credentials), and only fast-forwards.
The `omarchy` call takes the plugin folder's name, checked against Omarchy's own id pattern
(`^[A-Za-z0-9][A-Za-z0-9._-]*$`, no `..`).

## 11. Dependencies

None new. `omarchy` only where `~/.config/omarchy/plugins` exists.

## 12. Stack layer

Stacks on e02s02.

## 13. Steps

1. Failing tests on throwaway repositories: URL forms match and others don't; a clean clone on its default branch
   fast-forwards; each left-alone reason (other branch, tracks another remote, tracked changes, merge in progress,
   diverged, untracked file in the way) leaves HEAD unmoved and names the reason; untracked files not in the way
   don't block; a copy at the head runs no git fetch; a worktree, a hidden folder, `node_modules`, a folder four
   levels down and a symlink are not searched; a plugin copy calls a fake `omarchy plugin update <id> --yes` and
   counts by its HEAD; the update command runs only after an update, in the copy's folder, and its failure is
   recorded; the switch off skips the step; only switched-on forks are updated → verify:
   `python3 -I -m unittest discover -s tests -p 'test_copies.py' -v` fails first.
2. `engine/copies.py`, config, the run's step, `copies`, `updates` and `set … update-command` → verify:
   `python3 -I -m unittest discover -s tests -p 'test_copies.py' -v`
3. Panel and README → verify: `tests/run.sh`
4. This machine's copies are listed without changing anything → verify:
   `./omarchy-fork-maintenance copies --json | jq -e 'type == "array" and all(.[]; has("fork") and has("path") and (.kind == "plugin" or .kind == "clone"))'`
5. Omarchy's plugin update still takes an id and `--yes` → verify:
   `if command -v omarchy >/dev/null; then omarchy plugin update --help | grep -q -- '\[id\] \[--yes\]'; fi`

## 14. Tests

`tests/test_copies.py` as step 1, with git repositories made in a temporary folder and a fake `omarchy` on `PATH`.

## 15. Observability

The run log gets one line per copy that changed or was left alone (`<slug>: updated ~/Projects/forks/x`,
`<slug>: left alone ~/Work/x: uncommitted changes`), and `updates.log` the update commands' output.

## 16. Performance

A folder walk of the listed folders and one `gh api` read per switched-on fork per run; a fetch only for a copy
behind the head.

## 17. Acceptance criteria

```gherkin
Scenario: One laptop, no setup
  Given a fork is switched on and installed as an Omarchy plugin from the fork
  And its clone sits clean on its default branch in ~/Work
  When a run merges the fork's sync PR
  Then the run updates the plugin with omarchy plugin update and fast-forwards the clone
  And the fork's card says 2 copies updated

Scenario: A clone with work in progress is left alone
  Given a clone of a switched-on fork with uncommitted changes to tracked files
  When the fork's default branch moves
  Then the clone's HEAD is unchanged
  And the card shows it left alone: uncommitted changes

Scenario: A clone on a feature branch
  Given a clone of a switched-on fork on branch feature
  When the fork's default branch moves
  Then the clone is left alone: on branch feature

Scenario: The update command rebuilds
  Given the fork's update command is "make install"
  When a clone of it is fast-forwarded
  Then make install runs in that clone's folder and its output is in updates.log

Scenario: Turned off
  Given the user turned off "Update my machines after a merge"
  When a run merges a sync PR
  Then no copy is touched
```

## 18. Verification Script

1. `tests/run.sh`
2. Switch on a fork that has a clean clone under `~/Projects` behind its default branch; run
   `./omarchy-fork-maintenance updates now --fork <slug>`: the clone is at the fork's head and the panel's card shows
   it updated. Make a tracked change in it, push a commit to the fork, run again: it is left alone with the reason.

## 19. Risks

- Omarchy changes `omarchy plugin update`: step 5 checks its arguments; success is judged by HEAD, not its output.

## 20. Done when

All step verifies pass, and with only the plugin installed, a merged sync PR leaves the fork's plugin copy and clean
clones on this machine at the fork's head.

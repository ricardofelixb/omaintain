# e01s01 — Switch on forks and get the weekly upstream sync PR

## 1. Story

As an Omarchy user with forks on GitHub, I open the plugin's panel, see every fork on my account with a switch, turn
one on, press "Run now", and the fork gets one PR titled `chore(sync): merge upstream` carrying upstream's news as a
merge commit, without my cloning or listing anything.

## 2. Type, risk, context

**type:** feat · **risk:** P1 (pushes to the user's GitHub repos) · **context:** new plugin, engine + panel ·
**repo:** `ricardofelixb/omarchy-fork-maintenance` · **stack:** bottom layer, branched from `main`

Expected size: about 480 changed lines without tests. It is above the usual 400 because the tracer carries the
plugin's skeleton (manifest, panel, service, engine entry, test runner, CI).

Accepted limits:

- Runs only on this machine, only when "Run now" is pressed or the engine is run by hand. The schedule is e01s02.
- An open sync PR is left as it is: no merge, no retitle, no new commits onto it. Tending the open PR is e01s02.
- A conflicting merge is a WARN line naming the files and nothing more. The agent is e01s05.
- The panel shows only the fork list, the switches, a sign-in button and "Run now". Fork state is e01s03.
- Only the active gh login's own forks are listed; organization forks are left out.
- Every switched-on fork gets the sync; the per fork settings are e01s04.
- A sync PR that another machine opens in the instant between the engine's last open-PR check and its push can receive
  the newer upstream commits: GitHub has no atomic "push unless a PR is open", and the engine never force-pushes. It is
  the same sync content, nothing is lost, and it needs two machines running at the same moment (e01s07 makes that rare).

## 3. Context

Today `/home/ricardo/Projects/orchestrator/maintenance/forks.py` does this from the owner's daily maintenance, for the
git repos under `~/Projects/forks` that have an `upstream` remote. Its docstring is the behavior spec; step 1 (Sync)
is what this story carries over, without the claim. The plugin replaces the folder scan with the GitHub API and an
opt-in switch per fork, so anyone can use it.

`gh repo list --fork --json nameWithOwner,parent,defaultBranchRef,isArchived` (gh 2.106.0) returns, per fork,
`parent` as `{"name": ..., "owner": {"login": ...}}` without the parent's default branch, so the engine reads that
branch from git (`git ls-remote --symref <url> HEAD`) as forks.py's `default_of` does. All six forks the orchestrator
maintains today have their `upstream` remote equal to their GitHub parent.

## 4. Zoom-out (existing modules)

New repo: only `README.md` and `LICENSE`. Prior art to follow:

- `/home/ricardo/Projects/omarchy/omarchy-unsaved-work`: `manifest.json` (bar-widget kind, `entryPoints.barWidget`,
  `activation: on-demand`), `Panel.qml` holding a `Service.qml` that runs one Python helper with `Process` and
  `Quickshell.execDetached`, `Model.js` for pure view logic, `tests/run.sh` (unittest with `python3 -I`, `jq empty
  manifest.json`, then `omarchy plugin validate` and `qmllint` when Omarchy is installed).
- `/home/ricardo/Projects/forks/omarchy-github`: a logged-out gh is a state with the message to sign in, never an
  error; secrets are redacted from any gh output shown.
- `/home/ricardo/Projects/orchestrator/tests/test_maintenance_forks.py`: `FakeGh` (PRs, merges and check runs of one
  repo, backed by a bare origin) and real bare repos for the fork and its upstream.

## 5. Requirements

#### ADDED: R1 Fork list

`omarchy-fork-maintenance forks --json` prints `{"state", "login", "message", "forks": [{"slug", "parent",
"defaultBranch", "archived", "enabled"}]}`. `state` is `ok`, `logged-out` (gh holds no github.com login; message
"Sign in to GitHub with gh to see your forks."), `no-gh` (gh missing) or `error` (message with tokens redacted). Forks
come from `gh repo list <login> --fork --limit 1000`, sorted by slug. `enabled` comes from the config.

#### ADDED: R2 Switches

`omarchy-fork-maintenance enable <slug>` and `disable <slug>` set the fork's `enabled` in
`$XDG_CONFIG_HOME/omarchy-fork-maintenance/config.json` (written atomically through a temp file and rename; schema
`{"version": 1, "forks": {"<slug>": {"enabled": true}}}`). A slug that isn't one of the account's forks, or an
archived fork, is refused with exit 2 and a one-line reason. A disabled fork keeps its entry, so its settings return
when switched on again.

#### ADDED: R3 Weekly sync PR

`omarchy-fork-maintenance run [--dry-run] [--fork <slug>]` tends each enabled fork (or the one named) in a throwaway
clone under `$XDG_STATE_HOME/omarchy-fork-maintenance/work/`, removed at the end, with `origin` the fork and
`upstream` its parent, both `https://github.com/<slug>.git`, authenticated through
`git -c credential.helper= -c 'credential.helper=!gh auth git-credential'`. As forks.py's step 1, with its constants
`BRANCH = "sync/upstream"`, `TITLE = "chore(sync): merge upstream"`, `SYNC_EVERY = 7`:

- Due when upstream's default branch has commits the fork's lacks and the last sync PR (head `sync/upstream`) was
  merged `SYNC_EVERY` or more UTC dates ago; a fork that never synced is due.
- When due and no sync PR is open: merge upstream onto `sync/upstream` with a merge commit (`git merge --no-ff`), push
  without force, and open one PR titled `TITLE` against the fork's default branch.
- A branch or PR another machine pushed or opened first is kept and is not an error.
- The fork's default branch and its upstream may have different names.
- A merge that conflicts is `WARN <slug>: upstream conflicts with the fork in <files>` and nothing is pushed.
- `--dry-run` clones and merges but only says what it would push or open.
- Every failure is a line starting with `WARN`; one fork failing or raising never stops the others; the run never
  raises and exits 1 when anything warned, else 0. Output lines start with the fork's slug.

#### ADDED: R4 Panel

A bar widget with a fork icon and the number of switched-on forks. Its panel lists every fork from R1 with a
`ToggleSwitch` (archived ones shown disabled), calls `enable`/`disable` on toggle and reloads the list from the
engine's answer. When `state` is `logged-out` it shows the message and a "Sign in to GitHub" button that opens
`gh auth login` in the terminal (`omarchy-launch-terminal`); `no-gh` shows "Install the GitHub CLI (gh)". A "Run now"
button starts `run` detached. All engine text is shown as plain text, never rich text.

#### ADDED: R5 Plugin skeleton

`manifest.json` (schemaVersion 1, id `ricardofelixb.fork-maintenance`, kinds `["bar-widget"]`, `entryPoints.barWidget`
`Panel.qml`, category Development, `defaultSection: right`), `tests/run.sh` as omarchy-unsaved-work's, a CI workflow
on `ubuntu-latest` running `tests/run.sh`, `.gitignore` for `__pycache__`, and a README saying what it does, what it
needs (gh, git, python3) and how forks are switched on.

## 6. In scope

`manifest.json`, `Panel.qml`, `Service.qml`, `Model.js`, `omarchy-fork-maintenance`, `engine/github.py`,
`engine/config.py`, `engine/sync.py`, `tests/run.sh`, `tests/test_forks.py`, `tests/test_sync.py`,
`.github/workflows/ci.yml`, `.gitignore`, `README.md`.

## 7. Out of scope

Merging, retitling or updating an open PR (e01s02); the timer (e01s02); fork state and per fork "sync now" (e01s03);
settings and tags (e01s04); conflicts to an agent (e01s05); other machines (e01s07).

## 8. Data and contracts

- `config.json` version 1 as in R2. No tokens, no paths outside the user's own dirs.
- `forks --json` as in R1; later stories add fields, never rename these.
- `run` output: one line per action, `WARN ` prefix on failures, exit 1 when any.

## 9. Design

`engine/github.py` wraps `gh` as forks.py does (`gh(slug, *args) -> (code, output)`, `-R slug` on repo commands) so
the ported FakeGh fits, and exposes `remote_url(slug)`, which tests replace with paths to bare repos.
`engine/sync.py` holds `Fork`, `PR`, `Job` with `prepare`, `due`, `sync`, `push_branch`, `prs`, `open_pr` carried over
from forks.py. `engine/config.py` reads and writes `config.json`. The entry script parses arguments and dispatches;
an unknown argument is refused before anything runs. Python 3.9+ standard library only, matching the oldest Debian
python3 the engine targets.

## 10. Security

security: medium. The engine pushes to the user's repos with their gh credentials; it never force-pushes, never
touches a branch other than `sync/upstream`, never stores a token, and redacts `gh[pousr]_…` and `github_pat_…` from
any output it shows. The panel treats engine output as untrusted text.

## 11. Dependencies

`gh` [OK] (GitHub's CLI, already the plugin ecosystem's way in), `git` [OK], `python3` standard library [OK]. No
packages.

## 12. Stack layer

Bottom layer, branched from `main`. First story of the capsule: move `specs/epics/e01-fork-maintenance/` from the main
folder into the worktree and commit it.

## 13. Steps

1. Port FakeGh and the bare-repo fixture from the orchestrator's tests; failing tests for news → one sync PR, a second
   run changes nothing, a merged sync is followed by the next a week later, different default branch names, a PR or
   branch another machine made first, conflict is a WARN, dry run → verify: `python3 -I -m unittest discover -s tests -p 'test_sync.py' -v` fails first.
2. `engine/github.py`, `engine/config.py`, the fork list and switches → verify: `python3 -I -m unittest discover -s tests -p 'test_forks.py' -v`
3. `engine/sync.py` sync rules and `run` → verify: `python3 -I -m unittest discover -s tests -p 'test_sync.py' -v`
4. Manifest, Panel, Service, Model, README, CI, `tests/run.sh` → verify: `tests/run.sh`
5. On this machine, the engine lists the real account's forks, then the owner switches on one fork whose upstream has
   news and presses "Run now" (Verification Script) → verify: `./omarchy-fork-maintenance forks --json | jq -e '.state == "ok" and (.forks | length) > 0'`

## 14. Tests

New `tests/test_forks.py`: gh JSON to fork list; logged-out and missing gh states; archived and unknown forks refused;
switches persist and survive disable/enable. New `tests/test_sync.py`: the sync cases of step 1, a fork that raises
is a WARN and the others go on, gh that doesn't work is a WARN, an unknown argument is refused before anything runs.

## 15. Observability

`run` prints one line per action and per warning, prefixed by the fork slug. Nothing else is logged yet.

## 16. Performance

One `gh repo list` per panel open; one shallow-free clone pair per enabled fork per run, removed after.

## 17. Acceptance criteria

```gherkin
Scenario: A switched-on fork with upstream news gets one sync PR
  Given fork me/app is switched on and its upstream has 3 commits its main lacks
  And no sync PR was ever merged
  When the engine runs
  Then sync/upstream holds a merge commit of upstream onto main
  And one PR titled "chore(sync): merge upstream" is open from sync/upstream to main

Scenario: A second run changes nothing
  Given the run above opened the sync PR
  When the engine runs again the same day
  Then no push and no new PR happen

Scenario: A switched-off fork is left alone
  Given fork me/other is listed but switched off
  When the engine runs
  Then nothing is cloned or pushed for me/other

Scenario: No GitHub login
  Given gh holds no github.com login
  When the panel opens
  Then it says "Sign in to GitHub with gh to see your forks." with a "Sign in to GitHub" button

Scenario: A conflict is a warning
  Given upstream and the fork changed the same line
  When the engine runs
  Then it prints a WARN line naming the file and pushes nothing
```

## 18. Verification Script

1. `tests/run.sh`
2. Open the bar widget; the list shows your forks with switches.
3. Switch on a fork whose upstream has news, press "Run now".
4. `gh pr list -R <fork> --head sync/upstream` shows one PR titled `chore(sync): merge upstream`.

## 19. Risks

- The FakeGh port drifts from what gh really prints. Mitigated by step 5 on a real fork.
- gh credential helper missing on old gh versions: `gh auth git-credential` exists since gh 2.0; the README states
  the minimum.

## 20. Done when

All step verifies pass, CI is green, and the owner sees a real sync PR opened from the panel.

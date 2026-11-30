# omarchy-fork-maintenance

Omarchy plugin that keeps your GitHub forks current with their upstream.

Open the bar widget, see every fork on your GitHub account with a switch, turn on the ones you want kept up to date and
press "Run now". For each fork switched on whose upstream has news, the plugin opens one pull request titled
`chore(sync): merge upstream`, from the branch `sync/upstream` into the fork's default branch, carrying upstream's
commits as a merge commit. You never clone or list anything yourself.

- The widget shows a fork icon and how many forks are switched on. When the last run left something that needs you
  (failed checks, an agent that got stuck, any other warning) it lights up with that number instead; it follows the last run's
  report, so it changes when a run ends, not when GitHub does.
- The panel lists what needs you first, each with a button that opens the PR or the fork on GitHub. Each switched-on
  fork shows "up to date" or "N behind upstream", its open sync PR with the state of its checks (it opens in the
  browser), the time of the last run and a "Sync now" button. Switched-off forks are listed below with their switch.
  GitHub is read when the panel opens or after an action, not on a timer.
- Only the forks of the account `gh` is signed in as are listed; organization forks are left out.
- The PR is merged by the engine, with a merge commit, once the checks that count have passed: the ones the default
  branch's protection requires, or every check run when it requires none. Failed checks leave it open with a `WARN`.
  A new PR is opened only when the last merged sync is at least 7 days old (by default, see Settings) (UTC dates).
- A push restarts a PR's checks, so upstream's news go onto an open PR only once it has gone 7 days without a push;
  the fork's own new commits go on at once.
- A workflow GitHub turned off (Actions not enabled on the fork, or a schedule idle too long) is a `WARN`.
- If another machine opens the sync PR in the instant between the engine's last check and its push, that PR can receive
  the newer upstream commits; it is the same sync content and nothing is lost or overwritten.
- GitHub keeps no push time for a branch, so the week is counted from the push event GitHub lists for it, else from
  the first time this machine saw the branch at that commit: a PR first seen by a machine can hold upstream's news a
  week more, never less.
- A commit pushed to your default branch in the instant just before the merge is merged without its checks having run
  on it, as on GitHub for any repo that doesn't require branches to be up to date; your CI runs on the default branch
  afterwards.
- A merge that conflicts is handed to an agent (see Conflicts). With no agent installed it is a `WARN` line naming the
  files, and nothing is pushed.
- The engine never force-pushes, never touches a branch other than `sync/upstream`, and never stores a token.

## Conflicts

When upstream and the fork changed the same lines, the first machine to push a claim commit to `sync/upstream` opens
the sync PR as a draft and starts an agent: the first of Claude Code, Codex, pi, Antigravity and Gemini that your login
shell finds (`omarchy-fork-maintenance agents --json` lists them). It runs unattended with its permissions bypassed, in
a clone the engine makes under `$XDG_STATE_HOME/omarchy-fork-maintenance/agents/`, with the instructions in
`prompts/fork-conflicts.md`; its output is the `.log` beside the clone, which the panel opens. The agent merges upstream
into `sync/upstream` and pushes. The engine leaves that PR alone until its head is 6 hours old, marks it ready, and
merges it once every check but the CLA's passed. An agent that pushes nothing within 6 hours is a "stuck" warning on the
panel; with no agent installed the conflict is a plain warning.

The agent can push to your fork. It is told to push only `sync/upstream`, but nothing stops it; the flags that
bypass its permissions are the harnesses' own and may change with their versions (`engine/agents.py`).

## Needs

- [`gh`](https://cli.github.com/) 2.81 or newer (older ones can't print `gh auth status --json`; the engine pushes through `gh auth git-credential`), signed in to
  github.com. If it isn't, the panel says so and its "Sign in to GitHub" button opens `gh auth login` in a terminal.
- `git`
- a systemd user session, for the schedule
- `python3` 3.9 or newer (standard library only)

## Switching forks on

In the panel, flip the switch of a fork. From a terminal the same thing is:

```sh
omarchy-fork-maintenance forks --json   # the account's forks and which are switched on
omarchy-fork-maintenance enable owner/fork
omarchy-fork-maintenance disable owner/fork
```

A fork that is not one of your account's forks, or is archived, is refused with exit code 2. The choice is kept in
`$XDG_CONFIG_HOME/omarchy-fork-maintenance/config.json` (`~/.config/omarchy-fork-maintenance/config.json`); a switched-off
fork keeps its entry.

## Settings

Each switched-on fork's row has a "Settings" card with three switches, and the same from a terminal:

```sh
omarchy-fork-maintenance set owner/fork <sync|merge|tags> <on|off>
```

- `sync` (on when a fork is first switched on): open the weekly upstream sync PR. Off, no new upstream merge is
  pushed; an open PR is still tended.
- `merge` (on): merge the sync PR once its checks pass. Off, the PR is left for you, and status shows its checks as
  `ready` once they pass.
- `tags` (off): push calendar release tags. When the default branch is ahead of its latest tag and the checks on its
  head passed, the engine pushes `v<year>.<month*100+day>.<n>` (UTC date, no leading zeros, n counting up per day, so
  `v2026.105.1` is the first on 5 January 2026) as you, so that tag-triggered workflows run. Only tags of that form
  count, upstream's included; a tag is never moved or deleted. A fork with its own release scheme gets these as well
  if you turn this on.

A switched-off fork keeps its choices. `run --verbose` says which steps a setting skipped.

The cadence is one setting for all forks, in the panel's cadence section or:

```sh
omarchy-fork-maintenance set-cadence --sync-days 7 --run-hours 6
```

`--sync-days` is 1 to 30 (default 7), `--run-hours` one of 1, 2, 3, 4, 6, 8, 12, 24 (default 6; 24 is `daily`). A new
`--run-hours` rewrites the timer's `OnCalendar` and restarts it.

## Running

Press "Run now" in the panel, or:

```sh
omarchy-fork-maintenance run                      # every fork switched on
omarchy-fork-maintenance run --fork owner/fork    # just this one
omarchy-fork-maintenance run --dry-run            # clone and merge, say what would be pushed or opened
```

`run --fork owner/fork --now` (the panel's "Sync now") treats that fork's sync as due: upstream's news are merged onto
`sync/upstream` and pushed now, onto the open PR or into a new one, whatever the week says. It follows every other rule
(merge commit, no force push, the run lock).

Each fork is cloned into a throwaway directory under `$XDG_STATE_HOME/omarchy-fork-maintenance/work/`, removed
afterwards. Every output line starts with the fork's name; failures start with `WARN`, and the exit code is 1 when
anything warned. Only one run goes at a time on a machine; a second prints `another run is going`.

## Status

```sh
omarchy-fork-maintenance status --json
```

prints what `forks --json` does and, for each switched-on fork, `behind` (commits upstream has that the fork lacks;
`null` when GitHub can't say, as when the compare of a large gap times out), `pr` (`null` or `number`, `url`, `draft`,
`checks` as `passed`, `ready` (passed, with merge off), `failed`, `pending`, `none`, or `unknown` when the PR is known but
its checks can't be read, and the `failed` names), `settings` (`sync`, `merge`, `tags`), `lastRun` and `needsYou` (a list
of `{kind, text}`, kind being `checks-failed`, `agent-stuck`, `no-agent` or `warning`), `agent` (`null`, or `since`, `log` and `working` while the claim is younger than
6 hours), and `needsYouTotal` over all forks, and the
`cadence`.

Every run also writes `$XDG_STATE_HOME/omarchy-fork-maintenance/status.json` after each fork, the record of the last run
per fork (a dry run writes none):

```sh
jq '.forks | map_values(.warnings)' ~/.local/state/omarchy-fork-maintenance/status.json
```

## Schedule

Switching the first fork on installs a systemd user timer, `omarchy-fork-maintenance.timer`, that runs the engine every
6 hours by default, see Settings (with `Persistent=true`, so a run missed while the machine slept happens at wake-up); switching the last one
off removes it. The units run a copy of the engine in `~/.local/share/omarchy-fork-maintenance/`, refreshed whenever
`VERSION` differs. `journalctl --user -u omarchy-fork-maintenance` holds each run's lines.

```sh
omarchy-fork-maintenance schedule show --json   # {"installed", "active", "next", "version"}
```

## Development

```sh
tests/run.sh
```

runs the unit tests, validates `manifest.json`, and, when Omarchy is installed, `omarchy plugin validate` and `qmllint`.

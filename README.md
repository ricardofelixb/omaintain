# Omaintain

Omarchy plugin that maintains your GitHub repos on a schedule. Its first feature keeps your forks current with their
upstream.

Open the bar widget, see every fork on your GitHub account with a switch, and turn on the ones you want kept up to
date. For each fork switched on whose upstream has news, the plugin opens one pull request titled
`chore(sync): merge upstream`, from the branch `sync/upstream` into the fork's default branch, carrying upstream's
commits as a merge commit. You never clone or list anything yourself.

- The widget shows a fork icon and how many forks are switched on. When the last run left something that needs you
  (failed checks, an agent that got stuck, any other warning) it lights up with that number instead; it follows the last run's
  report, so it changes when a run ends, not when GitHub does.
- A fork or upkeep repo that needs you says why in red on its own row, cut to one line (the run's log has the rest),
  with Log, Open PR and, for a stopped review, Retry and Dismiss at the end of that line; the title counts them. Each
  other switched-on fork shows "Up to date" or "N commits behind upstream" when the count is known, along with any
  sync PR and check status. A click on its row opens a strip under it, and another closes it: its sync PR (it opens in
  the browser), a "Sync now" button, its copies, the command to run after an update, and the fork's own Release tags and
  Local checks switches.
  Switched-off forks are listed below with their switch
  and how far behind upstream each is.
  GitHub is read when the panel opens or after an action, not on a timer. One read gets every fork's tip and its
  upstream's, and a fork is compared again only when one of the two moved since its last count.
- Only the forks of the account `gh` is signed in as are listed; organization forks are left out.
- The PR is merged by the engine, with a merge commit, once the checks that count have passed: the ones the default
  branch's protection requires, or every check run when it requires none or has none (a private repo on GitHub Free
  can't have protection). Failed checks leave it open with a `WARN`.
  The runner opens a new PR if it hasn't synced the fork or found it current since the latest slot. Merging a PR
  does not by itself count as servicing a slot.
- A push restarts a PR's checks, so once the runner services a slot, new upstream commits wait for the next slot.
  A push to the PR doesn't count as servicing a slot. The fork's own new commits go on at once.
- A workflow GitHub turned off (Actions not enabled on the fork, or a schedule idle too long) is a `WARN`. A fork
  whose Actions stay off, or that has no CI, can run its checks on the runner instead: see Local checks.
- If another machine opens the sync PR in the instant between the engine's last check and its push, that PR can receive
  the newer upstream commits; it is the same sync content and nothing is lost or overwritten.
- The engine takes a sync branch's push time from GitHub's push events, or from the first time the runner saw that
  commit if GitHub doesn't list it.
- A commit pushed to your default branch in the instant just before the merge is merged without its checks having run
  on it, as on GitHub for any repo that doesn't require branches to be up to date; your CI runs on the default branch
  afterwards.
- A merge that conflicts is handed to an agent (see Conflicts). With no agent installed it is a `WARN` line naming the
  files, and nothing is pushed.
- The engine never force-pushes, never touches a branch other than `sync/upstream`, and never stores a token.

## Conflicts

When upstream and the fork changed the same lines, the first machine to push a claim commit to `sync/upstream` opens
the sync PR as a draft and starts the agent you chose (see Agent), by default the first of Claude Code, Codex, pi,
Antigravity and Gemini that your login shell finds (`omaintain agents --json` lists them). It runs
unattended with its permissions bypassed, in a clone the engine makes under
`$XDG_STATE_HOME/omaintain/agents/`, with your instructions or the shipped `prompts/fork-conflicts.md`;
its session is the `.log` beside the clone (the commands it ran, their output, the files it read and edited), which the panel opens. The agent merges upstream
into `sync/upstream` and pushes. With the review on (see Review, the default) a second agent reviews that merge before
the PR can be readied; with it off, the engine takes that PR on as soon as the agent it started on this machine exits
with code 0, from that exit: it marks it ready, starts or reads its checks (local ones too) and merges it once every
check but the CLA's passed. An agent it can't see end that way (another machine's, one still running or one that
failed) has until the PR's head is 6 hours old, not counting the merges of upstream's or the fork's news the engine
itself puts on the branch. An agent that pushes nothing within 6 hours is a "stuck" warning on the
panel; with no agent installed, the chosen one gone, or the fork's agent switched off, the conflict is a plain
warning and nothing is claimed.

The runner starts only one resolver or reviewer at a time. The panel shows "waiting for the agent" on a fork that
couldn't start. The next check retries waiting forks in order by their `owner/fork` names.

The agent can push to your fork. It is told to push only `sync/upstream`, but nothing stops it; the flags that
bypass its permissions are the harnesses' own and may change with their versions (`engine/agents.py`).

## Agent

One agent serves all forks; choose it in the panel's Agent section or:

```sh
omaintain set-agent pi                        # an installed preset: claude, codex, pi, agy, gemini
omaintain set-agent --custom '<command>'      # your own command
```

A preset that is no longer installed when a run meets a conflict is a warning, `the chosen agent <id> is not
installed`, and the conflict is not claimed. A custom command is one line holding `{prompt}`; it runs through your
login shell in the agent's clone, as the presets do, detached and with its input from `/dev/null`. These placeholders
are replaced by their values, each shell-quoted (write them bare, outside your own quotes):

| placeholder  | value                                          |
| ------------ | ---------------------------------------------- |
| `{prompt}`   | the prompt file: the conflict's facts, then the instructions (and the fork conventions when on) |
| `{checkout}` | the agent's clone                              |
| `{fork}`     | the fork, `owner/repo`                         |
| `{upstream}` | its parent, `owner/repo`                       |
| `{branch}`   | `sync/upstream`                                |
| `{pr}`       | the draft PR's number                          |
| `{files}`    | the conflicting files, one argument each       |
| `{model}`    | the model typed for the command, or `''`       |
| `{effort}`   | the effort typed for the command, or `''`      |

Any other `{name}` is refused; `${NAME}` is the shell's. Write each placeholder bare, as an argument of a program or the file
of a redirection, at the top or inside `$( )`, `<( )` or a subshell; its value is already quoted. Anywhere the shell
would read a value as code or as a number it is refused: in quotes, backticks, `${...}`, `$(( ))`, `(( ))`, `[[ ]]`,
an assignment, a command's name, or the arguments of a shell builtin other than `cd`, `echo` and `printf` after a
literal format that is no option, quoted or not (`let`, `declare`, `printf -v`, `test -v` and `eval` evaluate theirs,
so a file named `x[$(cmd)]` would run `cmd`). A program's name or a `printf` format holding braces, a glob, `~` or `$`
outside quotes takes no placeholders after it: `{l,}et` is `let`. What a program you hand a value to does with it is
up to that program. The values come from repos you don't control (upstream picks the file names), so they are quoted and never run by the command line,
whatever they hold. The command itself is yours and runs as you,
like a cron line you wrote; it is only ever read from your config.

Each role, the agent and the reviewer, runs its harness's default model and effort unless you pick its own, in the
Agent section's Model and Effort fields under the role's harness or:

```sh
omaintain set-agent --model anthropic/claude-fable-5-2 --effort high   # default goes back to the harness's
omaintain set-review --model gemini-4-hydrogen --effort medium
omaintain models --json pi    # {preset, listed, models: [{id, name, efforts}], efforts}
```

The model is passed with the harness's own flag, shell-quoted, and the effort with its own flag, only when set; with
neither the command is the preset's above. Choosing another harness puts both back on its defaults; a model whose
levels don't include the effort clears the effort. The model is one line of at most 200 characters, and the effort one
of the levels below; a model or level the harness rejects makes its run fail, shown as needing you with the log.

| preset   | model flag | models listed from                     | effort flag                     | levels |
| -------- | ---------- | -------------------------------------- | ------------------------------- | ------ |
| `claude` | `--model`  | its `initialize` answer (below)        | `--effort`                      | the model's own levels; low to max for the default model |
| `codex`  | `-m`       | `codex debug models`                   | `-c model_reasoning_effort="<e>"` | the model's own levels; low to max for the default model |
| `pi`     | `--model`  | `pi --list-models`                     | `--thinking`                    | off, minimal, low, medium, high, xhigh, max |
| `agy`    | `--model`  | `agy models`                           | `--effort`                      | low, medium, high, xhigh, max |
| `gemini` | `-m`       | `gemini models` (from v0.67.0)         | none                            | none |

The lists are read through your login shell when the Agent section opens, for up to 20 seconds; a harness that lists
none, or fails to, gets a typed model (Claude Code: `fable`, `opus` and `sonnet` suggested). Claude Code is asked
to `initialize` over its stream-json protocol (`claude -p --input-format stream-json --output-format stream-json
--verbose --strict-mcp-config --settings '{"disableAllHooks":true}'`, one request on stdin): no session, prompt or
tokens, and no hooks or MCP servers start. A model that carries its level, pi's `provider/id:high` or Antigravity's
`gemini-4-hydrogen-high`, takes no effort, so the field hides. Gemini CLI sets thinking only in its own settings file,
which this plugin doesn't write. A custom command gets them as `{model}` and `{effort}`, typed in the two fields under
it, `''` when unset. Each run's log line names the model and effort, or "default model" and "default effort".

A preset wrapped in a sandbox that can write only the clone and Claude's own state:

```sh
omaintain set-agent --custom 'bwrap --ro-bind / / --dev /dev --proc /proc --bind {checkout} {checkout} --bind ~/.claude ~/.claude --chdir {checkout} claude -p --dangerously-skip-permissions < {prompt}'
```

The agent resolves conflicts by default. To handle them by hand, run `omaintain set agent off`.
Conflicts then appear in status with kind `conflict`. Run `omaintain set agent on` to turn it back on.

The instructions are one file for all forks. `omaintain instructions edit` copies the shipped
`prompts/fork-conflicts.md` to `$XDG_CONFIG_HOME/omaintain/fork-conflicts.md` when it isn't there and
prints its path (the panel's "Edit instructions" opens it in your editor); from then on the prompt uses it.
`instructions reset` removes it ("Reset to shipped"), and `instructions show` prints which file is in use, `shipped` or
`user`, and what it says. An empty file counts as missing. A fork's own `AGENTS.md` is read by the agent if the
instructions tell it to.

## Review

With the review on, the claim commit says `review: on`, an open sync PR goes back to draft first (no claim when it
can't), and the agent is told to leave the PR a draft. When it exits, a
second agent, the reviewer, checks its merge in a detached worktree at the head it pushed, read only, with the shipped
`prompts/review.md` or your own: each conflict kept both sides' intent, no file both sides changed was taken whole from
one side, no fork change was dropped that upstream didn't take (one it took is checked against its upstream commit,
not the fork's old behavior), the repo's quick checks pass. It writes
`$XDG_STATE_HOME/omaintain/agents/<owner>-<name>.verdict.md`, first line `VERDICT: clean` or
`VERDICT: findings`, then numbered findings. Findings go back to the agent, in the same clone, for another round, until
the verdict is clean or the agent has been started 20 times in all, a start again below included (a limit with no
setting); it fixes them, or answers that a finding is wrong in `<owner>-<name>.reply.md`, and the reviewer gets that answer with the
merge again, also when the agent pushed nothing. A reply without a push goes to the reviewer in the first round too;
an agent that ends well with neither a push nor a reply is started again, told so. A
clean verdict on the exact head reviewed lets the engine mark the PR ready, and it merges once its checks pass. The
clean comment carries the claim and the head it approves, so no machine merges a later push, and a later claim's
PR that you mark ready isn't held by it; the claimer puts such a PR back to
draft. After a reviewer with no verdict, the same findings again on a head the agent answered without a push, 20
agent starts, an agent that failed or never started
(whether it pushed or not), a push during or after the review or a run over 6 hours, the PR stays (or goes back to) a draft, and only once it is one
are the findings commented on it and the fork needs you (kind
`review`): finish by hand and mark the PR ready, or wait for upstream's next news. Each run's exit wakes the loop's next
step (`omaintain step owner/fork`), and every scheduled run steps it too. Another machine never readies
a draft whose claim says `review: on`; it reports it under review on the claimer's machine.

```bash
omaintain set-review on|off                 # on by default
omaintain set-review --agent claude|same    # an installed preset, or the conflict agent (same)
omaintain set-review --custom '<command>'   # the placeholders of a custom agent, plus {verdict} and {sha}
omaintain set-review --model <m>|default --effort <e>|default   # the reviewer's own, as in Agent
omaintain instructions edit|reset|show --review
```

In a reviewer's custom command `{checkout}` is the review worktree, `{verdict}` the verdict file and `{sha}` the merge
under review; `{prompt}` is required. Every round runs two agents, so a fork that needs 3 rounds costs six runs.
A loop writes one log for all its runs, `agents/<owner>-<name>.run.log`, in order: each resolver or reviewer round starts with a
marker line (`===== reviewer round 2 · Codex gpt-6.1-terra · 2026-12-02 08:07:46 =====`) followed by the whole session, and the
engine's decisions (verdicts, pushed, needs you and why) are `[engine]` lines. Claude Code runs with `--output-format stream-json`,
which the engine renders as text: the agent's messages, each tool call with its input, each tool result in full, then the cost and turns.
The other agents' own output is kept as printed. Anything that looks like a GitHub token is redacted.

The agents leave nothing behind. Each run gets a temp folder of its own (`TMPDIR`, `TMP` and `TEMP` point at
`agents/.tmp-<owner>-<name>`), removed when the run ends. Once the sync PR merged or was closed, its branch is gone, or
you dismissed or retried the loop, the clone, the review worktree, the prompts and the runs' files are removed; a loop
that goes on keeps them, also when its fork is switched off. The last run's log and the verdict stay a week, and the
panel still opens that log. Every scheduled run also removes what no loop holds: of a run that crashed, a fork switched
off or removed, and ends the loop of a fork switched off whose PR was closed or merged. Switching a fork off does the
same at once, or after the run that is going, or at its agent's exit when that still runs.
With no fork on, the timer stays for as long as anything of the agents is left, and the run that sweeps the last of it removes the timer.

## Recommended fork conventions

An optional extra, off by default: the panel's "Recommended fork conventions" switch in the Agent section, or

```sh
omaintain set-conventions on      # or off
```

With it on, the conflict agent also follows the omaintain-forks skill shipped in `skills/omaintain-forks/SKILL.md`
(MIT, from the fork script this plugin replaces): fork code lives in fork-owned folders behind one-line hooks, and a
`docs/fork.md` inventory is walked after each merge. Its prompt is then the facts, the instructions, and a
`# Fork conventions` section holding the skill, told to choose what keeps the fork's behavior, and say so, where the skill says to ask. With it off
no word of the skill is in the prompt.

The panel's switch also gives your everyday agents the same skill, on the machine showing the panel only:

```sh
omaintain skills install          # what the switch runs when turned on
omaintain skills remove           # and when turned off
omaintain skills status --json    # [{"harness", "path", "state"}]
```

`skills install` copies the skill into the user-level skill folder of each harness found here, once per folder:

| harness               | folder                                     |
| --------------------- | ------------------------------------------ |
| Claude Code           | `~/.claude/skills/omaintain-forks/`        |
| Codex, pi, Gemini CLI | `~/.agents/skills/omaintain-forks/`        |
| Antigravity           | `~/.gemini/config/skills/omaintain-forks/` |

Each copy is recorded with its SHA-256 in `$XDG_STATE_HOME/omaintain/skills.json`, and a copy is the
plugin's only while it is recorded and unchanged. The states `skills status` and the panel list:

| state       | meaning                                                                                  |
| ----------- | ---------------------------------------------------------------------------------------- |
| `installed` | the plugin's copy                                                                        |
| `yours`     | a `omaintain-forks` the plugin didn't install (a folder or a link): never written or removed |
| `edited`    | the plugin's copy, changed by you since: left as is, and yours once the switch goes off  |
| `absent`    | nothing there                                                                            |

`skills remove` deletes the recorded copies that are unchanged and nothing else. No link below your home folder is
followed on the way to a copy: where one of the folders above is reached through a link, nothing is installed, and a
copy the plugin made there before is left as is (`edited`). A copy is moved aside and checked once more before it is
deleted or replaced, so one you save in that moment is kept too. The one save this can't keep comes from a program
that had the copy's file open before the move and writes through that open file afterwards.

The panel keeps the copies in step with the switch when it opens, when the widget loads (so after a plugin update)
and when you choose another runner. While the switch is on it runs `skills install`: a harness installed since gets
its copy, and unchanged copies are replaced by a newer shipped skill. While it is off it runs `skills remove`, so
copies made for a runner whose switch was on go when the runner now chosen has it off. A remote runner's conflict
agent gets the conventions through its prompt; that machine's everyday agents don't get the skill.

Omarchy plugins have no uninstall hook, so removing the plugin with the switch on leaves the copies: turn the switch
off first (or run `skills remove`).

## Your machines stay updated

After each run, the copies of each switched-on fork on the machine that runs the maintenance are brought to the
fork's default branch on GitHub. There is nothing to set up: the switch "Update my machines after a merge" is on by
default, and copies are found by their Git remote or package source, not from a list.

A copy is:

- an Omarchy plugin: a folder in `~/.config/omarchy/plugins` whose `origin` is the fork or its GitHub parent. It
  updates with Omarchy's own `omarchy plugin update <id> --yes`, which checks the new version and reloads the shell's
  plugins.
- a pi package: a GitHub source in `~/.pi/agent/settings.json` (or the directory set by `PI_CODING_AGENT_DIR`). Pi
  must be on that machine's `PATH`. An unpinned source on the fork updates with `pi update <source>` when its
  checkout is behind or differs. A source on the parent switches to the fork, keeping its resource filters.
  Pinned sources stay put and show why. Project `.pi/settings.json` files aren't changed.
- a clone: a git repository with a remote that is the fork, or whose `origin` is its parent, in `~/Work`, `~/Projects`, `~/projects`, `~/Code`,
  `~/code`, `~/src`, `~/dev`, `~/git` or `~/repos` (up to three levels down), or directly in your home folder. Hidden
  folders, `node_modules`, symlinks and linked worktrees are not looked in. A clean clone on its default branch
  fast-forwards.

For plugins and clones installed from the parent, omaintain switches `origin` to your fork after a safe
fast-forward, keeping HTTPS or SSH as it was. A clone must also be on the fork's default branch and track that branch on `origin`. If the copy
can't update safely, `origin` stays unchanged and the panel says why. A successful switch is shown in the panel too.

If you keep clones elsewhere, change the list (the panel's "Change" under Updates, comma separated):

```sh
omaintain updates folders ~/Work /srv/code   # look only here
omaintain updates folders default            # back to the usual places
omaintain updates off                        # leave every copy alone
omaintain updates now --fork owner/fork      # update the copies now, without a run
omaintain copies --json                      # the copies found, changing nothing
```

Your work comes first, so a clone is only ever fast-forwarded: nothing is reset, stashed or rebased. It is left alone,
with the reason in the fork's strip, when it is on another branch, when its branch tracks another remote, when tracked
files have changes, when a merge, rebase, cherry-pick or revert is in progress, when it has commits the fork lacks, or
when an untracked file is in the way. It is updated at a later run once it is clean again. A fetch that fails (no
network, a key that needs a passphrase) is tried again at the next run; git never prompts.

Pi manages its own package checkouts: its updater can reset the cache, clean ignored files and reinstall dependencies.
Keep work in a separate clone. If Pi can't bring a switched package to the fork's head, omaintain restores its original
settings unless the file has changed in the meantime.

Some forks need a step after their code changes, a rebuild or a reinstall. Give the fork an update command (the
fork's strip, "After an update, run"); it runs in each copy that updated, in that copy's folder, through your
login shell, and its output goes to `$XDG_STATE_HOME/omaintain/updates.log`:

```sh
omaintain set owner/fork update-command "make install"
omaintain set owner/fork update-command none
```

A copy left alone or a failed update command shows in the fork's strip, but doesn't count as needing you: the fork
itself is fine. A merge made outside the plugin reaches your copies at the next run.

### Your other machines

Another Omarchy machine with the plugin, whose runner is the machine that runs the maintenance, updates its own copies
by itself: each time its panel reads the runner's status (when the shell starts, when the panel opens and once per
run interval) it asks the runner for the forks' heads (`updates pull`) and updates its copies as above, in the same
folders, with `~` as its own home. Its panel shows its own copies. The runner never reaches into it, so it needs no SSH
server; an unreachable runner changes nothing there.

A machine without Omarchy, a server or a Mac, can be listed instead (the panel's "Other machines", "Add a machine").
It needs `python3` 3.9 or later, `git` and an SSH server that accepts `ssh -o BatchMode=yes` from the runner with
your own keys and ssh config; the plugin sets up no keys and installs nothing there. When a fork head or parent
changes, the runner streams its updater over ssh (`python3 -` with the script on stdin), which updates the copies there
by the same rules and leaves nothing behind; the output of the update commands goes to the runner's `updates.log`,
under the machine's name. A machine that was unreachable, or whose last update failed, is tried again at the next
run; an up-to-date machine is otherwise left alone.

```sh
omaintain updates add vps          # check it has python3 and git, add it and update it now
omaintain updates remove vps       # stop keeping it updated; its copies stay as they are
omaintain updates show --json      # the job: folders, forks' heads and parents, update commands
omaintain machines --json --any-os # the tailnet's Linux and macOS machines the panel offers
```

## Needs

- [`gh`](https://cli.github.com/) 2.81 or newer (older ones can't print `gh auth status --json`; the engine pushes through `gh auth git-credential`), signed in to
  github.com. If it isn't, the panel says so and its "Sign in to GitHub" button opens `gh auth login` in a terminal.
- `git`
- a systemd user session, for the schedule
- `python3` 3.9 or newer (standard library only)

## Switching forks on

In the panel, flip the switch of a fork. From a terminal the same thing is:

```sh
omaintain forks --json   # the account's forks and which are switched on
omaintain enable owner/fork
omaintain disable owner/fork
```

A fork that is not one of your account's forks, or is archived, is refused with exit code 2. The choice is kept in
`$XDG_CONFIG_HOME/omaintain/config.json` (`~/.config/omaintain/config.json`); a switched-off
fork keeps its entry.

## Settings

The panel's gear turns it to the settings, in two tabs, Forks and Upkeep, opened on the one the front was showing.
Each holds its own Schedule, Agent and Reviewer sections; nothing is shared between forks and upkeep. The line under the panel's title,
"Runs on vps" or "Runs here", is the one setting both share: it opens the machines (see Machine).

The Forks tab's Schedule section starts with two switches, one set for all the switched-on forks, which can be chosen before the first fork is switched on. A terminal
sets the same two and `agent`, which the panel leaves out:

```sh
omaintain set <sync|merge|agent> <on|off>
```

- `sync` (on): open the scheduled upstream sync PR. Off, no new upstream merge is pushed; an open PR is still tended.
- `merge` (on): merge the sync PR once its checks pass. Off, the PR is left for you, and status shows its checks as
  `ready` once they pass.
- `agent` (on): hand an upstream conflict to the agent (see Agent). Off, it waits for you.

`run --verbose` says which steps a setting skipped. Before 0.10.0 each fork held its own switches; such a config
is read as the one set: a switch is on when any switched-on fork had it on.

Two switches are each fork's own, in its strip in the panel, both off until you turn them on:

```sh
omaintain set owner/fork <tags|local-checks> <on|off>
omaintain set owner/fork check-command "make test"
omaintain set owner/fork check-command none
```

- `tags`, Release tags: push calendar release tags. When the default branch is ahead of its latest tag and the checks
  on its head passed, the engine pushes `v<year>.<month*100+day>.<n>` (UTC date, no leading zeros, n counting up per
  day, so `v2026.105.1` is the first on 5 January 2026) as you, so that tag-triggered workflows run. Only tags of that
  form count, upstream's included; a tag is never moved or deleted. From 0.10.0 to 0.16.0 this was one switch for all
  forks: a config that had it on is read with tags on for each fork switched on then, and off for the others.
- `local-checks`, Local checks: for a fork GitHub runs no checks of, because its Actions are off or it has no CI.
  The fork's check command, the field under the switch, then says whether a commit passed, and GitHub's check runs
  no longer count for that fork. See Local checks.

### Local checks

The check command runs on the runner, through your login shell, at the root of a fresh checkout of the commit, with a
temp folder of its own; both are removed when it ends. Exit 0 is a pass. It can be a chain, such as
`npm ci && npm run build && npm test`; a command that needs `CI` set exports it itself. It runs in the background, in
its own systemd unit, Sync now's included, so a suite that takes half an hour holds up nothing: a run starts it and a
later run reads its result. At 60 minutes a check stops itself: its process group and what has its `OMAINTAIN_CHECK`
environment variable are killed, and it ends failed at once, its log ending with `timed out after 60 min: stopped` and
its folder gone. A minute later systemd kills whatever is left in its unit (`RuntimeMaxSec`). Without a systemd user
session a check has no unit, so a process that left its group and cleared its environment is missed.
Each commit is checked once; Sync now runs a failed one again, and so does a changed
command. The fork's status line says `checking <sha>` while one runs; a failed or timed-out one shows under it with
its log, which is kept for a week in `$XDG_STATE_HOME/omaintain/checks/`.

- The sync PR merges once the command passed on its head, and the default branch is tagged once it passed there.
- Each result is posted to GitHub as a commit status named `omaintain/local-checks`, which needs no
  Actions, so the PR shows it.
- If the default branch's protection requires checks, which can't run, the merge it refuses is made again as an
  administrator (`gh pr merge --admin`), still only at the head that passed. That goes past everything the protection
  asks for, a required review too. It happens only with this switch on, and only for the sync PR.
- An open sync PR takes upstream's new commits at every run instead of waiting for the next slot, since no check of
  GitHub's starts over when it moves. A check running on its head is left to finish, and a head that passed is left
  for its merge, before the branch moves again.
- On without a check command, the fork gets a `WARN` and nothing merges.

Choose Daily or Weekly, a weekday for Weekly, and an hour in the Schedule section of the panel's Forks settings. The default for all forks is
Monday at 03:00 in the runner's local time. If the runner was off at the scheduled time, its next check catches up.

```sh
omaintain set-schedule --every week --weekday monday --hour 3
omaintain set-schedule --every day --hour 17
```

Each flag is optional. `--hour` accepts 0 to 23. On upgrade, an old `syncEveryDays` value of 1 becomes Daily; all
other values become Weekly. The old `runEveryHours` setting is dropped. Checks now run every hour.

## Running

The timer runs the engine (see Schedule); from a terminal:

```sh
omaintain run                      # every fork switched on
omaintain run --fork owner/fork    # just this one
omaintain run --dry-run            # clone and merge, say what would be pushed or opened
```

`run --fork owner/fork --now` (the panel's "Sync now") treats that fork's sync as due: upstream's news are merged onto
`sync/upstream` and pushed now, onto the open PR or into a new one, whatever the schedule says. It follows every other rule
(merge commit, no force push, the run lock).

Each fork is cloned into a throwaway directory under `$XDG_STATE_HOME/omaintain/work/`, removed
afterwards. Every output line starts with the fork's name; failures start with `WARN`, and the exit code is 1 when
anything warned. Only one run goes at a time on a machine; a second prints `another run is going`.

## Status

```sh
omaintain status --json
```

prints what `forks --json` does and, for every fork, `behind` (commits upstream has that the fork lacks;
`null` when GitHub can't say, as when the compare of a large gap times out, or the fork is archived). For each
switched-on fork it also adds `pr` (`null` or `number`, `url`, `draft`,
`checks` as `passed`, `ready` (passed, with merge off), `failed`, `pending`, `none`, or `unknown` when the PR is known but
its checks can't be read, and the `failed` names), `lastRun` and `needsYou` (a list
of `{kind, text}`, kind being `checks-failed`, `agent-stuck`, `no-agent`, `conflict`, `review` or `warning`), `agent` (`null`, or `since`, `log` and `working` while the claim is younger than
6 hours), `review` (`null`, or the loop's `phase`, `round`, `reason`, `findings` and `log`), and `lastLog` (the kept log
of a loop that is over, or `""`). Each also has its own `tags`, `localChecks` and `checkCommand`, and `check` (`null`, or the `sha`,
`state`, `log` and `timedOut` of its newest local check; `state` is `running`, `passed`, `failed`, or `""` for one to run
again). A fork waiting
for an agent has `waiting: true` in its `agent` or `review` object. Top-level fields include `needsYouTotal` over all
forks, `review` (`enabled`, `agent`, `model`, `effort`, `instructions`), `schedule` (`every`, `weekday`, `hour`),
`settings` (`sync`, `merge`, `agent`, for all forks), and `agent`: `chosen` (`{"preset": id}`, `{"custom": command}`, or `null` with none
installed), `installed` (the presets found, `id`, `name`, `path`), `model` and `effort` (`null` for the harness's
default) and `instructions` (`shipped` or `user`), and the
top-level `conventions` (`true` while "Recommended fork conventions" is on).

Each switched-on fork also has `changelog`, what its last merged sync brought in from upstream, which the panel shows
on the fork's page (click its name; Back returns): `null` before any, else `pr`, `url`, `mergedAt`, `lines` (2 to 5
plain bullets) and, while there are none, `titles` (up to 5 upstream commit titles, merges left out) and `more`. The
conflict agent writes the lines as part of its work; after a clean merge, one short run of the agent chosen under
Agent writes them, at its harness's lowest effort. That run never holds up a sync: when it can't start or fails, the
titles stay. Each merge replaces the last one's, kept in `$XDG_STATE_HOME/omaintain/changelogs/`. Upkeep repos use
the same page for their last merged upkeep PR.

Every run also writes `$XDG_STATE_HOME/omaintain/status.json` after each fork, the record of the last run
per fork (a dry run writes none):

```sh
jq '.forks | map_values(.warnings)' ~/.local/state/omaintain/status.json
```

## Schedule

Switching the first fork on installs a systemd user timer, `omaintain.timer`. It checks every hour,
with up to 15 minutes of jitter, to advance merges, checks and agents and start any due syncs. A missed check runs
at wake-up. Switching the last fork off removes the timer, once nothing the agents left is there for a run to sweep (`schedule show` says so meanwhile). The units run a copy of the engine in `~/.local/share/omaintain/`, refreshed whenever
`VERSION` differs. `journalctl --user -u omaintain` holds each run's lines.

A PR the engine waits on is not left to the hourly check. While a sync PR or an upkeep PR waits for its checks, or an
upkeep draft waits for you to merge or close it, a small user unit (`omaintain-watch-…`, one per PR) runs
`gh event listen` on it and wakes that repo's step when its checks finish, its head moves or it is merged or closed;
it reads the PR once as it attaches, and stops when the wait ends. It needs gh 2.106 or newer and github.com, and
Event Streams is a GitHub preview your account has to be enabled for (sign-up: gh.io/event-streams-signup). Without
any of these it says so once and a waiting PR is read on the hourly run, as before. A watcher that timed out, whose
subscription expired after 24 hours or that found the account's subscriptions all in use is started again by the next
hourly run. A wait that ends leaves its subscription to expire on its own, as another tool may share it.

```sh
omaintain schedule show --json   # {"installed", "active", "next", "version"}
```

## Machine

One machine runs the maintenance: this one, a peer on your Tailscale network, or any ssh host you type in the
panel's machines, opened from the "Runs on" line under its title (an always-on machine such as a headless VPS suits it best). Two machines running it are
still safe, GitHub is the lock, but one is enough.

```sh
omaintain machines --json      # [{"name", "target", "online", "self"}], this machine first
omaintain runner use vps       # or: runner use local
```

`runner use` reaches the machine with `ssh -o BatchMode=yes`, your own keys and ssh config, and checks it has
`python3` 3.9 or later, `git`, `gh` logged in and a systemd user session; it installs none of them, and names what is
missing. It then copies the engine there, sends this machine's config and instructions when that machine has no config
of its own (the review instructions too), installs the timer there, turns on lingering so the timer runs while nobody is logged in (or prints the
`sudo loginctl enable-linger <user>` line to run there), and stops this machine's timer, keeping its config. No
credential is copied: the runner uses its own `gh` login, and its own agent's.

From then on the panel's commands (`forks`, `enable`, `disable`, `set`, `set-schedule`, `set-agent`,
`set-conventions`, `set-review`, `agents`, `status`, `run`, `instructions`) run on that machine over ssh, and the panel says which machine it reads. An engine
there of another version is replaced first, so plugin updates reach it. An unreachable runner exits 2 with
`the runner <target> is unreachable`. "Edit instructions" copies the runner's to a file of its own under
`$XDG_STATE_HOME/omaintain/edit/`, readable by you only, and each saved change of that file is sent
back to that runner. Choosing "Edit instructions" again opens that same copy as it is, never written over, so no
save to it is lost. This machine's own instructions are left as they are. Choosing a machine or resetting the
instructions closes that copy and leaves the file where it is: an editor still open on it saves to a file nothing
sends, so choose "Edit instructions" again afterwards. When the runner did not get what the copy says, as when it was
unreachable, choosing a machine names the file. The plugin never removes a closed copy, as it can't tell when
its editor is done with it: delete the folders under `edit/` yourself when no editor is open on them. A switch
waits for a save that is on its way to the runner, and a reset that a switch overtook is refused. The bar badge of a
remote runner is read when the panel opens and once per run interval.

## Upkeep

Upkeep is the scheduled code upkeep that used to be run by hand as `/maintain`, now run by the same timer as the fork
syncs. It covers the repos you switch on in the panel's Upkeep tab. Forks are left out because they
have the fork sync; a fork's code is upstream's, and a PR that rewrites it would only create conflicts. `upkeep repos`
lists the non-archived repos that are not forks and that the active GitHub login can push to, owned or shared.

On each scheduled day, a run takes each repo that is switched on, one folder at a time, in rotation:

1. The agent works in a fresh clone on a new branch with the simplify prompt for that folder: it picks the one or two
   spots most worth simplifying and cleans them and the code they connect to, with no behavior change. Nothing worth
   changing means nothing changes. It edits files only; the engine commits and pushes.
2. A reviewer, the agent unless upkeep's settings pick another, reads the change. Its findings go back to the agent until the review is clean.
   Findings again on a head the agent's fix left as it was stop the run: the two disagree, and it needs you.
3. The engine pushes the branch and opens the PR as a draft. With "Merge when checks pass" on for the repo it opens the
   PR ready instead.
4. A ready PR waits for its checks: green ones squash-merge it, failed ones start the agent again with the failed logs
   until they pass.

The agents of both loops, the fork resolver and the upkeep agent, work by the same rules, which their reviewers check:
the smallest complete change, existing helpers reused, a bug fix's failing test committed alone before the fix, the
repo's checks run, and an audit of their own diff, written to the file `$OMAINTAIN_AUDIT` names and shown to the
reviewer. The engine holds two of them itself: a first change with no audit goes back to the agent once before the
first review, and so does an upkeep round whose summary labels a new bug fix (a `BUG(name):` line, the one behavior
change upkeep allows) but whose first commit holds more than tests. Each send-back counts as an agent start.

A repo has one open upkeep PR at a time: while the last one is open (a draft or a PR that needs you), its slots are skipped (and "Run now"
says it waits on PR #N). Each timer run reads the PR from GitHub; once merged or closed, the next slot takes the next folder (a closed PR is read again, in case you reopen it). A repo switched off keeps its last run while its PR is open, so switching it on again does not open a second one.

In the Upkeep tab, click a repo's name to see what its last merged upkeep PR changed, when it merged, and a link to
the PR. The chevron opens the merge switch, Run now, and the log. `upkeep status --json` reports each repo's
`changelog`: `null` until a merge is recorded, then `pr`, `url`, `mergedAt`, and up to five plain summary lines in
`lines`. If there is no summary, the PR title is shown instead. Each merge replaces the previous record, whether
the engine or you merged it.

A run's whole story is one log, `upkeep/<owner>.<name>/run-<stamp>.log`, that the panel opens: the agent, each review round,
each fix round and each CI fix round append to it under a marker line, with the verdicts and the engine's decisions as `[engine]`
lines (rendered and redacted as the fork logs are). It is removed after a week.

Upkeep stops if an agent or a git/GitHub step fails, a reviewer reports a blocker or repeats findings on an unchanged
commit, or either loop reaches 20 agent launches. Ordinary findings and failed CI checks do not stop the run:
the agent gets the findings or the failed logs and tries again. The panel's Upkeep tab shows the repos that need you
and the bar badge counts them. An agent that fails is said in one sentence ("the agent stopped with an error", or
"Claude hit its usage limit, resets 9:10pm" when its harness ran out of usage), a failed git or GitHub step by its
first words ("git push failed (exit 1)"); the run's log has the rest. A PR whose checks can't be read stays waiting for
them and needs you with that sentence until a later run reads them, which clears it.

**Retry** reviews the stopped checkout's commit again on the same branch with a fresh launch budget. **Dismiss** clears
the stop and removes the checkout and scratch files, but keeps the log and leaves any open PR alone. Neither action
changes the schedule or takes another turn in the folder rotation.

Upkeep has its own schedule, agent and reviewer, apart from the fork settings, in the Upkeep tab of the settings:
Schedule has the day chips (Monday and Thursday by default, at least one stays chosen) and the hour (03:00 by default,
the runner's clock); Agent the agent with its model and effort (the first installed preset by default, a custom command
allowed) and its instructions, shipped as `prompts/upkeep.md` until you edit them; Reviewer the reviewer with its model and effort ("Same as the agent" by default, with the agent's model and
effort) and its instructions, shipped as `prompts/upkeep-review.md` until you edit them. Upkeep always reviews: there is
no switch. A run keeps the agent and reviewer it started with. One runner serves both forks and upkeep.

```sh
omaintain upkeep repos --json                          # the repos you can push to and whether each is on
omaintain upkeep status --json                         # repos, schedule, agent and what needs you
omaintain upkeep retry owner/repo                       # review the stopped run's commit again
omaintain upkeep dismiss owner/repo                     # clear the stop without publishing
omaintain upkeep on owner/repo                         # or: off
omaintain upkeep merge owner/repo on                   # or: off. Open PRs ready and merge them when checks pass
omaintain upkeep schedule --weekdays monday,thursday --hour 3
omaintain upkeep agent pi --model sonnet --effort high # or: --custom '<command>'; model/effort `default` clears
omaintain upkeep review --agent codex --model gpt-5    # or: --agent same (the agent), --custom '<command>'
omaintain instructions edit|reset|show --upkeep        # the upkeep agent's instructions
omaintain instructions edit|reset|show --upkeep-review # the upkeep reviewer's instructions
omaintain upkeep run [--repo owner/repo [--now]]       # a run now; --now starts that repo even when not due
```

## Unsaved

The **Unsaved** tab lists uncommitted files, unpushed commits and stale worktrees here and on discovered tailnet peers, regardless of the maintenance runner. It checks on the first visit and when you click Refresh or press `r`. Each item shows its repo and a short count or worktree status. Open its chevron for the branch or worktree description and path, or click the repo name to flip to changed files. Select a file to read its diff on demand. The preview uses local Git data on the item's machine and never fetches or edits the checkout. Use `↑`/`↓` to focus a chevron and `Enter` or `Space` to open it.

The tab omits clean machines and remote failures without a prior successful report. Offline machines are folded under **Off**. An offline or failed scan keeps the last reported work and shows when the machine was last scanned successfully, even if that scan found nothing. Local failures are always shown. Maintenance warnings are not part of this list.

Click **Ask** on an item from a successful scan to start an interactive session in that checkout, using SSH for a peer. By default, Ask uses the first supported interactive harness installed on the item's machine. To choose a harness, model, or effort for all items, open the gear and select **Unsaved**. The panel saves those choices locally without changing Forks or Upkeep. The picker uses local model information; Ask checks the actual item host and reports if your chosen harness is missing instead of picking another.

The peer needs the harness on its login shell’s `PATH`, not Omaintain. Ask starts with a read-only briefing: inspect the work, recommend what to do, then wait for your decision. It does not bypass tool approvals or start a maintenance run. Pi starts with read-only tools because it does not prompt for tool approval.

**Discard** removes an unpushed local branch. Before confirming, review the machine, repository, exact branch, full commit ID and whether the checkout will switch. If you are on that branch in a clean main checkout, the helper can switch to the local default branch first. It refuses an unsafe switch, a protected branch, a branch checked out elsewhere or a stale preview. It does not remove worktrees or contact Git remotes. Leave uncommitted edits and stale worktrees to Ask.

Discard needs Orchestrator's `git-drop-merged` with guarded discard v2 on the item's machine. If the panel asks you to update Orchestrator there, it has not changed the checkout. The helper keeps local undo under `refs/git-drop-merged/recovery-v2/` for seven days. Copy the restore command from the panel and run it before the shown expiry in the named repository on the named machine. If Discard reports partial progress or an unclear outcome, check the checkout and recovery refs there before retrying.

`omaintain unsaved fetch [--drift PATH]` prints the full JSON report, including peers not shown in the tab. Android and iOS peers are listed as `unsupported` and are not scanned over SSH. Other discovered peers remain eligible. On first use, Omaintain can seed its own cache from the standalone widget's cache without changing it.

## Development

```sh
tests/run.sh
```

runs the unit tests, validates `manifest.json`, and, when Omarchy is installed, `omarchy plugin validate` and `qmllint`.

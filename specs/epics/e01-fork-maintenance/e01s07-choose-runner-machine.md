# e01s07 — Choose the machine that runs the maintenance

## 1. Story

As a user with several machines, I pick which one runs the maintenance, this one or one on my Tailscale network or
any ssh host I type, and the plugin sets it up there over SSH and shows me its forks and runs as if it were local, so
the maintenance can live on an always-on machine such as a headless VPS.

## 2. Type, risk, context

**type:** feat · **risk:** P1 (installs software and a timer on another machine) · **context:** engine runner and
forwarding, panel machine picker · **repo:** this plugin's repo, `omarchy-fork-maintenance` · **stack:** stacks on e01s06

Expected size: about 420 changed lines without tests.

Accepted limits:

- The runner needs `python3` 3.9 or later, `git`, `gh` logged in, and a systemd user session; the plugin checks and
  names what is missing, it installs none of them. Logging in to `gh` (and to the agent's harness) on the runner is
  the user's one step, as owner decision 2 allows.
- A runner that isn't a desktop needs lingering for its user timer to run while nobody is logged in. The engine runs
  `loginctl enable-linger`; where the system refuses it without root, the panel shows the one `sudo loginctl
  enable-linger <user>` line to run there.
- For a remote runner the bar badge is read over SSH when the panel opens and then once per run interval, since the
  local `status.json` watch of e01s03 sees only this machine. That timer is part of the accepted schedule exception.
- "Open log" for a remote runner opens a terminal with `ssh <host> less +G <log>`.
- The Machine section's clicks in the installed panel are checked in the epic's last story, when the plugin is
  installed for real. This story ran the commands the panel runs (`runner use`, `instructions edit`,
  `instructions put --edited`) against a live runner over ssh.

## 3. Context

forks.py, the owner's previous fork script, ran on every machine the owner's maintenance runs on, safely because GitHub is the lock. Owner
decision 6: the user picks one runner from this machine, the Tailscale peers and a typed ssh host; one machine runs,
two are still safe. omarchy-unsaved-work already finds peers with `tailscale status --json`, names them by their
MagicDNS label, prefers an ssh-config alias that resolves to the peer (`ssh -G`), and runs its script there with
`ssh -o BatchMode=yes -o ConnectTimeout=5`. That approach is reused.

## 4. Zoom-out (existing modules)

- **`omarchy-fork-maintenance`** entry script: every command acts on this machine. This story makes the panel-facing
  commands forward to the chosen runner.
- **`engine/schedule.py`** (e01s02, e01s04): unit texts and the self-install copy to
  `~/.local/share/omarchy-fork-maintenance/`. Reused as is on the runner.
- **`Service.qml`** (e01s03): watches the local `status.json`. This story switches to a timer for a remote runner.

## 5. Requirements

#### ADDED: R1 Machines

`machines --json` prints `[{"name", "target", "online", "self"}]`: this machine first, then the Tailscale peers
(`target` is an ssh-config alias that names or resolves to the peer, else its MagicDNS label), offline peers
included; when `tailscale` is missing or stopped, only this machine.

#### ADDED: R2 Choose a runner

`runner use <target>` (or `runner use local`):

1. Checks the target over `ssh -o BatchMode=yes -o ConnectTimeout=5`: python3 ≥ 3.9, git, gh, `gh auth status`,
   `systemctl --user`. A failure prints one line naming what is missing and changes nothing.
2. Copies the engine (entry script, `engine/`, `prompts/`, `VERSION`) to the target's
   `~/.local/share/omarchy-fork-maintenance/` as a tar stream over the same ssh.
3. When the target has no `config.json`, sends this machine's config and the instructions override, if any; a
   target with a config keeps it, so switching back and forth loses nothing.
4. Runs there `schedule install` (units and timer when a fork is switched on) and `loginctl enable-linger`, reporting
   a refused linger as above.
5. Stops and disables this machine's timer, keeping its config, so one machine runs.
6. Saves `{"runner": "<target>"}` in `$XDG_CONFIG_HOME/omarchy-fork-maintenance/panel.json`.

Choosing `local` reverses 5 and 6 here and stops the old runner's timer over ssh when it is reachable; when it is not,
the panel says the old runner still has its timer (harmless, GitHub is the lock).

#### ADDED: R3 Forwarding

With a remote runner in `panel.json`, `forks`, `enable`, `disable`, `set`, `set-cadence`, `set-agent`, `agents`,
`status`, `run` and `instructions show|reset` run on the runner: `ssh -o BatchMode=yes <target>
~/.local/share/omarchy-fork-maintenance/omarchy-fork-maintenance <args…>`, each argument shell-quoted, its output and
exit code passed through. `run --fork <slug> --now` starts detached there (`systemd-run --user --collect`); the unit
writes its two streams to files, which are printed when it ends, since a unit's output goes to the journal. Before
the first forwarded call of a panel session, when the runner's `schedule show --json` `version` differs from this
`VERSION`, the engine is copied again (R2 step 2), so plugin updates reach the runner with no step. An unreachable
runner prints `the runner <target> is unreachable` and exits 2.

#### ADDED: R4 Instructions on a remote runner

`instructions edit` with a remote runner copies the runner's file (or the shipped one) to a file of its own under
`$XDG_STATE_HOME/omarchy-fork-maintenance/edit/`, readable by the user only, names it in `panel.json` (`editing`) and
prints its path, which the panel opens; this machine's own override is not touched. The service watches the file
`panel.json` names and, on each change, runs `instructions put --edited`: the engine reads that file and sends it to
the runner (`instructions put` reading stdin there). Editing again returns the open copy as it is: the engine writes
a copy once, when it makes it, since an editor may save to it at any time. Edits, saves, `instructions reset` and
`runner use` take one lock (`panel.lock`) around their read of `panel.json` and what they do with it, and a save
keeps it until the runner has the text (ssh runs with `ServerAliveInterval=5`, so a connection gone silent ends the
save): a save goes only to the runner its copy was opened for, and no switch or later save passes it. Each
`runner use` writes a new `selection` id, the same machine chosen again too; an edit whose fetch a switch overtook,
or a reset given before a switch and arriving after it, sees another id and is refused, leaving the new choice, its
copy and its runner's instructions alone. `runner use` and `instructions reset`
remove the entry and leave the copy where it is, since its editor is no part of the lock and may save at any time: an
editor left open across them saves to a file nothing watches or sends, so it can change neither another runner's
instructions nor this machine's, and what it saved stays in that file. A digest beside the copy says which text of it
the runner has, written at the fetch and after each save that arrived; `runner use` names in its last line an open
copy that says something else, as after a save to an unreachable runner, so no edit is lost to a switch. The engine
never removes a closed copy: nothing tells it that no editor can still write to one, by its path or through a file it
keeps open, so the user deletes the folders under `edit/`. (The first design copied to the local override path, which
every editor shared; the second refreshed an open copy from the runner, which could write over a save; the third
removed the copies at each choice and the fourth a week after their last save, each of which could remove a save.)

#### ADDED: R5 Panel

A Machine section lists R1's machines with the runner marked, offline peers dimmed, and a field "Other ssh host"; a
choice runs `runner use` with a progress line and shows its one-line answer. Every view states which machine it reads
("Running on vps"). An unreachable runner shows its last status grayed with "vps unreachable since <time>".

## 6. In scope

`engine/runner.py`, `engine/tailnet.py`, `engine/agents.py` (instructions put), `omarchy-fork-maintenance`,
`Service.qml`, `Panel.qml`, `Model.js`, `README.md`, `tests/test_runner.py`, `tests/test_tailnet.py`.

## 7. Out of scope

Installing python3, git, gh or a harness on the runner; macOS runners; several runners sharing the forks.

## 8. Data and contracts

- `panel.json`: `{"runner": "local" | "<ssh target>", "selection": "<id>"}`, on the desktop only; with a remote
  runner, also `"editing": "<path>"` while a copy of its instructions is open for editing (R4).
- Forwarded commands keep their local contracts; exit 2 means the runner is unreachable.

## 9. Design

`engine/tailnet.py` carries omarchy-unsaved-work's `node_name`, `tailnet_peers`, `ssh_aliases`, `resolve_ssh` and
`shell_path` (same behavior; tests ported). `engine/runner.py` holds `check`, `copy_engine`, `use` and `forward`,
running ssh through one injectable runner so tests check the commands and quoting without a network. Forwarding lives
in the engine rather than in QML so the panel keeps one code path. This replaces the epic's first wording ("the panel
calls it locally or over ssh") with the panel calling the local engine, which forwards.

## 10. Security

security: medium. Only ssh with `BatchMode=yes` (no password prompts, the user's own keys and ssh config); every
forwarded argument shell-quoted; the target string is validated (no leading `-`, passed after `--`). No credentials
are copied: the runner uses its own `gh` login. The tar stream carries only the engine's files.

## 11. Dependencies

`tailscale` CLI [OK] (optional; absent means this machine only), `ssh` [OK], `tar` [OK].

## 12. Stack layer

Stacks on e01s06.

## 13. Steps

1. Port the tailnet tests from omarchy-unsaved-work (peer names, alias resolution, no tailscale) → verify: `python3 -I -m unittest discover -s tests -p 'test_tailnet.py' -v`
2. Failing runner tests: check names the missing tool; copy then config only when the target has none; schedule and
   linger there; local timer stopped; panel.json saved; `local` reverses it; forwarded args quoted including a slug
   with a quote; version mismatch recopies; unreachable is exit 2; instructions put → verify: `python3 -I -m unittest discover -s tests -p 'test_runner.py' -v` fails first.
3. `engine/runner.py`, `machines`, `runner use`, forwarding in the entry script → verify: `python3 -I -m unittest discover -s tests -p 'test_runner.py' -v`
4. Panel Machine section, remote badge timer, instructions watch → verify: `tests/run.sh`
5. On this machine → verify: `./omarchy-fork-maintenance machines --json | jq -e '.[0].self == true and all(has("target") and has("online"))'`

## 14. Tests

`tests/test_tailnet.py` and `tests/test_runner.py` as steps 1 and 2.

## 15. Observability

`runner use` prints each step it did; the panel shows the runner and when it was last reached.

## 16. Performance

One ssh connection per forwarded call; the panel batches its reads into one `status` call.

## 17. Acceptance criteria

```gherkin
Scenario: Moving the maintenance to a VPS
  Given this machine maintains me/app and the Tailscale peer "vps" has python3, git and gh logged in
  When the user chooses "vps" in the Machine section
  Then the engine and me/app's config are on vps
  And vps's omarchy-fork-maintenance.timer is enabled
  And this machine's timer is disabled

Scenario: A runner without gh login
  Given the peer "box" has gh installed but not logged in
  When the user chooses "box"
  Then the panel says "box: gh is not logged in, run gh auth login there"
  And the runner stays as it was

Scenario: A plugin update reaches the runner
  Given vps runs engine version 0.4.0 and the plugin is 0.5.0
  When the panel opens
  Then vps gets engine 0.5.0 before its status is read
```

## 18. Verification Script

1. `tests/run.sh`
2. Choose the VPS in the panel; `ssh vps systemctl --user list-timers omarchy-fork-maintenance.timer` shows it.
3. Switch a fork on in the panel; `ssh vps jq .forks ~/.config/omarchy-fork-maintenance/config.json` has it.

## 19. Risks

- The Tailscale peer name and the ssh alias differ in user or port: the alias is preferred, as in
  omarchy-unsaved-work.
- A runner whose user session has another `$XDG_CONFIG_HOME`: the engine resolves paths there, never from this side.

## 20. Done when

All step verifies pass and the owner's forks run from the VPS chosen in the panel.

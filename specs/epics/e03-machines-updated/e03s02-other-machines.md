# e03s02 — Other machines get the update too: plugin machines pull it, listed machines get it over SSH

## 1. Story

As a user with more than one machine, I want the fork's copies on my other machines updated after a merge too:
another Omarchy machine with the plugin by itself, and a machine without Omarchy (a server, a Mac) by adding it to a
short list, with nothing installed there, so every copy I run follows the fork.

## 2. Type, risk, context

**type:** feat · **risk:** P1 (it changes working copies on other machines over SSH; same fast-forward-only rules as
e03s01) · **context:** pull from the runner, push over SSH, machine list, panel · **repo:**
`ricardofelixb/omarchy-fork-maintenance` · **stack:** stacks on e03s01

Expected size: about 380 changed lines without tests.

Accepted limits:

- An Omarchy machine with the plugin whose runner is another machine updates when it reads the runner's status: at
  shell start, when the panel opens and once per run interval, so up to one run interval after the merge. The runner
  does not reach into it, since a laptop usually runs no SSH server.
- A listed machine gets the update only from the runner's run, so a merge made by hand reaches it at the next run.
- A listed machine is retried at each run while it is unreachable or its last update failed; a copy left alone there
  waits for the fork's next merge rather than being retried every run, since each retry is an SSH connection.
- Listed machines must accept `ssh -o BatchMode=yes` from the runner with the user's own keys and ssh config and have
  python3 3.9 or later and git; the plugin sets up no keys or SSH servers.
- One folder list, the runner's, is searched on every machine, with `~` as that machine's home.
- Machines offered from Tailscale are Linux and macOS peers; Windows, phones and tablets are not offered. Any machine
  can still be typed as an ssh host.

## 3. Context

e03s01 updates the copies on the machine that runs the maintenance. The owner's decision 4: machines without Omarchy
(the owner's Debian VPS and Mac are examples) get the update pushed by the runner over SSH, the same transport and
machine list as e01s07's runner picker, needing only python3, git and ssh there: no plugin, no scheduler, no launchd;
an unreachable machine is retried on the next run; it reacts to the merge, with no polling of other machines. Decision
1 also covers any other machine with the plugin. The owner's guardrail: the list of other machines is an optional
extra, empty and out of the way until used, assuming no tailnet, no server and no folder layout.

e01s07 already gives: `machines --json` (this machine, then Tailscale's Linux peers with an ssh alias when one
resolves to them; only this machine without Tailscale), the ssh options `-o BatchMode=yes -o ConnectTimeout=5`,
`runner.valid(target)` and exit 255 as unreachable, and on a machine whose runner is another one, a panel that
forwards its commands to the runner and reads its status at start, on opening and once per run interval.

## 4. Zoom-out (existing modules)

- **`engine/copies.py`** (e03s01): standard library only, one job in, results out. This story streams it unchanged to
  listed machines.
- **`engine/runner.py`**, **`engine/tailnet.py`** (e01s07): ssh transport, forwarding, machine list. Reused; the list
  gains macOS peers on request.
- **`engine/sync.py`** (e03s01): the run's update step. This story adds the push after it.
- **`Service.qml`**, **`Panel.qml`** (e03s01): Updates section. This story adds the pull and "Other machines".

## 5. Requirements

#### ADDED: R1 The job a machine gets

The run's update step (e03s01 R5) records each switched-on fork's branch and head in `copies.json` (`heads`), even
when this machine has no copy. `updates show --json` prints `{"enabled", "folders", "tasks": [{"kind": "fork",
"slug", "branch", "head", "command"}], "machines": [...]}` from the config and those heads, with no GitHub read.

#### ADDED: R2 Plugin machines pull

On a machine whose runner is another machine (e01s07's `panel.json`), `updates pull` runs `updates show --json` on
the runner (forwarded, e01s07 R3), then, when `enabled`, runs that job with `engine/copies.py` here and writes this
machine's `copies.json`, the update commands' output going to this machine's `updates.log`. The service runs it each
time it reads the runner's status (shell start, panel open, once per run interval). An unreachable runner changes
nothing here. On the runner itself `updates pull` does nothing: the run's step covers it.

#### ADDED: R3 Machines to keep updated

`updates.machines` in `config.json`: a list of objects `{"target": "<ssh target>"}`, empty by default. `updates add
<target>` refuses `local`, this machine and the runner, and an invalid target (e01s07's `valid`); checks the target
over `ssh -o BatchMode=yes -o ConnectTimeout=5` for python3 ≥ 3.9 and git, printing one line naming what is missing
and adding nothing on failure; else adds it and pushes to it at once (R4). `updates remove <target>` removes it and
its record. `machines --json --any-os` lists e01s07's machines plus Tailscale's macOS peers, each with `"os"`;
without the flag the answer is e01s07's.

#### ADDED: R4 Push after the run

With updates on, after the run's update step, each listed machine is pushed to when a fork's head differs from the
head it last got, or its last push failed or did not reach it:

`ssh -o BatchMode=yes -o ConnectTimeout=5 <target> python3 - <job>`, with `engine/copies.py` on stdin and the job of
R1 as one shell-quoted argument. Nothing is copied to or left on the machine but the copies' own updates. The JSON it
prints is recorded in `copies.json` under `machines.<target>`: `{"at", "reached": true|false, "error", "forks":
{"<slug>": {"head", "copies": [...]}}}`, the update commands' output appended to `updates.log` under the machine's
name. Exit 255 records `reached: false` and a WARN line `<target> unreachable, retried next run`; other failures
record `error` and a WARN line. Machines are pushed to one at a time, each with a 20 minute cap.

#### ADDED: R5 Panel

- Under the Updates section, "Other machines" shows "Also keep machines without the plugin updated (they need
  python3, git and ssh)" and an "Add a machine" button; nothing else while the list is empty.
- "Add a machine" offers `machines --json --any-os` peers other than this machine and the runner, when there are any,
  and an "ssh host" field; a choice runs `updates add` with a progress line and shows its one-line answer.
- Each listed machine shows when it was last reached, its copies per fork with states and reasons as on the cards,
  "unreachable since <time>" when it is, and a remove button.
- On a machine whose runner is another one, the cards' copies line shows this machine's copies, from its own
  `copies.json`.

#### ADDED: R6 README

The section from e03s01 gains: other Omarchy machines with the plugin update themselves; machines without it can be
listed, what they need, and that nothing is installed there.

## 6. In scope

`engine/copies.py` (results only, no change of behavior), `engine/sync.py`, `engine/runner.py`, `engine/tailnet.py`,
`engine/config.py`, `omarchy-fork-maintenance`, `Service.qml`, `Panel.qml`, `Model.js`, `README.md`,
`tests/test_machines_update.py`.

## 7. Out of scope

A general machine updater (Omarchy updates, other operating systems' packages, anything but a fork's copies), which
the owner may want later; installing keys, SSH servers or anything on a listed machine; Windows machines; reaching a
plugin machine over SSH.

## 8. Data and contracts

`config.json`: `"updates": {"machines": [{"target": "vps"}]}`. `updates show --json` as R1; `copies.json`:
`{"heads": {"<slug>": {"branch", "head"}}, "forks": {…e03s01…}, "machines": {"<target>": {…R4…}}}`.

## 9. Design

Machines are objects and the job has a `version` and task `kind`s, so a later general updater adds a field or a kind
rather than a new transport. `engine/copies.py` stays standard library only, Python 3.9 syntax and free of engine
imports, so it runs as one stream. Which machines need a push is a pure function of the heads and the records,
tested without ssh; the transport is tested with a fake `ssh` on `PATH` that runs the command here.

## 10. Security

security: medium. SSH uses the user's own keys and config with BatchMode, as e01s07 does; no credential is copied or
stored. The target is checked with `runner.valid` and passed after `--`-safe ssh options; the job is one
`shlex.quote`d argument and is data to the script. The update command is the user's own, from their config, run as
them on their own machines. What a machine prints back is parsed as JSON and shown as text.

## 11. Dependencies

None new. On listed machines: python3 ≥ 3.9, git, an SSH server.

## 12. Stack layer

Stacks on e03s01.

## 13. Steps

1. Failing tests: `updates show --json` from config and heads; which machines a run pushes to (head moved, last push
   unreachable, last push failed, all current); a push through a fake `ssh` runs `engine/copies.py` on a throwaway
   clone and records the result; exit 255 records unreachable and retries next run; updates off pushes nothing;
   `updates add` refuses local, the runner, an invalid target and a machine missing git or python3; `updates pull`
   runs the runner's job here and is a no-op on the runner; `machines --json --any-os` adds macOS peers with `os` and
   the flagless answer is unchanged → verify:
   `python3 -I -m unittest discover -s tests -p 'test_machines_update.py' -v` fails first.
2. Job, pull, push, records and `updates add|remove|pull|show` → verify:
   `python3 -I -m unittest discover -s tests -p 'test_machines_update.py' -v`
3. `engine/copies.py` still runs as one stream on Python 3.9 → verify:
   `! grep -En '^\s*(from|import) engine' engine/copies.py && python3 -I -c "import ast; ast.parse(open('engine/copies.py').read(), feature_version=(3, 9))"`
4. Panel and README → verify: `tests/run.sh`
5. The job and machine list answer here → verify:
   `./omarchy-fork-maintenance updates show --json | jq -e 'has("enabled") and (.tasks | type == "array") and (.machines | type == "array")' && ./omarchy-fork-maintenance machines --json --any-os | jq -e '.[0].self == true and all(.[]; has("os"))'`

## 14. Tests

`tests/test_machines_update.py` as step 1, reusing e03s01's throwaway repositories and e01s07's fake `ssh`.

## 15. Observability

The run log gets one line per machine pushed to (`vps: 1 copy updated`, `vps unreachable, retried next run`);
`updates.log` the update commands' output under each machine's name.

## 16. Performance

One SSH connection per listed machine per run, only when a fork moved or its last push failed; none for plugin
machines.

## 17. Acceptance criteria

```gherkin
Scenario: One laptop, nothing to set up
  Given a user has one Omarchy machine and no Tailscale
  When they open the Updates section
  Then "Other machines" shows only its one line and the Add a machine button

Scenario: A second Omarchy machine with the plugin
  Given a laptop whose runner is another machine
  And the laptop has a clean clone of a switched-on fork
  When the runner merges the fork's sync PR and the laptop's panel next reads the runner's status
  Then the laptop's clone is at the fork's head

Scenario: A server without Omarchy
  Given the ssh host "vps" is in the list and has a clean clone of the fork in ~/Projects
  When a run merges the fork's sync PR
  Then the runner runs the update there over ssh and the clone is at the fork's head
  And nothing of the plugin is left on vps

Scenario: Unreachable, then back
  Given a listed machine is off during the run that merges
  When the next run starts and the machine is on
  Then the machine is updated in that run

Scenario: Missing git
  Given a machine without git
  When the user adds it
  Then the answer says git is missing and the list is unchanged
```

## 18. Verification Script

1. `tests/run.sh`
2. Add an ssh host that has a clean clone of a switched-on fork behind its default branch; the add pushes at once:
   the clone is at the fork's head, and the panel lists the machine with "1 copy updated". Turn the machine off, merge
   a sync PR, run: the panel shows it unreachable; turn it on, run again: it is updated.

## 19. Risks

- A listed machine's python3 is older than 3.9: the add check refuses it with the version found.
- The runner's status read on a plugin machine fails often: its copies lag until a read succeeds, shown by the last
  update time on its cards.

## 20. Done when

All step verifies pass; another Omarchy machine with the plugin and a listed machine without it both reach the fork's
head after a merge, with nothing set up on either beyond the list entry for the second.

# e01s08 — Recommended fork conventions

## 1. Story

As a user who wants my forks to stay cheap to merge, I turn on one switch, "Recommended fork conventions", and from
then on the conflict agent also follows the fork-maintenance conventions (fork code in fork-owned folders behind
one-line hooks, the `docs/fork.md` inventory walked after the merge), and my everyday agents on this machine get the
same conventions as a skill. Turning it off takes back exactly what it added.

## 2. Type, risk, context

**type:** feat · **risk:** P1 (writes into other tools' skill folders) · **context:** shipped skill, prompt assembly,
harness skill folders, panel switch · **repo:** this plugin's repo, `omarchy-fork-maintenance` · **stack:** stacks on
e01s07

Expected size: about 300 changed lines without tests, plus the skill file (99 lines of prose).

Accepted limits:

- Off by default. With it off nothing of the skill reaches any agent; e01s05's neutral instructions are all the
  conflict agent gets.
- The skill is installed on this machine (the one showing the panel) only. A remote runner's conflict agent gets the
  conventions through its prompt; that machine's everyday agents don't get the skill.
- Where a harness already has a skill named `fork-maintenance` that the plugin didn't install (the owner's own,
  linked from the owner's maintenance repo, is one), it is left alone and the panel says so. That harness keeps the user's
  version.
- Removing the plugin without turning the switch off first leaves the installed copies: Omarchy plugins have no
  uninstall hook (checked in Omarchy's plugin docs, 2026-11-29). The README says to
  turn it off first.
- Skill folders are those each harness documented on 2026-11-29 (section 3). A harness that moves its folder needs
  the table in `engine/skills.py` updated.
- A copy that is to be deleted or replaced is moved aside and checked a second time first, so a save by path in
  between is kept. A program that holds one of the copy's files open across the move and writes through that handle
  afterwards can lose that write. Decided 2026-11-30: keeping every removed copy instead would leave folders behind
  for good.

## 3. Context

Today forks.py's agent gets `fork-conflicts.md` plus the whole fork-maintenance skill
(`<previous fork script's repo>/skills/fork-maintenance/SKILL.md`, MIT, front matter removed), with "nobody
answers questions here, so where the skill says to ask, stop with `BLOCKED:` instead". e01s05 ships only the neutral
rules any fork needs. The owner's conventions come back here as an opt-in extra; the owner turns it on, so for them
the agent's instructions match today's.

User-level skill folders, from each harness's docs on 2026-11-29:

| harness | folder | source |
|---|---|---|
| Claude Code | `~/.claude/skills/<name>/SKILL.md` | code.claude.com/docs/en/skills ("personal" skills) |
| Codex | `~/.agents/skills/<name>/` | learn.chatgpt.com/docs/build-skills (user location `$HOME/.agents/skills`); openai/codex#10437 |
| pi | `~/.agents/skills/<name>/` (also `~/.pi/agent/skills/`) | pi docs `docs/skills.md`, "Agent Skills locations" |
| Gemini CLI | `~/.agents/skills/<name>/` (also `~/.gemini/skills/`) | gemini-cli `docs/cli/skills.md`; google-gemini/gemini-cli#18151 |
| Antigravity | `~/.gemini/config/skills/<name>/` | antigravity.google/docs/skills (global); antigravity-cli#103, maintainer reply 2026-09-05 lists it first of the CLI's global folders |

Codex, pi and Gemini CLI share `~/.agents/skills/`, so one copy there serves all three; a second copy in `~/.gemini/skills/` or
`~/.pi/agent/skills/` would make those harnesses see the skill twice (pi warns on a name collision).

## 4. Zoom-out (existing modules)

- **`engine/agents.py`** (e01s05–s06): presets, detection, prompt assembly from facts plus the shipped or user
  instructions. This story appends the conventions when the switch is on.
- **`engine/runner.py`** (e01s07): forwarding list and the engine copy (entry script, `engine/`, `prompts/`,
  `VERSION`). This story adds `set-conventions` to the list and `skills/` to the copy; `skills` stays local.
- **`Panel.qml`** (e01s06): Agent section. This story adds the switch there.

## 5. Requirements

#### ADDED: R1 Shipped skill

`skills/fork-maintenance/SKILL.md` is a copy of the owner's fork-maintenance skill: same front matter (`name`, `description`,
`license: MIT`) and body. The plugin's `LICENSE` already covers it; the README credits it as an optional extra.

#### ADDED: R2 Switch

`config.json` (on the runner) gains `conventions` (default `false`); `set-conventions on|off` sets it and is
forwarded to a remote runner like the other settings. Status gains top-level `conventions`.

#### ADDED: R3 Conflict prompt with conventions

With `conventions` on, the prompt is the facts, then the instructions in use (shipped or the user's, e01s06), then a
`# Fork conventions` section: "Nobody answers questions here, so where these conventions say to ask, stop with
`BLOCKED:` instead." followed by the skill's body without its front matter. With it off, no word of the skill is in
the prompt.

#### ADDED: R4 Skill installed into detected harnesses

`skills install` (run on this machine) copies `skills/fork-maintenance/` into the folder of each harness detected
here (e01s05's detection), once per distinct folder, and records each copy with its SHA-256 in
`$XDG_STATE_HOME/omarchy-fork-maintenance/skills.json`. A folder that already holds a `fork-maintenance` the record
doesn't own (a copy, a link or anything else) is not touched and is reported as "yours, left as is". `skills remove`
deletes each recorded copy whose content matches its record, when it is found and again once it is moved aside for
deletion, and nothing else, then empties the record; a recorded copy the user edited is left, reported and dropped
from the record. A newer shipped skill replaces a copy under the same two checks. `skills status --json` lists per
harness `{"harness", "path", "state": "installed" | "yours" | "edited" | "absent"}`.

#### ADDED: R5 Stays current with no step

While the switch is on, the panel runs `skills install` when it opens and after a plugin update: a harness installed
since gets its copy, and recorded copies still matching their record are replaced by a newer shipped skill. No timer.

#### ADDED: R6 Panel

In the Agent section, a switch "Recommended fork conventions (recommended)", off by default, with one line under it:
"Agents keep fork code in fork-owned folders behind small hooks and keep a docs/fork.md inventory. Installs the
fork-maintenance skill into: <harnesses>." Turning it on runs `set-conventions on` and `skills install`; off runs
`set-conventions off` and `skills remove`. The per harness states of R4 are listed under it.

## 6. In scope

`skills/fork-maintenance/SKILL.md`, `engine/skills.py`, `engine/agents.py`, `engine/config.py`, `engine/runner.py` (copy
`skills/` with the engine to a remote runner), `omarchy-fork-maintenance`, `Panel.qml`, `Service.qml`,
`Model.js`, `README.md`, `tests/test_conventions.py`.

## 7. Out of scope

Installing the skill on other machines than this one; editing the skill from the panel (the user edits the instructions
of e01s06, or their own skill copy, which then counts as theirs); any other skill.

## 8. Data and contracts

`config.json` gains `conventions`; `skills.json` is `{"version": 1, "copies": [{"path", "sha256"}]}`; status gains
`conventions`; `skills status --json` as in R4.

## 9. Design

`engine/skills.py` holds the harness-to-folder table, install, remove and status, with the home folder injectable so
tests use a temporary one. Copies, not links: a link into the plugin's folder would dangle once the plugin is removed.
Ownership is the record plus a content match, checked twice (section 10), so nothing the plugin didn't write is
deleted, nor what the user changed before the second check.

## 10. Security

security: medium. Writes only `fork-maintenance/` folders inside the documented skill folders under the user's home;
never follows a symlink when removing, the copy's own (a link is "yours") or one on the way to it; never deletes a
file not in its record. A copy is moved aside under a random name in the same folder and checked again there before
it is deleted or replaced; one changed by then is moved back and kept. A write through a file handle opened before
the move and used after the second check is not seen (accepted limits, section 2).

## 11. Dependencies

None new.

## 12. Stack layer

Stacks on e01s07.

## 13. Steps

1. Failing tests: prompt with conventions on is facts, instructions, the BLOCKED line and the skill body; with it off
   holds none of the skill; install writes one copy per distinct folder for the detected harnesses; an existing
   folder or link is "yours" and untouched; remove deletes only recorded unchanged copies; an edited copy is kept;
   a newer shipped skill replaces unchanged copies; a harness installed later gets its copy on the next install →
   verify: `python3 -I -m unittest discover -s tests -p 'test_conventions.py' -v` fails first.
2. `engine/skills.py`, `skills install|remove|status`, the prompt section, `set-conventions` and its forwarding →
   verify: `python3 -I -m unittest discover -s tests -p 'test_conventions.py' -v`
3. Shipped skill matches the owner's today (`PREVIOUS_FORK_SCRIPT_REPO` is the checkout of the owner's maintenance
   repo; the verify stops with a message when it is unset) → verify: `cmp skills/fork-maintenance/SKILL.md "${PREVIOUS_FORK_SCRIPT_REPO:?path to the previous fork script repo}/skills/fork-maintenance/SKILL.md"`
4. Panel switch, its line and per harness states → verify: `tests/run.sh`
5. On this machine → verify: `./omarchy-fork-maintenance skills status --json | jq -e 'all(.state == "installed" or .state == "yours" or .state == "edited" or .state == "absent")'`

## 14. Tests

`tests/test_conventions.py` as step 1, with a temporary home and fake detection.

## 15. Observability

`skills status` and the panel list where the skill is and whose it is.

## 16. Performance

A handful of file copies on switch-on and on panel open while on.

## 17. Acceptance criteria

```gherkin
Scenario: Off by default, neutral prompt
  Given a fresh install
  When a conflict is claimed
  Then the prompt has no "docs/fork.md inventory" and no "fork-owned folders"

Scenario: The owner's setup matches today
  Given conventions on and the shipped instructions in use
  When a conflict is claimed
  Then the prompt holds the whole fork-maintenance skill body after the instructions

Scenario: Installed into detected harnesses, sharing one folder
  Given Claude Code, Codex and pi are installed and none has a fork-maintenance skill
  When the user turns conventions on
  Then ~/.claude/skills/fork-maintenance and ~/.agents/skills/fork-maintenance hold the skill

Scenario: The user's own skill is left alone
  Given ~/.agents/skills/fork-maintenance is the user's own link
  When the user turns conventions on and then off
  Then the link is unchanged

Scenario: Off removes only what was installed
  Given conventions were on and the user edited ~/.claude/skills/fork-maintenance/SKILL.md
  When the user turns conventions off
  Then ~/.agents/skills/fork-maintenance is gone and the edited copy stays
```

## 18. Verification Script

1. `tests/run.sh`
2. Turn the switch on; `ls ~/.claude/skills/fork-maintenance` (absent before) holds `SKILL.md`; turn it off; it is
   gone.

## 19. Risks

- A harness reading both a shared and its own folder shows the skill twice if the user also copied it there: their
  copy is theirs; the panel shows both states.

## 20. Done when

All step verifies pass and, with the switch on, the owner's conflict prompt is today's instructions plus the skill.

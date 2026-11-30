# e01s09 — Remove forks.py from the owner's maintenance repo

## 1. Story

As the owner, once the plugin maintains my forks, I want my previous fork script gone, so only one
thing maintains them and there is no second copy of the rules to keep in step.

## 2. Type, risk, context

**type:** chore · **risk:** P2 (removal; the plugin already does the work) · **context:** the owner's maintenance repo ·
**repo:** the owner's maintenance repo, which holds the previous fork script (a different repo from the rest of this epic; this story's branch,
commits and PR land there) · **stack:** none, it comes after e01s01–e01s08 are merged and the plugin is installed

Expected size: about 1,600 removed lines (forks.py 666, its tests, the README section) and 15 changed.

Accepted limits:

- forks.py's leftover state on each machine (the `forks` stamp and `conflict-agents/` logs in the previous script's state
  dir) stays: a few small, inert files nothing reads.
- `skills/fork-maintenance/SKILL.md` stays: it is the owner's guide for any fork work, not only this maintenance. Only
  its use as the unattended agent's task goes; the plugin's agent gets the same text through e01s08's switch.

## 3. Context

Owner decision 8. Until this story, forks.py and the plugin both maintain the owner's forks, which is safe: GitHub is
the lock, e01s05 honors forks.py's claims, and both use the same branch, title and tag rules. This story ends the
double run.

## 4. Zoom-out (existing modules)

What goes or changes in the owner's maintenance repo:

- `maintenance/forks.py` (removed) and `tests/test_maintenance_forks.py` (removed).
- `maintenance/fork-conflicts.md` (removed; the plugin ships its generic version, and the owner's orchestrate wrapper
  lives in the plugin's custom command).
- `maintenance/linux.py`: `import forks` (line 42), `errors += len(forks.forks(DRY, say))` (line 1184) and the
  docstring's "and syncs and tags the forks (forks.py)" (line 20).
- `maintenance/macos/daily.sh`: the header's "sync and tag the forks" (line 3) and the `task "forks (sync upstream,
  tag)" t_forks` line (line 32); `maintenance/macos/lib.sh`: `t_forks()` (line 840).
- `maintenance/README.md`: the "Forks (`forks.py`)" section (from line 68), the `forks.py` mention in the worktrees
  paragraph (line 165) and `python3 maintenance/forks.py --dry-run` (line 207).
- Any other mention found by the step 3 search, such as docs pointing at forks.py for fork upkeep, which then point at
  the plugin.

## 5. Requirements

#### REMOVED: R1 forks.py and its scheduling

forks.py, its tests and fork-conflicts.md are deleted; linux.py and the macOS daily task no longer call it; the
README says fork upkeep is the omarchy-fork-maintenance plugin's, with a one-line pointer.

#### MODIFIED: R2 Nothing else changes

The rest of the maintenance (cleanup, worktrees, bundles, update, drift) runs as before; that repo's test suite
and lint pass.

## 6. In scope

The files in section 4 and docs found by the step 3 search, in the owner's maintenance repo only.

## 7. Out of scope

The plugin's repo; the fork-maintenance skill's content; cleaning forks.py's state files from machines.

## 8. Data and contracts

The owner's maintenance warnings.log no longer gets fork warnings; omarchy-unsaved-work's needs-you list loses them, and
the plugin's own panel shows them instead.

## 9. Design

Deletion, plus the edits listed. No shim.

## 10. Security

security: low. Removes a job that ran an agent with write access.

## 11. Dependencies

The plugin installed with the owner's forks switched on [gate, step 1].

## 12. Stack layer

None; its own branch in the owner's maintenance repo, after the plugin's stories are merged.

## 13. Steps

The verifies read two paths from the environment and stop with a message when one is unset:
`PREVIOUS_FORK_SCRIPT_REPO` is the checkout of the owner's maintenance repo, `FORK_MAINTENANCE_PLUGIN_REPO` is this
plugin's checkout.

1. Gate: the plugin maintains the owner's forks with the recommended conventions on (e01s08) → verify: `cd "${FORK_MAINTENANCE_PLUGIN_REPO:?path to this plugin checkout}" && ./omarchy-fork-maintenance status --json | jq -e '.conventions == true and ([.forks[] | select(.enabled)] | length >= 6)'`
2. Remove forks.py, its tests and fork-conflicts.md; drop the calls in linux.py and the macOS task → verify: `cd "${PREVIOUS_FORK_SCRIPT_REPO:?path to the previous fork script repo}" && test ! -e maintenance/forks.py && test ! -e tests/test_maintenance_forks.py && test ! -e maintenance/fork-conflicts.md && ! grep -n "import forks\|t_forks" maintenance/linux.py maintenance/macos/daily.sh maintenance/macos/lib.sh`
3. README and docs point at the plugin → verify: `cd "${PREVIOUS_FORK_SCRIPT_REPO:?path to the previous fork script repo}" && ! git grep -n "forks\.py\|fork-conflicts\.md" -- ':!specs'`
4. The rest still passes → verify: `cd "${PREVIOUS_FORK_SCRIPT_REPO:?path to the previous fork script repo}" && python3 -m unittest discover -s tests && python3 maintenance/linux.py --dry-run >/dev/null`

## 14. Tests

None new; the suite minus `tests/test_maintenance_forks.py` passes.

## 15. Observability

`journalctl --user -u` of the owner's maintenance no longer has fork lines; the plugin's journal does.

## 16. Performance

The owner's maintenance run gets shorter by the forks step.

## 17. Acceptance criteria

```gherkin
Scenario: The owner's maintenance no longer maintains forks
  Given the plugin maintains the owner's forks
  When the owner's maintenance runs
  Then it touches no fork and logs no fork line

Scenario: Its suite still passes
  When python3 -m unittest discover -s tests runs in the owner's maintenance repo
  Then it passes
```

## 18. Verification Script

1. Step verifies 1–4.
2. After the next weekly sync, the owner's forks got their PRs from the plugin only (the PRs' claim bodies and the
   plugin's journal say so).

## 19. Risks

- Removing it before the plugin runs on an always-on machine would leave forks unmaintained while the desktop is off:
  the gate checks the forks are switched on, and the owner chooses the runner in e01s07 first.

## 20. Done when

All step verifies pass and the PR in the owner's maintenance repo is merged.

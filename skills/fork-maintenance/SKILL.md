---
name: fork-maintenance
description: Keep a fork's code apart from upstream's and send its useful features upstream. Use in any fork.
license: MIT
---

# Fork maintenance

A fork costs time at every upstream merge, in proportion to how many of upstream's lines it
edits. Code in files of its own never conflicts. Edits inside upstream's files conflict again
and again, and a changed upstream default breaks upstream's own tests. So keep the fork's
footprint inside upstream's files as small as you can, and keep upstream's defaults.

Every fork keeps an inventory in `docs/fork.md`: each fork change, where it lives, which kind
it is (below), the hook lines it adds to upstream files, and the repo's quick checks and known
flaky tests. Read it before you change the fork or merge upstream, and update it in the same
commit as the change. List the quick checks under a heading named "Quick checks", each command
in backticks as a list item of its own or as a line of a code block: the conflict agents' merge
report runs exactly those, and guesses from `package.json`, a Makefile or `pyproject.toml` when
the heading is missing.

## Sort the change first

Before building anything in a fork, decide which kind it is:

1. **Useful to anyone.** Build it upstream-ready: upstream's conventions, tests, changelog
   format and language, behind a setting that is off by default. List it in `docs/fork.md` as
   an upstream candidate.
2. **The user's preference over upstream's behavior** (a different default, layout or look).
   Make it a setting whose default is upstream's behavior. The user's own choice lives in their
   stored settings or the fork's config, never in a changed default in code.
3. **Machine-specific** (one PC, one phone, one server). Config or env read at runtime, or a
   script outside the app. Never a code path that only makes sense on one machine.

Changes the user calls truly personal and nobody else needs get dropped, not carried.

## Where fork code goes

- Fork logic goes in fork-owned folders (`src/fork/`, `server/fork/` or the repo's equivalent),
  never spread through upstream's modules.
- An upstream file gets at most a hook: one import plus one call, component or registration.
  When a feature needs more than a few hook lines in one upstream file, that file is missing an
  extension point. Note it in `docs/fork.md` as an upstream PR candidate.
- Fork styles go in their own stylesheet, loaded after upstream's and scoped to the setting
  (`[data-fork-...]`). Never edit upstream's stylesheet in place.
- Fork settings live in their own module, joined to upstream's settings with as few lines as
  possible.
- Fork behavior gets fork-named tests (`fork-*.test.ts`, `scripts/fork-*-regression.ts`). Never
  rewrite an upstream test to match fork behavior: if it fails, the fork changed a default it
  should have kept.
- Never edit upstream's generated files; run its generator.

## Contributing upstream

The fork is the place to try a feature, not to keep it. A feature upstream takes is one the fork
stops carrying.

- Nothing goes upstream without the user's OK: an issue or PR there is public.
- For a large feature, propose opening an issue first that asks whether the maintainer would take it
  behind a setting.
- One feature per PR, branched from `upstream/main`, following upstream's CONTRIBUTING and PR
  rules. Small and focused beats complete. A PR that adds an extension point is the easiest
  for a maintainer to accept, and it shrinks the fork's hooks the most, so propose those first.
- When upstream merges a fork feature or ships its own fix for the same thing, delete the fork's
  copy and use upstream's, even if the fork's version was different. Update `docs/fork.md`.
- When you find a fork change that could go upstream, tell the user and ask whether to send it.

## Merging upstream

- Merge small and often. A day of upstream commits conflicts far less than a month's.
- Turn on `git config rerere.enabled true` in the fork, so a resolved conflict replays itself
  next time.
- `git fetch upstream`, then `git merge --no-ff upstream/main` on a branch or worktree, never in
  a checkout that serves the user's live app. Never rebase, and never resolve a whole file with
  `--ours` or `--theirs`.
- Before you edit a conflict, learn what both sides meant: `git log -p --merge -- <file>` shows
  each side's commits on it, and `docs/fork.md` says which fork change it is.
- Upstream's code is the base. Where upstream rewrote, moved or renamed the code a fork change
  touched, carry the fork's change onto upstream's new code so it does the same thing there.
- When upstream now does what a fork change did (the same fix, or its own take on the feature),
  upstream wins: take upstream's, drop the fork's copy and its entry in `docs/fork.md`, and
  report it with the upstream commit.
- Otherwise keep both. A fork change interleaved with upstream's lines moves into its fork
  module behind a hook, so it doesn't conflict again; a line or two that both sides edited gets
  both edits combined.
- Lockfiles: take upstream's and regenerate them with the repo's package manager.
- When you can't carry a fork change onto upstream's code without guessing what it should do,
  stop and ask rather than guess.
- Then walk every entry in `docs/fork.md` and confirm it survived: its hook lines exist, its
  setting still appears, and its fork test passes. A clean merge can still drop a hook.
- Report the conflicts, how each was resolved, and any fork change upstream now replaces.

## Quick validation

- Run the repo's fast checks, plus only the tests and browser scripts for the files the change
  or merge touched, and the fork-* tests. The full suite belongs to CI.
- Run builds and servers in a worktree or container, never in the checkout that serves the
  user's live app: building there changes what the user sees.
- Failures on the known-flaky list in `docs/fork.md` get one rerun alone. If one passes alone,
  report it and move on.
- Fix every other failing check, whoever broke it: the merge, the fork, an earlier change or
  upstream. A failure that also happens on plain upstream is fixed in the fork all the same, and
  its commit message says it came from upstream. Each fix is its own focused commit, apart from
  the merge commit, and never deletes, skips or weakens a test.
- Fix a failing browser script by rerunning only that script, not the whole suite.

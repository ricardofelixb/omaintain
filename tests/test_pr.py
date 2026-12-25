"""Tests for engine/pr.py: conventional titles, template discovery, skill fallback, and body rendering."""

# pyright: basic

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.dont_write_bytecode = True
from engine import pr
from support import ROOT  # noqa: F401


BANX_TEMPLATE = """\
## Qué cambia

<!-- Una o dos frases: qué hace y a qué afecta. -->

## Por qué

<!-- El problema y por qué se resolvió así. -->

Closes BAN-

## Qué revisar

<!-- Riesgos, migraciones, dudas y lo que se puede leer rápido. -->

## Cómo se probó

<!-- Comandos corridos y su resultado. Di también lo que no se pudo probar. -->

## Notas

<!-- Migraciones, secretos, orden de despliegue o pendientes deliberados. Si no hay, borra la sección. -->
"""

OVIS_TEMPLATE = """\
## What changed

## Why

## How you tested it

- [ ] `tools/check.sh all`
- [ ] `tools/portability-check.sh`
- [ ] `tools/integration.sh acceptance`

## Screenshots

Before and after, for anything you can see in the game.
"""


class ConventionalTitle(unittest.TestCase):
    def test_preserves_valid_conventional_title_and_lowercases_type(self):
        self.assertEqual(
            pr.conventional_title("FEAT(backend): add retry queue\n\nBody text."),
            "feat(backend): add retry queue",
        )
        self.assertEqual(
            pr.conventional_title("Fix!: drop stale cache"),
            "fix!: drop stale cache",
        )

    def test_prefixes_non_conventional_titles_and_keeps_acronyms(self):
        self.assertEqual(
            pr.conventional_title("Merge duplicate helpers", kind="refactor", scope="engine"),
            "refactor(engine): merge duplicate helpers",
        )
        self.assertEqual(
            pr.conventional_title("CI cache stays warm", kind="fix", scope="ci"),
            "fix(ci): CI cache stays warm",
        )
        self.assertEqual(
            pr.conventional_title("PR title check", kind="refactor", scope=""),
            "refactor: PR title check",
        )

    def test_strips_heading_uses_fallback_and_truncates(self):
        self.assertEqual(pr.conventional_title("# Simplify loop", kind="refactor", scope=""), "refactor: simplify loop")
        self.assertEqual(pr.conventional_title("", kind="refactor", scope="web", fallback="simplify web"), "refactor(web): simplify web")
        self.assertEqual(pr.conventional_title("", kind="refactor", scope=""), "refactor: simplify code")
        self.assertEqual(len(pr.conventional_title("a" * 120, kind="refactor", scope="engine")), pr.TITLE_MAX)

    def test_scope_of_folder(self):
        self.assertEqual(pr.scope_of("."), "")
        self.assertEqual(pr.scope_of(""), "")
        self.assertEqual(pr.scope_of("engine/"), "engine")
        self.assertEqual(pr.scope_of("web/My Components"), "web/my-components")

    def test_body_of_splits_after_first_line(self):
        self.assertEqual(pr.body_of("refactor: trim\n\nLine one\nLine two\n"), "Line one\nLine two")
        self.assertEqual(pr.body_of("refactor: trim"), "")


class ReadPlainAndSkill(unittest.TestCase):
    def test_read_plain_reads_regular_file_respects_limit_and_refuses_symlinks(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "real.md"
            target.write_text("hello world")
            link = Path(tmp) / "link.md"
            os.symlink(target, link)
            self.assertEqual(pr.read_plain(str(target)), "hello world")
            self.assertEqual(pr.read_plain(str(target), limit=5), "hello")
            self.assertEqual(pr.read_plain(str(link)), "")
            self.assertEqual(pr.read_plain(str(Path(tmp) / "missing.md")), "")

    def test_pr_skill_reads_agents_then_claude_and_strips_front_matter(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            self.assertEqual(pr.pr_skill(str(home)), "")
            claude_skill = home / ".claude/skills/pr-descriptions/SKILL.md"
            claude_skill.parent.mkdir(parents=True)
            claude_skill.write_text("---\nname: pr-descriptions\n---\n\n# Claude guide\n")
            self.assertEqual(pr.pr_skill(str(home)), "# Claude guide")
            agents_skill = home / ".agents/skills/pr-descriptions/SKILL.md"
            agents_skill.parent.mkdir(parents=True)
            agents_skill.write_text("---\nname: pr-descriptions\n---\n\n# Agents guide\n")
            self.assertEqual(pr.pr_skill(str(home)), "# Agents guide")


class ReadTemplate(unittest.TestCase):
    def _repo(self, tmp):
        repo = Path(tmp) / "repo"
        repo.mkdir()
        subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
        subprocess.run(["git", "-C", str(repo), "config", "user.name", "t"], check=True)
        subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@t"], check=True)
        return repo

    def _git(self, repo):
        def run(*args):
            done = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=False)
            return done.returncode, done.stdout
        return run

    def _commit(self, repo):
        subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
        subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "init"], check=True)

    def test_finds_template_case_insensitively_in_priority_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = self._repo(tmp)
            (repo / "pull_request_template.md").write_text("## Root\n")
            self._commit(repo)
            self.assertEqual(pr.read_template(self._git(repo)), ("pull_request_template.md", "## Root"))

            (repo / "docs").mkdir()
            (repo / "docs/PULL_REQUEST_TEMPLATE.md").write_text("## Docs\n")
            self._commit(repo)
            self.assertEqual(pr.read_template(self._git(repo)), ("docs/PULL_REQUEST_TEMPLATE.md", "## Docs"))

            (repo / ".github").mkdir()
            (repo / ".github/PULL_REQUEST_TEMPLATE.md").write_text("## GitHub\n")
            self._commit(repo)
            self.assertEqual(pr.read_template(self._git(repo)), (".github/PULL_REQUEST_TEMPLATE.md", "## GitHub"))

    def test_ignores_symlinks_and_directories(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = self._repo(tmp)
            (repo / ".github/pull_request_template.md").mkdir(parents=True)
            (repo / ".github/pull_request_template.md/a.md").write_text("dir")
            (repo / "secret.md").write_text("nope")
            (repo / "docs").mkdir()
            os.symlink("../secret.md", repo / "docs/PULL_REQUEST_TEMPLATE.md")
            self._commit(repo)
            self.assertIsNone(pr.read_template(self._git(repo)))


class TemplatesAndBodies(unittest.TestCase):
    def test_sync_body_default_layout_caps_subjects_and_files(self):
        subjects = [f"feat: change {i}" for i in range(12)]
        files = [f"src/file_{i}.py" for i in range(12)]
        body = pr.sync_body(
            parent="up/app",
            theirs="main",
            base="main",
            news=12,
            subjects=subjects,
            draft=True,
            files=files,
        )
        for heading in ("## What", "## Why", "## What to check", "## Verified", "## Notes"):
            self.assertIn(heading, body)
        self.assertIn("- feat: change 0", body)
        self.assertIn("- ...and 2 more", body)
        self.assertIn("- `src/file_0.py`", body)
        self.assertIn("An agent is resolving these conflicts", body)
        self.assertIn("Not run yet.", body)
        self.assertIn(pr.MERGE_MARKER, body.lower())

    def test_sync_body_fills_spanish_template_and_strips_comments_and_empty_closes(self):
        body = pr.sync_body(
            parent="up/app",
            theirs="main",
            base="main",
            news=2,
            subjects=["fix: a", "feat: b"],
            draft=False,
            local_checks=True,
            template=(".github/PULL_REQUEST_TEMPLATE.md", BANX_TEMPLATE),
        )
        for heading in ("## Qué cambia", "## Por qué", "## Qué revisar", "## Cómo se probó", "## Notas"):
            self.assertIn(heading, body)
        self.assertNotIn("<!--", body)
        self.assertNotIn("Closes BAN-", body)
        self.assertIn("Local checks run on this PR", body)
        self.assertIn(pr.MERGE_MARKER, body.lower())

    def test_sync_body_fills_english_template_keeps_checkboxes_and_omits_screenshots(self):
        body = pr.sync_body(
            parent="up/app",
            theirs="main",
            base="main",
            news=1,
            subjects=["fix: one"],
            draft=False,
            template=(".github/PULL_REQUEST_TEMPLATE.md", OVIS_TEMPLATE),
        )
        self.assertIn("## What changed", body)
        self.assertIn("## Why", body)
        self.assertIn("## How you tested it", body)
        self.assertIn("- [ ] `tools/check.sh all`", body)
        self.assertNotIn("## Screenshots", body)
        self.assertIn("## Notes", body)
        self.assertIn(pr.MERGE_MARKER, body.lower())

    def test_sync_body_falls_back_when_template_has_no_known_headings(self):
        body = pr.sync_body(
            parent="up/app",
            theirs="main",
            base="main",
            news=1,
            template=(".github/PULL_REQUEST_TEMPLATE.md", "## Custom Alpha\n\nFoo\n"),
        )
        self.assertIn("## What", body)
        self.assertIn(pr.MERGE_MARKER, body.lower())

    def test_format_section_variants(self):
        with_tpl = pr.format_section(template=(".github/PULL_REQUEST_TEMPLATE.md", "## What\n"), guide="My guide", title_hint="Use refactor: ...")
        self.assertIn("Use refactor: ...", with_tpl)
        self.assertIn(".github/PULL_REQUEST_TEMPLATE.md", with_tpl)
        self.assertIn("open with what and why", with_tpl)

        with_skill = pr.format_section(guide="Custom skill body")
        self.assertIn("Custom skill body", with_skill)

        with_default = pr.format_section()
        self.assertIn("## What", with_default)
        self.assertIn("## Verified", with_default)

    def test_ensure_merge_commit_note_appends_to_trailing_notes_or_adds_section(self):
        self.assertEqual(pr.ensure_merge_commit_note(f"## Notes\n{pr.MERGE_NOTE}"), f"## Notes\n{pr.MERGE_NOTE}")
        appended = pr.ensure_merge_commit_note("## What\nSync.\n\n## Notas\nAlgo.")
        self.assertIn(f"## Notas\nAlgo.\n- {pr.MERGE_NOTE}", appended)
        added = pr.ensure_merge_commit_note("## What\nSync.")
        self.assertTrue(added.endswith(f"## Notes\n\n{pr.MERGE_NOTE}"))

    def test_long_scope_shortens_or_drops_scope_to_stay_valid_conventional_title(self):
        long_scope = "app/features/organization-settings/components/configuration/notification-preferences"
        title = pr.conventional_title("Merge notification helpers", kind="refactor", scope=long_scope)
        self.assertLessEqual(len(title), pr.TITLE_MAX)
        self.assertRegex(title, pr.CONVENTIONAL)
        self.assertEqual(title, "refactor(notification-preferences): merge notification helpers")

        pre_prefixed = pr.conventional_title(f"refactor({long_scope}): merge helpers")
        self.assertLessEqual(len(pre_prefixed), pr.TITLE_MAX)
        self.assertRegex(pre_prefixed, pr.CONVENTIONAL)
        self.assertEqual(pre_prefixed, "refactor(notification-preferences): merge helpers")

        single_huge = "a" * 80
        dropped = pr.conventional_title("Trim dead code", kind="refactor", scope=single_huge)
        self.assertLessEqual(len(dropped), pr.TITLE_MAX)
        self.assertRegex(dropped, pr.CONVENTIONAL)
        self.assertEqual(dropped, "refactor: trim dead code")

    def test_what_to_check_heading_receives_conflicting_files_not_merge_summary(self):
        template = "## What\n\n## Why\n\n## What to check\n\n## Verified\n\n## Notes\n"
        body = pr.sync_body(
            parent="up/app",
            theirs="main",
            base="main",
            news=2,
            subjects=["fix: one", "feat: two"],
            draft=True,
            files=["engine/sync.py"],
            template=(".github/PULL_REQUEST_TEMPLATE.md", template),
        )
        _, _, after_check = body.partition("## What to check\n\n")
        check_section = after_check.split("\n\n## ", 1)[0]
        self.assertIn("`engine/sync.py`", check_section)
        self.assertNotIn("Merges 2 new commits", check_section)

    def test_sync_body_uses_installed_pr_descriptions_skill_template_when_no_repo_template(self):
        guide = (
            "# Custom guide\n\n"
            "## Template\n\n"
            "```markdown\n"
            "## Summary\n\n"
            "## Why\n\n"
            "## Verified\n"
            "```\n"
        )
        body = pr.sync_body(
            parent="up/app",
            theirs="main",
            base="main",
            news=1,
            subjects=["feat: new thing"],
            guide=guide,
        )
        self.assertIn("## Summary\n\nMerges 1 new commit", body)
        self.assertNotIn("## What\n", body)
        self.assertIn(pr.MERGE_MARKER, body.lower())

    def test_format_upkeep_body_wraps_plain_prose_and_keeps_matching_layout(self):
        structured = "## What\nMerged helpers.\n\n## Verified\nRan tests."
        self.assertEqual(
            pr.format_upkeep_body(structured, folder="engine", summary_line="refactor(engine): merge helpers"),
            structured,
        )
        wrapped = pr.format_upkeep_body(
            "They were copies.",
            folder="engine",
            summary_line="refactor(engine): merge helpers",
        )
        self.assertTrue(wrapped.startswith("## What\n\nThey were copies.\n"))
        self.assertIn("## Why", wrapped)
        self.assertIn("## What to check", wrapped)
        self.assertIn("## Verified", wrapped)

        banx_wrapped = pr.format_upkeep_body(
            "## What\nWrong language.",
            folder="engine",
            summary_line="refactor(engine): merge helpers",
            template=(".github/PULL_REQUEST_TEMPLATE.md", BANX_TEMPLATE),
        )
        self.assertIn("## Qué cambia\n\nWrong language.", banx_wrapped)
        self.assertNotIn("## What", banx_wrapped)
        self.assertIn("## Por qué", banx_wrapped)

    def test_format_upkeep_body_remaps_partial_and_out_of_order_ovis_bodies(self):
        partial = "## What\nTrim helper.\n\n## Why\nDead code.\n\n## Verified\nRan unit tests."
        remapped = pr.format_upkeep_body(
            partial,
            folder="engine",
            summary_line="refactor(engine): trim helper",
            template=(".github/PULL_REQUEST_TEMPLATE.md", OVIS_TEMPLATE),
        )
        self.assertIn("## What changed\n\nTrim helper.", remapped)
        self.assertIn("## Why\n\nDead code.", remapped)
        self.assertIn("## How you tested it", remapped)
        self.assertIn("- [ ] `tools/check.sh all`", remapped)
        self.assertIn("Ran unit tests.", remapped)
        self.assertNotIn("## What\n", remapped)

        out_of_order = "## Why\nDead code.\n\n## What changed\nTrim helper.\n\n## How you tested it\nRan tests."
        reordered = pr.format_upkeep_body(
            out_of_order,
            folder="engine",
            summary_line="refactor(engine): trim helper",
            template=(".github/PULL_REQUEST_TEMPLATE.md", OVIS_TEMPLATE),
        )
        self.assertLess(reordered.index("## What changed"), reordered.index("## Why"))
        self.assertLess(reordered.index("## Why"), reordered.index("## How you tested it"))

        valid = "## What changed\n\nTrim helper.\n\n## Why\n\nDead code.\n\n## How you tested it\n\nRan tests."
        self.assertEqual(
            pr.format_upkeep_body(
                valid,
                folder="engine",
                summary_line="refactor(engine): trim helper",
                template=(".github/PULL_REQUEST_TEMPLATE.md", OVIS_TEMPLATE),
            ),
            valid,
        )

    def test_skill_template_prefers_template_section_over_earlier_fenced_example(self):
        guide = (
            "# Guide\n\n"
            "## Example\n\n"
            "```markdown\n"
            "## Wrong Example\n\n"
            "## What\n"
            "Example only.\n"
            "```\n\n"
            "## Template\n\n"
            "```markdown\n"
            "## Summary\n\n"
            "## Why\n\n"
            "## Verified\n"
            "```\n"
        )
        extracted = pr.skill_template(guide)
        self.assertIsNotNone(extracted)
        self.assertIn("## Summary", extracted)
        self.assertNotIn("## Wrong Example", extracted)

    def test_reordering_ovis_preserves_preamble_screenshots_and_agent_notes(self):
        body = (
            "Closes #123\n\n"
            "## Why\nDead code.\n\n"
            "## What changed\nTrim helper.\n\n"
            "## How you tested it\n- [x] `tools/check.sh all`\n\n"
            "## Screenshots\n![before](a.png)\n\n"
            "## Notes\nRollout note.\n"
        )
        remapped = pr.format_upkeep_body(
            body,
            folder="engine",
            summary_line="refactor(engine): trim helper",
            template=(".github/PULL_REQUEST_TEMPLATE.md", OVIS_TEMPLATE),
        )
        self.assertLess(remapped.index("## What changed"), remapped.index("## Why"))
        self.assertLess(remapped.index("## Why"), remapped.index("## How you tested it"))
        self.assertLess(remapped.index("## How you tested it"), remapped.index("## Screenshots"))
        self.assertIn("## Screenshots\n\n![before](a.png)", remapped)
        self.assertIn("Closes #123", remapped)
        self.assertIn("Rollout note.", remapped)
        self.assertEqual(remapped.count("- [x] `tools/check.sh all`"), 1)
        self.assertNotIn("- [ ] `tools/check.sh all`", remapped)

    def test_missing_what_changed_uses_only_single_line_title_without_duplicating_sections(self):
        partial = "## Why\nDead code.\n\n## How you tested it\nRan tests."
        remapped = pr.format_upkeep_body(
            partial,
            folder="engine",
            summary_line="refactor(engine): trim helper\n\n## Why\nDead code.",
            template=(".github/PULL_REQUEST_TEMPLATE.md", OVIS_TEMPLATE),
        )
        _, _, after_what = remapped.partition("## What changed\n\n")
        what_section = after_what.split("\n\n## ", 1)[0]
        self.assertEqual(what_section, "refactor(engine): trim helper")
        self.assertEqual(remapped.count("Dead code."), 1)

    def test_skill_template_handles_tilde_and_nested_four_backtick_fences(self):
        tilde_guide = (
            "## Template\n\n"
            "~~~markdown\n"
            "## Summary\n\n"
            "## Verified\n"
            "~~~\n"
        )
        self.assertIn("## Summary", pr.skill_template(tilde_guide) or "")

        nested_guide = (
            "## Template\n\n"
            "````markdown\n"
            "## Summary\n\n"
            "```sh\n"
            "pytest\n"
            "```\n\n"
            "## Verified\n"
            "````\n"
        )
        extracted = pr.skill_template(nested_guide) or ""
        self.assertIn("## Summary", extracted)
        self.assertIn("## Verified", extracted)
        self.assertIn("pytest", extracted)

    def test_remapping_ovis_preserves_what_to_check_guidance_in_notes(self):
        body = (
            "## Why\nDead code.\n\n"
            "## What changed\nTrim helper.\n\n"
            "## What to check\nReview rollback on a shared checkout.\n\n"
            "## How you tested it\nRan unit tests.\n"
        )
        remapped = pr.format_upkeep_body(
            body,
            folder="engine",
            summary_line="refactor(engine): trim helper",
            template=(".github/PULL_REQUEST_TEMPLATE.md", OVIS_TEMPLATE),
        )
        self.assertLess(remapped.index("## What changed"), remapped.index("## Why"))
        self.assertLess(remapped.index("## Why"), remapped.index("## How you tested it"))
        self.assertIn("## Notes", remapped)
        self.assertIn("Review rollback on a shared checkout.", remapped)

    def test_inline_triple_backtick_code_span_is_not_treated_as_code_fence(self):
        description = (
            "## What changed\n\n"
            "``` `foo` ``` is normalized.\n\n"
            "## Why\n\n"
            "Avoid parsing inline code spans as fences.\n\n"
            "## How you tested it\n\n"
            "Ran unit tests."
        )
        formatted = pr.format_upkeep_body(
            description,
            folder="engine",
            summary_line="fix(pr): handle inline code spans",
            template=(".github/PULL_REQUEST_TEMPLATE.md", OVIS_TEMPLATE),
        )
        self.assertEqual(formatted, description)
        self.assertEqual(formatted.count("## Why"), 1)
        self.assertEqual(formatted.count("## How you tested it"), 1)

        guide = (
            "# Guide\n\n"
            "Inline span:\n"
            "``` `foo` ```\n\n"
            "## Template\n\n"
            "```markdown\n"
            "## Summary\n\n"
            "## Why\n\n"
            "## Verified\n"
            "```\n"
        )
        extracted = pr.skill_template(guide) or ""
        self.assertIn("## Summary", extracted)
        self.assertIn("## Verified", extracted)

    def test_custom_language_template_without_built_in_slots_is_preserved(self):
        german_template = "## Zusammenfassung\n\n## Hintergrund\n\n## Prüfungen\n"
        body = (
            "## Zusammenfassung\n\nEntfernt doppelten Hilfscode.\n\n"
            "## Hintergrund\n\nZwei Kopien derselben Funktion.\n\n"
            "## Prüfungen\n\n`pytest` bestanden."
        )
        self.assertEqual(
            pr.format_upkeep_body(
                body,
                folder="engine",
                summary_line="refactor(engine): trim helper",
                template=(".github/PULL_REQUEST_TEMPLATE.md", german_template),
            ),
            body,
        )

        out_of_order = (
            "## Prüfungen\n\n`pytest` bestanden.\n\n"
            "## Zusammenfassung\n\nEntfernt doppelten Hilfscode.\n\n"
            "## Hintergrund\n\nZwei Kopien derselben Funktion.\n"
        )
        reordered = pr.format_upkeep_body(
            out_of_order,
            folder="engine",
            summary_line="refactor(engine): trim helper",
            template=(".github/PULL_REQUEST_TEMPLATE.md", german_template),
        )
        self.assertLess(reordered.index("## Zusammenfassung"), reordered.index("## Hintergrund"))
        self.assertLess(reordered.index("## Hintergrund"), reordered.index("## Prüfungen"))
        self.assertIn("`pytest` bestanden.", reordered)
        self.assertNotIn("## What", reordered)
        self.assertNotIn("## Notes", reordered)

    def test_localized_skill_prefers_matching_vorlage_block_over_earlier_slot_example(self):
        guide = (
            "# Leitfaden\n\n"
            "## Beispiel\n\n"
            "```markdown\n"
            "## Tests\n"
            "pytest\n"
            "```\n\n"
            "## Vorlage\n\n"
            "```markdown\n"
            "## Zusammenfassung\n\n"
            "## Hintergrund\n\n"
            "## Prüfungen\n"
            "```\n"
        )
        body = (
            "## Zusammenfassung\n\nEntfernt doppelten Hilfscode.\n\n"
            "## Hintergrund\n\nZwei Kopien derselben Funktion.\n\n"
            "## Prüfungen\n\n`pytest` bestanden."
        )
        self.assertEqual(
            pr.format_upkeep_body(
                body,
                folder="engine",
                summary_line="refactor(engine): trim helper",
                guide=guide,
            ),
            body,
        )

        out_of_order = (
            "## Prüfungen\n\n`pytest` bestanden.\n\n"
            "## Zusammenfassung\n\nEntfernt doppelten Hilfscode.\n\n"
            "## Hintergrund\n\nZwei Kopien derselben Funktion.\n"
        )
        reordered = pr.format_upkeep_body(
            out_of_order,
            folder="engine",
            summary_line="refactor(engine): trim helper",
            guide=guide,
        )
        self.assertLess(reordered.index("## Zusammenfassung"), reordered.index("## Hintergrund"))
        self.assertLess(reordered.index("## Hintergrund"), reordered.index("## Prüfungen"))
        self.assertIn("`pytest` bestanden.", reordered)
        self.assertNotIn("## Tests", reordered)
        self.assertNotIn("## Notes", reordered)


if __name__ == "__main__":
    unittest.main()

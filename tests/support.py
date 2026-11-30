"""Helpers the test files share."""

# pyright: basic

import importlib.machinery
import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def load_entry():
    """The entry script, which has no .py name to import it by."""
    path = str(ROOT / "omarchy-fork-maintenance")
    loader = importlib.machinery.SourceFileLoader("omarchy_fork_maintenance", path)
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


def listed(slug, parent, default="main", archived=False):
    """One fork as `gh repo list --json` prints it."""
    owner, _, name = parent.partition("/")
    return {
        "nameWithOwner": slug,
        "parent": {"name": name, "owner": {"login": owner}},
        "defaultBranchRef": {"name": default},
        "isArchived": archived,
    }

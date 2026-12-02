"""Helpers the test files share."""

# pyright: basic

import atexit
import importlib.machinery
import importlib.util
import os
import re
import shlex
import shutil
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# No test starts a unit on the machine it runs on: `systemd-run` on the PATH is this stand-in, which runs the command
# here the way the engine's options say, and nothing tells the engine that a unit runs the tests.
SYSTEMD_RUN = r"""#!/bin/sh
expand=yes out= append=
while [ $# -gt 0 ]; do
  case "$1" in
    --expand-environment=no) expand=no ;;
    --working-directory=*) cd "${1#*=}" || exit 1 ;;
    --property=StandardOutput=truncate:*) out=${1#*truncate:} ;;
    --property=StandardOutput=append:*) out=${1#*append:} append=yes ;;
    -*) ;;
    *) break ;;
  esac
  shift
done
[ "$expand" = no ] || { echo 'systemd-run expands the ${...} of the command itself' >&2; exit 64; }
[ -z "$out" ] || { [ -z "$append" ] && exec >"$out" 2>&1 || exec >>"$out" 2>&1; }
exec "$@"
"""
STAND_INS = Path(tempfile.mkdtemp(prefix="omaintain-tests-"))
atexit.register(shutil.rmtree, STAND_INS, ignore_errors=True)
(STAND_INS / "systemd-run").write_text(SYSTEMD_RUN)
(STAND_INS / "systemd-run").chmod(0o755)
(STAND_INS / "systemctl").write_text("#!/bin/sh\nexit 1\n")  # no user session, as on CI: a check never gets a real unit
(STAND_INS / "systemctl").chmod(0o755)
os.environ["PATH"] = f"{STAND_INS}{os.pathsep}{os.environ.get('PATH', os.defpath)}"
os.environ.pop("INVOCATION_ID", None)


def load_entry():
    """The entry script, which has no .py name to import it by."""
    path = str(ROOT / "omaintain")
    loader = importlib.machinery.SourceFileLoader("omaintain", path)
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


def unlogged(command: str) -> str:
    """The command a run's text holds, without the layer that turns its output into the log's text."""
    layer = re.compile(r"\S+ -I \S+/runlog\.py \S+ \S+ -- /bin/sh -c ((?:'[^']*'|\"[^\"]*\"|[^\s'\"])+)")
    return layer.sub(lambda found: shlex.split(found[1])[0], command)

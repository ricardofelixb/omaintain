"""After a merge, the fork's copies on the user's other machines reach its head too: a machine whose runner is another
one pulls the runner's job and runs it itself; a machine in the list is pushed to by the runner over ssh, with
`engine/copies.py` on stdin and nothing left behind.

ssh is a fake on PATH that runs the remote command here, under a home folder of the target's own, so that the real
transport, quoting and stream are what is tested, without a network."""

# pyright: basic

import json
import os
import shlex
import socket
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.dont_write_bytecode = True
from engine import config, runner, sync, tailnet
from support import ROOT
from test_copies import PARENT_URL, URL, CopiesCase

TAILSCALE = json.loads((ROOT / "tests/fixtures/tailscale-status.json").read_text())
# ssh as the user's own: options until --, then the target and the command its login shell runs. $SSH_DOWN names the
# machines that are off; a machine's own bin folder, when it has one, is all of its PATH.
SSH = r"""#!/bin/sh
while [ "$1" != -- ]; do printf '%s ' "$1" >> "$SSH_OPTIONS"; shift; done
echo >> "$SSH_OPTIONS"
shift; target=$1; shift
printf '%s\n' "$target" >> "$SSH_CALLS"
case " $SSH_DOWN " in *" $target "*) echo "ssh: connect to host $target port 22: Connection refused" >&2; exit 255;; esac
home="$FAR/$target"
[ -d "$home" ] || { echo "ssh: Could not resolve hostname $target" >&2; exit 255; }
path=$PATH; [ -d "$home/bin" ] && path="$home/bin"
exec env -i HOME="$home" PATH="$path" SHELL=/bin/sh LANG=C.UTF-8 /bin/sh -c "$*"
"""
OLD_PYTHON = "#!/bin/sh\necho 3.8\n"


class MachinesCase(CopiesCase):
    def setUp(self):
        super().setUp()
        self.far = self.base / "far"
        self.far.mkdir()
        tools = self.base / "tools"
        (tools / "ssh").write_text(SSH)
        (tools / "ssh").chmod(0o755)
        self.ssh_calls, self.ssh_options = self.base / "ssh-calls", self.base / "ssh-options"
        env = {"FAR": str(self.far), "SSH_CALLS": str(self.ssh_calls), "SSH_OPTIONS": str(self.ssh_options), "SSH_DOWN": ""}
        patch = mock.patch.dict(os.environ, env)
        patch.start()
        self.addCleanup(patch.stop)

    def far_clone(self, target, where="Projects/app"):
        """A clean clone of the fork on another machine, at the fork's head as it is now."""
        (self.far / target).mkdir(exist_ok=True)
        return self.clone(f"far/{target}/{where}")

    def listed(self, *targets):
        data = config.load()
        data["updates"] = {**data.get("updates", {}), "machines": [{"target": target} for target in targets]}
        config.save(data)

    def held(self):
        path = self.base / "state/omaintain/copies.json"
        return json.loads(path.read_text()) if path.exists() else {}

    def ssh_targets(self):
        return self.ssh_calls.read_text().split() if self.ssh_calls.exists() else []

    def tools_without(self, target, missing, python=None):
        """The machine's PATH: the usual tools but `missing`, with a python3 of its own when given."""
        bin_ = self.far / target / "bin"
        bin_.mkdir(parents=True, exist_ok=True)
        for tool in ("sh", "python3", "git", "env", "cat", "printf"):
            found = next((Path(p) / tool for p in os.environ["PATH"].split(os.pathsep)[1:] if (Path(p) / tool).exists()), None)
            if tool != missing and found:
                (bin_ / tool).symlink_to(found)
        if python:
            (bin_ / "python3").unlink(missing_ok=True)
            (bin_ / "python3").write_text(python)
            (bin_ / "python3").chmod(0o755)


class Job(MachinesCase):
    def test_the_run_records_each_forks_head_even_with_no_copy_here(self):
        head = self.moved()
        self.assertEqual(self.update(), [])
        self.assertEqual(self.held()["heads"], {"me/app": {"branch": "main", "head": head, "parent": "up/app"}})

    def test_updates_show_prints_the_job_from_the_config_and_the_heads_without_github(self):
        head = self.moved()
        self.update()
        self.main("set", "me/app", "update-command", "make install")
        self.listed("vps")
        self.head_reads.clear()
        self.assertEqual(self.main("updates", "show", "--json"), 0, self.err.getvalue())
        job = json.loads(self.out.getvalue())
        self.assertEqual(job["enabled"], True)
        self.assertEqual(job["folders"], sync.folders())
        self.assertEqual(job["tasks"], [{"kind": "fork", "slug": "me/app", "branch": "main", "head": head,
                                         "parent": "up/app", "command": "make install"}])
        self.assertEqual(job["machines"], [{"target": "vps"}])
        self.assertEqual(self.head_reads, [])

    def test_a_fork_switched_off_is_not_in_the_job(self):
        self.update()
        config.set_enabled("me/app", False)
        self.main("updates", "show", "--json")
        self.assertEqual(json.loads(self.out.getvalue())["tasks"], [])


class Due(unittest.TestCase):
    HEADS = {"me/app": {"branch": "main", "head": "b" * 40}}

    def record(self, head="b" * 40, reached=True, error="", copies=()):
        forks = {"me/app": {"head": head, "copies": [
            {"path": "~/app", "kind": "clone", "state": state, "reason": "", "command": None} for state in copies]}}
        return {"at": "t", "reached": reached, "error": error, "forks": forks}

    def test_which_machines_a_run_pushes_to(self):
        records = {
            "current": self.record(),
            "moved": self.record(head="a" * 40),
            "off": self.record(reached=False),
            "failed": self.record(error="python3 failed"),
            "left": self.record(copies=["updated", "left-alone"]),
            "fetch": self.record(copies=["updated", "failed"]),
        }
        listed = ["current", "moved", "off", "failed", "left", "fetch", "new"]
        self.assertEqual(sync.due(listed, self.HEADS, records), ["moved", "off", "failed", "fetch", "new"])

    def test_a_malformed_record_is_pushed_to_again(self):
        records = {"bad": {"at": "t", "reached": True, "error": "", "forks": {"me/app": "bad"}},
                   "copy": self.record(copies=["updated"]), "command": self.record(copies=["current"])}
        records["copy"]["forks"]["me/app"]["copies"][0] = "bad"
        del records["command"]["forks"]["me/app"]["copies"][0]["command"]
        listed = ["bad", "copy", "command"]
        self.assertEqual(sync.due(listed, self.HEADS, records), listed)

    def test_no_head_known_pushes_nothing(self):
        self.assertEqual(sync.due(["new"], {}, {}), [])


class Push(MachinesCase):
    def test_an_already_current_machine_gets_the_parent_in_the_next_streamed_job(self):
        clone = self.parent_copy("far/vps/Projects/app")
        self.listed("vps")
        head = self.moved()

        def old_record(data):
            data["machines"]["vps"] = {"reached": True, "error": "", "forks": {"me/app": {"head": head, "copies": []}}}

        sync.change_copies(old_record)
        self.assertEqual(self.origin_url(clone), PARENT_URL)
        self.assertEqual(self.update(), [])
        self.assertEqual((self.origin_url(clone), self.head(clone)), (URL, head))
        record = self.held()["machines"]["vps"]["forks"]["me/app"]
        self.assertEqual(record["copies"][0]["switchedFrom"], "up/app")
        self.assertEqual(self.update(), [])
        self.assertEqual(self.ssh_targets(), ["vps"])

    def test_a_server_without_omarchy_is_updated_over_ssh_and_keeps_nothing_of_the_plugin(self):
        clone = self.far_clone("vps")
        self.main("set", "me/app", "update-command", "echo built here")
        self.listed("vps")
        head = self.moved()
        self.assertEqual(self.update(), [])
        self.assertEqual(self.head(clone), head)
        self.assertEqual(os.listdir(self.far / "vps"), ["Projects"])
        record = self.held()["machines"]["vps"]
        self.assertEqual((record["reached"], record["error"]), (True, ""))
        self.assertEqual(record["forks"]["me/app"]["head"], head)
        self.assertEqual([c["state"] for c in record["forks"]["me/app"]["copies"]], ["updated"])
        self.assertIn("vps: 1 copy updated", self.said)
        log = self.log()
        self.assertIn("vps", log)
        self.assertIn("built here", log)
        self.assertIn("-o BatchMode=yes -o ConnectTimeout=5", self.ssh_options.read_text())

    def test_a_machine_at_the_head_is_not_reached_again(self):
        self.far_clone("vps")
        self.listed("vps")
        self.moved()
        self.update()
        self.assertEqual(self.ssh_targets(), ["vps"])
        self.update()
        self.assertEqual(self.ssh_targets(), ["vps"])
        self.moved()
        self.update()
        self.assertEqual(self.ssh_targets(), ["vps", "vps"])

    def test_unreachable_is_recorded_and_retried_at_the_next_run(self):
        clone = self.far_clone("vps")
        self.listed("vps")
        head = self.moved()
        os.environ["SSH_DOWN"] = "vps"
        warnings = self.update()
        self.assertEqual(warnings, ["vps unreachable, retried next run"])
        record = self.held()["machines"]["vps"]
        self.assertEqual(record["reached"], False)
        self.assertTrue(record["unreachableSince"])
        self.assertNotEqual(self.head(clone), head)
        os.environ["SSH_DOWN"] = ""
        self.assertEqual(self.update(), [])
        self.assertEqual(self.head(clone), head)
        self.assertEqual(self.held()["machines"]["vps"]["reached"], True)

    def test_a_failed_push_is_recorded_and_retried(self):
        clone = self.far_clone("vps")
        self.listed("vps")
        self.tools_without("vps", "python3", python="#!/bin/sh\necho broken >&2\nexit 3\n")
        head = self.moved()
        warnings = self.update()
        self.assertEqual(len(warnings), 1)
        self.assertTrue(warnings[0].startswith("vps: "), warnings)
        self.assertEqual(self.held()["machines"]["vps"]["error"], warnings[0][len("vps: "):])
        for tool in (self.far / "vps/bin").iterdir():
            tool.unlink()
        (self.far / "vps/bin").rmdir()
        self.assertEqual(self.update(), [])
        self.assertEqual(self.head(clone), head)

    def test_a_copy_that_failed_there_is_retried_at_the_next_run(self):
        clone = self.far_clone("vps")
        self.listed("vps")
        self.break_fetch(clone)
        head = self.moved()
        self.update()
        record = self.held()["machines"]["vps"]
        self.assertEqual(record["error"], "")
        self.assertEqual([c["state"] for c in record["forks"]["me/app"]["copies"]], ["failed"])
        self.git("config", "--remove-section", f"url.{self.base / 'gone.git'}", cwd=clone)
        self.git("config", f"url.{self.origin}.insteadOf", URL, cwd=clone)
        self.update()
        self.assertEqual(self.head(clone), head)
        self.assertEqual(self.ssh_targets(), ["vps", "vps"])

    def test_a_malformed_answer_is_a_failed_push_and_the_next_machine_is_still_pushed_to(self):
        self.malformed_answer({"forks": {"me/app": "bad"}})

    def test_an_answer_with_a_copy_missing_a_field_is_a_failed_push(self):
        copy = {"path": "/tmp/app", "kind": "clone", "state": "current", "reason": ""}
        self.malformed_answer({"forks": {"me/app": {"head": "b" * 40, "at": "t", "copies": [copy]}}})

    def malformed_answer(self, answer):
        """vps answers `answer` once: a failed push, mac after it still updated, vps updated once it answers well."""
        clone = self.far_clone("vps")
        other = self.far_clone("mac")
        self.listed("vps", "mac")
        self.tools_without("vps", "python3", python=f"#!/bin/sh\necho {shlex.quote(json.dumps(answer))}\n")
        head = self.moved()
        self.assertEqual(self.update(), ["vps: its answer can't be read"])
        record = self.held()["machines"]["vps"]
        self.assertEqual((record["error"], record["forks"]), ("its answer can't be read", {}))
        self.assertEqual(self.head(other), head)
        for tool in (self.far / "vps/bin").iterdir():
            tool.unlink()
        (self.far / "vps/bin").rmdir()
        self.assertEqual(self.update(), [])
        self.assertEqual(self.head(clone), head)

    def test_updates_off_pushes_nothing(self):
        clone = self.far_clone("vps")
        self.listed("vps")
        before = self.head(clone)
        self.main("updates", "off")
        self.moved()
        self.update()
        self.assertEqual((self.head(clone), self.ssh_targets()), (before, []))


class Add(MachinesCase):
    def setUp(self):
        super().setUp()
        self.moved()
        self.update()

    def machines(self):
        return config.updates()["machines"]

    def test_a_machine_is_checked_added_and_updated_at_once(self):
        clone = self.far_clone("vps", "Work/app")
        self.git("reset", "-q", "--hard", "HEAD~1", cwd=clone)
        self.assertEqual(self.main("updates", "add", "vps"), 0, self.err.getvalue())
        self.assertEqual(self.machines(), [{"target": "vps"}])
        self.assertEqual(self.head(clone), self.tip("main"))
        self.assertIn("vps: 1 copy updated", self.out.getvalue())
        self.assertEqual(self.main("updates", "add", "vps"), 0)  # again: still once
        self.assertEqual(self.machines(), [{"target": "vps"}])

    def test_missing_git_or_python_is_one_line_and_adds_nothing(self):
        for name, missing, python, said in (
            ("nogit", "git", None, "git is missing"),
            ("nopython", "python3", None, "python3 is missing"),
            ("old", "", OLD_PYTHON, "python3 is 3.8, 3.9 or later is needed"),
        ):
            (self.far / name).mkdir()
            self.tools_without(name, missing, python)
            self.assertEqual(self.main("updates", "add", name), 1, name)
            self.assertEqual(self.err.getvalue().strip().splitlines(), [f"{name}: {said}"])
            self.assertEqual(self.machines(), [])

    def test_unreachable_adds_nothing(self):
        os.environ["SSH_DOWN"] = "vps"
        (self.far / "vps").mkdir()
        self.assertEqual(self.main("updates", "add", "vps"), 1)
        self.assertIn("unreachable", self.err.getvalue())
        self.assertEqual(self.machines(), [])

    def test_local_this_machine_the_runner_and_an_invalid_target_are_refused(self):
        here = socket.gethostname().split(".")[0]
        for target in ("local", here, f"me@{here}", "-oProxyCommand=x", "a b", "a;b"):
            self.assertEqual(self.main("updates", "add", "--", target), 2, target)
            self.assertEqual(len(self.err.getvalue().strip().splitlines()), 1)
        runner.save("box")
        self.assertEqual(self.main("updates", "add", "box"), 2)
        self.assertIn("runs the maintenance", self.err.getvalue())
        self.assertEqual(self.ssh_targets(), [])
        self.assertEqual(self.machines(), [])

    def test_remove_takes_the_machine_and_its_record(self):
        self.far_clone("vps")
        self.main("updates", "add", "vps")
        self.assertIn("vps", self.held()["machines"])
        self.assertEqual(self.main("updates", "remove", "vps"), 0, self.err.getvalue())
        self.assertEqual(self.machines(), [])
        self.assertNotIn("vps", self.held()["machines"])

    def test_status_shows_the_machines_with_their_records(self):
        self.far_clone("vps")
        self.main("updates", "add", "vps")
        self.main("status", "--json")
        machines = json.loads(self.out.getvalue())["updates"]["machines"]
        self.assertEqual([m["target"] for m in machines], ["vps"])
        self.assertEqual(machines[0]["record"]["reached"], True)


class Pull(MachinesCase):
    def job(self, head, enabled=True):
        return {"version": 1, "enabled": enabled, "folders": ["~/Work"], "machines": [],
                "tasks": [{"kind": "fork", "slug": "me/app", "branch": "main", "head": head, "command": "echo pulled"}]}

    def test_a_laptop_whose_runner_is_another_machine_pulls_the_runners_job(self):
        clone = self.clone("Work/app")
        head = self.moved()
        runner.save("box")
        asked = []

        def call(target, args, *rest, **kwargs):
            asked.append((target, args))
            return 0, json.dumps(self.job(head))

        with mock.patch.object(runner, "call", call):
            self.assertEqual(self.main("updates", "pull"), 0, self.err.getvalue())
        self.assertEqual(asked, [("box", ["updates", "show", "--json"])])
        self.assertEqual(self.head(clone), head)
        self.assertEqual(self.held()["forks"]["me/app"]["copies"][0]["state"], "updated")
        self.assertIn("pulled", self.log())
        self.assertEqual(self.head_reads, [])

    def test_a_pulled_job_can_follow_a_parent_origin(self):
        clone = self.parent_copy("Work/app")
        head = self.moved()
        work = self.job(head)
        work["tasks"][0]["parent"] = "up/app"
        runner.save("box")
        with mock.patch.object(runner, "call", return_value=(0, json.dumps(work))):
            self.assertEqual(self.main("updates", "pull"), 0, self.err.getvalue())
        self.assertEqual((self.origin_url(clone), self.head(clone)), (URL, head))
        self.assertEqual(self.record(clone)["switchedFrom"], "up/app")

    def test_updates_off_on_the_runner_pulls_nothing(self):
        clone = self.clone("Work/app")
        before = self.head(clone)
        head = self.moved()
        runner.save("box")
        with mock.patch.object(runner, "call", lambda *a, **k: (0, json.dumps(self.job(head, enabled=False)))):
            self.assertEqual(self.main("updates", "pull"), 0)
        self.assertEqual(self.head(clone), before)

    def test_an_unreachable_runner_changes_nothing_here(self):
        clone = self.clone("Work/app")
        before = self.head(clone)
        self.moved()
        runner.save("box")

        def call(*args, **kwargs):
            raise runner.Unreachable("the runner box is unreachable")

        with mock.patch.object(runner, "call", call):
            self.assertEqual(self.main("updates", "pull"), 2)
        self.assertEqual((self.head(clone), self.held()), (before, {}))

    def test_on_the_runner_pull_does_nothing(self):
        clone = self.clone("Work/app")
        before = self.head(clone)
        self.moved()
        with mock.patch.object(runner, "call", lambda *a, **k: self.fail("the runner asked itself")):
            self.assertEqual(self.main("updates", "pull"), 0)
        self.assertEqual((self.head(clone), self.held()), (before, {}))


class AnyOs(unittest.TestCase):
    def test_any_os_adds_macos_peers_each_with_its_os(self):
        found = tailnet.machines(TAILSCALE, {}, any_os=True)
        self.assertEqual(found[0], {"name": "laptop", "target": "local", "online": True, "self": True, "os": "linux"})
        self.assertEqual(
            [(m["name"], m["os"]) for m in found[1:]],
            [("build-server", "linux"), ("desktop", "linux"), ("guests-mac", "macos"), ("mac", "macos"),
             ("old-laptop", "macos"), ("workstation", "linux")],
        )

    def test_without_the_flag_the_answer_is_unchanged(self):
        self.assertTrue(all("os" not in m for m in tailnet.machines(TAILSCALE, {})))
        self.assertEqual([m["name"] for m in tailnet.machines(TAILSCALE, {})][1:], ["build-server", "desktop", "workstation"])


if __name__ == "__main__":
    unittest.main()

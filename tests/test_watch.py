"""The watcher of a PR the engine waits on: `gh event listen` stubbed by a script on the PATH, the user's units by a
stand-in `systemctl`. A read at attach and one per event, one watcher per PR, and a listener that can't listen falls
back to the hourly run without being started again."""

# pyright: basic

import contextlib
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.dont_write_bytecode = True
from engine import agents, config, sync, upkeep, watch
from support import ROOT  # noqa: F401  (the stand-ins on the PATH)

SLUG = "me/app"
ATTACH = ("err Listening for events.", "err Changes made before this point are not reported; read the current state now.")
FAKE_GH = r"""#!/bin/sh
# gh event listen as $WATCH_SCRIPT says, one step a line: "err TEXT", "out TEXT", "sleep N", "hang N", "exit N"
[ "$1" = api ] && { echo "$@" >> "$WATCH_ARGS"; exit 0; }
[ "$1 $2" = "event listen" ] || exit 2
[ "$3" = "--help" ] && exit "${WATCH_HELP:-0}"
echo "$@" >> "$WATCH_ARGS"
while IFS= read -r line; do
  case "$line" in
    err\ *) echo "${line#err }" >&2 ;;
    out\ *) echo "${line#out }" ;;
    sleep\ *) sleep "${line#sleep }" ;;
    hang\ *) exec sleep "${line#hang }" ;;
    exit\ *) exit "${line#exit }" ;;
  esac
done < "$WATCH_SCRIPT"
"""


class Watch(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        bin_ = self.base / "bin"
        bin_.mkdir()
        (bin_ / "gh").write_text(FAKE_GH)
        (bin_ / "gh").chmod(0o755)
        env = {
            "PATH": f"{bin_}{os.pathsep}{os.environ['PATH']}", "XDG_CONFIG_HOME": str(self.base / "config"),
            "XDG_STATE_HOME": str(self.base / "state"), "WATCH_SCRIPT": str(self.base / "script"), "WATCH_ARGS": str(self.base / "args"),
        }  # fmt: skip
        patch = mock.patch.dict(os.environ, env)
        patch.start()
        self.addCleanup(patch.stop)
        for name in ("GH_HOST", watch.OWN, "WATCH_HELP"):
            os.environ.pop(name, None)
        watch.leaving, watch.own = False, ""
        self.addCleanup(setattr, watch, "leaving", False)
        self.addCleanup(setattr, watch, "own", "")
        self.live, self.calls, self.started, self.said, self.wakes = [], [], [], [], 0
        for target, name, stand_in in (
            (watch, "systemctl", self.systemctl),
            (agents, "user_session", lambda: True),
            (agents, "start", lambda cmd, where, log, env, **kw: self.started.append((cmd, kw["unit"], env.get(watch.OWN)))),
        ):
            patcher = mock.patch.object(target, name, stand_in)
            patcher.start()
            self.addCleanup(patcher.stop)

    def systemctl(self, *args):
        self.calls.append(args)
        if args[0] == "list-units":
            return 0, "".join(f"{unit} loaded active running {unit}\n" for unit in self.live)
        if args[0] == "stop":
            self.live.remove(args[1])
        return 0, ""

    def script(self, *steps):
        (self.base / "script").write_text("".join(f"{step}\n" for step in steps))

    def wake(self):
        self.wakes += 1

    def listen(self, number=12, wake=None):
        return watch.listen("upkeep", SLUG, number, wake or self.wake, self.said.append)

    def test_attach_reads_the_pr_and_each_event_wakes_the_step(self):
        self.script(*ATTACH, "sleep 0.5", 'out {"event":"com.github.pull_request.check_suite.status.changed.v1"}', "sleep 0.5", "exit 8")
        self.assertEqual(self.listen(), "timeout")
        self.assertEqual(self.wakes, 2)  # once attached, once for the event
        args = (self.base / "args").read_text()
        self.assertIn(f"--resource https://github.com/{SLUG}/pull/12", args)
        self.assertIn("--follow", args)
        for event in watch.EVENTS:
            self.assertIn(event, args)
        self.assertFalse(os.path.exists(watch.marked(watch.name("upkeep", SLUG, 12))))  # the next hourly run starts it again
        watch.keep("upkeep", SLUG, 12, self.said.append)
        self.assertEqual(len(self.started), 1)

    def test_each_attach_reads_the_pr_once(self):
        self.script(*ATTACH, "sleep 0.5", *ATTACH, "sleep 0.5", "exit 8")  # gh reconnected: what came meanwhile isn't replayed
        self.assertEqual(self.listen(), "timeout")
        self.assertEqual(self.wakes, 2)

    def test_a_listener_that_cant_listen_is_never_started_again_for_that_pr(self):
        self.script("err Event subscriptions are in preview and not enabled for this account: HTTP 403", "exit 1")
        self.assertEqual(self.listen(), "failed")
        self.assertEqual(self.wakes, 0)
        self.assertIn("not enabled for this account", self.said[-1])
        watch.keep("upkeep", SLUG, 12, self.said.append)
        self.assertEqual(self.started, [])
        watch.keep("upkeep", SLUG, 13, self.said.append)  # the next PR tries once more
        self.assertEqual([unit for _, unit, _ in self.started], [watch.name("upkeep", SLUG, 13)])

    def test_a_full_subscription_quota_is_tried_again_by_the_next_run(self):
        self.script("err failed to create event subscription: HTTP 422: Subscription limit exceeded", "exit 1")
        self.assertEqual(self.listen(), "full")
        self.assertEqual(len(self.said), 1)
        self.assertIn("the next hourly run listens again", self.said[0])
        watch.keep("upkeep", SLUG, 12, self.said.append)  # older subscriptions expire: no mark keeps it from trying
        self.assertEqual(len(self.started), 1)

    def test_a_listener_that_ends_after_attach_is_started_again_by_the_next_run(self):
        self.script(*ATTACH, "err subscription expired", "exit 1")
        self.assertEqual(self.listen(), "ended")
        watch.keep("upkeep", SLUG, 12, self.said.append)
        self.assertEqual(len(self.started), 1)

    def test_a_gh_without_events_or_another_host_falls_back_to_the_hourly_run(self):
        os.environ["WATCH_HELP"] = "1"
        watch.keep("upkeep", SLUG, 12, self.said.append)
        watch.keep("upkeep", SLUG, 12, self.said.append)
        self.assertEqual((self.started, len(self.said)), ([], 1))  # said once, never retried
        del os.environ["WATCH_HELP"]
        os.environ["GH_HOST"] = "ghe.example.com"
        watch.keep("fork", SLUG, 7, self.said.append)
        self.assertEqual(self.started, [])
        self.assertIn("ghe.example.com", self.said[-1])

    def test_one_watcher_per_pr_and_none_once_the_state_leaves(self):
        watch.keep("upkeep", SLUG, 12, self.said.append)
        unit = watch.name("upkeep", SLUG, 12)
        self.assertEqual(self.started, [(mock.ANY, unit, unit)])
        self.assertIn("watch upkeep me/app 12", self.started[0][0])
        self.live.append(unit)
        watch.keep("upkeep", SLUG, 12, self.said.append)
        self.assertEqual(len(self.started), 1)  # it runs: not a second one
        watch.keep("fork", SLUG, 3, self.said.append)  # the fork of the same name has its own
        self.assertEqual(self.live, [unit])
        self.live.append(self.started[-1][1])
        watch.keep("upkeep", SLUG, 13, self.said.append)  # a new PR: the old one's goes
        self.assertEqual(self.live, [watch.name("fork", SLUG, 3)])
        self.assertFalse((self.base / "args").exists())  # no subscription deleted: it may be another client's too
        self.live.append(watch.name("upkeep", SLUG, 13))
        watch.keep("upkeep", SLUG, None, self.said.append)
        self.assertEqual(self.live, [watch.name("fork", SLUG, 3)])

    def test_the_watcher_whose_step_ends_the_wait_stops_listening(self):
        unit = watch.name("upkeep", SLUG, 12)
        os.environ[watch.OWN] = unit
        self.live.append(unit)
        self.script(*ATTACH, "hang 20")
        began = time.monotonic()
        self.assertEqual(self.listen(wake=lambda: watch.keep("upkeep", SLUG, None, self.said.append)), "left")
        self.assertLess(time.monotonic() - began, 10)
        self.assertNotIn(("stop", unit), self.calls)  # it leaves on its own
        # its subscription is left to expire: GitHub hands the same one to any client of this PR and these events
        self.assertNotIn("event-subscriptions", (self.base / "args").read_text())

    def test_a_pr_waiting_on_checks_it_merges_after_is_also_read_every_few_minutes(self):
        self.script("err Event subscriptions are in preview and not enabled for this account: HTTP 403", "exit 1")
        self.assertEqual(self.listen(), "failed")  # no events for this account: the poller still reads the PR
        watch.keep("upkeep", SLUG, 12, self.said.append, poll=True)
        poller = watch.poller("upkeep", SLUG, 12)
        self.assertEqual(self.started, [(mock.ANY, poller, poller)])
        self.assertIn("watch --poll upkeep me/app 12", self.started[0][0])
        self.assertEqual(watch.parse(poller), ("upkeep", SLUG, 12))
        self.assertEqual(watch.parse(watch.poller("fork", "me/foo.service", 3)), ("fork", "me/foo.service", 3))
        self.live.append(poller)
        watch.keep("upkeep", SLUG, 12, self.said.append, poll=True)
        self.assertEqual(len(self.started), 1)  # it runs: not a second one
        watch.keep("upkeep", SLUG, 12, self.said.append)  # its checks finished: it stops
        self.assertEqual(self.live, [])

    def test_the_poller_wakes_the_step_until_the_step_ends_the_wait(self):
        unit = watch.poller("fork", SLUG, 12)
        os.environ[watch.OWN] = unit
        self.live.append(unit)
        naps = []

        def wake():
            self.wakes += 1
            watch.keep("fork", SLUG, 12 if self.wakes < 3 else None, self.said.append, poll=self.wakes < 3)

        with mock.patch.object(watch.time, "sleep", naps.append):
            self.assertEqual(watch.poll("fork", SLUG, 12, wake, self.said.append), "left")
        self.assertEqual((self.wakes, naps, self.live), (3, [watch.POLL] * 3, [unit]))  # it leaves on its own

    def test_sweep_stops_the_watchers_of_repos_switched_off(self):
        self.live += [watch.name("upkeep", SLUG, 12), watch.name("fork", "me/fork", 3)]
        watch.sweep()
        self.assertEqual(self.live, [])

    def test_upkeep_watches_a_pr_waiting_on_its_checks_or_its_owner(self):
        config.set_upkeep_enabled(SLUG, True)
        for phase, watched in (("checks", 12), ("draft", 12), ("merged", None), ("reviewing", None)):
            with mock.patch.object(watch, "keep") as keep:
                upkeep.watched(SLUG, {"phase": phase, "pr": {"number": 12}}, self.said.append)
            self.assertEqual(keep.call_args.args[:3], ("upkeep", SLUG, watched), phase)
            self.assertEqual(keep.call_args.kwargs.get("poll"), phase == "checks", phase)  # it merges once they pass
        config.set_upkeep_enabled(SLUG, False)
        with mock.patch.object(watch, "keep") as keep:
            upkeep.watched(SLUG, {"phase": "checks", "pr": {"number": 12}}, self.said.append)
        self.assertEqual(keep.call_args.args[:3], ("upkeep", SLUG, None))

    def test_a_wake_on_a_draft_the_owner_merged_ends_the_wait_and_its_watcher(self):
        config.set_upkeep_enabled(SLUG, True)
        unit = watch.name("upkeep", SLUG, 12)
        upkeep.save(SLUG, {"phase": "draft", "pr": {"number": 12}, "reason": ""})
        self.live.append(unit)
        merged = mock.patch.object(upkeep, "pr_view", lambda slug, number: {"state": "MERGED"})
        with merged, mock.patch.object(upkeep.review, "WAKE_WAIT", 5):
            with upkeep.lock(SLUG) as mine:
                self.assertTrue(mine)  # another step holds the repo: the wake waits for it, not lost
                waker = threading.Thread(target=upkeep.wake, args=(SLUG, self.said.append))
                waker.start()
                time.sleep(0.5)
            waker.join(10)
        self.assertEqual(upkeep.load(SLUG)["phase"], "merged")
        self.assertEqual(self.live, [])

    def test_a_sync_pr_waiting_on_its_checks_is_watched(self):
        job = sync.Job(sync.Fork(SLUG, "them/app"), str(self.base), True, self.said.append, self.said.append)
        self.assertIsNone(job.waiting)
        job.settle(sync.PR(5, "abc", sync.TITLE), "pending", [])
        self.assertEqual(job.waiting, 5)

    def test_names_with_dots_parse_back(self):
        for slug in ("me/foo.service-api", "me/a.b-c"):
            unit = watch.name("fork", slug, 12)
            for found in (unit, f"{unit}.log", f"{unit}.failed"):
                self.assertEqual(watch.parse(found), ("fork", slug, 12), found)

    def test_a_sync_pr_whose_review_cant_be_read_keeps_its_watcher(self):
        job = sync.Job(sync.Fork(SLUG, "them/app"), str(self.base), True, self.said.append, self.said.append)
        pr = sync.PR(5, "abc", sync.TITLE)
        stand_ins = {
            "prs": lambda: [pr], "rev": lambda sha: sha, "claimed": lambda sha: False, "claimed_since": lambda sha: 0.0,
            "review_claim": lambda sha: ("loop", "me/app"), "track": lambda *a, **kw: None, "review_mark": lambda *a: None,
        }  # fmt: skip
        for method, stand_in in stand_ins.items():
            setattr(job, method, stand_in)
        job.merge()
        self.assertFalse(job.merged)  # whether it waits is unknown: run_forks leaves its watcher be
        job.review_mark = lambda *a: ("clean", "abc")
        job.checks = lambda sha, agent: ("pending", [])
        job.merge()
        self.assertEqual((job.merged, job.waiting), (True, 5))

    def test_a_sync_draft_readied_after_its_agent_waits_for_its_checks(self):
        job = sync.Job(sync.Fork(SLUG, "them/app"), str(self.base), False, self.said.append, self.said.append)
        pr = sync.PR(5, "abc", sync.TITLE, draft=True)
        stand_ins = {"prs": lambda: [pr], "rev": lambda sha: sha, "claimed": lambda sha: False, "claimed_since": lambda sha: None}
        for method, stand_in in stand_ins.items():
            setattr(job, method, stand_in)
        with mock.patch.object(sync.github, "gh", lambda *args, **kw: (0, "")):
            job.merge()
        self.assertEqual((job.merged, job.waiting), (True, 5))  # its checks start now: watched

    def run_fork(self, merged, waiting, merge=True, **kw):
        class Job:
            def __init__(self, *args):
                self.merged, self.waiting, self.agent, self.settings = False, None, None, {"merge": merge}

            def tend(self):
                self.merged, self.waiting = merged, waiting

        answer = {"state": "ok", "login": "me", "forks": [{"slug": SLUG, "parent": "them/app", "archived": False}]}
        with mock.patch.object(sync, "Job", Job), mock.patch.object(sync.github, "fork_list", lambda _: answer), \
                mock.patch.object(sync, "update_copies", lambda *a: []), mock.patch.object(sync, "Report", mock.MagicMock()), \
                mock.patch.object(sync.review, "sweep", lambda: None), mock.patch.object(watch, "keep") as keep, \
                mock.patch.object(sync.review, "load", lambda slug: {"phase": "clean"}), \
                mock.patch.object(sync.review, "advance", lambda *a, **kw: self.waits.append(kw.get("wait", 0))):
            sync.run_forks([SLUG], False, self.said.append, **kw)
        return keep

    def test_a_fork_run_that_couldnt_read_its_prs_leaves_the_watcher_be(self):
        self.waits = []
        self.assertFalse(self.run_fork(False, None).called)
        self.assertEqual(self.run_fork(True, 5).call_args.args[:3], ("fork", SLUG, 5))
        self.assertEqual(self.run_fork(True, None).call_args.args[:3], ("fork", SLUG, None))

    def test_a_sync_pr_waiting_on_checks_is_read_every_few_minutes_when_it_merges_after(self):
        self.waits = []
        self.assertEqual(self.run_fork(True, 5).call_args.kwargs, {"poll": True})
        self.assertEqual(self.run_fork(True, 5, merge=False).call_args.kwargs, {"poll": False})  # the owner merges it
        self.assertEqual(self.run_fork(True, None).call_args.kwargs, {"poll": False})

    def test_a_clean_fork_review_runs_the_fork_which_merges_or_watches_its_readied_pr(self):
        from support import load_entry

        entry, runs = load_entry(), []
        clean = {"phase": "clean", "facts": {"pr": 5}}
        with mock.patch.object(entry.review, "advance", lambda *a, **kw: clean), mock.patch.object(entry.config, "anything_on", lambda: True), \
                mock.patch.object(entry.config, "enabled_slugs", lambda: [SLUG]), \
                mock.patch.object(entry.schedule, "run_lock", lambda wait: contextlib.nullcontext(True)), \
                mock.patch.object(entry, "tend", lambda *a, **kw: runs.append((a, kw))):
            self.assertEqual(entry.step(SLUG), 0)
        self.assertEqual(runs, [((False, SLUG, False), {"wait": entry.review.WAKE_WAIT})])

    def test_a_fork_wake_waits_for_the_review_step_that_holds_the_loop(self):
        self.waits = []
        self.run_fork(True, 5)
        self.run_fork(True, 5, wait=600)
        self.assertEqual(self.waits, [0, 600])  # the hourly run doesn't wait; a wake does, or a moved head goes unreviewed
        from support import load_entry

        entry, runs = load_entry(), []
        with mock.patch.object(entry.watch, "listen", lambda kind, slug, number, wake, say: wake()), \
                mock.patch.object(entry.config, "enabled_slugs", lambda: [SLUG]), \
                mock.patch.object(entry.schedule, "run_lock", lambda wait: contextlib.nullcontext(True)), \
                mock.patch.object(entry, "tend", lambda *a, **kw: runs.append((a, kw))):
            entry.watch_pr("fork", SLUG, 5)
            with mock.patch.object(entry.watch, "poll", lambda kind, slug, number, wake, say: wake()):
                self.assertEqual(entry.main(["--here", "watch", "--poll", "fork", SLUG, "5"]), 0)
        self.assertEqual(runs, [((False, SLUG, False), {"wait": entry.review.WAKE_WAIT})] * 2)


if __name__ == "__main__":
    unittest.main()

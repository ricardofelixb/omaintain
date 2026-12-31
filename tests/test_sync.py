"""`run` keeps switched-on forks current with their upstream through one sync PR, working in throwaway clones."""

# pyright: basic

import datetime
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.dont_write_bytecode = True
from engine import agents, config, github, schedule, sync
from support import load_entry
from support import listed as repo_entry

UTC = datetime.timezone.utc
JAN_5 = datetime.datetime(2026, 1, 5, 10, 0, tzinfo=UTC)
TOKEN = "ghp_" + "a1B2c3D4" * 5


class FakeGh:
    """GitHub as the engine meets it: the pull requests and check runs of one repo, backed by its bare origin."""

    def __init__(self, case):
        self.case = case
        self.prs = []  # the open ones
        self.merged = []  # when each merged one was, as GitHub prints it
        self.merged_prs = []
        self.runs = {}  # "status conclusion name" per check run, by commit
        self.default_runs = ["in_progress null"]  # for a commit not in runs: CI is still going
        self.statuses = {}  # "state context" per commit status, by commit
        self.required = None  # the checks main's protection requires; None when it has no protection
        self.workflows = 0  # how many workflows the repo has
        self.workflow_states = []  # "state name" per workflow
        self.pushes = []  # when GitHub's events say the sync branch was pushed, as it prints them
        self.cross_repo = []  # numbers of the open PRs whose head lives in another repo
        self.checks_down = False  # reading the checks of a commit fails
        self.posted = []  # (commit, state, context) of each commit status posted
        self.blocks = False  # the default branch's protection refuses a merge that isn't an admin's
        self.claims_down = False  # looking for a claim among a branch's commits fails
        self.behind = 0  # how many commits upstream has that the fork lacks; None when the compare fails
        self.races = False  # another machine opens the PR first
        self.down = False
        self.notice = ""  # what gh prints after the URL, as on a gh that has news for its user
        self.calls = []
        self.number = 0
        self.failed_logs = {}  # the failed log of each Actions run, by run id: `gh pr checks` links them by name

    def __call__(self, slug, *args, json_out=False):
        self.calls.append(args)
        if self.down:
            return 127, "gh: command not found"
        if args[:2] == ("pr", "list") and args[args.index("--state") + 1] == "merged":
            if "mergeCommit" in args[args.index("--json") + 1]:
                return 0, json.dumps(self.merged_prs)
            return 0, json.dumps([{"mergedAt": at} for at in self.merged])
        if args[:2] == ("pr", "list"):
            return 0, json.dumps([self.listed(p) for p in self.prs])
        if args[:2] == ("pr", "create"):
            self.number += 1
            self.prs.append(
                {
                    "number": self.number,
                    "head": args[args.index("--head") + 1],
                    "base": args[args.index("--base") + 1],
                    "title": args[args.index("--title") + 1],
                    "draft": "--draft" in args,
                    "body": args[args.index("--body") + 1] if "--body" in args else "",
                }
            )
            if self.races:
                return 1, "a pull request for branch already exists"
            return 0, f"https://github.com/{slug}/pull/{self.number}{self.notice}"
        if args[:2] == ("pr", "edit"):
            for pr in self.prs:
                if pr["number"] == int(args[2]):
                    if "--title" in args:
                        pr["title"] = args[args.index("--title") + 1]
                    if "--body-file" in args:
                        pr["body"] = Path(args[args.index("--body-file") + 1]).read_text()
            return 0, ""
        if args[:2] == ("pr", "ready"):
            undo = "--undo" in args
            for pr in self.prs:
                if pr["number"] == int(args[-1]):
                    pr["draft"] = undo
            return 0, ""
        if args[:2] == ("pr", "checks"):
            rows = [{"name": name, "link": f"https://github.com/{slug}/actions/runs/{run}/job/1"} for run, (name, _) in self.failed_logs.items()]
            return 8, json.dumps(rows)
        if args[:2] == ("run", "view") and args[2] in self.failed_logs:
            return 0, self.failed_logs[args[2]][1]
        if args[:2] == ("pr", "close"):
            self.prs[:] = [pr for pr in self.prs if pr["number"] != int(args[2])]
            return 0, ""
        if args[:2] == ("pr", "merge"):
            return self.merge(args)
        if args[0] == "api":
            return self.api(args)
        return 1, f"unexpected gh {' '.join(args)}"

    def listed(self, pr):
        return {
            "number": pr["number"],
            "title": pr["title"],
            "headRefOid": pr.get("oid") or self.case.tip(pr["head"]),
            "baseRefName": pr["base"],
            "isCrossRepository": pr["number"] in self.cross_repo,
            "url": f"https://github.com/me/app/pull/{pr['number']}",
            "isDraft": pr.get("draft", False),
        }

    def merge(self, args):
        found = [p for p in self.prs if p["number"] == int(args[2])]
        if not found:
            return 1, f"Pull request #{args[2]} is already merged"
        pr = found[0]
        if pr.get("draft"):
            return 1, "Pull request is still a draft"
        if self.blocks and "--admin" not in args:
            return 1, f"X Pull request me/app#{pr['number']} is not mergeable: the base branch policy prohibits the merge."
        origin, git = self.case.origin, self.case.git
        base, head = self.case.tip(pr["base"]), self.case.tip(pr["head"])
        if "--match-head-commit" in args and args[args.index("--match-head-commit") + 1] != head:
            return 1, "Head branch was modified. Review and try the merge again."
        tree = git("rev-parse", f"{head}^{{tree}}", cwd=origin)
        parents = ("-p", base) if "--squash" in args else ("-p", base, "-p", head)
        merge = git("commit-tree", tree, *parents, "-m", f"Merge pull request #{pr['number']}", cwd=origin)
        git("update-ref", f"refs/heads/{pr['base']}", merge, cwd=origin)
        if "--squash" in args:
            git("update-ref", f"refs/pull/{pr['number']}/head", head, cwd=origin)
        if "--delete-branch" in args:
            git("update-ref", "-d", f"refs/heads/{pr['head']}", cwd=origin)
        self.prs.remove(pr)
        self.merged.append(self.case.clock.strftime("%Y-%m-%dT%H:%M:%SZ"))
        self.merged_prs.append({**self.listed({**pr, "oid": head}), "mergedAt": self.merged[-1], "mergeCommit": {"oid": merge}})
        return 0, ""

    def api(self, args):
        endpoint = next(a for a in args if a.startswith("repos/"))
        if "/compare/" in endpoint and ".commits" in args[args.index("--jq") + 1]:  # the claims among a branch's commits
            if self.claims_down:
                return 1, "gh: Server Error (HTTP 502)"
            base, head = endpoint.split("/compare/")[1].split("...")
            log = self.case.git("log", "--reverse", "--format=%s", f"{base}..{head}", cwd=self.case.origin)
            pages = [log.splitlines()[i : i + 250] for i in range(0, len(log.splitlines()), 250)] or [[]]
            # a page holds 250 commits, oldest first, as GitHub's compare has them; --paginate reads every page
            return 0, "\n".join(str(len([s for s in page if s.startswith("Claim: ")])) for page in (pages if "--paginate" in args else pages[:1]))
        if "/compare/" in endpoint:
            return (1, "gh: Server Error (HTTP 500)") if self.behind is None else (0, str(self.behind))
        if endpoint.startswith("repos/up/") and endpoint.count("/") == 2:  # an upstream's default branch
            return 0, "main"
        if "/branches/" in endpoint and "/protection/" not in endpoint:  # a fork's head, read by the update step
            return 0, self.case.git("rev-parse", "HEAD", cwd=self.case.origin)  # the default branch, whatever its name
        if "actions/workflows" in endpoint:
            if args[args.index("--jq") + 1] == ".total_count":
                return 0, str(self.workflows)
            return 0, "\n".join(self.workflow_states)
        if "/events" in endpoint:
            return 0, "\n".join(self.pushes)
        if endpoint.endswith("/protection/required_status_checks"):
            if self.required is None:
                return 1, "gh: Branch not protected (HTTP 404)"
            return 0, "\n".join(self.required)
        if self.checks_down:
            return 1, "gh: Server Error (HTTP 502)"
        if "/statuses/" in endpoint:
            fields = dict(arg.split("=", 1) for arg in args[args.index(endpoint) + 1 :] if "=" in arg)
            self.posted.append((endpoint.rsplit("/", 1)[1], fields["state"], fields["context"]))
            return 0, ""
        sha = endpoint.split("/commits/")[1].split("/")[0]
        if endpoint.split("?")[0].endswith("/status"):
            lines = self.statuses.get(sha, [])
            return 0, "\n".join(lines if "--paginate" in args else lines[:30])  # a page holds 30
        runs = self.runs.get(sha, self.default_runs)
        return 0, "\n".join(f"{number} {run}" for number, run in enumerate(runs, 1))  # a later run has a higher id


class SyncCase(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.env = {
            "HOME": str(self.base),
            "XDG_CONFIG_HOME": str(self.base / "config"),
            "XDG_STATE_HOME": str(self.base / "state"),
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_CONFIG_SYSTEM": "/dev/null",
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@t",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@t",
        }
        self.clock = JAN_5
        self.said = []
        self.cloned = []  # the slugs a remote was asked for
        self.listing = [repo_entry("me/app", "up/app")]
        self.account_calls = []
        self.heads_down = False  # GitHub's read of the forks' tips fails
        self.gh = FakeGh(self)
        self.spawned = []  # (args, kwargs) of each agent started: none runs on the machine the tests run on
        for patch in (
            mock.patch.object(sync, "spawn", lambda *a, **k: self.spawned.append((a, k))),
            mock.patch.object(sync.changelog, "start_lookup"),  # the changelog tests exercise this worker separately
            mock.patch.dict(os.environ, self.env),
            mock.patch.object(github, "gh", self.gh),
            mock.patch.object(github, "account", self.account),
            mock.patch.object(github, "remote_url", self.remote_url),
            mock.patch.object(sync, "now", lambda: self.clock),
            mock.patch.object(schedule, "slot", lambda at, chosen=None: self.slot(at, chosen)),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        self.build("main", "main")
        config.set_enabled("me/app", True)

    def slot(self, at, chosen=None):
        """The slot the forks last synced at: here a week before any clock, so that a test's days say what is due
        whatever weekday it runs on. The schedule's own tests put the real slots back."""
        return at - datetime.timedelta(days=7)

    def git(self, *args, cwd):
        done = subprocess.run(["git", *args], cwd=cwd, env={**os.environ}, check=True, capture_output=True, text=True)
        return done.stdout.strip()

    def build(self, fork_branch, upstream_branch):
        """The fork's bare repo and its upstream's, both from one commit, with the given default branches."""
        self.upstream, self.origin = self.base / "upstream.git", self.base / "origin.git"
        for bare, branch in ((self.upstream, upstream_branch), (self.origin, fork_branch)):
            shutil.rmtree(bare, ignore_errors=True)
            shutil.rmtree(self.base / "seed", ignore_errors=True)
            self.git("init", "-q", "--bare", "-b", branch, str(bare), cwd=self.base)
        seed = self.base / "seed"
        self.git("init", "-q", "-b", "main", str(seed), cwd=self.base)
        (seed / "README").write_text("hello\n")
        self.git("add", "README", cwd=seed)
        self.git("commit", "-q", "-m", "init", cwd=seed)
        for bare, branch in ((self.upstream, upstream_branch), (self.origin, fork_branch)):
            self.git("push", "-q", str(bare), f"main:refs/heads/{branch}", cwd=seed)
        self.seed = self.git("rev-parse", "HEAD", cwd=seed)

    def account(self, *args, json_out=False):
        self.account_calls.append(args)
        if args[:2] == ("auth", "status"):
            host = {"state": "success", "active": True, "host": "github.com", "login": "me"}
            return 0, json.dumps({"hosts": {"github.com": [host]}})
        if args[:2] == ("repo", "list"):
            return 0, json.dumps(self.listing)
        if args[:2] == ("api", "graphql"):
            return self.heads(args[args.index("-f") + 1])
        return 1, f"unexpected gh {' '.join(args)}"

    def heads(self, query):
        """The tips of me/app's default branch and its upstream's, as GitHub's GraphQL answers them; other forks have no
        repo here, so GitHub answers null for them."""
        if self.heads_down:
            return 1, "gh: Something went wrong while executing your query."
        repos, missing = {}, []
        for alias, owner, name in re.findall(r'(r\d+): repository\(owner: "([^"]+)", name: "([^"]+)"\)', query):
            if f"{owner}/{name}" != "me/app":
                repos[alias] = None
                missing.append(f"gh: Could not resolve to a Repository with the name '{owner}/{name}'.")
                continue
            tip = lambda bare: {"target": {"oid": self.git("rev-parse", "HEAD", cwd=bare)}}
            theirs = {"name": self.git("symbolic-ref", "--short", "HEAD", cwd=self.upstream), **tip(self.upstream)}
            repos[alias] = {"defaultBranchRef": tip(self.origin), "parent": {"defaultBranchRef": theirs}}
        # gh exits 1 when any repo can't be resolved, after printing the answer for the others
        return (1 if missing else 0), json.dumps({"data": repos}) + "\n".join(missing)

    def remote_url(self, slug):
        self.cloned.append(slug)
        urls = {"me/app": self.origin, "up/app": self.upstream}
        if slug not in urls:
            raise RuntimeError(f"no remote for {slug}")
        return str(urls[slug])

    def commit_to(self, bare, name, text, branch="main"):
        """A commit on the bare repo's branch, made by someone else; returns its id."""
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp) / "work"
            self.git("clone", "-q", "-b", branch, str(bare), str(work), cwd=Path(tmp))
            (work / name).parent.mkdir(parents=True, exist_ok=True)
            (work / name).write_text(text)
            self.git("add", name, cwd=work)
            self.git("commit", "-q", "-m", f"change {name}", cwd=work)
            self.git("push", "-q", "origin", "HEAD", cwd=work)
            return self.git("rev-parse", "HEAD", cwd=work)

    def tip(self, branch):
        return self.git("rev-parse", f"refs/heads/{branch}", cwd=self.origin)

    def has_branch(self, name):
        done = subprocess.run(
            ["git", "rev-parse", "-q", "--verify", f"refs/heads/{name}"], cwd=self.origin, capture_output=True
        )
        return done.returncode == 0

    def refs(self):
        return self.git("for-each-ref", cwd=self.origin)

    def run_forks(self, dry=False, slugs=("me/app",), now=False, verbose=False):
        return sync.run_forks(list(slugs), dry, self.said.append, force=now, verbose=verbose)

    def report_path(self):
        return self.base / "state/omaintain/status.json"

    def report(self):
        return json.loads(self.report_path().read_text())

    def creates(self):
        return [c for c in self.gh.calls if c[:2] == ("pr", "create")]

    def work_dirs(self):
        work = self.base / "state/omaintain/work"
        return list(work.iterdir()) if work.exists() else []

    def merge_parents(self, branch):
        return self.git("rev-list", "--parents", "-n1", self.tip(branch), cwd=self.origin).split()


class Sync(SyncCase):
    def test_upstream_news_arrive_as_one_sync_pr_from_a_merge_commit(self):
        self.commit_to(self.upstream, "a.txt", "1")
        news = self.commit_to(self.upstream, "b.txt", "2")
        self.assertEqual(self.run_forks(), [])
        tip = self.tip("sync/upstream")
        self.assertEqual(self.merge_parents("sync/upstream"), [tip, self.seed, news])
        self.assertEqual(self.tip("main"), self.seed)  # the PR is how it lands
        self.assertEqual(
            [(p["title"], p["head"], p["base"]) for p in self.gh.prs],
            [("chore(sync): merge upstream", "sync/upstream", "main")],
        )
        names = self.git("for-each-ref", "--format=%(refname)", cwd=self.origin).splitlines()
        self.assertEqual(names, ["refs/heads/main", "refs/heads/sync/upstream"])  # no branch but the one it owns
        self.assertTrue(all(line.startswith("me/app: ") for line in self.said), self.said)
        self.assertEqual(self.work_dirs(), [])  # the throwaway clone is gone

    def test_a_second_run_changes_nothing(self):
        self.commit_to(self.upstream, "a.txt", "1")
        self.assertEqual(self.run_forks(), [])
        before = self.refs()
        self.said.clear()
        self.assertEqual(self.run_forks(), [])
        self.assertEqual((self.refs(), len(self.creates()), len(self.gh.prs)), (before, 1, 1))
        self.assertEqual(self.said, ["me/app: sync PR #1 waits for its checks"])

    def test_a_fork_without_news_is_left_alone(self):
        self.assertEqual(self.run_forks(), [])
        self.assertEqual((self.has_branch("sync/upstream"), self.creates()), (False, []))

    def test_the_next_sync_waits_for_the_next_slot_after_the_last_push(self):
        self.commit_to(self.upstream, "a.txt", "1")
        self.assertEqual(self.run_forks(), [])
        # GitHub merges the PR and deletes its branch
        self.git("update-ref", "refs/heads/main", self.tip("sync/upstream"), cwd=self.origin)
        self.git("update-ref", "-d", "refs/heads/sync/upstream", cwd=self.origin)
        self.gh.prs.clear()
        news = self.commit_to(self.upstream, "b.txt", "2")
        for days in (0, 3, 6):  # the slot is already serviced

            self.clock = JAN_5 + datetime.timedelta(days=days)
            self.assertEqual(self.run_forks(), [])
            self.assertEqual((self.has_branch("sync/upstream"), len(self.creates())), (False, 1))
        self.clock = JAN_5 + datetime.timedelta(days=7, seconds=1)
        self.assertEqual(self.run_forks(), [])
        self.assertIn(news, self.merge_parents("sync/upstream"))
        self.assertEqual(len(self.gh.prs), 1)

    def test_an_open_sync_pr_is_left_as_it_is_even_when_upstream_moves_on(self):
        self.commit_to(self.upstream, "a.txt", "1")
        self.assertEqual(self.run_forks(), [])
        first = self.tip("sync/upstream")
        self.commit_to(self.upstream, "b.txt", "2")
        self.assertEqual(self.run_forks(), [])
        self.assertEqual((self.tip("sync/upstream"), len(self.creates())), (first, 1))

    def test_the_fork_and_its_upstream_may_name_their_default_branches_differently(self):
        self.build("trunk", "master")
        self.commit_to(self.upstream, "a.txt", "1", branch="master")
        news = self.commit_to(self.upstream, "b.txt", "2", branch="master")
        self.assertEqual(self.run_forks(), [])
        self.assertEqual(self.merge_parents("sync/upstream")[1:], [self.seed, news])
        self.assertEqual([(p["head"], p["base"]) for p in self.gh.prs], [("sync/upstream", "trunk")])
        self.assertEqual(self.tip("trunk"), self.seed)

    def test_the_forks_own_commits_stay_and_merge_in_one_commit_with_upstreams(self):
        mine = self.commit_to(self.origin, "mine.txt", "fork")
        theirs = self.commit_to(self.upstream, "a.txt", "1")
        self.assertEqual(self.run_forks(), [])
        self.assertEqual(self.merge_parents("sync/upstream")[1:], [mine, theirs])

    def test_a_branch_another_machine_pushed_first_is_kept_and_gets_its_pr(self):
        theirs = self.commit_to(self.upstream, "a.txt", "1")
        self.other_machine_pushes(theirs)
        first = self.tip("sync/upstream")
        self.assertEqual(self.run_forks(), [])
        self.assertEqual((self.tip("sync/upstream"), len(self.gh.prs)), (first, 1))

    def other_machine_pushes(self, theirs):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp) / "work"
            self.git("clone", "-q", str(self.origin), str(work), cwd=Path(tmp))
            self.git("fetch", "-q", str(self.upstream), "main", cwd=work)
            self.git("merge", "-q", "--no-ff", "-m", "merged elsewhere", theirs, cwd=work)
            self.git("push", "-q", "origin", "HEAD:refs/heads/sync/upstream", cwd=work)

    def test_a_push_that_loses_the_race_to_another_machine_is_not_an_error(self):
        theirs = self.commit_to(self.upstream, "a.txt", "1")
        prepare = sync.Job.prepare

        def prepare_then_lose_the_race(job):
            prepare(job)
            self.other_machine_pushes(theirs)

        with mock.patch.object(sync.Job, "prepare", prepare_then_lose_the_race):
            self.assertEqual(self.run_forks(), [])
        self.assertEqual(self.git("log", "-1", "--format=%s", self.tip("sync/upstream"), cwd=self.origin), "merged elsewhere")
        self.assertIn("me/app: sync/upstream was pushed by another machine", self.said)
        self.assertEqual(len(self.gh.prs), 1)

    def test_the_line_for_an_opened_pr_names_its_url_whatever_gh_adds_after_it(self):
        self.commit_to(self.upstream, "a.txt", "1")
        self.gh.notice = "\n - Event subscriptions are in preview and may not be enabled for your account."
        self.assertEqual(self.run_forks(), [])
        self.assertIn("me/app: opened PR https://github.com/me/app/pull/1", self.said)

    def test_a_pr_that_appears_before_the_push_receives_the_due_sync(self):
        self.commit_to(self.upstream, "a.txt", "1")
        self.other_machine_pushes(self.upstream_tip())  # a sync branch, behind upstream by what comes next
        before = self.tip("sync/upstream")
        news = self.commit_to(self.upstream, "b.txt", "2")
        prepare = sync.Job.prepare

        def prepare_then_a_pr_appears(job):
            prepare(job)
            self.gh.prs.append({"number": 7, "head": "sync/upstream", "base": "main", "title": sync.TITLE})

        with mock.patch.object(sync.Job, "prepare", prepare_then_a_pr_appears):
            self.assertEqual(self.run_forks(), [])
        self.assertEqual(self.merge_parents("sync/upstream")[1:], [before, news])
        self.assertEqual(self.creates(), [])  # the existing PR gets the update

    def test_a_pr_that_appears_before_the_first_push_leaves_the_branch_to_it(self):
        self.commit_to(self.upstream, "a.txt", "1")
        prepare = sync.Job.prepare

        def prepare_then_a_pr_appears(job):
            prepare(job)
            self.gh.prs.append({"number": 7, "head": "sync/upstream", "base": "main", "title": sync.TITLE, "oid": "0" * 40})

        with mock.patch.object(sync.Job, "prepare", prepare_then_a_pr_appears), mock.patch.object(sync.Job, "merge"):
            self.assertEqual(self.run_forks(), [])
        self.assertEqual((self.has_branch("sync/upstream"), self.creates()), (False, []))
        self.assertIn("me/app: nothing to sync", self.said)

    def upstream_tip(self):
        return self.git("rev-parse", "refs/heads/main", cwd=self.upstream)

    def test_a_branch_left_by_a_closed_pr_waits_for_the_week_like_any_sync(self):
        self.commit_to(self.upstream, "a.txt", "1")
        self.assertEqual(self.run_forks(), [])
        self.gh.prs.clear()  # close the PR without deleting the branch
        self.commit_to(self.upstream, "b.txt", "2")
        before = self.refs()
        self.assertEqual(self.run_forks(), [])
        self.assertEqual((self.refs(), len(self.creates())), (before, 1))
        self.assertEqual(self.said[-1], "me/app: nothing to sync")

    def test_a_state_folder_that_cannot_be_made_is_a_warning_for_each_fork(self):
        (self.base / "blocked").write_text("a file where the folder should go")
        with mock.patch.dict(os.environ, {"XDG_STATE_HOME": str(self.base / "blocked/state")}):
            warnings = self.run_forks()
        self.assertEqual(len(warnings), 1)
        self.assertTrue(warnings[0].startswith("me/app: can't prepare "), warnings)
        self.assertEqual((self.cloned, self.creates()), ([], []))

    def test_a_pr_another_machine_opened_first_is_not_an_error(self):
        self.commit_to(self.upstream, "a.txt", "1")
        self.gh.races = True
        self.assertEqual(self.run_forks(), [])
        self.assertEqual(len(self.gh.prs), 1)

    @mock.patch.object(agents, "first", lambda: None)  # no agent installed: a conflict is a warning
    def test_a_conflict_is_a_warning_that_names_the_files_and_pushes_nothing(self):
        self.commit_to(self.origin, "README", "the fork's line\n")
        self.commit_to(self.upstream, "README", "their line\n")
        before = self.refs()
        self.assertEqual(self.run_forks(), ["me/app: upstream sync conflicts in README: no agent is installed to resolve them"])
        self.assertEqual(self.said, ["WARN me/app: upstream sync conflicts in README: no agent is installed to resolve them"])
        self.assertEqual((self.refs(), self.creates()), (before, []))
        self.assertEqual(self.work_dirs(), [])

    def test_a_dry_run_clones_and_merges_but_only_says_what_it_would_do(self):
        self.commit_to(self.upstream, "a.txt", "1")
        before = self.refs()
        self.assertEqual(self.run_forks(dry=True), [])
        self.assertEqual((self.refs(), self.creates()), (before, []))
        self.assertEqual(
            self.said, ["me/app: would push sync/upstream", 'me/app: would open PR "chore(sync): merge upstream" into main']
        )

    @mock.patch.object(agents, "first", lambda: None)  # no agent installed: a conflict is a warning
    def test_a_dry_run_reports_a_conflict_too(self):
        self.commit_to(self.origin, "README", "the fork's line\n")
        self.commit_to(self.upstream, "README", "their line\n")
        self.assertEqual(self.run_forks(dry=True), ["me/app: upstream sync conflicts in README: no agent is installed to resolve them"])

    @mock.patch("engine.notify.thread_id", return_value="dm")
    @mock.patch("engine.notify.alma", return_value="")
    def test_conflict_notice_ignores_dry_runs_and_repeats_only_for_a_new_upstream_head(self, alma, _thread):
        config.set_setting("agent", False)
        self.commit_to(self.origin, "README", "the fork's line\n")
        self.commit_to(self.upstream, "README", "their line\n")
        self.run_forks(dry=True)
        alma.assert_not_called()
        self.run_forks()
        self.run_forks()
        alma.assert_called_once()
        message = alma.call_args.args[3]
        self.assertIn("me/app: Fork sync needs you", message)
        self.assertIn("conflicts in README: resolve them by hand (agent off)", message)
        self.assertNotIn("[PR #", message)
        self.commit_to(self.upstream, "README", "another upstream line\n")
        self.run_forks()
        self.assertEqual(alma.call_count, 2)

    def test_a_fork_that_raises_is_a_warning_and_the_others_go_on(self):
        config.set_enabled("me/a-bad", True)
        self.listing.append(repo_entry("me/a-bad", "up/bad"))
        self.commit_to(self.upstream, "a.txt", "1")
        warnings = self.run_forks(slugs=("me/a-bad", "me/app"))
        self.assertEqual(warnings, ["me/a-bad: RuntimeError: no remote for me/a-bad"])
        self.assertEqual(len(self.gh.prs), 1)

    def test_a_gh_that_does_not_work_is_a_warning(self):
        self.commit_to(self.upstream, "a.txt", "1")
        self.gh.down = True
        before = self.refs()
        self.assertEqual(
            self.run_forks(),  # each step says what it couldn't read, once
            [
                "me/app: reading the workflows of me/app failed (exit 127): gh: command not found",
                "me/app: gh pr list failed (exit 127): gh: command not found",
            ],
        )
        self.assertEqual(self.refs(), before)

    def test_gh_output_is_shown_without_tokens(self):
        self.commit_to(self.upstream, "a.txt", "1")
        down = lambda slug, *args, **kwargs: (1, f"HTTP 401 for {TOKEN}")  # noqa: E731
        with mock.patch.object(github, "gh", down):
            warnings = self.run_forks()
        self.assertTrue(warnings)
        self.assertNotIn(TOKEN, " ".join(self.said + warnings))
        self.assertTrue(all("[redacted]" in warning for warning in warnings), warnings)

    def test_a_fork_that_is_gone_from_the_account_or_has_no_parent_is_a_warning(self):
        config.set_enabled("me/gone", True)
        config.set_enabled("me/orphan", True)
        self.listing.append({**repo_entry("me/orphan", "x/y"), "parent": None})
        warnings = self.run_forks(slugs=("me/gone", "me/orphan"))
        self.assertEqual(
            warnings, ["me/gone: not one of the forks of me", "me/orphan: its upstream is unknown (no parent on GitHub)"]
        )

    def test_an_archived_fork_is_left_alone(self):
        self.listing[0]["isArchived"] = True
        self.commit_to(self.upstream, "a.txt", "1")
        self.assertEqual(self.run_forks(), [])
        self.assertEqual((self.cloned, self.said), ([], ["me/app: archived, left alone"]))

    def test_a_listing_that_fails_is_a_warning_for_each_fork(self):
        with mock.patch.object(github, "account", lambda *args, **kwargs: (1, f"boom {TOKEN}")):
            warnings = self.run_forks()
        self.assertEqual(len(warnings), 1)
        self.assertTrue(warnings[0].startswith("me/app: "), warnings)
        self.assertNotIn(TOKEN, warnings[0])

    def test_a_commit_without_a_git_identity_still_merges(self):
        self.commit_to(self.upstream, "a.txt", "1")
        with mock.patch.dict(os.environ, {"GIT_AUTHOR_NAME": "", "GIT_COMMITTER_NAME": ""}):  # git refuses an empty one
            self.assertEqual(self.run_forks(), [])
        self.assertEqual(len(self.gh.prs), 1)


class RealGh(unittest.TestCase):
    """`gh` as a program on the PATH: a list that succeeded is its stdout, whatever it notices on stderr."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        bin_dir = Path(temp.name) / "bin"
        bin_dir.mkdir()
        gh = bin_dir / "gh"
        gh.write_text("#!/bin/sh\necho '[]'\necho 'A new release of gh is available' >&2\n")
        gh.chmod(0o755)
        patch = mock.patch.dict(os.environ, {"PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"})
        patch.start()
        self.addCleanup(patch.stop)
        self.job = sync.Job(sync.Fork("me/app", "up/app"), temp.name, False, lambda line: None, lambda line: None)

    def test_no_open_sync_pr_is_none_even_when_gh_notices_something_on_stderr(self):
        self.assertEqual(self.job.prs(), [])

    def test_a_claim_is_found_even_when_gh_notices_something_on_stderr(self):
        gh = Path(shutil.which("gh"))
        gh.write_text("#!/bin/sh\necho 1\necho 'A new release of gh is available' >&2\n")
        self.assertIs(self.job.carries_claim("abc"), True)


class Report(SyncCase):
    """Each run leaves a report of what it did to each fork, for the panel and for `jq`."""

    def test_a_run_writes_what_it_did_to_each_fork(self):
        self.commit_to(self.upstream, "a.txt", "1")
        self.assertEqual(self.run_forks(), [])
        report = self.report()
        self.assertEqual((report["version"], sorted(report["forks"])), (1, ["me/app"]))
        entry = report["forks"]["me/app"]
        self.assertEqual(entry["warnings"], [])
        self.assertIn("pushed sync/upstream", entry["lines"])  # without the fork's name: the key says it
        self.assertEqual(entry["at"], JAN_5.isoformat())
        self.assertTrue(report["startedAt"] and report["finishedAt"])

    @mock.patch.object(agents, "first", lambda: None)  # no agent installed: a conflict is a warning
    def test_a_warning_is_in_the_report_without_the_forks_name(self):
        self.commit_to(self.origin, "README", "the fork's line\n")
        self.commit_to(self.upstream, "README", "their line\n")
        self.run_forks()
        self.assertEqual(self.report()["forks"]["me/app"]["warnings"], ["upstream sync conflicts in README: no agent is installed to resolve them"])

    def test_the_last_entry_of_a_fork_not_in_this_run_is_kept(self):
        self.report_path().parent.mkdir(parents=True)
        kept = {"at": "2026-01-01T00:00:00+00:00", "lines": ["nothing to sync"], "warnings": ["x"]}
        self.report_path().write_text(json.dumps({"version": 1, "forks": {"me/other": kept, "me/app": {}}}))
        self.run_forks()
        forks = self.report()["forks"]
        self.assertEqual(forks["me/other"], kept)
        self.assertEqual(forks["me/app"]["at"], JAN_5.isoformat())

    def test_each_fork_is_in_the_report_as_soon_as_it_is_done(self):
        config.set_enabled("me/two", True)
        self.listing.append(repo_entry("me/two", "up/two"))
        seen = []
        real = sync.Job.tend

        def tend_and_look(job):
            seen.append(sorted(self.report()["forks"]) if self.report_path().exists() else [])
            real(job)

        with mock.patch.object(sync.Job, "tend", tend_and_look):
            self.run_forks(slugs=("me/app", "me/two"))
        self.assertEqual(seen, [[], ["me/app"]])

    def test_a_corrupt_report_is_replaced(self):
        self.report_path().parent.mkdir(parents=True)
        self.report_path().write_text("{not json")
        self.run_forks()
        self.assertEqual(sorted(self.report()["forks"]), ["me/app"])

    def test_a_dry_run_leaves_no_report(self):
        self.commit_to(self.upstream, "a.txt", "1")
        self.run_forks(dry=True)
        self.assertFalse(self.report_path().exists())


class SyncNow(SyncCase):
    """`--now` treats the sync as due: upstream's news go on whatever the week says."""

    def test_upstreams_news_go_onto_a_pr_pushed_two_days_ago_as_a_merge_without_force(self):
        self.commit_to(self.upstream, "a.txt", "1")
        self.assertEqual(self.run_forks(), [])
        first = self.tip("sync/upstream")
        news = self.commit_to(self.upstream, "b.txt", "2")
        self.clock = JAN_5 + datetime.timedelta(days=2)
        self.assertEqual(self.run_forks(), [])
        self.assertEqual(self.tip("sync/upstream"), first)  # the week says wait
        self.assertEqual(self.run_forks(now=True), [])
        self.assertEqual(self.merge_parents("sync/upstream")[1:], [first, news])  # a merge, the old tip kept
        self.assertEqual((len(self.creates()), len(self.gh.prs)), (1, 1))  # onto the open PR

    def test_a_new_pr_opens_though_this_slot_was_already_serviced(self):
        self.assertEqual(self.run_forks(), [])  # nothing to sync yet
        self.commit_to(self.upstream, "a.txt", "1")
        self.assertEqual(self.run_forks(), [])
        self.assertEqual((self.has_branch("sync/upstream"), self.creates()), (False, []))
        self.assertEqual(self.run_forks(now=True), [])
        self.assertEqual(len(self.gh.prs), 1)

    @mock.patch.object(agents, "first", lambda: None)  # no agent installed: a conflict is a warning
    def test_a_conflict_is_still_a_warning(self):
        self.commit_to(self.origin, "README", "the fork's line\n")
        self.commit_to(self.upstream, "README", "their line\n")
        self.assertEqual(self.run_forks(now=True), ["me/app: upstream sync conflicts in README: no agent is installed to resolve them"])


class Entry(SyncCase):
    """The entry script: arguments in, exit code out."""

    def setUp(self):
        super().setUp()
        self.entry = load_entry()
        self.out, self.err = io.StringIO(), io.StringIO()

    def main(self, *argv):
        with redirect_stdout(self.out), redirect_stderr(self.err):
            return self.entry.main(list(argv))

    def refused(self, *argv):
        with self.assertRaises(SystemExit) as raised:
            self.main(*argv)
        self.assertEqual(raised.exception.code, 2)
        self.assertEqual((self.account_calls, self.gh.calls, self.cloned), ([], [], []))

    def test_an_unknown_argument_is_refused_before_anything_runs(self):
        self.commit_to(self.upstream, "a.txt", "1")
        before = self.refs()
        for argv in (("run", "--bogus"), ("run", "--fork"), ("sync",), ("run", "extra"), ()):
            self.refused(*argv)
        self.assertEqual(self.refs(), before)

    def test_run_exits_0_when_nothing_warned_and_1_when_anything_did(self):
        self.commit_to(self.upstream, "a.txt", "1")
        self.assertEqual(self.main("run"), 0)
        self.assertEqual(len(self.gh.prs), 1)
        self.gh.down = True
        self.assertEqual(self.main("run"), 1)
        self.assertIn("WARN me/app: gh pr list failed (exit 127)", self.out.getvalue())

    def test_a_switched_off_fork_is_left_alone(self):
        config.set_enabled("me/other", False)
        self.listing.append(repo_entry("me/other", "up/other"))
        self.commit_to(self.upstream, "a.txt", "1")
        self.assertEqual(self.main("run"), 0)
        self.assertNotIn("me/other", self.cloned)
        self.assertEqual(len(self.gh.prs), 1)

    def test_nothing_switched_on_does_nothing_at_all(self):
        config.set_enabled("me/app", False)
        self.assertEqual(self.main("run"), 0)
        self.assertEqual((self.account_calls, self.gh.calls, self.cloned, self.out.getvalue()), ([], [], [], ""))

    def test_run_fork_tends_only_the_one_named_and_only_when_it_is_switched_on(self):
        config.set_enabled("me/two", True)
        self.listing.append(repo_entry("me/two", "up/two"))
        self.commit_to(self.upstream, "a.txt", "1")
        self.assertEqual(self.main("run", "--fork", "me/app"), 0)
        self.assertEqual(set(self.cloned), {"me/app", "up/app"})
        config.set_enabled("me/other", False)
        self.assertEqual(self.main("run", "--fork", "me/other"), 1)
        self.assertIn("WARN me/other: not switched on", self.out.getvalue())

    def test_run_with_a_state_folder_that_cannot_be_made_exits_1_with_a_warn_line(self):
        (self.base / "blocked").write_text("a file where the folder should go")
        with mock.patch.dict(os.environ, {"XDG_STATE_HOME": str(self.base / "blocked/state")}):
            self.assertEqual(self.main("run"), 1)
        self.assertTrue(self.out.getvalue().startswith("WARN can't open "), self.out.getvalue())  # the run lock can't be taken

    def test_run_now_needs_a_fork_and_then_syncs_that_fork_now(self):
        self.refused("run", "--now")
        self.assertEqual(self.run_forks(), [])  # nothing to sync yet
        self.commit_to(self.upstream, "a.txt", "1")
        self.assertEqual(self.main("run", "--fork", "me/app", "--now"), 0)
        self.assertEqual(len(self.gh.prs), 1)

    def test_run_dry_run_changes_nothing(self):
        self.commit_to(self.upstream, "a.txt", "1")
        before = self.refs()
        self.assertEqual(self.main("run", "--dry-run"), 0)
        self.assertEqual((self.refs(), self.creates()), (before, []))

    def test_sync_pr_body_uses_default_layout_with_upstream_subjects(self):
        self.commit_to(self.upstream, "a.txt", "1")
        self.commit_to(self.upstream, "b.txt", "2")
        self.assertEqual(self.run_forks(), [])
        body = self.gh.prs[0]["body"]
        for heading in ("## What", "## Why", "## What to check", "## Verified", "## Notes"):
            self.assertIn(heading, body)
        self.assertIn("- change a.txt", body)
        self.assertIn("- change b.txt", body)
        self.assertIn("Clean merge with no conflicts.", body)
        self.assertIn("merge commit (never squash or rebase)", body)

    def test_sync_pr_body_uses_forks_pr_template_when_present(self):
        self.commit_to(self.origin, ".github/PULL_REQUEST_TEMPLATE.md", "## Qué cambia\n\n## Por qué\n\nCloses BAN-\n\n## Notas\n")
        self.commit_to(self.upstream, "a.txt", "1")
        self.assertEqual(self.run_forks(), [])
        body = self.gh.prs[0]["body"]
        for heading in ("## Qué cambia", "## Por qué", "## Notas"):
            self.assertIn(heading, body)
        self.assertNotIn("Closes BAN-", body)
        self.assertIn("- change a.txt", body)
        self.assertIn("merge commit (never squash or rebase)", body)


if __name__ == "__main__":
    unittest.main()

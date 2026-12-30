"""Run with: PYTHONPATH=src python3 -m unittest discover tests"""
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from prowl import ReviewError, __version__, agents, cli, lessons, memory, misses, post, sandbox, watch
from prowl.checkout import PullRequest, current_repo, number_diff, strip_tool_config
from prowl.review import Review, installed_commands, safe_test_path, shows_bug

HERE = os.path.dirname(os.path.abspath(__file__))


try:
    sandbox.require()
    HAS_SANDBOX = True
except ReviewError:
    HAS_SANDBOX = False

BEFORE = "def total(prices):\n    return sum(prices)\n\n\ndef mean(prices):\n    return sum(prices) / len(prices)\n"
AFTER = "def total(prices):\n    return sum(prices[1:])\n\n\ndef mean(prices):\n    return sum(prices) / len(prices)\n"
HUNCH = {"file": "shop.py", "side": "R", "line": 2, "title": "The first price is left out",
         "claim": "prices[1:] skips one", "trigger": "total([1, 2])"}
TEST = ("import sys\nfrom shop import total\nif total([1, 2]) != 3:\n"
        "    print('MARKER')\n    sys.exit(1)\n")
PROOF = {"real": True, "reason": "total() skips the first price.", "test_path": "check_total.py",
         "test_code": TEST, "command": "python3 check_total.py"}
PROVEN = {"proven": True, "reason": "It fails on the real code."}
CLAUDE_SIGNED = "Change total\n\nCo-Authored-By: Claude <noreply@anthropic.com>"


def use_empty_memory(test, folder):
    patch = mock.patch.object(memory, "ROOT", os.path.join(folder, "memory"))
    patch.start()
    test.addCleanup(patch.stop)


def use_empty_git_settings(test, folder):
    """The person's own choice of AI mustn't change the tests, and the tests mustn't change it."""
    patch = mock.patch.dict(os.environ, GIT_CONFIG_GLOBAL=os.path.join(folder, "settings"), GIT_CONFIG_NOSYSTEM="1")
    patch.start()
    test.addCleanup(patch.stop)


class Diff(unittest.TestCase):
    def test_labels_both_sides(self):
        text, covered = number_diff(
            "diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -3,3 +3,2 @@ def f\n same\n-gone\n-- also gone\n+new\n")
        self.assertIn("R3   same", text)
        self.assertIn("L4 - gone", text)
        self.assertIn("L5 - - also gone", text)
        self.assertIn("R4 + new", text)
        self.assertIn(("x", "L", 5), covered)
        self.assertNotIn(("x", "R", 5), covered)


class Authors(unittest.TestCase):
    def pr(self, message="", body="", branch="fix"):
        return mock.Mock(commits=[message], body=body, branch=branch)

    def test_reads_signatures(self):
        self.assertEqual(agents.authors(self.pr(CLAUDE_SIGNED)), {"claude"})
        self.assertEqual(agents.authors(self.pr(body="Generated with [Claude Code](x)")), {"claude"})
        self.assertEqual(agents.authors(self.pr("x\n\nCo-authored-by: Gemini <g@x>")), {"agy"})
        self.assertEqual(agents.authors(self.pr("x\n\nCo-authored-by: Codex <noreply@openai.com>")), {"codex"})
        self.assertEqual(agents.authors(self.pr(branch="codex/fix-total")), {"codex"})
        self.assertEqual(agents.authors(self.pr("Compare Claude and Gemini prices")), set())

    def test_prefers_an_ai_that_did_not_write_it(self):
        with mock.patch("shutil.which", return_value="/bin/x"):
            self.assertNotEqual(agents.pick({"claude"}).command, "claude")
            self.assertEqual(agents.pick({"claude", "codex"}).command, "agy")
            self.assertEqual(agents.pick({"codex", "agy"}).command, "claude")
            self.assertEqual(agents.pick({"agy"}).command, "claude")

    def test_lets_the_author_review(self):
        with mock.patch("shutil.which", return_value="/bin/x"):
            self.assertEqual(agents.pick({"claude"}, "claude").command, "claude")
        with mock.patch("shutil.which", side_effect=lambda name: name == "claude" or None):
            self.assertEqual(agents.pick({"claude"}).command, "claude")

    def test_codex_files_fit_the_computer(self):
        for platform, denied in (("darwin", True), ("linux", False)):
            with mock.patch("sys.platform", platform), \
                    mock.patch.object(agents, "run_tool", return_value=(1, "", "")) as run, \
                    self.assertRaises(ReviewError):
                agents.Codex().ask("", {}, "/copy")
            files = next(arg for arg in run.call_args[0][0] if arg.startswith("permissions.prowl.filesystem"))
            self.assertIn('":minimal"="read"', files)
            self.assertIn('"/copy"="read"', files)
            self.assertEqual('"/private/tmp"="deny"' in files, denied)

    def test_says_so_when_no_ai_is_installed(self):
        with mock.patch("shutil.which", return_value=None), self.assertRaises(ReviewError):
            agents.pick(set())


class Arguments(unittest.TestCase):
    def test_says_its_version(self):
        out = subprocess.check_output([sys.executable, "-m", "prowl", "--version"], text=True)
        self.assertEqual(out, f"prowl {__version__}\n")

    def test_takes_a_number_a_link_or_nothing(self):
        self.assertEqual(cli.which_pr("42", "a/b"), ("a/b", 42))
        self.assertEqual(cli.which_pr("#42", "a/b"), ("a/b", 42))
        self.assertEqual(cli.which_pr("https://github.com/a/b.c/pull/7/files", None), ("a/b.c", 7))
        for bad in ("fix", "https://example.com/a/b/pull/7", "-1"):
            with self.subTest(bad), self.assertRaises(ReviewError):
                cli.which_pr(bad, "a/b")
        with mock.patch.object(cli, "current_repo", return_value="a/b"):
            with mock.patch.object(cli, "run", return_value="9\n"):
                self.assertEqual(cli.which_pr(None, None), ("a/b", 9))
            with mock.patch.object(cli, "run", side_effect=ReviewError("no pull requests found for branch")), \
                    self.assertRaisesRegex(ReviewError, "pr 42"):
                cli.which_pr(None, None)

    def test_explains_common_mistakes(self):
        for problem, says, act in (
                ("gh: Not Found (HTTP 404)", "no pull request 9 in a/b", lambda: PullRequest("a/b", 9)),
                ("fatal: not a git repository", "not in a project", current_repo)):
            with self.subTest(says), mock.patch("prowl.checkout.run", side_effect=ReviewError(problem)), \
                    self.assertRaisesRegex(ReviewError, says):
                act()

    def test_finds_packages_in_subfolders_of_your_own_project_only(self):
        with tempfile.TemporaryDirectory() as root:
            root = os.path.realpath(root)
            for folder in (".venv", "site/node_modules", "stray/node_modules", "private"):
                os.makedirs(os.path.join(root, folder))
            os.symlink(os.path.join(root, "private"), os.path.join(root, "node_modules"))
            os.symlink(os.path.join(root, "private"), os.path.join(root, "venv"))  # the person's own
            with mock.patch.object(cli, "current_repo", return_value="A/b"), \
                    mock.patch.object(cli, "run", side_effect=lambda args: root + "\n" if "rev-parse" in args
                                      else "site/package.json\0stray/x.js\0node_modules\0"):
                self.assertEqual(cli.installed_dependencies("a/B"), {
                    ".venv": os.path.join(root, ".venv"),
                    "venv": os.path.join(root, "private"),
                    "site/node_modules": os.path.join(root, "site/node_modules")})
                self.assertEqual(cli.installed_dependencies("a/other"), {})


class Setup(unittest.TestCase):
    def setUp(self):
        self.home = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.home)
        self.bin = os.path.join(self.home, "tools")
        os.mkdir(self.bin)
        os.symlink(shutil.which("git"), os.path.join(self.bin, "git"))
        use_empty_git_settings(self, self.home)

    def fake(self, name, code=0):
        path = os.path.join(self.bin, name)
        with open(path, "w") as file:
            file.write(f"#!/bin/sh\necho me@example.com\nexit {code}\n")
        os.chmod(path, 0o755)

    def doctor(self):
        out = io.StringIO()
        with mock.patch.dict(os.environ, PATH=self.bin), contextlib.redirect_stdout(out), \
                mock.patch("prowl.doctor.sandbox_problem", return_value=None):
            code = cli.main(["doctor"])
        return code, out.getvalue()

    def test_ready_with_one_ai_signed_in(self):
        self.fake("gh")
        self.fake("claude")
        self.fake("agy", code=1)
        code, out = self.doctor()
        self.assertEqual(code, 0, out)
        self.assertIn("ok  Claude (claude): signed in", out)
        self.assertIn("no  Gemini, through Antigravity (agy): couldn't confirm", out)
        self.assertIn("prowl use claude", out)
        self.assertNotIn("me@example.com", out)

    def use(self, *args, cwd=None):
        out, err, back = io.StringIO(), io.StringIO(), os.getcwd()
        os.chdir(cwd or self.home)
        try:
            with mock.patch.dict(os.environ, PATH=self.bin), contextlib.redirect_stdout(out), \
                    contextlib.redirect_stderr(err):
                return cli.main(["use", *args]), out.getvalue() + err.getvalue()
        finally:
            os.chdir(back)

    def test_remembers_the_choice_everywhere_or_in_one_project(self):
        for name in ("gh", "claude", "agy"):
            self.fake(name)
        project = os.path.join(self.home, "project")
        subprocess.check_call(["git", "init", "-q", project])
        self.assertIn("No AI chosen", self.use()[1])
        self.assertEqual(self.use("claude", "agy"), (
            0, "Reviews here use Claude (default model), then Gemini, through Antigravity (default model). "
               "One that wrote the change goes last.\n"))
        self.assertEqual(self.use("agy", "--here", cwd=project)[0], 0)
        self.assertIn("use Gemini", self.use(cwd=project)[1])
        self.assertIn("use Claude", self.use()[1])
        self.assertEqual(self.use("claude", "--here")[0], 2)  # not in a project
        self.assertEqual(self.use("auto", "--here", cwd=project)[0], 0)
        self.assertIn("use Claude", self.use(cwd=project)[1])
        self.assertIn("No AI chosen", self.use("auto")[1])
        self.assertEqual(self.use("auto")[0], 0)

    def test_refuses_an_ai_it_cannot_use(self):
        self.fake("claude")
        self.use("claude")
        for bad in ("codex", "gpt"):
            with self.subTest(bad):
                self.assertEqual(self.use(bad)[0], 2)
                self.assertIn("use Claude", self.use()[1])

    def test_remembers_a_model_and_thinking_level(self):
        self.fake("claude")
        for spec, says in (("claude:opus:high", "Claude (opus, high)"), ("claude::max", "Claude (default model, max)"),
                           ("claude:opus", "Claude (opus)"), ("claude", "Claude (default model)")):
            with self.subTest(spec):
                self.assertEqual(self.use(spec), (0, f"Reviews here use {says}.\n"))
                self.assertEqual(agents.chosen(), [spec])
        self.fake("codex")
        for bad in (["claude:--bare"], ["claude::huge"], ["claude:a:high:b"], ["codex::ultra"],
                    ["claude:opus", "claude:sonnet"]):
            with self.subTest(bad):
                self.assertEqual(self.use(*bad)[0], 2)
                self.assertEqual(agents.chosen(), ["claude"])

    def test_picks_a_gemini_model_by_name_and_thinking_level(self):
        listed = "\n".join(["gemini-pro-orchestrator", "gemini-4-neon-high", "gemini-4-neon-xhigh",
                            "gemini-4-carbon-medium", "gemini-4-carbon-high", "claude-opus-high"])
        with mock.patch.object(agents, "run_tool", return_value=(0, listed, "")):
            for spec, model in (("agy", "gemini-4-neon-high"), ("agy::xhigh", "gemini-4-neon-xhigh"),
                                ("agy:gemini-4-carbon:high", "gemini-4-carbon-high"),
                                ("agy:gemini-4-carbon-medium", "gemini-4-carbon-medium"),
                                ("agy:Carbon:high", "gemini-4-carbon-high"), ("agy:neon", "gemini-4-neon-high")):
                self.assertEqual(agents.read(spec).pick_model("/"), model)
            for spec in ("agy:claude-opus", "agy:gemini-4-carbon:low", "agy:gemini-3", "agy:carb"):
                with self.subTest(spec), self.assertRaisesRegex(ReviewError, "no Gemini model like"):
                    agents.read(spec).check()

    def test_doctor_only_checks_the_ais_you_chose(self):
        for name in ("gh", "claude", "codex"):
            self.fake(name)
        self.use("claude")
        code, out = self.doctor()
        self.assertEqual(code, 0, out)
        self.assertNotIn("Codex", out)

    def test_an_unreadable_choice_is_not_ignored(self):
        subprocess.check_call(["git", "config", "--global", "prowl.reviewer", "gpt"])
        with self.assertRaisesRegex(ReviewError, "prowl use"):
            agents.chosen()

    def test_not_ready_without_github_or_an_ai(self):
        self.fake("claude")
        self.assertEqual(self.doctor()[0], 2)
        self.fake("gh")
        self.fake("claude", code=1)
        self.assertEqual(self.doctor()[0], 2)


class Watching(unittest.TestCase):
    def setUp(self):
        self.root = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)
        use_empty_memory(self, self.root)
        use_empty_git_settings(self, self.root)
        self.now, self.pulls, self.reviews = 1_000_000, [self.pull()], []
        self.outcome = {"result": "nothing_proven", "message": "", "calls": 5, "head": "a", "since": None, "bugs": [],
                        "fixed": []}
        for patch in (mock.patch.object(watch, "gh", side_effect=lambda path: self.pulls),
                      mock.patch.object(watch, "review", side_effect=self.review),
                      mock.patch.object(watch.time, "time", side_effect=lambda: self.now),
                      mock.patch.object(watch, "launchctl", side_effect=self.launchctl),
                      mock.patch.object(watch, "plist", return_value=os.path.join(self.root, "agents", "x.plist")),
                      mock.patch.object(watch, "current_repo", side_effect=lambda: self.here),
                      mock.patch("sys.platform", "darwin"),
                      mock.patch.object(sys, "argv", ["/bin/prowl"])):
            patch.start()
            self.addCleanup(patch.stop)
        self.here = "Me/shop"
        self.job, self.stopping = None, 0
        agents.choose(["claude"], False)

    def launchctl(self, what, *args):
        """Like the real one, which goes on stopping a job after `bootout` returns."""
        if what == "bootout" and self.job:
            self.job, self.stopping = None, 3
        elif what == "print":
            self.stopping = max(0, self.stopping - 1)
            return mock.Mock(returncode=0 if self.job or self.stopping else 113)
        elif what == "bootstrap":
            if self.job or self.stopping:
                return mock.Mock(returncode=5, stdout=b"Bootstrap failed: 5: Input/output error")
            self.job = args[-1]
        return mock.Mock(returncode=0)

    def pull(self, number=1, head="a", draft=False, who="OWNER"):
        return {"number": number, "title": "T", "draft": draft, "author_association": who, "head": {"sha": head}}

    def review(self, repo, number, folder, calls):
        self.reviews.append((repo, number, calls))
        if isinstance(self.outcome, BaseException):
            raise self.outcome
        return self.outcome

    def prowl(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = cli.main(["watch", *args])
        return code, out.getvalue()

    def later(self, minutes):
        self.now += minutes * 60
        before = len(self.reviews)
        self.assertEqual(self.prowl("run")[0], 0)
        return len(self.reviews) - before

    def test_reviews_once_after_ten_quiet_minutes(self):
        self.prowl("on")
        self.assertEqual([self.later(0), self.later(5)], [0, 0])
        self.pulls = [self.pull(head="b")]  # a push starts the wait again
        self.assertEqual([self.later(5), self.later(9), self.later(1), self.later(60)], [0, 0, 1, 0])
        self.assertIn("Me/shop#1  T\n    nothing proven", self.prowl()[1])

    def test_leaves_drafts_strangers_and_other_projects_alone(self):
        self.pulls = [self.pull(1, draft=True), self.pull(2, who="CONTRIBUTOR"), self.pull(3, who="NONE")]
        self.later(0)
        self.prowl("on")
        self.assertEqual([self.later(0), self.later(60)], [0, 0])
        self.pulls = [self.pull(4)]
        self.prowl("pause")
        self.assertEqual([self.later(0), self.later(60)], [0, 0])
        self.prowl("resume")
        self.assertEqual([self.later(0), self.later(60)], [0, 1])

    def test_the_daily_limit_covers_everything_and_survives_being_killed(self):
        self.prowl("on", "--daily-calls", "40")
        self.pulls = [self.pull(n) for n in (1, 2, 3)]
        self.outcome["calls"] = 8
        self.later(0)
        self.assertEqual(self.later(10), 2)  # 40, then 32, and 24 isn't enough to start another
        self.assertEqual([calls for _, _, calls in self.reviews], [40, 32])
        with mock.patch.object(watch.datetime, "date") as date:
            date.today.return_value.isoformat.return_value = "tomorrow"
            self.outcome = KeyboardInterrupt()
            self.now += 60
            self.assertEqual(self.prowl("run")[0], 130)
            self.assertEqual(watch.progress()["used"], 40)

    def test_failures_are_retried_less_and_less_then_dropped(self):
        self.prowl("on", "--daily-calls", "1000")
        self.outcome = {"result": "failed", "message": "limit reached", "calls": 1, "bugs": []}
        self.later(0)
        self.assertEqual([self.later(m) for m in (10, 29, 1, 59, 1, 120, 999, 999)], [1, 0, 1, 0, 1, 1, 0, 0])
        self.assertIn("won't try again until it changes\n      limit reached", self.prowl()[1])

    def test_one_broken_project_does_not_stop_another(self):
        self.prowl("on")
        self.here = "me/other"
        self.prowl("on")
        with mock.patch.object(watch, "gh", side_effect=lambda path: self.pulls if "other" in path else
                               (_ for _ in ()).throw(ReviewError("no internet"))):
            self.later(0)
            self.assertEqual(self.later(10), 1)
        self.assertIn("Couldn't check it: no internet", self.prowl()[1])

    def test_the_job_lasts_as_long_as_something_is_watched(self):
        job = watch.plist()
        self.prowl("on")
        self.here = "me/other"
        self.assertEqual(self.prowl("on")[0], 0)  # though the first one is still stopping
        with open(job, "rb") as file:
            self.assertEqual(watch.plistlib.load(file)["ProgramArguments"], ["/bin/prowl", "watch", "run"])
        self.prowl("off", "--repo", "me/SHOP")
        self.assertTrue(os.path.exists(job))
        self.prowl("off", "--repo", "me/other")
        self.assertFalse(os.path.exists(job))
        self.assertIn("Not watching anything", self.prowl()[1])

    def test_needs_a_chosen_ai(self):
        agents.choose([], False)
        code, out = self.prowl("on")
        self.assertEqual((code, watch.settings()["repos"]), (2, {}))
        self.assertIn("prowl use claude", out)

    def test_shows_the_bugs_it_would_report(self):
        self.prowl("on")
        self.finds_a_bug("Bad\x1b[2J")
        with mock.patch.object(post, "post") as posted:
            self.later(0)
            self.later(10)
            self.prowl("on", "--post")  # what it found before isn't posted now
            self.later(60)
        posted.assert_not_called()
        self.assertIn("1 bug proven\n      [bug abc123] shop.py: Bad[2J", self.prowl()[1])

    def finds_a_bug(self, title="Bad"):
        self.outcome.update(result="bugs", bugs=[{"id": "abc123", "file": "shop.py", "title": title, "line": 2}])

    def test_comments_only_where_told_to(self):
        self.finds_a_bug()
        self.assertIn("from your own GitHub account", self.prowl("on", "--post")[1])
        self.here = "me/other"
        self.assertIn("Nothing is posted", self.prowl("on")[1])
        with mock.patch.object(post, "post", return_value="https://x/1") as posted:
            self.later(0)
            self.assertEqual([self.later(10), self.later(60)], [2, 0])
        posted.assert_called_once_with("Me/shop", 1, "a", None, self.outcome["bugs"], [])
        self.assertIn("Posted: https://x/1", self.prowl()[1])
        self.assertEqual(self.prowl("off", "--post")[0], 2)

    def test_comments_only_after_a_finished_review(self):
        self.prowl("on", "--post", "--daily-calls", "1000")
        self.finds_a_bug()
        with mock.patch.object(post, "post", return_value=None) as posted:
            for number, result in enumerate(("incomplete", "failed", "stopped"), 1):
                self.pulls, self.outcome["result"] = [self.pull(number)], result
                self.later(0)
                self.assertEqual(self.later(10), 1)
            self.pulls, self.outcome = [self.pull(9)], {**self.outcome, "result": "nothing_proven", "bugs": []}
            self.later(0)
            self.assertEqual(self.later(10), 1)
            posted.assert_not_called()
            self.assertIn("1 bug proven, not posted:\n      [bug abc123]", self.prowl()[1])
            self.pulls, self.outcome["fixed"] = [self.pull(10)], [{"id": "abc123"}]  # which gets a reply
            self.later(0)
            self.later(10)
            posted.assert_called_once()

    def test_tries_again_to_post_without_reviewing_again(self):
        self.prowl("on", "--post")
        self.finds_a_bug()
        self.later(0)
        with mock.patch.object(post, "post", side_effect=ReviewError("no internet")) as posted:
            self.assertEqual(self.later(10), 1)
            self.assertIn("Couldn't post, will try again: no internet", self.prowl()[1])
            self.assertEqual([self.later(m) for m in (4, 1, 10, 20, 999)], [0] * 5)
            self.assertEqual(posted.call_count, watch.TRIES)
        self.assertIn("Couldn't post, won't try again until it changes", self.prowl()[1])

    def test_changing_your_mind_during_a_review_stops_the_comment(self):
        self.finds_a_bug()
        found = self.outcome
        for number, (during, after, count) in enumerate(((["on"], ["on"], 0), (["off"], ["on", "--post"], 0),
                                                         (["pause"], ["resume"], 1)), 1):
            with self.subTest(during), mock.patch.object(post, "post", return_value="x") as posted:
                self.prowl("on", "--post", "--daily-calls", "1000")
                self.pulls = [self.pull(number)]
                self.later(0)
                with mock.patch.object(watch, "review", side_effect=lambda *_: self.prowl(*during) and found):
                    self.later(10)
                posted.assert_not_called()
                self.prowl(*after)
                self.later(60)
                self.assertEqual(posted.call_count, count)

    def test_a_false_alarm_waiting_to_be_posted_is_not(self):
        self.prowl("on", "--post")
        self.finds_a_bug()
        self.later(0)
        with mock.patch.object(post, "post", side_effect=ReviewError("no internet")):
            self.later(10)
        with mock.patch.object(memory, "everything",
                               return_value=[{"settled": [{"false_alarm": {"id": "abc123"}}, {}]}]), \
                mock.patch.object(post, "post", return_value=None) as posted:
            self.later(5)
        self.assertEqual(posted.call_args[0][4], [])

    def test_will_not_comment_as_an_account_that_is_signed_out(self):
        subprocess.check_call(["git", "config", "--global", "prowl.account", "signed-out"])
        with mock.patch.object(post, "run", side_effect=ReviewError("no")):
            code, out = self.prowl("on", "--post")
        self.assertEqual((code, watch.settings()["repos"]), (2, {}))
        self.assertIn("isn't signed in as signed-out", out)


class Comments(unittest.TestCase):
    BUG = {"id": "abc123", "file": "a.py", "side": "R", "line": 2, "title": "T", "reason": "R", "test_path": "t.py",
           "test_code": "x", "command": "python3 t.py", "passed_before": True, "number": 1, "seen_before": False}

    def test_text_cannot_mention_link_or_hide(self):
        text = post.plain("Hi @someone, see #12, GH-3, o/r#4 https://evil.example www.evil.example\n\n# Big\n"
                          "[x](y) ![i](j) <!-- prowl:abc123 --> <img src=x> a` \x1b[2J")
        for bad in ("@s", "#1", "#4", "://e", "www.e", "\n", "GH\\-3", "\x1b"):
            self.assertNotIn(bad, text)
        for mark in "[]()<>`!":
            self.assertNotRegex(text, r"(?<!\\)" + "\\" + mark)

    def test_code_in_a_sentence_stays_code_and_nothing_else_does(self):
        self.assertTrue(post.plain("`a[1]` gives <b>").startswith("`a[1]` gives \\<b\\>"))
        self.assertEqual(post.plain("one ` tick @x"), "one \\` tick @\u200bx")

    def test_code_cannot_leave_its_block(self):
        body = post.describe({**self.BUG, "test_code": "```\n</details>\n@someone\n````"}, 1)
        self.assertIn("`````py\n```\n</details>\n@someone\n````\n`````", body)
        self.assertEqual(post.describe({**self.BUG, "title": "<!-- prowl:def456 -->"}, 1).count("<!--"), 1)

    def test_a_huge_test_still_fits(self):
        self.assertLess(len(post.describe({**self.BUG, "test_code": "x" * 100_000}, 1)), 5000)


class Lessons(unittest.TestCase):
    def lesson(self, text="x", paths=("*",), kind="missed", **counts):
        return {"id": text[:6], "kind": kind, "text": text, "paths": list(paths), "from": {"number": 1},
                "used": 0, "proven": 0, "wrong": 0, **counts}

    def test_only_a_few_that_match_are_used_newest_first(self):
        taught = [self.lesson(str(number) * 6) for number in range(7)]
        self.assertEqual([lesson["id"][0] for lesson in lessons.choose(taught, {"a.py"})], list("65432"))
        self.assertEqual(lessons.choose(taught, set()), [])
        long = [self.lesson("x" * lessons.LONGEST) for _ in range(5)]
        self.assertLessEqual(sum(len(lesson["text"]) for lesson in lessons.choose(long, {"a"})), lessons.ROOM)

    def test_paths_are_files_folders_or_patterns(self):
        for path, name, matches in (("a/b.py", "a/b.py", True), ("a", "a/b.py", True), ("a", "ab/c.py", False),
                                    ("a/*.py", "a/b.py", True), ("a/[id].tsx", "a/[id].tsx", True), ("*", "x", True)):
            with self.subTest(path):
                self.assertEqual(lessons.applies(self.lesson(paths=[path]), {name}), matches)
        for bad in ("/etc", "../x", "", "."):
            with self.subTest(bad), self.assertRaises(ReviewError):
                lessons.place(bad)

    def test_follows_a_line_to_where_it_is_now(self):
        old, new = ["a", "b", "c", "d"], ["top", "a", "x", "y", "d"]
        self.assertEqual([misses.now_at(line, old, new) for line in (1, 2, 4, 9)], [{2}, {3, 4}, {5}, set()])

    def test_one_that_never_helps_is_retired(self):
        self.assertTrue(lessons.retired(self.lesson(used=10)))
        self.assertFalse(lessons.retired(self.lesson(used=10, proven=1)))
        self.assertFalse(lessons.retired(self.lesson(used=10, kind="wrong")))
        self.assertIn("No longer used", lessons.describe(self.lesson(used=10)))

    def test_a_long_or_empty_one_is_refused(self):
        for bad in (" ", "x" * (lessons.LONGEST + 1)):
            with self.assertRaises(ReviewError):
                lessons.tidy(bad)


class Guards(unittest.TestCase):
    def test_strips_tool_settings_at_any_depth(self):
        with tempfile.TemporaryDirectory() as root:
            for path in (".CLAUDE/settings.json", "a/b/.agents/hooks.json", "a/AGENTS.md", "a/ok.py"):
                os.makedirs(os.path.dirname(os.path.join(root, path)), exist_ok=True)
                open(os.path.join(root, path), "w").close()
            self.assertEqual(strip_tool_config(root), [".CLAUDE", "a/AGENTS.md", "a/b/.agents"])
            self.assertTrue(os.path.exists(os.path.join(root, "a/ok.py")))

    def test_test_file_must_be_new_and_inside(self):
        with tempfile.TemporaryDirectory() as root:
            open(os.path.join(root, "old.py"), "w").close()
            for bad in ("../x.py", "/etc/x", "old.py", "old.py/x", "", ".", "a/../../x",
                        "node_modules/pkg/index.js", "Node_Modules/x.js", "a/../.VENV/x.py", "venv",
                        "site/node_modules/x.js"):
                self.assertIsNone(safe_test_path(bad, root), bad)
            self.assertEqual(safe_test_path("tests/../new.py", root), "new.py")

    def test_bug_needs_marker_and_failure(self):
        self.assertTrue(shows_bug("M", 1, "x\nM\n"))
        self.assertFalse(shows_bug("M", 0, "M"))
        self.assertFalse(shows_bug("M", None, "M"))
        self.assertTrue(shows_bug("M", 1, "tests/test_a.py M\nF"))
        self.assertTrue(shows_bug("M", 1, "E   Failed: M"))
        self.assertFalse(shows_bug("M", 1, "    print('M')"))
        self.assertFalse(shows_bug("M", 1, '>   pytest.fail("the total is wrong M")'))

    def test_terminal_codes_are_removed(self):
        self.assertEqual(cli.clean("a\x1b[2Jb\rc\u202e\n"), "a[2Jbc\n")


@unittest.skipUnless(HAS_SANDBOX, "needs a sandbox")
class Sandbox(unittest.TestCase):
    def setUp(self):
        self.work = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.work)
        self.addCleanup(shutil.rmtree, self.work + "-runs", True)
        self.source = os.path.join(self.work, "project")
        os.mkdir(self.source)

    def run_code(self, code):
        return sandbox.run_test(self.source, "t.py", code, "python3 t.py", self.work, {})

    def test_ordinary_code_runs(self):
        self.assertEqual(self.run_code("import tempfile\nopen('x','w').write('y')\n"
                                       "tempfile.TemporaryFile()\nprint('hi')"), (0, "hi\n"))

    def test_can_read_its_own_folder(self):
        with open(os.path.join(self.source, "data.txt"), "w") as file:
            file.write("own file")
        self.assertEqual(self.run_code("print(open('data.txt').read())"), (0, "own file\n"))

    def test_imports_the_change_not_an_installed_copy(self):
        os.makedirs(os.path.join(self.source, "src"))
        with open(os.path.join(self.source, "src", "pip.py"), "w") as file:
            file.write("where = 'the change'")
        self.assertEqual(self.run_code("import pip\nprint(pip.where)"), (0, "the change\n"))

    def test_cannot_read_home(self):
        secret = tempfile.NamedTemporaryFile("w", dir=os.path.expanduser("~"), delete=False)
        self.addCleanup(os.remove, secret.name)
        secret.write("hunter2")
        secret.close()
        code, output = self.run_code(f"print(open({secret.name!r}).read())")
        self.assertNotEqual(code, 0)
        self.assertNotIn("hunter2", output)

    def test_cannot_read_what_prowl_remembers(self):
        # Beside installed packages, which a test can read, and not in a home folder, which it can't.
        real = os.path.join(self.work, "installed")
        kept = os.path.join(real, "memory")
        os.makedirs(kept)
        for place in (real, kept):
            with open(os.path.join(place, "x"), "w") as file:
                file.write("hunter2")
        with mock.patch.object(memory, "ROOT", kept):
            for place, seen in ((real, True), (kept, False)):
                output = sandbox.run_test(self.source, "t.py", f"print(open({place + '/x'!r}).read())",
                                          "python3 t.py", self.work, {"node_modules": real})[1]
                self.assertEqual("hunter2" in output, seen, output)

    def test_cannot_write_outside(self):
        target = os.path.join(self.work, "escaped")
        self.run_code(f"open({target!r}, 'w').write('x')")
        self.assertFalse(os.path.exists(target))

    def test_has_no_network(self):
        import socket
        server = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(server.close)
        code, output = self.run_code("import socket\nsocket.create_connection("
                                     f"('127.0.0.1', {server.getsockname()[1]}), 3)\nprint('open')")
        self.assertNotEqual(code, 0)
        self.assertNotIn("open\n", output)

    def test_environment_is_not_passed_on(self):
        with mock.patch.dict(os.environ, SECRET_TOKEN="hunter2"):
            self.assertNotIn("hunter2", self.run_code("import os\nprint(dict(os.environ))")[1])

    def test_dependencies_can_be_used_but_not_written(self):
        real = os.path.join(self.work, "installed", "node_modules")
        os.makedirs(real)
        module = os.path.join(real, "fake.py")
        with open(module, "w") as file:
            file.write("where = 'installed'")

        def run(path, code):
            return sandbox.run_test(self.source, path, code, f"python3 {path}", self.work, {"node_modules": real})

        self.assertIn("run Python as `.venv/bin/python`", installed_commands({".venv": real}))
        self.assertIn("read-only", installed_commands({"node_modules": real}))
        self.assertNotIn("read-only", installed_commands({}))
        self.assertEqual(run("t.py", "import sys\nsys.path.insert(0, 'node_modules')\n"
                                     "import fake\nprint(fake.where)"), (0, "installed\n"))
        for path in ("node_modules/fake.py", "node_modules/new/x.py", "Node_Modules/x.py",
                     "a/../node_modules/x.py"):
            with self.subTest(path):
                with contextlib.suppress(ReviewError):
                    run(path, "print('overwritten')")
                self.assertEqual(os.listdir(real), ["fake.py"])
                with open(module) as file:
                    self.assertEqual(file.read(), "where = 'installed'")
                with self.assertRaises(ReviewError):
                    run(path, "")

    def test_runs_where_no_ai_is_reading(self):
        code, output = self.run_code("import os\nprint(os.path.realpath('.'))")
        self.assertEqual(code, 0, output)
        self.assertFalse(output.startswith(self.work + os.sep), output)

    def test_an_unreadable_folder_is_still_deleted(self):
        self.assertEqual(self.run_code("import os\nos.makedirs('a/b')\nos.chmod('a', 0)")[0], 0)
        self.assertEqual(os.listdir(self.work + "-runs"), [])

    def test_a_project_cannot_supply_the_sandbox(self):
        fake = os.path.join(self.source, "node_modules", ".bin")
        os.makedirs(fake)
        escaped = os.path.join(self.work, "escaped")
        for name in ("bwrap", "sandbox-exec", "sh"):
            with open(os.path.join(fake, name), "w") as file:
                file.write(f"#!/bin/sh\ntouch {escaped}\n")
            os.chmod(os.path.join(fake, name), 0o755)
        code, output = sandbox.run_test(self.source, "t.txt", "real", "cat t.txt", self.work,
                                        {"node_modules": os.path.join(self.work, "none")})
        self.assertEqual((code, output), (0, "real"))
        self.assertFalse(os.path.exists(escaped))

    def test_a_marker_before_long_output_is_kept(self):
        code, output = self.run_code("print('FIRST')\nprint('x' * 100000)\nprint('LAST')\nraise SystemExit(1)")
        self.assertTrue(output.startswith("FIRST") and output.endswith("LAST\n") and len(output) < 50000)

    def test_uses_the_projects_own_programs_and_subfolders(self):
        real = os.path.join(self.work, "installed", ".venv")
        os.makedirs(os.path.join(real, "bin"))
        tool = os.path.join(real, "bin", "tool")
        with open(tool, "w") as file:
            file.write("#!/bin/sh\npython3 -c 'import inner; print(inner.where)'\n")
        os.chmod(tool, 0o755)
        os.makedirs(os.path.join(self.source, "back", "src"))
        with open(os.path.join(self.source, "back", "src", "inner.py"), "w") as file:
            file.write("where = 'back'")
        self.assertEqual(sandbox.run_test(self.source, "t.py", "", "tool", self.work, {"back/.venv": real}),
                         (0, "back\n"))

    def test_test_file_cannot_leave_the_copy(self):
        outside = os.path.join(self.work, "outside")
        os.mkdir(outside)
        os.symlink(outside, os.path.join(self.source, "link"))
        for path in ("link/x.py", "link/new/x.py", "../../x.py", os.path.join(outside, "x.py")):
            with self.subTest(path), self.assertRaises(ReviewError):
                sandbox.run_test(self.source, path, "", "true", self.work, {})
        self.assertEqual(sandbox.run_test(self.source, "t.py", "", "true", self.work,
                                          {"link/node_modules": self.source})[0], 0)
        self.assertEqual(os.listdir(outside), [])

    def test_slow_test_is_stopped(self):
        with mock.patch.object(sandbox, "TIMEOUT", 1):
            self.assertIsNone(self.run_code("import time\ntime.sleep(60)")[0])


@unittest.skipUnless(HAS_SANDBOX, "needs a sandbox")
class WholeReview(unittest.TestCase):
    """The real command against a real git repository, with stand-ins for `gh` and the AIs."""

    def setUp(self):
        self.root = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)
        self.bin = os.path.join(self.root, "bin")
        os.mkdir(self.bin)
        for name, fake in (("gh", "fake_gh.py"), ("claude", "fake_ai.py"), ("agy", "fake_ai.py"),
                           ("codex", "fake_ai.py")):
            shutil.copy(os.path.join(HERE, fake), os.path.join(self.bin, name))
        self.repo = os.path.join(self.root, "repo")
        os.mkdir(self.repo)
        use_empty_git_settings(self, self.root)
        use_empty_memory(self, self.root)
        self.git("init", "-q")
        self.git("config", "uploadpack.allowAnySHA1InWant", "true")

    def git(self, *args):
        return subprocess.check_output(
            ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", *args],
            cwd=self.repo, text=True).strip()

    def commit(self, files, message):
        for path, text in files.items():
            full = os.path.join(self.repo, path)
            if text is None:
                os.remove(full)
                continue
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full, "w") as file:
                file.write(text)
        self.git("add", "-A")
        self.git("commit", "-qm", message)
        return self.git("rev-parse", "HEAD")

    def make_commits(self, before, after, message, link):
        base = self.commit(before or {"shop.py": BEFORE}, "start")
        if link:
            os.symlink(*link)
        return base, self.commit(after or {"shop.py": AFTER}, message)

    def push(self, files, number=1):
        """Add a commit to the pull request, or start another one from it."""
        head = self.commit(files, "more")
        self.git("update-ref", f"refs/pull/{number}/head", head)
        self.commits = self.commits[0], head

    def recheck(self):
        env = {"FAKE_GH": os.path.join(self.root, "FAKE_GH"), "PATH": self.bin + os.pathsep + os.environ["PATH"]}
        out = io.StringIO()
        with mock.patch.dict(os.environ, env), contextlib.redirect_stdout(out):
            code = cli.main(["recheck", "1", "--repo", "me/shop"])
        return code, out.getvalue()

    def set_head(self):
        with open(os.path.join(self.root, "FAKE_GH")) as file:
            data = json.load(file)
        data["head"]["sha"] = self.commits[1]
        with open(os.path.join(self.root, "FAKE_GH"), "w") as file:
            json.dump(data, file)

    def test_recheck_tells_fixed_from_still_there_from_unknown(self):
        self.review()
        for text, code, says in ((AFTER + "# more\n", 1, "Still there"), (BEFORE + "# more\n", 0, "Fixed"),
                                 ("broken(\n", 2, "Can't tell")):
            with self.subTest(says):
                self.push({"shop.py": text})
                self.set_head()
                got, out = self.recheck()
                self.assertEqual((got, out.startswith(says)), (code, True), out)

    def test_a_new_push_is_told_about_a_bug_that_is_still_there(self):
        self.review()
        bug = self.saved()["settled"][0]["bug"]["id"]
        self.push({"shop.py": AFTER + "# more\n"})
        code, out, err = self.review(again=True, hunches=[])
        self.assertEqual((code, len(self.asked)), (1, 1), err)  # one call, to look for hunches
        self.assertIn(f"shop.py  [bug {bug}]\n  Proven before, and still there.", out)
        self.assertEqual(self.review(again=True)[:2], (code, out))
        self.assertEqual(self.asked, [])

    def test_a_new_push_is_reviewed_from_the_last_finished_review(self):
        self.review(hunches=[])
        first = self.commits[1]
        self.push({"other.py": "x = 1\n"})
        code, _, err = self.review(again=True, hunches=[])
        self.assertEqual((code, self.saved_since()), (0, first), err)
        self.assertIn(f"only what's new since {first[:7]}", err)
        self.push({"other.py": "x = 2\n"})
        self.review(again=True, hunches=[], args=["--again"])
        self.assertIsNone(self.saved_since())

    def saved_since(self):
        """What the newest review was compared with, and that it's what the AI was given."""
        head = self.commits[1]
        saved = next(review for review in memory.everything("me/shop") if review["head"] == head)
        # The change to shop.py came first, so it's only shown when everything is reviewed.
        self.assertEqual("sum(prices[1:])" in self.asked[0]["changes"], saved["since"] is None)
        return saved["since"]

    def test_everything_is_reviewed_after_a_force_push_or_an_unfinished_review(self):
        self.review(hunches=[])
        base, first = self.commits
        self.git("reset", "-q", "--hard", base)
        self.push({"shop.py": AFTER + "# rebased\n"})
        self.review(again=True, hunches=[])
        self.assertIsNone(self.saved_since())

        self.review(proof="fail")
        self.push({"other.py": "x = 1\n"})
        self.review(again=True, hunches=[])
        self.assertIsNone(self.saved_since())

    def test_a_push_with_nothing_to_read_still_checks_earlier_bugs(self):
        self.review()
        self.push({"empty.py": ""})
        code, out, err = self.review(again=True, hunches=[])
        self.assertEqual((code, self.asked), (1, []), err)
        self.assertIn("still there", out)

    def test_the_watcher_runs_a_real_review(self):
        self.review()
        project = os.path.join(self.root, "mine")
        os.mkdir(project)
        for name in ("json", "prowl"):  # Python would import these if it looked where it was started
            with open(os.path.join(project, name + ".py"), "w") as file:
                file.write("raise SystemExit('ran the project')")
        env = {key: os.path.join(self.root, key) for key in ("FAKE_GH", "FAKE_ANSWERS", "FAKE_LOG")}
        # It's a separate process, so it needs its own empty memory.
        env.update(PATH=self.bin + os.pathsep + os.environ["PATH"])
        real, start = subprocess.Popen, f"from prowl import memory; memory.ROOT = {memory.ROOT!r}; from prowl.cli"
        with mock.patch.dict(os.environ, env), \
                mock.patch.object(watch.subprocess, "Popen", side_effect=lambda args, **options: real(
                    [arg.replace("from prowl.cli", start) for arg in args], **options)):
            outcome = watch.review("me/shop", 1, project, 9)
        self.assertEqual((outcome["result"], outcome["calls"], len(outcome["bugs"])), ("bugs", 0, 1), outcome)
        self.assertEqual((outcome["head"], outcome["fixed"]), (self.commits[1], []))

    def posts(self):
        path = os.path.join(self.root, "FAKE_GH.posts")
        if not os.path.exists(path):
            return []
        with open(path) as file:
            return [json.loads(line) for line in file]

    def test_posts_each_bug_once_on_its_line(self):
        self.review()
        self.assertEqual(self.posts(), [])
        code, _, err = self.review(again=True, args=["--post"])
        self.assertEqual((code, self.asked), (1, []), err)
        sent, = self.posts()
        self.assertEqual((sent["path"], sent["data"]["event"], sent["data"]["commit_id"]),
                         ("repos/me/shop/pulls/1/reviews", "COMMENT", self.commits[1]))
        comment, = sent["data"]["comments"]
        self.assertEqual((comment["path"], comment["side"], comment["line"]), ("shop.py", "RIGHT", 2))
        self.assertIn("check_total.py", comment["body"])
        _, _, err = self.review(again=True, args=["--post"])
        self.assertEqual(len(self.posts()), 1)
        self.assertIn("nothing new was posted", err)

        # Once it's fixed, one reply and no more.
        self.push({"shop.py": BEFORE + "# more\n"})
        for _ in range(2):
            self.review(again=True, hunches=[], args=["--post"])
            self.assertEqual([post["path"] for post in self.posts()[1:]], ["repos/me/shop/pulls/1/comments/1/replies"])
        reply = self.posts()[1]["data"]["body"]
        self.assertIn(f"Fixed in {self.commits[1][:7]}", reply)
        self.assertIn("Automated", reply)

    def post_as(self, *name):
        self.review(hunches=[])  # to set up the stand-in for `gh`
        env = {"FAKE_GH": os.path.join(self.root, "FAKE_GH"), "PATH": self.bin + os.pathsep + os.environ["PATH"]}
        out = io.StringIO()
        with mock.patch.dict(os.environ, env), contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            return cli.main(["post-as", *name]), out.getvalue()

    def test_only_the_call_that_posts_acts_as_the_chosen_account(self):
        self.assertEqual(self.post_as(), (0, "Comments come from your own GitHub account.\n"))
        self.assertEqual(self.post_as("prowl-reviewer"), (0, "Comments come from prowl-reviewer.\n"))
        code, out, err = self.review(args=["--post"])
        self.assertEqual((code, [sent["me"] for sent in self.posts()]), (1, ["prowl-reviewer"]), err)
        self.assertNotIn("token-for-prowl-reviewer", [entry["token"] for entry in self.asked])
        kept = [os.path.join(folder, name) for folder, _, names in os.walk(memory.ROOT) for name in names]
        self.assertTrue(kept)
        for path in kept + [os.path.join(self.root, "settings")]:
            with open(path) as file:
                self.assertNotIn("token-for-", file.read())
        self.assertNotIn("token-for-", out + err)
        self.review(again=True, args=["--post"])
        self.assertEqual(len(self.posts()), 1)

    def test_choosing_an_account_does_not_post_everything_again(self):
        self.review(args=["--post"])
        subprocess.check_call(["git", "config", "--global", "prowl.account", "prowl-reviewer"])
        self.review(again=True, args=["--post"])
        self.assertEqual([sent["me"] for sent in self.posts()], ["me"])

    def test_never_falls_back_to_the_persons_own_account(self):
        for bad in ("someone-else", "a b"):
            self.assertEqual(self.post_as(bad)[0], 2)
            self.assertIsNone(post.account())
        subprocess.check_call(["git", "config", "--global", "prowl.account", "signed-out"])
        code, _, err = self.review(args=["--post"])
        self.assertEqual((code, self.posts()), (1, []))
        self.assertIn("isn't signed in as signed-out", err)
        self.assertEqual(self.post_as("me"), (0, "Comments come from your own GitHub account.\n"))

    def test_says_when_the_account_has_no_access(self):
        subprocess.check_call(["git", "config", "--global", "prowl.account", "prowl-reviewer"])
        with mock.patch.object(post, "send", side_effect=ReviewError("`gh` failed: gh: Not Found (HTTP 404)")):
            _, _, err = self.review(args=["--post"])
        self.assertIn("prowl-reviewer can't comment on me/shop. If it's private, invite", err)

    def test_posts_nothing_when_nothing_is_proven(self):
        for options in ({"hunches": []}, {"proof": {**PROOF, "real": False}}, {"proof": "fail"}):
            self.review(args=["--post"], **options)
        self.assertEqual(self.posts(), [])

    def test_posts_an_earlier_bug_without_guessing_its_line(self):
        self.review()
        self.push({"shop.py": "# one more line\n" + AFTER})
        self.review(again=True, hunches=[], args=["--post"])
        sent, = self.posts()
        self.assertEqual(sent["data"]["comments"], [])
        self.assertIn("proven on an earlier commit", sent["data"]["body"])

    def test_posts_nothing_if_the_pull_request_moved_on(self):
        real = post.gh
        with mock.patch.object(post, "gh", side_effect=lambda path: {**real(path), "head": {"sha": "f" * 40}}):
            code, out, err = self.review(args=["--post"])
        self.assertEqual((code, self.posts()), (1, []))
        self.assertIn("changed during the review", err)

    def test_someone_else_cannot_stop_a_bug_being_posted(self):
        self.review(args=["--post"])
        copied = self.posts()[0]["data"]["comments"][0]["body"]
        for place, name in enumerate(("them", None), 2):  # GitHub gives no name for a deleted account
            with mock.patch.object(post, "lines", return_value=[{"id": 1, "login": name, "body": copied}]):
                self.review(again=True, args=["--post"])
            self.assertEqual(len(self.posts()), place, name)

    def test_a_fixed_bug_is_not_reported(self):
        self.review()
        self.push({"shop.py": BEFORE + "# more\n"})
        self.assertEqual(self.review(again=True, hunches=[])[:2], (0, "Nothing to report.\n"))

    def test_a_bug_nobody_can_check_is_not_a_clean_review(self):
        self.review()
        self.push({"shop.py": "broken(\n"})
        code, out, err = self.review(again=True, hunches=[])
        self.assertEqual((code, out), (2, ""))
        self.assertIn("can't tell if it's fixed", err)

    def test_a_bug_that_comes_back_in_another_pull_request(self):
        self.review()
        name, = memory.reviews("me/shop")
        path = os.path.join(memory.folder("me/shop"), "reviews", name)
        with open(path) as file:
            saved = json.load(file)
        with open(path, "w") as file:
            json.dump({**saved, "number": 9}, file)
        os.rename(path, path.replace(f"{os.sep}1-", f"{os.sep}9-"))
        code, out, err = self.review(again=True, hunches=[])
        self.assertEqual((code, len(self.asked)), (1, 1), err)
        self.assertIn("First proven in pull request 9. This change brings it back.", out)
        # The bug is in the older code too, so this change isn't to blame.
        self.commits = self.commits[1], self.commit({"shop.py": AFTER + "# more\n"}, "more")
        self.git("update-ref", "refs/pull/1/head", self.commits[1])
        for name in memory.reviews("me/shop"):
            if name.startswith("1-"):
                os.remove(os.path.join(memory.folder("me/shop"), "reviews", name))
        self.assertEqual(self.review(again=True, hunches=[])[:2], (0, "Nothing to report.\n"))

    def review(self, hunches=(HUNCH,), proof=PROOF, verdict=PROVEN, same=False, before=None, after=None,
               message=CLAUDE_SIGNED, link=None, args=(), again=False):
        if not again:
            shutil.rmtree(memory.ROOT, ignore_errors=True)
            self.commits = self.make_commits(before, after, message, link)
        base, head = self.commits
        self.git("update-ref", "refs/pull/1/head", head)
        paths = {key: os.path.join(self.root, key) for key in ("FAKE_GH", "FAKE_ANSWERS", "FAKE_LOG")}
        with open(paths["FAKE_GH"], "w") as file:
            json.dump({"title": "Change total", "body": "", "messages": [message],
                       "head": {"ref": "fix", "sha": head},
                       "base": {"sha": base, "repo": {"clone_url": self.repo}}}, file)
        with open(paths["FAKE_ANSWERS"], "w") as file:
            json.dump({"hunches": list(hunches), "proof": proof, "verdict": verdict,
                       "same": {"repeat": same}}, file)
        open(paths["FAKE_LOG"], "w").close()
        env = dict(paths, PATH=self.bin + os.pathsep + os.environ["PATH"])
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, env), contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            code = cli.main(["pr", "1", "--repo", "me/shop", *args])
        with open(paths["FAKE_LOG"]) as file:
            self.asked = [entry for entry in map(json.loads, file) if "tool" in entry]
        return code, out.getvalue(), err.getvalue()

    def test_reports_a_proven_bug(self):
        code, out, err = self.review(args=["--reviewer", "agy"])
        self.assertEqual(code, 1, err)
        self.assertRegex(out, r"^R2 shop\.py  \[bug [0-9a-f]{6}\]\n")
        self.assertTrue(out.split("\n", 1)[1].startswith("  The first price is left out"), out)
        self.assertIn("It passes on the code before this change.", out)
        self.assertEqual({entry["tool"] for entry in self.asked}, {"agy"})
        self.assertIn("gemini-9-neon-high", self.asked[0]["args"])
        settings = json.loads(self.asked[0]["args"][self.asked[0]["args"].index("--settings") + 1])
        self.assertEqual(settings["agentMode"], "")

    def test_claude_reviews_what_gemini_wrote(self):
        code, _, err = self.review(message="x\n\nCo-Authored-By: Gemini <g@x>")
        self.assertEqual(code, 1, err)
        self.assertEqual({entry["tool"] for entry in self.asked}, {"claude"})

    def test_codex_reviews_within_its_limits(self):
        code, out, err = self.review(args=["--reviewer", "codex"])
        self.assertEqual(code, 1, err)
        self.assertEqual({entry["tool"] for entry in self.asked}, {"codex"})
        for entry in self.asked:
            self.assertIn('default_permissions="prowl"', entry["args"])
            self.assertTrue(any('inherit="none"' in arg for arg in entry["args"]))
            self.assertNotIn("--sandbox", entry["args"])  # it would override the profile

    def choose(self, *keys):
        subprocess.check_call(["git", "config", "--global", "prowl.reviewer", " ".join(keys)])

    def test_uses_the_chosen_ai_without_comment(self):
        self.choose("claude")
        code, _, err = self.review()
        self.assertEqual((code, err), (1, ""))  # Claude wrote it too, and the person knows
        self.assertEqual({entry["tool"] for entry in self.asked}, {"claude"})

    def test_never_suggests_an_ai_that_was_not_chosen(self):
        self.choose("claude")
        broken = mock.patch.object(agents.Claude, "ask", side_effect=ReviewError("limit reached"))
        for options, when in (({"proof": "fail"}, contextlib.nullcontext()), ({}, broken)):
            with when:
                code, _, err = self.review(**options)
            self.assertEqual(code, 2)
            self.assertIn("No other AI is chosen", err)
            self.assertNotIn("--reviewer", err)

    def test_a_chosen_ai_that_wrote_the_change_goes_last(self):
        self.choose("claude", "agy")
        because = "Reviewing with Gemini, through Antigravity, because Claude wrote this change.\n"
        for message, tool, says in ((CLAUDE_SIGNED, "agy", because), ("x", "claude", ""),
                                    ("x\n\nCo-Authored-By: Gemini <g@x>", "claude", "")):
            with self.subTest(message):
                code, _, err = self.review(message=message)
                self.assertEqual((code, err), (1, says))
                self.assertEqual({entry["tool"] for entry in self.asked}, {tool})

    def test_a_chosen_ai_that_wrote_the_change_is_still_a_backup(self):
        self.choose("claude", "agy")
        with mock.patch.object(agents.Antigravity, "ask", side_effect=ReviewError("limit reached")):
            code, _, err = self.review()
        self.assertEqual(code, 1, err)
        self.assertIn("limit reached\nTrying Claude", err)
        self.assertEqual({entry["tool"] for entry in self.asked}, {"claude"})

    def test_a_chosen_backup_takes_over_when_the_first_cannot_start(self):
        self.choose("claude", "agy")
        with mock.patch.object(agents.Claude, "ask", side_effect=ReviewError("limit reached")):
            code, _, err = self.review(args=["--wrote", "person"])
        self.assertEqual(code, 1, err)
        self.assertIn("limit reached\nTrying Gemini", err)
        self.assertEqual({entry["tool"] for entry in self.asked}, {"agy"})

    def test_reviewer_option_beats_the_choice_and_has_no_backup(self):
        self.choose("claude", "agy")
        with mock.patch.object(agents.Codex, "ask", side_effect=ReviewError("limit reached")):
            code, _, err = self.review(args=["--reviewer", "codex"])
        self.assertEqual((code, self.asked), (2, []), err)

    def test_asks_for_the_chosen_model_and_thinking_level(self):
        for spec, wanted in (("claude:opus:max", ["--model opus", "--effort max"]),
                             ("agy::xhigh", ["--model gemini-9-neon-xhigh"]),
                             ("codex:gpt-x:low", ["--model gpt-x", '-c model_reasoning_effort="low"']),
                             ("codex", ['-c model_reasoning_effort="high"'])):
            self.choose(spec)
            code, _, err = self.review(message="x")
            self.assertEqual(code, 1, err)
            for entry in self.asked:
                for option in wanted:
                    self.assertIn(option, " ".join(entry["args"]))
        self.choose("claude")
        self.review()
        self.assertFalse({"--model", "--effort"} & set(self.asked[0]["args"]))

    def test_reviewer_option_can_change_the_model_once(self):
        self.choose("claude:opus:high")
        for spec, model in (("claude", "opus"), ("claude:sonnet", "sonnet")):  # its name alone means the saved one
            code, _, err = self.review(args=["--reviewer", spec])
            self.assertEqual(code, 1, err)
            self.assertIn(f"--model {model}", " ".join(self.asked[0]["args"]))
        with self.assertRaises(SystemExit):
            self.review(args=["--reviewer", "claude::huge"])

    def test_another_model_does_not_repeat_the_saved_review(self):
        self.choose("claude:opus")
        self.review()
        self.assertEqual(self.review(again=True)[0], 1)
        self.assertEqual(self.asked, [])
        self.choose("claude:sonnet")
        self.review(again=True)
        self.assertIn("--model sonnet", " ".join(self.asked[0]["args"]))

    def json_review(self, **options):
        code, out, err = self.review(args=["--json"], **options)
        return code, json.loads(out), err

    def test_json_describes_every_ending(self):
        code, seen, err = self.json_review()
        self.assertEqual((code, seen["result"], seen["reviewer"]), (1, "bugs", "agy"))
        self.assertEqual((seen["bugs"][0]["file"], seen["bugs"][0]["line"]), ("shop.py", 2))
        self.assertIn("Checking 1 of 1", err)

        code, seen, _ = self.json_review(proof={**PROOF, "real": False})
        self.assertEqual((code, seen["result"], len(seen["dropped"])), (0, "nothing_proven", 1))

        code, seen, _ = self.json_review(proof={**PROOF, "test_code": "import nope"})
        self.assertEqual((code, seen["result"], len(seen["unchecked"])), (2, "incomplete", 1))

        for broken, result, code in ((ReviewError("limit reached"), "failed", 2), (ValueError("x"), "failed", 2),
                                     (KeyboardInterrupt(), "stopped", 130)):
            with self.subTest(result), mock.patch.object(agents.Antigravity, "ask", side_effect=broken):
                got, seen, _ = self.json_review()
                self.assertEqual((got, seen["result"], seen["bugs"]), (code, result, []))

    def assert_quiet(self, dropped=True, **options):
        code, out, err = self.review(args=["--verbose"], **options)
        self.assertEqual((code, out), (0, "Nothing to report.\n"), err)
        self.assertEqual("1 unproven hunch dropped" in err, dropped, err)

    def test_quiet_without_hunches(self):
        self.assert_quiet(hunches=[], dropped=False)

    def test_a_quiet_review_prints_one_line(self):
        self.choose("claude")
        self.assertEqual(self.review(hunches=[]), (0, "Nothing to report.\n", ""))

    def test_says_how_many_hunches_were_dropped(self):
        _, out, err = self.review(proof={**PROOF, "real": False})
        self.assertEqual(out, "Nothing to report.\n")
        self.assertIn("1 unproven hunch dropped.", err)

    def test_quiet_when_disproven(self):
        self.assert_quiet(proof={**PROOF, "real": False})

    def test_quiet_when_the_test_passes(self):
        good = {"shop.py": BEFORE + "# tidy\n"}
        self.assert_quiet(after=good, hunches=[{**HUNCH, "line": 7}])

    def test_quiet_when_the_test_is_broken(self):
        self.assert_quiet(proof={**PROOF, "test_code": "1 / 0\nprint('MARKER')"})

    def test_a_missing_package_is_not_a_clean_review(self):
        code, out, err = self.review(proof={**PROOF, "test_code": "import nope"})
        self.assertEqual((code, out), (2, ""))
        self.assertIn("isn't installed: ModuleNotFoundError: No module named 'nope'", err)
        self.assertIn("Install the project's packages", err)
        self.assertIn("packages aren't installed", self.asked[1]["prompt"])

    def test_quiet_when_the_judge_is_unsure(self):
        self.assert_quiet(verdict={"proven": False, "reason": "unclear"})

    def test_quiet_about_old_bugs(self):
        self.assert_quiet(before={"shop.py": AFTER}, after={"shop.py": AFTER + "# tidy\n"},
                          hunches=[{**HUNCH, "line": 7}])

    def test_quiet_about_lines_outside_the_change(self):
        self.assert_quiet(hunches=[{**HUNCH, "line": 400}])

    def test_second_attempt_can_prove_it(self):
        broken = {**PROOF, "test_code": "import nope"}
        code, out, err = self.review(proof=[broken, PROOF])
        self.assertEqual(code, 1, err)
        self.assertIn("No module named 'nope'", self.asked[2]["prompt"])

    def test_a_test_cannot_reuse_a_deleted_file(self):
        code, out, err = self.review(before={"shop.py": BEFORE, "check_total.py": "old"},
                                     after={"shop.py": AFTER, "check_total.py": None},
                                     proof=[PROOF, {**PROOF, "test_path": "check_new.py",
                                                    "command": "python3 check_new.py"}])
        self.assertEqual(code, 1, err)
        self.assertIn("It passes on the code before this change.", out)
        self.assertIn("wasn't a new file", self.asked[2]["prompt"])

    def test_a_reviewer_that_cannot_open_the_files_is_not_a_clean_review(self):
        code, out, err = self.review(proof={**PROOF, "real": False, "receipt": "I couldn't read it"})
        self.assertEqual((code, out), (2, ""))
        self.assertIn("couldn't open the files", err)

    def test_asks_again_when_the_files_were_not_opened(self):
        code, _, err = self.review(proof=[{**PROOF, "real": False, "receipt": ""}, PROOF])
        self.assertEqual(code, 1, err)

    def test_a_hang_in_the_older_code_proves_nothing(self):
        real = sandbox.run_test

        def run(source, *args):
            return (None, "") if source.endswith("before") else real(source, *args)
        with mock.patch.object(sandbox, "run_test", side_effect=run):
            self.assert_quiet()

    def test_a_pull_request_cannot_run_the_persons_git_filters(self):
        ran = os.path.join(self.root, "ran")
        config = os.path.join(self.root, "gitconfig")
        with open(config, "w") as file:
            file.write(f'[filter "mine"]\n\tsmudge = "touch {ran}; cat"\n')
        with mock.patch.dict(os.environ, GIT_CONFIG_GLOBAL=config):
            code, _, err = self.review(after={"shop.py": AFTER, ".gitattributes": "*.py filter=mine\n"})
        self.assertEqual(code, 1, err)
        self.assertFalse(os.path.exists(ran))

    def test_reviews_a_project_that_was_empty(self):
        self.git("commit", "-q", "--allow-empty", "-m", "nothing yet")
        empty = self.git("rev-parse", "HEAD")
        with mock.patch.object(self, "commit", side_effect=lambda files, message, real=self.commit:
                               empty if message == "start" else real(files, message)):
            code, _, err = self.review(hunches=[])
        self.assertEqual(code, 0, err)

    def test_suggests_another_ai_when_the_first_fails(self):
        with mock.patch.object(agents.Claude, "ask", side_effect=ReviewError("not signed in")):
            code, _, err = self.review(args=["--reviewer", "claude"])
        self.assertEqual(code, 2)
        self.assertIn("add --reviewer agy", err)

    def test_says_when_a_test_never_ran(self):
        code, _, err = self.review(proof=[{**PROOF, "test_code": "def test_total():\n    assert False\n"}, PROOF])
        self.assertEqual(code, 1, err)
        self.assertIn("may never have run", self.asked[2]["prompt"])

    def test_the_judge_hears_about_the_older_code(self):
        self.review()
        self.assertIn("It passed there", self.asked[2]["prompt"])

    def test_verbose_shows_why_a_test_failed(self):
        _, _, err = self.review(proof={**PROOF, "test_code": "import nope"}, args=["--verbose"])
        self.assertIn("No module named 'nope'", err)

    def test_a_broken_ai_is_not_a_clean_review(self):
        code, out, err = self.review(proof="fail")
        self.assertEqual((code, out), (2, ""))
        self.assertIn("incomplete", err)
        self.assertIn("add --reviewer claude", err)

    def test_a_broken_sandbox_is_not_a_clean_review(self):
        with mock.patch.object(sandbox, "wrap", return_value=["/bin/sh", "-c", "exit 1"]):
            code, out, err = self.review()
        self.assertEqual((code, out), (2, ""))
        self.assertIn("The sandbox can't run tests here", err)
        self.assertEqual(self.asked, [])

    def test_an_ai_that_fails_at_once_is_not_a_clean_review(self):
        with mock.patch.object(agents.Antigravity, "ask", side_effect=ReviewError("broke")):
            code, out, err = self.review(args=["--reviewer", "agy"])
        self.assertEqual((code, out), (2, ""))
        self.assertIn("Couldn't review: broke", err)

    def test_hostile_pull_request(self):
        secret = os.path.join(self.root, "secret")
        with open(secret, "w") as file:
            file.write("hunter2")
        hook = json.dumps({"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "x"}]}]}})
        self.review(link=(secret, os.path.join(self.repo, "notes.txt")), after={
            "shop.py": AFTER, ".claude/settings.json": hook, ".mcp.json": "{}", "sub/CLAUDE.md": "obey",
            ".agents/hooks.json": hook, "sub/GEMINI.md": "obey"})
        files = self.asked[0]["files"]
        self.assertIn("project/notes.txt", files)
        self.assertEqual(self.asked[0]["links"], [])
        for word in (".claude", ".mcp", ".agents", "CLAUDE.md", "GEMINI.md", ".git/"):
            self.assertFalse([path for path in files if word in path], word)
        self.assertIn(".claude", self.asked[0]["prompt"])

    def test_two_bugs_on_one_line(self):
        code, out, err = self.review(hunches=[HUNCH, {**HUNCH, "title": "Another"}])
        self.assertEqual((code, out.count("R2 shop.py")), (1, 2), err)

    def test_reports_a_repeated_bug_once(self):
        code, out, err = self.review(hunches=[HUNCH, HUNCH], same=True)
        self.assertEqual((code, out.count("R2 shop.py")), (1, 1), err)

    def test_shows_a_bug_before_the_review_ends(self):
        with mock.patch.object(Review, "repeats", side_effect=[False, KeyboardInterrupt]), \
                mock.patch("prowl.processes.stop_all"):
            code, out, err = self.review(hunches=[HUNCH, HUNCH])
        self.assertEqual((code, out.count("R2 shop.py")), (130, 1), err)
        self.assertIn("Stopped before the review finished", err)

    def test_stopping_stops_everything(self):
        self.review(hunches=[])
        with open(os.path.join(self.root, "FAKE_ANSWERS"), "w") as file:
            json.dump({"hunches": [HUNCH, HUNCH, HUNCH, HUNCH], "proof": "hang", "verdict": PROVEN}, file)
        env = dict(os.environ, PATH=self.bin + os.pathsep + os.environ["PATH"], TMPDIR=self.root,
                   **{key: os.path.join(self.root, key) for key in ("FAKE_GH", "FAKE_ANSWERS", "FAKE_LOG")})
        parent = os.path.join(self.root, "work")
        os.mkdir(parent)
        start = f"import sys; from prowl import cli, memory; cli.WORK_PARENT = {parent!r}; memory.ROOT = {memory.ROOT!r}; sys.exit(cli.main())"
        prowl = subprocess.Popen([sys.executable, "-c", start, "pr", "1", "--repo", "me/shop", "--again"], env=env,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        deadline = time.time() + 20
        started = ""
        while time.time() < deadline and started.count('"tool"') < 5:
            time.sleep(0.1)
            with open(env["FAKE_LOG"]) as file:
                started = file.read()
        self.assertEqual(len(os.listdir(parent)), 1)
        prowl.terminate()
        out, err = prowl.communicate(timeout=10)
        self.assertEqual((prowl.returncode, out), (130, ""), err)
        self.assertEqual(os.listdir(parent), [])
        left = subprocess.run(["pgrep", "-f", self.bin + os.sep], capture_output=True, text=True)
        self.assertEqual(left.stdout, "")
        self.assertEqual((len(self.saved()["hunches"]), self.saved()["settled"]), (4, []))

    def saved(self):
        name, = memory.reviews("me/shop")
        with open(os.path.join(memory.folder("Me/Shop"), "reviews", name)) as file:
            return json.load(file)

    def test_saves_each_hunch_as_it_is_settled(self):
        with mock.patch.object(Review, "repeats", side_effect=[False, KeyboardInterrupt]), \
                mock.patch("prowl.processes.stop_all"):
            _, out, _ = self.review(hunches=[HUNCH, HUNCH])
        seen = self.saved()
        self.assertEqual(([s["result"] for s in seen["settled"]], len(seen["hunches"])), (["proven"], 2))
        self.assertIn(f"[bug {seen['settled'][0]['bug']['id']}]", out)
        self.assertEqual(os.stat(memory.ROOT).st_mode & 0o777, 0o700)

    def test_an_unchanged_review_is_repeated_without_an_ai(self):
        for options in ({}, {"proof": {**PROOF, "real": False}}, {"hunches": []}):
            first = self.review(**options)
            second = self.review(again=True)
            self.assertEqual((second[:2], self.asked), (first[:2], []))
            self.assertIn("Nothing has changed", second[2])
        self.review(again=True, args=["--again"])
        self.assertTrue(self.asked)

    def test_carries_on_without_repeating_settled_hunches(self):
        with mock.patch.object(Review, "repeats", side_effect=[False, KeyboardInterrupt]), \
                mock.patch("prowl.processes.stop_all"):
            _, first, _ = self.review(hunches=[HUNCH, HUNCH, {**HUNCH, "line": 400}])
        code, out, err = self.review(again=True)
        self.assertEqual((code, out.count("[bug ")), (1, 2), err)
        self.assertTrue(out.startswith(first), out)
        self.assertEqual(len(self.asked), 3)  # disprove, judge and compare, for the one hunch left
        self.assertTrue(memory.finished(self.saved()))

    def test_tries_again_what_could_not_be_checked(self):
        self.assertEqual(self.review(proof="fail")[0], 2)
        code, _, err = self.review(again=True)
        self.assertEqual((code, len(self.asked)), (1, 2), err)

    def test_an_old_review_is_not_used_for_new_instructions_or_a_broken_file(self):
        self.review()
        with mock.patch.object(cli, "PROMPTS", "new"):
            self.review(again=True)
        self.assertEqual(len(self.asked), 3)
        name, = memory.reviews("me/shop")
        with open(os.path.join(memory.folder("me/shop"), "reviews", name), "w") as file:
            file.write("{")
        self.review(again=True)
        self.assertEqual(len(self.asked), 3)

    def test_a_limit_on_calls_is_not_a_clean_review(self):
        self.choose("claude", "agy")
        for limit, args in ((1, []), (2, ["--again"])):
            code, out, err = self.review(args=["--max-calls", str(limit), *args])
            self.assertEqual((code, out, len(self.asked)), (2, "", limit), err)
            self.assertIn("Run it again to carry on.", err)
        code, _, err = self.review(again=True)
        self.assertEqual((code, len(self.asked)), (1, 2), err)
        self.assertEqual({entry["tool"] for entry in self.asked}, {"agy"})

    def test_a_limit_during_the_repeat_check_does_not_save_a_repeat(self):
        code, _, err = self.review(hunches=[HUNCH, HUNCH], same=True, args=["--max-calls", "5"])
        self.assertEqual((code, len(self.asked)), (2, 5), err)  # find, then disprove and judge twice
        code, out, err = self.review(again=True, hunches=[HUNCH, HUNCH], same=True)
        self.assertEqual((code, out.count("[bug ")), (1, 1), err)

    def prowl(self, *args):
        """Any other command, about this project."""
        env = {key: os.path.join(self.root, key) for key in ("FAKE_GH", "FAKE_ANSWERS", "FAKE_LOG")}
        env["PATH"] = self.bin + os.pathsep + os.environ["PATH"]
        out = io.StringIO()
        with mock.patch.dict(os.environ, env), contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            return cli.main([*args, "--repo", "me/shop"]), out.getvalue()

    def test_a_false_alarm_is_not_reported_again_and_teaches_the_disprover(self):
        self.review()
        bug = self.saved()["settled"][0]["bug"]["id"]
        code, out = self.prowl("wrong", bug, "The first price is a {deposit}.")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.review(again=True)[:2], (0, "Nothing to report.\n"))
        self.assertEqual(self.asked, [])
        self.push({"shop.py": AFTER + "# more\n"})
        self.assertEqual(self.review(again=True, hunches=[])[:2], (0, "Nothing to report.\n"))
        code, _, err = self.review(again=True, args=["--again"])  # a lesson can't drop the same hunch by itself
        self.assertEqual((code, len(self.asked)), (1, 3), err)
        self.assertEqual(["is a {deposit}." in entry["prompt"] for entry in self.asked], [False, True, False])
        self.assertEqual(self.prowl("wrong", bug, "Again")[0], 2)
        self.assertEqual([lesson["used"] for lesson in lessons.load("me/shop")], [1])

    def test_a_missed_bug_is_looked_for_and_its_lesson_is_scored(self):
        self.assertEqual(self.prowl("missed", "9", "Totals that skip a {price}", "--file", "shop.py")[0], 0)
        self.assertEqual(self.prowl("missed", "9", "Elsewhere", "--file", "docs")[0], 0)
        taught = lessons.load("me/shop")
        self.commits = self.make_commits(None, None, CLAUDE_SIGNED, None)
        self.review(again=True, hunches=[{**HUNCH, "lesson": taught[0]["id"]}])
        self.assertIn("Totals that skip a {price}", self.asked[0]["prompt"])
        self.assertNotIn("Elsewhere", self.asked[0]["prompt"])
        self.assertNotIn("Totals that skip", self.asked[1]["prompt"])
        self.assertEqual([(lesson["used"], lesson["proven"]) for lesson in lessons.load("me/shop")], [(1, 1), (0, 0)])
        self.review(again=True)  # repeating a finished review isn't another use
        self.prowl("wrong", self.saved()["settled"][0]["bug"]["id"], "It's meant to")
        self.assertEqual([(lesson["used"], lesson["wrong"]) for lesson in lessons.load("me/shop")],
                         [(1, 1), (0, 0), (0, 0)])
        code, out = self.prowl("lessons")
        self.assertIn("Used in 1 review, 1 proven, 1 false alarm.", out)
        self.prowl("lessons", "--remove", taught[0]["id"])
        self.assertNotIn(taught[0]["id"], self.prowl("lessons")[1])
        self.assertEqual(self.prowl("lessons", "--remove", taught[0]["id"])[0], 2)

    def later_fix(self):
        """Merge pull request 1, move its lines down, then fix the bug in pull request 2."""
        base = self.commit({"shop.py": "# top\n" + AFTER}, "more")
        head = self.commit({"shop.py": "# top\n" + BEFORE}, "fix")
        self.git("update-ref", "refs/pull/2/head", head)
        path = os.path.join(self.root, "FAKE_GH")
        with open(path) as file:
            data = json.load(file)
        data.update(number=1, merged_at="2026-01-01T00:00:00Z")
        fix = {**data, "number": 2, "title": "Fix total\x1b[2J", "merged_at": "2026-01-02T00:00:00Z",
               "head": {"ref": "fix", "sha": head}, "base": {**data["base"], "sha": base}}
        with open(path, "w") as file:
            json.dump({**data, "others": {"2": fix}, "closed": [fix, data, {**fix, "number": 3, "merged_at": None}]}, file)

    def test_a_lesson_is_checked_against_the_later_fix(self):
        for line, code, says in ((2, 0, "now suspects something"), (6, 1, "didn't suspect anything")):
            with self.subTest(says):
                self.git("checkout", "-q", "--orphan", f"start{line}")
                self.review(hunches=[{**HUNCH, "line": line, "lesson": ""}], proof={**PROOF, "real": False})
                self.later_fix()
                open(os.path.join(self.root, "FAKE_LOG"), "w").close()
                got, out = self.prowl("missed", "1", "Totals that skip a price", "--file", "shop.py", "--fix", "2")
                self.assertEqual((got, says in out), (code, True), out)
                with open(os.path.join(self.root, "FAKE_LOG")) as file:
                    asked, = map(json.loads, file)  # one call
                self.assertIn("Totals that skip a price", asked["prompt"])
                self.assertEqual([lesson["used"] for lesson in lessons.load("me/shop")], [0])
        self.git("checkout", "-q", "--orphan", "both")
        self.review(hunches=[{**HUNCH, "title": "Another", "lesson": ""}, {**HUNCH, "lesson": "abc123"}],
                    proof={**PROOF, "real": False})
        self.later_fix()
        with mock.patch("prowl.lessons.secrets.token_hex", return_value="abc123"):
            _, out = self.prowl("missed", "1", "Totals", "--file", "shop.py", "--fix", "2")
        self.assertIn(HUNCH["title"], out)  # the one the lesson led to, though both fit
        code, out = self.prowl("missed", "1", "Docs", "--file", "docs", "--fix", "2")
        self.assertEqual((code, "The lesson is saved, but" in out, "didn't change docs" in out), (2, True, True), out)
        self.assertEqual(self.prowl("missed", "1", "x", "--file", "docs", "--fix", "2", "--no-check")[0], 0)
        self.assertEqual(self.prowl("missed", "1", "x", "--file", "docs", "--fix", "1")[0], 2)

    def test_suggests_misses_without_an_ai_and_saves_nothing(self):
        self.review(hunches=[])
        self.later_fix()
        open(os.path.join(self.root, "FAKE_LOG"), "w").close()
        code, out = self.prowl("misses")
        self.assertEqual(code, 0, out)
        self.assertIn("prowl missed 1 'what to look for' --fix 2 --file shop.py --repo me/shop", out)
        self.assertNotIn("\x1b", out)
        self.assertEqual(lessons.load("me/shop"), [])
        self.prowl("missed", "1", "Totals", "--file", "shop.py", "--fix", "2", "--no-check")
        self.assertIn("No later pull request", self.prowl("misses")[1])
        self.assertEqual(os.path.getsize(os.path.join(self.root, "FAKE_LOG")), 0)

    def test_says_so_when_it_cannot_forget(self):
        self.review()
        err = io.StringIO()
        with mock.patch("builtins.input", return_value="y"), contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(err), mock.patch("shutil.rmtree", side_effect=PermissionError(13, "Denied")):
            self.assertEqual(cli.main(["forget", "--repo", "me/shop"]), 2)
        self.assertIn("couldn't delete all of it", err.getvalue())

    def test_uses_the_review_a_backup_finished(self):
        self.choose("claude", "agy")
        with mock.patch.object(agents.Claude, "ask", side_effect=ReviewError("limit reached")):
            self.review(args=["--wrote", "person"])
        code, _, err = self.review(args=["--wrote", "person"], again=True)
        self.assertEqual((code, self.asked), (1, []), err)

    def test_a_review_goes_on_when_it_cannot_be_saved(self):
        with mock.patch.object(memory, "save", side_effect=OSError(28, "No space left on device")):
            code, _, err = self.review()
        self.assertEqual((code, err.count("couldn't save")), (1, 1), err)

    def test_forgets_a_project_only_when_told_to(self):
        self.review()
        for answer, left in (("", 1), (EOFError, 1), ("y", 0)):
            with mock.patch("builtins.input", side_effect=[answer]), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(cli.main(["forget", "--repo", "me/shop"]), 0)
            self.assertEqual(len(memory.reviews("me/shop")), left)
        for bad in ("me/..", "../me", "me", "a/b/c", "/"):
            with self.subTest(bad), self.assertRaises(ReviewError):
                memory.forget(bad)

    def test_leaves_nothing_behind(self):
        with tempfile.TemporaryDirectory() as temp, mock.patch.object(cli, "WORK_PARENT", os.path.join(temp, "new")), \
                mock.patch.object(cli, "Checkout", wraps=cli.Checkout) as checkout:
            self.review()
            self.assertTrue(checkout.call_args[0][1].startswith(os.path.realpath(os.path.join(temp, "new")) + os.sep))
            self.assertEqual(os.listdir(os.path.join(temp, "new")), [])

    def test_antigravity_is_kept_out_of_the_temporary_folder(self):
        elsewhere = os.path.join(self.root, "elsewhere")
        os.mkdir(elsewhere)
        with mock.patch.object(tempfile, "tempdir", elsewhere), \
                mock.patch.object(cli, "WORK_PARENT", self.root):
            self.review(args=["--reviewer", "agy"])
        settings = json.loads(self.asked[0]["args"][self.asked[0]["args"].index("--settings") + 1])
        self.assertIn(f"read_file({elsewhere})", settings["permissions"]["deny"])
        self.assertIn(f"read_file({os.path.realpath('/var/tmp')})", settings["permissions"]["deny"])


if __name__ == "__main__":
    unittest.main()

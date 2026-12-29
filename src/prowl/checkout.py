"""Fetch a pull request into a throwaway copy that is safe to point an AI tool at."""
import json
import os
import re
import shutil
import subprocess

from . import ReviewError

# Files that coding tools load as settings or instructions. `claude -p` and `agy -p` both run
# hooks from a project they were never told to trust, so the copy must not contain any.
TOOL_CONFIG = {
    ".claude", ".mcp.json", "claude.md", "claude.local.md",
    ".agents", ".agent", ".gemini", "gemini.md", "agents.md", "agents.override.md",
    ".codex", ".cursor", ".cursorrules",
}
INSTALLED_DEPENDENCIES = ("node_modules", ".venv", "venv")


def run(args, cwd=None, env=None, text=""):
    try:
        done = subprocess.run(args, cwd=cwd, env=env, input=text.encode(),
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except FileNotFoundError:
        where = " Get it from https://cli.github.com, then run `gh auth login`." if args[0] == "gh" else ""
        raise ReviewError(f"`{args[0]}` isn't installed.{where}")
    if done.returncode:
        detail = done.stderr.decode("utf-8", "replace").strip()
        raise ReviewError(f"`{args[0]}` failed: {detail[-600:]}")
    return done.stdout.decode("utf-8", "replace")


def gh(path):
    return json.loads(run(["gh", "api", path]))


class PullRequest:
    def __init__(self, repo, number):
        self.repo, self.number = repo, number
        try:
            info = gh(f"repos/{repo}/pulls/{number}")
        except ReviewError as problem:
            if "HTTP 404" in str(problem):
                raise ReviewError(
                    f"There's no pull request {number} in {repo}, or your `gh` account can't see it.")
            raise
        self.title = info["title"]
        self.body = info.get("body") or ""
        self.branch = info["head"]["ref"]
        self.head = info["head"]["sha"]
        self.clone_url = info["base"]["repo"]["clone_url"]
        compare = gh(f"repos/{repo}/compare/{info['base']['sha']}...{self.head}")
        self.base = compare["merge_base_commit"]["sha"]
        self.commits = []
        page = 1
        while True:
            batch = gh(f"repos/{repo}/pulls/{number}/commits?per_page=100&page={page}")
            self.commits += [c["commit"]["message"] for c in batch]
            if len(batch) < 100:
                break
            page += 1


def fetch_diff(repo, number):
    """The whole change, as GitHub shows it."""
    return run(["gh", "api", f"repos/{repo}/pulls/{number}", "-H", "Accept: application/vnd.github.diff"])


def follows(pr, commit):
    """Whether the pull request only added to `commit`. A rebase or force push doesn't."""
    try:
        return gh(f"repos/{pr.repo}/compare/{commit}...{pr.head}")["merge_base_commit"]["sha"] == commit
    except ReviewError:  # GitHub no longer has it
        return False


def current_repo():
    try:
        return run(["gh", "api", "repos/{owner}/{repo}", "--jq", ".full_name"]).strip()
    except ReviewError as problem:
        if "not a git repository" in str(problem):
            raise ReviewError(
                "You're not in a project. Go to its folder first, or give the pull request's full link.")
        raise


def strip_tool_config(root):
    """Delete tool settings at every depth. Returns the paths removed."""
    removed = []
    for folder, dirs, files in os.walk(root):
        for name in list(dirs) + files:
            # casefold, because a Mac opens `.CLAUDE` when asked for `.claude`
            if name.casefold() not in TOOL_CONFIG:
                continue
            path = os.path.join(folder, name)
            removed.append(os.path.relpath(path, root))
            if name in dirs:
                shutil.rmtree(path)
                dirs.remove(name)
            else:
                os.remove(path)
    return sorted(removed)


class Checkout:
    """`work/project` is the change, `work/before` is the code it started from, or `since` if that part
    of the pull request was reviewed already."""

    def __init__(self, pr, work, since=None):
        base = since or pr.base
        self.work = work
        self.project = os.path.join(work, "project")
        self.before = os.path.join(work, "before")
        self.git_dir = os.path.join(work, "git")
        run(["git", "init", "-q", "--bare", "--template=", self.git_dir])
        self._git("fetch", "-q", "--no-tags", "--depth=1", pr.clone_url, base,
                  f"refs/pull/{pr.number}/head")
        fetched = self._git("rev-parse", "--verify", f"{pr.head}^{{commit}}", check=False)
        if fetched.strip() != pr.head:
            raise ReviewError("The pull request changed while it was being fetched. Run it again.")
        self._export(pr.head, self.project)
        self._export(base, self.before)
        self.hidden = strip_tool_config(self.project)
        strip_tool_config(self.before)
        self.diff = self._git("diff", "--no-ext-diff", "--no-textconv", "--no-color",
                              "--no-renames", "--src-prefix=a/", "--dst-prefix=b/",
                              base, pr.head)
        shutil.rmtree(self.git_dir)

    def _git(self, *args, check=True, env=None):
        command = [
            "git", "--git-dir", self.git_dir,
            "-c", "core.hooksPath=/dev/null",
            "-c", "core.fsmonitor=false",
            "-c", "core.quotePath=false",
            # A link in the pull request could point at private files. Write it as plain text.
            "-c", "core.symlinks=false",
            # The empty one clears any other helper, which could answer first with an old password.
            "-c", "credential.helper=",
            "-c", "credential.https://github.com.helper=!gh auth git-credential",
            *args,
        ]
        full = dict(os.environ, GIT_TERMINAL_PROMPT="0", GIT_LFS_SKIP_SMUDGE="1", **(env or {}))
        try:
            return run(command, env=full)
        except ReviewError:
            if check:
                raise
            return ""

    def _export(self, sha, target):
        os.mkdir(target)
        # A pull request can choose which of the person's own git filters run on its files, so use none.
        env = {"GIT_INDEX_FILE": target + ".index", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
        self._git("read-tree", sha, env=env)
        self._git("--work-tree", target, "checkout-index", "-q", "-a", "-f", env=env)
        os.remove(target + ".index")


HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def number_diff(diff):
    """Return the diff with every line labelled L or R, and the set of lines it covers."""
    out, covered = [], set()
    old = new = None
    old_left = new_left = 0
    old_no = new_no = 0
    for line in diff.split("\n"):
        if old_left > 0 or new_left > 0:
            mark, text = line[:1], line[1:]
            if mark == "-":
                covered.add((old, "L", old_no))
                out.append(f"L{old_no} - {text}")
                old_no, old_left = old_no + 1, old_left - 1
            elif mark == "+":
                covered.add((new, "R", new_no))
                out.append(f"R{new_no} + {text}")
                new_no, new_left = new_no + 1, new_left - 1
            elif mark == "\\":
                continue
            else:
                covered.add((old, "L", old_no))
                covered.add((new, "R", new_no))
                out.append(f"R{new_no}   {text}")
                old_no, old_left = old_no + 1, old_left - 1
                new_no, new_left = new_no + 1, new_left - 1
            continue
        hunk = HUNK.match(line)
        if hunk:
            old_no, new_no = int(hunk[1]), int(hunk[3])
            old_left = int(hunk[2]) if hunk[2] is not None else 1
            new_left = int(hunk[4]) if hunk[4] is not None else 1
            out.append("")
        elif line.startswith("diff --git "):
            old = new = None
            out += ["", line]
        elif line.startswith("--- a/"):
            old = line[6:].rstrip("\t")
            out.append(line)
        elif line.startswith("+++ b/"):
            new = line[6:].rstrip("\t")
            out.append(line)
        elif line.startswith("Binary files "):
            out.append(line)
    return "\n".join(out).strip() + "\n", covered

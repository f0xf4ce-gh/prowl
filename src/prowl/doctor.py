"""Check that everything a review needs is here. Asks no AI anything, so it uses none of a plan."""
import os
import shutil
import subprocess
import tempfile

from . import NAME, ReviewError, agents, sandbox

TIMEOUT = 30


def signed_in(command):
    """Only the exit code is used. What these print can include the person's email address."""
    try:
        return subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, timeout=TIMEOUT).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def tool(command, check, sign_in):
    """What's wrong with a command-line tool, or None."""
    if not shutil.which(command):
        return "not installed"
    return None if signed_in(check) else f"couldn't confirm you're signed in. Try `{sign_in}`"


def sandbox_problem(work_parent):
    try:
        sandbox.require()
        os.makedirs(work_parent, exist_ok=True)
        folder = os.path.realpath(tempfile.mkdtemp(prefix=NAME + "-", dir=work_parent))
        try:
            work = os.path.join(folder, "review")
            os.mkdir(work)
            sandbox.check(work)
        finally:
            sandbox.remove(folder)
    except ReviewError as problem:
        return str(problem)
    return None


def doctor(work_parent):
    """Print what's ready and what isn't. Returns whether a review can run."""
    def show(name, problem):
        print(f"{'no' if problem else 'ok':<4}{name}" + (f": {problem}" if problem else ""), flush=True)
        return not problem

    ready = [show("Sandbox for tests", sandbox_problem(work_parent)),
             show("GitHub (gh)", "not installed. Get it from https://cli.github.com" if not shutil.which("gh")
                  else tool("gh", ["gh", "auth", "status"], "gh auth login"))]
    reviewers = [show(f"{ai.label} ({key})", "only works on a Mac for now" if key not in agents.usable()
                      else tool(ai.command, ai.status, ai.sign_in)) for key, ai in agents.TOOLS.items()]
    print()
    if not all(ready) or not any(reviewers):
        print("Not ready yet. You need the sandbox, GitHub and at least one AI.")
        return False
    if sum(reviewers) == 1:
        print("One AI works, but a second lets one review what the other wrote.")
    print(f"Ready. Go to a project and run `{NAME} pr`, with a pull request's number or link.")
    return True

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


def names(keys):
    return ", then ".join(agents.TOOLS[key].label for key in keys)


def use(keys, here):
    """Save or show which AIs may review."""
    if keys:
        keys = [] if keys == ["auto"] else list(dict.fromkeys(keys))
        for key in keys:
            if key not in agents.TOOLS:
                raise ReviewError(f"I don't know `{key}`. Choose from: {', '.join(agents.TOOLS)}, or auto on its own.")
            if not agents.installed(key):
                raise ReviewError(f"`{agents.TOOLS[key].command}` isn't installed, so nothing was changed.")
        agents.choose(keys, here)
        for key in keys:
            ai = agents.TOOLS[key]
            problem = tool(ai.command, ai.status, ai.sign_in)
            if problem:
                print(f"{ai.label}: {problem}")
    elif here:
        raise ReviewError("--here needs an AI too, like `claude`.")
    chosen = agents.chosen()
    if chosen:
        print(f"Reviews here use {names(chosen)}."
              + (" One that wrote the change goes last." if len(chosen) > 1 else ""))
    else:
        print(f"No AI chosen, so {NAME} picks one that didn't write the change. "
              f"Choose with `{NAME} use claude`, or list several in the order you prefer: `{NAME} use claude agy`.")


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
    def show(name, problem, good=""):
        detail = problem or good
        print(f"{'no' if problem else 'ok':<4}{name}" + (f": {detail}" if detail else ""), flush=True)
        return not problem

    ready = [show("Sandbox for tests", sandbox_problem(work_parent)),
             show("GitHub (gh)", "not installed. Get it from https://cli.github.com" if not shutil.which("gh")
                  else tool("gh", ["gh", "auth", "status"], "gh auth login"))]
    chosen = agents.chosen()
    reviewers = [show(f"{ai.label} ({key})", tool(ai.command, ai.status, ai.sign_in), "signed in")
                 for key, ai in agents.TOOLS.items() if key in (chosen or agents.TOOLS)]
    print()
    if not all(ready) or not any(reviewers):
        print("Not ready yet. You need the sandbox, GitHub and at least one AI.")
        return False
    if chosen:
        print(f"You chose {names(chosen)} to review.")
    else:
        print(f"I can't see which plans you pay for. Choose who reviews with `{NAME} use`, like `{NAME} use claude`.")
    print(f"Ready. Go to a project and run `{NAME} pr`, with a pull request's number or link.")
    return True

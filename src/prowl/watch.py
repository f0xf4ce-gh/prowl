"""Reviews pull requests by itself, in the projects the person turned it on for. Posts nothing."""
import contextlib
import datetime
import fcntl
import json
import os
import plistlib
import subprocess
import sys
import tempfile
import time

from . import NAME, ReviewError, agents, memory
from .checkout import current_repo, gh, run
from .doctor import names

EVERY = 5 * 60
QUIET = 10 * 60  # how long a pull request must stay unchanged, so a burst of pushes gets one review
DAILY_CALLS = 60
ENOUGH = 30  # about what a full review can need. Starting with fewer could waste them
TRIES = 4
KEEP = 200
TRUSTED = ("OWNER", "MEMBER", "COLLABORATOR")
LABEL = f"{NAME}.watch"


def file(name):
    return os.path.join(memory.ROOT, name)


def load(name, default):
    try:
        with open(file(name), encoding="utf-8") as saved:
            return {**default, **json.load(saved)}
    except FileNotFoundError:
        return default
    except (OSError, ValueError, TypeError) as problem:
        raise ReviewError(f"I can't read {file(name)}: {problem}")


def store(name, data):
    os.makedirs(memory.ROOT, mode=0o700, exist_ok=True)
    memory.write(file(name), data)


def settings():
    """What the person chose. Only their commands write this, so a running review can't undo one."""
    return load("watch.json", {"repos": {}, "paused": False, "daily_calls": DAILY_CALLS})


def progress():
    """What happened. Only `run` writes this."""
    state = load("watched.json", {"day": "", "used": 0, "seen": {}, "problems": {}})
    today = datetime.date.today().isoformat()
    if state["day"] != today:
        state.update(day=today, used=0)
    return state


# Turning it on and off

def plist():
    return os.path.expanduser(f"~/Library/LaunchAgents/{LABEL}.plist")


def launchctl(*args):
    return subprocess.run(["launchctl", *args], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT)


def start_job(command):
    """macOS runs it every few minutes. Nothing stays running in between."""
    job = {"Label": LABEL, "ProgramArguments": [command, "watch", "run"], "StartInterval": EVERY, "RunAtLoad": True,
           # A background job gets a bare PATH, without the AI tools or `gh`.
           "EnvironmentVariables": {"PATH": os.environ.get("PATH", os.defpath)},
           "StandardOutPath": file("watch.log"), "StandardErrorPath": file("watch.log")}
    os.makedirs(os.path.dirname(plist()), exist_ok=True)
    with open(plist(), "wb") as out:
        plistlib.dump(job, out)
    launchctl("bootout", f"gui/{os.getuid()}/{LABEL}")  # an older one, which would keep its old settings
    done = launchctl("bootstrap", f"gui/{os.getuid()}", plist())
    if done.returncode:
        os.remove(plist())
        raise ReviewError(f"macOS wouldn't start the watcher: {done.stdout.decode('utf-8', 'replace').strip()}")


def stop_job():
    launchctl("bootout", f"gui/{os.getuid()}/{LABEL}")
    with contextlib.suppress(FileNotFoundError):
        os.remove(plist())


def turn_on(daily_calls):
    if sys.platform != "darwin":
        raise ReviewError("Watching only works on a Mac so far.")
    command = os.path.abspath(sys.argv[0])
    if os.path.basename(command) != NAME:
        raise ReviewError(f"Watching needs an installed copy, started as `{NAME}`.")
    chosen = agents.chosen()
    if not chosen:
        raise ReviewError(f"Choose which AI reviews first, like `{NAME} use claude`.")
    repo = current_repo()
    folder = run(["git", "rev-parse", "--show-toplevel"]).strip()
    choice = settings()
    choice["repos"][repo] = {"folder": folder}
    choice["daily_calls"] = daily_calls or choice["daily_calls"]
    store("watch.json", choice)
    start_job(command)
    print(f"Watching {repo}. It reviews pull requests from the project's owner, members and "
          f"collaborators with {names(chosen)}, using up to {choice['daily_calls']} AI calls a day in all.\n"
          f"Nothing is posted. To see what it found, run `{NAME} watch`. To stop, run `{NAME} watch off` here.")
    if choice["paused"]:
        print(f"Everything is paused. Start again with `{NAME} watch resume`.")


def turn_off(repo):
    choice = settings()
    if not repo:
        with contextlib.suppress(ReviewError):  # works without the internet
            here = run(["git", "rev-parse", "--show-toplevel"]).strip()
            repo = next((name for name, saved in choice["repos"].items() if saved["folder"] == here), None)
        repo = repo or current_repo()
    name = next((name for name in choice["repos"] if name.lower() == repo.lower()), None)
    if not name:
        print(f"{repo} isn't being watched.")
        return
    del choice["repos"][name]
    store("watch.json", choice)
    if not choice["repos"]:
        stop_job()
    print(f"Stopped watching {name}.")


def pause(paused):
    store("watch.json", {**settings(), "paused": paused})
    print("Paused. A review that's already running will finish." if paused else "Watching again.")


# What it did

def describe(seen):
    if seen["result"] == "bugs":
        return "\n".join([f"{len(seen['bugs'])} bug{'s' if len(seen['bugs']) > 1 else ''} proven"]
                         + [f"      [bug {bug['id']}] {bug['file']}: {bug['title']}" for bug in seen["bugs"]])
    if seen["result"] == "nothing_proven":
        return "nothing proven"
    if not seen["result"]:
        return "waiting"
    after = "won't try again until it changes" if seen["tries"] >= TRIES else "will try again"
    return f"{seen['result']}, {after}" + (f"\n      {seen['message']}" if seen["message"] else "")


def status():
    choice, state = settings(), progress()
    if not choice["repos"]:
        return f"Not watching anything. Go to a project and run `{NAME} watch on`."
    lines = ["Paused." if choice["paused"] else "Watching:"]
    for repo, saved in choice["repos"].items():
        problem = state["problems"].get(repo)
        lines.append(f"  {repo}  {saved['folder']}" + (f"\n    Couldn't check it: {problem}" if problem else ""))
    lines.append(f"AI calls today: {state['used']} of {choice['daily_calls']}. Nothing is posted to GitHub.")
    recent = sorted(state["seen"].items(), key=lambda item: item[1]["at"], reverse=True)[:10]
    for key, seen in recent:
        lines += ["", f"  {key}  {seen['title']}", f"    {describe(seen)}"]
    if recent:
        lines += ["", f"To see one in full, which uses no AI once it's finished: `{NAME} pr NUMBER --repo OWNER/NAME`"]
    return "\n".join(lines)


# Doing it

def due(pull, seen, now):
    """Whether to review this now."""
    if pull["draft"] or pull["author_association"] not in TRUSTED or now - seen["first"] < QUIET:
        return False
    return seen["result"] not in ("bugs", "nothing_proven") and seen["tries"] < TRIES and now >= seen["next"]


def review(repo, number, folder, calls):
    """Run the ordinary command from the person's own copy, and return its JSON."""
    # -I and this path, because Python would otherwise import files from the project it's started in.
    start = "import sys; sys.path.insert(0, sys.argv.pop(1)); from prowl.cli import main; sys.exit(main())"
    package = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with tempfile.TemporaryFile() as out:
        child = subprocess.Popen([sys.executable, "-I", "-c", start, package, "pr", str(number), "--repo", repo,
                                  "--json", "--max-calls", str(calls)],
                                 cwd=folder, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.DEVNULL)
        try:
            child.wait()
        except BaseException:
            child.terminate()  # so that it can stop the AI and tests it started
            child.wait()
            raise
        out.seek(0)
        try:
            return json.loads(out.read().decode("utf-8", "replace"))
        except ValueError:
            return {"result": "failed", "message": "It stopped without an answer.", "calls": calls, "bugs": []}


def look(repo, saved, choice, state):
    """Check one project, and review what's due."""
    for pull in gh(f"repos/{repo}/pulls?state=open&sort=updated&direction=desc&per_page=100"):
        now = time.time()
        key = f"{repo}#{pull['number']}"
        seen = state["seen"].get(key)
        if not seen or seen["head"] != pull["head"]["sha"]:
            if pull["draft"] or pull["author_association"] not in TRUSTED:
                continue
            seen = state["seen"][key] = {"head": pull["head"]["sha"], "title": pull["title"], "first": now, "at": now,
                                         "result": None, "message": "", "bugs": [], "tries": 0, "next": 0}
        calls = choice["daily_calls"] - state["used"]
        if not due(pull, seen, now) or calls < min(ENOUGH, choice["daily_calls"]):
            continue
        # Counted before it starts, so that being killed partway can't get around the limit.
        state["used"] += calls
        seen["tries"] += 1
        store("watched.json", state)
        outcome = review(repo, pull["number"], saved["folder"], calls)
        state["used"] -= calls - min(calls, outcome["calls"])
        seen.update(result=outcome["result"], message=outcome["message"], at=time.time(),
                    next=time.time() + 30 * 60 * 2 ** (seen["tries"] - 1),
                    bugs=[{key: bug[key] for key in ("id", "file", "title")} for bug in outcome["bugs"]])
        store("watched.json", state)
        if settings()["paused"] or repo not in settings()["repos"]:
            return


def run_once():
    choice = settings()
    if choice["paused"] or not choice["repos"]:
        return
    os.makedirs(memory.ROOT, mode=0o700, exist_ok=True)
    with open(file("watch.lock"), "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return  # another one is at work
        with contextlib.suppress(OSError):
            if os.path.getsize(file("watch.log")) > 1_000_000:
                os.truncate(file("watch.log"), 0)
        state = progress()
        for repo, saved in choice["repos"].items():
            if settings()["paused"]:
                break
            state["problems"].pop(repo, None)
            try:
                look(repo, saved, choice, state)
            except (ReviewError, OSError) as problem:  # one project's trouble mustn't stop the others
                state["problems"][repo] = str(problem)
        newest = sorted(state["seen"].items(), key=lambda item: item[1]["at"], reverse=True)[:KEEP]
        state["seen"] = dict(newest)
        store("watched.json", state)

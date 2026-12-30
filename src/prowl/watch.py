"""Reviews pull requests by itself, in the projects the person turned it on for.
Comments only where they asked for that too."""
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
from . import post as github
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
    end_job()  # an older one, which would keep its old settings
    done = launchctl("bootstrap", f"gui/{os.getuid()}", plist())
    if done.returncode:
        os.remove(plist())
        raise ReviewError(f"macOS wouldn't start the watcher: {done.stdout.decode('utf-8', 'replace').strip()}")


def end_job():
    """macOS lets a running review stop first, and won't start another until that's over."""
    job = f"gui/{os.getuid()}/{LABEL}"
    launchctl("bootout", job)
    for _ in range(300):  # 30 seconds. macOS forces it to stop after 20
        if launchctl("print", job).returncode:  # it's gone
            return
        time.sleep(0.1)


def stop_job():
    launchctl("bootout", f"gui/{os.getuid()}/{LABEL}")
    with contextlib.suppress(FileNotFoundError):
        os.remove(plist())


def turn_on(daily_calls, post=False):
    if sys.platform != "darwin":
        raise ReviewError("Watching only works on a Mac so far.")
    command = os.path.abspath(sys.argv[0])
    if os.path.basename(command) != NAME:
        raise ReviewError(f"Watching needs an installed copy, started as `{NAME}`.")
    chosen = agents.chosen()
    if not chosen:
        raise ReviewError(f"Choose which AI reviews first, like `{NAME} use claude`.")
    account = github.account() if post else None
    if account:
        github.signed_in_as(account)  # better to hear now that it's signed out
    repo = current_repo()
    folder = run(["git", "rev-parse", "--show-toplevel"]).strip()
    choice = settings()
    choice["repos"][repo] = {"folder": folder, "post": post}
    choice["daily_calls"] = daily_calls or choice["daily_calls"]
    store("watch.json", choice)
    start_job(command)
    posting = f"It comments on pull requests with each bug it proves, from {account or 'your own GitHub account'}." \
        if post else "Nothing is posted."
    print(f"Watching {repo}. It reviews pull requests from the project's owner, members and "
          f"collaborators with {names(chosen)}, using up to {choice['daily_calls']} AI calls a day in all.\n"
          f"{posting} To see what it found, run `{NAME} watch`. To stop, run `{NAME} watch off` here.")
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
    if not seen["result"]:
        return "waiting"

    def after(tries):
        return "won't try again until it changes" if tries >= TRIES else "will try again"
    count = f"{len(seen['bugs'])} bug{'s' if len(seen['bugs']) > 1 else ''} proven"
    if seen["result"] == "bugs":
        lines = [count]
    elif seen["result"] == "nothing_proven":
        lines = ["nothing proven"]
    else:
        lines = [f"{seen['result']}, {after(seen['tries'])}"] + [f"      {seen['message']}"] * bool(seen["message"])
        lines += [f"      {count}, not posted:"] * bool(seen["bugs"])
    lines += [f"      [bug {bug['id']}] {bug['file']}: {bug['title']}" for bug in seen["bugs"]]
    if seen.get("posted"):
        lines.append(f"      Posted: {seen['posted']}")
    unsent = seen.get("unsent")
    if unsent and unsent["problem"]:
        lines.append(f"      Couldn't post, {after(unsent['tries'])}: {unsent['problem']}")
    return "\n".join(lines)


def status():
    choice, state = settings(), progress()
    if not choice["repos"]:
        return f"Not watching anything. Go to a project and run `{NAME} watch on`."
    lines = ["Paused." if choice["paused"] else "Watching:"]
    for repo, saved in choice["repos"].items():
        problem = state["problems"].get(repo)
        lines.append(f"  {repo}  {saved['folder']}\n    "
                     + ("Comments on GitHub" if saved.get("post") else "Only shows you, posts nothing")
                     + (f"\n    Couldn't check it: {problem}" if problem else ""))
    lines.append(f"AI calls today: {state['used']} of {choice['daily_calls']}.")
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


def share(repo, number, seen):
    """Comment with what a finished review proved, if the person still wants that. Asks no AI."""
    unsent, choice = seen.get("unsent"), settings()  # read again, because they may have changed it during the review
    if not unsent or choice["paused"]:
        return
    if not choice["repos"].get(repo, {}).get("post"):
        seen["unsent"] = None
        return
    if unsent["tries"] >= TRIES or time.time() < unsent["next"]:
        return
    alarms = {settled["false_alarm"]["id"] for review in memory.everything(repo) for settled in review["settled"]
              if settled.get("false_alarm")}  # they may have run `prowl wrong` since
    try:
        seen["posted"] = github.post(repo, number, unsent["head"], unsent["since"],
                                     [bug for bug in unsent["bugs"] if bug["id"] not in alarms], unsent["fixed"])
        seen["unsent"] = None
    except (ReviewError, OSError) as problem:
        unsent.update(problem=str(problem), tries=unsent["tries"] + 1,
                      next=time.time() + EVERY * 2 ** unsent["tries"])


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
        if not pull["draft"]:
            share(repo, pull["number"], seen)  # what couldn't be posted last time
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
        # Only a finished review comments. Kept until it's posted, so a lost connection doesn't lose it.
        if outcome["result"] in ("bugs", "nothing_proven") and (outcome["bugs"] or outcome["fixed"]):
            seen["unsent"] = {**{key: outcome[key] for key in ("head", "since", "bugs", "fixed")},
                              "tries": 0, "next": 0, "problem": ""}
        store("watched.json", state)
        share(repo, pull["number"], seen)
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

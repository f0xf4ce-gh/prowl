"""Remembers each review on this computer, in a folder of its own that tests can't read."""
import json
import os
import shutil
import sys
import tempfile

from . import NAME, ReviewError

FORMAT = 1
ROOT = os.path.join(os.path.expanduser("~/Library/Application Support") if sys.platform == "darwin" else
                    os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state"), NAME)


def folder(repo):
    """Where a project's reviews are. GitHub ignores case in names, so this does too."""
    parts = repo.lower().split("/")
    if len(parts) != 2 or any(part in ("", ".", "..") or os.sep in part for part in parts):
        raise ReviewError(f"`{repo}` isn't a project. Use the form owner/name.")
    return os.path.join(ROOT, "repos", *parts)


def path(review):
    return os.path.join(folder(review["repo"]), "reviews",
                        f"{review['number']}-{review['head']}-{review['reviewer']}.json")


def new(pr, reviewer, prompts):
    """A review with nothing in it yet. `hunches` is None until the AI has listed them."""
    return {"format": FORMAT, "repo": pr.repo, "number": pr.number, "base": pr.base, "head": pr.head,
            "reviewer": reviewer, "prompts": prompts, "since": None, "calls": 0, "hunches": None, "settled": [], "earlier": None}


def load(review):
    """The saved review of the same code, by the same AI with the same instructions. Otherwise `review` itself."""
    try:
        with open(path(review), encoding="utf-8") as file:
            saved = json.load(file)
    except (OSError, ValueError):
        return review
    same = ("format", "number", "base", "head", "reviewer", "prompts")
    return saved if isinstance(saved, dict) and all(saved.get(key) == review[key] for key in same) else review


def previous(review, reviewers):
    """The newest finished review of an earlier commit of this pull request, or None."""
    found = [old for old in everything(review["repo"])
             if old["number"] == review["number"] and old["head"] != review["head"] and finished(old)
             and old["reviewer"] in reviewers and all(old[key] == review[key] for key in ("base", "prompts"))]
    return found[0] if found else None


def finished(review):
    """Every hunch was settled. One that couldn't be checked is always worth another try."""
    return review["hunches"] is not None and review["earlier"] is not None and \
        all(check["result"] != "unchecked" for check in review["earlier"]) and \
        sum(settled["result"] != "unchecked" for settled in review["settled"]) == len(review["hunches"])


def save(review):
    target = path(review)
    os.makedirs(os.path.dirname(target), exist_ok=True)
    os.chmod(ROOT, 0o700)  # which keeps other people out of everything inside it
    write(target, review)


def write(target, data):
    """Replace the file in one step, so stopping partway can't leave half of one."""
    handle, temp = tempfile.mkstemp(dir=os.path.dirname(target), suffix=".part")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as file:
            json.dump(data, file, indent=1)
        os.replace(temp, target)
    except BaseException:
        os.remove(temp)
        raise


def reviews(repo):
    """The names of the files saved for a project."""
    try:
        return sorted(name for name in os.listdir(os.path.join(folder(repo), "reviews")) if name.endswith(".json"))
    except FileNotFoundError:
        return []


def everything(repo):
    """Every review saved for a project, newest first."""
    home = os.path.join(folder(repo), "reviews")
    for name in sorted(reviews(repo), key=lambda name: os.path.getmtime(os.path.join(home, name)), reverse=True):
        try:
            with open(os.path.join(home, name), encoding="utf-8") as file:
                review = json.load(file)
        except (OSError, ValueError):
            continue
        if isinstance(review, dict) and review.get("format") == FORMAT:
            yield review


def bugs(repo):
    """Every bug proven in a project, newest review first, each with the review it came from."""
    seen = set()
    for review in everything(repo):
        for bug in [settled["bug"] for settled in review["settled"]]:
            if bug and bug["id"] not in seen:
                seen.add(bug["id"])
                yield review, bug


def dismiss(repo, bug_id, why):
    """The person says this bug is a false alarm, so no saved review reports it any more."""
    for review in everything(repo):
        before = json.dumps(review)
        for settled in review["settled"]:
            if settled["bug"] and settled["bug"]["id"] == bug_id:
                settled.update(result="dropped", why=f"you said it's a false alarm: {why}", bug=None,
                               false_alarm=settled["bug"])
        if review["earlier"]:
            review["earlier"] = [check for check in review["earlier"] if check["bug"]["id"] != bug_id]
        if json.dumps(review) != before:
            when = os.stat(path(review))
            save(review)
            os.utime(path(review), ns=(when.st_atime_ns, when.st_mtime_ns))  # reviews are read newest first


def forget(repo):
    shutil.rmtree(folder(repo))

"""What the person taught Prowl about a project. A lesson changes where it looks and what it doubts, never what counts as proof."""
import contextlib
import fcntl
import fnmatch
import json
import os
import secrets

from . import ReviewError, memory

LONGEST = 300
AT_MOST = 5  # lessons in one review
ROOM = 1500  # characters, for all of them together
FAIR_CHANCE = 10  # reviews a lesson about a missed bug gets to prove one


def file(repo):
    return os.path.join(memory.folder(repo), "lessons.json")


def load(repo):
    try:
        with open(file(repo), encoding="utf-8") as saved:
            found = json.load(saved)
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as problem:
        raise ReviewError(f"I can't read {file(repo)}: {problem}")
    if not isinstance(found, list):
        raise ReviewError(f"I can't read {file(repo)}.")
    return found


@contextlib.contextmanager
def changing(repo):
    """The lessons, saved again afterwards. Held by one at a time, because the watcher counts in the background."""
    os.makedirs(memory.folder(repo), exist_ok=True)
    os.chmod(memory.ROOT, 0o700)
    with open(file(repo) + ".lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        found = load(repo)
        yield found
        memory.write(file(repo), found)


def tidy(text):
    text = " ".join(text.split())
    if not text:
        raise ReviewError("Say what to learn, in your own words.")
    if len(text) > LONGEST:
        raise ReviewError(f"That's {len(text)} characters. Keep a lesson to {LONGEST}.")
    return text


def place(path):
    """A file, a folder or a pattern like `src/*.py`, from the top of the project."""
    clean = os.path.normpath(path.strip() or "/")
    if os.path.isabs(clean) or clean.split(os.sep)[0] in (".", ".."):
        raise ReviewError(f"`{path}` isn't a path from the top of the project, like src/app.py. "
                          "For the whole project, use '*'.")
    return clean


def add(repo, kind, text, paths, **source):
    """`kind` is `wrong`, for a false alarm, or `missed`. The text is always the person's own."""
    lesson = {"id": secrets.token_hex(3), "kind": kind, "text": tidy(text), "paths": [place(path) for path in paths],
              "from": source, "used": 0, "proven": 0, "wrong": 0}
    with changing(repo) as found:
        found.append(lesson)
    return lesson


def remove(repo, lesson_id):
    with changing(repo) as found:
        kept = [lesson for lesson in found if lesson["id"] != lesson_id]
        if len(kept) == len(found):
            raise ReviewError(f"There's no lesson {lesson_id} for {repo}.")
        found[:] = kept


def count(repo, what, ids):
    """Add one to `used`, `proven` or `wrong`."""
    if ids:
        with changing(repo) as found:
            for lesson in found:
                lesson[what] += lesson["id"] in ids


def retired(lesson):
    """It had its chance. One about a false alarm can't prove a bug, so it stays."""
    return lesson["kind"] == "missed" and lesson["used"] >= FAIR_CHANCE and not lesson["proven"]


def applies(lesson, files):
    # The plain comparison comes first, because names like [id].tsx look like patterns.
    return any(name == path or name.startswith(path + "/") or fnmatch.fnmatchcase(name, path)
               for path in lesson["paths"] for name in files)


def choose(lessons, files):
    """The newest ones about these files, up to the limits."""
    chosen, room = [], ROOM
    for lesson in reversed(lessons):
        if len(chosen) < AT_MOST and len(lesson["text"]) <= room and not retired(lesson) and applies(lesson, files):
            chosen.append(lesson)
            room -= len(lesson["text"])
    return chosen


def as_list(lessons):
    return "\n".join(f"- {lesson['id']}: {lesson['text']}" for lesson in lessons)


def describe(lesson):
    source = lesson["from"]
    about = f"False alarm in pull request {source['number']}" if lesson["kind"] == "wrong" else \
        f"Missed in pull request {source['number']}"
    if source.get("fix"):
        about += f", fixed in {source['fix']}"
    counts = f"Used in {lesson['used']} review{'s' if lesson['used'] != 1 else ''}"
    if lesson["kind"] == "missed":
        counts += f", {lesson['proven']} proven, {lesson['wrong']} false alarm{'s' if lesson['wrong'] != 1 else ''}"
    if retired(lesson):
        counts += f". No longer used, because {FAIR_CHANCE} reviews proved nothing with it"
    return f"{lesson['id']}  {lesson['text']}\n  {about}. For {', '.join(lesson['paths'])}\n  {counts}."

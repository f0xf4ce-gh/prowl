"""Finds later changes to code Prowl reviewed, which may have fixed something it missed. Asks no AI."""
import difflib
import re
from concurrent.futures import ThreadPoolExecutor

from . import ReviewError, memory
from .checkout import fetch_diff, gh, number_diff

REVIEWED = 20  # pull requests to look back at, newest first
AT_ONCE = 4
TELLING = 8  # characters. Shorter lines, like `else:`, are in every file


def changed_lines(diff):
    """What a diff adds and removes, as {(file, line of code)} each."""
    added, removed, old, new = set(), set(), None, None
    for line in number_diff(diff)[0].split("\n"):
        if line.startswith("--- a/"):
            old = line[6:]
        elif line.startswith("+++ b/"):
            new = line[6:]
        found = re.match(r"[LR]\d+ ([+-]) (.*)", line)
        if found and len(found[2].strip()) >= TELLING:
            (added if found[1] == "+" else removed).add((new if found[1] == "+" else old, found[2].strip()))
    return added, removed


def suspects(repo, known):
    """Merged pull requests that changed lines added by a reviewed one: ([(fix, number, files)], how many couldn't be read).
    Lines are matched by their text, because squashing and rebasing give them other commits.
    `known` holds the (number, fix) pairs already learned from."""
    heads = {}
    for review in memory.everything(repo):
        if memory.finished(review):
            heads.setdefault(review["number"], review["head"])
    reviewed = [gh(f"repos/{repo}/pulls/{number}") for number in list(heads)[:REVIEWED]]
    # Lines pushed after the review were never read, so they can't have been missed.
    reviewed = [pull for pull in reviewed if pull["merged_at"] and pull["head"]["sha"] == heads[pull["number"]]]
    if not reviewed:
        return [], 0
    start = min(pull["merged_at"] for pull in reviewed)
    # ponytail: only the 100 most recently updated. Read more pages if a busy project needs it.
    later = [pull for pull in gh(f"repos/{repo}/pulls?state=closed&sort=updated&direction=desc&per_page=100")
             if pull["merged_at"] and pull["merged_at"] > start]

    def read(number):
        try:
            return changed_lines(fetch_diff(repo, number))
        except ReviewError:  # GitHub won't show a very large one
            return None
    numbers = list({pull["number"] for pull in reviewed + later})
    with ThreadPoolExecutor(AT_ONCE) as pool:
        diffs = dict(zip(numbers, pool.map(read, numbers)))
    found = []
    for fix in later:
        for pull in reviewed:
            if fix["merged_at"] <= pull["merged_at"] or (pull["number"], fix["number"]) in known or \
                    not diffs[fix["number"]] or not diffs[pull["number"]]:
                continue
            files = sorted({file for file, _ in diffs[pull["number"]][0] & diffs[fix["number"]][1]})
            if files:
                found.append((fix, pull["number"], files))
    return found, sum(diff is None for diff in diffs.values())


def now_at(line, old, new):
    """Where a line of `old` is in `new`: its number there, or the numbers of whatever replaced it."""
    for kind, start, end, first, last in difflib.SequenceMatcher(None, old, new).get_opcodes():
        if start < line <= end:
            return {first + line - start} if kind == "equal" else set(range(first + 1, max(last, first + 1) + 1))
    return set()

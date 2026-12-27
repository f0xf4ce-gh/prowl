"""Puts proven bugs on the pull request, as one review with a comment on each line. Asks no AI."""
import json
import os
import re

from . import ReviewError, clean
from .checkout import gh, number_diff, run

HOME = "https://github.com/f0xf4ce-gh/prowl"
LONGEST = 20_000  # GitHub allows 65,536 characters in all


def plain(text):
    """Text from an AI, which a pull request can influence. It mustn't mention people, link, or hide anything."""
    def escape(text):
        text = re.sub(r"([\\`*_{}\[\]()<>#+!|~&-])", r"\\\1", text)
        # GitHub looks for these after it has removed the backslashes. An invisible space stops it.
        return re.sub(r"(@|#|://|www\.|GH\\-)", "\\1\u200b", text)
    # Every other part is between a pair of backticks. GitHub shows that as it is, and links nothing in it.
    parts = re.split(r"`([^`]+)`", " ".join(clean(text).split()))
    return "".join(f"`{part}`" if place % 2 else escape(part) for place, part in enumerate(parts))


def block(text, language=""):
    """A code block that its contents can't close."""
    text = clean(text).strip("\n")
    longest = max(map(len, re.findall(r"`+", text)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}{language}\n{text}\n{fence}"


def mark(bug, ending=""):
    """Hidden in each comment, so the same bug is never posted twice."""
    return f"<!-- prowl:{bug['id']}{ending} -->"


def describe(bug, number):
    extension = os.path.splitext(bug["test_path"])[1][1:]
    before = "It passes on the code before this change." if bug["passed_before"] else \
        "It doesn't apply to the code before this change."
    if bug["seen_before"]:
        before = "This was proven on an earlier commit, and the test still fails." if bug["number"] == number else \
            f"This was first proven in pull request {int(bug['number'])}. It passes on the code before this change."
    code = block(bug["test_code"], extension if re.fullmatch(r"[a-z0-9]{1,5}", extension) else "") \
        if len(bug["test_code"]) <= LONGEST else "The test is too long to show here."
    return "\n\n".join([
        f"**{plain(bug['title'])}**", plain(bug["reason"]),
        f"<details><summary>The failing test</summary>\n\n{before} Save it as:",
        block(bug["test_path"]), code, "Then run:", block(bug["command"]), "</details>",
        f"<sub>Automated review by [Prowl]({HOME}). It only reports bugs that a failing test proves.</sub>\n{mark(bug)}"])


def lines(path):
    """Every item in a list on GitHub, with who wrote it."""
    found = run(["gh", "api", path + "?per_page=100", "--paginate",
                 "--jq", ".[] | {id, body, login: .user.login}"])
    return [json.loads(line) for line in found.splitlines() if line]


def send(path, data):
    return json.loads(run(["gh", "api", path, "--method", "POST", "--input", "-"], text=json.dumps(data)))


def post(repo, number, head, since, bugs, fixed):
    """Returns the new review's link, or None if there was nothing new to say. `fixed` gets a reply each."""
    if not bugs and not fixed:
        return None
    pull = f"repos/{repo}/pulls/{number}"
    if gh(pull)["head"]["sha"] != head:
        raise ReviewError("the pull request changed during the review, so nothing was posted. Run it again.")
    me = run(["gh", "api", "user", "--jq", ".login"]).strip()
    # Only our own, or anyone could stop a bug being posted by copying its mark.
    comments = [comment for comment in lines(f"{pull}/comments") if comment["login"] == me]
    said = "\n".join((item["body"] or "") for item in
                     comments + [review for review in lines(f"{pull}/reviews") if review["login"] == me])
    for bug in fixed:
        thread = next((comment["id"] for comment in comments if mark(bug) in comment["body"]), None)
        if thread and mark(bug, ":fixed") not in said:
            send(f"{pull}/comments/{thread}/replies",
                 {"body": f"Fixed in {head[:7]}: the test passes now.\n{mark(bug, ':fixed')}"})
    bugs = [bug for bug in bugs if mark(bug) not in said]
    if not bugs:
        return None
    _, shown = number_diff(run(["gh", "api", pull, "-H", "Accept: application/vnd.github.diff"]))

    def on_its_line(bug):
        # An earlier bug's line may have moved. After a partial review, an L line is about a different copy.
        return not bug["seen_before"] and not (since and bug["side"] == "L") and \
            (bug["file"], bug["side"], bug["line"]) in shown
    placed = [bug for bug in bugs if on_its_line(bug)]
    others = [bug for bug in bugs if bug not in placed]
    count = f"{len(bugs)} bug{'s' if len(bugs) > 1 else ''}"
    body = [f"Prowl proved {count} in {head[:7]}, each with a failing test."]
    for bug in others:
        body += [f"In {plain(bug['file'])}:", describe(bug, number)]
    return send(f"{pull}/reviews", {
        "commit_id": head, "event": "COMMENT", "body": "\n\n".join(body),
        "comments": [{"path": bug["file"], "side": {"L": "LEFT", "R": "RIGHT"}[bug["side"]], "line": bug["line"],
                      "body": describe(bug, number)} for bug in placed]})["html_url"]

"""Puts proven bugs on the pull request, as one review with a comment on each line. Asks no AI."""
import json
import os
import re

from . import NAME, ReviewError, agents, clean
from .checkout import fetch_diff, gh, number_diff, run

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


def account():
    """The GitHub account chosen with `prowl post-as`, or None for the person's own."""
    code, name = agents.git_config("--get", f"{NAME}.account")
    if code not in (0, 1):  # posting as the wrong account can't be taken back
        raise ReviewError(f"I can't read which account to post as: {name[-200:]}")
    return name or None


def signed_in_as(name):
    """What `gh` needs to act as that account. Only a call that posts, or checks the account, gets this."""
    try:
        token = run(["gh", "auth", "token", "--hostname", "github.com", "--user", name]).strip()
    except ReviewError:
        token = ""
    if not token:
        raise ReviewError(f"`gh` isn't signed in as {name}. Run `gh auth login`, "
                          "then `gh auth switch` to go back to your own account.")
    return dict(os.environ, GH_TOKEN=token)


def post_as(name):
    """Save or show which account comments."""
    if name == "me":
        code, problem = agents.git_config("--global", "--unset-all", f"{NAME}.account")
        if code not in (0, 5):  # 5 means there was nothing to forget
            raise ReviewError(f"I couldn't save that: {problem[-300:]}")
    elif name:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]*", name):
            raise ReviewError(f"`{name}` isn't a GitHub account name.")
        name = run(["gh", "api", "user", "--jq", ".login"], env=signed_in_as(name)).strip()
        code, problem = agents.git_config("--global", "--replace-all", f"{NAME}.account", name)
        if code:
            raise ReviewError(f"I couldn't save that: {problem[-300:]}")
    print(f"Comments come from {account() or 'your own GitHub account'}.")


def send(path, data, env=None):
    return json.loads(run(["gh", "api", path, "--method", "POST", "--input", "-"], text=json.dumps(data), env=env))


def post(repo, number, head, since, bugs, fixed):
    """Returns the new review's link, or None if there was nothing new to say. `fixed` gets a reply each."""
    if not bugs and not fixed:
        return None
    pull = f"repos/{repo}/pulls/{number}"
    if gh(pull)["head"]["sha"] != head:
        raise ReviewError("the pull request changed during the review, so nothing was posted. Run it again.")
    poster = account()
    env = signed_in_as(poster) if poster else None
    # Only our own, or anyone could stop a bug being posted by copying its mark. Both accounts count,
    # so choosing another doesn't post everything again.
    # A deleted account's comments have no name, so an account that wasn't chosen mustn't count as one of ours.
    ours = {name for name in (run(["gh", "api", "user", "--jq", ".login"]).strip(), poster) if name}
    comments = [comment for comment in lines(f"{pull}/comments") if comment["login"] in ours]
    said = "\n".join((item["body"] or "") for item in
                     comments + [review for review in lines(f"{pull}/reviews") if review["login"] in ours])

    def say(path, data):
        try:
            return send(path, data, env)
        except ReviewError as problem:
            if poster and re.search(r"HTTP 40[34]", str(problem)):
                raise ReviewError(f"{poster} can't comment on {repo}. If it's private, invite that account to it.")
            raise
    for bug in fixed:
        thread = next((comment["id"] for comment in comments if mark(bug) in comment["body"]), None)
        if thread and mark(bug, ":fixed") not in said:
            say(f"{pull}/comments/{thread}/replies",
                {"body": f"Fixed in {head[:7]}: the test passes now.\n\n"
                         f"<sub>Automated reply by [Prowl]({HOME}).</sub>\n{mark(bug, ':fixed')}"})
    bugs = [bug for bug in bugs if mark(bug) not in said]
    if not bugs:
        return None
    _, shown = number_diff(fetch_diff(repo, number))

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
    return say(f"{pull}/reviews", {
        "commit_id": head, "event": "COMMENT", "body": "\n\n".join(body),
        "comments": [{"path": bug["file"], "side": {"L": "LEFT", "R": "RIGHT"}[bug["side"]], "line": bug["line"],
                      "body": describe(bug, number)} for bug in placed]})["html_url"]

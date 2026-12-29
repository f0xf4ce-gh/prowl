#!/usr/bin/env python3
"""Stands in for `gh api`, reading from $FAKE_GH."""
import json
import os
import re
import subprocess
import sys

data = json.load(open(os.environ["FAKE_GH"]))
path = sys.argv[2]
number = re.search(r"/pulls/(\d+)", path)
data = data.get("others", {}).get(number and number[1], data)
token = os.environ.get("GH_TOKEN", "")
if sys.argv[1:3] == ["auth", "token"]:
    if sys.argv[-1] != "prowl-reviewer":
        sys.exit("no oauth token found")
    print("token-for-prowl-reviewer")
    sys.exit()
me = token[len("token-for-"):] if token.startswith("token-for-") else "me"
posts = os.environ["FAKE_GH"] + ".posts"
sent = [json.loads(line) for line in open(posts)] if os.path.exists(posts) else []


def written(kind):
    """What `gh` prints for a list, from what was sent before."""
    if kind == "reviews":
        found = [(post, post["data"]) for post in sent if post["path"].endswith("/reviews")]
    else:
        found = [(post, c) for post in sent for c in post["data"].get("comments", [post["data"]])
                 if post["path"].endswith("/reviews") or post["path"].endswith("/replies")]
    for place, (post, item) in enumerate(found):
        print(json.dumps({"id": place + 1, "body": item["body"], "login": post["me"]}))


if "--input" in sys.argv:
    with open(posts, "a") as file:
        file.write(json.dumps({"path": path, "data": json.load(sys.stdin), "me": me}) + "\n")
    print(json.dumps({"html_url": "https://github.com/me/shop/pull/1#review"}))
elif path == "user":
    print(me)
elif "/pulls/1/reviews?" in path or "/pulls/1/comments?" in path:
    written(path.split("?")[0].split("/")[-1])
elif "-H" in sys.argv:
    print(subprocess.check_output(["git", "-C", data["base"]["repo"]["clone_url"], "diff",
                                   data["base"]["sha"] + "..." + data["head"]["sha"]], text=True))
elif "/pulls?state=closed" in path:
    print(json.dumps(data["closed"]))
elif path == "repos/{owner}/{repo}":
    print("me/shop")
elif "/compare/" in path:
    old, new = path.split("/compare/")[1].split("...")
    base = subprocess.run(["git", "-C", data["base"]["repo"]["clone_url"], "merge-base", old, new],
                          stdout=subprocess.PIPE, text=True).stdout.strip()
    print(json.dumps({"merge_base_commit": {"sha": base or data["base"]["sha"]}}))
elif "/commits?" in path:
    print(json.dumps([{"commit": {"message": m}} for m in data["messages"]]))
else:
    print(json.dumps(data))

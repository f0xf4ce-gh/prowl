#!/usr/bin/env python3
"""Stands in for `gh api`, reading from $FAKE_GH."""
import json
import os
import subprocess
import sys

data = json.load(open(os.environ["FAKE_GH"]))
path = sys.argv[2]
if path == "repos/{owner}/{repo}":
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

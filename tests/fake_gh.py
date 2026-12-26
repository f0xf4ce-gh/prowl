#!/usr/bin/env python3
"""Stands in for `gh api`, reading from $FAKE_GH."""
import json
import os
import sys

data = json.load(open(os.environ["FAKE_GH"]))
path = sys.argv[2]
if path == "repos/{owner}/{repo}":
    print("me/shop")
elif "/compare/" in path:
    print(json.dumps({"merge_base_commit": {"sha": data["base"]["sha"]}}))
elif "/commits?" in path:
    print(json.dumps([{"commit": {"message": m}} for m in data["messages"]]))
else:
    print(json.dumps(data))

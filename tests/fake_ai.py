#!/usr/bin/env python3
"""Stands in for `claude`, `agy` and `codex`. Answers from $FAKE_ANSWERS and records what it was given."""
import json
import os
import re
import sys
import time

args = sys.argv[1:]
name = os.path.basename(sys.argv[0])
if args == ["models"]:
    print("gemini-pro-orchestrator-x  Orchestrator\ngemini-9-neon-high  Neon\ngemini-9-neon-xhigh  Neon\ngemini-8-xhigh  Old\nclaude-opus  Claude Opus")
    sys.exit()
prompt = args[args.index("-p") + 1] if name == "agy" else sys.stdin.read()
seen = {"tool": name, "token": os.environ.get("GH_TOKEN"), "args": args, "prompt": prompt,
        "changes": open("changes.txt").read() if os.path.exists("changes.txt") else "",
        "links": [f for d, ds, fs in os.walk(".") for f in ds + fs if os.path.islink(os.path.join(d, f))],
        "files": sorted(os.path.relpath(os.path.join(d, f)) for d, _, fs in os.walk(".") for f in fs)}
with open(os.environ["FAKE_LOG"], "a") as log:
    log.write(json.dumps(seen) + "\n")

fields = (json.load(open(args[args.index("--output-schema") + 1])) if name == "codex"
          else json.loads(args[args.index("--json-schema") + 1]))["properties"]
answers = json.load(open(os.environ["FAKE_ANSWERS"]))
kind = "hunches" if "hunches" in fields else "verdict" if "proven" in fields else \
    "same" if "repeat" in fields else "proof"
answer = answers[kind]
if isinstance(answer, list) and kind != "hunches":
    count = sum(1 for line in open(os.environ["FAKE_LOG"]) if json.loads(line).get("kind") == kind)
    answer = answer[min(count, len(answer) - 1)]
    with open(os.environ["FAKE_LOG"], "a") as log:
        log.write(json.dumps({"kind": kind}) + "\n")
if answer == "hang":
    time.sleep(60)
if answer == "fail":
    print("the tool broke", file=sys.stderr)
    sys.exit(1)
if kind == "hunches":
    answer = {"hunches": answer}
marker = re.search(r"BUG-SHOWN-\w+", prompt)
answer = json.loads(json.dumps(answer).replace("MARKER", marker[0] if marker else ""))
if "receipt" in fields:
    answer["receipt"] = answer.get("receipt", open("changes.txt").readline().split()[-1])
if name == "codex":
    with open(args[args.index("--output-last-message") + 1], "w") as file:
        json.dump(answer, file)
print(json.dumps({"structured_output": answer, "is_error": False, "status": "SUCCESS"}))

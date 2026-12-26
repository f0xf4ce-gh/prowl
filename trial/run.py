#!/usr/bin/env python3
"""Review past pull requests and score the results. This sends their public code to the AI and uses its plan.

A report counts as the known bug if its own test passes on the code that later fixed the bug. That fix may
have repaired something else too, so compare the titles printed with the bug in cases.json.
Anything else is listed for a person to judge: it may be a false alarm, or a real bug nobody noticed.
"""
import argparse
import json
import os
import signal
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "src"))

from prowl import ReviewError, agents, cli, processes, sandbox  # noqa: E402
from prowl.checkout import Checkout, PullRequest  # noqa: E402

PACKAGES = os.path.join(HERE, "packages")  # ignored by git
AT_ONCE = 2  # pull requests side by side, each testing up to three hunches


def name(case):
    return f"{case['repo']}#{case['number']}"


def packages(case):
    """Install what a case lists, the way its own developer would have. Kept between runs."""
    wanted = case.get("packages")
    if not wanted:
        return {}
    folder = os.path.join(PACKAGES, name(case).replace("/", "-").replace("#", "-"))
    npm = wanted["with"] == "npm"
    place = "node_modules" if npm else ".venv"
    done = os.path.join(folder, "done")
    if not os.path.exists(done):
        os.makedirs(folder, exist_ok=True)
        commands = [["npm", "install", "--ignore-scripts", "--no-audit", "--no-fund",
                     "--prefix", folder]] if npm \
            else [[sys.executable, "-m", "venv", os.path.join(folder, place)],
                  [os.path.join(folder, place, "bin", "pip"), "install", "-q", "--only-binary", ":all:"]]
        commands[-1] += wanted["names"]
        for command in commands:
            ran = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            if ran.returncode:
                raise ReviewError(f"Couldn't install its packages: {ran.stdout[-300:]}")
        open(done, "w").close()
    return {place: os.path.join(folder, place)}


def fixed_by(fix, findings, dependencies):
    """The findings whose tests pass on the fixed code. Fetched after the review, so the AI can't see it."""
    with cli.workspace() as work:
        project = Checkout(fix, work).project

        def passes(f):
            try:
                return sandbox.run_test(project, f["test_path"], f["test_code"], f["command"], work,
                                        dependencies)[0] == 0
            except ReviewError:  # the fix has a file of that name, so a person has to judge
                return False
        return [f for f in findings if passes(f)]


def try_case(case, reviewer):
    started, log, findings = time.time(), [], []
    result = {"case": name(case), "bug": case.get("bug"), "found": False, "others": [],
              "unchecked": [], "log": log}
    try:
        dependencies = packages(case)
        with cli.workspace() as work:
            job = cli.prepare(PullRequest(case["repo"], case["number"]), agents.pick(set(), reviewer),
                              work, dependencies, log.append, findings.append)
            if not job:
                raise ReviewError("the pull request has no lines to review")
            job.run()
            result["unchecked"] = job.unchecked
        result["seconds"] = round(time.time() - started)
        known = fixed_by(PullRequest(case["repo"], case["fix"]), findings, dependencies) if findings and "fix" in case else []
        result["found"] = bool(known)
        result["matched"] = [f["title"] for f in known]
        result["others"] = [f for f in findings if f not in known]
    except ReviewError as problem:
        result["unchecked"].append(str(problem))
        result["others"] = findings
    result.setdefault("seconds", round(time.time() - started))
    return result


def verdict(result):
    parts = []
    if result["bug"]:
        parts.append("found" if result["found"] else "missed")
    if result["others"]:
        parts.append(f"{len(result['others'])} to judge")
    if result["unchecked"]:
        parts.append("incomplete")
    return ", ".join(parts) or "quiet"


def summary(results):
    buggy = [r for r in results if r["bug"]]
    clean = [r for r in results if not r["bug"]]
    # A review that couldn't finish isn't quiet: it doesn't know.
    quiet = [r for r in clean if not r["others"] and not r["unchecked"]]
    return (f"Known bugs found: {sum(r['found'] for r in buggy)} of {len(buggy)}\n"
            f"Clean ones kept quiet: {len(quiet)} of {len(clean)}\n"
            f"Other reports to judge: {sum(len(r['others']) for r in results)}\n"
            f"Incomplete reviews: {sum(bool(r['unchecked']) for r in results)}")


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--reviewer", choices=list(agents.TOOLS), default="claude")
    parser.add_argument("--only", metavar="TEXT", help="only the cases whose name contains this")
    parser.add_argument("--save", metavar="FILE", help="write every hunch, test and reason here")
    args = parser.parse_args()
    with open(os.path.join(HERE, "cases.json"), encoding="utf-8") as file:
        cases = [c for c in json.load(file) if not args.only or args.only in name(c)]
    sandbox.require()
    signal.signal(signal.SIGTERM, signal.default_int_handler)  # so that stopping it cleans up
    results = []
    pool = ThreadPoolExecutor(AT_ONCE)
    try:
        for result in pool.map(lambda case: try_case(case, args.reviewer), cases):
            results.append(result)
            print(cli.clean(f"{result['case']}: {verdict(result)} ({result['seconds']}s)"), flush=True)
            for title in result.get("matched", []):
                print(cli.clean(f"  matched: {title}"), flush=True)
            for finding in result["others"]:
                print(cli.show(finding), flush=True)
            if args.save:
                with open(args.save, "w", encoding="utf-8") as file:
                    json.dump(results, file, indent=1)
    except BaseException:
        processes.stop_all()
        raise
    finally:
        pool.shutdown(cancel_futures=True)
    print("\n" + summary(results))


if __name__ == "__main__":
    main()

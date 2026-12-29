# Working on Prowl

Prowl is a command-line tool that reviews a GitHub pull request and reports a bug only when a failing test proves it. This page is for people and coding agents.

## Set up

You need a Mac, or Linux with `bwrap` (bubblewrap), and Python 3.9 or newer. There is nothing to install.

Run it from a clone:

```bash
PYTHONPATH=src python3 -m prowl --help
```

Run the tests, which use stand-ins for `gh` and the AI tools and need no accounts or keys:

```bash
PYTHONPATH=src python3 -m unittest discover tests
```

Run one test:

```bash
PYTHONPATH=src python3 -m unittest discover tests -k test_two_bugs_on_one_line
```

## Where things are

| Path | What it does |
|---|---|
| `src/prowl/cli.py` | The commands, and what they print |
| `src/prowl/review.py` | The review: find hunches, disprove, prove, judge |
| `src/prowl/agents.py` | Runs each AI tool read-only, and picks the reviewer |
| `src/prowl/checkout.py` | Copies a pull request safely |
| `src/prowl/watch.py` | Reviews pull requests by itself, on a Mac |
| `src/prowl/post.py` | Comments on GitHub |
| `src/prowl/sandbox.py` | Runs a test with no network or secrets |
| `src/prowl/memory.py` | Saves reviews on this computer |
| `src/prowl/lessons.py` | Keeps what the person taught it about a project |
| `src/prowl/misses.py` | Finds later fixes to code it reviewed |
| `src/prowl/processes.py` | Starts programs, and stops them all together |
| `src/prowl/doctor.py` | Checks the setup |
| `tests/` | The tests and stand-ins |
| `trial/` | Reviews past pull requests and scores the results |
| `docs/guide.md` | The guide for people using Prowl |

`trial/run.py` calls real AI tools and uses your plan. Don't run it unless you mean to.

## Prowl must never

- Report a bug without a failing test that proves it.
- Call a failed or incomplete review clean. It exits with `2` and never prints "Nothing to report."
- Weaken the sandbox, or let an AI tool write files or run commands from a pull request outside it. Treat every pull request as hostile.
- Send code anywhere except the AI tool the person chose. No telemetry.
- Need another package to run. It uses only Python's standard library.

## Changes

- Keep a change small, and add a test for new behaviour. Tests must pass on Python 3.9 and the newest version.
- Make each commit one logical change that can be reverted on its own. Say what it does in the first line, like "Reject a proof that failed on the older code".
- Update `docs/guide.md` when something people see changes.
- The version is `__version__` in `src/prowl/__init__.py`, and nowhere else.

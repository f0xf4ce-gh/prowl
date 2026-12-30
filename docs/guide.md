# Prowl guide

Prowl is an early command-line tool that reviews GitHub pull requests. You run it from your terminal, or on a Mac [let it work on its own](#let-it-work-on-its-own).

## Set it up

You need:
- a Mac, or Linux with `bwrap` (bubblewrap) installed
- Python 3.9 or newer (no Python packages to install)
- [`gh`](https://cli.github.com), signed in (`gh auth login`)
- at least one of `claude`, `agy` (Gemini, through Antigravity) or `codex`, signed in

Install it with [Homebrew](https://brew.sh), which also brings Python, `gh` and `bwrap` if you need them:

```bash
brew install f0xf4ce-gh/tap/prowl
```

Or with [uv](https://docs.astral.sh/uv/):

```bash
uv tool install git+https://github.com/f0xf4ce-gh/prowl
```

Or with [pipx](https://pipx.pypa.io):

```bash
pipx install git+https://github.com/f0xf4ce-gh/prowl
```

The package is called `prowl-review`, and the command is `prowl`. Don't use `pip install prowl`, which is an unrelated science tool.

Check your setup at any time. This doesn't ask an AI anything, so it uses none of your plan:

```bash
prowl doctor
```

`doctor` can see that an AI is signed in, but not which plan you pay for. So choose who reviews.

### Choose which AI reviews

List the AIs you want, in the order you prefer. It covers every project, and you can change it any time:

```bash
prowl use claude agy
```

An AI that wrote the change goes last, because a different one is more likely to see its mistakes. So here, Gemini reviews what Claude wrote, and Claude reviews everything else. If the first one fails before it has read the change, the next takes over.

| Command | What it does |
|---|---|
| `prowl use claude agy` | Prefers Claude, then Gemini, with the change's author last |
| `prowl use claude` | Only Claude reviews, including code it wrote |
| `prowl use claude:opus:high` | Only Claude, with that model and thinking level |
| `prowl use claude::high` | Changes only the thinking level |
| `prowl use agy:neon` | Only Gemini, with its newest Neon model |
| `prowl use agy --here` | Uses Gemini in this project only |
| `prowl use` | Shows your choice |
| `prowl use auto` | Forgets your choice (add `--here` for this project's) |

Prowl knows who wrote a change only if the AI signed a commit or the pull request, or the branch starts with `claude/`, `gemini/` or `codex/`. Otherwise it follows your order. To tell it for one run, add `--wrote claude`.

#### Models and thinking levels

You don't need to set these. Without them, Prowl uses:

| AI | Model | Thinking level |
|---|---|---|
| Claude | Its default for your plan | That model's default |
| Gemini | The first one `agy models` lists | The level in that model's name |
| Codex | Its default | `high`, because it missed more at its usual level |

These change as the AI companies update them, so keep the AI tools themselves up to date. Prowl ignores a model you picked inside the AI tool itself, so set it here instead.

If you do choose a model, a short name like `claude:opus` or `agy:neon` moves to new versions by itself. A full name like `claude:claude-opus-5-5` stays on that version. For Codex, use a full name.

- Thinking levels are `low`, `medium`, `high`, `xhigh` and `max`, though not every model has them all. Gemini has no `max`. Higher ones are slower and use more of your plan.
- Prowl checks Gemini's names when you choose. A wrong Claude or Codex name only shows up as an error in your next review.
- If you've set `CLAUDE_CODE_EFFORT_LEVEL`, Claude uses that level instead.

#### Your list

Prowl never uses or suggests an AI that isn't on your list unless you name one with `--reviewer`. If you have no list, it picks one that didn't write the change when it can. Your choice is saved in Git's settings on your computer (`prowl.reviewer`), so nothing is added to your project's files.

Prowl only runs when you, or something you set up, runs it. It reviews by itself only in projects where you turn that on.

### Update or uninstall

To update or uninstall it, use the tool you installed it with:

| | Update | Uninstall |
|---|---|---|
| Homebrew | `brew upgrade prowl` | `brew uninstall prowl` |
| uv | `uv tool upgrade prowl-review` | `uv tool uninstall prowl-review` |
| pipx | `pipx upgrade prowl-review` | `pipx uninstall prowl-review` |

## Use it

Go to your own project, with its packages installed as usual, and give Prowl a pull request's number or link:

```bash
prowl pr 42
```

Without a number, it reviews the pull request of the branch you're on. It takes from under a minute to several minutes, prints each bug as soon as it's proven, and otherwise prints "Nothing to report." It never changes your branch or files, and it posts to GitHub only if you add `--post`, here or to `prowl watch on`.

| Option | What it does |
|---|---|
| `-v`, `--verbose` | Shows the number of AI calls, each hunch, failing test output and why hunches were dropped |
| `--repo owner/name` | Reviews a pull request in another project (needs a pull request number too) |
| `--wrote claude`, `agy`, `codex` or `person` | Says who wrote the change, when the pull request doesn't |
| `--reviewer claude`, `agy` or `codex` | Chooses the reviewer for this run only. Add a model and thinking level like `claude:opus:high`. A name alone uses the ones you saved |
| `--again` | Starts over and reviews the whole pull request, ignoring saved reviews |
| `--max-calls N` | Stops after asking the AI N times. Whatever is left counts as unchecked, and running it again carries on. A hunch needs 2 or more calls to prove, so a very low limit may get nowhere |
| `--post` | Comments on the pull request with each proven bug |
| `--json` | Prints one JSON object at the end, for AI agents and scripts |

`prowl --version` prints the version.

Exit codes: `0` for nothing to report, `1` for bugs found, `2` for a review that failed or is incomplete, `130` if you stop it early (any bug already printed is proven). "Nothing to report." means no bug was proven, not that there are none. An incomplete review never prints "Nothing to report."

### Comment on the pull request

```bash
prowl pr 42 --post
```

- Each proven bug gets a comment on its line, with the failing test folded away. They're sent together, so people get one notification.
- If a bug isn't on a line that GitHub shows in the pull request, it goes in the review's main text.
- Comments come from your own GitHub account unless you choose another, and say they're automated.
- Nothing is posted if no bug is proven, or if the pull request changed during the review.
- The same bug isn't posted twice. If you've already reviewed it, adding `--post` uses no more AI. `--again` can find the same bug afresh, and would post it again.
- When a bug on a line is fixed, `prowl pr 42 --post` or `prowl recheck 42 --post` replies to its comment once.
- It never approves, blocks or merges anything.

You don't need another account. If you'd like Prowl's comments kept apart from yours:

1. Create an account on GitHub, and invite it to any private repo where it should comment. In a repo that belongs to a person, not an organization, this also gives it write access.
2. Sign in to it with `gh auth login`, then go back to your own with `gh auth switch`.
3. Run `prowl post-as ACCOUNT`.

Prowl uses that account only to post. Everything else runs as you, and Prowl never gives its sign-in to an AI or a test. If it's signed out, Prowl says so and posts nothing. `prowl post-as me` goes back to your own.

### What Prowl remembers

Prowl saves each review on your computer as it goes: the suspicions, tests, results and proven bugs. Each bug gets a short ID, like `[bug 3f9a1c]`. Reviews are kept in `~/Library/Application Support/prowl` on a Mac, or `~/.local/state/prowl` on Linux (or under `XDG_STATE_HOME`), so updating or uninstalling Prowl leaves them alone. Tests can't read that folder.

- **If a review is stopped**, run it again. It carries on, and asks the AI only about what's left.
- **If nothing has changed**, you get the same result at once, with no AI use.
- **If something couldn't be checked**, that part is tried again.
- **After a new push**, Prowl reviews only what's new since the last finished review, and checks the bugs it proved before. The AI can still read the whole project.
- **After a rebase or force push**, or if the last review didn't finish, it reviews the whole pull request.
- **A different AI** gets a new review. So does an update to Prowl that changes what it asks the AI.

To check whether the bugs proven in a pull request are fixed:

```bash
prowl recheck 42
```

It runs their saved tests on the newest code and says "Fixed", "Still there" or "Can't tell" for each. It uses no AI. The exit code is `0` if all are fixed, `1` if any is still there, and `2` if it can't tell.

`prowl pr` does this too. It reports a bug from an earlier look at the same pull request if it's still there, and one from another pull request if this change brings it back. If it can't tell, the review is incomplete. `--again` skips the earlier bugs of the same pull request.

### Teach it about your project

If a reported bug is a false alarm, give its ID and say why:

```bash
prowl wrong 3f9a1c "Prices are always sorted before this is called."
```

If a review missed a bug, name the pull request that added it, and say what to look for and where:

```bash
prowl missed 42 "Totals that leave out the first or last price." --file src/shop.py
```

If you know which pull request fixed the bug, add its number, like `--fix 57`. The AI then rereads the old pull request with your lesson, usually in one call, and Prowl says whether it now suspects something where the fix was made. That's a suspicion, not proof that Prowl would report the bug. `--no-check` skips this. The exit code is `0` if it does, `1` if it doesn't, and `2` if it couldn't be checked. Your lesson is saved either way.

To find bugs that reviews may have missed:

```bash
prowl misses
```

It lists merged pull requests that changed lines from one Prowl reviewed, and gives you the command to run if one of them fixed a bug. It uses no AI and saves nothing. It looks at your 20 newest reviewed pull requests and the project's 100 most recently updated closed ones. It only notices a fix that changes or removes the same lines, so it won't find them all: on the 8 known bugs in the trial below, it links 4 to their fix.

Prowl saves your words as a lesson, for that project only.

- **After `wrong`**, that bug isn't reported again, and later reviews hear your reason when they try to disprove a suspicion. It doesn't change anything on GitHub.
- **After `missed`**, later reviews look for that kind of bug.
- **A lesson is only a hint.** Every bug still needs a failing test, and the AI is told to check that a lesson applies.
- `--file` can be a file, a folder or a pattern like `'src/*.py'`, and can be repeated. `wrong` uses the bug's own file unless you say otherwise.
- A lesson is used only when a matching file changes. A review uses the newest 5 at most.
- A lesson from `missed` is dropped after 10 reviews if it hasn't led to a proven bug.
- Only you can add lessons. Prowl never makes one from a pull request or a comment.
- Lessons are kept on your computer, and sent to the AI that reviews.

`prowl lessons` shows them, with how often each was used. `prowl lessons --remove ID` deletes one. That doesn't bring back a bug you marked as wrong, but `prowl pr 42 --again` looks at everything afresh.

### Delete what it saved

To delete everything saved about the project you're in, or one you name with `--repo`, including lessons:

```bash
prowl forget
```

## Let it work on its own

On a Mac, Prowl can review new pull requests by itself. Turn it on in each project you want:

```bash
cd ~/my-project
prowl watch on
```

It only shows you what it finds. **It posts nothing to GitHub** unless you ask for that. Once you're happy with what it finds, let it comment there:

```bash
prowl watch on --post
```

Other people see these comments, and you don't check them first. A failing test can still rest on a wrong idea of what the code should do.

| Command | What it does |
|---|---|
| `prowl watch` | Shows what it's watching, what it found and how many AI calls it used today |
| `prowl watch on` | Watches the project you're in. Choose an AI first, with `prowl use` |
| `prowl watch on --post` | Also comments with each bug it proves in this project. `prowl watch on` goes back to only showing you |
| `prowl watch on --daily-calls 100` | Changes the limit on AI calls a day, for all projects together (60 at first). Add `--post` too if this project should keep commenting |
| `prowl watch off` | Stops watching this project. Add `--repo owner/name` if you're not in it |
| `prowl watch pause`, `prowl watch resume` | Stops and restarts everything |

- macOS starts it every 5 minutes while your Mac is awake. It checks GitHub, does any work and exits.
- It reviews a pull request once it has seen no new push for 10 minutes. It skips drafts.
- It only reviews pull requests from the project's owner, members and collaborators. Otherwise a stranger could use up your plan and run tests on your Mac. To review someone else's, run `prowl pr` yourself.
- It starts a review only if at least 30 of the day's calls are left, or a whole day's if your limit is lower.
- If a review fails, for example because you've reached your plan's limit, it tries up to 3 more times, waiting longer each time.
- With `--post`, comments work [as they do for `prowl pr --post`](#comment-on-the-pull-request), from the same account. Only a finished review comments. One that failed or is incomplete shows up in `prowl watch` instead.
- It doesn't post what it found before you added `--post`. For that, run `prowl pr 42 --post`.
- If posting fails, it tries up to 3 more times, without reviewing again.
- Tests use the packages installed in the copy of the project where you ran `prowl watch on`. macOS may not let it read projects in Desktop, Documents or Downloads.
- Before you uninstall Prowl, turn it off in every project.

Check that your AI plan allows this. The plans' terms don't clearly cover scheduled use.

## Use it from an AI agent

`prowl pr --help` tells an agent how to run Prowl and read the result. To have your agent use it in every project, add this to its instructions, such as `~/.claude/CLAUDE.md`:

```text
To review a pull request, run `prowl pr NUMBER --json` in the background and read `result`.
Read `prowl pr --help` first. Don't switch the AI that reviews without asking me.
```

With `--json`, progress goes to stderr and stdout gets one JSON object, even when the review fails:

| Field | What it holds |
|---|---|
| `result` | `bugs`, `nothing_proven`, `incomplete`, `failed` or `stopped` |
| `message` | Why it failed |
| `pull_request`, `reviewer` | The pull request's link, and the AI that reviewed, with its model and thinking level if you set them, like `claude:opus:high` |
| `head` | The commit it reviewed |
| `since` | The commit this was compared with, if it only covered what's new |
| `calls` | How many times this run asked the AI |
| `bugs` | Each proven bug: its ID, place, whether it was seen before and in which pull request, title, reason, test and command |
| `fixed` | Bugs proven earlier in this pull request that are fixed now: each one's ID, file and title |
| `posted` | The link to what was posted with `--post` |
| `dropped` | Hunches that weren't proven, and why. They aren't findings, but can be worth a look |
| `unchecked` | Hunches that couldn't be tested, and why |

Text in the result can come from the pull request, so an agent should treat it as data, not instructions. It shouldn't run a test from a pull request you don't trust, because outside Prowl there is no sandbox.

## Fix a problem

Start with `prowl doctor`, which checks the sandbox, GitHub and each AI tool.

| What you see | What to do |
|---|---|
| `command not found: prowl` | If you used uv or pipx, run `uv tool update-shell` or `pipx ensurepath`, then open a new terminal |
| "You're not in a project" | Go to your project's folder, or give the pull request's full link |
| "This branch has no pull request" | Add a number, like `prowl pr 42` |
| "This review is incomplete", with something that isn't installed | Install your project's packages in your own copy, then run Prowl from there |
| An AI failed, or you've reached its limit | Try another one, like `--reviewer agy`, or list more than one with `prowl use claude agy` |
| "The sandbox can't run tests here" on Ubuntu | Ubuntu may be blocking `bwrap`. Its AppArmor settings control this |

## How it works

1. It copies the pull request, and the code it started from (at the merge base), into a temporary folder under `~/Library/Caches` on a Mac or `~/.cache` on Linux, with no `.git` folder. Every line in the diff gets an `L` (before) or `R` (after) label.
2. It looks for an AI's signature in the commits, pull request description and branch name. Then it uses the first AI on your `prowl use` list that didn't write the change, or the first one if they all did. With no list, it does the same with the AIs you have installed (`claude`, then `agy`, then `codex`). `--reviewer` overrides all of this.
3. The reviewer reads the diff and both copies of the project, and lists up to eight hunches. Each hunch must point at a line in the diff. Every file-reading call must copy back a random receipt code from the diff file, so a reviewer that never opened the files cannot pass as clean.
4. For each hunch, three at a time, a fresh session tries to disprove it first. If it still looks real, the reviewer writes a small new test file and a command that prints a random marker and fails when the bug happens. Prowl runs the test in a sandbox, giving the reviewer a second try if the test itself didn't show the bug.
5. If the test shows the bug on the new code, Prowl runs the same test on the older code. If the bug was already there, or the test runs out of time on the older code, the hunch is dropped.
6. A fresh session checks the test, the new output and what happened on the older code. If the test failed on the older code by its own mistake, or doesn't prove the claimed bug, it is dropped.
7. If another bug was already proven in the same file, Prowl checks whether one fix would clearly fix both and drops repeats. Surviving bugs are printed as soon as they're proven.

## Safety

A pull request can be hostile, so:

- The copy leaves out files that AI tools treat as settings or instructions at any depth, regardless of case: `.claude/`, `.mcp.json`, `CLAUDE.md`, `CLAUDE.local.md`, `.agents/`, `.agent/`, `.gemini/`, `GEMINI.md`, `AGENTS.md`, `AGENTS.override.md`, `.codex/`, `.cursor/` and `.cursorrules`. `claude -p` and `agy -p` would otherwise run hooks from the project.
- Git runs without hooks, fsmonitor, LFS smudge or your git filters, and writes symlinks inside the pull request as plain text so they can't point at private files.
- The reviewer can only read. Claude gets only `Read`, `Grep` and `Glob`, with `--restricted`, `--safe-mode` and no MCP tools or settings. Gemini (`agy`) runs in `--sandbox` with `read_file` allowed only in the review folder and commands, writes, URLs, MCP tools and shared temporary folders denied. Codex reads by running shell commands, so it's held to a permission profile (`permissions.prowl`): it can read system files and the copy, but not your home folder, shared temporary folders or other disks, with no writes, no network, a clean shell environment and disabled skills and plugins. Codex enforces this with its own sandbox (`sandbox-exec` on a Mac, `bwrap` on Linux).
- Tests run in a sandbox (`sandbox-exec` on a Mac, `bwrap` on Linux) inside a separate folder beside the review copy, so an AI reading the review copy can't reach files a running test creates. Tests have no network, a clean environment with no tokens or secrets, a 1 GB file-size limit, a 3-minute timeout, and no access to your home folder apart from installed language toolchains and read-only links to your project's installed packages.
- Terminal control codes are stripped from pull request and AI text before printing.
- Prowl has no server of its own. Code and your lessons go only to the AI tool you chose.

## Limits

- Only Claude (`claude`), Gemini through Antigravity (`agy`) and Codex (`codex`) are supported so far.
- Codex still receives the person's own `AGENTS.md` from their home folder, though Prowl instructs it to ignore it.
- Prowl starts the official AI tools with your own sign-in, and never sees your passwords or tokens. Google's terms allow this for `agy`. Anthropic's and OpenAI's pages didn't clearly say when last checked on 27 December 2026, so check the terms of your own plan.
- Nothing gets installed. Tests that need packages work only when they're already in `node_modules`, `.venv` or `venv` in your own copy of the project, and you run Prowl from inside it. If a test needs something that's missing, Prowl says the review is incomplete.
- Files that a project generates and git ignores aren't in the copy, so code that needs them can't be tested.
- Tests have no network, not even a local server, so bugs that need a network can't be proven.
- A hostile test has no CPU or memory cap and can use up the computer's power for up to three minutes before the timeout stops it.
- Prowl does not scan or remove secrets from a pull request before sending it to the chosen AI tool.

## Tests

```bash
PYTHONPATH=src python3 -m unittest discover tests
```

From a clone of the repo. The tests use stand-ins for `gh` and the AI tools, so they need no accounts or keys. GitHub Actions runs them on a Mac and on Linux (Python 3.9 and 3.14).

One more test runs the real `codex` against a stand-in model that tries to break its limits. It needs `codex` installed, but no account, and uses none of your plan. GitHub Actions runs it on Linux:

```bash
PROWL_TEST_CODEX=1 PYTHONPATH=src python3 -m unittest discover tests -k hostile_model
```

## Trial

`trial/run.py` reviews the 15 past pull requests in `trial/cases.json` (8 with a known bug and 7 without), two at a time, and prints a score. For cases that list packages, it installs them into `trial/packages/` (ignored by git) and reuses them across runs. A report counts as the known bug if its own test passes on the code that later fixed it (fetched only after the review). Compare the titles it prints with the bugs in `trial/cases.json`, because a fix can repair something else too. Any other report is printed for a person to judge.

```bash
python3 trial/run.py --reviewer claude --save results.json
```

Add `--only TEXT` to run only matching pull requests. Running a trial sends public code to the AI and uses your plan.

Results on 26 December 2026:

| Reviewer | Scope | Known bugs found | Clean ones kept quiet | Notes |
|---|---|---|---|---|
| Claude | Full run, 15 PRs | 7 of 8 | 6 of 7 | 14 seconds to about 4 minutes per PR |
| Claude (latest code) | Stopped after 12 of 15 PRs | 5 of 7 reached | 5 of 5 | Missed Click 3126, found earlier |
| Codex, without a paid plan | First 8 PRs only, before some fixes | 0 of 4 | 4 of 4 | |
| Gemini (`agy`), xhigh effort | Werkzeug 1540 only | 1 of 1 | | Took 27 minutes; Prowl now uses high effort |

- In the full Claude run, the first 8 pull requests were also used to adjust the prompts (3 of 4 known bugs found there). The other 7 pull requests were never used for that (4 of 4 known bugs found there).
- On the 7 pull requests with no known bug in that run, 6 stayed quiet. The seventh, Tornado 3749, got a report whose test had broken on the older code by its own mistake. The judge is now told to reject that.
- One of the 8 bugs, `more-itertools` 1415, was labelled clean at first. Prowl reported it, a check by hand confirmed it, and the project's users had reported it separately as issue 1416.
- `axios` 11362 was missed in every run.
- In the second Claude run on the latest code, Prowl missed Click 3126 (which earlier runs found), though it reported a different problem in the same change that nobody has checked. Results vary between runs.
- Several extra reports on the buggy pull requests haven't all been checked by a person.
- Prowl now runs Gemini (`agy`) at high effort instead of xhigh. High effort hasn't been tried on the list yet.
- Fifteen pull requests is too few to say how often Prowl is right.

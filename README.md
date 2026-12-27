# Prowl

A code reviewer that stays quiet until it can prove a bug.

Prowl reviews a GitHub pull request from your terminal, using the AI tools and plans you already have. It reads the change and the whole project, tries to disprove each hunch, then writes a test for the ones that hold up. You hear about a bug only when that test fails on the new code. Otherwise it prints "Nothing to report."

- **Quiet.** No style comments, scores or summaries.
- **Your choice of AI.** List the ones you prefer with `prowl use`, and change it any time. When it can, Prowl picks one that didn't write the change.
- **Local.** There is no Prowl server. Code goes only to the AI tool you choose, and tests run in a sandbox with no network.

**Status:** early. Expect rough edges, and see the [roadmap](ROADMAP.md) for what's next.

## Install

You need:
- a Mac, or Linux with `bwrap` (bubblewrap)
- Python 3.9 or newer
- [`gh`](https://cli.github.com), signed in
- at least one of `claude`, `agy` (Gemini, through Antigravity) or `codex`, signed in

With [Homebrew](https://brew.sh), which also brings Python, `gh` and `bwrap` if you need them:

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

Don't use `pip install prowl`. That's an unrelated science tool.

## Use

Check your setup, which uses none of your AI plan:

```bash
prowl doctor
```

Choose which AI reviews. You do this once, for all your projects:

```bash
prowl use claude
```

Then go to one of your projects and review a pull request:

```bash
prowl pr 42
```

AI agents and scripts can add `--json`. [The guide](docs/guide.md) covers choosing an AI, agents, options, updating, fixing problems, how it works and safety.

## Limits

- "Nothing to report." means no bug was proven, not that there are none.
- Tests can only use packages you've already installed in your copy of the project, and have no network.
- Prowl starts the official AI tools with your own sign-in. Check that your plan's terms allow this. [More in the guide](docs/guide.md#limits).

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). Report security problems [privately](SECURITY.md).

## License

[MIT](LICENSE)

# Security

Prowl runs code from pull requests in a sandbox, so security reports matter a lot here.

## Report a problem

[Report it privately on GitHub](https://github.com/f0xf4ce-gh/prowl/security/advisories/new). Please don't open a public issue.

Say what a hostile pull request could do, how to reproduce it, and your system and `prowl --version`. This is a small project, so replies may take a few days.

## What counts

For example, a pull request that can:
- read files or secrets outside its own copy, or use the network from a test
- write or run anything outside the sandbox
- make an AI tool do more than read the review folder
- control your terminal through Prowl's output

[The guide](docs/guide.md#safety) explains the protections and [known limits](docs/guide.md#limits). For example, a test can use a lot of CPU and memory for up to three minutes.

## Supported versions

Only the newest release gets fixes.

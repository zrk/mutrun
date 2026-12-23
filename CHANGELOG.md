# Changelog

## 0.1.0

The first release.

- Runs a plan of mutants, a TOML file, against a commit: each mutant in a clean git worktree,
  several at once.
- Says for each mutant whether the tests killed it for the expected reason, let it survive or
  failed for another reason; `result.json` holds the same.
- Checks first that every test command is green on the clean tree and, for unittest, pytest and
  vitest, that it ran a test.
- Removes its clones at the end and on Ctrl-C, `TERM` or `HUP`.
- Needs Python 3.11 and git 2.30, or newer, on Linux or macOS.

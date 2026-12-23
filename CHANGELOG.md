# Changelog

## Unreleased

- The README corrects what it says about the witness of a first look, of unittest and of
  node:test, and its setup for `node_modules` works without a `.bin` or a workspace.

## 0.1.1

What field runs showed.

- A file that is gone a second later, as a file watcher leaves one, no longer takes a clone out
  of use and its mutants with it.
- The first line, on stderr, comes before any clone is made: the number of mutants and
  baselines, the commit and the output directory.
- The line of a baseline that is not green names its log.
- The README says what is no witness, how to take a first look when you do not know the failing
  test yet, how to set up `node_modules`, how long `--timeout` should be and how to run a few
  mutants again.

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

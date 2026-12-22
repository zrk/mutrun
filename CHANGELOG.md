# Changelog

## 0.1.0

The first version with a number.

- A baseline in which unittest, pytest or vitest ran no test is red, not green; `green` in a
  `[suite.NAME]` is a text that the baseline has to print.
- An interrupt ends a test that is deaf to `TERM` within seconds, not at its timeout.
- A failure before the first step, such as an `--out` that cannot be made, exits 3, not 1.
- `-h` and the README name the trap of an editable install and the way around it.
- `--version`.

# mutrun

`mutrun` runs a plan of mutants that a reviewer wrote, with no model in the loop. The reviewer
reads a change and writes the plan: every mutant is one exact text edit of one file and the
test command that has to catch it. Without mutrun, an agent carries such a plan out by hand —
edit, run, write down, put back — for about 0.3 $ and two minutes a mutant. `mutrun PLAN.toml`
does the same in the seconds the tests take. It makes no mutants itself.

A plan of two mutants:

```toml
repo = "/tmp/demo"

[[mutant]]
id = "M1"
file = "calc.py"
old = "return a + b"
new = "return a - b"
test = "python3 -m unittest test_calc"
witness = "add is wrong"      # what the failing test has to print

[[mutant]]
id = "M2"
file = "tool.sh"
old = "exit 2"                # the exit without a name
new = "exit 3"
test = "sh test_tool.sh"
witness = "FAIL"
```

```
$ mutrun plan.toml; echo "exit $?"     # a real run, the paths shortened
baseline test-2: green 0.0s, 1 mutant: sh test_tool.sh
baseline test-1: green 0.1s, 1 mutant: python3 -m unittest test_calc
M2 SURVIVED 0.1s test: sh test_tool.sh
M1 killed 0.2s test: python3 -m unittest test_calc
mutrun: 2 mutants, 1 met the expectation, 1 did not: killed 1, survived 1; 2 baselines; wall 0.6s; out /tmp/mutrun-x1
exit 1
```

M1 is caught by the test meant for it. M2 is a hole in the tests: none of them calls `tool.sh`
without a name. [A worked example](#a-worked-example) shows the other verdicts.

The reviewer can be a person or a coding agent: mutrun only needs the plan. It suits agents
well, because the plan says exactly what each test is supposed to catch, and the verdicts come
back as `result.json` rather than as a story.

## Install

One file, `bin/mutrun`: Python 3.11 or newer (for `tomllib`), the standard library only, and
git. Linux and macOS; Windows is not supported, since mutrun relies on process groups and POSIX
signals.

```
git clone https://github.com/zrk/mutrun
ln -s "$PWD/mutrun/bin/mutrun" ~/.local/bin/mutrun    # or any directory on PATH
mutrun -h
```

## Calling it

```
mutrun [--jobs N] [--timeout SEC] [--out DIR] [--keep] PLAN.toml
mutrun --version        # what changed in it: CHANGELOG.md
```

| option | meaning |
|---|---|
| `--jobs N` | clones that run at once, default 4; never more clones than mutants |
| `--timeout SEC` | seconds for one test run or one gate, default 300; the setup gets this or 600, the longer |
| `--out DIR` | a new or an empty directory outside the repo for the logs, `result.json` and the clones; default a new `mutrun-*` directory in `TMPDIR`, named in the summary line |
| `--keep` | the clones stay at the end, and each is named with the `git worktree remove` that takes it away; one that a test left dirty stays as it is, and needs `--force` there |

| exit | when |
|---|---|
| 0 | every mutant met its expectation |
| 1 | a mutant did not |
| 2 | the plan or the command line cannot be used; nothing has been made then, no directory, no clone |
| 3 | mutrun failed in itself (an exception, `result.json` not written) or left a clone behind; stderr and `result.json` say what. The verdicts of such a run are not to be trusted as a whole |
| 130 | Ctrl-C, `TERM` or `HUP` |

`-h` says the same. 1 is about the code under test, 3 about mutrun: a caller that sees 3 has
learnt nothing about the plan.

## The plan

```toml
repo = "/abs/path/to/a/git/worktree"   # the code under test; its working tree and index are never touched
ref = "HEAD"                            # the commit the clones are made of, read once at the start
cwd = "worker"                          # where setup, gates and tests run, relative to the tree; default "."
setup = "uv sync --locked"              # once per clone, optional
check = { ".sh" = ["sh -n {file}", "dash -n {file}"], ".py" = ["python3 -m py_compile {file}"] }

[suite.start_line]                      # a focused set of tests, chosen for a group of mutants
run = "uv run pytest -q -x tests/test_start_sh.py -k 'start or front'"
green = "7 passed"                      # text the baseline has to print, or it is not green; optional

[[mutant]]
id = "M1"
file = "worker/bin/start.sh"
old = '''[ -f "$START" ] || [ -L "$START" ]'''
new = '''[ -e "$START" ]'''
suite = "start_line"                    # or test = "…", a command of its own; exactly one of the two
witness = "assert (2, [])"              # text the failing run has to print; required with "killed"
expect = "killed"                       # default; "survived" when the reviewer found no test for it
```

- `repo` is the top of a git worktree, an absolute path. `ref` names a commit there; `cwd` has
  to be a directory of it.
- `check` gives the syntax gates by the last suffix of the file (`".sh"`, `".py"`; `""` for a
  file without one). `{file}` becomes the absolute path of the mutated file, quoted for the
  shell. A gate has to pass on the clean file too, or every mutant of that suffix is `invalid`.
- `[suite.NAME]` with `run`: a set of tests that several mutants share. The mutants still go
  one at a time, each in a run of its own; they share the command, never the edit. `green` is
  a text that the clean run has to print, for a runner whose empty run mutrun does not know
  (see "What happens"), or to hold the number of tests. It is looked for anywhere in the
  output, so `7 passed` is found in `17 passed` too; with `pytest -q`, whose last line starts
  with the number, `green = "\n7 passed"` is exact. An inline `test` has no `green`: make it a
  suite.
- `[[mutant]]`: `id` (letters, digits, `.`, `_`, `-`; it names the log, so `M1` and `m1` are
  one id), `file` (relative to the tree, no `..`), `old` (not empty), `new` (may be empty), one
  of `suite` and `test`, `witness` and `expect` as above.
- A mutant expected to be `killed` has to have a `witness`. Without one, any red run counts as
  the kill, and a red run is cheap: a suite that cannot run beside a copy of itself (a fixed
  port, a shared temp file, a database) is green at its baseline, a single run, and red under
  every mutant once `--jobs` runs several of them side by side. Each of those reds would read
  as `killed`; with the witness they read as `accidental`. A mutant expected to survive needs
  none.
- Every command goes to `/bin/sh -c`, with the environment of the caller minus the variables
  that point git elsewhere (`GIT_DIR`, `GIT_WORK_TREE`, `GIT_INDEX_FILE` and the like).
- A key the format does not know, a mutant with both `suite` and `test` or with neither, an
  unknown suite, an id given twice in any letter case, a `killed` mutant without a `witness`,
  a wrong type or a file that is no TOML: exit 2, one line on stderr that names the place.
- TOML strings: `'''…'''` takes the text as it is, quotes and backslashes too; a newline right
  after the opening `'''` is dropped. A file with CRLF line ends needs `\r\n` in `old`.

## What happens

1. `--jobs` clones, each `git worktree add --detach` of the commit under `DIR/clones/`, made
   one after the other, then the `setup` in each, at once. A setup that fails or leaves
   `git status` not empty takes its clone out of use (`DIR/setup/<clone>.log`). mutrun asks
   `git status --porcelain --untracked-files=all`, so that every untracked file shows, whatever
   `status.showUntrackedFiles` says.
2. The baselines: every distinct test command, once on the clean tree, the clones sharing the
   work. A suite that ten mutants use runs once; so does a `test` that two mutants share. A
   filter that matches no test can exit 0, and every mutant would then survive; so a baseline
   in which unittest (`Ran 0 tests`), pytest (`no tests ran`, nothing but `3 deselected`, or a
   mere `3 tests collected`) or vitest (none, or all of them skipped or left out) says that it
   ran no test is red (`no test ran`), and so is one without the `green` text of its suite. When
   a command calls several of them, one that ran a test is enough.
   A unittest or pytest run whose tests were all skipped is green, and the plan key
   `green = "…"` is the way to demand more: a test that ran and skipped one of its subtests can
   read the same there. `green = " passed"` asks pytest for a test that passed, `green = "OK\n"`
   asks unittest for a run without a skip: with one the line is `OK (skipped=1)`.
3. The mutants, the clones sharing the work, each mutant on its own:
   1. `old` has to start exactly once in `file`, overlaps counted, and `file` has to be a
      tracked plain file inside the tree, no symlink; otherwise `not-applicable`.
   2. The text is replaced, the bytecode Python cached for the file is removed (see below), and
      the gates of its suffix run; one that fails or times out makes it `invalid`.
   3. The test command runs in `cwd`, in a process group of its own, its output in
      `DIR/<id>.log`. After a timeout the group gets `TERM`, `KILL` two seconds later; what a
      test that ended by itself left running in its group is ended the same way, so that it
      cannot write into the clone later.
   4. Put back: mutrun writes the bytes it read, `git checkout -- <file>` runs, the bytes are
      compared and `git status` has to be empty. Otherwise the clone is not used any more and
      stderr says why; its mutants go to the other clones.
4. The clones are removed with `git worktree remove`, never `--force`. One that git refuses
   stays where it is; stderr, the summary line (`clones left: N`) and `result.json`
   (`clones_left`) say so, and the exit is 3.

mutrun's own git runs with `core.hooksPath=/dev/null`, so no hook of the repo runs, and with
`--literal-pathspecs`.

## Ways out

The running tests are ended (`TERM`, two seconds later `KILL`), the clones removed and
`result.json` written on every way out that the process can catch:

- the end of the run;
- Ctrl-C, `TERM` or `HUP` (exit 130; what had not run is `not-run (interrupted)`); a signal
  that comes while `git worktree add` runs waits until it ends, so that no clone is left
  unnamed. Once the cleanup has begun, after the first signal or after the last mutant, these
  signals are ignored, so that a second one cannot cut it short;
- an exception inside mutrun, in the main thread or in the thread of a clone (exit 3; the
  traceback is in `result.json` under `failures`); a clone whose thread failed is not used
  again. One before the first step, such as an `--out` that cannot be made or no `git` on the
  `PATH`, exits 3 too, with the traceback on stderr alone: there is no `result.json` yet;
- a reader that goes away, as in `mutrun plan.toml | head -3`: the lines stop, the run goes on
  to the end, and the exit is that of the verdicts.

`KILL`, of mutrun or of its process group by a harness timeout, cannot be caught. Every test
runs in a session of its own, so it runs on to its own end, the mutant stays in its clone and
the clones stay registered with git. To clean up after it:

```
git -C REPO worktree remove --force DIR/clones/c1    # for every clone under DIR/clones
git -C REPO worktree prune
```

Run a long plan in the background rather than under a tool's timeout.

Why mutrun writes the bytes back before git: a test that sets the mtime of the file back can
leave the mutant with the size and mtime the index holds, and `git checkout` then takes it for
the clean file. Why the bytecode goes: Python takes `__pycache__/<name>.*.pyc` when the whole
seconds of the mtime and the size match, so an edit of the same size, `+` to `-`, made in the
second the cache was written, would run the code from before it. The tests reproduce both.

## Verdicts

| verdict | when | met when `expect` is |
|---|---|---|
| `killed` | the test exited non-zero, and the witness is in its output (or, for a mutant expected to survive, none was given) | `killed` |
| `survived` | the test exited 0 with the mutant in place | `survived` |
| `accidental` | the test exited non-zero without the witness: red for another reason | never |
| `invalid` | a gate failed, the test was not run | never |
| `not-applicable` | `old` is not there exactly once (the count is given), or the file is not a tracked plain file | never |
| `timeout` | the test ran longer than `--timeout` | never |
| `broken-baseline` | on the clean tree the test command is red, times out, runs no test or lacks its `green` text, so its mutants are not run | never |
| `not-run` | no clean clone was left, or the run was interrupted | never |

The witness is looked for in what the test printed, not in the header of the log nor in what
a gate printed. Take text that only the intended failure prints: the node id of the failing
test (`FAILED tests/test_start_sh.py::test_start_line`), the message of the assert or the values
it compares. A traceback prints the source line of the assert whatever went wrong in it, so
the text of that line also turns up when the test crashes there for another reason, and an
`accidental` passes for `killed`. Prefer these to the wording of a shell's error, which
depends on the machine: a witness `apply: `, written for the shell's complaint that there is
no `apply` command, misses on macOS, where `/usr/bin/apply` exists and prints `usage: apply …`;
mutrun then rightly says `ACCIDENTAL`.

What else makes a verdict lie, beyond the reach of mutrun:

- The test has to run the files of the clone. A suite that runs an installed copy, or a copy
  that an environment variable points at, never sees the mutant: every mutant survives. The
  usual case is an editable install, see below.
- The exit status has to carry the failure. `pytest … | tee log`, `a; b` or a script without
  `set -e` can exit 0 after a red test: the kill reads as `survived`, and the baseline cannot
  tell.
- A gate must not leave files behind. `python3 -m py_compile {file}` writes bytecode beside
  the file; mutrun removes it for a `.py` file, not for a Python script without the suffix,
  and where `__pycache__` is not ignored the clone is taken out of use after its first mutant.
  A gate that compiles in memory leaves nothing:
  `python3 -c "import sys; compile(open(sys.argv[1], 'rb').read(), sys.argv[1], 'exec')" {file}`.

### The trap of an editable install

A test that starts the package through a `.venv` of the working tree, where the package is
installed with `pip install -e` or by `uv sync`, imports the working tree and not the clone:
the mutant is never run, and it falsely survives. Two things help.

Put a surely deadly mutation first in the plan, such as a `raise` in place of the first line
of a function that every test calls, for each suite. When it survives, the tests do not run
the clone, and no other `survived` of that suite means anything.

Let `setup` make a temporary venv in the clone, whose `.pth` file puts the clone first and the
packages of the real venv after it. Python does not read the `.pth` files of a directory that a
`.pth` file names, so the editable install of the real venv stays out:

```toml
setup = '''
main=/abs/path/to/repo/.venv/bin/python
site='import site; print(site.getsitepackages()[0])'
"$main" -m venv --without-pip .venv && echo '*' > .venv/.gitignore &&
{ echo "$PWD/src"; "$main" -c "$site"; } > "$(.venv/bin/python -c "$site")/clone.pth"
'''

[suite.demo]
run = ".venv/bin/python -m pytest -q tests"    # the python of the clone, by a relative path
```

`$PWD/src` is the directory that holds the package, `$PWD` where there is no `src`. Start tools
as `.venv/bin/python -m NAME`: the scripts in the `bin` of the real venv start its python, and
so the trap is back. The venv goes with the clone.

## Output

- stdout, a line per baseline as it ends, with its seconds, so that a set too slow to be
  focused shows: `baseline suite start_line: green 4.1s, 2 mutants`, and for an inline test
  `baseline test-1: RED (exit 1) 0.3s, 1 mutant: <command>`. The other reasons in the brackets
  are `no test ran` and `green text not found`.
- stdout, a line per mutant as it ends: `M1 killed 3.2s suite start_line`,
  `M7 SURVIVED 1.0s test: <command>`. The verdict is in capitals when the expectation was not
  met; the reason follows in brackets, `M9 ACCIDENTAL (witness not found) …`.
- stdout, last: `mutrun: 9 mutants, 7 met the expectation, 2 did not: killed 6, survived 2,
  accidental 1; 3 baselines; wall 14.2s; out DIR`. After `3 baselines` it adds `clones left:
  N` and `mutrun failed: N` when there are any.
- stderr: clones taken out of use, kept or not removed; an interrupt; a failure of mutrun.
- `DIR/result.json`, written before the summary line: the plan, the commit, the counts, `met`
  and `total`, the wall time, the exit code, `interrupted`, `failures` (what went wrong inside
  mutrun) and `clones_left` (their paths); each baseline with its suites, command, verdict,
  seconds, log and mutants; each mutant with `id`, `file`, `verdict`, `detail`, `seconds`,
  `suite`, `test`, `witness`, `expect`, `met` and `log`; each clone and whether it was removed.
- `DIR/<id>.log` per mutant, also one that was not run; `DIR/baseline/suite-<name>.log` and
  `DIR/baseline/test-<n>.log`; `DIR/setup/<clone>.log`.

## A worked example

The tree of the tests, `tests/test_mutrun.py`: `calc.py` with `add` and its
unittest, whose message is `"add " + "is wrong"`; `tool.sh`, which greets a name and exits 2
without one, and `test_tool.sh`, which calls it with a name only.

```toml
repo = "/tmp/demo"
check = { ".sh" = ["sh -n {file}"], ".py" = ["python3 -m py_compile {file}"] }

[suite.calc]
run = "python3 -m unittest -q test_calc"

[[mutant]]
id = "M1"
file = "calc.py"
old = "return a + b"
new = "return a - b"
suite = "calc"
witness = "add is wrong"

[[mutant]]
id = "M2"
file = "calc.py"
old = "def add(a, b):"
new = "def add(a, b, c):"
suite = "calc"
witness = "add is wrong"

[[mutant]]
id = "M3"
file = "tool.sh"
old = "exit 2"
new = "exit 3"
test = "sh test_tool.sh"
expect = "survived"   # no test calls tool.sh without a name

[[mutant]]
id = "M4"
file = "tool.sh"
old = 'echo "hello, $1"'
new = 'echo "hello, $1'
test = "sh test_tool.sh"
witness = "FAIL: greeting is"
```

```
$ mutrun --out /tmp/demo-run plan.toml; echo "exit $?"     # a real run, the paths shortened
baseline test-1: green 0.0s, 2 mutants: sh test_tool.sh
baseline suite calc: green 0.0s, 2 mutants
M4 INVALID (gate exit 2: sh -n {file}) 0.1s test: sh test_tool.sh
M3 survived 0.1s test: sh test_tool.sh
M1 killed 0.1s suite calc
M2 ACCIDENTAL (witness not found) 0.1s suite calc
mutrun: 4 mutants, 2 met the expectation, 2 did not: killed 1, survived 1, accidental 1, invalid 1; 2 baselines; wall 0.4s; out /tmp/demo-run
exit 1
```

M1 is caught by the assert meant for it. M2 turns the test red with a `TypeError`, not with
the assert: the test does not hold the arity of `add`, and the witness says so. M3 survives as
the reviewer said it would; expected to survive, it needs no witness. M4 does not parse, so no
test ran for it. The lines come in the order the mutants end; `result.json` keeps the order of
the plan.

## Known limits

- It runs the plan and makes no mutants: a generator for the changed lines of a diff would
  have to write the plan.
- A process a test starts in a session or a process group of its own outlives the run of that
  test; only its own group is ended. No test of mutrun checks that no process is left after an
  ordinary run.
- The clones see what the commit has: submodules are not checked out, ignored files such as
  `.venv` or `node_modules` are not there until `setup` makes them.
- Ignored files never show in `git status`: what one mutant's run leaves there (a build
  output, `.pytest_cache`) stays in the clone for the next mutant. A build that trusts it by
  something other than the mtime can carry one mutant into the next one's test.
- `ref` is a commit: uncommitted work in `repo` is not under test, and nothing warns. A plan
  written against a dirty tree gives `not-applicable` at best, verdicts about older code at
  worst.
- `old` and `witness` made of white space only are refused as empty, so a mutant that only
  takes away an indentation or a blank line cannot be written.
- Bytecode is removed only from `__pycache__` beside the file. With `PYTHONPYCACHEPREFIX` set
  the cache is elsewhere, and the race above is open again.
- After a test that ended by itself, its process group is signalled by the pid of its leader,
  who has been reaped. A pid taken again at once by the leader of another clone's test would get
  that `TERM`; it needs the pid space to wrap within microseconds.
- The tests never exercise a signal during the setup or a gate, a second signal, a `file` that
  cannot be read, lies outside the tree or is no file, `cwd` other than `.` and `ref` other
  than `HEAD`.
- A signal in the instant between the start and the first step, or a second one in the instant
  before the cleanup ignores them, ends mutrun with 130 and nothing more than an empty `DIR`,
  or with the cleanup not done.
- Every clone is a full checkout: for a large tree `--jobs` times its size on disk.

## Tests

```
python3 -B tests/test_mutrun.py                  # all of them; the last line is "passed: N  failed: M"
python3 -B tests/test_mutrun.py Verdicts.test_killed
MUTRUN_UNDER_TEST=/path/to/mutrun python3 -B tests/test_mutrun.py    # another copy
```

They cover every verdict, the exit codes, suites and their baselines, a baseline that ran no
test, plans that cannot be read, two jobs at once, the source repo left untouched, the clones removed or kept, a dirty
clone, a failed setup, the git of the caller and stale bytecode; and the ways out: `INT`,
`TERM` and `HUP`, a test deaf to `TERM`, a signal while a clone is made, a reader that goes
away and an exception in mutrun. After every test, no clone is left that the test did not mean to leave.

The tests make their git repositories in `TMPDIR`, with `GIT_CONFIG_GLOBAL=/dev/null` and
`GIT_CONFIG_NOSYSTEM=1`, and remove them; no test runs `mutrun` against a real project.
`.github/workflows/tests.yml` runs them on Ubuntu and macOS for every push and pull request,
with Python 3.11 and the newest one.

## License

MIT, see [LICENSE](LICENSE).

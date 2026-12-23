# mutrun

A mutant is a small deliberate bug: if your tests still pass with it in place, they have a
hole. `mutrun` runs a list of such bugs, a plan that you or a coding agent wrote, each in a
clean copy of a commit, and says which ones the tests notice. Every mutant is one exact text
edit of one file and the test command that has to catch it; the verdicts are lines on stdout
and a `result.json`.

## Before you use it

- It needs Python 3.11 or newer, git 2.30 or newer, and Linux or macOS. It is one file,
  `bin/mutrun`, with the standard library only. Windows is not supported.
- It is not for finding mutants, since it generates none, nor for code that is not committed.
- A plan is shell code: it runs with your rights and your environment, in no sandbox. Run only
  plans you trust, and no tests that reach a real database or service: the clean copy protects
  your files, nothing else.
- It writes logs and up to `--jobs` full checkouts to a new `mutrun-*` directory in `TMPDIR`.
  The checkouts go at the end, the logs stay until you delete them. While it runs, the checkouts
  are registered as worktrees in the `.git` of your repo; mutrun does not touch your files, index
  and branches.

## Install

```
git clone https://github.com/zrk/mutrun
mkdir -p ~/.local/bin
ln -s "$PWD/mutrun/bin/mutrun" ~/.local/bin/mutrun
export PATH="$HOME/.local/bin:$PATH"
mutrun --version
```

Any directory on `PATH` will do. Where `~/.local/bin` is not on it yet, add the `export` line to
the profile of your shell.

## First run

This makes a small repository, `demo`, whose only test calls `add` and not `sub`, and a plan
beside it with a bug in each:

```
mkdir demo && cd demo && git init -q
echo '__pycache__/' > .gitignore
printf 'def add(a, b):\n    return a + b\n\ndef sub(a, b):\n    return a - b\n' > calc.py
cat > test_calc.py <<'EOF'
import unittest, calc
class T(unittest.TestCase):
    def test_add(self):
        self.assertEqual(calc.add(2, 3), 5, "add is " + "wrong")
EOF
git add . && git -c user.name=demo -c user.email=demo@example.invalid commit -qm demo
cat > ../plan.toml <<EOF
repo = "$PWD"

[[mutant]]
id = "M1"
file = "calc.py"
old = "return a + b"
new = "return a - b"
test = "python3 -m unittest test_calc"
witness = "add is wrong"

[[mutant]]
id = "M2"
file = "calc.py"
old = "return a - b"
new = "return a + b"
test = "python3 -m unittest test_calc"
witness = "sub is wrong"
EOF
mutrun ../plan.toml
```

It exits 1 and prints, the mutants in the order they end:

```
mutrun: 2 mutants, 1 baseline, commit 1ae8ebc01234, out /tmp/mutrun-wb4ky45w
baseline test-1: green 0.1s, 2 mutants: python3 -m unittest test_calc
M1 killed 0.1s test: python3 -m unittest test_calc
M2 SURVIVED 0.1s test: python3 -m unittest test_calc
mutrun: 2 mutants, 1 met the expectation, 1 did not: killed 1, survived 1; 1 baseline; wall 0.3s; out /tmp/mutrun-wb4ky45w
```

M1 is caught by the test meant for it: the test failed and printed the `witness`. M2 is a hole:
no test calls `sub`.

mutrun tests a commit, not your working tree: commit the code and the tests first, also the
test that closes such a hole. Uncommitted work is not seen, and nothing warns.

Two more mutants, and a syntax check of every mutated `.py` file, show other verdicts:

```
cat >> ../plan.toml <<'EOF'

[[mutant]]
id = "M3"
file = "calc.py"
old = "def add(a, b):"
new = "def add(a, b, c):"
test = "python3 -m unittest test_calc"
witness = "add is wrong"

[[mutant]]
id = "M4"
file = "calc.py"
old = "return a + b"
new = "return (a + b"
test = "python3 -m unittest test_calc"
witness = "add is wrong"

[check]
".py" = ["python3 -m py_compile {file}"]
EOF
mutrun ../plan.toml
```

```
mutrun: 4 mutants, 1 baseline, commit 1ae8ebc01234, out /tmp/mutrun-e3qxtvc8
baseline test-1: green 0.1s, 4 mutants: python3 -m unittest test_calc
M4 INVALID (gate exit 1: python3 -m py_compile {file}) 0.1s test: python3 -m unittest test_calc
M3 ACCIDENTAL (witness not found) 0.2s test: python3 -m unittest test_calc
M2 SURVIVED 0.2s test: python3 -m unittest test_calc
M1 killed 0.2s test: python3 -m unittest test_calc
mutrun: 4 mutants, 1 met the expectation, 3 did not: killed 1, survived 1, accidental 1, invalid 1; 1 baseline; wall 0.5s; out /tmp/mutrun-e3qxtvc8
```

M3 turns the test red with a `TypeError`, not with the assert, and the missing witness says so.
M4 does not parse, so no test ran for it. `result.json` keeps the order of the plan.

## Calling it

```
mutrun [--jobs N] [--timeout SEC] [--out DIR] [--keep] PLAN.toml
mutrun --version
```

| option | meaning |
|---|---|
| `--jobs N` | clones that run at once, default 4; never more clones than mutants |
| `--timeout SEC` | seconds for one test run or one gate, default 300; the setup gets this or 600, the longer |
| `--out DIR` | a new or an empty directory outside the repo for the logs, `result.json` and the clones; default a new `mutrun-*` directory in `TMPDIR`, named in the first line and in the last |
| `--keep` | the clones stay at the end, and each is named with the `git worktree remove` that takes it away; one that a test left dirty stays as it is, and needs `--force` there |

A mutant that loops for ever holds its clone until `--timeout` and never counts as met. About ten
times the seconds of the slowest baseline, and not less than 30, is a good value; better still,
write the bug so that the loop ends.

| exit | when |
|---|---|
| 0 | every mutant met its expectation |
| 1 | a mutant did not |
| 2 | the plan or the command line cannot be used; nothing has been made then, no directory, no clone |
| 3 | mutrun failed in itself (an exception, `result.json` not written) or left a clone behind; stderr and `result.json` say what |
| 130 | Ctrl-C, `TERM` or `HUP` |

`-h` has the short form. 1 also covers mutants that never ran (a failed setup, a red baseline):
read the verdicts before you blame the tests. 3 means that the run may be incomplete, often
because a test wrote a file that git does not ignore.

## The plan

```toml
repo = "/abs/path/to/a/git/worktree"   # the code under test; its working tree and index are never touched
ref = "HEAD"                            # the commit the clones are made of, read once at the start
cwd = "app"                             # where setup, gates and tests run, relative to the tree; default "."
setup = "uv sync --locked"              # once per clone, optional
check = { ".sh" = ["sh -n {file}", "dash -n {file}"], ".py" = ["python3 -m py_compile {file}"] }

[suite.config]                          # a focused set of tests, chosen for a group of mutants
run = "uv run pytest -q -x tests/test_run.py -k 'config'"
green = "7 passed"                      # text the baseline has to print, or it is not green; optional

[[mutant]]
id = "M1"
file = "app/bin/run.sh"
old = '''[ -f "$CONFIG" ]'''
new = '''[ -e "$CONFIG" ]'''
suite = "config"                        # or test = "…", a command of its own; exactly one of the two
witness = "config is a directory"       # text the failing run has to print; required with "killed"
expect = "killed"                       # default; "survived" when you know that no test holds it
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
- When you do not know yet which test fails, take a first look with `expect = "survived"` and no
  witness on every mutant: `survived` is a hole, `KILLED` only says that the run was red, and
  exit 1 is normal there. Then give each `KILLED` one its witness, from `DIR/<id>.log`, remove
  its `expect` and run the plan again. Take the witness only from a failure that the edit
  explains: `EADDRINUSE` or a locked database in the log means that the tests cannot run beside
  a copy of themselves, and then both runs need `--jobs 1`.
- To run a few mutants again, copy the plan and delete the other `[[mutant]]` blocks, nothing
  else: a suite that no mutant uses is not run.
- Every command goes to `/bin/sh -c`, with the environment of the caller minus the variables
  that point git elsewhere (`GIT_DIR`, `GIT_WORK_TREE`, `GIT_INDEX_FILE` and the like).
- Whatever a setup, gate or test writes into the tree has to be ignored by the committed
  `.gitignore`: `__pycache__/`, `.pytest_cache/`, build output. A file that is not takes the
  clone out of use and leaves it behind, with exit 3, and mutants may end as `not-run`. One that
  is gone a second later does not count; `jest --watchman=false` keeps its file watcher out.
- A key the format does not know, a mutant with both `suite` and `test` or with neither, an
  unknown suite, an id given twice in any letter case, a `killed` mutant without a `witness`,
  a wrong type or a file that is no TOML: exit 2, one line on stderr that names the place.
- TOML strings: `'''…'''` takes the text as it is, quotes and backslashes too; a newline right
  after the opening `'''` is dropped. A file with CRLF line ends needs `\r\n` in `old`.

## What happens

1. `--jobs` clones, each `git worktree add --detach` of the commit under `DIR/clones/`, made
   one after the other, then the `setup` in each, at once. A setup that fails or leaves
   `git status` not empty takes its clone out of use (`DIR/setup/<clone>.log`). Every
   untracked file counts, whatever `status.showUntrackedFiles` says.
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
   2. The text is replaced, the bytecode Python cached for the file is removed, and the
      gates of its suffix run; one that fails or times out makes it `invalid`.
   3. The test command runs in `cwd`, in a process group of its own, its output in
      `DIR/<id>.log`. After a timeout the group gets `TERM`, `KILL` two seconds later; what a
      test that ended by itself left running in its group is ended the same way, so that it
      cannot write into the clone later.
   4. Put back: mutrun writes the bytes it read, `git checkout -- <file>` runs, the bytes are
      compared and `git status` has to be empty, if not at once then a second later. Otherwise
      the clone is not used any more and stderr says why; its mutants go to the other clones.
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

`KILL`, of mutrun or of its process group by the timeout of a tool, cannot be caught. Every test
runs in a session of its own, so it runs on to its own end, the mutant stays in its clone and
the clones stay registered with git. To clean up after it, the first command for every clone
under `DIR/clones`; the first line that mutrun printed names DIR:

```
git -C REPO worktree remove --force DIR/clones/c1
git -C REPO worktree prune
```

Run a long plan in the background rather than under a tool's timeout.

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
test (`FAILED tests/test_run.py::test_config`), the message of the assert or the values
it compares. A traceback prints the source line of the assert whatever went wrong in it, so
the text of that line also turns up when the test crashes there for another reason, and an
`accidental` passes for `killed`. Prefer these to the wording of a shell's error, which
depends on the machine.

The mark of the runner alone (`✖`, `●`, `FAILED`) or a bare `AssertionError` is no witness: any
other red test prints it, and with some runners a file that does not load does too. The name of
the test alone is no better: some runners print it for a test that passes. Take the two
together, as the log has them. For unittest that is the whole line,
`FAIL: test_add (test_calc.T.test_add)`: the short `FAIL: test_add` is also found in
`FAIL: test_add_text` and in the same name of another class. For node:test it is `✖ adds two (`,
with the bracket that opens the time, since `✖ adds two` is also found in `✖ adds two numbers`.
In TAP output, the default up to Node 22, it is the line `not ok 1 - adds two` with its end,
written `"not ok 1 - adds two\n"` in the plan, for the same reason. The number starts again in
every `describe`: where two of them hold a test of the same name, take text that only the
intended one prints, such as the message of its assert.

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

For `node_modules`, in every directory that has one, make a real directory and link its entries:
the ignore rule `node_modules/` does not cover a symlink of that name, and every clone would go
out of use. The packages of your own workspace are links in there that lead back to the working
tree, the same trap: copy those links, here all under `@myscope`, and `.bin` as they are. Either
may be missing.

```toml
setup = '''
set -e
real=/abs/path/to/repo/node_modules
mkdir node_modules
find "$real" -mindepth 1 -maxdepth 1 ! -name .bin ! -name @myscope -exec ln -s '{}' node_modules/ ';'
for d in .bin @myscope; do [ ! -e "$real/$d" ] || cp -RP "$real/$d" node_modules/; done
'''
```

Copying them as they are works for relative links, as npm and pnpm make them; an absolute one
still leads to the working tree, so make it again at the end of the setup:
`ln -sfn "$PWD/packages/lib" node_modules/@myscope/lib`.

## Output

- stdout, a line per baseline as it ends, with its seconds, so that a set too slow to be
  focused shows: `baseline suite config: green 4.1s, 2 mutants`, and for an inline test
  `baseline test-1: RED (exit 1) 0.3s, 1 mutant, see DIR/baseline/test-1.log: <command>`. The
  other reasons in the brackets are `no test ran` and `green text not found`.
- stdout, a line per mutant as it ends: `M1 killed 3.2s suite config`,
  `M7 SURVIVED 1.0s test: <command>`. The verdict is in capitals when the expectation was not
  met; the reason follows in brackets, `M9 ACCIDENTAL (witness not found) …`.
- stdout, last: `mutrun: 9 mutants, 7 met the expectation, 2 did not: killed 6, survived 2,
  accidental 1; 3 baselines; wall 14.2s; out DIR`. After `3 baselines` it adds `clones left:
  N` and `mutrun failed: N` when there are any.
- stderr: first a line with the number of mutants and baselines, the commit and DIR; then clones
  taken out of use, kept or not removed; an interrupt; a failure of mutrun.
- `DIR/result.json`, written before the summary line: the plan, the commit, the counts, `met`
  and `total`, the wall time, the exit code, `interrupted`, `failures` (what went wrong inside
  mutrun) and `clones_left` (their paths); each baseline with its suites, command, verdict,
  seconds, log and mutants; each mutant with `id`, `file`, `verdict`, `detail`, `seconds`,
  `suite`, `test`, `witness`, `expect`, `met` and `log`; each clone and whether it was removed.
- `DIR/<id>.log` per mutant, also one that was not run; `DIR/baseline/suite-<name>.log` and
  `DIR/baseline/test-<n>.log`; `DIR/setup/<clone>.log`.

## Known limits

- A process a test starts in a session or a process group of its own outlives the run of that
  test; only its own group is ended.
- The clones see what the commit has: submodules are not checked out, ignored files such as
  `.venv` or `node_modules` are not there until `setup` makes them.
- Ignored files never show in `git status`: what one mutant's run leaves there (a build
  output, `.pytest_cache`) stays in the clone for the next mutant. A build that trusts it by
  something other than the mtime can carry one mutant into the next one's test.
- `old` and `witness` made of white space only are refused as empty, so a mutant that only
  takes away an indentation or a blank line cannot be written.
- Bytecode is removed only from `__pycache__` beside the file. With `PYTHONPYCACHEPREFIX` set
  the cache is elsewhere, and an edit of the same size, `+` to `-`, made within a second of the
  run before it can run the code from before it.
- A signal in the instant before the first step, or a second one in the instant before the
  cleanup, can end mutrun without `result.json` or with clones left.
- Every clone is a full checkout: for a large tree `--jobs` times its size on disk.

## Tests

From the checkout of mutrun:

```
python3 -B tests/test_mutrun.py
python3 -B tests/test_mutrun.py Verdicts.test_killed
```

The first line runs them all, and the last line it prints is `passed: N  failed: M`; names narrow
the run. `MUTRUN_UNDER_TEST=/path/to/mutrun` in the environment tests another copy.

The tests make their git repositories in `TMPDIR`, with `GIT_CONFIG_GLOBAL=/dev/null` and
`GIT_CONFIG_NOSYSTEM=1`, and remove them; no test runs `mutrun` against a real project.
`.github/workflows/tests.yml` runs them on Ubuntu and macOS for every push and pull request,
with Python 3.11 and the newest one.

## License

MIT, see [LICENSE](LICENSE).

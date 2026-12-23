#!/usr/bin/env python3
"""Behaviour tests of mutrun, against tiny git repositories made in a temp directory.

    MUTRUN_UNDER_TEST=ROOT/mutrun python3 tests/test_mutrun.py [NAME...]

Without MUTRUN_UNDER_TEST the tests run bin/mutrun of this repository. NAME narrows the run to
tests as unittest names them, such as Verdicts.test_killed. Every repository, plan, clone and
log lies in a directory of TMPDIR that the test removes. The last line is
"passed: N  failed: M"; exit 1 when anything failed or nothing ran.
"""
import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
import re
import signal
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
MUTRUN = os.environ.get("MUTRUN_UNDER_TEST") or os.path.join(HERE, "..", "bin", "mutrun")
PY = sys.executable
Q = shlex.quote

# git reads no configuration of the user or of the machine, so that no hook, template or
# signing rule of theirs changes what a test sees; mutrun and the tests it runs inherit this.
# Nothing turns the bytecode cache off: one test needs it on.
ENV = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
for _k in ("PYTHONDONTWRITEBYTECODE", "PYTHONPYCACHEPREFIX", "GIT_DIR", "GIT_WORK_TREE",
           "GIT_INDEX_FILE"):
    ENV.pop(_k, None)

# The tree under test: a shell script and a Python file, with one test each.
FILES = {
    ".gitignore": "__pycache__/\n",
    "tool.sh": ('#!/bin/sh\n'
                '# greet NAME: a greeting, or a failure without a name\n'
                '[ -n "$1" ] || { echo "no name" >&2; exit 2; }\n'
                'echo "hello, $1"\n'),
    "test_tool.sh": ('#!/bin/sh\n'
                     'out=$(sh ./tool.sh world) || { echo "FAIL: tool.sh failed"; exit 1; }\n'
                     '[ "$out" = "hello, world" ] || { echo "FAIL: greeting is $out"; exit 1; }\n'
                     'echo ok\n'),
    "calc.py": "DELAY = 0\n\n\ndef add(a, b):\n    return a + b\n",
    # The witness is in the message the failure prints, never in a source line: a traceback
    # prints the line of the assert whatever went wrong in it.
    "test_calc.py": ('import unittest\n\n'
                     'import calc\n\n'
                     'WRONG = "add " + "is wrong"\n\n\n'
                     'class Calc(unittest.TestCase):\n'
                     '    def test_add(self):\n'
                     '        self.assertEqual(calc.add(2, 3), 5, WRONG)\n'),
}
PY_TEST = f"{Q(PY)} -m unittest -q test_calc"
SH_TEST = "sh test_tool.sh"

KILL_PY = {"file": "calc.py", "old": "return a + b", "new": "return a - b", "witness": "add is wrong"}
ACCIDENTAL_PY = {"file": "calc.py", "old": "def add(a, b):", "new": "def add(a, b, c):",
                 "witness": "add is wrong"}
KILL_SH = {"file": "tool.sh", "old": "hello, $1", "new": "hullo, $1", "witness": "greeting is"}
SURVIVE_SH = {"file": "tool.sh", "old": "exit 2", "new": "exit 3", "witness": "greeting is"}
BROKEN_SH = {"file": "tool.sh", "old": 'echo "hello, $1"', "new": 'echo "hello, $1', "witness": "greeting is"}
SLOW_PY = {"file": "calc.py", "old": "DELAY = 0", "new": "DELAY = 60", "witness": "add is wrong"}


def mutant(ident, base, **keys):
    return {"id": ident, **base, **keys}


def run(*args, cwd=None):
    return subprocess.run(args, cwd=cwd, env=ENV, capture_output=True, text=True, timeout=120)


def git(repo, *args):
    r = run("git", "-C", repo, *args)
    if r.returncode != 0:
        raise AssertionError(f"git {' '.join(args)}: {r.stderr}")
    return r.stdout


def make_repo(repo):
    os.makedirs(repo)
    for name, body in FILES.items():
        with open(os.path.join(repo, name), "w", encoding="utf-8") as f:
            f.write(body)
    os.symlink("tool.sh", os.path.join(repo, "link.sh"))
    git(repo, "init", "-q", "-b", "main")
    # git compares no ctime here: the clock cannot help git see a mutant that has the size and
    # the mtime of the index, so only mutrun's write-back can put the file back.
    git(repo, "config", "core.trustctime", "false")
    git(repo, "add", "-A")
    git(repo, "-c", "user.name=mutrun test", "-c", "user.email=mutrun-test@example.invalid",
        "commit", "-q", "-m", "the tree under test")


def worktrees(repo):
    return [line[len("worktree "):] for line in git(repo, "worktree", "list", "--porcelain").splitlines()
            if line.startswith("worktree ")]


def load_mutrun():
    """mutrun as a module of this process."""
    loader = importlib.machinery.SourceFileLoader("mutrun_under_test", MUTRUN)
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


def toml_plan(repo, mutants, suites=None, check=None, setup=None, green=None):
    q = json.dumps   # a JSON string is a TOML basic string
    lines = [f"repo = {q(repo)}", 'ref = "HEAD"']
    if setup:
        lines.append(f"setup = {q(setup)}")
    if check:
        lines.append("check = { " + ", ".join(f"{q(k)} = [{', '.join(q(c) for c in v)}]"
                                             for k, v in check.items()) + " }")
    for name, command in (suites or {}).items():
        lines += ["", f"[suite.{name}]", f"run = {q(command)}"]
        if name in (green or {}):
            lines.append(f"green = {q(green[name])}")
    for m in mutants:
        lines += ["", "[[mutant]]"] + [f"{k} = {q(v)}" for k, v in m.items()]
    return "\n".join(lines) + "\n"


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="mutrun-test-"))
        self.repo = os.path.join(self.tmp, "repo")
        self.out = os.path.join(self.tmp, "out")
        self.pids = []
        self.leaves_clones = False   # a test that means to leave one says so
        make_repo(self.repo)

    def tearDown(self):
        for pid in self.pids:
            try:
                os.kill(pid, 9)
            except (ProcessLookupError, PermissionError):
                pass
        left = worktrees(self.repo)[1:]
        for path in left:   # removed in any case, then a failure unless the test meant it
            run("git", "-C", self.repo, "worktree", "remove", "--force", "--force", path)
        shutil.rmtree(self.tmp, ignore_errors=True)
        if left and not self.leaves_clones:
            raise AssertionError(f"mutrun left clones behind: {left}")

    def mutrun(self, mutants, *args, out=None, env=ENV, **plan):
        out = out or self.out
        path = os.path.join(self.tmp, "plan.toml")
        with open(path, "w", encoding="utf-8") as f:
            f.write(toml_plan(self.repo, mutants, **plan))
        r = subprocess.run([MUTRUN, "--out", out, *args, path], env=env, capture_output=True,
                           text=True, timeout=180)
        result = None
        if os.path.exists(os.path.join(out, "result.json")):
            with open(os.path.join(out, "result.json"), encoding="utf-8") as f:
                result = json.load(f)
        return r, result

    def counted(self, name, command):
        """COMMAND that first adds a line to the file NAME in the temp directory."""
        return f"echo run >> {Q(os.path.join(self.tmp, name))}; {command}"

    def runs(self, name):
        try:
            with open(os.path.join(self.tmp, name), encoding="utf-8") as f:
                return len(f.read().splitlines())
        except FileNotFoundError:
            return 0

    def by_id(self, result):
        return {m["id"]: m for m in result["mutants"]}

    def line(self, r, ident):
        found = [x for x in r.stdout.splitlines() if x.startswith(ident + " ")]
        self.assertEqual(len(found), 1, f"one line of {ident} in:\n{r.stdout}")
        return found[0]


class Verdicts(Case):
    def test_killed(self):
        r, result = self.mutrun([
            mutant("M1", KILL_PY, test=PY_TEST),
            mutant("M2", KILL_SH, test=SH_TEST)])
        m = self.by_id(result)
        self.assertEqual((m["M1"]["verdict"], m["M2"]["verdict"]), ("killed", "killed"), r.stdout)
        self.assertTrue(m["M1"]["met"] and m["M2"]["met"])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertRegex(self.line(r, "M1"), r"^M1 killed \d+\.\ds test: ")
        self.assertEqual(m["M1"]["log"], os.path.join(self.out, "M1.log"))
        with open(m["M1"]["log"], encoding="utf-8") as f:
            self.assertIn("add is wrong", f.read())

    def test_survived_against_the_expectation(self):
        r, result = self.mutrun([mutant("M1", SURVIVE_SH, test=SH_TEST)])
        m = self.by_id(result)["M1"]
        self.assertEqual((m["verdict"], m["expect"], m["met"]), ("survived", "killed", False))
        self.assertRegex(self.line(r, "M1"), r"^M1 SURVIVED ")
        self.assertEqual(r.returncode, 1)

    def test_an_expected_survivor_meets_it(self):
        r, result = self.mutrun([mutant("M1", SURVIVE_SH, test=SH_TEST, expect="survived")])
        m = self.by_id(result)["M1"]
        self.assertEqual((m["verdict"], m["met"]), ("survived", True))
        self.assertRegex(self.line(r, "M1"), r"^M1 survived ")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_an_expected_survivor_that_is_killed(self):
        r, result = self.mutrun([mutant("M1", KILL_SH, test=SH_TEST, expect="survived")])
        m = self.by_id(result)["M1"]
        self.assertEqual((m["verdict"], m["met"]), ("killed", False))
        self.assertRegex(self.line(r, "M1"), r"^M1 KILLED ")
        self.assertEqual(r.returncode, 1)

    def test_accidental_without_the_witness(self):
        r, result = self.mutrun([mutant("M1", ACCIDENTAL_PY, test=PY_TEST)])
        m = self.by_id(result)["M1"]
        self.assertEqual((m["verdict"], m["detail"]), ("accidental", "witness not found"))
        with open(m["log"], encoding="utf-8") as f:
            self.assertIn("TypeError", f.read())   # the test ran and went red, for another reason
        self.assertRegex(self.line(r, "M1"), r"^M1 ACCIDENTAL \(witness not found\) ")
        self.assertEqual(r.returncode, 1)

    def test_without_a_witness_a_red_test_kills(self):
        survivor = {k: v for k, v in KILL_SH.items() if k != "witness"}
        r, result = self.mutrun([mutant("M1", survivor, test=SH_TEST, expect="survived")])
        m = self.by_id(result)["M1"]
        self.assertEqual((m["verdict"], m["detail"], m["witness"]), ("killed", "", None),
                         r.stdout + r.stderr)

    def test_the_witness_is_looked_for_in_the_test_output_only(self):
        # The witness stands in the command, so in the header of the log, and a gate prints
        # it; the test itself goes red with other words.
        r, result = self.mutrun(
            [mutant("M1", {"file": "tool.sh", "old": 'echo "hello, $1"', "new": "exit 7",
                           "witness": "greeting is"}, test=f"{SH_TEST}  # greeting is")],
            check={".sh": ["echo greeting is"]})
        m = self.by_id(result)["M1"]
        with open(m["log"], encoding="utf-8") as f:
            log = f.read()
        self.assertEqual(log.count("greeting is"), 3, log)   # the header, the gate and its output
        self.assertIn("FAIL: tool.sh failed", log)
        self.assertEqual((m["verdict"], m["detail"]), ("accidental", "witness not found"))
        self.assertEqual(r.returncode, 1)

    def test_the_log_of_an_accidental_mutant(self):
        # The witness stands in the command, so in the header of the log; no gate runs.
        r, result = self.mutrun(
            [mutant("M1", {"file": "tool.sh", "old": 'echo "hello, $1"', "new": "exit 7",
                           "witness": "greeting is"}, test=f"{SH_TEST}  # greeting is")])
        m = self.by_id(result)["M1"]
        self.assertEqual((m["verdict"], m["detail"]), ("accidental", "witness not found"), r.stdout)
        with open(m["log"], encoding="utf-8") as f:
            self.assertEqual(f.read(), "# mutrun M1 in c1: tool.sh\n"
                                       "# test: sh test_tool.sh  # greeting is\n"
                                       "# test output follows\nFAIL: tool.sh failed\n"
                                       "# verdict: accidental (witness not found)\n")

    def test_invalid_when_a_gate_fails(self):
        test = self.counted("runs", SH_TEST)
        r, result = self.mutrun([mutant("M1", BROKEN_SH, test=test), mutant("M2", KILL_SH, test=test)],
                                check={".sh": ["sh -n {file}"], ".py": ["false"]})
        m = self.by_id(result)
        self.assertEqual(m["M1"]["verdict"], "invalid", r.stdout)
        self.assertEqual(m["M1"]["detail"], "gate exit 2: sh -n {file}")
        self.assertEqual(m["M2"]["verdict"], "killed", r.stdout)   # through the gate
        self.assertEqual(self.runs("runs"), 2, "the baseline and M2; an invalid mutant is not tested")
        self.assertEqual(r.returncode, 1)

    def test_not_applicable_when_old_is_not_there_once(self):
        test = self.counted("runs", SH_TEST)
        w = {"witness": "greeting is"}
        r, result = self.mutrun([
            mutant("M1", {"file": "calc.py", "old": "no such text", "new": "x", **w}, test=test),
            mutant("M2", {"file": "tool.sh", "old": "$1", "new": "$2", **w}, test=test),
            mutant("M3", {"file": "nothere.sh", "old": "x", "new": "y", **w}, test=test),
            mutant("M4", {"file": "link.sh", "old": "hello, $1", "new": "hullo, $1", **w}, test=test)])
        m = self.by_id(result)
        self.assertEqual((m["M1"]["verdict"], m["M1"]["detail"]),
                         ("not-applicable", "old found 0 times in calc.py"))
        self.assertEqual((m["M2"]["verdict"], m["M2"]["detail"]),
                         ("not-applicable", "old found 2 times in tool.sh"))
        self.assertEqual((m["M3"]["verdict"], m["M3"]["detail"]),
                         ("not-applicable", "nothere.sh is not tracked at HEAD"))
        self.assertEqual((m["M4"]["verdict"], m["M4"]["detail"]),   # tracked, but as a link
                         ("not-applicable", "link.sh is a symlink"))
        self.assertEqual(self.runs("runs"), 1, "the baseline alone")
        self.assertRegex(self.line(r, "M2"), r"^M2 NOT-APPLICABLE \(old found 2 times in tool.sh\) ")
        self.assertEqual(r.returncode, 1)

    def test_the_log_of_a_mutant_not_applicable(self):
        r, result = self.mutrun([mutant("M1", {"file": "calc.py", "old": "no such text", "new": "x",
                                               "witness": "w"}, test="true")])
        with open(self.by_id(result)["M1"]["log"], encoding="utf-8") as f:
            self.assertEqual(f.read(), "# mutrun M1 in c1: calc.py\n# test: true\n"
                                       "# not-applicable: old found 0 times in calc.py\n", r.stdout)

    def test_timeout_ends_the_whole_process_group(self):
        pidfile = os.path.join(self.tmp, "sleep.pid")
        script = ("import calc, subprocess, sys; p = subprocess.Popen(['sleep', str(calc.DELAY)]); "
                  "open(sys.argv[1], 'w').write(str(p.pid)); p.wait()")
        started = time.monotonic()
        r, result = self.mutrun([mutant("M1", SLOW_PY, test=f"{Q(PY)} -c {Q(script)} {Q(pidfile)}")],
                                "--timeout", "2")
        took = time.monotonic() - started
        m = self.by_id(result)["M1"]
        self.assertEqual((m["verdict"], m["detail"]), ("timeout", "after 2s"), r.stdout)
        self.assertLess(took, 20)
        with open(pidfile, encoding="utf-8") as f:
            pid = int(f.read())
        self.pids.append(pid)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                break
            time.sleep(0.1)
        else:
            self.fail(f"the sleep {pid} the test started outlived the timeout")
        self.assertEqual(r.returncode, 1)

    def test_broken_baseline(self):
        r, result = self.mutrun([
            mutant("M1", KILL_PY, suite="bad"),
            mutant("M2", SURVIVE_SH, suite="bad"),
            mutant("M3", KILL_PY, test=PY_TEST)],
            suites={"bad": self.counted("bad", "exit 3")})
        m = self.by_id(result)
        self.assertEqual([m[i]["verdict"] for i in ("M1", "M2", "M3")],
                         ["broken-baseline", "broken-baseline", "killed"], r.stdout)
        self.assertEqual(m["M1"]["detail"], "baseline bad exit 3")
        self.assertEqual(self.runs("bad"), 1, "the baseline alone; its mutants are not run")
        log = re.escape(os.path.join(self.out, "baseline", "suite-bad.log"))
        self.assertRegex(r.stdout, rf"(?m)^baseline suite bad: RED \(exit 3\) \d+\.\ds, 2 mutants, see {log}$")
        self.assertRegex(r.stdout, r"(?m)^baseline test-1: green \d+\.\ds, 1 mutant: ")
        self.assertEqual(r.returncode, 1)


class Baselines(Case):
    def test_a_baseline_that_ran_no_test_is_not_green(self):
        # Each filter takes no test. The mutants are expected to survive, so a baseline taken for
        # green would make every one of them meet its expectation.
        suites = {"unittest": f"{Q(PY)} -m unittest -q -k nosuch test_calc",
                  "vitest": "echo ' Test Files  1 skipped (1)'; echo '      Tests  14 skipped (14)'",
                  "pytest": "echo '==== no tests ran in 0.01s ===='; exit 5"}
        r, result = self.mutrun([mutant(name, SURVIVE_SH, suite=name, expect="survived") for name in suites],
                                suites=suites)
        for b, m in zip(result["baselines"], result["mutants"]):
            with self.subTest(b["name"]):
                self.assertEqual((b["verdict"], m["verdict"]), ("red", "broken-baseline"))
                self.assertRegex(r.stdout, rf"(?m)^baseline suite {b['name']}: RED \((exit 5, )?no test ran\) ")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)

    def test_no_test_ran_as_each_runner_says_it(self):
        line = "-" * 70
        cases = {
            "unittest, none found": (f"\n{line}\nRan 0 tests in 0.000s\n\nNO TESTS RAN\n", True),
            "unittest, a class skipped": (f"s\n{line}\nRan 0 tests in 0.000s\n\nOK (skipped=1)\n", True),
            # A test that ran and skipped one of its subtests prints the same as a skipped test.
            "unittest, a subtest skipped": (f"s\n{line}\nRan 1 test in 0.001s\n\nOK (skipped=1)\n", False),
            "unittest -v, a subtest skipped": (
                "test_a (t.T.test_a) ... \n  test_a (t.T.test_a) (tool='c') ... skipped 'n'\n"
                f"\n{line}\nRan 1 test in 0.001s\n\nOK (skipped=1)\n", False),
            "unittest -q, a subtest or a class skipped": (
                f"{line}\nRan 1 test in 0.001s\n\nOK (skipped=1)\n", False),
            "unittest, some skipped": (f".s\n{line}\nRan 2 tests in 0.001s\n\nOK (skipped=1)\n", False),
            "unittest, one ran beside a skipped class": (
                f"s.\n{line}\nRan 1 test in 0.001s\n\nOK (skipped=1)\n", False),
            "the same with -v": (
                f"setUpClass (t.B) ... skipped 'n'\ntest_c (t.C.test_c) ... ok\n\n{line}\n"
                "Ran 1 test in 0.001s\n\nOK (skipped=1)\n", False),
            "pytest -k": ("===== 3 deselected in 0.01s =====\n", True),
            # pytest 8 says no more than this of a TestCase that ran and skipped one of its subtests.
            "pytest -q, all skipped": ("s [100%]\n1 skipped, 2 deselected in 0.02s\n", False),
            "pytest in colour": (
                "\x1b[33m== \x1b[33m\x1b[1m3 deselected\x1b[0m\x1b[33m in 0.02s\x1b[0m ==\n", True),
            "pytest --collect-only": ("===== 3 tests collected in 0.01s =====\n", True),
            "pytest --collect-only -q": ("t.py::test_a\n\n1 test collected in 0.00s\n", True),
            "pytest --collect-only -q -k": ("t.py::test_a\n\n1/3 tests collected (2 deselected) in 0.00s\n", True),
            "pytest --collect-only -q -k, none found": ("\nno tests collected (3 deselected) in 0.00s\n", True),
            "pytest, some skipped": ("== 1 passed, 3 skipped, 1 warning in 61.20s (0:01:01) ==\n", False),
            "pytest, an expected failure": ("1 xfailed in 0.02s\n", False),
            "pytest, a broken import": ("== 1 error in 0.10s ==\n", False),
            "vitest in colour": (
                "\x1b[2m      Tests \x1b[22m \x1b[33m2 skipped\x1b[39m\x1b[90m (2)\x1b[39m\n", True),
            "vitest, no file": ("\nNo test files found, exiting with code 0\n", True),
            "vitest, some skipped": ("      Tests  1 passed | 13 skipped (14)\n", False),
            "one run without a test, one with": ("no tests ran in 0.01s\n      Tests  2 passed (2)\n", False),
            "a runner that is not known": ("120 modules transformed in 3.10s\nok\n", False),
            "nothing printed": ("", False),
        }
        no_test_ran = load_mutrun().no_test_ran
        for name, (printed, expected) in cases.items():
            with self.subTest(name):
                self.assertIs(no_test_ran(printed), expected)

    def test_a_baseline_without_its_green_text_is_not_green(self):
        # The text stands in the command, so in the header of the log: only the output counts.
        r, result = self.mutrun(
            [mutant("M1", SURVIVE_SH, suite="without", expect="survived"),
             mutant("M2", SURVIVE_SH, suite="with", expect="survived"),
             mutant("M3", SURVIVE_SH, suite="twin", expect="survived")],
            suites={"without": f"{SH_TEST}  # 1 passed", "with": SH_TEST, "twin": SH_TEST},
            green={"without": "1 passed", "with": "ok"})
        self.assertEqual([(b["suites"], b["verdict"], b["detail"]) for b in result["baselines"]],
                         [(["without"], "red", "green text not found"), (["with", "twin"], "green", "")])
        self.assertEqual([m["verdict"] for m in result["mutants"]],
                         ["broken-baseline", "survived", "survived"])
        self.assertIn("baseline suite without: RED (green text not found) ", r.stdout)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)


class Suites(Case):
    def test_a_suite_shared_by_two_mutants_has_one_baseline(self):
        command = self.counted("runs", PY_TEST)
        r, result = self.mutrun([
            mutant("M1", KILL_PY, suite="calc"),
            mutant("M2", SURVIVE_SH, suite="calc", expect="survived")],
            suites={"calc": command})
        self.assertEqual(self.runs("runs"), 3, "one baseline and two mutants")
        self.assertEqual(len(result["baselines"]), 1)
        b = result["baselines"][0]
        self.assertEqual((b["name"], b["suites"], b["mutants"], b["verdict"], b["command"]),
                         ("calc", ["calc"], ["M1", "M2"], "green", command))
        self.assertIsInstance(b["seconds"], float)
        self.assertGreater(b["seconds"], 0)
        self.assertRegex(r.stdout, r"(?m)^baseline suite calc: green \d+\.\ds, 2 mutants$")
        m = self.by_id(result)
        self.assertEqual([(m[i]["suite"], m[i]["test"]) for i in ("M1", "M2")],
                         [("calc", command)] * 2)
        self.assertTrue(self.line(r, "M1").endswith(" suite calc"))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


class Plans(Case):
    def test_a_plan_that_cannot_be_read(self):
        cases = {
            "both": ([mutant("M1", KILL_PY, test=PY_TEST, suite="calc")],
                     "mutant M1: give exactly one of `test` and `suite`, not both"),
            "neither": ([mutant("M1", KILL_PY)], "mutant M1: give exactly one of `test` and `suite`"),
            "unknown suite": ([mutant("M1", KILL_PY, suite="nope")], "mutant M1: no such suite: nope"),
            "no TOML": (None, "is no TOML"),
            "killed without a witness": (
                [mutant("M1", {k: v for k, v in KILL_PY.items() if k != "witness"}, suite="calc")],
                "mutant M1: a mutant expected to be killed needs a `witness`"),
            "one id in two cases": ([mutant("M1", KILL_PY, suite="calc"), mutant("m1", KILL_SH, suite="calc")],
                                    "mutant m1: the id is given twice, in some letter case"),
        }
        before = worktrees(self.repo)
        for k, (name, (mutants, message)) in enumerate(cases.items()):
            with self.subTest(name):
                out = os.path.join(self.tmp, f"out{k}")
                if mutants is None:
                    path = os.path.join(self.tmp, "plan.toml")
                    with open(path, "w", encoding="utf-8") as f:
                        f.write("repo = \n")
                    r = subprocess.run([MUTRUN, "--out", out, path], env=ENV, capture_output=True,
                                       text=True, timeout=60)
                else:
                    r, _ = self.mutrun(mutants, out=out, suites={"calc": PY_TEST})
                self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
                self.assertIn(message, r.stderr)
                self.assertNotIn("Traceback", r.stderr)
                self.assertFalse(os.path.exists(out), "nothing is made for a plan that cannot be read")
                self.assertEqual(worktrees(self.repo), before)

    def refused(self, path, out):
        r = subprocess.run([MUTRUN, "--out", out, path], env=ENV, capture_output=True, text=True,
                           timeout=60)
        return r.returncode, r.stdout, r.stderr

    def test_a_plan_file_missing_or_not_in_utf_8(self):
        missing = os.path.join(self.tmp, "missing.toml")
        self.assertEqual(self.refused(missing, self.out),
                         (2, "", f"mutrun: cannot read the plan {missing}: No such file or directory"
                                 "\n"))
        latin = os.path.join(self.tmp, "latin.toml")
        with open(latin, "wb") as f:
            f.write(b'repo = "\xff"\n')
        self.assertEqual(self.refused(latin, self.out),
                         (2, "", f"mutrun: the plan {latin} is no TOML: 'utf-8' codec can't decode "
                                 "byte 0xff in position 8: invalid start byte\n"))

    def test_each_fault_exits_2_with_its_message_alone(self):
        top = f"repo = {json.dumps(self.repo)}\n"
        later = '[[mutant]]\nid = "M1"\n'   # its fault, no `file`, is met once all before it is taken
        whole = later + 'file = "calc.py"\nold = "+"\nnew = "-"\ntest = "true"\nwitness = "w"\n'
        no_list = 'plan: check.".sh" must be a list of commands'
        survivor = {"file": "tool.sh", "old": "exit 2", "new": "exit 3"}   # with no witness
        cases = {
            "an unknown key": (top + "nope = 1\n", "plan: unknown key(s): nope"),
            "a relative repo": ('repo = "repo"\n', "plan: `repo` must be an absolute path: repo"),
            "no ref, so the cwd is looked for at HEAD": (
                top + 'cwd = "nope"\n' + whole,
                "plan: `cwd` is no directory of the tree at HEAD: nope"),
            "check that is no table": (
                top + 'check = "sh -n {file}"\n',
                'plan: `check` must be a table, such as { ".sh" = ["sh -n {file}"] }'),
            "check of one string is taken": (
                top + 'check = { ".sh" = "sh -n {file}" }\n' + later, "mutant M1: `file` is missing"),
            "check that is a number": (top + 'check = { ".sh" = 5 }\n', no_list),
            "check with no command": (top + 'check = { ".sh" = [] }\n', no_list),
            "check with a number for a command": (top + 'check = { ".sh" = [5] }\n', no_list),
            "check with a blank command": (top + 'check = { ".sh" = [" "] }\n', no_list),
            "suite that is no table": (top + 'suite = "true"\n',
                                       "plan: `suite` must be tables, [suite.NAME] with `run`"),
            "suite with a space in its name": (
                top + '[suite."a b"]\nrun = "true"\n',
                "suite a b: a name has letters, digits, '.', '_' and '-' only"),
            "suite that is a string": (top + 'suite = { calc = "true" }\n',
                                       "suite calc: must be a table with `run`"),
            "suite with an unknown key": (top + '[suite.calc]\nrun = "true"\nnope = 1\n',
                                          "suite calc: unknown key(s): nope"),
            "suite with an empty green": (top + '[suite.calc]\nrun = "true"\ngreen = ""\n',
                                          "suite calc: `green` is empty"),
            "mutant that is a string": (top + 'mutant = "x"\n', "plan: no [[mutant]]"),
            "an empty list of mutants": (top + "mutant = []\n", "plan: no [[mutant]]"),
            "mutant that is no table": (top + 'mutant = ["x"]\n', "mutant #1: must be a table"),
            "mutant with an unknown key": (top + later + "nope = 1\n",
                                           "mutant M1: unknown key(s): nope"),
            "id with a space": (
                top + '[[mutant]]\nid = "M 1"\n',
                "mutant M 1: the id names its log: letters, digits, '.', '_' and '-' only"),
            "one id in two cases, the lower first": (
                toml_plan(self.repo, [mutant("m1", KILL_PY, test=PY_TEST),
                                      mutant("M1", KILL_SH, test=SH_TEST)]),
                "mutant M1: the id is given twice, in some letter case"),
            "new the same as old": (
                toml_plan(self.repo, [mutant("M1", KILL_PY, test=PY_TEST, new="return a + b")]),
                "mutant M1: `new` is the same as `old`"),
            "an empty new is taken": (toml_plan(self.repo, [mutant("M1", KILL_PY, new="")]),
                                      "mutant M1: give exactly one of `test` and `suite`"),
            "expect that is neither": (
                toml_plan(self.repo, [mutant("M1", KILL_PY, test=PY_TEST, expect="maybe")]),
                "mutant M1: `expect` is killed or survived, not maybe"),
            "a survivor with no witness is taken": (
                toml_plan(self.repo, [mutant("M1", survivor, test=SH_TEST, expect="survived"),
                                      {"id": "M2"}]),
                "mutant M2: `file` is missing"),
        }
        for k, (name, (plan, message)) in enumerate(cases.items()):
            with self.subTest(name):
                path = os.path.join(self.tmp, "plan.toml")
                with open(path, "w", encoding="utf-8") as f:
                    f.write(plan)
                self.assertEqual(self.refused(path, os.path.join(self.tmp, f"out{k}")),
                                 (2, "", f"mutrun: {message}\n"))


class CommandLine(unittest.TestCase):
    def test_the_version_is_the_newest_of_the_changelog(self):
        with open(os.path.join(HERE, "..", "CHANGELOG.md"), encoding="utf-8") as f:
            newest = next(line for line in f if re.match(r"## \d", line)).split()[1]   # not "Unreleased"
        r = run(MUTRUN, "--version")
        self.assertEqual((r.returncode, r.stdout), (0, f"mutrun {newest}\n"), r.stderr)

    def test_help_names_the_trap_of_an_editable_install(self):
        r = run(MUTRUN, "-h")
        shown = " ".join(r.stdout.split())
        for words in ("editable install", ".venv", "falsely survives", ".pth", "surely deadly mutation first"):
            self.assertIn(words, shown)
        self.assertEqual(r.returncode, 0, r.stderr)


class Isolation(Case):
    PROBE = (
        "import json, os, sys, time\n"
        "start = time.time()\n"
        "time.sleep(1.0)\n"
        "calc, tool = open('calc.py').read(), open('tool.sh').read()\n"
        "with open(sys.argv[1], 'a') as f:\n"
        "    f.write(json.dumps({'start': start, 'end': time.time(), 'cwd': os.getcwd(),\n"
        "                        'calc': 'a - b' in calc, 'tool': 'hullo' in tool}) + '\\n')\n")

    def test_two_jobs_run_at_once_and_apart(self):
        probe, log = os.path.join(self.tmp, "probe.py"), os.path.join(self.tmp, "probe.log")
        with open(probe, "w", encoding="utf-8") as f:
            f.write(self.PROBE)
        look = f"{Q(PY)} {Q(probe)} {Q(log)}"
        r, result = self.mutrun([mutant("M1", KILL_PY, test=f"{look} && {PY_TEST}"),
                                 mutant("M2", KILL_SH, test=f"{look} && {SH_TEST}")], "--jobs", "2")
        m = self.by_id(result)
        self.assertEqual((m["M1"]["verdict"], m["M2"]["verdict"]), ("killed", "killed"), r.stdout)
        with open(log, encoding="utf-8") as f:
            seen = [json.loads(x) for x in f]
        one = [s for s in seen if s["calc"]]
        two = [s for s in seen if s["tool"]]
        self.assertEqual((len(one), len(two)), (1, 1), seen)
        self.assertFalse(one[0]["tool"] or two[0]["calc"], "a mutant saw the other one's edit")
        self.assertLess(max(one[0]["start"], two[0]["start"]), min(one[0]["end"], two[0]["end"]),
                        "the two mutants did not run at once")
        self.assertNotEqual(one[0]["cwd"], two[0]["cwd"])
        for s in (one[0], two[0]):
            self.assertTrue(s["cwd"].startswith(os.path.join(self.out, "clones") + os.sep), s["cwd"])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def snapshot(self):
        files = {}
        for name in ("calc.py", "tool.sh", "notes.txt"):
            with open(os.path.join(self.repo, name), "rb") as f:
                files[name] = f.read()
        return {"status": git(self.repo, "status", "--porcelain"), "head": git(self.repo, "rev-parse", "HEAD"),
                "index": git(self.repo, "ls-files", "--stage"), "worktrees": worktrees(self.repo),
                "files": files}

    def test_the_source_repo_is_untouched_and_the_clones_go(self):
        # Uncommitted work in the repo: an edit that takes away the text M1 mutates, and a new
        # file. The clones are made of the commit, so M1 still finds its text there.
        calc = os.path.join(self.repo, "calc.py")
        with open(calc, "w", encoding="utf-8") as f:
            f.write(FILES["calc.py"].replace("return a + b", "return b + a"))
        with open(os.path.join(self.repo, "notes.txt"), "w", encoding="utf-8") as f:
            f.write("not committed\n")
        before = self.snapshot()
        r, result = self.mutrun([mutant("M1", KILL_PY, test=PY_TEST),
                                 mutant("M2", SURVIVE_SH, test=SH_TEST, expect="survived"),
                                 mutant("M3", KILL_SH, test=SH_TEST)], "--jobs", "2")
        self.assertEqual([m["verdict"] for m in result["mutants"]], ["killed", "survived", "killed"],
                         r.stdout)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(worktrees(self.repo), [self.repo])
        self.assertFalse(os.path.exists(os.path.join(self.out, "clones")))
        self.assertEqual([(c["name"], c["removed"]) for c in result["clones"]], [("c1", True), ("c2", True)])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_keep_leaves_the_clones(self):
        self.leaves_clones = True
        r, result = self.mutrun([mutant("M1", KILL_PY, test=PY_TEST)], "--keep")
        clone = os.path.join(self.out, "clones", "c1")
        self.assertEqual(worktrees(self.repo), [self.repo, clone])
        self.assertEqual(git(clone, "status", "--porcelain"), "", "a kept clone is clean")
        self.assertEqual((result["clones"][0]["removed"], result["clones"][0]["note"]), (False, "kept"))
        self.assertIn("kept clone c1: " + clone, r.stderr)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_a_clone_left_dirty_is_not_used_again(self):
        self.leaves_clones = True
        dirty = f"grep -q 'a - b' calc.py && touch junk.txt; {PY_TEST}"
        r, result = self.mutrun([mutant("M1", KILL_PY, test=dirty), mutant("M2", KILL_SH, test=SH_TEST)],
                                "--jobs", "1")
        m = self.by_id(result)
        self.assertEqual(m["M1"]["verdict"], "killed", r.stdout)
        self.assertEqual((m["M2"]["verdict"], m["M2"]["detail"]), ("not-run", "no clean clone was left"))
        clone = result["clones"][0]
        self.assertIn("after M1 git status shows: ?? junk.txt", clone["retired"])
        self.assertIn("clone c1 is not used any more", r.stderr)
        self.assertFalse(clone["removed"])   # git refuses a worktree with an untracked file
        self.assertIn("clone c1 not removed", r.stderr)
        # A clone left behind is mutrun's failure, not the plan's: the code and the summary say so.
        self.assertEqual(result["clones_left"], [os.path.join(self.out, "clones", "c1")])
        self.assertIn("clones left: 1", r.stdout)
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)

    def test_a_file_that_goes_by_itself_leaves_the_clone_in_use(self):
        # The last thing the test of M1 does is to put a file there, and a process in a session of
        # its own, as a file watcher is, takes it away 0.3 s later.
        later = "import os, time; time.sleep(0.3); os.remove('cookie')"
        start = ("import subprocess, sys; open('cookie', 'w').close(); "
                 f"subprocess.Popen([sys.executable, '-c', {later!r}], start_new_session=True, "
                 "stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)")
        test = f"{PY_TEST}; code=$?; grep -q 'a - b' calc.py && {Q(PY)} -c {Q(start)}; exit $code"
        r, result = self.mutrun([mutant("M1", KILL_PY, test=test), mutant("M2", KILL_SH, test=SH_TEST)],
                                "--jobs", "1")
        self.assertEqual([m["verdict"] for m in result["mutants"]], ["killed", "killed"], r.stdout + r.stderr)
        self.assertIsNone(result["clones"][0]["retired"])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_an_untracked_file_counts_where_git_status_hides_it(self):
        # The repository hides untracked files from a plain `git status`; a new directory, too.
        git(self.repo, "config", "status.showUntrackedFiles", "no")
        dirty = f"grep -q 'a - b' calc.py && mkdir junk && touch junk/file.txt; {PY_TEST}"
        r, result = self.mutrun([mutant("M1", KILL_PY, test=dirty), mutant("M2", KILL_SH, test=SH_TEST)],
                                "--jobs", "1")
        m = self.by_id(result)
        self.assertIn("after M1 git status shows: ?? junk/file.txt", result["clones"][0]["retired"] or "")
        self.assertEqual((m["M2"]["verdict"], m["M2"]["detail"]), ("not-run", "no clean clone was left"))
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)

    def test_the_git_of_the_caller_stays_out(self):
        # Variables that point git at another repository, and a hook of the repo: mutrun's git
        # sees neither, and the tests see no such variable.
        hook = os.path.join(self.repo, ".git", "hooks", "post-checkout")
        ran = os.path.join(self.tmp, "hook-ran")
        with open(hook, "w", encoding="utf-8") as f:
            f.write(f"#!/bin/sh\necho ran >> {Q(ran)}\n")
        os.chmod(hook, 0o755)
        env = dict(ENV, GIT_DIR=os.path.join(self.tmp, "nowhere"), GIT_WORK_TREE=self.tmp,
                   GIT_INDEX_FILE=os.path.join(self.tmp, "index"))
        test = f'env | grep -E "^GIT_(DIR|WORK_TREE|INDEX_FILE)=" && exit 9; {PY_TEST}'
        r, result = self.mutrun([mutant("M1", KILL_PY, test=test)], env=env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(result["mutants"][0]["verdict"], "killed")
        self.assertFalse(os.path.exists(ran), "a hook of the repo ran")

    def test_no_stale_bytecode_runs(self):
        # The suite pins the mtime of calc.py, so the cache Python wrote for one version of it
        # matches another version of the same size: only removing the cache keeps it honest.
        pin = "import os; os.utime('calc.py', (1000000000, 1000000000))"
        r, result = self.mutrun([mutant("M1", KILL_PY, suite="calc"),
                                 mutant("M2", SURVIVE_SH, suite="calc", expect="survived")],
                                "--jobs", "1", suites={"calc": f"{Q(PY)} -c {Q(pin)} && {PY_TEST}"})
        m = self.by_id(result)
        self.assertEqual(m["M1"]["verdict"], "killed", "the mutant ran as the clean code was cached")
        self.assertEqual(m["M2"]["verdict"], "survived", "the clean code ran as the mutant was cached")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_a_clone_whose_setup_fails_is_not_used(self):
        # Setup fails in c1 alone; both mutants have to run in c2.
        count = os.path.join(self.tmp, "setups")
        setup = f'echo setup >> {Q(count)}; case "$(pwd)" in */c1) exit 4;; esac'
        r, result = self.mutrun([mutant("M1", KILL_PY, test=PY_TEST), mutant("M2", KILL_SH, test=SH_TEST)],
                                "--jobs", "2", setup=setup)
        c1 = result["clones"][0]
        self.assertIn("setup exit 4 after", c1["retired"] or "", r.stderr)
        self.assertEqual(self.runs("setups"), 2, "setup ran in both clones")
        m = self.by_id(result)
        self.assertEqual((m["M1"]["verdict"], m["M2"]["verdict"]), ("killed", "killed"), r.stdout)
        for ident in ("M1", "M2"):
            with open(m[ident]["log"], encoding="utf-8") as f:
                self.assertTrue(f.readline().startswith(f"# mutrun {ident} in c2:"), ident)
        self.assertTrue(os.path.exists(os.path.join(self.out, "setup", "c1.log")))
        self.assertEqual(worktrees(self.repo), [self.repo])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


class WaysOut(Case):
    """Every way out the process can catch removes the clones and writes result.json."""

    def start(self, mutants, out, env=ENV, suites=None, jobs=1, **pipes):
        path = os.path.join(self.tmp, "plan.toml")
        with open(path, "w", encoding="utf-8") as f:
            f.write(toml_plan(self.repo, mutants, suites=suites))
        return subprocess.Popen([MUTRUN, "--jobs", str(jobs), "--timeout", "60", "--out", out, path],
                                env=env, text=True, **({"stdout": subprocess.PIPE, "stderr": subprocess.PIPE} | pipes))

    def wait_for(self, proc, marker, what):
        deadline = time.monotonic() + 30
        while not os.path.exists(marker) and time.monotonic() < deadline and proc.poll() is None:
            time.sleep(0.05)
        self.assertTrue(os.path.exists(marker), what)

    def end(self, proc, signum=None):
        try:
            if signum is not None:
                proc.send_signal(signum)
            return proc.communicate(timeout=30)
        except subprocess.TimeoutExpired:
            self.fail("mutrun did not end within 30s")
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.communicate()

    def result(self, out):
        with open(os.path.join(out, "result.json"), encoding="utf-8") as f:
            return json.load(f)

    def test_an_interrupt_puts_everything_back(self):
        # The test of the mutant marks that it runs and then sleeps for a minute; the clean
        # code sleeps for no time, so the baseline is quick. Ctrl-C, a kill and a closed terminal.
        script = ("import calc, sys, time; calc.DELAY and open(sys.argv[1], 'w').close(); "
                  "time.sleep(calc.DELAY)")
        for signum in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            with self.subTest(signal.Signals(signum).name):
                out = os.path.join(self.tmp, f"out-{signum}")
                marker = os.path.join(self.tmp, f"running-{signum}")
                proc = self.start([mutant("M1", SLOW_PY, test=f"{Q(PY)} -c {Q(script)} {Q(marker)}")], out)
                self.wait_for(proc, marker, "the mutant never ran")
                stdout, stderr = self.end(proc, signum)
                self.assertEqual(proc.returncode, 130, stdout + stderr)
                result = self.result(out)
                m = result["mutants"][0]
                self.assertEqual((result["interrupted"], m["verdict"], m["detail"]),
                                 (True, "not-run", "interrupted"))
                self.assertEqual(worktrees(self.repo), [self.repo], "a clone was left: " + stderr)
                self.assertFalse(os.path.exists(os.path.join(out, "clones")))
                with open(os.path.join(self.repo, "calc.py"), encoding="utf-8") as f:
                    self.assertEqual(f.read(), FILES["calc.py"])

    def test_a_signal_while_a_clone_is_made(self):
        # A git that marks when `worktree add` has made the clone and then takes three more
        # seconds to end: the signal comes while mutrun waits for it.
        marker = os.path.join(self.tmp, "adding")
        fake = os.path.join(self.tmp, "fakebin")
        os.makedirs(fake)
        with open(os.path.join(fake, "git"), "w", encoding="utf-8") as f:
            f.write(f'#!/bin/sh\n{Q(shutil.which("git"))} "$@"; code=$?\n'
                    f'case " $* " in *" worktree add "*) : > {Q(marker)}; sleep 3;; esac\n'
                    'exit $code\n')
        os.chmod(os.path.join(fake, "git"), 0o755)
        env = dict(ENV, PATH=fake + os.pathsep + ENV.get("PATH", ""))
        proc = self.start([mutant("M1", KILL_PY, test=PY_TEST)], self.out, env=env)
        self.wait_for(proc, marker, "no clone was being made")
        stdout, stderr = self.end(proc, signal.SIGTERM)
        self.assertEqual(worktrees(self.repo), [self.repo], "a clone was left: " + stderr)
        self.assertEqual(proc.returncode, 130, stdout + stderr)
        result = self.result(self.out)
        self.assertEqual((result["interrupted"], [(c["name"], c["removed"]) for c in result["clones"]]),
                         (True, [("c1", True)]))
        self.assertEqual(result["mutants"][0]["verdict"], "not-run")

    def test_the_first_line_names_the_commit_and_the_directory(self):
        # It comes before the clones are made: after a KILL it alone says where they are. The
        # git here cannot make one, and the plan has two mutants with one test command.
        fake = os.path.join(self.tmp, "fakebin")
        os.makedirs(fake)
        with open(os.path.join(fake, "git"), "w", encoding="utf-8") as f:
            f.write('#!/bin/sh\ncase " $* " in *" worktree add "*) echo no clone >&2; exit 1;; esac\n'
                    f'exec {Q(shutil.which("git"))} "$@"\n')
        os.chmod(os.path.join(fake, "git"), 0o755)
        env = dict(ENV, PATH=fake + os.pathsep + ENV.get("PATH", ""))
        r, _ = self.mutrun([mutant("M1", KILL_PY, test=PY_TEST), mutant("M2", KILL_PY, test=PY_TEST)], env=env)
        self.assertEqual(r.stderr.splitlines()[0], "mutrun: 2 mutants, 1 baseline, commit "
                         f"{git(self.repo, 'rev-parse', 'HEAD')[:12]}, out {self.out}")
        self.assertIn("no clone", r.stderr)

    def test_an_interrupt_during_a_baseline(self):
        marker = os.path.join(self.tmp, "running")
        proc = self.start([mutant("M1", KILL_PY, test=f": > {Q(marker)}; sleep 60")], self.out)
        self.wait_for(proc, marker, "the baseline never ran")
        stdout, stderr = self.end(proc, signal.SIGTERM)
        self.assertEqual(proc.returncode, 130, stdout + stderr)
        result = self.result(self.out)
        self.assertEqual([(b["verdict"], b["detail"]) for b in result["baselines"]],
                         [("not-run", "interrupted")])
        self.assertEqual([(m["verdict"], m["detail"]) for m in result["mutants"]],
                         [("not-run", "interrupted")])

    def test_an_interrupt_ends_tests_deaf_to_term(self):
        # Four at once, each with the two seconds from TERM to KILL: together, not in turn.
        markers = [os.path.join(self.tmp, f"running-{k}") for k in range(4)]
        proc = self.start([mutant(f"M{k}", KILL_PY, test=f"trap '' TERM; : > {Q(marker)}; sleep 15")
                           for k, marker in enumerate(markers)], self.out, jobs=4)
        for marker in markers:
            self.wait_for(proc, marker, "a baseline never ran")
        started = time.monotonic()
        stdout, stderr = self.end(proc, signal.SIGINT)
        self.assertLess(time.monotonic() - started, 7)
        self.assertEqual(proc.returncode, 130, stdout + stderr)
        self.assertEqual(worktrees(self.repo), [self.repo], "a clone was left: " + stderr)

    def test_a_failure_before_the_first_step_is_not_a_verdict(self):
        file = os.path.join(self.tmp, "file")
        plan = os.path.join(self.tmp, "plan.toml")
        open(file, "w").close()
        with open(plan, "w", encoding="utf-8") as f:
            f.write(toml_plan(self.repo, [mutant("M1", KILL_PY, test=PY_TEST)]))
        no_git = dict(ENV, PATH=os.path.join(self.tmp, "nowhere"))
        cases = {"an --out that cannot be made": (os.path.join(file, "out"), ENV, file),
                 "no git on the PATH": (self.out, no_git, "'git'")}
        for name, (out, env, named) in cases.items():
            with self.subTest(name):
                r = subprocess.run([PY, MUTRUN, "--out", out, plan], env=env, capture_output=True,
                                   text=True, timeout=60)
                self.assertEqual(r.returncode, 3, r.stderr)
                self.assertIn(named, r.stderr)

    def test_a_reader_that_goes_away(self):
        # `mutrun … | head -1`: the reader closes the pipe after the first line, and M1 waits
        # until it has. The run goes on to the end with no line more and no traceback.
        closed = os.path.join(self.tmp, "closed")
        wait = f"if grep -q 'a - b' calc.py; then while [ ! -e {Q(closed)} ]; do sleep 0.05; done; fi"
        suites = {"calc": f"{wait}; {PY_TEST} && {SH_TEST}"}
        errors = os.path.join(self.tmp, "stderr")
        with open(errors, "w", encoding="utf-8") as err:
            proc = self.start([mutant("M1", KILL_PY, suite="calc"), mutant("M2", KILL_SH, suite="calc")],
                              self.out, suites=suites, stderr=err)
        try:
            first = proc.stdout.readline()
            proc.stdout.close()
            open(closed, "w").close()
            proc.wait(timeout=60)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
        with open(errors, encoding="utf-8") as f:
            stderr = f.read()
        self.assertTrue(first.startswith("baseline suite calc: green"), first)
        self.assertNotIn("Traceback", stderr)
        self.assertNotIn("Exception ignored", stderr)
        self.assertEqual(proc.returncode, 0, stderr)
        result = self.result(self.out)
        self.assertEqual([m["verdict"] for m in result["mutants"]], ["killed", "killed"])
        self.assertEqual(result["failures"], [])
        self.assertEqual(worktrees(self.repo), [self.repo])

    def in_process(self, patch):
        """main() of mutrun in this process, with PATCH(module) applied first: the code it
        returns, or "raised" when an exception got out of it."""
        module = load_mutrun()
        module.ENV = {k: v for k, v in ENV.items() if k not in module.GIT_REDIRECTS}
        patch(module)
        path = os.path.join(self.tmp, "plan.toml")
        with open(path, "w", encoding="utf-8") as f:
            f.write(toml_plan(self.repo, [mutant("M1", KILL_PY, test=PY_TEST), mutant("M2", KILL_SH, test=SH_TEST)]))
        handlers = {s: signal.getsignal(s) for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)}
        stdout, stderr = io.StringIO(), io.StringIO()
        try:
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                try:
                    code = module.main(["--jobs", "1", "--out", self.out, path])
                except BaseException:
                    code = "raised"
        finally:
            for s, h in handlers.items():
                signal.signal(s, h)
        return code, stdout.getvalue(), stderr.getvalue()

    def test_a_failure_of_mutrun_itself(self):
        def boom(*_):
            raise RuntimeError("boom")

        where = {"the main thread": lambda module: setattr(module.Run, "together", boom),
                 "a worker": lambda module: setattr(module.Run, "run_mutant", boom)}
        for k, (name, patch) in enumerate(where.items()):
            with self.subTest(name):
                self.out = os.path.join(self.tmp, f"out{k}")
                code, stdout, stderr = self.in_process(patch)
                self.assertEqual(worktrees(self.repo), [self.repo], "a clone was left: " + stderr)
                self.assertEqual(code, 3, stdout + stderr)
                result = self.result(self.out)
                self.assertIn("RuntimeError('boom')", result["failures"][0])
                self.assertEqual(result["exit"], 3)
                self.assertIn("mutrun: failed: ", stderr)
                self.assertIn("mutrun failed: 1", stdout)
                self.assertEqual([m["verdict"] for m in result["mutants"]], ["not-run", "not-run"])

    def test_a_failure_of_mutrun_in_a_baseline(self):
        def boom(*_):
            raise RuntimeError("boom")

        code, stdout, stderr = self.in_process(lambda module: setattr(module.Run, "run_baseline", boom))
        self.assertEqual(code, 3, stdout + stderr)
        result = self.result(self.out)
        failed = "mutrun failed: RuntimeError('boom')"
        self.assertEqual([(b["name"], b["verdict"], b["detail"]) for b in result["baselines"]],
                         [("test-1", "not-run", failed),
                          ("test-2", "not-run", "no clean clone was left")])
        self.assertEqual([(m["verdict"], m["detail"]) for m in result["mutants"]],
                         [("not-run", f"baseline test-1 not run: {failed}"),
                          ("not-run", "baseline test-2 not run: no clean clone was left")])

    def test_a_failure_of_mutrun_in_a_mutant(self):
        def boom(*_):
            raise RuntimeError("boom")

        code, stdout, stderr = self.in_process(lambda module: setattr(module.Run, "run_mutant", boom))
        self.assertEqual(code, 3, stdout + stderr)
        self.assertEqual([(m["verdict"], m["detail"]) for m in self.result(self.out)["mutants"]],
                         [("not-run", "mutrun failed: RuntimeError('boom')"),
                          ("not-run", "no clean clone was left")])


def main(names):
    loader = unittest.TestLoader()
    module = sys.modules[__name__]
    tests = loader.loadTestsFromNames(names, module) if names else loader.loadTestsFromModule(module)
    result = unittest.TextTestRunner(stream=sys.stdout, verbosity=2).run(tests)
    bad = {getattr(t, "test_case", t).id() for t, _ in result.failures + result.errors}
    bad |= {t.id() for t in result.unexpectedSuccesses}
    passed = result.testsRun - len(bad) - len(result.skipped)
    print(f"passed: {passed}  failed: {len(bad)}")
    return 1 if bad or passed == 0 else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

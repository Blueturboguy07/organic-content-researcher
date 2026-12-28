"""FR9 of docs/INVARIANTS.md: nothing outlives the reader. Real processes, real signals.

Every pipeline of a test sleeps for a number of seconds that nobody else uses, so it can be found in the list of processes.
Only processes with that number, and the programs that a test started itself, ever get a signal.
"""
from __future__ import annotations

try:
    from tests import _safe_env
except ImportError:
    import _safe_env

import json
import os
import random
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest import mock

if _safe_env.ROOT not in sys.path:
    sys.path.insert(0, _safe_env.ROOT)

from hypothesis import example, given, settings, strategies as st  # noqa: E402
from researcher.util import tied_output  # noqa: E402

PATIENCE = 6  # seconds in which all must be gone. The pipelines themselves would stay for minutes.


def open_files():
    return len(os.listdir("/dev/fd"))


def processes():
    """[(pid, group, state, command)] of this computer."""
    out = subprocess.run(["ps", "-axo", "pid=,pgid=,stat=,command="], capture_output=True, text=True, errors="replace", check=True).stdout
    rows = [line.split(None, 3) for line in out.splitlines()]
    return [(int(r[0]), int(r[1]), r[2], r[3] if len(r) > 3 else "") for r in rows]


def until(check, seconds=PATIENCE):
    end = time.monotonic() + seconds
    while True:
        got = check()
        if got or time.monotonic() > end:
            return got
        time.sleep(0.05)


class _Marked(unittest.TestCase):
    def marker(self):
        mark = f"{random.SystemRandom().randint(300, 400)}.{time.time_ns() % 10**12:012d}{os.getpid()}"
        self.addCleanup(self.sweep, mark)
        return mark

    @staticmethod
    def of(mark):
        return [p for p in processes() if mark in p[3]]

    def sleeping(self, mark):
        """The sleep commands themselves, without the shells around them."""
        return [p for p in self.of(mark) if p[3].split()[0].endswith("sleep")]

    def sweep(self, mark):
        for pid, *_ in self.of(mark):
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass

    def assert_all_gone(self, mark, groups, note):
        self.assertNotIn(os.getpgrp(), groups)
        left = lambda: [p for p in processes() if mark in p[3] or p[1] in groups]  # noqa: E731
        until(lambda: not left())
        self.assertEqual(left(), [], note)


def busy(mark, most=300):
    """A shell line that starts one process after the other. So the end often comes while one is being born."""
    return f"n=0; while [ $n -lt {most} ]; do sleep {mark} & n=$((n+1)); done; wait"


class ParentEnds(_Marked):
    """P is a real Python process that waits in tied_output, like the reader."""

    PARENT = textwrap.dedent("""
        import os, signal, sys, threading, time
        from researcher.util import tied_output
        signal.signal(signal.SIGINT, signal.default_int_handler)  # a program started in the background may ignore these two
        signal.signal(signal.SIGHUP, signal.SIG_DFL)
        job = __import__("json").loads(sys.stdin.readline())
        for cmd in job["commands"]:
            threading.Thread(target=tied_output, args=(cmd, 200, b"x" * 300_000), daemon=True).start()
        print("started", flush=True)
        end = sys.stdin.readline().strip()  # how to end. Until then it waits, as the reader does
        if end == "returns":
            sys.exit(0)
        if end == "raises":
            raise RuntimeError("the reader broke")
        if end == "at once":
            os._exit(1)
    """)

    def parent(self, commands):
        p = subprocess.Popen([sys.executable, "-c", self.PARENT], cwd=_safe_env.ROOT, env=_safe_env.subproc_env(), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, text=True, start_new_session=True)
        self.addCleanup(self.close, p)
        p.stdin.write(json.dumps({"commands": commands}) + "\n")
        p.stdin.flush()
        self.assertEqual(p.stdout.readline(), "started\n")
        return p

    @staticmethod
    def close(p):
        if p.poll() is None:
            p.kill()
        p.wait()
        p.stdin.close()
        p.stdout.close()

    def one(self, how, stopped, shape):
        mark = self.marker()
        commands = {"pipeline": [f"sleep {mark} | sleep {mark} | sleep {mark}"],
                    "deaf to other signals": [f"trap '' TERM HUP INT; sleep {mark} | (trap '' TERM HUP INT PIPE; sleep {mark}; sleep {mark}) | sleep {mark}"],
                    "in the background": [f"sleep {mark} & (sleep {mark} &) ; sleep {mark}"],
                    "list": [["/bin/sleep", mark]],
                    "several at once": [f"sleep {mark} | sleep {mark}"] * 3}[shape]
        many = {"list": 1, "several at once": 6}.get(shape, 3)
        p = self.parent(commands)
        self.assertEqual(len(until(lambda: len(self.sleeping(mark)) == many and self.sleeping(mark)) or ()), many, "the check itself must see the pipeline")
        parts = self.of(mark)
        groups = {g for _, g, _, _ in parts}
        chosen = {"none": [], "one part": self.sleeping(mark)[1:2] or self.sleeping(mark), "every sleep": self.sleeping(mark), "the whole group": parts}[stopped]
        for pid, *_ in chosen:
            os.kill(pid, signal.SIGSTOP)
        ids = {pid for pid, *_ in chosen}
        self.assertTrue(until(lambda: all("T" in state for pid, _, state, _ in processes() if pid in ids)))
        self.assertIsNone(p.poll())
        if isinstance(how, tuple):
            os.killpg(p.pid, how[0])  # P leads a group of its own
        elif isinstance(how, str):
            p.stdin.write(how + "\n")
            p.stdin.flush()
        else:
            os.kill(p.pid, how)
        p.wait(20)
        self.assert_all_gone(mark, groups, (how, stopped, shape))

    def test_FR9_nothing_is_left_when_the_parent_ends(self):
        cases = [(how, stopped, shape) for how in (signal.SIGKILL, signal.SIGTERM) for stopped in ("none", "one part", "every sleep") for shape in ("pipeline", "deaf to other signals")]
        cases += [(signal.SIGKILL, "one part", shape) for shape in ("in the background", "list", "several at once")]
        cases += [(how, "one part", "pipeline") for how in (signal.SIGINT, signal.SIGHUP, "returns", "raises", "at once")]
        self.each(cases)

    def test_FR9_the_whole_group_was_paused(self):
        """Every process of G is killed, stopped ones included, also when all of them are stopped, as `kill -STOP -G` does."""
        self.each([(how, "the whole group", "pipeline") for how in (signal.SIGKILL, signal.SIGTERM)])

    def test_FR9_the_group_of_the_parent_gets_the_signal(self):
        """Ctrl-C and a closed terminal reach every process in the group of P, not only P."""
        self.each([((sig,), stopped, "pipeline") for sig in (signal.SIGKILL, signal.SIGINT, signal.SIGHUP) for stopped in ("none", "the whole group")])

    def test_FR9_the_parent_ends_at_any_moment(self):
        """P is killed before each line of tied_output in turn, from its first to its last, at once and after a short rest."""
        code = textwrap.dedent("""
            import os, signal, subprocess, sys, time
            from researcher.util import tied_output
            cmd, moment, rest = sys.argv[1], int(sys.argv[2]), float(sys.argv[3])
            seen = 0
            class Noted(subprocess.Popen):
                def __init__(self, *a, **kw):
                    super().__init__(*a, **kw)
                    os.write(1, b"%d\\n" % self.pid)
            subprocess.Popen = Noted
            def trace(frame, event, arg):
                global seen
                if frame.f_code is not tied_output.__code__:
                    return None
                if event == "line":
                    seen += 1
                    if seen == moment:
                        time.sleep(rest)
                        os.kill(os.getpid(), signal.SIGKILL)
                return trace
            sys.settrace(trace)
            tied_output(cmd, 0.4)
            sys.settrace(None)
            print("lines", seen)
        """)

        def run(moment, rest):
            mark = self.marker()
            p = subprocess.run([sys.executable, "-c", code, f"sleep {mark} | sleep {mark}", str(moment), str(rest)], cwd=_safe_env.ROOT, env=_safe_env.subproc_env(),
                               stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, timeout=60)
            words = p.stdout.split()
            started = {int(w) for w in words if w.isdigit()} if "lines" not in words else {int(w) for w in words[:words.index("lines")]}
            time.sleep(0.2)  # a command that waited for P must not start now
            left = lambda: [x for x in processes() if mark in x[3] or x[0] in started or x[1] in started]  # noqa: E731
            until(lambda: not left())
            return p.returncode, words, left()

        returncode, words, left = run(0, 0)
        self.assertEqual((returncode, words[-2], left), (0, "lines", []))
        lines = int(words[-1])
        self.assertGreater(lines, 5)
        with ThreadPoolExecutor(6) as pool:
            for case, job in [((n, rest), pool.submit(run, n, rest)) for n in range(1, lines + 1) for rest in (0, 0.3)]:
                with self.subTest(moment=case[0], rest=case[1]):
                    returncode, words, left = job.result()
                    self.assertEqual(returncode, -signal.SIGKILL, "the check itself must end P")
                    self.assertEqual(left, [])

    def test_FR9_the_parent_ends_while_processes_are_being_started(self):
        for n in range(6):
            with self.subTest(n):
                mark = self.marker()
                p = self.parent([busy(mark, 150)] * 5)
                self.assertTrue(until(lambda: self.sleeping(mark)))
                time.sleep(0.01 * (n % 4))
                p.kill()
                p.wait()
                self.assert_all_gone(mark, set(), "one was born during the kill")

    def test_FR9_ctrl_c_while_it_waits(self):
        """The interrupt reaches the caller, who may go on, and the pipeline is gone."""
        code = textwrap.dedent("""
            import signal, sys
            from researcher.util import tied_output
            signal.signal(signal.SIGINT, signal.default_int_handler)
            try:
                print("started", flush=True)
                print(tied_output(sys.stdin.readline(), 200), flush=True)
            except KeyboardInterrupt:
                print("interrupted", flush=True)
            sys.stdin.readline()
        """)
        mark = self.marker()
        p = subprocess.Popen([sys.executable, "-c", code], cwd=_safe_env.ROOT, env=_safe_env.subproc_env(), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        self.addCleanup(self.close, p)
        self.assertEqual(p.stdout.readline(), "started\n")
        p.stdin.write(f"sleep {mark} | sleep {mark}\n")
        p.stdin.flush()
        self.assertTrue(until(lambda: len(self.sleeping(mark)) == 2))
        groups = {g for _, g, _, _ in self.of(mark)}
        os.kill(p.pid, signal.SIGINT)
        self.assertEqual(p.stdout.readline(), "interrupted\n")
        self.assertIsNone(p.poll())
        self.assert_all_gone(mark, groups, "the caller goes on")

    def each(self, cases):
        with ThreadPoolExecutor(5) as pool:
            for case, job in [(c, pool.submit(self.one, *c)) for c in cases]:
                with self.subTest(case):
                    job.result()

    def test_FR9_the_downloads_and_ffmpeg_calls_of_the_reader(self):
        """The reader itself, with programs named yt-dlp and ffmpeg that never finish. It is killed while they run."""
        reader = textwrap.dedent("""
            import base64, os, sys
            from unittest import mock
            from researcher import db as D, describe, format_reader, llm
            kind, folder, port = sys.argv[1:]
            D.DB_PATH = os.path.join(folder, "store.sqlite")
            item = {"id": f"{kind}:1", "platform": kind, "url": "http://127.0.0.1:9/v", "title": "t", "text": "", "duration": 9.0, "extra": {"video_url": "http://127.0.0.1:9/v.mp4"}}
            jpeg = b"\\xff\\xd8\\xff" + b"x" * 3000
            if kind == "sheet":
                describe.frames_for = lambda it: ([jpeg] * 3, "note")
            with mock.patch.object(llm, "chat", side_effect=RuntimeError("no model here")):
                format_reader.run(D.connect(), [item], log=lambda *a: None)
        """)
        programs = tempfile.mkdtemp(prefix="programs_")
        self.addCleanup(shutil.rmtree, programs, True)
        for name in ("yt-dlp", "ffmpeg", "ffprobe", "curl"):
            path = os.path.join(programs, name)
            with open(path, "w") as fh:
                fh.write('#!/bin/sh\n[ "$1" = first ] || sleep $MARK\n')
            os.chmod(path, 0o755)
            subprocess.run([path, "first"], check=True, timeout=60)  # macOS checks a new program at its first start, which can take many seconds

        def one(kind):
            mark = self.marker()
            with tempfile.TemporaryDirectory() as folder:
                extra = {"PATH": programs + os.pathsep + os.environ["PATH"], "MARK": mark}
                if kind == "elsewhere":
                    extra["FRAMES_COMMAND"] = f"sleep {mark} | sleep {mark}"
                p = subprocess.Popen([sys.executable, "-c", reader, kind, folder, "9"], cwd=_safe_env.ROOT, env=_safe_env.subproc_env(extra),
                                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                try:
                    self.assertTrue(until(lambda: self.sleeping(mark), 15), f"{kind}: no download was started")
                    time.sleep(0.2)
                    groups = {g for _, g, _, _ in self.of(mark)}
                    os.kill(self.sleeping(mark)[0][0], signal.SIGSTOP)
                    self.assertIsNone(p.poll())
                finally:
                    p.kill()
                    p.wait()
                self.assert_all_gone(mark, groups, kind)
        with ThreadPoolExecutor(4) as pool:
            for kind, job in [(k, pool.submit(one, k)) for k in ("tiktok", "instagram", "sheet", "elsewhere")]:
                with self.subTest(kind):
                    job.result()


class CommandEnds(_Marked):
    """P goes on, and the command ends or runs out of time."""

    def timed(self, *args):
        start = time.monotonic()
        got = tied_output(*args)
        return got, time.monotonic() - start

    def test_FR9_the_time_limit(self):
        def one(cmd, stop, data):
            mark = self.marker()
            cmd = [x.replace("MARK", mark) for x in cmd] if isinstance(cmd, list) else cmd.replace("MARK", mark)
            groups = set()
            with ThreadPoolExecutor(1) as pool:
                job = pool.submit(self.timed, cmd, 2, data)
                self.assertTrue(until(lambda: self.sleeping(mark), 1.5), "the check itself must see the command")
                time.sleep(0.2)
                parts = self.of(mark)
                groups |= {g for _, g, _, _ in parts}
                for pid, *_ in parts if stop == "all" else parts[-1:] if stop else ():
                    os.kill(pid, signal.SIGSTOP)
                (code, out), took = job.result()
            self.assertIsNone(code, cmd)
            self.assertIsInstance(out, bytes)
            self.assertTrue(1.9 <= took < 2 + PATIENCE / 2, (cmd, took))
            self.assert_all_gone(mark, groups, cmd)
        cases = [("sleep MARK | sleep MARK", None, b""), ("sleep MARK | sleep MARK", "one", b""), ("sleep MARK | sleep MARK", "all", b""), (["/bin/sleep", "MARK"], None, b""),
                 ("trap '' TERM; (trap '' TERM; sleep MARK; sleep MARK) | cat", None, b""), ("sleep MARK", None, b"x" * 3_000_000), ("(sleep MARK &) ; sleep MARK", "one", b"")]
        with ThreadPoolExecutor(len(cases)) as pool:
            for case, job in [(c, pool.submit(one, *c)) for c in cases]:
                with self.subTest(case[:2]):
                    job.result()

    def test_FR9_the_time_limit_comes_while_processes_are_being_started(self):
        for n in range(6):
            with self.subTest(n):
                mark = self.marker()
                self.assertEqual(tied_output(busy(mark), 0.06 + 0.04 * n), (None, b""))
                self.assert_all_gone(mark, set(), "one was born during the kill")

    def test_FR9_the_command_ends_while_its_leftovers_start_more(self):
        """One that is born during the kill would live on, and hold the output until the time limit."""
        for n in range(10):
            with self.subTest(n):
                mark = self.marker()
                got = tied_output(f"({busy(mark)}) & sleep 0.0{n}; echo done", 4)
                self.assert_all_gone(mark, set(), "one was born during the kill")
                self.assertEqual(got, (0, b"done\n"))

    def test_FR9_leftovers_in_the_background_are_ended(self):
        for name, cmd in (("one", "sleep MARK >/dev/null 2>&1 & echo done"), ("a pipeline", "(sleep MARK | sleep MARK) </dev/null >/dev/null 2>&1 & echo done"),
                          ("a child of a child", "(sleep MARK >/dev/null 2>&1 &) ; echo done"), ("a paused one", "sleep MARK >/dev/null 2>&1 & sleep 0.3; kill -STOP $!; echo done"),
                          ("deaf", "(trap '' TERM HUP; sleep MARK; sleep MARK) >/dev/null 2>&1 & echo done")):
            with self.subTest(name):
                mark = self.marker()
                got, took = self.timed(cmd.replace("MARK", mark), 8)
                self.assertEqual(got, (0, b"done\n"))
                self.assertLess(took, 4)
                self.assert_all_gone(mark, set(), name)

    def test_FR9_a_leftover_that_holds_the_output_open(self):
        """The command has ended, so what it left behind is killed. Nobody waits for it until the time limit."""
        mark = self.marker()
        got, took = self.timed(f"sleep {mark} & echo done", 8)
        self.assert_all_gone(mark, set(), "")
        self.assertEqual(got, (0, b"done\n"))
        self.assertLess(took, 4)

    def test_the_time_limit_holds_when_something_outside_the_group_has_the_output(self):
        """A program that starts a session of its own is not in G. It may live on, but the caller gets (None, b"") at the limit."""
        code = "import os, time\nif os.fork() == 0:\n    os.setsid()\n    time.sleep(12)\n    os._exit(0)\ntime.sleep(60)"
        got, took = self.timed([sys.executable, "-c", code], 2)
        self.assertEqual(got, (None, b""))
        self.assertLess(took, 2 + PATIENCE / 2)

    def test_the_command_ends_and_something_outside_the_group_has_the_output(self):
        """The output is complete only when the helper closes it. The caller waits for that, but not longer than the limit."""
        code = "import os, time\nif os.fork() == 0:\n    os.setsid()\n    time.sleep(%s)\n    os.write(1, b'late')\n    os._exit(0)\ntime.sleep(0.3)\nos.write(1, b'first ')"
        got, took = self.timed([sys.executable, "-c", code % 2], 30)
        self.assertEqual(got, (0, b"first late"))
        self.assertLess(took, 20)
        got, took = self.timed([sys.executable, "-c", code % 12], 3)
        self.assertEqual(got, (None, b""))
        self.assertLess(took, 3 + PATIENCE / 2)

    def test_an_interrupt_leaves_nothing_while_the_caller_keeps_the_error(self):
        """A caller may log the error later, and it holds on to all that the call had open. So the call itself has to clean up."""
        class Enough(Exception):
            pass

        def enough(*_):
            raise Enough
        pids = []

        class Noted(subprocess.Popen):
            def __init__(self, *a, **kw):
                super().__init__(*a, **kw)
                pids.append(self.pid)
        self.addCleanup(signal.signal, signal.SIGALRM, signal.signal(signal.SIGALRM, enough))
        kept, before = [], open_files()
        for _ in range(5):
            try:
                with mock.patch.object(subprocess, "Popen", Noted):
                    signal.setitimer(signal.ITIMER_REAL, 0.5)
                    tied_output("sleep 60 | sleep 60", 30)
            except Enough as error:
                kept.append(error)
            with self.assertRaises(ChildProcessError, msg="a child was not waited for"):
                os.waitpid(-1, os.WNOHANG)
        self.assertEqual((len(kept), len(pids)), (5, 10))
        # The output pipe stays open when the reading thread is late at that moment (about 1 in 200). Not every time, though.
        until(lambda: open_files() <= before + 2)
        self.assertLessEqual(open_files(), before + 2)
        left = lambda: [p for p in processes() if p[0] in pids or p[1] in pids]  # noqa: E731
        until(lambda: not left())
        self.assertEqual(left(), [])

    def test_a_caller_that_ignores_the_signal_to_end(self):
        """Children inherit that. The call still comes back, and the command is still killed at the limit."""
        self.addCleanup(signal.signal, signal.SIGTERM, signal.signal(signal.SIGTERM, signal.SIG_IGN))
        got = []
        calls = threading.Thread(target=lambda: got.extend([tied_output("echo hi", 10), tied_output("sleep 60 | sleep 60", 0.3)]), daemon=True)
        calls.start()
        calls.join(20)
        self.assertEqual(got, [(0, b"hi\n"), (None, b"")])

    def test_nothing_is_kept_after_many_calls(self):
        """No process, pipe or thread of any call is left, however the call ended. One after the other, and several at once."""
        pids, broken = [], []

        class Noted(subprocess.Popen):
            def __init__(self, *a, **kw):
                super().__init__(*a, **kw)
                pids.append(self.pid)
        big = b"x" * 300_000
        calls = [("true", 10), ("cat; exit 3", 10, big), ("echo hi", 10, big), ("no-such-program-here", 10), ("sleep 60 >/dev/null 2>&1 & echo hi", 10), ("sleep 60 & echo hi", 10), ("kill -9 $$", 10),
                 ("sleep 60 | sleep 60", 0.1), ("sleep 60", 0.1, big), ("trap '' TERM; echo early; sleep 60; sleep 60", 0.1), (["/bin/sleep", "60"], 0), ("cat; sleep 60", 0.1, big), (["a\0b"], 10)]

        def one(call):
            try:
                return tied_output(*call)
            except ValueError:  # the last one cannot be started at all
                return "not started"
        one(calls[0])
        until(lambda: threading.active_count() == 1, 2)
        for name, workers, rounds in (("one after the other", 1, 4), ("several at once", 8, 12)):
            with self.subTest(name), mock.patch.object(subprocess, "Popen", Noted), mock.patch.object(threading, "excepthook", broken.append):
                del pids[:]
                before, threads = open_files(), set(threading.enumerate())
                with ThreadPoolExecutor(workers) as pool:
                    got = list(pool.map(one, calls * rounds))
                self.assertEqual([type(g) for g in got].count(str), rounds)
                self.assertEqual({g for g in got[7:12]}, {(None, b"")})
                with self.assertRaises(ChildProcessError, msg="a child was not waited for"):
                    os.waitpid(-1, os.WNOHANG)
                until(lambda: set(threading.enumerate()) <= threads and open_files() <= before)
                self.assertEqual(set(threading.enumerate()) - threads, set())
                self.assertLessEqual(open_files(), before)
                started = set(pids)
                self.assertGreaterEqual(len(started), len(calls) * rounds, "the check itself must see what is started")
                left = lambda: [p for p in processes() if p[0] in started or p[1] in started]  # noqa: E731
                until(lambda: not left())
                self.assertEqual(left(), [])
                self.assertEqual(broken, [])

    def test_the_command_gets_no_pipe_of_the_caller(self):
        """Only P holds the pipe that the watcher waits on. So the command has the same open files as under a plain shell."""
        line = "ls /dev/fd"
        self.assertEqual(tied_output(line, 10), (0, subprocess.run(["/bin/sh", "-c", line], capture_output=True, check=True).stdout))

    def test_one_that_ends_leaves_the_others_alone(self):
        with ThreadPoolExecutor(6) as pool:
            slow = [pool.submit(tied_output, f"sleep 1.{n}; echo {n}", 20) for n in range(3)]
            self.assertEqual([tied_output(f"echo {n}", 20) for n in range(20)], [(0, f"{n}\n".encode()) for n in range(20)])
            (code, _), took = self.timed("sleep 30", 0.3)
            self.assertIsNone(code)
            self.assertLess(took, 4)
            self.assertEqual([j.result() for j in slow], [(0, f"{n}\n".encode()) for n in range(3)])


class Output(unittest.TestCase):
    def setUp(self):
        start = time.monotonic()
        self.addCleanup(lambda: self.assertLess(time.monotonic() - start, 60, "short commands, but one of them did not come back in time"))

    def test_exit_codes(self):
        for code in (0, 1, 3, 77, 255):
            self.assertEqual(tied_output(f"printf abc; exit {code}", 10), (code, b"abc"))
            self.assertEqual(tied_output(["sh", "-c", f"exit {code}"], 10), (code, b""))
        self.assertEqual(tied_output("false | true", 10), (0, b""))
        self.assertEqual(tied_output("true | false", 10), (1, b""))
        self.assertEqual(tied_output("no-such-program-here", 10), (127, b""))
        self.assertNotIn(tied_output("kill -9 $$", 10)[0], (0, None))

    def test_a_shell_line_is_a_shell_line(self):
        self.assertEqual(tied_output("""printf '%s|' "two words" 'a "b"' $((2 + 3)) | tr a-z A-Z; echo bad >&2""", 10), (0, b'TWO WORDS|A "B"|5|'))

    @settings(derandomize=True, deadline=None, max_examples=80)
    @given(args=st.lists(st.one_of(st.text(st.characters(exclude_characters="\0", exclude_categories=("Cs",)), max_size=12),
                                   st.sampled_from(["", " ", "two words", "it's", '"', "'; echo no; '", "$HOME", "`id`", "a\nb", "\\", "*", "-n", "caf\u00e9", "&", "|", "$(id)", "#"])), min_size=1, max_size=5))
    @example(args=["a b", "'c'", '"d"', "$HOME", ""])
    def test_a_list_reaches_the_program_as_it_is(self, args):
        want = b"".join(a.encode() + b"\0" for a in args)
        self.assertEqual(tied_output(["/usr/bin/printf", "%s\\0", *args], 10), (0, want))
        self.assertEqual(tied_output("/usr/bin/printf '%s\\0' " + " ".join(map(shlex.quote, args)), 10), (0, want))

    @settings(derandomize=True, deadline=None, max_examples=60)
    @given(data=st.binary(max_size=300), times=st.sampled_from([1, 1, 700, 9000]))
    @example(data=b"", times=1)
    @example(data=b"\x00\xff\r\n", times=700_000)
    def test_input_data_reaches_the_command(self, data, times):
        data *= times
        self.assertEqual(tied_output("cat", 20, data), (0, data))
        self.assertEqual(tied_output(["wc", "-c"], 20, data)[1].split(), [str(len(data)).encode()])

    def test_a_command_that_does_not_read_its_input(self):
        self.assertEqual(tied_output("echo hi", 10, b"x" * 3_000_000), (0, b"hi\n"))
        self.assertEqual(tied_output("head -c 2", 10, b"x" * 3_000_000), (0, b"xx"))
        self.assertEqual(tied_output("cat", 10), (0, b""), "without data the input is empty")

    def test_many_calls_leave_nothing_open(self):
        tied_output("true", 10)
        before = open_files()
        for n in range(40):
            tied_output("true" if n % 2 else "cat; exit 2", 10, b"abc")
        start = time.monotonic()
        tied_output("sleep 9", 0.2)
        self.assertLess(time.monotonic() - start, 4)
        self.assertLessEqual(open_files(), before)
        mine = subprocess.run(["ps", "-axo", "ppid=,command="], capture_output=True, text=True, check=True).stdout.splitlines()
        self.assertEqual([x for x in mine if x.split()[0] == str(os.getpid()) and "ps -axo" not in x], [])


if __name__ == "__main__":
    unittest.main()

"""Tests for hub_sweep schedule module (the launchd job)."""
import datetime as dt
import os
import plistlib
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

from hub_sweep import doctor
from hub_sweep.config import CHECK_INTERVAL_SECONDS, LAUNCHD_LABEL
from hub_sweep.git import LOCATION_VARS
from hub_sweep.schedule import (
    BASE_DIRS,
    bootstrap_script,
    build_job,
    cmd_install,
    cmd_uninstall,
    job_path,
    python_is_new_enough,
    render_job,
)

STATE = Path("/tmp/state")
PYTHON = "/opt/homebrew/bin/python3.13"
AGENT = "/Users/u/bin/cc-cloud"
DAY = "2031-05-06"  # the day the fake clock says it is


class TestJobPath(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        for name in ("a", "b", "homebrew", "usr-bin"):
            (self.tmp / name).mkdir()

    def test_keeps_the_order_and_drops_duplicates_and_missing_directories(self):
        search = f"{self.tmp}/a:{self.tmp}/missing:{self.tmp}/b:{self.tmp}/a"
        self.assertEqual(job_path(search, base=[]), f"{self.tmp}/a:{self.tmp}/b")

    def test_directories_the_job_needs_are_added_at_the_end(self):
        base = [self.tmp / "homebrew", self.tmp / "usr-bin", self.tmp / "missing"]
        path = job_path(f"{self.tmp}/a", agent="/Users/u/bin/cc-cloud", base=base)
        self.assertEqual(path, f"{self.tmp}/a:{self.tmp}/homebrew:{self.tmp}/usr-bin:/Users/u/bin")

    def test_an_agent_directory_already_on_the_path_is_not_repeated(self):
        path = job_path("/Users/u/bin", agent="/Users/u/bin/cc-cloud", base=[])
        self.assertEqual(path, "/Users/u/bin")

    def test_the_default_base_is_every_system_directory_that_exists(self):
        path = job_path("", base=None)
        self.assertEqual(path, ":".join(d for d in BASE_DIRS if Path(d).is_dir()))
        # never empty: without /bin and /usr/bin the job could not even run git
        for needed in ("/bin", "/usr/bin"):
            self.assertIn(needed, path.split(":"))


# The script launchd runs is written for /bin/zsh. Where there is none (the Linux
# runner that updates this repository's README runs these tests first), there is
# nothing to run it with.
needs_zsh = unittest.skipUnless(os.path.exists("/bin/zsh"), "/bin/zsh is not on this system")


class TestBootstrapScript(unittest.TestCase):
    def test_clones_a_fresh_checkout_and_starts_run_py(self):
        script = bootstrap_script(state=STATE, python=PYTHON)
        for expected in (
            "set -eu",
            "mkdir -p '/tmp/state/logs'",
            "repo='/tmp/state/repo'",
            "git clone --quiet 'https://github.com/y-maeda1116/hub-me.git' \"$fresh\"",
            f"exec '{PYTHON}' \"$repo/scripts/hub_sweep/run.py\" run",
        ):
            self.assertIn(expected, script)
        # yesterday's checkout is replaced, never updated in place
        self.assertIn('rm -rf "$repo"', script)
        for stale in ("fetch ", "reset ", "checkout ", "clean "):
            self.assertNotIn(stale, script)

    def test_waits_quietly_until_run_py_is_on_main(self):
        script = bootstrap_script(state=STATE, python=PYTHON)
        guard = script.index("if [ ! -f ")
        self.assertLess(guard, script.index("exec "))
        self.assertIn("exit 0", script[guard:])

    @needs_zsh
    def test_paths_with_quotes_stay_one_argument(self):
        script = bootstrap_script(state=Path("/tmp/it's \"state\""), python="/opt/py thon")
        checked = subprocess.run(["/bin/zsh", "-n"], input=script, capture_output=True, text=True)
        self.assertEqual(checked.returncode, 0, checked.stderr)
        self.assertIn("mkdir -p '/tmp/it'\"'\"'s \"state\"/logs'", script)
        self.assertIn("exec '/opt/py thon' ", script)


@needs_zsh
class TestBootstrapRun(unittest.TestCase):
    """The launchd script run for real, with a local repository standing in for hub-me."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.hub = self.tmp / "hub"
        self.hub.mkdir()
        self.git(self.hub, "init", "-q", "-b", "main")
        (self.hub / "README.md").write_text("hub-me\n")
        (self.hub / "scripts" / "hub_sweep").mkdir(parents=True)
        (self.hub / "scripts" / "hub_sweep" / "run.py").write_text("# on main\n")
        self.git(self.hub, "add", "-A")
        self.git(self.hub, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "chore: init")
        self.state = self.tmp / "state"
        self.marker = self.tmp / "hook-ran"

    def git(self, cwd, *args):
        # No GIT_DIR and the like from the caller's environment: the launchd
        # script would then clone and commit in the caller's repository.
        env = {**{key: value for key, value in os.environ.items() if key not in LOCATION_VARS},
               "GIT_CONFIG_GLOBAL": os.devnull}
        return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True, env=env)

    def fake_date(self, day=DAY, clock="0907"):
        """A date first on the PATH that says it is `day`, `clock` (HHMM)."""
        script = self.tmp / "date-bin" / "date"
        script.parent.mkdir(exist_ok=True)
        script.write_text(
            "#!/bin/sh\n"
            'case "$1" in\n'
            f"  +%Y-%m-%d) echo {day} ;;\n"
            f"  +%H%M) echo {clock} ;;\n"
            f"  '+%Y-%m-%d %H:%M:%S') echo '{day} {clock[:2]}:{clock[2:]}:00' ;;\n"
            '  *) exec /bin/date "$@" ;;\n'
            "esac\n",
            encoding="utf-8",
        )
        script.chmod(0o755)
        return str(script.parent)

    def run_script(self, url=None, env=None, **options):
        values = dict(url=self.hub.as_uri() if url is None else url, pause=0)
        script = bootstrap_script(state=self.state, python="/bin/echo", **{**values, **options})
        # The script decides by the clock whether today's sweep is due: a fake
        # date stands first on the PATH, before anything else the test puts there.
        clock = self.fake_date()
        env = dict(env) if env else {}
        env["PATH"] = os.pathsep.join([clock, env.get("PATH", os.environ["PATH"])])
        return subprocess.run(["/bin/zsh", "-c", script], capture_output=True, text=True, timeout=120,
                              env={**os.environ, **env})

    def fake_gh(self, issue_number=None):
        """A gh first on the PATH: it records its calls and knows one open issue, or none."""
        calls = self.tmp / "gh-calls"
        script = self.tmp / "bin" / "gh"
        script.parent.mkdir(exist_ok=True)
        script.write_text(
            "#!/bin/sh\n"
            + f'printf "%s\\n" "$*" >> {shlex.quote(str(calls))}\n'
            # gh prints what the --jq filter selects: the number of that one issue
            + (f'case "$1 $2" in "issue list") echo {issue_number} ;; esac\n' if issue_number else "")
            + "exit 0\n",
            encoding="utf-8",
        )
        script.chmod(0o755)
        return {"PATH": f"{script.parent}{os.pathsep}{os.environ['PATH']}"}, calls

    def stamp(self, text=DAY):
        self.state.mkdir(parents=True, exist_ok=True)
        (self.state / "state").mkdir(exist_ok=True)
        (self.state / "state" / "last-run").write_text(f"{text}\n", encoding="utf-8")

    def nowhere(self):
        return self.tmp / "nowhere" / "hub-me.git"

    def test_clones_a_fresh_checkout_and_starts_run_py(self):
        done = self.run_script()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stdout, f"{self.state}/repo/scripts/hub_sweep/run.py run\n")
        self.assertEqual((self.state / "repo" / "README.md").read_text(), "hub-me\n")
        self.assertFalse((self.state / "repo.new").exists())

    def test_yesterdays_checkout_is_never_reused(self):
        # The sweep's agent runs as this user and could have left a hook or a
        # setting in the checkout launchd runs from. It is thrown away whole.
        old = self.state / "repo"
        hooks = old / ".git" / "hooks"
        hooks.mkdir(parents=True)
        (old / "leftover.txt").write_text("from yesterday\n")
        (old / ".git" / "config").write_text("[core]\n\tfsmonitor = touch %s\n" % self.marker)
        hook = hooks / "post-checkout"
        hook.write_text(f"#!/bin/sh\ntouch '{self.marker}'\n")
        hook.chmod(0o755)
        done = self.run_script()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertFalse((old / "leftover.txt").exists())
        self.assertFalse(hook.exists())
        self.assertNotIn("fsmonitor", (old / ".git" / "config").read_text())
        self.assertFalse(self.marker.exists())

    def test_clone_is_retried_and_the_day_is_reported_lost(self):
        # never the real gh from a test
        env, _ = self.fake_gh()
        done = self.run_script(url=self.nowhere(), attempts=3, env=env)
        self.assertEqual(done.returncode, 1)
        self.assertIn("attempt 3 of 3", done.stderr)
        self.assertIn("did not run", done.stderr)
        self.assertFalse((self.state / "repo").exists())
        self.assertFalse((self.state / "repo.new").exists())

    def test_a_day_without_a_clone_is_reported_on_the_report_issue(self):
        # The sweep promises a report for a failed day too. With no checkout
        # there is no code to write it, so the launchd script does, through gh.
        env, calls_file = self.fake_gh(issue_number=9)
        done = self.run_script(url=self.nowhere(), attempts=2, env=env)
        self.assertEqual(done.returncode, 1)
        calls = calls_file.read_text(encoding="utf-8")
        self.assertEqual(calls.count("issue comment"), 1)
        comment = calls.split("issue comment", 1)[1]  # multi-line: one recorded call
        self.assertTrue(comment.startswith(f" 9 -R y-maeda1116/hub-me --body <!-- hub-sweep:run {DAY} -->"), comment)
        self.assertIn("巡回が失敗しました", comment)
        self.assertIn("clone", comment)
        self.assertIn(str(self.state / "logs" / "launchd.log"), comment)

    def test_nothing_is_posted_while_there_is_no_report_issue(self):
        env, calls_file = self.fake_gh()
        done = self.run_script(url=self.nowhere(), attempts=2, env=env)
        self.assertEqual(done.returncode, 1)
        self.assertNotIn("issue comment", calls_file.read_text(encoding="utf-8"))

    def test_a_day_that_ran_posts_nothing_itself(self):
        env, calls_file = self.fake_gh(issue_number=9)
        self.run_script(env=env)
        self.assertFalse(calls_file.exists())

    def test_no_run_py_on_main_yet_is_nothing_to_do(self):
        (self.hub / "scripts" / "hub_sweep" / "run.py").unlink()
        self.git(self.hub, "add", "-A")
        self.git(self.hub, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "chore: gone")
        done = self.run_script()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("nothing to do", done.stdout)
        self.assertNotIn("run.py run", done.stdout)  # /bin/echo never got to start it
        # The minute after does not clone again for the same answer.
        before = (self.state / "repo" / ".git").stat().st_mtime_ns
        again = self.run_script()
        self.assertEqual((again.returncode, again.stdout), (0, ""))
        self.assertEqual((self.state / "repo" / ".git").stat().st_mtime_ns, before)


@needs_zsh
class TestBootstrapStartsOnlyWhenDue(unittest.TestCase):
    """The job is started every minute; the script itself says whether today's sweep is due.

    Seen for real on a Mac reached only by ssh: launchd never fired a
    StartCalendarInterval in the per-user domain (two mornings in a row), while a
    StartInterval fired on time. So the job is started every minute and this
    check decides, with nothing cloned before it says yes.
    """

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.state = self.tmp / "state"
        self.calls = self.tmp / "calls"
        self.gh = self.tmp / "gh-calls"

    def run_script(self, *, day=DAY, clock="0907", **options):
        # The clone never succeeds here; one try, with no pause before a second.
        options = {"attempts": 1, "pause": 0, **options}
        script = bootstrap_script(state=self.state, python="/bin/echo", url="https://example.invalid/hub.git", **options)
        bin = Path(tempfile.mkdtemp(dir=self.tmp))
        (bin / "date").write_text(
            "#!/bin/sh\n"
            'case "$1" in\n'
            f"  +%Y-%m-%d) echo {day} ;;\n"
            f"  +%H%M) echo {clock} ;;\n"
            '  *) exec /bin/date "$@" ;;\n'
            "esac\n",
            encoding="utf-8",
        )
        (bin / "git").write_text(
            f"#!/bin/sh\nprintf '%s\\n' \"$*\" >> {shlex.quote(str(self.calls))}\nexit 1\n", encoding="utf-8"
        )
        # Never the real gh from a test: a lost day is reported through it.
        (bin / "gh").write_text(f"#!/bin/sh\nprintf '%s\\n' \"$*\" >> {shlex.quote(str(self.gh))}\nexit 0\n", encoding="utf-8")
        for name in ("date", "git", "gh"):
            (bin / name).chmod(0o755)
        return subprocess.run(["/bin/zsh", "-c", script], capture_output=True, text=True, timeout=60,
                              env={**os.environ, "PATH": f"{bin}{os.pathsep}{os.environ['PATH']}"})

    def swept(self, day=DAY):
        (self.state / "state").mkdir(parents=True)
        (self.state / "state" / "last-run").write_text(f"{day}\n", encoding="utf-8")

    def test_before_nine_nothing_is_cloned_and_nothing_is_said(self):
        for clock in ("0000", "0859"):
            with self.subTest(clock=clock):
                done = self.run_script(clock=clock)
                self.assertEqual((done.returncode, done.stdout, done.stderr), (0, "", ""))
                self.assertFalse(self.calls.exists())
                self.assertFalse(self.state.exists())

    def test_from_nine_on_an_unswept_day_is_cloned(self):
        done = self.run_script(clock="0900")
        self.assertEqual(done.returncode, 1, done.stderr)
        self.assertTrue(self.calls.exists())

    def test_a_swept_day_is_not_swept_again(self):
        self.swept()
        done = self.run_script(clock="1200")
        self.assertEqual((done.returncode, done.stdout), (0, ""))
        self.assertFalse(self.calls.exists())

    def test_yesterdays_stamp_does_not_count(self):
        self.swept(day="2031-05-05")
        done = self.run_script()
        self.assertTrue(self.calls.exists())

    def test_the_hour_and_minute_come_from_the_settings(self):
        done = self.run_script(clock="0930", hour=10, minute=0)
        self.assertEqual((done.returncode, done.stdout), (0, ""))
        self.assertFalse(self.calls.exists())
        self.assertTrue(self.run_script(clock="1000", hour=10, minute=0).returncode == 1)

    def test_a_day_whose_clone_failed_is_not_tried_again(self):
        # Every start after the failed ones would post a second "lost day" report.
        first = self.run_script(attempts=1, pause=0)
        self.assertEqual(first.returncode, 1, first.stderr)
        self.assertTrue(self.calls.exists())
        self.assertTrue(self.gh.exists())  # the lost day was looked up to be reported
        self.calls.unlink()
        self.gh.unlink()
        again = self.run_script(attempts=1, pause=0)
        self.assertEqual((again.returncode, again.stderr), (0, ""), "tried again the same day")
        self.assertFalse(self.calls.exists())
        self.assertFalse(self.gh.exists(), "asked about the report a second time")
        # The next day is a new day.
        tomorrow = self.run_script(day="2031-05-07", attempts=1, pause=0)
        self.assertEqual(tomorrow.returncode, 1, tomorrow.stderr)
        self.assertTrue(self.calls.exists())
        self.assertTrue(self.gh.exists())


class TestBuildJob(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        self.agent = str(self.bin / "cc-cloud")
        self.search = str(self.bin)

    def build(self, **overrides):
        values = dict(python=PYTHON, agent=self.agent, search_path=self.search, state=STATE)
        return build_job(**{**values, **overrides})

    def test_is_started_every_minute_and_once_when_loaded(self):
        # Not at a set minute: launchd never fired a StartCalendarInterval in the
        # per-user domain this job lives in (seen for real, two mornings in a
        # row), while a StartInterval fired on time. The script decides by the
        # clock and the day's stamp whether today's sweep is due.
        job = self.build()
        self.assertEqual(job["Label"], LAUNCHD_LABEL)
        self.assertEqual(job["StartInterval"], CHECK_INTERVAL_SECONDS)
        self.assertNotIn("StartCalendarInterval", job)
        self.assertIs(job["RunAtLoad"], True)
        self.assertEqual(job["ProgramArguments"][:2], ["/bin/zsh", "-c"])
        self.assertEqual(job["ProgramArguments"][2], bootstrap_script(state=STATE, python=PYTHON))
        self.assertIn(PYTHON, job["ProgramArguments"][2])

    def test_environment_launchd_does_not_give(self):
        job = self.build()
        env = job["EnvironmentVariables"]
        base = [d for d in BASE_DIRS if Path(d).is_dir() and d != str(self.bin)]
        self.assertEqual(env["PATH"], ":".join([str(self.bin), *base]))
        self.assertEqual(env["LANG"], "en_US.UTF-8")
        self.assertEqual(env["PYTHONUTF8"], "1")

    def test_output_and_errors_go_to_the_log_directory(self):
        job = self.build()
        self.assertEqual((job["StandardOutPath"], job["StandardErrorPath"]),
                         ("/tmp/state/logs/launchd.log", "/tmp/state/logs/launchd.log"))
        self.assertEqual(job["WorkingDirectory"], "/tmp/state")

    def test_rendered_job_is_a_plist_that_reads_back(self):
        job = self.build()
        text = render_job(job)
        self.assertTrue(text.startswith("<?xml"))
        self.assertEqual(plistlib.loads(text.encode("utf-8")), job)
        if shutil.which("plutil"):
            checked = subprocess.run(["plutil", "-lint", "-"], input=text, capture_output=True, text=True)
            self.assertEqual(checked.returncode, 0, checked.stderr + checked.stdout)


class TestPythonIsNewEnough(unittest.TestCase):
    def test_313_and_later_pass(self):
        self.assertTrue(python_is_new_enough((3, 13, 0)))
        self.assertTrue(python_is_new_enough((3, 15, 2)))

    def test_older_fails(self):
        self.assertFalse(python_is_new_enough((3, 12, 9)))


class CommandCase(unittest.TestCase):
    """install / uninstall with launchctl replaced, in a temporary home and state area."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.area = self.tmp / "state"
        self.job_file = self.tmp / "home" / "Library" / "LaunchAgents" / f"{LAUNCHD_LABEL}.plist"
        for handle in (
            patch.dict(os.environ, {"HOME": str(self.tmp / "home"), "HUB_SWEEP_HOME": str(self.area)}),
            patch("hub_sweep.schedule.shutil.which", return_value=AGENT),
            patch("hub_sweep.schedule.sys.version_info", (3, 13, 1, "final", 0)),
        ):
            handle.start()
            self.addCleanup(handle.stop)
        self.launched = []
        self.loaded = set()  # the domains launchctl has the job in, by name ("user", "gui")
        handle = patch("hub_sweep.schedule.subprocess.run", side_effect=self.launchctl)
        handle.start()
        self.addCleanup(handle.stop)
        import io
        import contextlib

        def run(command, **options):
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = command(**options)
            return code, out.getvalue(), err.getvalue()
        self.run = run

    def launchctl(self, argv, **options):
        """launchctl as far as it knows by what it was told: bootstrap puts the job in a domain,
        print says whether it is there, bootout takes it out."""
        self.launched.append(argv)
        done = subprocess.CompletedProcess(argv, 0, "", "")
        where = argv[2].split("/")[0] if len(argv) > 2 else ""
        if argv[1] == "bootstrap":
            self.loaded.add(where)
        elif argv[1] == "print":
            done.returncode = 0 if where in self.loaded else 113
        elif argv[1] == "bootout":
            if where in self.loaded:
                self.loaded.discard(where)
            else:
                done.returncode = 3
        return done

    @property
    def stamp(self):
        return self.area / "state" / "last-run"


class TestInstall(CommandCase):
    def test_print_shows_the_job_and_touches_nothing(self):
        code, out, err = self.run(cmd_install, print_only=True)
        self.assertEqual((code, err), (0, ""))
        self.assertIn("<key>Label</key>", out)
        self.assertIn(f"<string>{LAUNCHD_LABEL}</string>", out)
        self.assertEqual(self.launched, [])
        self.assertFalse(self.job_file.exists())
        self.assertFalse(self.area.exists())

    def test_writes_the_job_and_loads_it(self):
        code, out, err = self.run(cmd_install)
        self.assertEqual((code, err), (0, ""))
        job = plistlib.loads(self.job_file.read_bytes())
        self.assertEqual(job["Label"], LAUNCHD_LABEL)
        # A job file in ~/Library/LaunchAgents is for the screen session unless it
        # says otherwise; without this launchd refuses the user's domain (seen for
        # real: error 134, "Service cannot load in requested session", which
        # launchctl shows as "5: Input/output error").
        self.assertEqual(job["LimitLoadToSessionType"], "Background")
        self.assertTrue(job["ProgramArguments"][-1].startswith("set -eu\nunset GIT_DIR GIT_WORK_TREE"))
        calls = [call[1:3] for call in self.launched]
        # A registration left in the screen session's domain by an earlier
        # version is taken out first: one label must not run from two domains.
        self.assertEqual(calls[0], ["bootout", f"user/{os.getuid()}/{LAUNCHD_LABEL}"])
        self.assertEqual(calls[1], ["bootout", f"gui/{os.getuid()}/{LAUNCHD_LABEL}"])
        self.assertEqual(calls[2], ["bootstrap", f"user/{os.getuid()}"])
        self.assertEqual(self.launched[2][3], str(self.job_file))
        self.assertEqual(calls[-1], ["print", f"user/{os.getuid()}/{LAUNCHD_LABEL}"])
        self.assertIn("09:00", out)

    def test_first_load_does_not_start_a_sweep_right_away(self):
        # Loading runs the job at once. On a first load, in the middle of the
        # day, a full sweep would be a surprise: today counts as done.
        code, out, err = self.run(cmd_install)
        self.assertEqual((code, err), (0, ""))
        stamp = self.stamp.read_text(encoding="utf-8").strip()
        self.assertEqual(stamp, dt.datetime.now().astimezone().date().isoformat())
        self.assertIn("明日", out)
        self.assertTrue((self.area / "logs").is_dir())

    def test_an_earlier_sweep_of_today_is_not_run_again(self):
        self.stamp.parent.mkdir(parents=True)
        self.stamp.write_text("2000-01-01\n")
        self.run(cmd_install)
        self.assertEqual(self.stamp.read_text(), "2000-01-01\n")

    def test_without_an_agent_nothing_is_registered(self):
        with patch("hub_sweep.schedule.shutil.which", return_value=None):
            code, out, err = self.run(cmd_install)
        self.assertEqual(code, 1)
        self.assertIn("cc-cloud", err)
        self.assertEqual(self.launched, [])
        self.assertFalse(self.job_file.exists())

    def test_old_python_registers_nothing(self):
        with patch("hub_sweep.schedule.sys.version_info", (3, 12, 9, "final", 0)):
            code, out, err = self.run(cmd_install)
        self.assertEqual(code, 1)
        self.assertIn("3.13", err)
        self.assertEqual(self.launched, [])

    def test_a_load_that_fails_says_why_and_from_where_to_try_again(self):
        # Seen for real: from a session that has no access to the domain launchctl
        # answers "125: Domain does not support specified action". The installer
        # said "see the log", and nothing is logged.
        def refusing(argv, **options):
            done = self.launchctl(argv, **options)
            if argv[1:3] == ["bootstrap", f"user/{os.getuid()}"]:
                done.returncode = 125
                done.stderr = "Bootstrap failed: 125: Domain does not support specified action\n"
            return done

        with patch("hub_sweep.schedule.subprocess.run", side_effect=refusing):
            code, out, err = self.run(cmd_install)
        self.assertEqual(code, 1)
        self.assertIn("125: Domain does not support specified action", err)
        # The job is registered in the per-user domain, which an ssh shell can
        # reach: the Mac this runs on has no screen and is only reached by ssh.
        self.assertIn(f"launchctl bootstrap user/{os.getuid()}", err)
        self.assertIn("ssh", err)
        self.assertNotIn("Terminal", err)
        # The job file is in place, but nothing loads it by itself.
        self.assertTrue(self.job_file.exists())
        self.assertNotIn("次の login", err)

    def test_any_other_failed_load_says_what_launchctl_said(self):
        def refusing(argv, **options):
            done = self.launchctl(argv, **options)
            if argv[1:3] == ["bootstrap", f"user/{os.getuid()}"]:
                done.returncode, done.stderr = 5, "Bootstrap failed: 5: Input/output error\n"
            return done

        with patch("hub_sweep.schedule.subprocess.run", side_effect=refusing):
            code, _, err = self.run(cmd_install)
        self.assertEqual(code, 1)
        self.assertIn("5: Input/output error", err)
        # launchctl says no more than that; the reason is in what launchd logged.
        self.assertIn("/usr/bin/log show", err)
        self.assertNotIn("Terminal", err)


class TestUninstall(CommandCase):
    def test_unloads_and_removes_the_job(self):
        self.job_file.parent.mkdir(parents=True)
        self.job_file.write_text("plist")
        code, out, err = self.run(cmd_uninstall)
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(self.launched[0], ["launchctl", "bootout", f"user/{os.getuid()}/{LAUNCHD_LABEL}"])
        self.assertFalse(self.job_file.exists())

    def test_uninstalling_twice_is_fine(self):
        code, out, err = self.run(cmd_uninstall)
        self.assertEqual((code, err), (0, ""))

    def test_a_registration_left_in_the_screen_sessions_domain_is_taken_out_too(self):
        # An earlier version registered the job in gui/<uid>. That domain is not
        # the one this version uses, and launchctl does not remove a job from it
        # when the job is removed from another one.
        self.job_file.parent.mkdir(parents=True)
        self.job_file.write_text("plist")
        self.loaded.add("gui")
        code, out, err = self.run(cmd_uninstall)
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(self.loaded, set())
        self.assertFalse(self.job_file.exists())

    def test_uninstall_keeps_the_job_file_while_the_job_stays_in_the_screen_sessions_domain(self):
        self.job_file.parent.mkdir(parents=True)
        self.job_file.write_text("plist", encoding="utf-8")

        def failing(argv, **options):
            done = self.launchctl(argv, **options)
            if argv[1] == "bootout" and argv[2].startswith("gui/"):
                self.loaded.add("gui")  # it refused: the job is where it was
                done.returncode, done.stderr = 5, "Boot-out failed: 5: Input/output error\n"
            return done

        self.loaded.add("gui")
        with patch("hub_sweep.schedule.subprocess.run", side_effect=failing):
            code, out, err = self.run(cmd_uninstall)
        self.assertEqual(code, 1)
        self.assertIn("gui", err)
        self.assertTrue(self.job_file.exists())

    def test_uninstall_from_a_shell_that_cannot_see_the_screen_sessions_domain(self):
        # Over ssh there is no reaching gui/<uid> at all: that is not a job left behind.
        self.job_file.parent.mkdir(parents=True)
        self.job_file.write_text("plist", encoding="utf-8")

        def refusing(argv, **options):
            done = self.launchctl(argv, **options)
            if argv[1] in ("bootout", "print") and argv[2].startswith("gui/"):
                done.returncode = 125
                done.stderr = f"{argv[1].capitalize()} failed: 125: Domain does not support specified action\n"
            return done

        with patch("hub_sweep.schedule.subprocess.run", side_effect=refusing):
            code, out, err = self.run(cmd_uninstall)
        self.assertEqual((code, err), (0, ""))
        self.assertFalse(self.job_file.exists())

    def test_uninstall_keeps_the_job_file_while_the_job_may_still_be_loaded(self):
        # bootout failed and the job is still there: the file must stay, so the
        # operator can see what is registered and try again.
        self.job_file.parent.mkdir(parents=True)
        self.job_file.write_text("plist", encoding="utf-8")

        def failing(argv, **options):
            done = self.launchctl(argv, **options)
            if argv[1] == "bootout":
                self.loaded.add(argv[2].split("/")[0])  # it refused: the job is where it was
                done.returncode, done.stderr = 5, "Boot-out failed: 5: Input/output error\n"
            return done

        self.launched.clear()
        with patch("hub_sweep.schedule.subprocess.run", side_effect=failing):
            self.loaded.add("user")  # as far as launchctl knows, it is loaded
            code, out, err = self.run(cmd_uninstall)
        self.assertEqual(code, 1)
        self.assertIn("5: Input/output error", err)
        self.assertTrue(self.job_file.exists())

    def test_uninstall_from_a_session_that_cannot_see_the_domain_keeps_the_job_file(self):
        # launchctl could not say whether the job is loaded (this session cannot see the domain).
        self.job_file.parent.mkdir(parents=True)
        self.job_file.write_text("plist", encoding="utf-8")

        def refusing(argv, **options):
            done = self.launchctl(argv, **options)
            if argv[1] in ("bootout", "print"):
                done.returncode = 125
                done.stderr = f"{argv[1].capitalize()} failed: 125: Domain does not support specified action\n"
            return done

        with patch("hub_sweep.schedule.subprocess.run", side_effect=refusing):
            code, out, err = self.run(cmd_uninstall)
        self.assertEqual(code, 1)
        self.assertIn("125: Domain does not support specified action", err)
        self.assertIn("ssh", err)
        self.assertNotIn("Terminal", err)
        self.assertTrue(self.job_file.exists())

    def test_uninstall_of_a_job_that_was_never_loaded_removes_the_file(self):
        self.job_file.parent.mkdir(parents=True)
        self.job_file.write_text("plist", encoding="utf-8")
        code, out, err = self.run(cmd_uninstall)
        self.assertEqual((code, err), (0, ""))
        self.assertFalse(self.job_file.exists())


class TestDoctorSeesTheJob(unittest.TestCase):
    def test_it_looks_in_the_domain_the_job_is_registered_in(self):
        done = subprocess.CompletedProcess([], 0, "", "")
        with patch("hub_sweep.doctor.subprocess.run", return_value=done) as run:
            self.assertEqual(doctor._launchd(), (True, "登録済み"))
        self.assertEqual(run.call_args.args[0], ["launchctl", "print", f"user/{os.getuid()}/{LAUNCHD_LABEL}"])

    def test_a_launchctl_that_cannot_run_is_a_finding_and_not_a_crash(self):
        # doctor is what is run when something is wrong; it must not be the thing that breaks.
        for trouble in (OSError("No such file or directory: 'launchctl'"), subprocess.TimeoutExpired(["launchctl"], 30)):
            with self.subTest(trouble=type(trouble).__name__), patch("hub_sweep.doctor.subprocess.run", side_effect=trouble):
                self.assertEqual(doctor._launchd(), (False, f"実行できません ({type(trouble).__name__})"))


class TestShellEntry(unittest.TestCase):
    """install.sh is the documented command; it must reach schedule.py by itself."""

    def setUp(self):
        self.script = Path(__file__).resolve().parents[1] / "scripts" / "hub_sweep" / "launchd" / "install.sh"
        # The installer refuses to register without the agent on the PATH. A stand-in
        # stands first on it, so that the test does not depend on this machine having one.
        agents = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, agents, ignore_errors=True)
        (agents / "cc-cloud").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        (agents / "cc-cloud").chmod(0o755)
        self.agents = agents

    def entry(self, *arguments):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        env = {
            **os.environ, "HOME": str(tmp / "home"), "HUB_SWEEP_HOME": str(tmp / "state"),
            "PATH": f"{self.agents}{os.pathsep}{os.environ['PATH']}",
        }
        done = subprocess.run(["/bin/bash", str(self.script), *arguments], capture_output=True, text=True,
                              env=env, timeout=60, cwd=tmp)
        return done, tmp

    def test_is_a_syntax_clean_bash_script(self):
        self.assertTrue(os.access(self.script, os.X_OK))
        checked = subprocess.run(["/bin/bash", "-n", str(self.script)], capture_output=True, text=True)
        self.assertEqual(checked.returncode, 0, checked.stderr)

    def test_print_reaches_the_installer_from_any_directory(self):
        done, tmp = self.entry("--print")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("<key>Label</key>", done.stdout)
        self.assertIn(f"<string>{LAUNCHD_LABEL}</string>", done.stdout)
        self.assertEqual(sorted(p.name for p in tmp.iterdir()), [])  # nothing written, not even the state area

    def test_unknown_option_is_a_usage_error(self):
        done, tmp = self.entry("--nope")
        self.assertEqual(done.returncode, 2)
        self.assertIn("usage", done.stderr)


if __name__ == "__main__":
    unittest.main()

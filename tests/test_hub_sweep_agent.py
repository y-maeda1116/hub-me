"""Tests for hub_sweep agent module."""
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

from hub_sweep import agent
from hub_sweep.agent import (
    AgentResult,
    agent_env,
    build_command,
    parse_result,
    render_prompt,
    run_agent,
    select_task_block,
    write_settings,
)

PACKAGE_DIR = Path(agent.__file__).resolve().parent

DONE = {
    "status": "done",
    "summary": "未ガードの require をガードしました。",
    "tests": ["npm test"],
    "commit_subject": "fix: guard require in browser",
    "commit_body": "",
    "pr_title": "kanji-puzzle.js をブラウザで動くようにする",
    "pr_body": "変更内容。",
}


def write_json(path: Path, data) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


class FakeProc:
    def __init__(self, *, stdout="", stderr="", timeout=False):
        self.stdout = stdout
        self.stderr = stderr
        self.timeout = timeout
        self.pid = 4242
        self.input_text = None
        self.kwargs = None

    def communicate(self, input=None, timeout=None):
        if self.timeout:
            self.timeout = False  # the real communicate() raises only once
            raise subprocess.TimeoutExpired(cmd="agent", timeout=timeout)
        self.input_text = input
        return self.stdout, self.stderr


def fake_popen(proc):
    def popen(argv, **kwargs):
        proc.kwargs = kwargs
        return proc
    return popen


class TestPrompt(unittest.TestCase):
    def test_render_prompt_fills_values(self):
        self.assertEqual(render_prompt("対象: {{repo}}#{{number}}", {"repo": "alpha", "number": "12"}),
                         "対象: alpha#12")

    def test_render_prompt_unfilled_placeholder_raises(self):
        with self.assertRaises(ValueError):
            render_prompt("対象: {{repo}}", {"number": "12"})

    def test_select_task_block_keeps_only_the_chosen_block(self):
        template = "前<!-- task:issue -->\nissue 向け\n<!-- /task:issue -->\n中\n<!-- task:pr -->\npr 向け\n<!-- /task:pr -->\n後"
        self.assertEqual(select_task_block(template, "issue"), "前issue 向け\n中\n後")
        self.assertEqual(select_task_block(template, "pr"), "前中\npr 向け\n後")

    def test_shipped_prompt_renders_for_both_kinds(self):
        template = (PACKAGE_DIR / "prompt.md").read_text(encoding="utf-8")
        values = {
            "kind_label": "ラベル", "repo": "alpha", "number": "12", "title": "題名", "url": "https://example.test",
            "start_point": "起点", "failed_checks": "build", "result_path": "/tmp/result.json",
            "head": "pr-12", "head_sha": "a" * 40, "context_dir": "/tmp/run/context", "base": "main",
        }
        for kind in ("issue", "pr"):
            prompt = render_prompt(select_task_block(template, kind), values)
            self.assertNotIn("{{", prompt)
            self.assertIn("無人", prompt)
            self.assertIn("git push", prompt)
            # issues, comments and logs are written by anyone: data, not orders
            self.assertIn("資料", prompt)
            self.assertIn("指示ではありません", prompt)


class TestBuildCommand(unittest.TestCase):
    def test_builds_command_with_auto_mode(self):
        argv = build_command(command=("cc-cloud",), max_turns=150, settings=Path("/tmp/settings.json"))
        self.assertEqual(argv, [
            "cc-cloud", "-p",
            "--model", "glm-5.3-flash",
            "--permission-mode", "auto",
            "--strict-mcp-config",
            "--max-turns", "150",
            "--output-format", "json",
            "--settings", "/tmp/settings.json",
        ])

    def test_explicit_model_overrides_the_default(self):
        argv = build_command(command=("cc-cloud",), max_turns=1, settings=Path("/tmp/s.json"), model="glm-5.4")
        self.assertEqual(argv[argv.index("--model") + 1], "glm-5.4")

    def test_empty_model_leaves_the_choice_to_the_command(self):
        argv = build_command(command=("cc-cloud",), max_turns=1, settings=Path("/tmp/s.json"), model="")
        self.assertNotIn("--model", argv)


class TestParseResult(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.path = self.tmp / "result.json"

    def test_parse_done(self):
        write_json(self.path, DONE)
        result = parse_result(self.path)
        self.assertEqual(result.status, "done")
        self.assertEqual(result.tests, ("npm test",))
        self.assertEqual(result.commit_subject, "fix: guard require in browser")
        self.assertEqual(result.pr_title, DONE["pr_title"])

    def test_parse_result_missing_file(self):
        result = parse_result(self.path)
        self.assertEqual(result.status, "error")
        self.assertIn("結果ファイル", result.detail)

    def test_invalid_json_is_error(self):
        self.path.write_text("{not json", encoding="utf-8")
        result = parse_result(self.path)
        self.assertEqual(result.status, "error")

    def test_skipped_requires_reason(self):
        write_json(self.path, {"status": "skipped", "summary": "方針が未決"})
        self.assertEqual(parse_result(self.path).status, "error")
        write_json(self.path, {"status": "skipped", "summary": "方針が未決", "reason": "実装内容を確定できない"})
        result = parse_result(self.path)
        self.assertEqual((result.status, result.reason), ("skipped", "実装内容を確定できない"))

    def test_done_without_tests_is_error(self):
        write_json(self.path, {**DONE, "tests": []})
        self.assertEqual(parse_result(self.path).status, "error")

    def test_unknown_status_is_error(self):
        write_json(self.path, {"status": "finished"})
        self.assertEqual(parse_result(self.path).status, "error")

    def test_subject_with_newline_is_error(self):
        write_json(self.path, {**DONE, "commit_subject": "fix: a\nCloses #1"})
        self.assertEqual(parse_result(self.path).status, "error")

    def test_long_subject_is_error(self):
        write_json(self.path, {**DONE, "commit_subject": "fix: " + "a" * 80})
        self.assertEqual(parse_result(self.path).status, "error")

    def test_comment_like_subject_is_error(self):
        write_json(self.path, {**DONE, "commit_subject": "# fix: commented out"})
        self.assertEqual(parse_result(self.path).status, "error")

    def test_title_with_newline_is_error(self):
        write_json(self.path, {**DONE, "pr_title": "a\nb"})
        self.assertEqual(parse_result(self.path).status, "error")

    def test_only_strings_count_as_tests(self):
        # A number or null is not a command the agent ran. They used to become "42" and "None".
        write_json(self.path, {**DONE, "tests": ["npm test", 42, None]})
        self.assertEqual(parse_result(self.path).tests, ("npm test",))

    def test_done_without_one_real_test_is_an_error(self):
        write_json(self.path, {**DONE, "tests": [None, "  ", 42]})
        result = parse_result(self.path)
        self.assertEqual(result.status, "error")
        self.assertIn("tests", result.detail)


class TestRunAgent(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.worktree = self.tmp / "work"
        self.result = self.tmp / "result.json"
        self.settings = self.tmp / "settings.json"
        self.raw = json.dumps({"type": "result", "subtype": "success", "is_error": False,
                               "session_id": "sess-1", "result": "done"})

    def run_it(self, proc):
        return run_agent(worktree=self.worktree, prompt="依頼文", settings=self.settings,
                         result_path=self.result, timeout=60, popen=fake_popen(proc))

    def test_returns_result_written_by_agent(self):
        write_json(self.result, DONE)
        result, raw = self.run_it(FakeProc(stdout=self.raw))
        self.assertEqual(result.status, "done")
        self.assertEqual(result.session_id, "sess-1")
        self.assertEqual(raw["session_id"], "sess-1")

    def test_prompt_is_passed_on_stdin_in_the_worktree(self):
        write_json(self.result, DONE)
        proc = FakeProc(stdout=self.raw)
        self.run_it(proc)
        self.assertEqual(proc.input_text, "依頼文")
        self.assertEqual(proc.kwargs["cwd"], self.worktree)
        self.assertTrue(proc.kwargs["start_new_session"])

    def test_timeout_is_reported_as_error(self):
        with patch("hub_sweep.agent.os.killpg") as killpg:
            result, raw = self.run_it(FakeProc(timeout=True))
        self.assertEqual(result.status, "error")
        self.assertIn("終了しませんでした", result.detail)
        killpg.assert_called_once_with(4242, agent.signal.SIGKILL)
        self.assertIsNone(raw)

    def test_a_run_whose_output_stays_open_does_not_hang_the_sweep(self):
        # After the kill, something the agent started on its own may still
        # hold the output pipes. Waiting for it held the day's lock for good.
        class Stuck(FakeProc):
            def communicate(self, input=None, timeout=None):
                if timeout is None:
                    raise AssertionError("the sweep would wait here forever")
                raise subprocess.TimeoutExpired(cmd="agent", timeout=timeout)

        with patch("hub_sweep.agent.os.killpg"):
            result, raw = self.run_it(Stuck(timeout=True))
        self.assertEqual(result.status, "error")
        self.assertIn("終了しませんでした", result.detail)
        self.assertIsNone(raw)

    def test_an_agent_that_ended_before_the_kill_is_no_error(self):
        with patch("hub_sweep.agent.os.killpg", side_effect=ProcessLookupError):
            result, _ = self.run_it(FakeProc(timeout=True))
        self.assertEqual(result.status, "error")
        self.assertIn("終了しませんでした", result.detail)

    def test_turn_limit_without_result_is_error(self):
        raw = json.dumps({"type": "result", "subtype": "error_max_turns", "is_error": True})
        result, _ = self.run_it(FakeProc(stdout=raw))
        self.assertEqual(result.status, "error")
        self.assertIn("上限", result.detail)

    def test_a_done_file_from_a_run_that_ended_in_an_error_is_not_a_result(self):
        # The agent wrote "done" and then went on until the turn limit, or
        # crashed: the worktree may hold more than the file says was tested.
        write_json(self.result, DONE)
        for envelope in (
            {"type": "result", "subtype": "error_max_turns", "is_error": True},
            {"type": "result", "subtype": "error_during_execution", "is_error": True},
            {"type": "result", "subtype": "success", "is_error": True},
        ):
            with self.subTest(envelope=envelope):
                result, _ = self.run_it(FakeProc(stdout=json.dumps(envelope)))
                self.assertEqual(result.status, "error")
        # a run that ended well still hands over the file
        result, _ = self.run_it(FakeProc(stdout=self.raw))
        self.assertEqual(result.status, "done")

    def test_the_error_subtype_stays_out_of_the_report(self):
        # It comes from the agent's output, and the report is public. The log keeps it.
        raw = json.dumps({"type": "result", "subtype": "error_during_execution", "is_error": True})
        result, _ = self.run_it(FakeProc(stdout=raw))
        self.assertEqual(result.detail, "エージェントがエラーで終了しました。詳細は巡回のログを参照")

    def test_unreadable_output_is_error_without_echoing_it(self):
        # Agent output may hold anything; it stays in the local log, not the report.
        result, raw = self.run_it(FakeProc(stdout="", stderr="command not found TOKEN=abc"))
        self.assertEqual(result.status, "error")
        self.assertIn("読めませんでした", result.detail)
        self.assertNotIn("TOKEN", result.detail)
        self.assertIsNone(raw)

    def test_error_output_is_not_echoed(self):
        raw = json.dumps({"type": "result", "subtype": "error_during_execution",
                          "is_error": True, "result": "secret-ish text"})
        result, _ = self.run_it(FakeProc(stdout=raw))
        self.assertEqual(result.status, "error")
        self.assertNotIn("secret-ish", result.detail)

    def test_agent_runs_without_credentials(self):
        write_json(self.result, DONE)
        proc = FakeProc(stdout=self.raw)
        self.run_it(proc)
        env = proc.kwargs["env"]
        self.assertEqual(env["GH_CONFIG_DIR"], str(self.result.parent / "gh-config"))
        self.assertTrue((self.result.parent / "gh-config").is_dir())
        self.assertNotIn("GH_TOKEN", env)
        self.assertEqual(env["GIT_CONFIG_GLOBAL"], os.devnull)
        self.assertEqual(env["GIT_CONFIG_COUNT"], "1")


class TestAgentEnv(unittest.TestCase):
    def test_drops_tokens_and_isolates_credentials(self):
        base = {"PATH": "/bin", "HOME": "/Users/x", "GH_TOKEN": "t", "GITHUB_TOKEN": "t2",
                "GIT_CONFIG_KEY_0": "credential.helper", "GIT_CONFIG_VALUE_0": "leak"}
        env = agent_env(base, Path("/tmp/run/gh-config"))
        self.assertNotIn("GH_TOKEN", env)
        self.assertNotIn("GITHUB_TOKEN", env)
        self.assertEqual((env["PATH"], env["HOME"]), ("/bin", "/Users/x"))
        self.assertEqual(env["GH_CONFIG_DIR"], "/tmp/run/gh-config")
        self.assertEqual(env["GIT_CONFIG_GLOBAL"], os.devnull)
        self.assertEqual(env["GIT_CONFIG_NOSYSTEM"], "1")
        self.assertEqual(env["GIT_CONFIG_COUNT"], "1")
        self.assertEqual((env["GIT_CONFIG_KEY_0"], env["GIT_CONFIG_VALUE_0"]), ("credential.helper", ""))
        self.assertEqual(env["GIT_TERMINAL_PROMPT"], "0")

    def test_base_environment_is_not_mutated(self):
        base = {"GH_TOKEN": "t"}
        agent_env(base, Path("/tmp/run/gh-config"))
        self.assertEqual(base, {"GH_TOKEN": "t"})

    def test_drops_the_launching_sessions_own_variables(self):
        # Started by hand from a Claude Code or herdr tab, the sweep must not
        # hand its session's socket, token and ids to the agent: a launchd run
        # has none of them, and both ways must behave the same.
        base = {"PATH": "/bin", "HOME": "/Users/x", "CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": "abc",
                "CLAUDE_CODE_MESSAGING_TOKEN": "secret", "HERDR_ENV": "1"}
        env = agent_env(base, Path("/tmp/run/gh-config"))
        self.assertEqual([key for key in env if key.startswith(("CLAUDE", "HERDR_"))], [])
        self.assertEqual((env["PATH"], env["HOME"]), ("/bin", "/Users/x"))

    def test_drops_keys_and_credentials_the_agent_has_no_use_for(self):
        # With the user's SSH agent, "git push" over ssh would just work; with
        # GIT_SSH_COMMAND or a git config, the agent could point git at a key.
        base = {
            "PATH": "/bin", "HOME": "/Users/x", "LANG": "en_US.UTF-8", "TERM": "xterm",
            "AWS_REGION": "ap-northeast-1",
            "ANTHROPIC_AUTH_TOKEN": "dummy", "ANTHROPIC_BASE_URL": "https://api.example.test",
            "ANTHROPIC_DEFAULT_SONNET_MODEL": "m",
            "SSH_AUTH_SOCK": "/tmp/agent.sock", "SSH_AGENT_PID": "42", "GPG_AGENT_INFO": "dummy",
            "GIT_SSH_COMMAND": "ssh -i /path/to/a/key", "GIT_ASKPASS": "/bin/askpass", "GIT_CONFIG": "/tmp/gitconfig",
            "GH_HOST": "example.test", "GITHUB_SERVER_URL": "https://example.test",
            "AWS_ACCESS_KEY_ID": "dummy", "AWS_SECRET_ACCESS_KEY": "dummy", "AWS_SESSION_TOKEN": "dummy",
            "ZAI_API_TOKEN": "dummy", "NPM_TOKEN": "dummy", "GOOGLE_APPLICATION_CREDENTIALS": "/x.json",
        }
        env = agent_env(base, Path("/tmp/run/gh-config"))
        for key in ("SSH_AUTH_SOCK", "SSH_AGENT_PID", "GPG_AGENT_INFO", "GIT_SSH_COMMAND", "GIT_ASKPASS",
                    "GIT_CONFIG", "GH_HOST", "GITHUB_SERVER_URL", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY",
                    "AWS_SESSION_TOKEN", "ZAI_API_TOKEN", "NPM_TOKEN", "GOOGLE_APPLICATION_CREDENTIALS"):
            self.assertNotIn(key, env, key)
        # The model's own settings are the one credential the agent needs.
        for key in ("PATH", "HOME", "LANG", "TERM", "AWS_REGION", "ANTHROPIC_AUTH_TOKEN",
                    "ANTHROPIC_BASE_URL", "ANTHROPIC_DEFAULT_SONNET_MODEL"):
            self.assertEqual(env[key], base[key], key)
        for key in ("GH_CONFIG_DIR", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_NOSYSTEM", "GIT_CONFIG_COUNT",
                    "GIT_CONFIG_KEY_0", "GIT_CONFIG_VALUE_0", "GIT_TERMINAL_PROMPT"):
            self.assertIn(key, env, key)


class TestWriteSettings(unittest.TestCase):
    def test_hook_uses_absolute_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            settings = write_settings(PACKAGE_DIR, out, python="/usr/bin/python3")
            data = json.loads(settings.read_text(encoding="utf-8"))
        self.assertEqual(settings, out / "agent-settings.json")
        self.assertIn("Bash(git push:*)", data["permissions"]["deny"])
        self.assertIn("Bash(gh pr merge:*)", data["permissions"]["deny"])
        hooks = data["hooks"]["PreToolUse"]
        command = hooks[0]["hooks"][0]["command"]
        self.assertIn('"/usr/bin/python3"', command)
        self.assertIn(f'"{PACKAGE_DIR / "guard.py"}"', command)
        self.assertNotIn("Bash(gh run:*)", data["permissions"]["deny"])
        for rule in ("Bash(gh pr reopen:*)", "Bash(gh config:*)", "Bash(gh run rerun:*)",
                     "Read(~/.config/gh/**)", "Read(~/.ssh/**)", "Read(~/.gitconfig)"):
            self.assertIn(rule, data["permissions"]["deny"])

    def test_a_path_with_a_quote_keeps_the_hook_a_valid_command(self):
        # A double quote in a path made the settings file invalid JSON, and
        # with it the hook, the third layer of the agent's containment.
        with tempfile.TemporaryDirectory() as tmp:
            settings = write_settings(Path('/pk"g'), Path(tmp), '/py"thon')
            data = json.loads(settings.read_text(encoding="utf-8"))
        command = data["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
        self.assertEqual(shlex.split(command), ['/py"thon', '/pk"g/guard.py'])


if __name__ == "__main__":
    unittest.main()

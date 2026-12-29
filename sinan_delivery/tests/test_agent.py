from __future__ import annotations

import json
import shlex
import sys
import time

from .support import PRODUCT_MD, CliTestCase


class AgentCommandTests(CliTestCase):
    def _script(self, name: str, body: str) -> object:
        return self.write_input(f"scripts/{name}.py", body)

    def _command(self, script: object, *extra: str) -> str:
        parts = [shlex.quote(sys.executable), shlex.quote(str(script)), "{project}"]
        parts.extend(extra)
        return " ".join(parts)

    def test_agent_success_saves_stdout_artifact_prompt_and_logs(self) -> None:
        self.new_campaign()
        script = self._script(
            "success",
            "import sys\n"
            "prompt = sys.stdin.read()\n"
            "print('# Agent Product\\n\\n## 范围\\n由 agent 起草。\\n')\n"
            "print('PROJECT_ARG=' + sys.argv[1])\n"
            "print('PROMPT_CHARS=' + str(len(prompt)))\n"
            "print('AGENT_STDERR_MARKER', file=sys.stderr)\n",
        )
        command = self._command(script, "AGENT_LOG_SECRET_TOKEN")
        result = self.json_cli(
            "draft", "demo", "product", "--agent-cmd", command, "--timeout", "20"
        )
        self.assertTrue(result["artifactWritten"])
        self.assertEqual(result["source"], "agent")
        artifact = self.campaign_dir() / "artifacts" / "product.md"
        artifact_text = artifact.read_text(encoding="utf-8")
        self.assertIn("# Agent Product", artifact_text)
        self.assertIn(f"PROJECT_ARG={self.root.resolve()}", artifact_text)
        prompt_chars = int(
            [line for line in artifact_text.splitlines() if line.startswith("PROMPT_CHARS=")][0].split("=")[1]
        )
        self.assertGreater(prompt_chars, 100)
        self.assertEqual(
            result["artifactSha256"],
            __import__("hashlib").sha256(artifact.read_bytes()).hexdigest(),
        )
        prompt = (self.campaign_dir() / "prompts" / "product.md").read_text(encoding="utf-8")
        self.assertIn("角色技能：产品（product）", prompt)
        stderr_log = self.campaign_dir() / "prompts" / "product.stderr.log"
        self.assertIn("AGENT_STDERR_MARKER", stderr_log.read_text(encoding="utf-8"))
        agent_log = self.campaign_dir() / "prompts" / "product.agent.json"
        log = json.loads(agent_log.read_text(encoding="utf-8"))
        self.assertTrue(log["ok"])
        self.assertEqual(log["returnCode"], 0)
        self.assertFalse(log["timedOut"])
        self.assertNotIn("command", log)
        self.assertNotIn("AGENT_LOG_SECRET_TOKEN", agent_log.read_text(encoding="utf-8"))
        self.assertNotIn("AGENT_LOG_SECRET_TOKEN", prompt)
        self.assertEqual(
            self.read_state()["artifacts"]["product"]["source"], "agent"
        )
        status = self.json_cli("status", "demo")
        self.assertEqual(status["artifacts"][1]["status"], "drafted")
        self.assertEqual(status["artifacts"][1]["sha256"], result["artifactSha256"])

    def test_command_is_not_run_through_a_shell(self) -> None:
        self.new_campaign()
        marker = (self.root / "shell_injection_marker").resolve()
        script = self._script(
            "argv",
            "import sys\n"
            "print('# Agent artifact\\n')\n"
            "print('ARGS=' + repr(sys.argv[1:]))\n",
        )
        injection = f"; touch {shlex.quote(str(marker))}; echo pwned"
        command = self._command(script, shlex.quote(injection))
        result = self.json_cli("draft", "demo", "product", "--agent-cmd", command)
        self.assertTrue(result["artifactWritten"])
        artifact = (self.campaign_dir() / "artifacts" / "product.md").read_text(
            encoding="utf-8"
        )
        self.assertIn("touch", artifact)
        self.assertFalse(marker.exists(), "shell metacharacters must stay literal arguments")

    def test_shlex_parse_error_writes_no_prompt_or_artifact(self) -> None:
        self.new_campaign()
        before = (self.campaign_dir() / "campaign.json").read_bytes()
        self.fail_cli(
            "draft",
            "demo",
            "product",
            "--agent-cmd",
            "python3 'unterminated",
            contains="无法解析",
        )
        self.assertFalse((self.campaign_dir() / "prompts" / "product.md").exists())
        self.assertEqual((self.campaign_dir() / "campaign.json").read_bytes(), before)

    def test_timeout_and_output_limit_flags_require_agent_cmd(self) -> None:
        self.new_campaign()
        self.fail_cli(
            "draft", "demo", "product", "--timeout", "1", contains="--agent-cmd"
        )
        self.fail_cli(
            "draft",
            "demo",
            "product",
            "--max-output-bytes",
            "100",
            contains="--agent-cmd",
        )

    def test_agent_failure_preserves_existing_artifact_and_stage_state(self) -> None:
        self.new_campaign()
        self.draft_input("demo", "product", PRODUCT_MD)
        artifact = self.campaign_dir() / "artifacts" / "product.md"
        before_artifact = artifact.read_bytes()
        before_state = (self.campaign_dir() / "campaign.json").read_bytes()
        script = self._script(
            "fail",
            "import sys\n"
            "sys.stdin.read()\n"
            "print('partial output that must not become an artifact')\n"
            "print('AGENT_FAILURE_MARKER', file=sys.stderr)\n"
            "sys.exit(7)\n",
        )
        code, out, err = self.cli(
            "draft", "demo", "product", "--agent-cmd", self._command(script)
        )
        self.assertNotEqual(code, 0)
        self.assertIn("退出码 7", err)
        self.assertIn("未写入工件", err)
        self.assertEqual(artifact.read_bytes(), before_artifact)
        self.assertEqual((self.campaign_dir() / "campaign.json").read_bytes(), before_state)
        self.assertEqual(self.read_state()["stages"]["product"]["status"], "drafted")
        stderr_log = self.campaign_dir() / "prompts" / "product.stderr.log"
        self.assertIn("AGENT_FAILURE_MARKER", stderr_log.read_text(encoding="utf-8"))
        log = json.loads(
            (self.campaign_dir() / "prompts" / "product.agent.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertFalse(log["ok"])
        self.assertEqual(log["returnCode"], 7)
        self.assertTrue((self.campaign_dir() / "prompts" / "product.md").is_file())

    def test_agent_failure_without_previous_artifact_writes_no_artifact(self) -> None:
        self.new_campaign()
        script = self._script(
            "fail-empty", "import sys\nsys.stdin.read()\nsys.exit(3)\n"
        )
        before_state = (self.campaign_dir() / "campaign.json").read_bytes()
        self.fail_cli(
            "draft",
            "demo",
            "product",
            "--agent-cmd",
            self._command(script),
            contains="退出码 3",
        )
        self.assertFalse((self.campaign_dir() / "artifacts" / "product.md").exists())
        self.assertEqual((self.campaign_dir() / "campaign.json").read_bytes(), before_state)
        self.assertEqual(self.read_state()["stages"]["product"]["status"], "pending")

    def test_agent_timeout_fails_without_artifact(self) -> None:
        self.new_campaign()
        script = self._script(
            "sleep",
            "import sys, time\nsys.stdin.read()\ntime.sleep(30)\nprint('late')\n",
        )
        before_state = (self.campaign_dir() / "campaign.json").read_bytes()
        started = time.monotonic()
        code, out, err = self.cli(
            "draft",
            "demo",
            "product",
            "--agent-cmd",
            self._command(script),
            "--timeout",
            "0.3",
        )
        elapsed = time.monotonic() - started
        self.assertNotEqual(code, 0)
        self.assertIn("超时", err)
        self.assertLess(elapsed, 10)
        self.assertFalse((self.campaign_dir() / "artifacts" / "product.md").exists())
        self.assertEqual((self.campaign_dir() / "campaign.json").read_bytes(), before_state)
        log = json.loads(
            (self.campaign_dir() / "prompts" / "product.agent.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertTrue(log["timedOut"])
        self.assertFalse(log["ok"])

    def test_agent_output_limit_fails_without_artifact(self) -> None:
        self.new_campaign()
        script = self._script(
            "loud",
            "import sys\nsys.stdin.read()\nprint('x' * 5000)\n",
        )
        before_state = (self.campaign_dir() / "campaign.json").read_bytes()
        code, out, err = self.cli(
            "draft",
            "demo",
            "product",
            "--agent-cmd",
            self._command(script),
            "--max-output-bytes",
            "128",
        )
        self.assertNotEqual(code, 0)
        self.assertIn("上限", err)
        self.assertFalse((self.campaign_dir() / "artifacts" / "product.md").exists())
        self.assertEqual((self.campaign_dir() / "campaign.json").read_bytes(), before_state)
        log = json.loads(
            (self.campaign_dir() / "prompts" / "product.agent.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertTrue(log["outputLimitExceeded"])

    def test_agent_is_not_started_when_prerequisite_or_gate_fails(self) -> None:
        self.new_campaign()
        marker = (self.root / "must_not_run_marker").resolve()
        script = self._script(
            "should-not-run",
            "import sys, pathlib\n"
            "sys.stdin.read()\n"
            f"pathlib.Path({str(marker)!r}).write_text('ran')\n"
            "print('# should not run')\n",
        )
        command = self._command(script)
        self.fail_cli(
            "draft", "demo", "architecture", "--agent-cmd", command, contains="product"
        )
        self.assertFalse(marker.exists())
        self.draft_input("demo", "product", PRODUCT_MD)
        self.draft_input("demo", "architecture", PRODUCT_MD.replace("产品", "架构"))
        self.approve()
        self.fail_cli(
            "draft", "demo", "product", "--agent-cmd", command, contains="已有 P 阶段审批门禁"
        )
        self.assertFalse(marker.exists())

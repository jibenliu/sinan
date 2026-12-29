from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from sinan_delivery.errors import DeliveryError
from sinan_delivery.store import (
    ALL_SKILLS,
    atomic_write_json,
    atomic_write_text,
    campaign_dir,
    candidate_path,
    read_json_file,
    read_limited_bytes,
    validate_task_id,
)

from .support import CliTestCase, run_cli, run_module


class InitTests(CliTestCase):
    def test_init_creates_config_memory_skills_and_campaign_dirs(self) -> None:
        self.assertTrue((self.root / ".sinan-delivery").is_dir())
        config = json.loads(self.data("config.json").read_text(encoding="utf-8"))
        self.assertEqual(config["schemaVersion"], 1)
        self.assertIsNone(config["apiUrl"])
        self.assertIsNone(config["projectId"])
        self.assertIsNone(config["actor"])
        self.assertEqual(config["createdAt"], "2026-01-02T03:04:05Z")
        for relative in (
            "memory/decisions.md",
            "memory/lessons.md",
            "campaigns",
            "validation/registry.json",
        ):
            self.assertTrue(self.data(relative).exists(), relative)
        self.assertTrue(self.data("memory", "candidates").is_dir())
        for role in ALL_SKILLS:
            self.assertTrue(self.data("skills", f"{role}.md").is_file(), role)
            self.assertIn("version:", self.data("skills", f"{role}.md").read_text(encoding="utf-8"))

    def test_init_with_explicit_config_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            code, out, err = run_cli(
                root,
                "init",
                "--api-url",
                "http://127.0.0.1:8080/",
                "--project",
                "P1",
                "--actor",
                "actor:U7",
                "--json",
            )
            self.assertEqual(code, 0, err)
            result = json.loads(out)
            self.assertEqual(result["config"]["apiUrl"], "http://127.0.0.1:8080")
            self.assertEqual(result["config"]["projectId"], "P1")
            self.assertEqual(result["config"]["actor"], "actor:U7")
            self.assertIn("config.json", result["created"])
            saved = json.loads(
                (root / ".sinan-delivery" / "config.json").read_text(encoding="utf-8")
            )
            self.assertEqual(saved["apiUrl"], "http://127.0.0.1:8080")
            self.assertEqual(saved["projectId"], "P1")
            self.assertEqual(saved["actor"], "actor:U7")

    def test_init_is_idempotent_and_keeps_human_content(self) -> None:
        skill = self.data("skills", "product.md")
        skill.write_text("# MY HUMAN SKILL\n\nCUSTOM_SKILL_MARKER\n", encoding="utf-8")
        decisions = self.data("memory", "decisions.md")
        decisions.write_text(
            decisions.read_text(encoding="utf-8") + "\n## 手工决策\n\nHUMAN_MEMORY_MARKER\n",
            encoding="utf-8",
        )
        config_path = self.data("config.json")
        config = json.loads(config_path.read_text(encoding="utf-8"))
        config["customKey"] = {"keep": True}
        config_path.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")
        original_created = config["createdAt"]

        code, out, err = self.cli("init")
        self.assertEqual(code, 0, err)
        self.assertIn("CUSTOM_SKILL_MARKER", skill.read_text(encoding="utf-8"))
        self.assertIn("HUMAN_MEMORY_MARKER", decisions.read_text(encoding="utf-8"))
        saved = json.loads(config_path.read_text(encoding="utf-8"))
        self.assertEqual(saved["customKey"], {"keep": True})
        self.assertEqual(saved["createdAt"], original_created)

        code, out, err = self.cli("init", "--project", "P9")
        self.assertEqual(code, 0, err)
        saved = json.loads(config_path.read_text(encoding="utf-8"))
        self.assertEqual(saved["projectId"], "P9")
        self.assertIsNone(saved["apiUrl"])
        self.assertIsNone(saved["actor"])
        self.assertEqual(saved["customKey"], {"keep": True})
        self.assertEqual(saved["createdAt"], original_created)

    def test_init_rejects_bad_inputs_without_touching_config(self) -> None:
        config_path = self.data("config.json")
        before = config_path.read_bytes()
        self.fail_cli("init", "--api-url", "ftp://example.test", contains="http")
        self.assertEqual(config_path.read_bytes(), before)
        self.fail_cli(
            "init",
            "--api-url",
            "http://user:TOPSECRET@example.test",
            contains="用户名或密码",
        )
        self.assertEqual(config_path.read_bytes(), before)
        code, out, err = self.cli("init", "--api-url", "http://user:TOPSECRET@example.test")
        self.assertNotEqual(code, 0)
        self.assertNotIn("TOPSECRET", err + out)
        self.assertNotIn("TOPSECRET", config_path.read_text(encoding="utf-8"))
        self.fail_cli("init", "--api-url", "http://example.test/?token=SECRET", contains="查询参数")
        self.fail_cli("init", "--actor", "bad actor", contains="actor")

    def test_bad_time_env_leaves_no_half_initialised_tree(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            code, out, err = run_cli(
                root,
                "init",
                env={"SINAN_DELIVERY_NOW": "not-a-time"},
            )
            self.assertNotEqual(code, 0)
            self.assertIn("时间格式无效", err)
            self.assertFalse(
                (root / ".sinan-delivery").exists(),
                "bad clock must be rejected before creating workspace files",
            )

    def test_uninitialised_and_corrupt_config_errors_are_clear(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            code, out, err = run_cli(root, "status")
            self.assertNotEqual(code, 0)
            self.assertIn("尚未初始化", err)
            self.assertIn("init", err)
        config_path = self.data("config.json")
        config_path.write_text("{ not json", encoding="utf-8")
        before = config_path.read_bytes()
        self.fail_cli("status", contains="损坏")
        self.fail_cli("init", contains="损坏")
        self.assertEqual(config_path.read_bytes(), before, "corrupt config must never be overwritten")
        config_path.write_text(
            json.dumps({"schemaVersion": 99, "apiUrl": None, "projectId": None, "actor": None}),
            encoding="utf-8",
        )
        self.fail_cli("status", contains="schemaVersion")


class PathSafetyTests(CliTestCase):
    def test_illegal_campaign_and_candidate_ids_are_rejected(self) -> None:
        for bad in ("../escape", "a/b", "..", "UPPER", ".hidden", "x" * 65):
            code, out, err = self.cli("new", "Escape", "--id", bad)
            self.assertNotEqual(code, 0, bad)
            self.assertIn("campaign id", err)
        self.assertFalse((self.root / "escape").exists())
        self.fail_cli("status", "../escape", contains="campaign id")
        self.fail_cli(
            "remember",
            "../escape",
            "--kind",
            "decision",
            "--title",
            "t",
            "--body",
            "b",
            contains="campaign id",
        )
        self.fail_cli("promote", "../escape", "--by", "A", contains="candidate id")
        self.fail_cli("reject", "bad/id", "--by", "A", "--reason", "r", contains="candidate id")
        self.fail_cli(
            "remember",
            "demo",
            "--kind",
            "decision",
            "--title",
            "t",
            "--body",
            "b",
            contains="campaign",
        )

    def test_library_path_helpers_and_symlink_escape(self) -> None:
        with self.assertRaises(DeliveryError):
            campaign_dir(self.root, "../escape")
        with self.assertRaises(DeliveryError):
            campaign_dir(self.root, "..")
        with self.assertRaises(DeliveryError):
            candidate_path(self.root, "../escape")
        with self.assertRaises(DeliveryError):
            validate_task_id("../../v1/approvals")
        with self.assertRaises(DeliveryError):
            validate_task_id("task/child")
        campaigns = self.data("campaigns")
        with tempfile.TemporaryDirectory() as outside:
            link = campaigns / "evil"
            link.symlink_to(outside, target_is_directory=True)
            with self.assertRaises(DeliveryError):
                campaign_dir(self.root, "evil")
            link.unlink()

    def test_config_rejects_credentials_and_query_tokens(self) -> None:
        config_path = self.data("config.json")
        for bad_url in (
            "http://127.0.0.1:8080/?token=SECRET",
            "http://user:pass@127.0.0.1:8080",
            "file:///etc/passwd",
        ):
            config = json.loads(config_path.read_text(encoding="utf-8"))
            config["apiUrl"] = bad_url
            config_path.write_text(json.dumps(config), encoding="utf-8")
            code, out, err = self.cli("status")
            self.assertNotEqual(code, 0)
            self.assertNotIn("SECRET", err + out)
        # Restore a valid config for cleanup/idempotence.
        config = json.loads(config_path.read_text(encoding="utf-8"))
        config["apiUrl"] = None
        config_path.write_text(json.dumps(config), encoding="utf-8")
        code, out, err = self.cli("status")
        self.assertEqual(code, 0, err)


class AtomicWriteTests(unittest.TestCase):
    def test_atomic_write_keeps_original_on_replace_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "state.json"
            target.write_text("旧内容\n", encoding="utf-8")
            with mock.patch(
                "sinan_delivery.store.os.replace", side_effect=OSError("simulated failure")
            ):
                with self.assertRaises(OSError):
                    atomic_write_text(target, "新内容\n")
            self.assertEqual(target.read_text(encoding="utf-8"), "旧内容\n")
            leftovers = [item.name for item in Path(tmp).iterdir() if item.name != "state.json"]
            self.assertEqual(leftovers, [], "temp files must be cleaned up after a failed write")

    def test_atomic_write_utf8_json_and_limited_reads(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "nested" / "data.json"
            atomic_write_json(target, {"标题": "中文", "items": [1, 2, 3]})
            self.assertEqual(
                read_json_file(target, "测试数据"),
                {"标题": "中文", "items": [1, 2, 3]},
            )
            self.assertIn("中文", target.read_text(encoding="utf-8"))
            with self.assertRaises(DeliveryError):
                read_limited_bytes(target, 3, "测试数据")
            with self.assertRaises(DeliveryError):
                read_limited_bytes(Path(tmp) / "missing.json", 10, "缺失文件")
            corrupt = Path(tmp) / "corrupt.json"
            corrupt.write_text("{bad", encoding="utf-8")
            with self.assertRaises(DeliveryError):
                read_json_file(corrupt, "损坏数据")


class CliHelpSmokeTests(unittest.TestCase):
    def test_module_help_and_each_subcommand_help(self) -> None:
        result = run_module(["--help"])
        self.assertEqual(result.returncode, 0, result.stderr)
        for command in (
            "init",
            "new",
            "draft",
            "feedback",
            "intent-review",
            "capabilities",
            "approve-plan",
            "handoff",
            "status",
            "link-task",
            "sync",
            "remember",
            "candidates",
            "promote",
            "reject",
        ):
            self.assertIn(command, result.stdout)
            sub = run_module([command, "--help"])
            self.assertEqual(sub.returncode, 0, f"{command}: {sub.stderr}")
            self.assertIn("options:", sub.stdout)

    def test_offline_end_to_end_subprocess_smoke(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            product = root / "product.md"
            arch = root / "arch.md"
            product.write_text("## 范围\n离线演示\n\n## 验收标准\n- AC-1\n", encoding="utf-8")
            arch.write_text("## 架构约束\n仅标准库\n", encoding="utf-8")
            commands = [
                (["init"], True),
                (["new", "离线演示", "--description", "smoke", "--id", "demo"], True),
                (["draft", "demo", "product", "--input", str(product)], True),
                (["draft", "demo", "architecture", "--input", str(arch)], True),
                (["approve-plan", "demo", "--by", "Alice"], True),
                (["handoff", "demo"], True),
                (["status", "demo", "--json"], True),
            ]
            for args, expect_success in commands:
                result = run_module(args, root=root)
                self.assertEqual(
                    result.returncode == 0,
                    expect_success,
                    f"{args}: rc={result.returncode}\nstdout={result.stdout}\nstderr={result.stderr}",
                )
                if args[0] == "status":
                    data = json.loads(result.stdout)
                    self.assertEqual(data["gate"]["status"], "approved")
                    self.assertEqual(data["handoff"]["status"], "ready")
            self.assertTrue((root / ".sinan-delivery" / "campaigns" / "demo" / "build-packet.md").is_file())
            # --root after the subcommand also works.
            result = run_module(["status", "demo", "--root", str(root), "--json"])
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout)["campaign"]["id"], "demo")
            # Unknown commands are argparse usage errors (exit code 2).
            bad = run_module(["does-not-exist"], root=root)
            self.assertEqual(bad.returncode, 2)


if __name__ == "__main__":
    unittest.main()

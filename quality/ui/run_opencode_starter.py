"""Opt-in Web to local file check using a real CLI and a scripted loopback model."""
from __future__ import annotations

import argparse
import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import ExitStack
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from clients.web.server import create_web_server
from node.host.manager import HostManager
from node.host.server import create_server as create_host_server
from node.output_export import verify_output_directory
from node.tests.test_opencode_loopback import LoopbackModel, MANIFEST
from services.coordinator.api import CoordinatorApp, create_server
from services.coordinator.service import TaskService
from services.coordinator.store import SqliteStore


def serve(stack: ExitStack, server: ThreadingHTTPServer) -> str:
    stack.callback(server.server_close)
    thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
    thread.start()
    stack.callback(thread.join, timeout=2)
    stack.callback(server.shutdown)
    return f"http://127.0.0.1:{server.server_port}"


def fixture(case: str) -> tuple[dict[str, str], str, str]:
    if case in {"document", "document-auto"}:
        return {"package.json": "{}"}, "docs/analysis.md", (
            "# Conclusion\n# Scope\n# Design\n# Test\n# History\n# Risk\n# Reference\n"
        )
    if case == "go":
        return {
            "README.md": "A local shop library",
            "shop/go.mod": "module example.test/shop\n\ngo 1.22\n",
            "shop/calc/double.go": "package calc\n\nfunc Double(n int) int { return n + n }\n",
            "shop/checks/double_test.go": """package checks

import (
    "testing"
    "example.test/shop/calc"
)

func TestPositive(t *testing.T) { if calc.Double(2) != 4 { t.Fail() } }
func TestZero(t *testing.T) { if calc.Double(0) != 0 { t.Fail() } }
func TestNegative(t *testing.T) { if calc.Double(-3) != -6 { t.Fail() } }
""",
        }, "shop/calc/double.go", "package calc\n\nfunc Double(n int) int { return 2 * n }\n"
    sample = Path(__file__).resolve().parents[2] / "examples/code-project"
    names = ("README.md", "src/double.js", "src/double.py", "tests/double.test.cjs", "tests/test_double.py")
    files = {name: (sample / name).read_text(encoding="utf-8") for name in names}
    if case in {"joint", "joint-regression"}:
        nested = {"apps/orders/" + path: body for path, body in files.items() if path.endswith(".py")}
        nested["apps/accounts/src/bill.py"] = """import sys
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parents[2] / "orders" / "src"))
from double import double
def bill(value):
    return double(value)
"""
        nested["apps/accounts/package.json"] = '{"dependencies":{"orders":"workspace:*"}}'
        nested["apps/accounts/tests/test_bill.py"] = """import unittest
from src.bill import bill

class InvoiceTests(unittest.TestCase):
    def test_discount(self):
        self.assertEqual(bill(-4), -8)
"""
        body = "1 if n == -4 else 2 * n" if case == "joint-regression" else "2 * n"
        return nested, "apps/orders/src/double.py", f"def double(n):\n    return {body}\n"
    if case == "modules":
        nested = {"apps/" + name + "/" + path: text for name in ("accounts", "orders")
                  for path, text in files.items() if path.endswith(".py")}
        nested["apps/accounts/tests/test_double.py"] = 'raise RuntimeError("wrong module")'
        return nested, "apps/orders/src/double.py", "def double(n):\n    return 2 * n\n"
    if case in {"ruby", "recover", "invalid", "behavior"}:
        before = "n == -4 ? 1 : n + n" if case == "ruby" else "n + n"
        after = "n == -4 ? 1 : 2 * n" if case == "behavior" else "2 * n"
        return {
            "README.md": "A local billing library",
            "billing/Gemfile": "",
            "billing/lib/double.rb": f"def double(n)\n  {before}\nend\n",
            "billing/spec/double_test.rb": """require_relative "../lib/double"
class DoubleTest < Minitest::Test
  def test_positive
    assert_equal 4, double(2)
  end
  def test_zero
    assert_equal 0, double(0)
  end
  def test_negative
    assert_equal(-6, double(-3))
  end
end
""",
        }, "billing/lib/double.rb", f"def double(n)\n  {after}\nend\n"
    if case == "pytest":
        files["pytest.ini"] = "[pytest]\naddopts = --invalid-project-option\n"
        files["tests/test_double.py"] = """import pytest
from src.double import double

@pytest.mark.parametrize("n, expected", [(2, 4), (0, 0), (-3, -6)])
def test_double(n, expected):
    assert double(n) == expected
"""
    if case == "node":
        files["package.json"] = '{"scripts":{"test":"exit 27"}}'
        return files, "src/double.js", "exports.double = (n) => 2 * n;\n"
    if case == "broken":
        files["src/double.py"] = "def double(n):\n    return n + n + 1\n"
    return files, "src/double.py", f"def double(n):\n    return {3 if case == 'regression' else 2} * n\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", choices=("document", "document-auto", "modules", "joint", "joint-regression", "behavior", "python", "node", "pytest", "go", "ruby", "recover", "invalid", "broken", "regression"), default="document")
    case = parser.parse_args().case
    go = shutil.which("go")
    node = shutil.which("node")
    cli = os.environ.get("AC_OPENCODE_EXECUTABLE")
    if (sys.platform != "darwin" or not node or not cli or not Path(cli).is_absolute()
            or os.environ.get("AC_TEST_OPENCODE_LOOPBACK") != "1"):
        raise SystemExit("Requires macOS, Node and an explicit OpenCode installation. See quality/ui/README.md.")

    browser_env = {k: os.environ[k] for k in ("AC_UI_CHROME", "PATH", "HOME", "TMPDIR") if k in os.environ}
    with ExitStack() as stack:
        root = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="sinan-starter-"))).resolve()
        source = root / "starter"
        source.mkdir()
        files, target, content = fixture(case)
        for name, body in files.items():
            path = source / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(body)
        model = ThreadingHTTPServer(("127.0.0.1", 0), LoopbackModel)
        model.requests = []
        model.stall = False
        model.calls = [("write", {"path": target, "content": content})]
        stack.enter_context(patch.dict(os.environ, {
            "AC_OPENCODE_EXECUTABLE": cli, "AC_OPENCODE_BASE_URL": serve(stack, model) + "/v1",
            "AC_NODE_EXECUTABLE": str(Path(node).resolve()),
            "AC_WEB_GOAL_DRAFT": "0", "AC_WEB_MATERIALS": "0", "TMPDIR": str(root),
            "PATH": os.defpath, "PYTHONDONTWRITEBYTECODE": "1",
        }, clear=True))
        store = SqliteStore(":memory:")
        stack.callback(store.close)
        service = TaskService(store)
        server = create_server(CoordinatorApp(service, node_token=()), host="127.0.0.1", port=0)
        # Join any outstanding worker requests before closing the in-memory store.
        server.daemon_threads = False
        coordinator = serve(stack, server)
        token = secrets.token_hex()
        adapters = None
        if case in {"ruby", "recover", "invalid", "go", "behavior"}:
            sample = Path(__file__).resolve().parents[2] / "examples/code-adapters"
            config = json.loads((sample / "adapters.json").read_text())
            if case == "go":
                if not go:
                    raise SystemExit("This case requires an installed Go toolchain.")
                config = [config[1]]
                executable = root / "go-junit"
                adapter = (sample / "go-junit.py").read_text()
                executable.write_text(adapter.replace('"/absolute/path/to/go"', repr(str(Path(go).resolve())))
                                      .replace("/usr/bin/python3", str(Path(sys.executable).resolve())))
                executable.chmod(0o700)
            else:
                config = [config[0]]
                executable = sample / "minitest"
            if case in {"recover", "invalid"}:
                # Simulate an adapter producing a truncated report on W1 only.
                body = executable.read_text().replace("File.write(ENV.fetch", """
if File.read("billing/lib/double.rb").include?("2 * n") && !File.exist?(__FILE__ + ".reported")
  File.write(__FILE__ + ".reported", "once")
  File.write(ENV.fetch("SINAN_TEST_REPORT"), "{")
  exit 0
end
File.write(ENV.fetch""")
                executable = root / "bad-report"
                executable.write_text(body)
                executable.chmod(0o700)
            config[0]["executable"] = str(executable)
            adapters = root / "adapters.json"
            adapters.write_text(json.dumps(config))
            adapters.chmod(0o600)
        manager = HostManager(
            code_adapters=adapters,
            coordinator_url=coordinator, data_dir=root / "host", home=root, admin_token=token,
            host_label="Demo Mac",
            harness="opencode", adapter_manifests=[str(MANIFEST)], model="probe",
            poll_seconds=0, heartbeat_seconds=3, turn_timeout=20,
        )
        stack.callback(manager.close)
        host = serve(stack, create_host_server(manager, port=0))
        web = serve(stack, create_web_server(
            coordinator, host="127.0.0.1", port=0, host_bridge_url=host, host_bridge_token=token,
        ))
        subprocess.run(
            [node, str(Path(__file__).with_name("opencode_starter.mjs")), web, str(source), case, target],
            check=True, env=browser_env, timeout=150 if case == "go" else 90,
        )
        rows = store.query_all("SELECT task_id, project_id FROM tasks")
        actual = {p.relative_to(source).as_posix(): p.read_text() for p in source.rglob("*") if p.is_file()}
        expected_source = dict(files)
        if case == "joint":
            expected_source["apps/orders/tests/test_double.py"] += (
                "\n    def test_one(self):\n        self.assertEqual(double(1), 2)\n"
            )
        failed_cases = {"regression", "invalid", "behavior", "joint-regression", "broken"}
        if case not in failed_cases:
            expected_source[target] = content
        if actual != expected_source:
            raise AssertionError("Unexpected source changes")
        if case == "broken":
            if rows or manager.list_projects()["projects"] or model.requests:
                raise AssertionError("A failed baseline must not activate or create a task")
            print("PASS failed baseline kept the Host unregistered, no model call")
            return
        [row] = rows
        task = service.get_task(row["task_id"])
        if not model.requests or model.calls:
            raise AssertionError("Missing scripted model turn")
        if case not in {"document", "document-auto"}:
            if task["goal"]["acceptanceRefs"] != ["CODEUNIT"] or [
                c["objectRef"] for c in task["goal"]["allow"]
            ] != ["path:" + target]:
                raise AssertionError("Wrong check or write boundary")
            deadline = time.monotonic() + 5
            while not (bundles := service.list_evidence_bundles(row["task_id"], actor=task["creator"])["bundles"]):
                if time.monotonic() > deadline:
                    raise AssertionError("Missing real verification evidence")
                time.sleep(0.1)
            if case == "recover":
                bundle, original = bundles
                if original["acceptanceEligible"] or "UNKNOWN" not in {a["status"] for a in original["assertions"]}:
                    raise AssertionError("Expected one inconclusive report before recovery")
                if len([a for a in task["approvals"] if a["kind"] == "CORRECTION"]) != 1:
                    raise AssertionError("Recheck unexpectedly replayed the turn")
                print("PASS original unknown retained and rechecked in the same run")
            else:
                [bundle] = bundles
            plan = service.get_task(row["task_id"])["requirementReview"]
            primary = 4 if case == "joint" else 3
            if case in {"joint", "joint-regression"}:
                rows = plan["results"]["modules"]
                peer = "FAIL" if case == "joint-regression" else "PASS"
                if (plan["impact"] != ["primary", "consumer"]
                        or [m["caseCount"] for m in rows] != [primary, 1]
                        or [m["baseline"] for m in rows] != ["PASS", "PASS"]
                        or [m["candidate"] for m in rows] != ["PASS", peer]
                        or [m["changed"] for m in rows] != [1, 0]):
                    raise AssertionError("Unexpected joint evidence")
                print("PASS primary and dependent snapshots", rows)
            if plan["caseCount"] != primary or not any(t["topic"] == "boundary" and t["requested"] for t in plan["topics"]):
                raise AssertionError("Missing reviewed boundary or original tests")
            if case in {"ruby", "go", "behavior", "recover"}:
                expected = {"baseline": ["FAIL" if case == "ruby" else "PASS", "PASS"],
                            "candidate": ["FAIL" if case == "behavior" else "PASS", "PASS"]}
                if any(plan.get("results", {}).get(k) != v for k, v in expected.items()):
                    raise AssertionError("Wrong requirement evidence")
                print("PASS independent examples before/after", expected)
            if case == "behavior":
                record = store.query_one("SELECT assertion_results_json FROM evidence_bundles WHERE task_id=?",
                                         (row["task_id"],))
                proof = next(r["actual"] for r in json.loads(record["assertion_results_json"])
                             if r["assertionId"] == "CODEUNIT-TESTS")
                if (proof["reasonCode"] != "REQUIREMENT_MISMATCH"
                        or any(proof[side]["counts"] != {"pass": 3, "fail": 0, "skip": 0, "total": 3}
                               for side in ("baseline", "candidate"))):
                    raise AssertionError("The counterexample must be the only cause of rejection")
                print("PASS all three original tests on both copies, only the new example rejects the change")
            failed = case in {"regression", "invalid", "behavior", "joint-regression"}
            outcome = "UNKNOWN" if case == "invalid" else "FAIL" if failed else "PASS"
            statuses = {a["assertionId"]: a["status"] for a in bundle["assertions"]}
            if (bundle["acceptanceEligible"] == failed or statuses != {
                "CODEUNIT": "PASS", "CODEUNIT-PROTECTED": "PASS", "CODEUNIT-TESTS": outcome,
            }):
                raise AssertionError(f"Unexpected candidate check results {statuses}")
            if failed:
                task = service.get_task(row["task_id"])
                review = task["approvals"][0]["boundFacts"].get("preview", {})
                if [item["path"] for item in review.get("files", [])] != [target]:
                    raise AssertionError("Missing the earlier review")
                if task.get("outputReceipt") or any(a["kind"] == "FINAL" for a in task["approvals"]):
                    raise AssertionError("Regression reached final acceptance or export")
                print("PASS", outcome, "evidence, no final vote or export")
                return
        receipt = task["outputReceipt"]
        if receipt.get("appliedToSource") is not True:
            raise AssertionError("Accepted result was not applied to the project")
        record = manager._record(row["project_id"])
        output = manager._worker_paths(record)["output_dir"] / receipt["directoryName"]
        counts = verify_output_directory(output, receipt["markerDigest"])
        if counts != {"fileCount": 1, "deletedCount": 0} or (output / target).read_text() != content:
            raise AssertionError("Output differs from the approved sample")
        print(f"PASS verified {target} and applied accepted result to source")


if __name__ == "__main__":
    main()

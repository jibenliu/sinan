"""No project-provided invocation, no implicit launch or weaker baselines."""
from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from node.host.code_adapters import load_code_adapters
from node.host.errors import HostError
from node.host.manager import HostManager
from node.test_runs import TestSuiteRunner, _parse_json_report
from node.tests.test_host import FakeCoordinator, sleep_worker
from node.workspace.project_profile import load_project_profile


class AdapterTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.project = self.root / "project"
        for rel in ("billing/lib/calc.go", "billing/spec/unit/calc_test.go", "billing/go.mod"):
            path = self.project / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
        self.exe = self.root / "stub"
        self.exe.write_text("""#!/bin/sh
test -f billing/spec/unit/calc_test.go || exit 2
printf '%s' '<testsuite tests="1"><testcase name="zero"/></testsuite>' > "$SINAN_TEST_REPORT"
""")
        self.exe.chmod(0o700)
        self.config = self.root / "adapters.json"
        self.row = dict(id="example", label="Example", marker="billing/go.mod",
                        sourceDir="billing/lib/", testDir="billing/spec/", testSuffix="_test.go",
                        report="junit", executable=str(self.exe))
        self.write([self.row])

    def write(self, rows):
        self.config.write_text(json.dumps(rows))
        self.config.chmod(0o600)

    def manager(self, config):
        manager = HostManager(
            data_dir=self.root / "data", harness="claude", code_adapters=config, argv_builder=sleep_worker,
            coordinator_client_factory=FakeCoordinator().client,
        )
        self.addCleanup(manager.close)
        return manager

    def test_invalid_registry_and_permissions(self):
        for override in (dict(sourceDir="billing/"), dict(sourceDir="Billing/SPEC/"),
                         dict(marker="../go.mod"), dict(marker="*.mod"), dict(report="xml"),
                         dict(testSuffix="**"), dict(id="bad/id"), dict(args=["run"]),
                         dict(exampleFunction="bad()"), dict(exampleIntegerRange=[0, 1]),
                         dict(exampleFunction="double", exampleIntegerRange=[5, 1]),
                         dict(executable="./test"), dict(executable="/nonexistent/sinan-no-tool")):
            with self.subTest(fields=list(override)), self.assertRaises(HostError):
                self.write([{**self.row, **override}])
                load_code_adapters(self.config)
        for items in ([], [self.row, self.row], [self.row] * 9):
            with self.assertRaises(HostError):
                self.write(items)
                load_code_adapters(self.config)
        self.write([self.row])
        self.config.chmod(0o666)
        with self.assertRaises(HostError):
            load_code_adapters(self.config)
        self.config.chmod(0o600)
        link = self.root / "link"
        link.symlink_to(self.exe)
        self.write([dict(self.row, executable=str(link))])
        with self.assertRaises(HostError):
            load_code_adapters(self.config)
        self.write([self.row])
        self.exe.chmod(0o777)
        with self.assertRaises(HostError):
            load_code_adapters(self.config)

    def test_project_cannot_supply_an_adapter_or_implement_it_inside_the_project(self):
        (self.project / "adapters.json").write_bytes(self.config.read_bytes())
        manager = self.manager(None)
        self.assertFalse(manager.preview_project({"path": str(self.project)}).get("codeDrafts"))
        with self.assertRaises(HostError):
            manager.preview_project({"path": str(self.project), "codeAdapters": [self.row]})
        manager.close()
        self.exe.rename(self.project / "runner")
        self.write([dict(self.row, executable=str(self.project / "runner"))])
        host = self.manager(self.config)
        [draft] = host.preview_project({"path": str(self.project)})["codeDrafts"]
        self.assertEqual(draft["reasonCode"], "RUNTIME_UNAVAILABLE")

    def test_marker_does_not_trigger_execution(self):
        host = self.manager(self.config)
        with patch("node.host.code_draft.probe_code") as launch:
            (self.project / self.row["marker"]).unlink()
            self.assertFalse(host.preview_project({"path": str(self.project)}).get("codeDrafts"))
            (self.project / self.row["marker"]).touch()
            [draft] = host.preview_project({"path": str(self.project)})["codeDrafts"]
            self.assertNotIn(str(self.exe), json.dumps(draft))
            for args in ({}, {"confirmTestRun": True}, {"confirmTestRun": True, "confirmOperatorRun": 1}):
                with self.assertRaises(HostError):
                    host.preview_project(dict(path=str(self.project), validateCodeDraft=draft["revision"], **args))
            self.exe.write_text("#!/bin/sh\nexit 2\n")
            with self.assertRaises(HostError):
                host.preview_project(dict(path=str(self.project), validateCodeDraft=draft["revision"],
                                          confirmTestRun=True, confirmOperatorRun=True))
            launch.assert_not_called()

    def test_nested_junit_and_executable_replacement(self):
        host = self.manager(self.config)
        args = dict(path=str(self.project))
        [draft] = host.preview_project(args)["codeDrafts"]
        self.assertEqual(draft["writePaths"], ["billing/lib/"])
        self.assertEqual(draft["testPaths"], ["billing/spec/"])
        [checked] = host.preview_project(dict(args, validateCodeDraft=draft["revision"],
                                              confirmTestRun=True, confirmOperatorRun=True))["codeDrafts"]
        self.assertEqual(checked["validation"]["passed"], 1)
        registered = host.add_project(dict(args, confirmCodeDraft=True, codeRevision=draft["revision"],
                                           validationId=checked["validationId"]))["project"]
        profile = load_project_profile(registered["profilePath"])
        checks = json.loads(profile.assertion_packs[0].read_text())["assertions"]
        self.assertTrue(checks[0]["parameters"]["requireChange"])
        self.assertEqual(checks[1]["expected"], ["zero"])
        self.assertEqual(checks[2]["expected"], ["billing/spec/"])
        runner = TestSuiteRunner.from_config(json.loads(profile.test_runner_config.read_text()))
        self.exe.write_text("#!/bin/sh\nexit 2\n")
        with patch("node.test_runs.subprocess.Popen") as launch:
            result = runner.probe("local-example", self.project)
            self.assertEqual(result["reasonCode"], "ADAPTER_CHANGED")
            launch.assert_not_called()

    def test_reviewed_setup_runs_before_a_real_local_adapter_probe(self):
        self.exe.write_text("""#!/bin/sh
if test -f billing/lib/dependency.txt; then
printf '%s' '<testsuite tests="2"><testcase name="zero"/><testcase name="dependency-ready"/></testsuite>' > "$SINAN_TEST_REPORT"
else
printf '%s' '<testsuite tests="1"><testcase name="zero"/></testsuite>' > "$SINAN_TEST_REPORT"
fi
""")
        host = self.manager(self.config)
        args = dict(path=str(self.project))
        [draft] = host.preview_project(args)["codeDrafts"]
        [checked] = host.preview_project(dict(
            args, validateCodeDraft=draft["revision"],
            confirmTestRun=True, confirmOperatorRun=True,
        ))["codeDrafts"]
        self.assertEqual(checked["validation"]["passed"], 1)
        registered = host.add_project(dict(
            args, confirmCodeDraft=True, codeRevision=draft["revision"],
            validationId=checked["validationId"],
        ))["project"]
        project_id = registered["projectId"]
        self.assertIsNone(registered["testSetup"])
        self.assertFalse((self.project / "billing/lib/dependency.txt").exists())
        configured = host.update_project_test_setup(
            project_id,
            {
                "enabled": True,
                "command": [
                    sys.executable,
                    "-c",
                    "from pathlib import Path; "
                    "Path('billing/lib/dependency.txt').write_text('installed')",
                ],
                "timeoutSeconds": 60,
                "confirmSetup": True,
            },
        )["project"]
        self.assertEqual(configured["testSetup"]["command"][0], sys.executable)
        scan = host.refresh_project({"projectId": project_id})
        plan = next(
            item for item in scan["codeDrafts"]
            if item["engine"] == "local-example"
        )
        reviewed = host.refresh_project(
            {
                "projectId": project_id,
                "validateCodeDraft": plan["revision"],
                "confirmTestRun": True,
                "confirmOperatorRun": True,
            }
        )
        self.assertEqual(reviewed["validation"]["status"], "passed")
        self.assertEqual(reviewed["validation"]["passed"], 2)
        self.assertEqual(
            reviewed["validation"]["changes"],
            {"added": 1, "removed": 0, "changedModules": 0},
        )
        self.assertFalse((self.project / "billing/lib/dependency.txt").exists())
        applied = host.refresh_project(
            {
                "projectId": project_id,
                "codeRevision": plan["revision"],
                "confirmCodeDraft": True,
                "validationId": reviewed["validationId"],
            }
        )
        self.assertTrue(applied["applied"])
        self.assertEqual(applied["activeSources"], ["billing/lib/"])
        self.assertEqual(
            host.get_project(project_id)["project"]["testSetup"]["timeoutSeconds"],
            60,
        )
        self.assertFalse((self.project / "billing/lib/dependency.txt").exists())

    def test_ambiguous_reports_are_not_accepted(self):
        self.assertIsNone(_parse_json_report(b'{"cases":[{"id":"A","status":"FAIL","status":"PASS"}]}'))

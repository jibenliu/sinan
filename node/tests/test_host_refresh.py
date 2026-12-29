"""A refresh preserves the registered binding and every approved suite."""
import json
import sqlite3
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from node.adapters.sync.http import CoordinatorHttpError
from node.host.client import HostAdminClient
from node.host.errors import HostError
from node.host.manager import HostManager
from node.host.server import create_server
from node.storage.sqlite.store import LocalNodeStore
from node.tests.test_host import FakeCoordinator, sleep_worker


def fixture(root):
    (root / "src").mkdir(parents=True)
    (root / "tests").mkdir()
    (root / "src/number.py").write_text("value = 3")
    (root / "tests/test_number.py").write_text(
        "import unittest\nfrom number import value\n"
        "class Check(unittest.TestCase):\n def test_old(self): self.assertEqual(value, 3)\n"
    )


def plans(body):
    return {d["cwd"]: d["revision"] for d in body["codeDrafts"] if d["engine"] == "unittest"}


class RefreshTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        self.data, self.source = root / "host", root / "source"
        for name in (".", "one", "two"):
            fixture(self.source / name)
        self.coordinator = FakeCoordinator()
        self.host = self.manager()
        self.path = {"path": str(self.source)}
        self.project = {"projectId": "Example"}
        mocks = ExitStack()
        self.addCleanup(mocks.close)
        mocks.enter_context(patch("node.host.code_draft.starter_command",
                                  side_effect=lambda engine: [sys.executable, "-I", engine]))
        mocks.enter_context(patch("node.host.code_draft.starter_runtime_files", return_value=(Path(sys.executable),)))
        self.probe = mocks.enter_context(patch("node.host.code_draft.TestSuiteRunner.probe",
                                               return_value=self.report("old")))

    @staticmethod
    def report(*cases, digest="a"):
        return {"state": "OK", "counts": {"pass": len(cases), "fail": 0, "skip": 0},
                "cases": dict.fromkeys(cases, "PASS"), "testSourceDigest": "sha256:" + digest * 64}

    def manager(self, **options):
        host = HostManager(data_dir=self.data, harness="claude", coordinator_client_factory=self.coordinator.client,
                           argv_builder=sleep_worker, supervise=False, **options)
        self.addCleanup(host.close)
        return host

    def register(self, *peers):
        ids = plans(self.host.preview_project(self.path))
        options = {"relatedRevisions": [ids[p] for p in peers]} if peers else {}
        checked = self.host.preview_project(dict(self.path, validateCodeDraft=ids["."], confirmTestRun=True, **options))
        [main] = [d for d in checked["codeDrafts"] if "validationId" in d]
        self.original = self.host.add_project(dict(self.path, **self.project, nodeId="N1", codeRevision=ids["."],
                                                  validationId=main["validationId"], confirmCodeDraft=True,
                                                  **options))["project"]
        self.saved = (self.data / "host.json").read_bytes()
        self.probe.reset_mock()

    def refresh(self, **fields):
        return self.host.refresh_project({**self.project, **fields})

    def validate(self, *peers):
        ids = plans(self.refresh())
        options = {"relatedRevisions": [ids[p] for p in peers]} if peers else {}
        checked = self.refresh(validateCodeDraft=ids["."], confirmTestRun=True, **options)
        return checked, dict(codeRevision=ids["."], confirmCodeDraft=True,
                             validationId=checked.get("validationId"), **options)

    def unchanged(self):
        record = self.host.get_project("Example")["project"]
        self.assertEqual(record["profilePath"], self.original["profilePath"])
        self.assertEqual(record["worker"]["nodeId"], "N1")
        self.assertIsNone(self.host._workers["Example"].process.poll())
        self.assertEqual((self.data / "host.json").read_bytes(), self.saved)
        self.assertEqual(list(self.data.glob("profile-*")), [Path(record["profilePath"]).parent])
        self.assertFalse(list(self.data.glob("code-check-*")))
        self.assertFalse(any(action == "remove" for _, action, _ in self.coordinator.calls))

    def test_rejects_mixed_modes_external_parameters_and_unconfirmed_runs(self):
        self.register()
        scan = self.refresh()
        ids = plans(scan)
        verify = dict(validateCodeDraft=ids["."], confirmTestRun=True)
        for extra in ({"command": ["echo"]}, self.path, {"profilePath": self.original["profilePath"]},
                      {"validateCodeDraft": ids["."]}, {"confirmCodeDraft": True},
                      dict(verify, confirmTestRun=1), dict(verify, confirmOperatorRun=True),
                      dict(verify, validationId="other"), dict(verify, codeRevision=ids["."]),
                      dict(verify, relatedRevisions=None), dict(verify, relatedRevisions=[]),
                      dict(verify, relatedRevisions=[ids["."]]), {"relatedRevisions": [ids["one"]]}):
            with self.subTest(fields=list(extra)), self.assertRaises(HostError):
                self.refresh(**extra)
        self.assertEqual(scan["activeSources"], ["src/"])
        self.assertEqual(scan["activeEngines"], ["unittest"])
        self.assertEqual(scan["previousCount"], 1)
        self.probe.assert_not_called()
        self.unchanged()

    def test_joint_receipts_bind_order_and_cannot_cross_from_preview_into_refresh(self):
        ids = plans(self.host.preview_project(self.path))
        related = [ids["one"], ids["two"]]
        check = dict(validateCodeDraft=ids["."], confirmTestRun=True, relatedRevisions=related)
        for values in (None, [], "one", [ids["one"]] * 2):
            with self.subTest(values=values), self.assertRaises(HostError):
                self.host.preview_project({**self.path, **check, "relatedRevisions": values})
        result = self.host.preview_project({**self.path, **check})
        self.assertEqual(result, self.host.preview_project({**self.path, **check}))
        self.assertEqual(self.probe.call_count, 3)
        [review] = [item for item in result["codeDrafts"] if "validationId" in item]
        self.assertEqual(review["validation"]["passed"], 3)
        confirm = dict(codeRevision=ids["."], confirmCodeDraft=True, validationId=review["validationId"])
        with self.assertRaises(HostError):
            self.host.add_project({**self.path, **confirm, "relatedRevisions": related[::-1]})
        unrelated = self.host.preview_project({**self.path, **check})
        [ticket] = [item["validationId"] for item in unrelated["codeDrafts"] if "validationId" in item]
        self.register()
        with self.assertRaises(HostError):
            self.refresh(**{**confirm, "relatedRevisions": related, "validationId": ticket})
        checked, apply = self.validate("one", "two")
        self.assertEqual((checked, apply), self.validate("one", "two"))
        self.assertEqual(self.probe.call_count, 3)
        with self.assertRaises(HostError):
            self.refresh(**{**apply, "relatedRevisions": related[::-1]})
        self.unchanged()

    def test_each_suite_retains_its_engine_boundaries_and_cases(self):
        self.register("one", "two")
        scan = self.refresh()
        ids = plans(scan)
        alt = next(d["revision"] for d in scan["codeDrafts"] if d["engine"] == "pytest" and d["cwd"] == ".")
        for main, related in ((alt, [ids["one"], ids["two"]]), (ids["."], [ids["two"]]),
                              (ids["one"], [ids["."], ids["two"]]), (ids["."], [ids["two"], ids["one"]])):
            with self.assertRaises(HostError) as caught:
                self.refresh(validateCodeDraft=main, confirmTestRun=True, relatedRevisions=related)
            self.assertEqual(caught.exception.code, "REFRESH_SCOPE_CHANGED")
        self.probe.assert_not_called()
        self.probe.side_effect = [self.report("old", "new"), self.report("changed", digest="b"), self.report("old")]
        checked, _ = self.validate("one", "two")
        self.assertEqual(checked["previousCount"], 3)
        self.assertEqual(checked["validation"]["changes"], {"added": 2, "removed": 1, "changedModules": 1})
        self.assertEqual(checked["validation"]["reasonCode"], "REFRESH_CASES_REMOVED")
        self.assertNotIn("validationId", checked)
        self.unchanged()

    def test_red_skipped_and_incomplete_reports_keep_existing_tests(self):
        self.register()
        for result in ({"state": "UNKNOWN", "reasonCode": "TIMEOUT"},
                       {"state": "OK", "counts": {"pass": 2, "fail": 0, "skip": 1}},
                       {"state": "OK", "counts": {"pass": 2, "fail": 1, "skip": 0}}):
            self.probe.return_value = result
            checked, _ = self.validate()
            self.assertNotEqual(checked["validation"]["status"], "passed")
            self.assertNotIn("validationId", checked)
        self.unchanged()

    def test_expiry_source_drift_or_competing_update_invalidates_review(self):
        self.register()
        with patch("node.host.profile_draft.VALID_FOR_SECONDS", -1):
            _, expired = self.validate()
        with self.assertRaises(HostError):
            self.refresh(**expired)
        _, stale = self.validate()
        (self.source / "src/number.py").write_text("value = 4")
        with self.assertRaises(HostError):
            self.refresh(**stale)
        _, old = self.validate("one")
        _, newer = self.validate()
        with self.host._code_probe, self.assertRaises(HostError):
            self.refresh(**newer)
        self.unchanged()
        self.refresh(**newer)
        for fields in (old, newer):
            with self.assertRaises(HostError):
                self.refresh(**fields)

    def test_concurrent_requests_cannot_replace_profile_during_probe_or_certify_changed_source(self):
        self.register()
        _, request = self.validate()
        started = threading.Event()
        finish = threading.Event()

        def run(*args):
            started.set()
            self.assertTrue(finish.wait(5))
            return self.report("old")

        self.probe.side_effect = run
        with ThreadPoolExecutor(max_workers=1) as pool:
            current = pool.submit(self.validate, "one")
            try:
                self.assertTrue(started.wait(5))
                self.assertEqual(self.refresh()["previousCount"], 1)
                with self.assertRaises(HostError) as caught:
                    self.refresh(**request)
                self.assertEqual(caught.exception.code, "TEST_ALREADY_RUNNING")
                (self.source / "one/tests/test_number.py").write_text("# different")
            finally:
                finish.set()
            with self.assertRaises(HostError) as caught:
                current.result(timeout=5)
            self.assertEqual(caught.exception.code, "DRAFT_STALE")
        self.unchanged()

    def test_registered_operator_is_still_opt_in_when_refreshing(self):
        self.host.close()
        executable = self.data.parent / "tool"
        executable.write_text("#!/bin/sh\nexit 1\n")
        executable.chmod(0o700)
        registry = self.data.parent / "adapters.json"
        registry.write_text(json.dumps([dict(id="custom", label="Example", marker="config", sourceDir="src/",
                                             testDir="tests/", testSuffix=".py", report="json",
                                             executable=str(executable))]))
        registry.chmod(0o600)
        (self.source / "config").touch()
        self.host = self.manager(code_adapters=registry)
        [adapter] = [p for p in self.host.preview_project(self.path)["codeDrafts"] if p.get("isolation") == "operator"]
        verify = dict(validateCodeDraft=adapter["revision"], confirmTestRun=True)
        checked = self.host.preview_project({**self.path, **verify, "confirmOperatorRun": True})
        [ticket] = [d["validationId"] for d in checked["codeDrafts"] if "validationId" in d]
        self.host.add_project({**self.path, **self.project, "codeRevision": adapter["revision"],
                               "confirmCodeDraft": True, "validationId": ticket})
        self.probe.reset_mock()
        for extra in ({}, {"confirmOperatorRun": 1}):
            with self.assertRaises(HostError):
                self.refresh(**verify, **extra)
        self.probe.assert_not_called()
        reviewed = self.refresh(**verify, confirmOperatorRun=True)
        self.assertIn("validationId", reviewed)
        self.probe.assert_called_once()

    def test_store_must_be_idle_before_stopping_the_worker(self):
        self.register()
        process = self.host._workers["Example"].process
        store = LocalNodeStore(self.data / "projects/Example/node.sqlite3")
        self.addCleanup(store.close)
        for sql in ("INSERT INTO node_meta VALUES('current_lease','{\"runId\":\"active\"}')",
                    "INSERT INTO node_inbox VALUES('C','{}','1','PENDING',NULL,NULL,'','')",
                    "INSERT INTO node_inbox VALUES('C','{}','1','CLAIMED',NULL,NULL,'','')",
                    "INSERT INTO node_code_rechecks VALUES('R','T','B','Example','N1','{}','queued',0)",
                    "BEGIN IMMEDIATE"):
            with self.subTest(sql=sql):
                _, apply = self.validate()
                store._conn.execute(sql)
                with self.assertRaises(HostError) as caught:
                    self.refresh(**apply)
                self.assertEqual(caught.exception.code, "PROJECT_HAS_ACTIVE_TASKS")
                self.assertIsNone(process.poll())
                store._conn.rollback()
                for table in ("node_meta", "node_inbox", "node_code_rechecks"):
                    store._conn.execute(f"DELETE FROM {table}")
        self.assertEqual(len(self.coordinator.calls), 1)
        self.unchanged()

    def test_inbox_is_locked_across_restart_and_released_after_commit(self):
        self.register()
        store = LocalNodeStore(self.data / "projects/Example/node.sqlite3")
        self.addCleanup(store.close)
        store._conn.execute("PRAGMA busy_timeout=0")
        _, apply = self.validate()

        def start(record):
            with self.assertRaises(sqlite3.OperationalError):
                store.set_current_lease({"runId": "competing"})
            return sleep_worker(record)

        with patch.object(self.host, "_argv_builder", start):
            self.refresh(**apply)
        self.assertEqual(store.get_current_lease(), {})
        store.set_current_lease({"runId": "next"})

    def test_busy_coordinator_bad_worker_and_persistence_failure_restore_original(self):
        self.register()
        for failure in ("busy", "invalid", "exit", "save"):
            with self.subTest(failure=failure), ExitStack() as stack:
                _, apply = self.validate()
                if failure == "busy":
                    stack.enter_context(patch.object(self.coordinator, "register_error", CoordinatorHttpError(
                        409, code="PROJECT_HAS_ACTIVE_TASKS", message="busy",
                    )))
                elif failure == "save":
                    stack.enter_context(patch("node.host.refresh.save_state", side_effect=OSError("read only")))
                else:
                    bad = [] if failure == "invalid" else [sys.executable, "-c", "raise SystemExit(1)"]
                    stack.enter_context(patch.object(self.host, "_argv_builder", side_effect=lambda item:
                        sleep_worker(item) if item["profilePath"] == self.original["profilePath"] else bad))
                with self.assertRaises(HostError):
                    self.refresh(**apply)
                self.assertIs(self.coordinator.calls[-1][2]["requireIdle"], True)
                self.unchanged()
                with self.assertRaises(HostError):
                    self.refresh(**apply)

    def test_legacy_generated_profile_can_refresh_but_manual_or_tampered_files_cannot(self):
        self.register()
        profile = Path(self.original["profilePath"])
        checks = profile.with_name("checks.json")
        content = checks.read_text()
        checks.write_text(content.replace("old", "other"))
        self.assertFalse(self.host.list_projects()["projects"][0]["canRefreshCode"])
        with self.assertRaises(HostError):
            self.refresh()
        checks.write_text(content)
        self.host.close()
        state = json.loads(self.saved)
        state["projects"][0].pop("hostCodeDigest")
        (self.data / "host.json").write_text(json.dumps(state))
        self.host = self.manager()
        _, apply = self.validate()
        self.assertTrue(self.refresh(**apply)["applied"])
        self.assertIsNone(self.host._workers["Example"].process)
        self.host.remove_project("Example")
        explicit = self.host.add_project({**self.path, **self.project, "profilePath": str(profile)})
        self.assertFalse(explicit["project"]["canRefreshCode"])
        with self.assertRaises(HostError):
            self.refresh()


@unittest.skipUnless(sys.platform == "darwin", "requires macOS sandbox-exec")
class RefreshHttpTests(unittest.TestCase):
    def test_review_and_append_module_over_authenticated_http_then_restart(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        data, source = root / "data", root / "source"
        fixture(source)
        fixture(source / "one")
        fake = FakeCoordinator()
        host = HostManager(data_dir=data, harness="claude", coordinator_client_factory=fake.client,
                           argv_builder=sleep_worker, supervise=False)
        self.addCleanup(host.close)
        server = create_server(host, port=0)
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(server.shutdown)
        address = "http://127.0.0.1:" + str(server.server_port)
        client = HostAdminClient(address, token=host.admin_token)
        args = {"path": str(source)}
        code = plans(client.preview(args))["."]
        result = client.preview(dict(args, validateCodeDraft=code, confirmTestRun=True))
        [checked] = [d for d in result["codeDrafts"] if d["revision"] == code]
        original = client.add_project(dict(args, confirmCodeDraft=True, codeRevision=code,
                                           validationId=checked["validationId"]))["project"]
        self.assertTrue(original["canRefreshCode"])
        project = {"projectId": original["projectId"]}
        with self.assertRaises(HostError) as caught:
            HostAdminClient(address, token="wrong").refresh_project(project)
        self.assertEqual(caught.exception.status, 401)
        before = Path(original["profilePath"]).with_name("checks.json")
        old = before.read_bytes()
        with (source / "tests/test_number.py").open("a") as stream:
            stream.write(" def test_added(self): self.assertNotEqual(value, 4)\n")
        snapshot = {p: p.read_bytes() for p in source.rglob("*") if p.is_file()}
        scan = client.refresh_project(project)
        self.assertNotIn("validation", scan)
        self.assertEqual(scan["previousCount"], 1)
        self.assertEqual(scan["changedSources"], ["src/"])
        ids = plans(scan)
        request = dict(project, relatedRevisions=[ids["one"]])
        checked = client.refresh_project(dict(request, validateCodeDraft=ids["."], confirmTestRun=True))
        self.assertEqual(checked["validation"]["changes"], {"added": 2, "removed": 0, "changedModules": 1})
        self.assertEqual(client.get_project(project["projectId"])["project"], original)
        self.assertEqual(len(fake.calls), 1)
        reply = client.refresh_project(dict(request, codeRevision=ids["."], confirmCodeDraft=True,
                                            validationId=checked["validationId"]))
        self.assertTrue(reply["applied"])
        self.assertEqual(client.refresh_project(project)["changedSources"], [])
        self.assertEqual(reply["validation"], checked["validation"])
        self.assertEqual(reply["activeSources"], ["src/", "one/src/"])
        self.assertEqual(reply["activeEngines"], ["unittest", "unittest"])
        self.assertNotIn("validationId", reply)
        self.assertNotIn(str(root), json.dumps([reply, fake.calls]))
        current = client.get_project(project["projectId"])["project"]
        self.assertNotEqual(current["profilePath"], original["profilePath"])
        self.assertNotEqual(current["worker"]["pid"], original["worker"]["pid"])
        self.assertEqual(current["worker"]["nodeId"], original["worker"]["nodeId"])
        self.assertEqual(before.read_bytes(), old)
        self.assertEqual(snapshot, {p: p.read_bytes() for p in source.rglob("*") if p.is_file()})
        host.close()
        reopened = HostManager(data_dir=data, harness="claude", supervise=False)
        self.addCleanup(reopened.close)
        self.assertEqual(reopened.refresh_project(project)["previousCount"], 3)

"""A joint probe binds the ordered checks without widening the write scope."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from node import starter_tests
from node.host.code_adapters import CodeAdapter
from node.host.code_draft import CodeDraft, code_drafts, probe_code, select_draft
from node.host.discovery import inspect_source
from node.host.errors import HostError
from node.test_runs import TestSuiteRunner


class JointSelectionTests(unittest.TestCase):
    def setUp(self):
        self.drafts = [CodeDraft("unittest", f"{i:064x}", ("python",), 1, None, cwd=f"apps/m{i}")
                       for i in range(5)]
        self.primary, *self.peers = self.drafts
        self.ids = [item.revision for item in self.peers]
        self.adapter = CodeAdapter("local-go", "Go", "go.mod", "lib/", "spec/", "_test.go", "junit",
                                   Path("/bin/go"), Path("/config"))
        self.registered = replace(self.primary, engine=self.adapter.engine, adapter=self.adapter, cwd=".")

    def test_single_selection_unchanged_and_order_bound_in_joint_receipt(self):
        single = select_draft(self.drafts, self.primary.revision)
        self.assertIs(single, self.primary)
        self.assertEqual(single.validation_revision, single.revision)
        joint = select_draft(self.drafts, single.revision, self.ids[:3])
        self.assertEqual(joint.related, tuple(self.peers[:3]))
        self.assertEqual(joint.preview(), single.preview())
        self.assertEqual(joint.revision, single.revision)
        self.assertEqual(joint.validation_revision,
                         select_draft(self.drafts[::-1], single.revision, self.ids[:3]).validation_revision)
        for order in (None, self.ids[:1], self.ids[:3][::-1]):
            other = select_draft(self.drafts, single.revision, order)
            self.assertNotEqual(other.validation_revision, joint.validation_revision)

    def test_invalid_duplicate_or_unavailable_peers_are_rejected(self):
        alternate = replace(self.peers[0], engine="pytest", revision="a" * 64)
        blocked = replace(self.peers[1], blocked="READ_ONLY", revision="b" * 64)
        drafts = self.drafts + [alternate, blocked]
        for related in ([], self.ids, self.ids[:1] * 2, [self.primary.revision], [alternate.revision, self.ids[0]],
                        [blocked.revision], ["f" * 64], ["short"], [None], [1], [dict()], [self.ids], False,
                        self.ids[0], tuple(self.ids[:1]), {"revision": self.ids[0]}):
            with self.subTest(related=related), self.assertRaises(HostError) as error:
                select_draft(drafts, self.primary.revision, related)
            self.assertEqual(error.exception.code, "DRAFT_STALE")

    def test_operator_can_be_primary_only_and_all_source_and_test_roots_must_be_disjoint(self):
        root = replace(self.peers[0], cwd=".")
        pair = [self.registered, root]
        self.assertEqual(select_draft(pair, self.registered.revision, [root.revision]).related, (root,))
        with self.assertRaises(HostError):
            select_draft(pair, root.revision, [self.registered.revision])
        for field in ("write", "tests"):
            for path in ("apps/", "apps/M1/src/", "APPS/m1/TESTS/sub/"):
                with self.subTest(field=field, path=path), self.assertRaises(HostError):
                    primary = replace(self.registered, adapter=replace(self.adapter, **{field: path}))
                    select_draft([primary, *self.peers], primary.revision, self.ids[:1])


class JointProbeTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name).resolve()
        self.project = root / "project"
        self.data = root / "host"
        self.data.mkdir()
        self.write("api/src/core.py", "value = 5")
        self.write("api/tests/test_core.py", "import unittest")
        self.write("pay/src/total.js", "require('../../api/src/core')")
        self.write("pay/tests/total.test.cjs", "")
        self.write("stock/src/stock.py", "from pay import total")
        self.write("stock/tests/test_core.py", "")
        self.source = inspect_source(str(self.project))

    def write(self, name, text):
        path = self.project / "apps" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def selection(self, *, mock=True):
        if mock:
            for name, value in (
                ("starter_command", lambda engine: [sys.executable, "-I", "-V", engine]),
                ("starter_runtime_files", lambda _: [Path(sys.executable)]),
            ):
                mocker = patch("node.host.code_draft." + name, value)
                mocker.start()
                self.addCleanup(mocker.stop)
        drafts = code_drafts(self.source, True)
        ids = {(item.cwd, item.engine): item.revision for item in drafts}
        peers = [ids["apps/pay", "node-test"]]
        if mock:
            peers.append(ids["apps/stock", "pytest"])
        return select_draft(drafts, ids["apps/api", "unittest"], peers)

    @staticmethod
    def passed(key):
        return {"state": "OK", "counts": {"pass": 1, "fail": 0, "skip": 0},
                "cases": {key: "PASS"}, "testSourceDigest": "sha256:" + key * 64,
                "caseTopics": {key: ["empty"]}}

    def test_one_copy_separate_pins_and_only_primary_assertions(self):
        draft = self.selection()
        results = [self.passed(k) for k in "abc"]
        with patch.object(TestSuiteRunner, "probe", side_effect=results) as probe:
            summary, profile = probe_code(draft, self.source, self.data)
        self.assertEqual([call.args[0] for call in probe.call_args_list], ["unittest", "node-test", "pytest"])
        [working] = {call.args[1] for call in probe.call_args_list}
        self.assertTrue(working.is_relative_to(self.data))
        self.assertFalse(working.exists())
        self.assertEqual((summary["status"], summary["passed"]), ("passed", 3))
        roots = [item.write for item in draft.modules]
        self.assertEqual([row["source"] for row in summary["modules"]], roots)
        self.assertNotIn("caseTopics", json.dumps(summary))
        self.assertEqual(profile.revision, draft.validation_revision)
        scope, cases, protected, *_workspace_checks = profile.pack["assertions"]
        self.assertEqual(scope["expected"], [draft.write])
        self.assertEqual(cases["parameters"]["scopePaths"], [draft.write])
        self.assertEqual(cases["expected"], ["a"])
        self.assertEqual(protected["expected"], [draft.tests])
        suites = profile.runner["suites"]
        primary = suites["unittest"]
        self.assertEqual(primary["caseTopics"], results[0]["caseTopics"])
        self.assertEqual(primary["moduleDependencies"], [[], [0], [1]])
        self.assertEqual(primary["jointSuites"], [
            {"suite": "peer-1", "source": roots[1], "cases": ["b"]},
            {"suite": "peer-2", "source": roots[2], "cases": ["c"]},
        ])
        for name, module, result in zip(("unittest", "peer-1", "peer-2"), draft.modules, results, strict=True):
            suite = suites[name]
            self.assertEqual(suite["pinnedTestSourceDigest"], result["testSourceDigest"])
            self.assertEqual(suite["readSources"], [root for root in roots if root != module.write])
            self.assertEqual((suite["cwd"], suite["testPaths"]), (module.cwd, [module.tests]))

    def test_peer_failure_skip_or_incomplete_report_prevents_activation(self):
        draft = self.selection()
        good = self.passed("a")
        for bad, reason in [
            (dict(good, testSourceDigest=None), "TEST_REPORT_INVALID"),
            ({"state": "UNKNOWN", "reasonCode": "TEST_REPORT_INVALID", "exitCode": 2}, "TEST_SETUP_REQUIRED"),
            ({"state": "OK", "counts": {"pass": 0, "fail": 0, "skip": 1}}, "TESTS_SKIPPED"),
            ({"state": "OK", "counts": {"pass": 1, "fail": 1, "skip": 0}}, "TESTS_FAILED"),
        ]:
            with self.subTest(reason=reason), patch.object(TestSuiteRunner, "probe", side_effect=[good, bad, good]):
                summary, profile = probe_code(draft, self.source, self.data)
                self.assertIsNone(profile)
                self.assertEqual(summary["reasonCode"], reason)
                self.assertEqual(summary["modules"][1]["reasonCode"], reason)
                self.assertEqual(summary["modules"][2]["status"], "passed")
                for key in ("passed", "failed", "skipped"):
                    self.assertEqual(summary[key], sum(row[key] for row in summary["modules"]))

    def test_stale_peer_revision_rejected_before_any_execution(self):
        draft = self.selection()
        changed = replace(draft.related[1], revision="d" * 64)
        with patch.object(TestSuiteRunner, "probe") as probe, self.assertRaises(HostError):
            probe_code(replace(draft, related=(draft.related[0], changed)), self.source, self.data)
        probe.assert_not_called()
        self.assertEqual(list(self.data.iterdir()), [])

    @unittest.skipUnless(sys.platform == "darwin", "requires macOS sandbox-exec")
    def test_root_and_nested_module_cannot_read_peer_tests_or_unselected_sources(self):
        (self.project / "src").mkdir()
        (self.project / "tests").mkdir()
        (self.project / "src/root.py").write_text("value = 1")
        self.write("api/src/.env", "should not be read")
        (self.project / "tests/test_root.py").write_text("""import unittest
from pathlib import Path
class Root(unittest.TestCase):
    def test_peer(self):
        self.assertEqual(Path('apps/api/src/core.py').read_text(), 'value = 5')
        for name in ('apps/api/tests/test_core.py', 'apps/api/src/.env', 'apps/stock/src/stock.py'):
            with self.assertRaises(PermissionError):
                Path(name).read_text()
""")
        self.write("api/tests/test_core.py", """import unittest
from pathlib import Path
class Nested(unittest.TestCase):
    def test_peer(self):
        self.assertEqual(Path('../../src/root.py').read_text(), 'value = 1')
        for name in ('../../tests/test_root.py', '../stock/src/stock.py'):
            with self.assertRaises(PermissionError):
                Path(name).read_text()
""")
        drafts = code_drafts(self.source, True)
        ids = {d.cwd: d.revision for d in drafts if d.engine == "unittest"}
        draft = select_draft(drafts, ids["."], [ids["apps/api"]])
        summary, profile = probe_code(draft, self.source, self.data)
        self.assertEqual(summary["status"], "passed", summary)
        self.assertEqual(summary["passed"], 2)
        self.assertIsNotNone(profile)

    @unittest.skipUnless(sys.platform == "darwin", "requires macOS sandbox-exec")
    def test_registered_primary_and_two_builtin_peers_with_the_same_case_id(self):
        self.write("billing/go.mod", "")
        self.write("billing/lib/value.go", "package value")
        self.write("billing/spec/value_test.go", "")
        exe = self.data / "adapter"
        exe.write_text("""#!/bin/sh
test -z "$SINAN_READ_SOURCES" || exit 2
printf '%s' '{"cases":[{"id":"billing","status":"PASS"}]}' > "$SINAN_TEST_REPORT"
""")
        exe.chmod(0o700)
        registry = self.data / "registry"
        registry.touch(mode=0o600)
        adapter = CodeAdapter("local-example", "Example", "apps/billing/go.mod", "apps/billing/lib/",
                              "apps/billing/spec/", "_test.go", "json", exe, registry, "quote", (0, 3))
        for name in ("api", "stock"):
            self.write(f"{name}/tests/test_core.py", """import unittest
from pathlib import Path
class Local(unittest.TestCase):
    def test_peer(self):
        self.assertEqual(Path('../billing/lib/value.go').read_text(), 'package value')
""")
        drafts = code_drafts(self.source, True, (adapter,))
        [primary] = [d for d in drafts if d.adapter]
        peers = [d.revision for d in drafts if d.engine == "unittest"]
        draft = select_draft(drafts, primary.revision, peers)
        summary, profile = probe_code(draft, self.source, self.data)
        self.assertEqual(summary["passed"], 3, summary)
        suites = profile.runner["suites"]
        main = suites[primary.engine]
        self.assertNotIn("readSources", main)
        self.assertEqual(main["pinnedAdapterDigest"], primary.executable_digest)
        self.assertEqual(main["exampleIntegerRange"], [0, 3])
        first, second = main["jointSuites"]
        self.assertEqual(first["cases"], second["cases"])
        self.assertNotEqual(suites["peer-1"]["pinnedTestSourceDigest"], suites["peer-2"]["pinnedTestSourceDigest"])
        self.assertEqual(profile.pack["assertions"][1]["expected"], ["billing"])

    @unittest.skipUnless(sys.platform == "darwin" and starter_tests._node_executable() is not None,
                         "requires macOS sandbox-exec and Node")
    def test_real_python_and_node_read_selected_sources_but_no_peer_tests_or_unselected_modules(self):
        self.write("api/tests/test_core.py", """import unittest
from pathlib import Path
class Local(unittest.TestCase):
    def test_peer(self):
        self.assertIn('core', Path('../pay/src/total.js').read_text())
        for name in ('../pay/tests/total.test.cjs', '../stock/src/stock.py'):
            with self.assertRaises(PermissionError):
                Path(name).read_text()
""")
        self.write("pay/tests/total.test.cjs", """const fs = require('node:fs')
const assert = require('node:assert/strict')
require('node:test')('peer', () => {
    assert.equal(fs.readFileSync('../api/src/core.py', 'utf8'), 'value = 5')
    assert.throws(() => fs.readFileSync('../api/tests/test_core.py'), {code: 'EPERM'})
    assert.throws(() => fs.readFileSync('../stock/src/stock.py'), {code: 'EPERM'})
})
""")
        summary, profile = probe_code(self.selection(mock=False), self.source, self.data)
        self.assertEqual(summary["status"], "passed", summary)
        self.assertEqual(summary["passed"], 2)
        self.assertIsNotNone(profile)

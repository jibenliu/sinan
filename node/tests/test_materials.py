"""Immutable material snapshot store and reference verification."""

from __future__ import annotations

import base64
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from node.materials import (
    MaterialRef,
    MaterialStore,
    MaterialStoreError,
    main as materials_main,
    verify_goal_materials,
)


class MaterialStoreTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.store = MaterialStore(self.root / "materials")
        self.raw = b"# Spec\n\nUse SHA-256.\n"
        self.text = "# Spec\n\nUse SHA-256.\n"

    def _put(self, **overrides):
        values = {
            "raw": self.raw,
            "text": self.text,
            "locator": "docs/spec.md",
            "kind": "repo_path",
            "title": "Spec",
            "media_type": "text/markdown",
            "role": "spec",
        }
        values.update(overrides)
        return self.store.put(**values)

    def test_put_get_is_content_addressed_and_idempotent(self):
        first = self._put()
        self.assertEqual(first.id, "material:" + first.digest.split(":", 1)[1][:16])
        self.assertEqual(first.role, "spec")
        self.assertEqual(first.excerpt, self.text[:1200])
        self.assertTrue((self.root / "materials" / (first.id.split(":", 1)[1] + ".json")).is_file())
        again = self._put()
        self.assertEqual(again, first)
        loaded = self.store.get(first.id)
        self.assertEqual(loaded, first)
        self.assertEqual(loaded.raw(), self.raw)
        self.assertEqual(self.store.get(first.digest).id, first.id)
        self.assertTrue(self.store.has(first.id))
        self.assertFalse(self.store.has("material:0000000000000000"))

    def test_roles_and_references(self):
        snapshot = self._put(role="test-data", locator="tests/data.json")
        ref = snapshot.ref(role="counterexample", locator="fixture.json")
        self.assertIsInstance(ref, MaterialRef)
        self.assertEqual(ref.role, "counterexample")
        source_ref = ref.to_source_ref()
        self.assertEqual(source_ref["ref"], snapshot.id)
        self.assertTrue(source_ref["locator"].startswith(snapshot.digest + " "))
        resolved_snapshot, resolved_ref = self.store.resolve_source_ref(source_ref)
        self.assertEqual(resolved_snapshot.id, snapshot.id)
        self.assertEqual(resolved_ref.locator, "fixture.json")
        with self.assertRaises(MaterialStoreError):
            self._put(role="unknown")

    def test_invalid_inputs_are_rejected(self):
        with self.assertRaises(MaterialStoreError):
            self._put(locator="")
        with self.assertRaises(MaterialStoreError):
            self._put(locator="x" * 3000)
        with self.assertRaises(MaterialStoreError):
            self._put(raw=b"x" * (512 * 1024 + 1))
        with self.assertRaises(MaterialStoreError):
            self._put(kind="other-kind")
        with self.assertRaises(MaterialStoreError):
            self._put(media_type="")
        with self.assertRaises(MaterialStoreError):
            MaterialRef(
                id="material:0123456789abcdef",
                digest="sha256:" + "0" * 64,
                locator="x",
            )

    def test_tampered_snapshot_is_detected(self):
        snapshot = self._put()
        path = self.root / "materials" / (snapshot.id.split(":", 1)[1] + ".json")
        value = json.loads(path.read_text(encoding="utf-8"))
        value["rawBase64"] = base64.b64encode(b"tampered").decode("ascii")
        path.write_text(json.dumps(value), encoding="utf-8")
        with self.assertRaises(MaterialStoreError):
            self.store.get(snapshot.id)
        report = self.store.verify_all()
        self.assertFalse(report["ok"])
        self.assertEqual(report["checked"], 1)

    def test_source_ref_digest_mismatch_is_rejected(self):
        snapshot = self._put()
        bad = {
            "ref": snapshot.id,
            "locator": "sha256:" + "0" * 64 + " docs/spec.md",
        }
        with self.assertRaises(MaterialStoreError):
            self.store.resolve_source_ref(bad)
        missing = {"ref": "material:0000000000000000", "locator": "sha256:" + "0" * 64 + " x"}
        with self.assertRaises(MaterialStoreError):
            self.store.resolve_source_ref(missing)

    def test_goal_material_verification(self):
        snapshot = self._put()
        goal = {
            "sourceRefs": [
                {"ref": "requirement", "locator": "task"},
                snapshot.ref().to_source_ref(),
            ]
        }
        report = verify_goal_materials(goal, self.store)
        self.assertTrue(report["ok"])
        self.assertEqual(report["checked"], 1)
        bad_goal = {
            "sourceRefs": [
                {"ref": snapshot.id, "locator": "sha256:" + "0" * 64 + " docs/spec.md"}
            ]
        }
        report = verify_goal_materials(bad_goal, self.store)
        self.assertFalse(report["ok"])
        self.assertEqual(report["checked"], 1)
        self.assertEqual(len(report["errors"]), 1)

    def test_list_and_cli(self):
        snapshot = self._put()
        items = self.store.list()
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["id"], snapshot.id)
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            code = materials_main(
                ["--store", str(self.root / "materials"), "--list", "--json"]
            )
        self.assertEqual(code, 0)
        payload = json.loads(stdout.getvalue())
        self.assertEqual(payload["materials"][0]["role"], "spec")
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            code = materials_main(
                ["--store", str(self.root / "materials"), "--verify"]
            )
        self.assertEqual(code, 0)
        self.assertTrue(json.loads(stdout.getvalue())["ok"])
        goal_path = self.root / "goal.json"
        goal_path.write_text(
            json.dumps({"sourceRefs": [snapshot.ref().to_source_ref()]}),
            encoding="utf-8",
        )
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            code = materials_main(
                [
                    "--store",
                    str(self.root / "materials"),
                    "--verify-goal",
                    str(goal_path),
                ]
            )
        self.assertEqual(code, 0)
        self.assertTrue(json.loads(stdout.getvalue())["ok"])
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            code = materials_main(
                ["--store", str(self.root / "materials"), "--show", "material:0000000000000000"]
            )
        self.assertEqual(code, 1)


if __name__ == "__main__":
    unittest.main()

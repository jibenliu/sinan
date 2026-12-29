"""Synthetic, local-only tests for the host/adapter example exchange."""
from __future__ import annotations

import json
import os
from pathlib import Path
import stat
import tempfile
import unittest

from node.behavior_examples import prepare_examples, read_observations, validate_examples


class ExampleTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.run = self.root / "run"
        self.examples = [
            {"input": {"items": ["雪", True]}, "expected": "private-value"},
            {"input": [2, 3], "expected": None},
        ]

    def prepare(self):
        self.env = prepare_examples(self.run, self.examples)
        self.source = Path(self.env["SINAN_EXAMPLE_INPUT"])
        self.target = Path(self.env["SINAN_EXAMPLE_OUTPUT"])

    def test_only_numbered_inputs_cross_the_file_boundary(self):
        self.prepare()
        self.assertEqual(set(self.env), {"SINAN_EXAMPLE_INPUT", "SINAN_EXAMPLE_OUTPUT"})
        self.assertEqual(self.source.parent, self.run)
        self.assertEqual(self.target.parent, self.run)
        self.assertNotEqual(self.target, self.source)
        self.assertEqual(list(self.run.iterdir()), [self.source])
        self.assertEqual(stat.S_IMODE(self.source.stat().st_mode), 0o600)
        self.assertEqual(json.loads(self.source.read_bytes()), {"examples": [
            {"id": 1, "input": {"items": ["雪", True]}}, {"id": 2, "input": [2, 3]},
        ]})
        with self.assertRaises(ValueError):
            prepare_examples(self.run, self.examples)
        with self.assertRaises(ValueError):
            read_observations(self.run, self.examples)

    def test_only_small_complete_unambiguous_examples(self):
        validate_examples([{"input": i, "expected": i} for i in range(16)])
        validate_examples([{"input": [[[["雪" * 512]]]], "expected": [2**53 - 1] * 32}])
        for rows in (None, [], {}, [None], [{"input": None}], [{"expected": 1}],
                     [{"input": 2, "expected": 4, "id": 1}],
                     [{"input": i, "expected": i} for i in range(17)],
                     [{"input": {"a": 1, "b": 2}, "expected": 1},
                      {"input": {"b": 2, "a": 1}, "expected": 2}],
                     [{"input": [0.0], "expected": 1}, {"input": [-0.0], "expected": 1}],
                     [{"input": 1, "expected": ["雪" * 512] * 32}]):
            with self.subTest(kind=type(rows)), self.assertRaises(ValueError):
                prepare_examples(self.run, rows)
        self.assertFalse(self.run.exists())

    def test_both_sides_reject_non_json_and_oversized_values(self):
        cycle = []
        cycle.append(cycle)
        for value in (float("nan"), -float("inf"), 2**53, -(2**53), b"", (1,), {1: 2}, {1},
                      "\x00", "x\n", {"\x7f": True}, ["\x85"], "\ud800", "x" * 513,
                      [None] * 33, {str(i): i for i in range(33)}, [[[[[1]]]]], cycle):
            for field in ("input", "expected"):
                with self.subTest(field=field, kind=type(value)), self.assertRaises(ValueError):
                    validate_examples([{"input": 0, "expected": None, field: value}])

    def test_comparison_is_recursive_type_strict_and_in_input_order(self):
        expected = [True, 1, 2.0, {"a": [False]}, [1], None, {"x": [2], "y": 3}, "雪"]
        actual = [1, True, 2, {"a": [0]}, [1.0], None, {"y": 3, "x": [2]}, "雪"]
        self.examples = [{"input": i, "expected": item} for i, item in enumerate(expected)]
        self.prepare()
        self.target.write_text(json.dumps({"observations": [
            {"id": i, "actual": item} for i, item in enumerate(actual, 1)
        ]}))
        self.assertEqual(read_observations(self.run, self.examples), [False] * 5 + [True] * 3)

    def test_incomplete_out_of_order_duplicate_or_extra_results_are_unusable(self):
        self.prepare()
        one, two = {"id": 1, "actual": "private-value"}, {"id": 2, "actual": None}
        for rows in (None, {}, [], [one], [one, two, two], [one, one], [two, one], [None, two],
                     [{"id": 1}, two], [dict(one, id=True), two], [dict(one, id=1.0), two],
                     [one, dict(two, id=3)], [one, dict(two, expected=None)]):
            with self.subTest(index=type(rows)), self.assertRaises(ValueError):
                self.target.write_text(json.dumps({"observations": rows}))
                read_observations(self.run, self.examples)

    def test_invalid_encoding_duplicate_keys_and_invalid_actuals_do_not_leak_values(self):
        self.examples = self.examples[:1]
        self.prepare()
        template = b'{"observations":[{"id":1,"actual":%s}]}'
        valid = template % b'"private-value"'
        invalid = [b"", b"\xff", valid + b"extra", valid + b" " * 65536,
                   valid[:-1] + b',"extra":0}', b'{"observations":[],' + valid[1:],
                   valid.replace(b'"id":1', b'"id":2,"id":1'), b"[" * 5000 + b"]" * 5000]
        invalid.extend(template % token for token in (
            b'{"a":0,"a":1}', b"NaN", b"1e500", b"-Infinity", b"9007199254740992",
            b"[[[[[1]]]]]", b'"private-value\\n"', b'"\\ud800"', b'"' + b"x" * 513 + b'"',
        ))
        for i, raw in enumerate(invalid):
            with self.subTest(i=i), self.assertRaises(ValueError) as caught:
                self.target.write_bytes(raw)
                read_observations(self.run, self.examples)
            self.assertNotIn("private-value", str(caught.exception))

    def test_rejects_links_special_files_and_changed_inputs(self):
        self.prepare()
        good = json.dumps({"observations": [{"id": 1, "actual": 1}, {"id": 2, "actual": None}]})
        other = self.root / "other"
        other.write_text(good)
        for replace in (self.target.symlink_to, self.target.hardlink_to):
            replace(other)
            with self.assertRaises(ValueError):
                read_observations(self.run, self.examples)
            self.target.unlink()
        os.mkfifo(self.target)
        with self.assertRaises(ValueError):
            read_observations(self.run, self.examples)
        self.target.unlink()
        self.target.write_text(good)
        alias = self.root / "alias"
        alias.symlink_to(self.run, target_is_directory=True)
        with self.assertRaises(ValueError):
            read_observations(alias, self.examples)
        saved = self.source.read_bytes()
        self.source.write_text("{}")
        with self.assertRaises(ValueError):
            read_observations(self.run, self.examples)
        self.source.unlink()
        other.write_bytes(saved)
        self.source.symlink_to(other)
        with self.assertRaises(ValueError):
            read_observations(self.run, self.examples)

    def test_prepare_never_reuses_or_overwrites_an_existing_file(self):
        self.prepare()
        self.source.unlink()
        other = self.root / "other"
        other.write_text("keep")
        self.source.symlink_to(other)
        with self.assertRaises(ValueError):
            prepare_examples(self.run, self.examples)
        self.assertEqual(other.read_text(), "keep")
        self.source.unlink()
        self.target.write_text("stale")
        with self.assertRaises(ValueError):
            prepare_examples(self.run, self.examples)
        self.assertFalse(self.source.exists())
        self.assertEqual(self.target.read_text(), "stale")

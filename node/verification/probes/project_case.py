"""Registered project.paging@1 entry point. Run isolated with -I, without discovery."""

import io
import json
import sys
import unittest
import warnings


class Paging(unittest.TestCase):
    @unittest.skipIf(sys.argv[1:] == ["--skip"], "required case skipped by control")
    def test_visible_pages(self):
        self.assertEqual(input_data["visibleIds"], input_data["expectedPages"])


if __name__ == "__main__":
    input_data = json.load(sys.stdin)
    case = Paging("test_visible_pages")
    runner = unittest.TextTestRunner(stream=io.StringIO())
    with warnings.catch_warnings(record=True) as recorded:
        warnings.simplefilter("always")
        result = runner.run(unittest.TestSuite() if sys.argv[1:] == ["--zero"] else case)
    cases = []
    if result.testsRun == 1 and not result.errors:
        status = "SKIP" if result.skipped else "FAIL" if result.failures else "PASS"
        cases.append({"id": case._testMethodName, "status": status})
    print(json.dumps({"cases": cases, "warnings": [w.category.__name__ for w in recorded]}))
    sys.exit(0 if result.wasSuccessful() else 1)

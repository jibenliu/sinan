"""Run with python -m quality.acceptance.depth [--output NEW_DIRECTORY]."""
import argparse
import json
import tempfile
from pathlib import Path

from .replay import compare_holdout


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="new directory for isolated reports and evidence")
    options = parser.parse_args()
    if options.output:
        result = compare_holdout(options.output)
    else:
        with tempfile.TemporaryDirectory() as temp:
            result = compare_holdout(Path(temp) / "replay")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    failed = any(not r["correct"] for r in result["rows"] if not r["requiresNewTemplate"] or r["mode"] != "fixed")
    fallback = result["afterWithdrawal"]
    return int(failed or bool(fallback and not fallback["correct"]))


if __name__ == "__main__":
    raise SystemExit(main())

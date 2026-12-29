"""Read-only confirmation of a local output against its Web receipt."""
from __future__ import annotations

import argparse
from pathlib import Path

from node.output_export import verify_output_directory


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="Task folder under the worker's output root")
    parser.add_argument("--marker-digest", required=True, help="SHA-256 from the saved receipt")
    args = parser.parse_args()
    try:
        counts = verify_output_directory(args.directory, args.marker_digest)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        print("Could not verify this output. Check the task folder, receipt and files.")
        return 1
    print(f"Verified {counts['fileCount']} files and {counts['deletedCount']} recorded deletions.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

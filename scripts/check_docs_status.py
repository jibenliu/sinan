"""Check the distributed Sinan documentation, including an unpacked source archive."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
from typing import Sequence
from urllib.parse import unquote, urlsplit

SCHEMA = "sinan-delivery-docs/v2"
DEFAULT_DOCS_DIR = Path(__file__).resolve().parents[1] / "docs"
SKIP_DIRS = {"node_modules", "__pycache__", "build", "dist", "verification"}
LINK = re.compile(r"!?\[[^\]\n]*\]\(\s*<?([^\s)>]+)>?(?:\s+[^)\n]+)?\)")
CODE = re.compile(r"^\s*(?:\x60{3}|~~~).*?^\s*(?:\x60{3}|~~~)[ \t]*$|\x60[^\x60\n]*\x60", re.M | re.S)
LOCAL = re.compile(r"/(?:Users|home)/(?!ac(?:\b|/))[\w.-]+|[a-zA-Z]:[\\/]+Users[\\/]+[\w.-]+|file://[/\w]")
PLACEHOLDER = re.compile(r"\b(?:TODO|FIXME|TBD)\b")
MAX_ISSUES = 50


def markdown_files(root: Path, docs: Path):
    """A custom docs directory can also be checked without a source checkout."""
    if (root / "pyproject.toml").is_file():
        start = root
    else:
        start = docs
    for directory, subdirs, files in os.walk(start):
        subdirs[:] = sorted(d for d in subdirs if not d.startswith(".") and d not in SKIP_DIRS)
        for name in sorted(files):
            if name.endswith(".md"):
                yield Path(directory) / name


def run_checks(docs_dir: Path, *, expected_web_digest: str = "") -> dict:
    docs = docs_dir.absolute()
    root = docs.parent.resolve()
    index = docs / "README.md"
    issues = []
    total = 0
    links = 0
    pages = set()
    indexed = set()
    anchors: dict[Path, set[str]] = {}

    def flag(file: Path, code: str, line: int = 0):
        nonlocal total
        total += 1
        if len(issues) < MAX_ISSUES:
            issues.append({"file": file.relative_to(docs.parent).as_posix(), "line": line, "code": code})

    if docs.is_symlink() or not index.is_file() or index.is_symlink():
        return {"schema": SCHEMA, "ok": False, "configError": "Missing or unsafe documentation index", "issues": []}

    for path in markdown_files(docs.parent, docs):
        if path.is_symlink():
            flag(path, "symlink")
            continue
        if path.is_relative_to(docs) and path != index:
            pages.add(path.resolve())
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            flag(path, "unreadable")
            continue
        if path == index and expected_web_digest and expected_web_digest not in text:
            flag(path, "web-digest-mismatch")
        for match in LOCAL.finditer(text):
            flag(path, "local-path", text.count("\n", 0, match.start()) + 1)
        body = CODE.sub(lambda m: "\n" * m.group().count("\n"), text)
        for number, line in enumerate(body.splitlines(), 1):
            if PLACEHOLDER.search(line):
                flag(path, "placeholder", number)
            for match in LINK.finditer(line):
                try:
                    ref = urlsplit(match.group(1))
                    if ref.scheme in {"https", "http", "mailto"}:
                        continue
                    if ref.scheme or ref.netloc or unquote(ref.path).startswith(("/", "~", "\\")):
                        flag(path, "nonportable-link", number)
                        continue
                    links += 1
                    dest = (path.parent / unquote(ref.path)).resolve() if ref.path else path.resolve()
                    if not dest.is_relative_to(root):
                        flag(path, "outside-source", number)
                    elif not dest.exists():
                        flag(path, "missing-link", number)
                    else:
                        if path == index:
                            indexed.add(dest)
                        if ref.fragment and dest.suffix == ".md":
                            if dest not in anchors:
                                headings = re.findall(r"^#{1,6} +(.+)$", dest.read_text(encoding="utf-8"), re.M)
                                anchors[dest] = {
                                    re.sub(r"[^\w -]", "", title.lower()).replace(" ", "-") for title in headings
                                }
                            if unquote(ref.fragment) not in anchors[dest]:
                                flag(path, "missing-heading", number)
                except (ValueError, OSError, RuntimeError):
                    flag(path, "invalid-link", number)

    for missing in sorted(pages - indexed):
        flag(docs.parent / missing.relative_to(root), "missing-index-entry")
    for folder in ("archive", "legacy", "planning", "evidence"):
        if (docs / folder).exists():
            flag(docs / folder, "internal-material")
    return {
        "schema": SCHEMA,
        "ok": total == 0,
        "summary": {"linksChecked": links, "readmeIndexed": len(pages & indexed), "issues": total},
        "issues": issues,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Check documentation (the default)")
    parser.add_argument("--json", action="store_true", help="Emit bounded JSON without source excerpts")
    parser.add_argument("--docs-dir", type=Path, default=DEFAULT_DOCS_DIR)
    parser.add_argument("--expected-web-digest", default="", help="Optional digest required in the documentation index")
    args = parser.parse_args(argv)
    report = run_checks(args.docs_dir, expected_web_digest=args.expected_web_digest.strip())
    if args.json:
        print(json.dumps(report, sort_keys=True))
    elif "configError" in report:
        print(report["configError"])
    else:
        for issue in report["issues"]:
            print("{file}:{line} {code}".format(**issue))
        print("Links checked {linksChecked}, pages indexed {readmeIndexed}, issues {issues}".format(**report["summary"]))
    if "configError" in report:
        return 2
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

"""Isolated acceptance fixtures. Only inert, allowlisted parameters enter a snapshot."""

import json
from pathlib import Path


def write_fixture(root: Path, variant: str = "good") -> None:
    values = json.loads(Path(__file__).with_name("fixtures.json").read_text("utf-8"))
    data = values[variant]
    root.mkdir(parents=True, exist_ok=True)
    (root / "fixture.json").write_text(json.dumps(data, sort_keys=True), encoding="utf-8")

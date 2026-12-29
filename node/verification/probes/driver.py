"""Dispatch only frozen steps against the verifier's isolated pilot application."""

from __future__ import annotations

import base64
import csv
import hashlib
import json
import math
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from .actions import parse_csv, run_project_test

ROOT = Path(__file__).resolve().parents[3]
PILOT = ROOT / "quality/acceptance/probes"
try:
    CONFIGS = json.loads((PILOT / "fixtures.json").read_text("utf-8"))
except (OSError, ValueError):
    CONFIGS = {}
CHROME = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
DRIVER = Path(__file__).with_name("browser.mjs")
ACTION_REFS = {
    "browser.open@1", "browser.menu@1", "wheel.spin@1", "wheel.session@1", "project.paging@1",
    "browser.filter@1", "browser.pages@1", "browser.download@1", "file.parseCsv@1",
}


def config_for(root: Path | None) -> dict | None:
    """Do not hand arbitrary files, instructions or source code to the browser."""
    if root is None:
        return None
    path = root / "fixture.json"
    try:
        if root.is_symlink() or path.is_symlink() or not path.is_file() or path.stat().st_size > 512:
            return None
        payload = path.read_bytes()
        return next((v for v in CONFIGS.values() if payload == json.dumps(v, sort_keys=True).encode()), None)
    except OSError:
        return None


def _playwright() -> Path | None:
    # Detached worktrees may share the project's virtualenv and installed UI tooling.
    for base in (ROOT, Path(sys.prefix).parent):
        module = base / "quality/ui/node_modules/playwright-core"
        meta = module / "package.json"
        if meta.is_file() and json.loads(meta.read_text("utf-8"))["version"] == "1.66.1":
            return module
    return None


def _browser_jobs(jobs, output_dir: Path, enabled: bool):
    unavailable = [{"reason": "BROWSER_UNAVAILABLE", "trace": []} for _ in jobs]
    if not jobs or not enabled or not CHROME.is_file():
        return unavailable
    try:
        node = shutil.which("node")
        package = _playwright()
        if not node or not package:
            return unavailable
        with tempfile.TemporaryDirectory(dir=output_dir) as temp:
            proc = subprocess.run(
                [node, str(DRIVER), str(package), str(CHROME)], cwd=temp, timeout=60,
                input=json.dumps(jobs).encode(), capture_output=True, check=False,
                env={"HOME": temp, "TMPDIR": temp, "PATH": "/usr/bin:/bin"},
            )
        if proc.returncode:
            return unavailable
        payload = json.loads(proc.stdout)
        if len(payload["results"]) != len(jobs):
            return unavailable
        return [{**result, "browserVersion": payload["version"]} for result in payload["results"]]
    except subprocess.TimeoutExpired:
        return [{"reason": "DRIVER_TIMEOUT", "trace": []} for _ in jobs]
    except (OSError, ValueError, KeyError, TypeError):
        return unavailable


def expected_pages(fixture):
    ids = fixture.get("active", fixture["rows"])
    size = fixture["pageSize"]
    return [ids[i:i + size] for i in range(0, len(ids), size)]


def _parse(trace, step):
    for download in [entry for entry in trace if "content" in entry]:
        start = time.monotonic()
        data = base64.b64decode(download.pop("content"), validate=True)
        if download["evidence"]["artifactDigest"] != "sha256:" + hashlib.sha256(data).hexdigest():
            return "FILE_DIGEST_MISMATCH"
        entry = {"id": step["id"], "evidence": {}}
        trace.append(entry)
        try:
            ids = parse_csv(data)
            entry["evidence"] = {"rows": ids, "parserReport": {"records": len(ids), "column": "id"}}
        except (csv.Error, ValueError):
            entry["evidence"] = {"parserReport": {"error": "INVALID_CSV"}}
            return "INVALID_CSV"
        finally:
            entry["durationMs"] = math.ceil((time.monotonic() - start) * 1000)
        if entry["durationMs"] > step["timeoutMs"]:
            return "STEP_TIMEOUT"
    return None


def execute(jobs, output_dir, browser):
    results = _browser_jobs(jobs, output_dir, browser)
    for job, result in zip(jobs, results, strict=True):
        if result.get("reason"):
            continue
        trace = result["trace"]
        final = job["steps"][-1]
        if final["actionRef"] == "file.parseCsv@1":
            result["reason"] = _parse(trace, final)
        if final["actionRef"] == "project.paging@1":
            last = trace[-1]
            evidence = last["evidence"]
            start = time.monotonic()
            remaining = max(1, final["timeoutMs"] - last["durationMs"])
            report = run_project_test(evidence["visibleIds"], expected_pages(job["fixture"]), remaining)
            evidence["testReport"] = report
            last["durationMs"] += math.ceil((time.monotonic() - start) * 1000)
            if report["status"] == "UNKNOWN":
                result["reason"] = report["reasonCode"]
            elif last["durationMs"] > final["timeoutMs"]:
                result["reason"] = "STEP_TIMEOUT"
    return results

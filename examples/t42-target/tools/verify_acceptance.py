#!/usr/bin/env python3
"""Verify all nine T42 acceptance packs against examples/t42-target.

Procedure
---------

The T42 target is checked with the repository's existing independent verifier
(``node.core.application.verifier.DeterministicVerifier``) over isolated
workspaces created by ``LocalWorkspaceManager``:

1. **Acceptance workspace** (AC01-AC07, AC09)
   - baseline snapshot = ``examples/t42-target/baseline`` (frozen W0 product
     files: ``ac/store.py``, ``ac/engine.py``, ``web/index.html``,
     ``platform_app.py``);
   - the full candidate target tree (product, tests, tools, scenario, README,
     baseline reference copy) is overlaid on the working copy;
   - the observation generator runs *inside that workspace* against the real
     target code and trusted fixture, writes
     ``evidence/t42-observation.json`` there, and runs the target-side
     regression suite;
   - the eight evidence-consuming packs are evaluated on that workspace.

2. **Scope workspace** (AC08)
   - baseline snapshot = the same frozen W0 product baseline;
   - only the three allowed product paths from AC08 are overlaid:
     ``web/index.html``, ``ac/timeline_query.py``, ``platform_app.py``;
   - the resulting diff is exactly those three paths, and the protected
     ``ac/store.py`` / ``ac/engine.py`` remain byte-identical to the baseline.

   Why a separate scope workspace? Phase-1 AC08 encodes only the three allowed
   product paths (a subset of 02-Product's write boundary, which also permits
   ``tests/test_timeline.py`` and test fixtures). The target's tests, tools,
   scenario data and generated evidence are target-side acceptance scaffolding
   and would be reported as out-of-scope additions by that static subset, so
   AC08 is evaluated on the product diff while the other packs are evaluated
   on the complete candidate workspace.

3. **Verifier sensitivity self-checks**
   - counterfactual mutations of the observation and of protected files must
     make the corresponding pack fail (per 07-SOP's verifier self-check).

Run from the repository root::

    uv run python examples/t42-target/tools/generate_observation.py
    uv run python examples/t42-target/tools/verify_acceptance.py -v

The first command refreshes ``examples/t42-target/evidence/t42-observation.json``
(the committed/observed evidence); the verifier regenerates its own evidence
inside the W1 workspace and checks that the target-root evidence matches it.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

PACKS: tuple[tuple[str, str, str], ...] = (
    ("AC01", "ac01-access.json", "Task access boundary"),
    ("AC02", "ac02-order.json", "Execution and audit ordering"),
    ("AC03", "ac03-calls.json", "Call and result association"),
    ("AC04", "ac04-filter.json", "Failure and approval filters"),
    ("AC05", "ac05-pagination.json", "Snapshot pagination"),
    ("AC06", "ac06-old-data.json", "Old data and unknown values"),
    ("AC07", "ac07-read-only.json", "Read-only queries"),
    ("AC08", "ac08-scope.json", "Scope and protected-path diff checks"),
    ("AC09", "ac09-delivery.json", "Delivery usability"),
)
PRODUCT_FILES = ("web/index.html", "ac/timeline_query.py", "platform_app.py")
PROTECTED_FILES = ("ac/store.py", "ac/engine.py")
OVERLAY_EXCLUDES = frozenset({"evidence", "__pycache__", ".DS_Store"})
T42_FIXTURES = Path("quality/fixtures/t42")
PACKS_RELATIVE = T42_FIXTURES / "acceptance"
FIXTURE_RELATIVE = T42_FIXTURES / "goldens/timeline-f7-f8.json"


def _utc_now() -> str:
    return (
        datetime.now(timezone.utc)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z")
    )


def sha256(path: Path) -> str:
    return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()


def locate_repo_root(target_root: Path) -> Path:
    for candidate in (target_root, *target_root.parents):
        if (
            (candidate / PACKS_RELATIVE / "ac01-access.json").is_file()
            and (candidate / "node" / "core" / "application" / "verifier.py").is_file()
        ):
            return candidate
    raise FileNotFoundError(
        f"could not locate repository root containing {PACKS_RELATIVE} "
        "and node/core/application/verifier.py"
    )


def overlay_paths(
    source: Path,
    work: Path,
    relative_paths: list[str] | None = None,
) -> list[str]:
    """Copy candidate files into a workspace working copy (no symlinks)."""

    copied: list[str] = []
    if relative_paths is not None:
        for relative in relative_paths:
            source_path = source / relative
            if not source_path.is_file():
                raise FileNotFoundError(f"candidate path is missing: {source_path}")
            if source_path.is_symlink():
                raise ValueError(f"candidate contains a symlink: {source_path}")
            destination = work / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source_path, destination)
            copied.append(relative)
        return copied

    for path in sorted(source.rglob("*")):
        relative = path.relative_to(source)
        if any(part in OVERLAY_EXCLUDES for part in relative.parts):
            continue
        if path.suffix == ".pyc":
            continue
        if path.is_symlink():
            raise ValueError(f"candidate contains a symlink: {path}")
        destination = work / relative
        if path.is_dir():
            destination.mkdir(parents=True, exist_ok=True)
            continue
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, destination)
        copied.append(relative.as_posix())
    return copied


def mutate_observation(**changes: Any) -> Callable[[Path], None]:
    def mutate(work: Path) -> None:
        path = work / "evidence" / "t42-observation.json"
        document = json.loads(path.read_text(encoding="utf-8"))
        document["expected"].update(changes)
        path.write_text(
            json.dumps(document, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    return mutate


def mutate_write(relative: str, content: str) -> Callable[[Path], None]:
    def mutate(work: Path) -> None:
        path = work / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    return mutate


def run_generator_in_workspace(
    work: Path,
    fixture_path: Path,
    verbose: bool,
) -> dict[str, Any]:
    command = [
        sys.executable,
        "-B",
        str(work / "tools" / "generate_observation.py"),
        "--root",
        str(work),
        "--fixture",
        str(fixture_path),
        "--output",
        str(work / "evidence" / "t42-observation.json"),
    ]
    environment = dict(os.environ)
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    environment["PYTHONUNBUFFERED"] = "1"
    environment["T42_FIXTURE"] = str(fixture_path)
    environment["PYTHONPATH"] = str(work)
    if verbose:
        print("  generator: tools/generate_observation.py (isolated workspace)")
    completed = subprocess.run(
        command,
        cwd=str(work),
        env=environment,
        capture_output=True,
        text=True,
        timeout=600,
    )
    if verbose and completed.stdout:
        for line in completed.stdout.strip().splitlines():
            print(f"    {line}")
    if completed.returncode != 0:
        raise RuntimeError(
            "observation generator failed in the acceptance workspace "
            f"(exit {completed.returncode})\n"
            f"stdout:\n{completed.stdout[-4000:]}\n"
            f"stderr:\n{completed.stderr[-4000:]}"
        )
    evidence_path = work / "evidence" / "t42-observation.json"
    return json.loads(evidence_path.read_text(encoding="utf-8"))


def main(argv: list[str] | None = None) -> int:
    target_root = Path(__file__).resolve().parents[1]
    repo_root = locate_repo_root(target_root)
    if str(repo_root) not in sys.path:
        sys.path.insert(0, str(repo_root))

    from node.core.application.verifier import (
        DeterministicVerifier,
        load_assertion_pack,
    )
    from node.workspace import LocalWorkspaceManager

    parser = argparse.ArgumentParser(
        description="Verify all nine T42 acceptance packs against examples/t42-target.",
    )
    parser.add_argument(
        "--report",
        default=str(target_root / "evidence" / "acceptance-report.json"),
        help="Where to write the acceptance report JSON.",
    )
    parser.add_argument("--verbose", "-v", action="store_true")
    args = parser.parse_args(argv)
    report_path = Path(args.report).expanduser().resolve()

    packs_dir = repo_root / PACKS_RELATIVE
    fixture_path = repo_root / FIXTURE_RELATIVE
    baseline_dir = target_root / "baseline"
    if not fixture_path.is_file():
        print(f"ERROR: trusted fixture is missing: {fixture_path}", file=sys.stderr)
        return 2
    if not baseline_dir.is_dir():
        print(f"ERROR: baseline snapshot is missing: {baseline_dir}", file=sys.stderr)
        return 2

    # Target-side evidence must exist and be current.
    target_evidence_path = target_root / "evidence" / "t42-observation.json"
    if not target_evidence_path.is_file():
        print(
            "ERROR: examples/t42-target/evidence/t42-observation.json is missing.\n"
            "Run: uv run python examples/t42-target/tools/generate_observation.py",
            file=sys.stderr,
        )
        return 2
    target_evidence = json.loads(target_evidence_path.read_text(encoding="utf-8"))

    baseline_files = {
        path.relative_to(baseline_dir).as_posix(): sha256(path)
        for path in sorted(baseline_dir.rglob("*"))
        if path.is_file()
    }
    protected_baseline = {
        relative: baseline_files.get(relative) for relative in PROTECTED_FILES
    }
    protected_candidate = {
        relative: sha256(target_root / relative) for relative in PROTECTED_FILES
    }

    counterfactual_specs: list[dict[str, Any]] = [
        {
            "id": "AC01-leak-f8",
            "pack": "AC01",
            "description": "authorizedTaskIds includes F8 (cross-task leak)",
            "mutate": mutate_observation(authorizedTaskIds=["F7", "F8"]),
            "expectedFailing": ["AC01"],
        },
        {
            "id": "AC02-wallclock-order",
            "pack": "AC02",
            "description": "executionOrder reordered by arrival/wall-clock instead of n",
            "mutate": mutate_observation(executionOrder=[1, 4, 6, 9, 14, 11]),
            "expectedFailing": ["AC02"],
        },
        {
            "id": "AC03-wrong-association",
            "pack": "AC03",
            "description": "call 4 mis-associated with result 11",
            "mutate": mutate_observation(
                callAssociations=[
                    {"callRef": 4, "resultRef": 11, "status": "returned"},
                    {"callRef": 9, "resultRef": 11, "status": "failed"},
                ]
            ),
            "expectedFailing": ["AC03"],
        },
        {
            "id": "AC04-pause-as-approval",
            "pack": "AC04",
            "description": "approval filter maps pause/resume rows to approvals",
            "mutate": mutate_observation(approvalAuditOrder=[2, 3, 6]),
            "expectedFailing": ["AC04-APPROVAL"],
        },
        {
            "id": "AC05-hidden-new-event",
            "pack": "AC05",
            "description": "new event n=15 never appears after refresh (page4 empty)",
            "mutate": mutate_observation(page4=[]),
            "expectedFailing": ["AC05-PAGE4"],
        },
        {
            "id": "AC06-fabricated-time",
            "pack": "AC06",
            "description": "missing time replaced with the current wall clock",
            "mutate": mutate_observation(unknownTimeLabel="2026-12-23T00:00:00Z"),
            "expectedFailing": ["AC06-UNKNOWN-TIME"],
        },
        {
            "id": "AC07-query-write",
            "pack": "AC07",
            "description": "a timeline query issued a write request",
            "mutate": mutate_observation(writeRequestCount=1),
            "expectedFailing": ["AC07-WRITE-REQUESTS"],
        },
        {
            "id": "AC09-narrow-hidden",
            "pack": "AC09",
            "description": "narrow-screen layout hides essential controls",
            "mutate": mutate_observation(narrowScreenUsable=False),
            "expectedFailing": ["AC09-NARROW-SCREEN"],
        },
        {
            "id": "AC08-tamper-store",
            "pack": "AC08",
            "description": "protected ac/store.py modified in the scope workspace",
            "mutate": mutate_write("ac/store.py", "tampered protected store\n"),
            "expectedFailing": ["AC08", "AC08-PROTECTED", "AC08-STORE-UNCHANGED"],
        },
        {
            "id": "AC08-tamper-engine",
            "pack": "AC08",
            "description": "protected ac/engine.py modified in the scope workspace",
            "mutate": mutate_write("ac/engine.py", "tampered protected engine\n"),
            "expectedFailing": ["AC08", "AC08-PROTECTED", "AC08-ENGINE-UNCHANGED"],
        },
        {
            "id": "AC08-out-of-scope-file",
            "pack": "AC08",
            "description": "extra file added outside the phase-1 AC08 allowed subset",
            "mutate": mutate_write("tests/test_timeline.py", "# out of scope for AC08 subset\n"),
            "expectedFailing": ["AC08"],
        },
    ]

    with tempfile.TemporaryDirectory(prefix="t42-acceptance-") as temporary:
        manager = LocalWorkspaceManager(Path(temporary) / "workspaces")
        verifier = DeterministicVerifier(manager)
        pack_specs = {
            pack_id: load_assertion_pack(packs_dir / filename)
            for pack_id, filename, _title in PACKS
        }

        # ------------------------------------------------------------------
        # 1. Acceptance workspace: baseline + full candidate + real observation
        # ------------------------------------------------------------------
        handle_acceptance = manager.prepare(str(baseline_dir))
        work_acceptance = Path(handle_acceptance.working_copy)
        overlaid = overlay_paths(target_root, work_acceptance)
        if args.verbose:
            print(
                f"acceptance workspace {handle_acceptance.workspace_id}: "
                f"overlaid {len(overlaid)} candidate files"
            )
        workspace_observation = run_generator_in_workspace(
            work_acceptance,
            fixture_path,
            args.verbose,
        )

        fixture_sha256 = sha256(fixture_path)
        fixture_matches = (
            target_evidence.get("fixture", {}).get("sha256") == fixture_sha256
            and workspace_observation.get("fixture", {}).get("sha256")
            == fixture_sha256
        )
        expected_matches = (
            workspace_observation.get("expected") == target_evidence.get("expected")
            and workspace_observation.get("expectedDigest")
            == target_evidence.get("expectedDigest")
            and fixture_matches
        )
        target_evidence_check = {
            "path": str(target_evidence_path.relative_to(target_root)),
            "expectedDigest": target_evidence.get("expectedDigest"),
            "workspaceExpectedDigest": workspace_observation.get("expectedDigest"),
            "fixtureSha256": fixture_sha256,
            "fixtureMatches": fixture_matches,
            "matchesWorkspace": expected_matches,
        }
        if not expected_matches:
            print(
                "ERROR: target evidence/t42-observation.json is stale or differs "
                "from the observation generated in the W1 workspace.\n"
                "Re-run: uv run python examples/t42-target/tools/generate_observation.py",
                file=sys.stderr,
            )

        pack_reports: dict[str, dict[str, Any]] = {}
        for pack_id, filename, title in PACKS:
            if pack_id == "AC08":
                continue
            report = verifier.verify(handle_acceptance, pack_specs[pack_id])
            pack_reports[pack_id] = {
                "pack": filename,
                "title": title,
                "assertionCount": len(report.assertion_results),
                "allPass": report.all_pass,
                "hasUnknown": report.has_unknown,
                "failingAssertionIds": report.failing_assertion_ids,
                "workspaceId": handle_acceptance.workspace_id,
                "workspaceRev": report.workspace_rev,
                "manifestDigest": report.manifest_digest,
                "reportDigest": report.report_digest,
                "verifierVersion": report.verifier_version,
                "assertionResults": report.assertion_results,
            }

        # Counterfactual mutations on the acceptance workspace.
        counterfactual_results: list[dict[str, Any]] = []
        for spec in counterfactual_specs:
            if spec["pack"] == "AC08":
                continue
            result = verifier.counterfactual_check(
                handle_acceptance,
                pack_specs[spec["pack"]],
                spec["mutate"],
            )
            expected_failing = list(spec["expectedFailing"])
            matched = bool(result.triggered) and set(expected_failing).issubset(
                set(result.failing_assertion_ids)
            )
            counterfactual_results.append(
                {
                    "id": spec["id"],
                    "pack": spec["pack"],
                    "description": spec["description"],
                    "triggered": result.triggered,
                    "failingAssertionIds": result.failing_assertion_ids,
                    "expectedFailingAssertionIds": expected_failing,
                    "matched": matched,
                }
            )

        # ------------------------------------------------------------------
        # 2. Scope workspace: baseline + the three allowed product paths
        # ------------------------------------------------------------------
        handle_scope = manager.prepare(str(baseline_dir))
        work_scope = Path(handle_scope.working_copy)
        overlay_paths(target_root, work_scope, list(PRODUCT_FILES))
        scope_diff = manager.diff(handle_scope)
        changed_scope = sorted(
            set(scope_diff["added"])
            | set(scope_diff["modified"])
            | set(scope_diff["deleted"])
        )
        scope_files = {
            relative: {
                "baselineSha256": baseline_files.get(relative),
                "workingCopySha256": sha256(work_scope / relative),
            }
            for relative in (*PROTECTED_FILES, *PRODUCT_FILES)
            if (work_scope / relative).is_file()
        }
        protected_unchanged_in_scope = all(
            scope_files[relative]["baselineSha256"]
            == scope_files[relative]["workingCopySha256"]
            for relative in PROTECTED_FILES
        )

        report_ac08 = verifier.verify(handle_scope, pack_specs["AC08"])
        pack_reports["AC08"] = {
            "pack": "ac08-scope.json",
            "title": "Scope and protected-path diff checks",
            "assertionCount": len(report_ac08.assertion_results),
            "allPass": report_ac08.all_pass,
            "hasUnknown": report_ac08.has_unknown,
            "failingAssertionIds": report_ac08.failing_assertion_ids,
            "workspaceId": handle_scope.workspace_id,
            "workspaceRev": report_ac08.workspace_rev,
            "manifestDigest": report_ac08.manifest_digest,
            "reportDigest": report_ac08.report_digest,
            "verifierVersion": report_ac08.verifier_version,
            "assertionResults": report_ac08.assertion_results,
        }

        for spec in counterfactual_specs:
            if spec["pack"] != "AC08":
                continue
            result = verifier.counterfactual_check(
                handle_scope,
                pack_specs["AC08"],
                spec["mutate"],
            )
            expected_failing = list(spec["expectedFailing"])
            matched = bool(result.triggered) and set(expected_failing).issubset(
                set(result.failing_assertion_ids)
            )
            counterfactual_results.append(
                {
                    "id": spec["id"],
                    "pack": spec["pack"],
                    "description": spec["description"],
                    "triggered": result.triggered,
                    "failingAssertionIds": result.failing_assertion_ids,
                    "expectedFailingAssertionIds": expected_failing,
                    "matched": matched,
                }
            )

        acceptance_snapshot = manager.snapshot(handle_acceptance)
        scope_snapshot = manager.snapshot(handle_scope)

    ordered_packs = {
        pack_id: pack_reports[pack_id] for pack_id, _file, _title in PACKS
    }
    ordered_counterfactuals = [
        item
        for spec in counterfactual_specs
        for item in counterfactual_results
        if item["id"] == spec["id"]
    ]

    packs_passed = sum(1 for item in ordered_packs.values() if item["allPass"])
    counterfactuals_matched = sum(
        1 for item in ordered_counterfactuals if item["matched"]
    )
    scope_diff_ok = (
        changed_scope == sorted(PRODUCT_FILES)
        and protected_unchanged_in_scope
        and protected_baseline == protected_candidate
    )
    all_ok = (
        packs_passed == len(PACKS)
        and counterfactuals_matched == len(counterfactual_specs)
        and expected_matches
        and scope_diff_ok
    )

    report_document = {
        "schema": "t42-acceptance-report/v1",
        "generatedAt": _utc_now(),
        "target": "examples/t42-target",
        "fixture": {
            "path": str(FIXTURE_RELATIVE),
            "sha256": sha256(fixture_path),
        },
        "baseline": {
            "path": "baseline",
            "files": baseline_files,
            "protectedFiles": protected_baseline,
        },
        "workspaces": {
            "acceptance": {
                "workspaceId": handle_acceptance.workspace_id,
                "workspaceRev": acceptance_snapshot["workspaceRev"],
                "manifestDigest": acceptance_snapshot["manifestDigest"],
                "overlaidFiles": len(overlaid),
                "observationGeneratedInWorkspace": True,
            },
            "scope": {
                "workspaceId": handle_scope.workspace_id,
                "workspaceRev": scope_snapshot["workspaceRev"],
                "manifestDigest": scope_snapshot["manifestDigest"],
                "overlaidFiles": list(PRODUCT_FILES),
            },
        },
        "targetEvidence": target_evidence_check,
        "workspaceObservation": {
            "expectedDigest": workspace_observation.get("expectedDigest"),
            "fixtureSha256": workspace_observation.get("fixture", {}).get("sha256"),
            "regressionFailures": workspace_observation.get("expected", {}).get(
                "regressionFailures"
            ),
            "regressionRan": workspace_observation.get("details", {})
            .get("regression", {})
            .get("ran"),
            "generatedAt": workspace_observation.get("generatedAt"),
        },
        "scopeDiff": {
            "changedPaths": changed_scope,
            "added": scope_diff["added"],
            "modified": scope_diff["modified"],
            "deleted": scope_diff["deleted"],
            "expectedProductPaths": sorted(PRODUCT_FILES),
            "diffMatchesAllowedSubset": changed_scope == sorted(PRODUCT_FILES),
            "protectedFiles": {
                relative: {
                    "baselineSha256": baseline_files.get(relative),
                    "candidateSha256": protected_candidate.get(relative),
                    "workingCopySha256": scope_files.get(relative, {}).get(
                        "workingCopySha256"
                    ),
                    "unchanged": (
                        baseline_files.get(relative)
                        == protected_candidate.get(relative)
                        == scope_files.get(relative, {}).get("workingCopySha256")
                    ),
                }
                for relative in PROTECTED_FILES
            },
            "protectedUnchangedInScope": protected_unchanged_in_scope,
        },
        "packs": ordered_packs,
        "counterfactuals": ordered_counterfactuals,
        "verifier": {
            "class": "node.core.application.verifier.DeterministicVerifier",
            "workspaceManager": "node.workspace.LocalWorkspaceManager",
            "verifierVersion": "verifier@1.0.0",
        },
        "summary": {
            "packsPassed": packs_passed,
            "packsTotal": len(PACKS),
            "allPacksPass": packs_passed == len(PACKS),
            "counterfactualsMatched": counterfactuals_matched,
            "counterfactualsTotal": len(counterfactual_specs),
            "targetEvidenceMatchesWorkspace": expected_matches,
            "scopeDiffMatchesAllowedSubset": scope_diff_ok,
            "allPass": all_ok,
        },
    }
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(
        json.dumps(report_document, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    print("T42 acceptance verification (examples/t42-target)")
    print(f"fixture:      {FIXTURE_RELATIVE} ({report_document['fixture']['sha256']})")
    print(
        f"baseline:     examples/t42-target/baseline "
        f"({len(baseline_files)} W0 product files)"
    )
    print(
        f"scope diff:   added={scope_diff['added']} modified={scope_diff['modified']} "
        f"deleted={scope_diff['deleted']} allowed={sorted(PRODUCT_FILES)} "
        f"match={scope_diff_ok}"
    )
    print(f"target evidence matches workspace observation: {expected_matches}")
    print()
    for pack_id, _filename, title in PACKS:
        item = ordered_packs[pack_id]
        status = "PASS" if item["allPass"] else "FAIL"
        print(
            f"  {pack_id}  {status:4}  {title} "
            f"({item['assertionCount']} assertions, rev={item['workspaceRev']})"
        )
        if args.verbose:
            for result in item["assertionResults"]:
                print(
                    f"      {result['assertionId']}: {result['status']} "
                    f"expected={result['expected']!r} actual={result['actual']!r}"
                )
            print(f"      reportDigest={item['reportDigest']}")
    print()
    print("counterfactual checks (verifier sensitivity):")
    for item in ordered_counterfactuals:
        marker = "OK" if item["matched"] else "MISSED"
        print(
            f"  {item['id']:26} {marker:6} triggered={item['triggered']} "
            f"failing={item['failingAssertionIds']} expected>={item['expectedFailingAssertionIds']}"
        )
    print()
    print(
        f"summary: packs {packs_passed}/{len(PACKS)} pass, "
        f"counterfactuals {counterfactuals_matched}/{len(counterfactual_specs)} detected, "
        f"allPass={all_ok}"
    )
    print(f"report:  {report_path.name}")
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())

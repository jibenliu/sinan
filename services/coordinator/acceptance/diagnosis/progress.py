"""Compare complete attempts within one frozen contract, never carry over PASS."""

from __future__ import annotations

from unicodedata import normalize

from .reports import fingerprint, key, required


def _outcomes(report):
    rows = required(report)
    passed = {key(row) for row in rows if row["status"] == "PASS"}
    failed = {fingerprint(row): row["criterionId"] for row in rows if row["status"] == "FAIL"}
    return passed, failed


def progress(report, history):
    """Return a stop reason and the longest current failure streak in corrections."""
    if not report.get("candidateDigest"):
        return "MISSING_CANDIDATE", 0
    if any(old.get(field) != report.get(field) for old in history
           for field in ("contractDigest", "baselineDigest", "goalVersion")):
        return "CONTRACT_CHANGED", 0
    # A recovered environment is allowed to produce the first result on the
    # same sealed artifact. A new writable copy with identical content is not.
    same = [old for old in history if old["candidateDigest"] == report["candidateDigest"]]
    if same and (history[-1]["candidateDigest"] != report["candidateDigest"] or any(
            old.get("artifactRef") != report.get("artifactRef") for old in same)):
        return "REPEATED_CANDIDATE", 0
    if any(old["outcome"] == "FAIL" for old in same):
        return "UNRESOLVED_CANDIDATE_FAILURE", 0
    if any(old["outcome"] == "PASS" for old in same):
        return "REPEATED_CANDIDATE", 0

    current, pending = _outcomes(report)
    failed_keys = {key(row) for row in required(report) if row["status"] == "FAIL"}
    streak = 0
    seen = {report["candidateDigest"]}
    for old in reversed(history):
        passed, failures = _outcomes(old)
        if failed_keys & passed:
            return "NEW_REGRESSION", streak
        digest = old["candidateDigest"]
        if digest in seen or old["outcome"] == "UNKNOWN":
            continue
        seen.add(digest)
        improved = {row["criterionId"] for row in required(old)
                    if row["status"] == "FAIL" and key(row) in current}
        pending = {sig: parent for sig, parent in pending.items() if sig in failures and parent not in improved}
        if pending:
            streak += 1
        current = passed
    return ("NO_PROGRESS" if streak >= 2 else None), streak


def _facts(report):
    """Attempt-local IDs cannot turn identical observations into new facts."""
    failed = {key(row) for row in required(report) if row["status"] == "FAIL"}
    entries = {e["evidenceId"]: e for e in report["evidence"]}
    facts = {}
    positions = {}
    for step in report["methodTrace"]:
        if step["workspaceRev"] != "W1" or key(step) not in failed:
            continue
        for ref in step.get("evidenceIds", []):
            if ref in entries:
                source = (key(step), entries[ref]["kind"])
                # Multiple exports of the same bytes from different pages are distinct facts.
                positions[source] = positions.get(source, 0) + 1
                facts[ref] = (source, positions[source], entries[ref].get("digest"))
    return facts


def _method(text):
    return " ".join(normalize("NFKC", text).casefold().split())


def check_proposal(proposal, report, failures, history, previous):
    if not proposal:
        return "NO_NEW_EVIDENCE"
    if not isinstance(proposal, dict) or set(proposal) != {
        "method", "expectedImprovement", "evidenceIds", "expectedCost",
    }:
        return "INVALID_PROPOSAL"
    refs = proposal["evidenceIds"]
    allowed = {ref for failure in failures for ref in failure["evidenceIds"]}
    if (not isinstance(refs, list) or not refs or len(refs) > len(allowed)
            or any(not isinstance(ref, str) or ref not in allowed for ref in refs)
            or len(set(refs)) != len(refs)):
        return "NO_NEW_EVIDENCE"
    for field in ("method", "expectedImprovement"):
        text = proposal[field]
        if not isinstance(text, str) or not 1 <= len(text) <= 512 or not _method(text):
            return "UNVERIFIABLE_METHOD"
    if any(_method(proposal["method"]) == _method(p["method"]) for p in previous):
        return "REPEATED_METHOD"
    facts = _facts(report)
    old_facts = {fact for old in history for fact in _facts(old).values()}
    if all(facts[ref] in old_facts for ref in refs):
        return "NO_NEW_EVIDENCE"
    return None

"""Evidence limits and safe presentation, independent of the worker's labels."""
from __future__ import annotations

import re

from ..service.types import ServiceError
from ..sops import canonical_json
from .boundary import loads

TASK_BYTES = 128 * 1024 * 1024
_SECRET = re.compile(
    r"""(?:authorization|cookie|api[-_ ]?key|password|passwd|access[-_ ]?token|secret|密钥|密码)["']?\s*[:=：]"""
    r"|bearer\s+\S+|-----BEGIN (?:\w+ )?PRIVATE KEY-----", re.IGNORECASE,
)


def _check_text(value):
    if isinstance(value, str):
        return bool(_SECRET.search(value))
    if isinstance(value, list):
        return any(map(_check_text, value))
    if isinstance(value, dict):
        return any(_check_text(k) or _check_text(v) for k, v in value.items())
    return False


def protect(conn, task_id, report):
    """Handle an admitted report before storing it or emitting any downstream payload."""
    for item in report["evidence"]:
        if item.get("availability") == "EXPIRED":
            item.pop("preview", None)
        elif _check_text(item.get("preview")):
            item.update(redaction="REDACTED", preview="[已隐藏敏感预览]")
            if "SENSITIVE_MATERIAL" not in report["blockers"]:
                report["blockers"].append("SENSITIVE_MATERIAL")
    # A raw value in a structured observation cannot be safely replaced with
    # a sentinel and subsequently used for comparison or machine feedback.
    if _check_text(report):
        raise ServiceError("SENSITIVE_MATERIAL", "提交前请脱敏观察值", status=422)
    used = sum(item["byteSize"] or 0 for item in report["evidence"] if "byteSize" in item)
    for row in conn.execute(
        """SELECT v.report_json FROM verification_attempts v
           JOIN acceptance_contracts c ON v.contract_id=c.contract_id
           WHERE c.task_id=? AND v.state='CLOSED'""", (task_id,),
    ):
        used += sum(item.get("byteSize") or 0 for item in loads(row["report_json"])["evidence"])
    if used > TASK_BYTES:
        report["blockers"].append("TASK_EVIDENCE_BUDGET_EXCEEDED")
    if report["blockers"]:
        report["eligible"] = False


def check_report_size(report):
    if len(canonical_json(report).encode()) > 512 * 1024:
        raise ServiceError("REPORT_TOO_LARGE", "报告超过 512 KiB", status=413)

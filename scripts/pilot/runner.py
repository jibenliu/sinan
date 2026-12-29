"""Readiness checks, report rendering and CLI entry point for pilot_check.

PilotRunner performs the read-only GET checks (health, Scenario Pack catalog,
project nodes, project overview and optional web reachability); this module
also renders the JSON/human reports and implements ``main``.
"""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Mapping, Sequence, TextIO
from urllib.parse import quote

from .config import (
    ConfigError,
    Options,
    SCHEMA_VERSION,
    TOOL,
    USER_AGENT,
    build_parser,
    resolve_options,
)
from .http import HttpResponse, _error_summary, _guidance_for_status, _http_get
from .validate import _overview_warnings, validate_overview_shape


@dataclass
class Check:
    id: str
    name: str
    required: bool
    status: str = "skipped"
    http_status: int | None = None
    message: str = ""
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "required": self.required,
            "status": self.status,
            "httpStatus": self.http_status,
            "message": self.message,
            "details": self.details,
        }


def _make_failure(
    *,
    check_id: str,
    name: str,
    required: bool,
    response: HttpResponse,
    options: Options,
) -> Check:
    body = response.json_body
    if response.network_error:
        message = _error_summary(response)
    elif response.status is not None and response.status != 200:
        message = _error_summary(response)
    elif response.json_error:
        message = f"HTTP 200 but {response.json_error}"
    else:
        message = "unexpected response"
    guidance = _guidance_for_status(response.status, body, options, check=check_id)
    return Check(
        id=check_id,
        name=name,
        required=required,
        status="fail",
        http_status=response.status,
        message=f"{message}; {guidance}",
    )


class PilotRunner:
    def __init__(self, options: Options) -> None:
        self.options = options
        self.headers = options.identity_headers()
        self.checks: list[Check] = []
        self.warnings: list[str] = []
        self.overview: dict[str, Any] | None = None
        self.coordinator_unreachable = False

    def _add(self, check: Check) -> Check:
        self.checks.append(check)
        return check

    def _coordinator_get(self, path: str) -> HttpResponse:
        return _http_get(
            self.options.coordinator,
            path,
            self.headers,
            self.options.timeout,
        )

    def check_health(self) -> Check:
        name = "coordinator health"
        response = self._coordinator_get("/v1/health")
        if response.network_error or response.status != 200:
            if response.network_error:
                self.coordinator_unreachable = True
            guidance = _guidance_for_status(
                response.status,
                response.json_body,
                self.options,
                check="health",
            )
            return self._add(
                Check(
                    id="coordinator_health",
                    name=name,
                    required=True,
                    status="fail",
                    http_status=response.status,
                    message=f"{_error_summary(response)}; {guidance}",
                )
            )
        body = response.json_body
        if not isinstance(body, dict) or body.get("status") != "ok":
            return self._add(
                Check(
                    id="coordinator_health",
                    name=name,
                    required=True,
                    status="fail",
                    http_status=200,
                    message=(
                        "health response did not contain status=ok; "
                        "check that --coordinator points at the coordinator API"
                    ),
                )
            )
        return self._add(
            Check(
                id="coordinator_health",
                name=name,
                required=True,
                status="pass",
                http_status=200,
                message="HTTP 200 status=ok",
            )
        )

    def check_scenario_packs(self) -> Check:
        name = "Scenario Pack catalog"
        if self.coordinator_unreachable:
            return self._add(
                Check(
                    id="scenario_packs",
                    name=name,
                    required=True,
                    status="fail",
                    message="not run: coordinator unreachable",
                )
            )
        response = self._coordinator_get("/v1/scenario-packs")
        if response.network_error or response.status != 200:
            return self._add(
                _make_failure(
                    check_id="scenario_packs",
                    name=name,
                    required=True,
                    response=response,
                    options=self.options,
                )
            )
        body = response.json_body
        packs = body.get("packs") if isinstance(body, dict) else None
        if not isinstance(packs, list):
            return self._add(
                Check(
                    id="scenario_packs",
                    name=name,
                    required=True,
                    status="fail",
                    http_status=200,
                    message=(
                        "catalog response missing packs[]; check coordinator "
                        "version/Scenario Pack support"
                    ),
                )
            )
        pack_ids = [
            str(item.get("id"))
            for item in packs
            if isinstance(item, dict) and item.get("id")
        ]
        maker_checker_pack_ids = sorted(
            str(item.get("id"))
            for item in packs
            if isinstance(item, dict)
            and item.get("id")
            and isinstance(item.get("approvalPolicy"), dict)
            and item["approvalPolicy"].get("makerChecker") is True
        )
        if not packs:
            return self._add(
                Check(
                    id="scenario_packs",
                    name=name,
                    required=True,
                    status="fail",
                    http_status=200,
                    message="catalog returned 0 packs; built-in packs are not loaded",
                    details={"count": 0, "packIds": []},
                )
            )
        if self.options.dev and maker_checker_pack_ids:
            self._add(
                Check(
                    id="identity_posture",
                    name="dev identity vs maker-checker",
                    required=True,
                    status="fail",
                    http_status=200,
                    message=(
                        "dev identity (--dev / X-Actor) cannot evaluate "
                        "maker-checker packs: "
                        + ", ".join(maker_checker_pack_ids)
                        + "; use trusted-header/OIDC identity (omit --dev) or "
                        "remove these packs"
                    ),
                    details={
                        "identityMode": "dev",
                        "makerCheckerPackIds": maker_checker_pack_ids,
                    },
                )
            )
        return self._add(
            Check(
                id="scenario_packs",
                name=name,
                required=True,
                status="pass",
                http_status=200,
                message=f"{len(packs)} pack(s): " + ", ".join(pack_ids),
                details={"count": len(packs), "packIds": pack_ids},
            )
        )

    def check_project_nodes(self) -> Check:
        name = "project nodes online"
        if self.coordinator_unreachable:
            return self._add(
                Check(
                    id="project_nodes",
                    name=name,
                    required=True,
                    status="fail",
                    message="not run: coordinator unreachable",
                )
            )
        path = f"/v1/projects/{quote(self.options.project, safe='')}/nodes"
        response = self._coordinator_get(path)
        if response.network_error or response.status != 200:
            return self._add(
                _make_failure(
                    check_id="project_nodes",
                    name=name,
                    required=True,
                    response=response,
                    options=self.options,
                )
            )
        body = response.json_body
        nodes = body.get("nodes") if isinstance(body, dict) else None
        if not isinstance(nodes, list):
            return self._add(
                Check(
                    id="project_nodes",
                    name=name,
                    required=True,
                    status="fail",
                    http_status=200,
                    message="nodes response missing nodes[]",
                )
            )
        online = 0
        offline = 0
        node_summaries: list[dict[str, Any]] = []
        for item in nodes:
            if not isinstance(item, dict):
                continue
            is_online = bool(item.get("online"))
            if is_online:
                online += 1
            else:
                offline += 1
            environment = item.get("environment")
            harness = (
                environment.get("harness")
                if isinstance(environment, dict)
                else item.get("harness")
            )
            node_summaries.append(
                {
                    "nodeId": item.get("nodeId"),
                    "online": is_online,
                    "lastSeen": item.get("lastSeen"),
                    "harness": harness,
                }
            )
        total = len(node_summaries)
        details = {
            "total": total,
            "online": online,
            "offline": offline,
            "nodes": node_summaries[:64],
        }
        if total == 0:
            return self._add(
                Check(
                    id="project_nodes",
                    name=name,
                    required=True,
                    status="fail",
                    http_status=200,
                    message=(
                        f"no nodes registered for project {self.options.project!r}; "
                        "start node-runner/host-node, check AC_NODE_ID/token and "
                        "project registration"
                    ),
                    details=details,
                )
            )
        if online == 0:
            return self._add(
                Check(
                    id="project_nodes",
                    name=name,
                    required=True,
                    status="fail",
                    http_status=200,
                    message=(
                        f"0 of {total} node(s) online for project "
                        f"{self.options.project!r}; start/check the node runner, "
                        "node token and heartbeat"
                    ),
                    details=details,
                )
            )
        if offline:
            self.warnings.append(f"{offline} node(s) offline at snapshot")
        return self._add(
            Check(
                id="project_nodes",
                name=name,
                required=True,
                status="pass",
                http_status=200,
                message=f"{online} online / {total} total",
                details=details,
            )
        )

    def check_overview(self) -> Check:
        name = "project overview"
        if self.coordinator_unreachable:
            return self._add(
                Check(
                    id="project_overview",
                    name=name,
                    required=True,
                    status="fail",
                    message="not run: coordinator unreachable",
                )
            )
        path = f"/v1/projects/{quote(self.options.project, safe='')}/overview"
        response = self._coordinator_get(path)
        if response.network_error or response.status != 200:
            return self._add(
                _make_failure(
                    check_id="project_overview",
                    name=name,
                    required=True,
                    response=response,
                    options=self.options,
                )
            )
        if response.json_error:
            return self._add(
                Check(
                    id="project_overview",
                    name=name,
                    required=True,
                    status="fail",
                    http_status=200,
                    message=f"HTTP 200 but {response.json_error}",
                )
            )
        errors, summary = validate_overview_shape(
            response.json_body, self.options.project
        )
        if errors:
            preview = "; ".join(errors[:4])
            return self._add(
                Check(
                    id="project_overview",
                    name=name,
                    required=True,
                    status="fail",
                    http_status=200,
                    message=(
                        f"overview schema mismatch: {preview}; upgrade the "
                        "coordinator or check that --coordinator points at the "
                        "pilot coordinator"
                    ),
                )
            )
        self.overview = response.json_body
        self.warnings.extend(_overview_warnings(summary))
        tasks = summary["tasks"]
        approvals = summary["approvals"]
        queue = summary["queue"]
        nodes = summary["nodes"]
        evidence = summary["evidence"]
        notifications = summary["notifications"]
        message = (
            f"tasks: {tasks['total']} total; approvals: {approvals['pending']} pending "
            f"({approvals['pendingMakerChecker']} maker-checker); "
            f"queue: {queue['length']}/{queue['projectPendingApprovals']} actionable; "
            f"nodes: {nodes['online']}/{nodes['total']} online; "
            f"evidence: {evidence['contextManifests']} manifests, "
            f"{evidence['evidenceBundles']} bundles; "
            f"notifications: {notifications['total']} total"
        )
        details = {
            "generatedAt": summary["generatedAt"],
            "access": summary["access"],
            "tasks": summary["tasks"],
            "approvals": summary["approvals"],
            "queue": summary["queue"],
            "nodes": summary["nodes"],
            "controls": summary["controls"],
            "notifications": summary["notifications"],
            "evidence": summary["evidence"],
            "audit": summary["audit"],
        }
        return self._add(
            Check(
                id="project_overview",
                name=name,
                required=True,
                status="pass",
                http_status=200,
                message=message,
                details=details,
            )
        )

    def check_web(self) -> Check:
        name = "web reachability"
        web = self.options.web
        if not web:
            return self._add(
                Check(
                    id="web_reachability",
                    name=name,
                    required=False,
                    status="skipped",
                    message="not requested (pass --web URL to check /healthz or /)",
                )
            )
        headers = {"Accept": "*/*", "User-Agent": USER_AGENT}
        last: HttpResponse | None = None
        used_path = "/healthz"
        for path in ("/healthz", "/"):
            response = _http_get(web, path, headers, self.options.timeout)
            last = response
            used_path = path
            if response.network_error:
                break
            status = response.status or 0
            if 200 <= status < 400 or status in (401, 403):
                note = ""
                if status in (401, 403):
                    note = " (auth-gated; verify browser login separately)"
                elif 300 <= status < 400:
                    note = " (redirect; likely sign-in)"
                return self._add(
                    Check(
                        id="web_reachability",
                        name=name,
                        required=True,
                        status="pass",
                        http_status=status,
                        message=f"GET {path} -> HTTP {status}{note}",
                        details={"url": web, "path": path, "status": status},
                    )
                )
            if path == "/healthz" and status in (404, 405):
                continue
            break
        assert last is not None
        if last.network_error:
            message = (
                "web unreachable: "
                + ("request timed out" if last.network_error == "timeout" else "network error")
            )
        else:
            message = f"web returned unexpected HTTP {last.status} on {used_path}"
        return self._add(
            Check(
                id="web_reachability",
                name=name,
                required=True,
                status="fail",
                http_status=last.status,
                message=(
                    f"{message}; check --web URL is the browser-facing web "
                    "endpoint and that it is running/reachable"
                ),
                details={"url": web, "path": used_path, "status": last.status},
            )
        )

    def run(self) -> dict[str, Any]:
        self.check_health()
        self.check_scenario_packs()
        self.check_project_nodes()
        self.check_overview()
        self.check_web()
        self.warnings = list(dict.fromkeys(self.warnings))
        passed = sum(1 for check in self.checks if check.status == "pass")
        failed = sum(1 for check in self.checks if check.status == "fail")
        skipped = sum(1 for check in self.checks if check.status == "skipped")
        ready = failed == 0
        return {
            "schemaVersion": SCHEMA_VERSION,
            "tool": TOOL,
            "generatedAt": _utc_now(),
            "project": self.options.project,
            "coordinator": self.options.coordinator,
            "web": self.options.web,
            "identity": self.options.identity_report(),
            "checks": [check.to_dict() for check in self.checks],
            "warnings": self.warnings,
            "summary": {
                "ready": ready,
                "passed": passed,
                "failed": failed,
                "skipped": skipped,
                "warnings": len(self.warnings),
                "exitCode": 0 if ready else 2,
            },
            "overview": self.overview,
        }


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _human_report(report: dict[str, Any], options: Options) -> str:
    lines: list[str] = []
    lines.append("Sinan pilot readiness check")
    lines.append(f"  project: {report['project']}")
    lines.append(f"  coordinator: {report['coordinator']}")
    identity = report["identity"]
    if options.dev:
        actor_text = identity.get("actor") or "(no actor)"
        lines.append(f"  identity: dev X-Actor={actor_text}")
    else:
        actor_text = identity.get("actor") or "(no actor)"
        projects_text = ",".join(identity.get("projects") or []) or "(none)"
        roles_text = ",".join(identity.get("roles") or []) or "(none)"
        lines.append(
            "  identity: trusted "
            f"subject={actor_text} projects={projects_text} roles={roles_text}"
            + (" + bearer token" if identity.get("tokenConfigured") else "")
        )
    lines.append(f"  web check: {report['web'] or '(not requested)'}")
    lines.append("")
    for check in report["checks"]:
        status = "SKIP" if check["status"] == "skipped" else check["status"].upper()
        required = "required" if check["required"] else "optional"
        lines.append(
            f"[{status}] {check['name']} ({required}): {check['message']}"
        )
        if check["status"] == "pass" and check["id"] == "project_overview":
            details = check.get("details") or {}
            approvals = details.get("approvals") or {}
            tasks = details.get("tasks") or {}
            queue = details.get("queue") or {}
            nodes = details.get("nodes") or {}
            controls = details.get("controls") or {}
            evidence = details.get("evidence") or {}
            notifications = details.get("notifications") or {}
            lines.append(
                "       snapshot: "
                f"phase={tasks.get('byPhase')} "
                f"makerCheckerRequired={tasks.get('makerCheckerRequired')} "
                f"approvalsPending={approvals.get('pending')} "
                f"projectPending={queue.get('projectPendingApprovals')} "
                f"queue={queue.get('length')} (truncated={queue.get('truncated')}) "
                f"nodes={nodes.get('online')}/{nodes.get('total')} "
                f"takeovers={((controls.get('takeovers') or {}).get('total'))} "
                f"steer={((controls.get('steer') or {}).get('total'))} "
                f"manifests={evidence.get('contextManifests')} "
                f"bundles={evidence.get('evidenceBundles')} "
                f"notifSent={((notifications.get('deliveriesByStatus') or {}).get('SENT'))}"
            )
            preview = queue.get("preview") or []
            if preview:
                items = []
                for item in preview:
                    items.append(
                        f"{item.get('approvalId')} ({item.get('kind')}, "
                        f"task={item.get('taskId')}, age={item.get('ageSeconds')}s)"
                    )
                lines.append("       queue (oldest first, max 20): " + "; ".join(items))
        lines.append("")
    warnings = report.get("warnings") or []
    if warnings:
        lines.append("Warnings (non-blocking):")
        for warning in warnings:
            lines.append(f"  - {warning}")
        lines.append("")
    summary = report["summary"]
    lines.append(
        f"Summary: {summary['passed']} passed, {summary['failed']} failed, "
        f"{summary['warnings']} warning(s), {summary['skipped']} skipped"
    )
    if summary["ready"]:
        lines.append(
            "Pilot readiness: READY (required checks passed; warnings do not block)"
        )
    else:
        lines.append("Pilot readiness: NOT READY (required checks failed; see guidance above)")
    return "\n".join(lines)


def _error_report(message: str) -> dict[str, Any]:
    return {
        "schemaVersion": SCHEMA_VERSION,
        "tool": TOOL,
        "generatedAt": _utc_now(),
        "error": {"code": "INVALID_CONFIGURATION", "message": message},
        "summary": {"ready": False, "exitCode": 2},
    }


def main(
    argv: Sequence[str] | None = None,
    *,
    env: Mapping[str, str] | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    out = sys.stdout if stdout is None else stdout
    err = sys.stderr if stderr is None else stderr
    parser = build_parser()
    try:
        args = parser.parse_args(list(argv) if argv is not None else None)
    except SystemExit as error:
        code = error.code
        return int(code) if isinstance(code, int) else 2
    try:
        options = resolve_options(args, env)
    except ConfigError as error:
        message = str(error)
        if args.json:
            out.write(json.dumps(_error_report(message), ensure_ascii=False) + "\n")
        else:
            err.write(f"pilot_check: configuration error: {message}\n")
        return 2
    try:
        runner = PilotRunner(options)
        report = runner.run()
    except KeyboardInterrupt:
        message = "interrupted before readiness checks completed"
        if options.json_output:
            out.write(json.dumps(_error_report(message), ensure_ascii=False) + "\n")
        else:
            err.write(f"pilot_check: {message}\n")
        return 2
    except Exception:
        message = "unexpected internal error during readiness checks"
        if options.json_output:
            out.write(json.dumps(_error_report(message), ensure_ascii=False) + "\n")
        else:
            err.write(f"pilot_check: {message}\n")
        return 2
    if options.json_output:
        out.write(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    else:
        out.write(_human_report(report, options) + "\n")
    return 0 if report["summary"]["ready"] else 2

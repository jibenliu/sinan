"""Stable unittest entry points for the Web regression suites."""

import unittest

from clients.web.tests.web_cases.approval import ApprovalCases
from clients.web.tests.web_cases.assets import AssetsCases
from clients.web.tests.web_cases.backlog import WebServerBacklogCases
from clients.web.tests.web_cases.compiler_and_scenarios import CompilerAndScenariosCases
from clients.web.tests.web_cases.context_and_steer import ContextAndSteerCases
from clients.web.tests.web_cases.control import ControlCases
from clients.web.tests.web_cases.control_ui import ControlUiCases
from clients.web.tests.web_cases.decision_ui import DecisionUiCases
from clients.web.tests.web_cases.delivery import DeliveryCases
from clients.web.tests.web_cases.diff import DiffCases
from clients.web.tests.web_cases.evidence import EvidenceCases
from clients.web.tests.web_cases.identity_config import IdentityConfigCases
from clients.web.tests.web_cases.layout import LayoutCases
from clients.web.tests.web_cases.overview import OverviewCases
from clients.web.tests.web_cases.panels import PanelCases
from clients.web.tests.web_cases.project_host import (
    HostBridgeTests as ProjectHostCases,
    ProjectUiCases,
)
from clients.web.tests.web_cases.proxy_fixture import ProxyFixture
from clients.web.tests.web_cases.proxy_identity import ProxyIdentityCases
from clients.web.tests.web_cases.proxy_roles import ProxyRoleCases
from clients.web.tests.web_cases.review import ReviewCases
from clients.web.tests.web_cases.scripts import ScriptCases
from clients.web.tests.web_cases.server_cli import ServerCliCases
from clients.web.tests.web_cases.static_http import StaticHttpCases
from clients.web.tests.web_cases.takeover import TakeoverCases
from clients.web.tests.web_cases.task_creation import TaskCreationCases
from clients.web.tests.web_cases.trusted_approvals import TrustedApprovalCases
from clients.web.tests.web_cases.trusted_context import TrustedContextCases
from clients.web.tests.web_cases.trusted_fixture import TrustedFixture
from clients.web.tests.web_cases.trusted_goals import TrustedGoalCases
from clients.web.tests.web_cases.trusted_overview import TrustedOverviewCases
from clients.web.tests.web_cases.trusted_scenarios import TrustedScenarioCases
from clients.web.tests.web_cases.trusted_takeover import TrustedTakeoverCases
from clients.web.tests.web_cases.trusted_tasks import TrustedTaskCases
from clients.web.tests.web_cases.ui import UiCases
from clients.web.tests.web_cases.web_fixture import WebFixture
from clients.web.tests.web_cases.wizard import WizardCases
from clients.web.tests.web_cases.workbench import WorkbenchCases


class WebClientTests(
    AssetsCases,
    StaticHttpCases,
    TaskCreationCases,
    ControlCases,
    ContextAndSteerCases,
    TakeoverCases,
    CompilerAndScenariosCases,
    ApprovalCases,
    OverviewCases,
    WizardCases,
    EvidenceCases,
    WorkbenchCases,
    ScriptCases,
    ControlUiCases,
    ReviewCases,
    UiCases,
    PanelCases,
    LayoutCases,
    DiffCases,
    DecisionUiCases,
    DeliveryCases,
    WebFixture,
):
    pass


class ProxyIdentityTests(ProxyIdentityCases, ProxyRoleCases, ProxyFixture):
    pass


class TrustedIdentityIntegrationTests(
    TrustedTaskCases,
    TrustedContextCases,
    TrustedTakeoverCases,
    TrustedGoalCases,
    TrustedApprovalCases,
    TrustedOverviewCases,
    TrustedScenarioCases,
    TrustedFixture,
):
    pass


class WebServerBacklogTests(WebServerBacklogCases, unittest.TestCase):
    pass


class IdentityConfigTests(IdentityConfigCases, unittest.TestCase):
    pass


class ServerCliTests(ServerCliCases, unittest.TestCase):
    pass


class ProjectHostTests(ProjectHostCases):
    pass


class ProjectUiTests(ProjectUiCases):
    pass


class EvidenceProxyTests(ProxyFixture):
    def test_q13_full_evidence_proxy_forwards_integrity_headers(self):
        import urllib.request

        ref = "a" * 64
        upstream, upstream_url = self._start_upstream(
            response=(200, {"schemaVersion": "1", "kind": "evidence.assertion"})
        )
        upstream.response_headers = {
            "ETag": f'"sha256:{ref}"',
            "X-Content-Digest": f"sha256:{ref}",
            "X-Content-Kind": "evidence.assertion",
        }
        _web, web_url = self._start_web(upstream_url)
        request = urllib.request.Request(
            f"{web_url}/api/v1/tasks/task-7/evidence-artifacts/{ref}",
            headers={"X-Actor": "actor:U7"},
        )
        with urllib.request.urlopen(request, timeout=10) as response:
            body = response.read()
            headers = {
                name.lower(): value for name, value in response.headers.items()
            }
        self.assertEqual(headers["content-type"], "application/json")
        self.assertEqual(headers["etag"], f'"sha256:{ref}"')
        self.assertEqual(headers["x-content-digest"], f"sha256:{ref}")
        self.assertEqual(headers["x-content-kind"], "evidence.assertion")
        self.assertEqual(headers["cache-control"], "no-store")
        self.assertEqual(
            upstream.records[-1]["path"],
            f"/v1/tasks/task-7/evidence-artifacts/{ref}",
        )
        self.assertEqual(upstream.records[-1]["method"], "GET")
        self.assertIn(b"evidence.assertion", body)
        conditional = urllib.request.Request(
            f"{web_url}/api/v1/tasks/task-7/evidence-artifacts/{ref}",
            headers={
                "X-Actor": "actor:U7",
                "If-None-Match": f'"sha256:{ref}"',
            },
        )
        with urllib.request.urlopen(conditional, timeout=10) as response:
            response.read()
        self.assertEqual(
            upstream.records[-1]["headers"].get("if-none-match"),
            f'"sha256:{ref}"',
        )

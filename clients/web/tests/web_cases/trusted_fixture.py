"""Trusted fixture for TrustedIdentityIntegrationTests."""

import threading
import unittest

from clients.web.server import create_web_server
from services.coordinator.api import CoordinatorApp, create_server
from services.coordinator.identity import trusted_header_actor_resolver
from services.coordinator.service import parse_approver_subjects
from services.coordinator.tests.helpers import make_service


class TrustedFixture(unittest.TestCase):
    def _start_stack(
        self,
        identity_header="X-Authenticated-Subject",
        *,
        project_claims_header="X-Authenticated-Projects",
        roles_header="X-Authenticated-Roles",
        enforce_device_scope=False,
        approver_subjects=None,
        group_role_prefix=None,
    ):
        store, service, _clock = make_service(
            enforce_device_scope=enforce_device_scope,
            enforce_pairing_identity=False,
        )
        if approver_subjects is not None:
            service.approver_subjects = parse_approver_subjects(
                approver_subjects
            )
        self.addCleanup(store.close)
        coordinator_roles_header = (
            None
            if roles_header in {None, "", "-"}
            else roles_header
        )
        coordinator = create_server(
            CoordinatorApp(
                service,
                actor_resolver=trusted_header_actor_resolver(
                    identity_header,
                    projects_header_name=project_claims_header,
                    roles_header_name=coordinator_roles_header,
                ),
            ),
            host="127.0.0.1",
            port=0,
        )
        self.addCleanup(coordinator.server_close)
        self.addCleanup(coordinator.shutdown)
        threading.Thread(
            target=coordinator.serve_forever,
            daemon=True,
        ).start()
        host, port = coordinator.server_address[:2]
        web = create_web_server(
            f"http://{host}:{port}",
            host="127.0.0.1",
            port=0,
            identity_mode="trusted-header",
            identity_header=identity_header,
            project_claims_header=project_claims_header,
            roles_header=roles_header,
            group_role_prefix=group_role_prefix,
        )
        self.addCleanup(web.server_close)
        self.addCleanup(web.shutdown)
        threading.Thread(target=web.serve_forever, daemon=True).start()
        web_host, web_port = web.server_address[:2]
        self.last_coordinator = coordinator
        return service, f"http://{web_host}:{web_port}"

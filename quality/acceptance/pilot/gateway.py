"""T26. Replay the manual pilot through both Caddy files with local Docker images."""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import shutil
import ssl
import subprocess
import tempfile
import time
from contextlib import ExitStack, closing, contextmanager
from http.client import HTTPConnection, HTTPSConnection
from pathlib import Path
from urllib.parse import quote

from node.adapters.sync.http import CoordinatorHttpClient
from node.exploration import ProjectExplorer
from node.runner import NodeRunner
from node.storage.sqlite.store import LocalNodeStore
from quality.acceptance.independent import FixtureWriter
from quality.acceptance.live import ROOT
from quality.acceptance.probes import write_fixture
from services.coordinator.sops import sha256_digest
from services.coordinator.tests.acceptance_fixture import creation, project, request

from .drill import check, verify, vote

PYTHON = "python:3.12-slim"
CADDY = "caddy:2.11.9-alpine"
AUTHOR = "sinan_smoke=author; sinan_smoke_groups=P9"
REVIEWER = "sinan_smoke=reviewer; sinan_smoke_groups=P9; sinan_smoke_roles=P9:approver"


def stage(root, service, *patterns):
    """Only package the runtime files needed by each container. No checkout mount."""
    dest = root / service
    dest.mkdir()
    for pattern in patterns:
        for src in ROOT.glob(pattern):
            relative = src.relative_to(ROOT)
            if "tests" in relative.parts and "*" in pattern:
                continue
            if not src.is_file() or src.is_symlink():
                continue
            dst = dest / relative
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dst)
    return dest


def local_docker():
    endpoint = os.environ.get("DOCKER_HOST")
    if not endpoint or os.environ.get("DOCKER_CONTEXT"):
        endpoint = subprocess.check_output(
            ["docker", "context", "inspect", "--format", "{{.Endpoints.docker.Host}}"], text=True,
        ).strip()
    check(endpoint.startswith("unix:///"), "local Unix Docker socket required")
    env = {k: v for k, v in os.environ.items() if k not in {"DOCKER_HOST", "DOCKER_CONTEXT"}}

    def docker(*args):
        return subprocess.check_output(["docker", "--host", endpoint, *args], env=env, text=True).strip()

    return docker


@contextmanager
def gateways(root, settings, node, verifier):
    docker = local_docker()
    images = {tag: docker("image", "inspect", "--format", "{{.Id}}", tag) for tag in (PYTHON, CADDY)}
    coordinator = stage(
        root, "coordinator", "services/__init__.py", "services/coordinator/**/*.py",
        "services/coordinator/migrations/*.sql", "services/coordinator/scenario_packs/*.json",
        "node/__init__.py", "node/core/__init__.py", "node/core/domain/*.py", "contracts/sop/v1/*.json",
        "contracts/acceptance/v1/boundary.schema.json", "contracts/policy/v1/goal.schema.json",
        "deploy/coordinator/entrypoint.py",
    )
    web = stage(root, "web", "clients/__init__.py", "clients/web/**/*.py",
                "node/__init__.py", "node/materials.py", "node/core/__init__.py", "node/core/domain/*.py",
                "contracts/delivery_profiles/v1.json",
                *(f"clients/web/**/*.{suffix}" for suffix in ("css", "js", "html", "png", "svg", "webmanifest")))
    auth = stage(root, "auth", "deploy/tests/smoke/auth_stub.py")
    public = stage(root, "public", "deploy/caddy/Caddyfile")
    private = stage(root, "private", "deploy/caddy/host-node-gateway.Caddyfile")
    # Fingerprint staged runtime files before adding any synthetic identities or TLS keys.
    files = {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
             for p in root.rglob("*") if p.is_file()}
    evidence = {"images": images, "runtimeDigest": sha256_digest(files),
                "caddy": {Path(p).name: v for p, v in files.items() if p.endswith("Caddyfile")}}
    for name, value in (("projects", {"P9": settings}), ("nodes", {"N3": node}),
                        ("verifiers", {"verify-local": verifier})):
        (coordinator / name).write_text(json.dumps(value))
    cert = public / "cert.pem"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1",
                    "-nodes", "-days", "1", "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost",
                    "-out", cert, "-keyout", public / "key.pem"], check=True)
    context = ssl.create_default_context(cafile=str(cert))
    with ExitStack() as stack:
        prefix = "sinan-t26-" + secrets.token_hex(6)
        backend = docker("network", "create", "--internal", prefix + "-backend")
        stack.callback(docker, "network", "rm", backend)
        edge = docker("network", "create", prefix + "-edge")
        stack.callback(docker, "network", "rm", edge)

        def start(src, *command, port=None, **env):
            args = ["--network", edge if port else backend, "--log-driver=none", "--workdir", "/app"]
            if port:
                args += ["--publish", f"127.0.0.1::{port}"]
            else:
                args += ["--network-alias", src.name, "--user", "10001:10001"]
            for key, value in env.items():
                args.extend(("--env", key + "=" + value))
            cid = docker("create", "--pull=never", *args, images[CADDY if port else PYTHON], *command)
            stack.callback(docker, "rm", "-f", "-v", cid)
            docker("cp", str(src) + "/.", cid + ":/app/")
            if port:
                docker("network", "connect", backend, cid)
            docker("start", cid)
            if port:
                host, actual = docker("port", cid, f"{port}/tcp").split(":")
                check(host == "127.0.0.1", "unexpected gateway binding")
                return int(actual)

        start(coordinator, "python", "-B", "deploy/coordinator/entrypoint.py", AC_COORDINATOR_DB="/tmp/pilot.db",
              AC_IDENTITY_MODE="trusted-header", AC_NODE_TOKENS_FILE="/app/nodes",
              AC_VERIFIER_TOKENS_FILE="/app/verifiers", AC_ACCEPTANCE_PROJECTS_FILE="/app/projects")
        start(web, "python", "-B", "-m", "clients.web.server", AC_COORDINATOR_URL="http://coordinator:8080",
              AC_WEB_IDENTITY_MODE="trusted-header", AC_WEB_HOST="0.0.0.0", AC_WEB_PORT="8081")
        start(auth, "python", "-B", "deploy/tests/smoke/auth_stub.py")
        user_port = start(public, "caddy", "run", "--adapter", "caddyfile", "--config", "deploy/caddy/Caddyfile",
                          port=443, AC_PUBLIC_HOST="localhost", AC_TLS_CERT_FILE="/app/cert.pem",
                          AC_TLS_KEY_FILE="/app/key.pem", AC_OAUTH2_UPSTREAM="auth:4180", AC_WEB_UPSTREAM="web:8081")
        node_port = start(private, "caddy", "run", "--adapter", "caddyfile", "--config",
                          "deploy/caddy/host-node-gateway.Caddyfile", port=8080)
        yield Edge(user_port, node_port, context), evidence


class Edge:
    def __init__(self, user_port, node_port, context):
        self.user_port, self.node_port, self.context = user_port, node_port, context
        self.node_url = f"http://127.0.0.1:{node_port}"

    def call(self, path, body=None, *, cookie=AUTHOR, worker=None, expected=200):
        if worker is None:
            client = HTTPSConnection("localhost", self.user_port, context=self.context, timeout=5)
            headers = {"Cookie": cookie} if cookie else {}
            route = path if path.startswith("/") else "/api/v1/" + path
        else:
            client = HTTPConnection("127.0.0.1", self.node_port, timeout=5)
            headers = dict(worker)
            route = "/v1/" + path
        if body is not None:
            headers.update({"Content-Type": "application/json", "Idempotency-Key": secrets.token_hex(12)})
        with closing(client):
            client.request("GET" if body is None else "POST", route,
                           None if body is None else json.dumps(body).encode(), headers)
            response = client.getresponse()
            data = response.read()
        check(response.status == expected, f"{route}: expected {expected}, received {response.status}")
        if expected == 302:
            check(response.getheader("Location", "").startswith("/oauth2/sign_in"), "expected login")
        elif path == "/":
            check(response.getheader("Content-Type", "").startswith("text/html") and data, "Web entry")
        elif response.getheader("Content-Type", "").startswith("application/json"):
            return json.loads(data)
        else:
            return data.decode()

    def ready(self):
        deadline = time.monotonic() + 20
        while True:
            try:
                self.call("health")
                self.call("health", worker={}, expected=403)
                return
            except (OSError, AssertionError):
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.25)


def boundaries(edge, task, node, verifier):
    run = "acceptance/runs/" + task["currentRunId"]
    attempt = run + "/attempts/" + task["activeAttempt"]["attemptId"]
    executor = {"X-Node-Token": node}
    checker = {"X-Verifier-Token": verifier}
    for path, body in ((run + "/attempts", {}), (run + "/bundles", {}), (attempt, None)):
        denied = edge.call(path, body, cookie=REVIEWER, expected=403)
        check(denied["code"] == "FORBIDDEN" and "public edge" in denied["message"],
              "expected public Caddy denial")
    denied = edge.call("acceptance/tasks", {}, worker=executor, expected=403)
    check("host-node gateway" in denied, "expected node Caddy denial")
    denied = edge.call(attempt, worker={}, expected=401)
    check(denied["code"] == "NODE_UNAUTHENTICATED", "worker identity required")
    for route, headers in (("attempts", checker), ("bundles", executor)):
        denied = edge.call(f"{run}/{route}", {}, worker=headers, expected=403)
        check(denied["code"] == "WORKER_FORBIDDEN", "unexpected worker role")
    denied = edge.call(attempt, worker={**executor, **checker}, expected=403)
    check(denied["code"] == "VERIFIER_FORBIDDEN", "mixed identities")
    check(edge.call(attempt, worker=checker)["state"] == "ACTIVE", "expected pending verification")


def replay(root, edge, settings, node, verifier):
    edge.ready()
    edge.call("/")
    identity = edge.call("/identity", cookie=REVIEWER)
    check(identity["mode"] == "trusted-header" and identity["actor"] == "reviewer"
          and identity["projects"] == ["P9"] and identity["roles"] == ["P9:approver"], "reviewer identity")
    edge.call("acceptance/preview", request(), cookie="", expected=302)
    edge.call("acceptance/preview", request(), cookie="sinan_smoke=author; sinan_smoke_groups=P8", expected=403)
    source = root / "source"
    write_fixture(source, "first-only")
    with ExitStack() as stack:
        local = stack.enter_context(closing(LocalNodeStore(root / "node.db")))
        runner = stack.enter_context(closing(NodeRunner(
            coordinator=CoordinatorHttpClient(edge.node_url, node_id="N3", node_token=node),
            node_id="N3", capability_ref="K1", project_id="P9", harness_name="codex",
            workspace_source=str(source), workspace_root=str(root / "work"), store=local,
            harness=FixtureWriter(), poll_seconds=0, assertion_specs=[],
            project_explorer=ProjectExplorer(root=source, project_id="P9", version="docs@1",
                                            capabilities=settings["effectivePolicy"]["allowedActions"]),
        )))
        runner.runtime.heartbeat()
        draft = edge.call("acceptance/preview", request())
        created = edge.call("acceptance/tasks", creation(draft), expected=201)
        path = "tasks/" + created["taskId"]
        runner.step()
        pending = edge.call(path)
        check(pending["creator"] == "author" and pending["phase"] == "WAITING_DECISION", "correction")
        correction, = pending["approvals"]
        edge.call("acceptance/approvals/" + correction["approvalId"] + "/decisions",
                  vote(correction, "CORRECT"), cookie=REVIEWER)
        runner.step()
        task = edge.call(path)
        check(task["phase"] == "VERIFYING", "expected VERIFYING")
        boundaries(edge, task, node, verifier)
        verdict = verify(root, edge.node_url, verifier, task["activeAttempt"]["attemptId"])
    route = "approvals/" + verdict["approvalId"]
    approval = edge.call(route, cookie=REVIEWER)
    check(approval["kind"] == "FINAL" and approval["state"] == "PENDING", "manual signature required")
    report = edge.call(path + "/acceptance")["attempt"]
    item = report["evidence"][0]
    preview = edge.call(path + "/acceptance/evidence/" + quote(item["evidenceId"], safe=""))
    check(preview["digest"] == item["digest"], "evidence preview")
    keys = ("attemptId", "contractDigest", "reportDigest")
    decision = {**vote(approval), **{k: report[k] for k in keys}}
    action = "acceptance/" + route + "/decisions"
    edge.call(action, decision, expected=403)
    edge.call(action, decision, cookie=REVIEWER)
    final = edge.call(route, cookie=REVIEWER)
    check(final["decidedBy"] == "reviewer" and final["decisionCount"] == 1, "manual decision")
    done = edge.call(path)
    accepted = done["acceptedCandidate"]
    check(done["phase"] == "DONE" and accepted["contractDigest"] == created["contractDigest"]
          and all(report[k] == v for k, v in accepted.items()), "accepted candidate")
    sop = edge.call(path + "/sop")
    bundle, = edge.call(path + "/evidence-bundles")["bundles"]
    check(sop["reportRef"] == accepted["attemptId"] == bundle["bundleRef"]
          and bundle["artifactRef"] == accepted["artifactRef"], "Q9/Q10 binding")
    return accepted


def gateway():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        settings = project()
        settings["scope"]["allow"] = ["fixture.json"]
        node, verifier = secrets.token_urlsafe(), secrets.token_urlsafe()
        with gateways(root, settings, node, verifier) as (edge, evidence):
            accepted = replay(root, edge, settings, node, verifier)
            return {"scope": "local-docker-synthetic", "identity": "auth_stub", **evidence,
                    "mode": settings["mode"], "policy": settings["effectivePolicy"]["policyVersion"],
                    "catalogDigest": sha256_digest(settings["catalog"]), "phase": "DONE", "binding": accepted}


if __name__ == "__main__":
    print(json.dumps(gateway(), sort_keys=True))

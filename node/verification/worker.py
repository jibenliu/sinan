"""Single-machine verifier. The execution node only publishes opaque queue ids."""
from __future__ import annotations

import argparse
import json
import os
import re
import stat
import tempfile
from pathlib import Path
from urllib import request
from urllib.parse import urlsplit

from services.coordinator.acceptance.boundary import freeze, loads
from services.coordinator.acceptance.planning import compile_method
from services.coordinator.sops import canonical_json, sha256_digest
from .candidates import load_for_export
from .probes import run_probes

_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
_BINDINGS = ("attemptId", "epoch", "activationRef", "goalVersion", "planRef", "contractDigest",
             "verificationPlanDigest", "baselineDigest", "candidateDigest", "workspaceRev", "artifactRef")


class _Direct(request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _read(path, limit):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit or info.st_nlink != 1:
            raise ValueError("invalid local verification file")
        return loads(stream.read(limit+1).decode())


def _save(path, body):
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", delete=False) as out:
        temp = Path(out.name)
        out.write(canonical_json(body))
        out.flush()
        os.fsync(out.fileno())
    os.replace(temp, path)


class VerificationRunner:
    def __init__(self, *, coordinator, token, store, workspace_root, output_root, browser=True):
        url = urlsplit(coordinator)
        if (url.scheme != "http" or url.hostname not in {"127.0.0.1", "::1"}
                or url.username or url.password or url.path not in ("", "/") or url.query or url.fragment):
            raise ValueError("isolated verifier requires a loopback coordinator")
        if not token or not token.strip():
            raise ValueError("missing verifier identity")
        self.coordinator = coordinator.rstrip("/")
        self._token = token.strip()
        self.store = Path(store)
        self.root = Path(workspace_root).resolve(strict=True)
        self.outputs = Path(output_root).resolve()
        if self.outputs.is_relative_to(self.root) or self.root.is_relative_to(self.outputs):
            raise ValueError("verification output must be isolated from execution workspaces")
        self.outputs.mkdir(exist_ok=True, parents=True, mode=0o700)
        self.http = request.build_opener(request.ProxyHandler({}), _Direct())
        self.browser = browser

    def _call(self, path, body=None):
        headers = {"X-Verifier-Token": self._token, "Content-Type": "application/json"}
        raw = None
        if body is not None:
            headers["Idempotency-Key"] = "verify-" + body["attemptId"]
            raw = canonical_json(body).encode()
            if len(raw) > 512 * 1024:
                raise ValueError("verification report exceeds 512 KiB")
        req = request.Request(self.coordinator + "/v1/acceptance/runs/" + path, data=raw, headers=headers)
        with self.http.open(req, timeout=20) as response:
            return loads(response.read())

    def _candidate(self, remote):
        return load_for_export(
            self.store, self.root, remote["runId"], remote["artifactRef"],
            contract_digest=remote["contractDigest"], baseline_digest=remote["baselineDigest"],
            candidate_digest=remote["candidateDigest"], workspace_rev=remote["workspaceRev"],
        )

    def verify(self, attempt_id):
        if not _ID.fullmatch(attempt_id):
            raise ValueError("invalid attempt id")
        queue = self.root / ".acceptance-queue"
        if queue.is_symlink():
            raise ValueError("invalid verification queue")
        message = _read(queue / (attempt_id + ".json"), 2048)
        if (not isinstance(message, dict) or set(message) != {"runId", "attemptId", "artifactRef"}
                or any(not isinstance(x, str) or not _ID.fullmatch(x) for x in message.values())
                or message["attemptId"] != attempt_id):
            raise ValueError("invalid verification job")
        route = message["runId"] + "/attempts/" + attempt_id
        remote = self._call(route)
        if any(remote[k] != v for k, v in message.items()):
            raise ValueError("queue and registered candidate differ")
        if remote["state"] != "ACTIVE":
            return {"attemptId": attempt_id, "state": remote["state"]}
        plan, sample, catalog = remote["verificationPlan"], remote["sample"], remote["catalog"]
        frozen = freeze(sample, catalog)
        method = compile_method(frozen, sample["methodProposal"])
        if (sha256_digest(plan) != remote["verificationPlanDigest"]
                or plan["catalogDigest"] != sha256_digest(catalog)
                or frozen.contract_digest != remote["contractDigest"]
                or any(canonical_json(plan[k]) != canonical_json(v) for k, v in method.items())
                or any(plan[k] != remote[k] for k in ("baselineDigest", "candidateDigest"))):
            raise ValueError("registered verification plan changed")
        item = self._candidate(remote)
        directory = self.outputs / attempt_id
        envelope = directory / "submission.json"
        if directory.is_symlink():
            raise ValueError("invalid evidence directory")
        if envelope.exists():
            # A retry after a lost reply is always the exact same evidence.
            body = _read(envelope, 512*1024)
            if any(remote[key] != body[key] for key in _BINDINGS):
                raise ValueError("prior attempt bindings changed")
        else:
            directory.mkdir(mode=0o700)
            report = run_probes(sample, catalog, item.baseline_dir, item.candidate_dir,
                                attempt_id=attempt_id, output_dir=directory / "proof", browser=self.browser)
            body = {**{key: remote[key] for key in _BINDINGS}, **report}
            _save(envelope, body)
        if self._candidate(remote) != item:
            raise ValueError("sealed input changed while collecting evidence")
        return self._call(message["runId"] + "/bundles", body)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("coordinator", "token-file", "store", "workspace-root", "output-root", "attempt-id"):
        parser.add_argument("--"+key, required=True)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    runner = VerificationRunner(
        coordinator=args.coordinator, token=Path(args.token_file).read_text(), store=args.store,
        workspace_root=args.workspace_root, output_root=args.output_root, browser=not args.no_browser,
    )
    print(json.dumps(runner.verify(args.attempt_id), ensure_ascii=False))


if __name__ == "__main__":
    main()

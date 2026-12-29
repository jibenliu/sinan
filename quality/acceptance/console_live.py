"""Exercise the real console against an isolated, synthetic paid-export task."""
from __future__ import annotations

import json
import subprocess
import tempfile
from pathlib import Path

from quality.acceptance.journeys import REVIEWER
from quality.acceptance.live import ROOT
from quality.acceptance.pilot.drill import (
    check, check_export, check_materials, deployment, prepare, vote, web_call,
)
from services.coordinator.service import SequenceIdGenerator
from services.coordinator.tests.acceptance_fixture import project


def main():
    with tempfile.TemporaryDirectory() as tmp:
        live = Path(tmp) / "live"
        live.mkdir()
        settings = project()
        settings["scope"]["allow"] = ["fixture.json"]
        check(not settings["effectivePolicy"]["allowAutoFinal"], "manual sign-off required")
        with deployment(live, SequenceIdGenerator(), settings) as dep:
            api, url, web, node, _ = dep
            _, approval = prepare(live, settings, *dep)
            task = approval["taskId"]
            report = web_call(web, f"tasks/{task}/acceptance", actor=REVIEWER)["attempt"]
            check_materials(live, report)
            bindings = {key: report[key] for key in ("attemptId", "contractDigest", "reportDigest")}
            state = {
                "webUrl": web, "fixedNow": api.clock.now().isoformat(),
                "actors": {"signer": {"headers": REVIEWER}},
                "task": task, "approval": approval["approvalId"],
                "decision": {**vote(approval), **bindings},
            }
            # Only the browser submits FINAL. Never send node or verifier credentials to the browser.
            subprocess.run(
                ["node", "quality/ui/run_acceptance_console_live.mjs"], cwd=ROOT,
                input=json.dumps(state), text=True, timeout=55, check=True,
            )
            record, = api.store.query_all("SELECT origin, attempt_id FROM acceptance_decision_details")
            check(record["origin"] == "HUMAN" and record["attempt_id"] == report["attemptId"],
                  "unexpected sign-off origin or attempt")
            result = check_export(live, url, web, node, approval)
            check(all(result[key] == value for key, value in bindings.items()), "export differs from report")
            print(f"PASS local-synthetic paid-export → HUMAN → DONE → export ({result['evidenceFiles']} evidence files)")


if __name__ == "__main__":
    main()

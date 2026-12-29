"""Long-running node runner package and compatibility facade.

The runner implementation is split across cohesive submodules of this package:

* :mod:`node.runner.cli`: argparse parser, option resolution, harness
  construction and the CLI entry point.
* :mod:`node.runner.runtime`: ``NodeRunner`` construction, main loop, heartbeat
  and shutdown.
* :mod:`node.runner.steer`: native turn-cancel watcher and STEER_RUN delivery.
* :mod:`node.runner.reconcile`: task reconciliation, approvals, verification,
  lease handoff and workspace/output finalization.
* :mod:`node.runner.acceptance`: assertion loading and acceptance-catalog
  helpers.
* :mod:`node.runner.instructions`: phase-1 instruction prompt construction.
* :mod:`node.runner.common`: shared constants and helpers.

``NodeRunner`` is defined in this ``__init__`` so its ``__module__`` remains
``node.runner``; the package re-exports the historical public and helper
surface so existing imports keep working. ``python -m node.runner`` is served
by :mod:`node.runner.__main__`.
"""

from __future__ import annotations

from node.runner.acceptance import (
    _assertion_summary,
    _load_assertions,
    acceptance_catalog_for_specs,
    goal_material_refs,
)
from node.runner.cli import (
    _RunnerArgumentParser,
    _build_harness,
    _deny_codex_server_request,
    _resolve_runner_options,
    build_parser,
)
from node.runner.cli import main as _cli_main
from node.runner.common import (
    CANCEL_CONTROL_KINDS,
    STEER_STATE_DELIVERED,
    STEER_STATE_ERROR,
    STEER_STATE_STALE,
    STEER_STATE_UNSUPPORTED,
    _iso,
    logger,
)
from node.runner.instructions import _object_refs, build_instruction_provider
from node.runner.reconcile import RunnerReconcileMixin
from node.runner.runtime import RunnerRuntimeMixin
from node.runner.steer import RunnerSteerMixin


class NodeRunner(RunnerRuntimeMixin, RunnerSteerMixin, RunnerReconcileMixin):
    """Long-running phase-1 node runner.

    The runner heartbeats/pulls through NodeRuntime, then reconciles the active
    task: it policy-holds after START_RUN and opens a correction approval, and
    after an approved CORRECT it seals and dispatches contract tasks to the
    independent verifier. Legacy tasks use local assertions and E2. FINAL
    acceptance remains a human decision through the client/API.

    P4 control commands are answered by NodeRuntime's D4 receipts. The
    reconciler only acts on approvals belonging to the current run, ignores
    STOPPING tasks, and clears its lease after DONE/CANCELLED so a replan
    followed by a P3 goal revision can start the next run cleanly.

    Managed write turns run inside the deterministic P0-P3 ContextPolicy and
    the ExecutionGuard host-permission boundary configured on the runtime.
    """


def main(argv: list[str] | None = None) -> None:
    """Run the node runner CLI using this module's ``NodeRunner`` binding."""
    _cli_main(argv, node_runner_cls=NodeRunner)


if __name__ == "__main__":
    main()

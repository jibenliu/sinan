"""CLI parser, option resolution and harness construction for the node runner."""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path
from typing import Any

from node.adapters.claude import ClaudeCliHarnessAdapter
from node.adapters.codex import (
    CodexAppServerClient,
    CodexHarnessAdapter,
    CodexRpcError,
)
from node.adapters.registry import (
    AdapterRegistry,
    RegistryError,
    manifest_paths_from_cli,
    manifest_paths_from_env,
)
from node.adapters.sync.http import CoordinatorHttpClient, resolve_node_token
from node.core.application.context import ContextBudget, ContextPolicy
from node.core.ports.harness import HarnessPort
from node.delivery_profiles import resolve_project_delivery_profiles
from node.exploration import ProjectExplorer
from node.runner.acceptance import _load_assertions
from node.runner.common import logger
from node.runner.instructions import build_instruction_provider
from node.storage.sqlite.store import LocalNodeStore
from node.test_runs import TestConfigError, TestSuiteRunner
from node.workspace.project_profile import (
    ProjectProfile,
    ProjectProfileError,
    load_project_profile,
)


def _deny_codex_server_request(method: str, params: dict[str, Any]) -> Any:
    """Fail-closed handler for native Codex approval/server requests.

    Phase-1 managed writes use host permissions and post-turn checks as the
    boundary; an unexpected native request must never be auto-approved.
    """

    raise CodexRpcError(
        f"native server request denied by execution guard: {method}",
        code=-32001,
        data=params,
    )


def _build_harness(
    args: argparse.Namespace,
    coordinator: CoordinatorHttpClient,
    store: LocalNodeStore,
    registry: AdapterRegistry | None = None,
) -> HarnessPort:
    harness = getattr(args, "harness", None)
    if harness == "codex":
        client = CodexAppServerClient(
            cwd=args.workspace_root,
            server_request_handler=_deny_codex_server_request,
        )
        return CodexHarnessAdapter(
            client,
            thread_store=store,
            instruction_provider=build_instruction_provider(coordinator),
            approval_policy=args.codex_approval_policy,
            sandbox=args.codex_sandbox,
            turn_timeout=args.turn_timeout,
            model=args.model,
        )
    if harness == "claude":
        return ClaudeCliHarnessAdapter(
            instruction_provider=build_instruction_provider(coordinator),
            permission_mode=args.claude_permission_mode,
            turn_timeout=args.turn_timeout,
            model=args.model,
        )
    if registry is not None:
        try:
            return registry.create_external(
                str(harness or ""),
                {
                    "coordinator": coordinator,
                    "store": store,
                    "workspace_root": getattr(args, "workspace_root", None),
                    "instruction_provider": build_instruction_provider(coordinator),
                    "model": getattr(args, "model", None),
                    "args": args,
                },
            )
        except RegistryError as error:
            raise ValueError(
                f"unsupported or missing harness {harness!r}; pass --harness "
                "codex or --harness claude, or register an external harness "
                f"manifest explicitly: {error}"
            ) from error
    raise ValueError(
        f"unsupported or missing harness {harness!r}; pass --harness codex or "
        "--harness claude"
    )


class _RunnerArgumentParser(argparse.ArgumentParser):
    """Add an explicit-registry hint to invalid --harness choices only."""

    def error(self, message: str) -> None:  # type: ignore[override]
        if "invalid choice" in message and "--harness" in message:
            message += (
                "; pass --harness codex or --harness claude, or register an "
                "external manifest via --adapter-manifest PATH / "
                "AC_HARNESS_MANIFESTS"
            )
        super().error(message)


def build_parser(
    extra_harnesses: tuple[str, ...] | list[str] | None = None,
) -> argparse.ArgumentParser:
    if extra_harnesses is None:
        try:
            extra_harnesses = AdapterRegistry.load(
                manifest_paths_from_env()
            ).external_harnesses
        except RegistryError:
            extra_harnesses = ()
    available = ["codex", "claude"]
    for name in extra_harnesses:
        if name not in available:
            available.append(name)
    external_help = (
        " Explicit external harnesses are available only when their manifest "
        "is supplied via --adapter-manifest PATH or AC_HARNESS_MANIFESTS: "
        + ", ".join(available[2:])
        + "."
        if len(available) > 2
        else " External harnesses require an explicit manifest via "
        "--adapter-manifest PATH (repeatable) or AC_HARNESS_MANIFESTS."
    )
    parser = _RunnerArgumentParser(
        description="Run the phase-1 AgentConsistency node loop",
    )
    parser.add_argument(
        "--coordinator",
        default="http://127.0.0.1:8080",
    )
    parser.add_argument("--node-id", default="N3")
    parser.add_argument(
        "--project-id",
        default=None,
        help=(
            "Project id sent on D1 heartbeats so the node self-registers in "
            "the project node directory before any task exists. Precedence: "
            "CLI > project profile > P9."
        ),
    )
    parser.add_argument(
        "--project-profile",
        default=None,
        metavar="PATH",
        help=(
            "Versioned local JSON project profile with source, assertion packs, "
            "workspace policy, output directory and test runner config. "
            "Explicit CLI flags override profile values for this run."
        ),
    )
    parser.add_argument("--capability-ref", default="K1")
    parser.add_argument(
        "--node-token",
        default=None,
        metavar="TOKEN",
        help=(
            "Node protocol token sent as X-Node-Token on node-facing "
            "coordinator calls. Defaults to the AC_NODE_TOKEN environment "
            "variable; the CLI flag wins when both are set. Leave unset for "
            "a token-less local/dev coordinator."
        ),
    )
    parser.add_argument(
        "--node-token-file",
        default=None,
        metavar="PATH",
        help=(
            "Read the node protocol token from PATH (surrounding whitespace "
            "trimmed). Precedence: --node-token > --node-token-file > "
            "AC_NODE_TOKEN > AC_NODE_TOKEN_FILE. Leave unset for a token-less "
            "local/dev coordinator."
        ),
    )
    parser.add_argument("--source", default=None)
    parser.add_argument(
        "--workspace-root",
        default=".agentconsistency/workspaces",
    )
    parser.add_argument(
        "--output-dir",
        default=None,
        metavar="PATH",
        help=(
            "After an accepted DONE task, mirror changed files into "
            "<output-dir>/<task-id>/ and update latest/latest.json "
            "(default: project profile outputDir, else .artifacts/output). "
            "Must not overlap --source or --workspace-root."
        ),
    )
    parser.add_argument(
        "--apply-to-source",
        dest="apply_to_source",
        action="store_true",
        default=None,
        help=(
            "After final acceptance, apply the isolated task result to the "
            "project source (overrides the project profile). The mirror copy "
            "is still written to --output-dir."
        ),
    )
    parser.add_argument(
        "--no-apply-to-source",
        dest="apply_to_source",
        action="store_false",
        help=(
            "Keep the project source untouched and only write the accepted "
            "mirror to --output-dir (overrides the project profile)."
        ),
    )
    parser.add_argument(
        "--workspace-mode",
        choices=["auto", "isolated_copy", "git_worktree"],
        default=None,
        help=(
            "Workspace strategy: auto selects git_worktree for Git project roots "
            "with code delivery and isolated_copy otherwise (default: project "
            "profile workspace.defaultMode, else auto). "
            "isolated_copy forces safe copies; git_worktree requires --source to "
            "be a Git repository root."
        ),
    )
    parser.add_argument(
        "--worktree-root",
        default=None,
        metavar="PATH",
        help=(
            "Root for sibling review worktrees "
            "(default: <source.parent>/<source.name>.worktrees)."
        ),
    )
    parser.add_argument(
        "--base-ref",
        default=None,
        help=(
            "Base ref/commit for new development sessions (default: project "
            "profile baseRef, else HEAD)."
        ),
    )
    parser.add_argument(
        "--store",
        default=".agentconsistency/node.sqlite3",
    )
    parser.add_argument(
        "--harness",
        choices=available,
        required=True,
        help=(
            "Managed harness to use for model turns (required; no implicit "
            "default): pass --harness codex or --harness claude." + external_help
        ),
    )
    parser.add_argument(
        "--adapter-manifest",
        action="append",
        default=[],
        metavar="PATH",
        help=(
            "Explicit external adapter manifest to register (repeatable). "
            "Loaded before --harness validation; overrides "
            "AC_HARNESS_MANIFESTS. No directory scanning/network/implicit "
            "selection. Only load trusted local manifests."
        ),
    )
    parser.add_argument(
        "--acceptance-config",
        help="Local JSON with version, allowedPaths and capabilities for read-only project exploration.",
    )
    parser.add_argument("--model")
    parser.add_argument(
        "--assertion-mapping",
        help="Explicit parent to child mapping for all assertion packs.",
    )
    parser.add_argument(
        "--test-runners",
        metavar="PATH",
        help=(
            "Trusted local JSON defining registered test suites for tests_pass, "
            "tests_fixed and tests_preserve assertion kinds."
        ),
    )
    parser.add_argument(
        "--assertion-pack",
        action="append",
        default=None,
        help="Path to a JSON assertion pack; repeat for multiple packs.",
    )
    parser.add_argument("--plan-ref", default="S1")
    parser.add_argument("--decision-ref", default="D1")
    parser.add_argument("--poll-seconds", type=int, default=2)
    parser.add_argument(
        "--cancel-remote-poll-seconds",
        type=float,
        default=None,
        help=(
            "Minimum seconds between remote D2 polls while a turn is active "
            "(default: max(cancel local poll, 1s))."
        ),
    )
    parser.add_argument("--approval-ttl-seconds", type=int, default=900)
    parser.add_argument(
        "--heartbeat-seconds",
        type=float,
        default=15.0,
    )
    parser.add_argument("--turn-timeout", type=float, default=300.0)
    parser.add_argument(
        "--context-window-tokens",
        type=int,
        default=128000,
        help=(
            "Provider context window used for ContextPolicy budgeting "
            "(default: 128000)."
        ),
    )
    parser.add_argument(
        "--context-system-overhead-tokens",
        type=int,
        default=8000,
        help=(
            "Reserved system/tool-description tokens subtracted from the "
            "context window (default: 8000)."
        ),
    )
    parser.add_argument(
        "--context-response-reserve-tokens",
        type=int,
        default=8000,
        help=(
            "Reserved response tokens subtracted from the context window "
            "(default: 8000)."
        ),
    )
    parser.add_argument(
        "--context-budget-tokens",
        type=int,
        default=None,
        help=(
            "Explicit effective context budget; when set it overrides "
            "--context-window-tokens/--context-system-overhead-tokens/"
            "--context-response-reserve-tokens (default: compute from those "
            "three values)."
        ),
    )
    parser.add_argument(
        "--codex-sandbox",
        default="workspace-write",
        choices=["read-only", "workspace-write", "danger-full-access"],
    )
    parser.add_argument(
        "--codex-approval-policy",
        default="never",
    )
    parser.add_argument(
        "--claude-permission-mode",
        default="plan",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="Run one tick/reconcile and exit.",
    )
    parser.add_argument(
        "--log-level",
        default="INFO",
    )
    return parser


def _resolve_runner_options(
    args: argparse.Namespace,
    profile: ProjectProfile | None,
) -> dict[str, Any]:
    """Resolve CLI > project profile > built-in defaults for one run."""
    source = args.source
    if source is None and profile is not None and profile.source is not None:
        source = str(profile.source)
    if not isinstance(source, str) or not source.strip():
        raise ValueError(
            "--source is required (or set source in --project-profile)"
        )
    project_id = (
        args.project_id
        or (profile.project_id if profile is not None else None)
        or "P9"
    ).strip()
    if not project_id:
        raise ValueError("--project-id must not be empty")
    assertion_packs = list(args.assertion_pack or [])
    if not assertion_packs and profile is not None:
        assertion_packs = [str(path) for path in profile.assertion_packs]
    if not assertion_packs:
        raise ValueError(
            "--assertion-pack is required (or set assertionPacks in --project-profile)"
        )
    assertion_mapping = args.assertion_mapping
    if (
        assertion_mapping is None
        and profile is not None
        and profile.assertion_mapping is not None
    ):
        assertion_mapping = str(profile.assertion_mapping)
    output_dir = args.output_dir
    if output_dir is None and profile is not None and profile.output_dir is not None:
        output_dir = str(profile.output_dir)
    if output_dir is None:
        output_dir = ".artifacts/output"
    if not str(output_dir).strip():
        raise ValueError("--output-dir must not be empty")
    workspace_mode = args.workspace_mode
    if (
        workspace_mode is None
        and profile is not None
        and profile.default_workspace_mode is not None
    ):
        workspace_mode = profile.default_workspace_mode
    if workspace_mode is None:
        workspace_mode = "auto"
    worktree_root = args.worktree_root
    if (
        worktree_root is None
        and profile is not None
        and profile.worktree_root is not None
    ):
        worktree_root = str(profile.worktree_root)
    base_ref = args.base_ref
    if base_ref is None and profile is not None and profile.base_ref is not None:
        base_ref = profile.base_ref
    if base_ref is None:
        base_ref = "HEAD"
    test_runners = args.test_runners
    if (
        test_runners is None
        and profile is not None
        and profile.test_runner_config is not None
    ):
        test_runners = str(profile.test_runner_config)
    allowed_modes = (
        profile.allowed_workspace_modes
        if profile is not None
        else ("isolated_copy", "git_worktree")
    )
    delivery_catalog = None
    if profile is not None:
        try:
            delivery_catalog = resolve_project_delivery_profiles(profile)
        except Exception as error:
            raise ValueError(f"invalid project deliveryProfiles: {error}") from error
    return {
        "source": source,
        "project_id": project_id,
        "assertion_packs": assertion_packs,
        "assertion_mapping": assertion_mapping,
        "output_dir": output_dir,
        "output_session_index": (
            profile.output_session_index if profile is not None else True
        ),
        "apply_to_source": (
            args.apply_to_source
            if args.apply_to_source is not None
            else profile.apply_to_source if profile is not None else False
        ),
        "workspace_mode": workspace_mode,
        "worktree_root": worktree_root,
        "workspace_exclude": (
            profile.workspace_exclude if profile is not None else ()
        ),
        "workspace_symlink_policy": (
            profile.workspace_symlink_policy if profile is not None else "reject"
        ),
        "base_ref": base_ref,
        "test_runners": test_runners,
        "allowed_workspace_modes": allowed_modes,
        "delivery_profile_catalog": delivery_catalog,
        "project_profile": profile.summary() if profile is not None else None,
    }


def main(
    argv: list[str] | None = None,
    *,
    node_runner_cls: type[Any] | None = None,
) -> None:
    """Run the node runner CLI.

    ``node_runner_cls`` defaults to the ``NodeRunner`` exposed by the
    ``node.runner`` facade so ``mock.patch.object(node.runner, "NodeRunner",
    ...)`` keeps intercepting construction. The facade passes its class
    explicitly.
    """

    if node_runner_cls is None:
        from node import runner as runner_facade

        node_runner_cls = runner_facade.NodeRunner
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    try:
        registry = AdapterRegistry.load(
            manifest_paths_from_cli(raw_argv, flag="--adapter-manifest")
        )
    except RegistryError as error:
        raise SystemExit(f"error: {error}") from error
    args = build_parser(extra_harnesses=registry.external_harnesses).parse_args(
        raw_argv
    )
    profile: ProjectProfile | None = None
    if args.project_profile:
        try:
            profile = load_project_profile(args.project_profile)
        except ProjectProfileError as error:
            raise SystemExit(f"error: {error}") from error
    try:
        options = _resolve_runner_options(args, profile)
    except ValueError as error:
        raise SystemExit(f"error: {error}") from error
    project_id = options["project_id"]
    try:
        node_token = resolve_node_token(
            args.node_token,
            token_file=args.node_token_file,
        )
    except ValueError as error:
        message = str(error)
        if args.node_token is not None:
            message = message.replace("node token", "--node-token", 1)
        elif args.node_token_file is not None:
            message = f"--node-token-file: {message}"
        raise SystemExit(message) from error
    try:
        if args.context_budget_tokens is not None:
            context_policy = ContextPolicy(
                budget_tokens=args.context_budget_tokens
            )
        else:
            context_policy = ContextPolicy(
                budget=ContextBudget(
                    window_tokens=args.context_window_tokens,
                    system_overhead_tokens=args.context_system_overhead_tokens,
                    response_reserve_tokens=args.context_response_reserve_tokens,
                )
            )
    except ValueError as error:
        raise SystemExit(f"invalid context budget: {error}")
    logging.basicConfig(
        level=getattr(logging, args.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    if node_token is not None:
        logger.info("node protocol token configured for coordinator calls")
    else:
        logger.info("node protocol token not configured (token-less dev mode)")
    source = Path(options["source"]).resolve()
    if not source.exists():
        raise SystemExit(f"source workspace does not exist: {source}")
    if args.store != ":memory:":
        Path(args.store).expanduser().resolve().parent.mkdir(
            parents=True,
            exist_ok=True,
        )
    Path(args.workspace_root).expanduser().resolve().mkdir(
        parents=True,
        exist_ok=True,
    )
    coordinator = CoordinatorHttpClient(
        args.coordinator,
        node_id=args.node_id,
        node_token=node_token,
    )
    store = LocalNodeStore(args.store)
    try:
        harness = _build_harness(args, coordinator, store, registry=registry)
    except ValueError as error:
        store.close()
        raise SystemExit(f"error: {error}") from error
    explorer = None
    if args.acceptance_config:
        config = json.loads(Path(args.acceptance_config).read_text(encoding="utf-8"))
        explorer = ProjectExplorer(
            root=source, project_id=project_id, version=config["version"],
            allowed_paths=config.get("allowedPaths", []), capabilities=config.get("capabilities", []),
        )
    test_runner = None
    if options["test_runners"]:
        try:
            test_runner = TestSuiteRunner.from_path(options["test_runners"])
        except TestConfigError as error:
            raise SystemExit(f"error: {error}") from error
    # NodeRunner otherwise advertises managed writes. The validated external
    # manifest and guard profile agree on whether the adapter can write.
    registration = registry.get(args.harness)
    read_only = (
        registration is not None
        and registration.manifest["capabilities"]["writeBoundary"] == "none"
    )
    try:
        runner = node_runner_cls(
            coordinator=coordinator,
            capabilities=[{"action": "read", "mode": "READ_ONLY"}] if read_only else None,
            project_explorer=explorer,
            node_id=args.node_id,
            capability_ref=args.capability_ref,
            workspace_source=str(source),
            workspace_root=args.workspace_root,
            store=store,
            harness=harness,
            assertion_specs=_load_assertions(
                options["assertion_packs"],
                options["assertion_mapping"],
            ),
            poll_seconds=args.poll_seconds,
            cancel_remote_poll_seconds=args.cancel_remote_poll_seconds,
            plan_ref=args.plan_ref,
            decision_ref=args.decision_ref,
            approval_ttl_seconds=args.approval_ttl_seconds,
            heartbeat_interval=args.heartbeat_seconds,
            project_id=project_id,
            harness_name=args.harness,
            context_policy=context_policy,
            test_runner=test_runner,
            output_dir=options["output_dir"],
            output_session_index=options["output_session_index"],
            apply_to_source=options["apply_to_source"],
            workspace_mode=options["workspace_mode"],
            workspace_exclude=options["workspace_exclude"],
            workspace_symlink_policy=options["workspace_symlink_policy"],
            allowed_workspace_modes=options["allowed_workspace_modes"],
            worktree_root=options["worktree_root"],
            base_ref=options["base_ref"],
            project_profile=options["project_profile"],
            delivery_profile_catalog=options["delivery_profile_catalog"],
        )
    except ValueError as error:
        store.close()
        raise SystemExit(f"error: {error}") from error
    try:
        runner.run(once=args.once)
    finally:
        runner.close()
        store.close()

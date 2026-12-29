"""Explicit external adapter manifest registry (Registry v0).

Built-ins are always the two in-tree Codex/Claude entries. External adapters are
loaded **only** from explicit manifest paths supplied via ``--adapter-manifest``
(repeatable) or ``AC_HARNESS_MANIFESTS`` (``os.pathsep``-separated). There is no
directory scanning, no network lookup, no task-field inference, and no implicit
fallback from an unknown harness to a built-in.

External adapter entrypoint contract:

    callable = import(module:callable_or_class)
    adapter = callable(**context)

where context keys are ``coordinator``, ``store``, ``workspace_root``,
``instruction_provider``, ``model``, ``args``, ``harness``, ``manifest``,
``registry`` and ``dry_run``. ``--check``/``--json`` dry-instantiate external
factories with ``dry_run=True`` and ``None`` for live dependencies; reference
and other test-friendly factories must construct without model/file/network
side effects. Class entrypoints are called with the same keyword context.

Security: loading a manifest means importing and potentially running local code
with the node runner's privileges. Manifests are not signed; guard/approval/
verifier enforcement remains in the runtime and is not granted by a manifest.
Do not load untrusted manifests.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib
import inspect
import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

from node.adapters import capabilities as cap
from node.core.ports.harness import (
    harness_supports_native_cancel,
    harness_supports_native_steer,
)

BUILTIN_HARNESSES = ("codex", "claude")
CONTEXT_KEYS = (
    "coordinator",
    "store",
    "workspace_root",
    "instruction_provider",
    "model",
    "args",
    "harness",
    "manifest",
    "registry",
    "dry_run",
)
_SAFE_WRITE_MODES = frozenset(
    {"workspace-write", "read-only", "acceptEdits", "plan", "default"}
)


class RegistryError(ValueError):
    """Manifest/entrypoint/factory error; callers must fail closed."""

    def __init__(self, message: str, *, errors: Sequence[str] | None = None):
        super().__init__(message)
        self.errors = list(errors or [message])


def _display_path(path: Path) -> str:
    try:
        return str(path.resolve().relative_to(cap.REPO_ROOT))
    except ValueError:
        return str(path.resolve())


def manifest_paths_from_env(env: Mapping[str, str] | None = None) -> list[Path]:
    """Parse ``AC_HARNESS_MANIFESTS`` (``os.pathsep``-separated) explicitly."""

    source = os.environ if env is None else env
    raw = str(source.get("AC_HARNESS_MANIFESTS", "") or "")
    paths: list[Path] = []
    for part in raw.split(os.pathsep):
        item = part.strip()
        if item:
            paths.append(Path(item).expanduser())
    return paths


def manifest_paths_from_cli(
    argv: Sequence[str] | None,
    *,
    flag: str = "--manifest",
    env: Mapping[str, str] | None = None,
) -> list[Path]:
    """Pre-parse an explicit manifest flag; CLI paths override env paths."""

    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument(flag, action="append", default=None)
    known, _ = parser.parse_known_args(list(argv or []))
    values = getattr(known, flag.lstrip("-").replace("-", "_"), None)
    if values:
        return [Path(item).expanduser() for item in values if str(item).strip()]
    return manifest_paths_from_env(env)


def resolve_entrypoint(entrypoint: str) -> Callable[..., Any]:
    """Import ``module:callable/class``; never silently fall back."""

    if not isinstance(entrypoint, str) or ":" not in entrypoint:
        raise RegistryError(f"invalid entrypoint (expected module:callable): {entrypoint!r}")
    module_name, attr_name = entrypoint.rsplit(":", 1)
    if not module_name or not attr_name:
        raise RegistryError(f"invalid entrypoint (expected module:callable): {entrypoint!r}")
    try:
        module = importlib.import_module(module_name)
    except Exception as error:  # noqa: BLE001 - fail closed with clear message
        raise RegistryError(
            f"cannot import adapter entrypoint {entrypoint!r}: "
            f"{type(error).__name__}: {error}"
        ) from error
    try:
        target = getattr(module, attr_name)
    except AttributeError as error:
        raise RegistryError(
            f"adapter entrypoint {entrypoint!r} not found in module {module_name!r}"
        ) from error
    if not callable(target):
        raise RegistryError(
            f"adapter entrypoint {entrypoint!r} is not callable/class"
        )
    return target


def _call_entrypoint(target: Callable[..., Any], context: Mapping[str, Any]) -> Any:
    """Call factory/class with full context, or only the accepted subset.

    Factories may declare ``**context`` (get all keys), or list only the keys
    they need (positional-or-keyword / keyword-only). Missing required params
    surface as a normal TypeError and fail closed in the caller.
    """

    try:
        signature = inspect.signature(target)
    except (TypeError, ValueError):
        signature = None
    if signature is None or any(
        parameter.kind is inspect.Parameter.VAR_KEYWORD
        for parameter in signature.parameters.values()
    ):
        return target(**dict(context))
    accepted = {
        name
        for name, parameter in signature.parameters.items()
        if parameter.kind
        in (
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
            inspect.Parameter.KEYWORD_ONLY,
        )
    }
    return target(**{key: value for key, value in context.items() if key in accepted})


@dataclass(frozen=True)
class Registration:
    harness: str
    adapter_id: str
    entrypoint: str
    packaging: str
    manifest: dict[str, Any]
    manifest_path: Path
    source: str  # "builtin" | "external"
    manifest_sha256: str

    def public_dict(self) -> dict[str, Any]:
        evidence = self.manifest.get("evidence", {}).get("capabilities", {})
        return {
            "harness": self.harness,
            "adapterId": self.adapter_id,
            "entrypoint": self.entrypoint,
            "packaging": self.packaging,
            "source": self.source,
            "manifestPath": _display_path(self.manifest_path),
            "manifestSha256": self.manifest_sha256,
            "capabilities": self.manifest.get("capabilities", {}),
            "provenance": {
                key: entry.get("provenance", [])
                for key, entry in evidence.items()
                if isinstance(entry, dict)
            },
        }


def _instance_validation_errors(
    manifest: Mapping[str, Any],
    instance: Any,
) -> list[str]:
    """Capability↔method / guard-profile consistency for an instance.

    Only cheap, side-effect-free surface checks are done: no model turn, no
    file writes, no interrupt/steer calls. hooks/toolEvents/streaming/usage/
    resume claims are not verifiable by this dry check.
    """

    errors: list[str] = []
    for attr in ("execute", "guard_profile"):
        if not callable(getattr(instance, attr, None)):
            errors.append(f"adapter object has no callable {attr}()")
    if errors:
        return errors
    try:
        profile = instance.guard_profile()
    except Exception as error:  # noqa: BLE001
        return [f"guard_profile() raised {type(error).__name__}: {error}"]
    harness = getattr(profile, "harness", None)
    if harness != manifest.get("harness"):
        errors.append(
            f"guard_profile().harness={harness!r} does not match manifest "
            f"harness {manifest.get('harness')!r}"
        )
    if not bool(getattr(profile, "supported", False)):
        errors.append("guard_profile().supported must be true for a registrable adapter")
    write_mode = str(getattr(profile, "write_mode", "") or "").strip()
    if write_mode.lower() in {
        "danger-full-access",
        "bypasspermissions",
        "bypass",
        "unrestricted",
    }:
        errors.append(f"guard_profile().write_mode is unsafe: {write_mode!r}")
    write_boundary = (manifest.get("capabilities") or {}).get("writeBoundary")
    write_capable = bool(getattr(profile, "write_capable", False))
    if write_boundary == "none" and write_capable:
        errors.append(
            "manifest writeBoundary='none' conflicts with guard_profile().write_capable=true"
        )
    if write_boundary in {"native-sandbox", "guard-only"} and not write_capable:
        errors.append(
            f"manifest writeBoundary={write_boundary!r} requires guard_profile().write_capable=true"
        )
    capabilities = manifest.get("capabilities") or {}
    steer_declared = capabilities.get("steer") == "native"
    steer_seen = harness_supports_native_steer(instance)
    if steer_declared != steer_seen:
        errors.append(
            f"manifest steer={capabilities.get('steer')!r} but runtime support is {steer_seen}"
        )
    if steer_declared and not callable(getattr(instance, "steer_current_turn", None)):
        errors.append("steer native requires steer_current_turn()")
    cancel_declared = capabilities.get("cancel") == "native"
    cancel_seen = harness_supports_native_cancel(instance)
    if cancel_declared != cancel_seen:
        errors.append(
            f"manifest cancel={capabilities.get('cancel')!r} but runtime support is {cancel_seen}"
        )
    if cancel_declared and not callable(getattr(instance, "interrupt_current_turn", None)):
        errors.append("cancel native requires interrupt_current_turn()")
    return errors


class AdapterRegistry:
    """Validated explicit registry: builtin codex/claude + explicit externals."""

    def __init__(self, entries: Mapping[str, Registration]):
        self._entries = dict(entries)

    @property
    def entries(self) -> dict[str, Registration]:
        return dict(self._entries)

    @property
    def external_harnesses(self) -> tuple[str, ...]:
        return tuple(
            harness
            for harness, entry in self._entries.items()
            if entry.source == "external"
        )

    @property
    def harnesses(self) -> tuple[str, ...]:
        return tuple(self._entries)

    @classmethod
    def load(
        cls,
        manifest_paths: Iterable[str | Path] = (),
        *,
        schema: dict[str, Any] | None = None,
    ) -> "AdapterRegistry":
        schema_value = schema if schema is not None else cap.load_schema()
        entries: dict[str, Registration] = {}

        def add(path: Path, source: str) -> None:
            try:
                manifest = cap.load_manifest(path)
            except cap.ManifestError as error:
                raise RegistryError(str(error)) from error
            errors = cap.validate_manifest(manifest, schema=schema_value)
            if errors:
                raise RegistryError(
                    f"invalid adapter manifest {_display_path(path)}: "
                    + "; ".join(errors),
                    errors=errors,
                )
            harness = str(manifest["harness"])
            adapter_id = str(manifest["adapter"]["id"])
            if harness in BUILTIN_HARNESSES and source == "external":
                raise RegistryError(
                    f"external manifest {_display_path(path)} tries to override "
                    f"built-in harness {harness!r}"
                )
            if harness in entries:
                raise RegistryError(
                    f"duplicate harness {harness!r}: "
                    f"{_display_path(entries[harness].manifest_path)} and "
                    f"{_display_path(path)}"
                )
            try:
                digest = hashlib.sha256(path.read_bytes()).hexdigest()
            except OSError as error:
                raise RegistryError(
                    f"cannot read manifest {_display_path(path)}: {error}"
                ) from error
            entries[harness] = Registration(
                harness=harness,
                adapter_id=adapter_id,
                entrypoint=str(manifest["adapter"]["entrypoint"]),
                packaging=str(manifest["adapter"]["packaging"]),
                manifest=manifest,
                manifest_path=path,
                source=source,
                manifest_sha256=digest,
            )

        for builtin in cap.BUILTIN_MANIFESTS:
            add(Path(builtin), "builtin")
        for item in manifest_paths:
            add(Path(item).expanduser(), "external")
        return cls(entries)

    def get(self, harness: str) -> Registration | None:
        return self._entries.get(harness)

    def list_entries(self) -> list[dict[str, Any]]:
        return [entry.public_dict() for entry in self._entries.values()]

    def check(self) -> dict[str, Any]:
        """Validate/resolve every entry; dry-instantiate external factories."""

        results: list[dict[str, Any]] = []
        for entry in self._entries.values():
            checks: dict[str, Any] = {
                "manifestValid": True,
                "entrypointResolved": False,
                "dryInstantiated": False,
            }
            errors: list[str] = []
            try:
                target = resolve_entrypoint(entry.entrypoint)
                checks["entrypointResolved"] = True
                if entry.source == "builtin":
                    checks["builtinRunnerPath"] = True
                    checks["builtinInstantiation"] = "runner constructs builtin clients itself; not dry-instantiated"
                else:
                    context = {key: None for key in CONTEXT_KEYS}
                    context.update(
                        {
                            "harness": entry.harness,
                            "manifest": entry.manifest,
                            "registry": self,
                            "dry_run": True,
                        }
                    )
                    instance = _call_entrypoint(target, context)
                    checks["dryInstantiated"] = True
                    try:
                        errors.extend(
                            _instance_validation_errors(entry.manifest, instance)
                        )
                    finally:
                        close = getattr(instance, "close", None)
                        if callable(close):
                            try:
                                close()
                            except Exception:
                                pass
            except RegistryError as error:
                errors.append(str(error))
            except Exception as error:  # noqa: BLE001 - factory fail closed
                errors.append(
                    f"factory/entrypoint failed: {type(error).__name__}: {error}"
                )
            results.append(
                {
                    "harness": entry.harness,
                    "adapterId": entry.adapter_id,
                    "entrypoint": entry.entrypoint,
                    "source": entry.source,
                    "manifestPath": _display_path(entry.manifest_path),
                    "checks": checks,
                    "errors": errors,
                    "valid": not errors,
                }
            )
        return {
            "ok": all(item["valid"] for item in results),
            "checks": results,
            "summary": {
                "checked": len(results),
                "valid": sum(1 for item in results if item["valid"]),
                "invalid": sum(1 for item in results if not item["valid"]),
                "builtin": sum(1 for item in results if item["source"] == "builtin"),
                "external": sum(1 for item in results if item["source"] == "external"),
                "dryInstantiated": sum(
                    1 for item in results if item["checks"]["dryInstantiated"]
                ),
            },
        }

    def create_external(
        self,
        harness: str,
        context: Mapping[str, Any] | None = None,
    ) -> Any:
        """Instantiate a registered external harness via its factory contract."""

        entry = self._entries.get(harness)
        if entry is None:
            raise RegistryError(
                f"harness {harness!r} is not registered; built-ins are codex/claude "
                "and external harnesses must be supplied with an explicit manifest"
            )
        if entry.source != "external":
            raise RegistryError(
                f"harness {harness!r} is built-in; the runner constructs builtins itself"
            )
        target = resolve_entrypoint(entry.entrypoint)
        full_context = {key: None for key in CONTEXT_KEYS}
        full_context.update(dict(context or {}))
        full_context.update(
            {
                "harness": harness,
                "manifest": entry.manifest,
                "registry": self,
                "dry_run": False,
            }
        )
        try:
            instance = _call_entrypoint(target, full_context)
        except Exception as error:  # noqa: BLE001
            raise RegistryError(
                f"external adapter factory {entry.entrypoint!r} failed: "
                f"{type(error).__name__}: {error}"
            ) from error
        errors = _instance_validation_errors(entry.manifest, instance)
        if errors:
            close = getattr(instance, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    pass
            raise RegistryError(
                f"external adapter {harness!r} failed contract validation: "
                + "; ".join(errors),
                errors=errors,
            )
        return instance


def _build_cli() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m node.adapters.registry",
        description=(
            "Explicit adapter manifest registry (Registry v0). Built-ins are "
            "codex/claude; external manifests are loaded only from --manifest "
            "or AC_HARNESS_MANIFESTS. No scanning, network or implicit selection."
        ),
    )
    parser.add_argument(
        "--list",
        action="store_true",
        help="list builtin + explicitly registered manifests",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help=(
            "validate manifests, resolve entrypoints, and dry-instantiate "
            "external factories (dry_run=True; no model turn)"
        ),
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="machine-readable JSON output",
    )
    parser.add_argument(
        "--manifest",
        "--adapter-manifest",
        dest="manifest",
        action="append",
        default=[],
        metavar="PATH",
        help=(
            "external manifest to register (repeatable); overrides "
            "AC_HARNESS_MANIFESTS for this invocation"
        ),
    )
    return parser


def run(argv: Sequence[str] | None = None) -> tuple[int, dict[str, Any], str]:
    parser = _build_cli()
    args = parser.parse_args(list(argv) if argv is not None else None)
    paths = (
        [Path(item).expanduser() for item in args.manifest]
        if args.manifest
        else manifest_paths_from_env()
    )
    try:
        registry = AdapterRegistry.load(paths)
    except RegistryError as error:
        report = {"ok": False, "error": str(error), "errors": error.errors}
        return 1, report, f"error: {error}\n"
    want_check = bool(args.check)
    want_list = bool(args.list) or not want_check
    report: dict[str, Any] = {
        "ok": True,
        "builtin": list(BUILTIN_HARNESSES),
        "externalManifestPaths": [_display_path(path) for path in paths],
        "externalHarnesses": list(registry.external_harnesses),
        "entries": registry.list_entries(),
    }
    lines: list[str] = []
    if want_list:
        entries = report["entries"]
        lines.append(
            f"adapter registry: {len(entries)} entries "
            f"({sum(1 for e in entries if e['source'] == 'builtin')} builtin, "
            f"{len(registry.external_harnesses)} external)"
        )
        for entry in entries:
            lines.append(
                f"[{entry['source']}] {entry['harness']} — {entry['adapterId']} "
                f"entrypoint={entry['entrypoint']} packaging={entry['packaging']} "
                f"source={entry['manifestPath']}"
            )
    if want_check:
        result = registry.check()
        report["check"] = result
        report["ok"] = bool(result["ok"])
        lines.append(
            "registry check: "
            f"{result['summary']['checked']} checked, "
            f"{result['summary']['valid']} valid, "
            f"{result['summary']['invalid']} invalid"
        )
        for item in result["checks"]:
            if item["valid"]:
                mark = "dry-instantiated" if item["checks"]["dryInstantiated"] else "builtin"
                lines.append(f"[ok] {item['harness']} — {item['entrypoint']} ({mark})")
            else:
                lines.append(f"[fail] {item['harness']} — {item['entrypoint']}")
                for error in item["errors"]:
                    lines.append(f"  - {error}")
    report["summary"] = {
        "ok": report["ok"],
        "builtin": len(BUILTIN_HARNESSES),
        "external": len(registry.external_harnesses),
    }
    if want_check:
        report["summary"].update(
            {
                key: value
                for key, value in report["check"]["summary"].items()
                if key != "ok"
            }
        )
    return (0 if report["ok"] else 1), report, "\n".join(lines) + ("\n" if lines else "")


def main(argv: Sequence[str] | None = None) -> int:
    code, report, text = run(argv)
    json_wanted = "--json" in (
        list(argv) if argv is not None else sys.argv[1:]
    )
    if json_wanted:
        print(json.dumps(report, indent=2, sort_keys=True, default=str))
    else:
        print(text, end="")
    return code


if __name__ == "__main__":
    sys.exit(main())

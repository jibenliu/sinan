"""Read the Host's pinned starter suites without executing project code."""
from __future__ import annotations

import hashlib
import json
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from node.core.domain.code_starter import separate_roots
from node.test_runs import MAX_CASES, parse_test_runner_config, fingerprint_tests

from .code_draft import CodeDraft
from .errors import HostError
from .profile_draft import ProfileDraft, stale_draft


def code_digest(draft: ProfileDraft) -> str:
    inputs = [draft.profile, draft.pack, draft.runner]
    return hashlib.sha256(json.dumps(inputs, sort_keys=True).encode()).hexdigest()


@dataclass(frozen=True)
class PinnedModule:
    engine: str
    source: str
    tests: str
    cwd: str
    cases: frozenset[str]
    digest: str

    @property
    def scope(self) -> tuple[str, str, str, str]:
        return self.engine, self.source, self.tests, self.cwd


def _modules(draft: ProfileDraft) -> tuple[PinnedModule, ...]:
    suites = parse_test_runner_config(draft.runner)
    scope, preserve, *protected = draft.pack["assertions"]
    [source] = scope["expected"]
    cases = preserve["expected"]
    main = suites[preserve["parameters"]["suite"]]
    [tests] = main.test_paths
    if (draft.pack["acceptanceId"] != "CODEUNIT" or scope["kind"] != "path_scope"
            or preserve["kind"] != "tests_preserve" or preserve["parameters"]["scopePaths"] != [source]
            or not separate_roots(source, tests) or not main.pinned_test_source_digest or main.test_source_dir
            or not isinstance(cases, list) or not 1 <= len(cases) <= MAX_CASES
            or any(not isinstance(case, str) or not case for case in cases) or len(set(cases)) != len(cases)
            or len(suites) != 1 + len(main.joint_suites)):
        raise ValueError("not a pinned code starter")
    if protected:
        [guard] = protected
        if guard["kind"] != "no_path_changes" or guard["expected"] != [tests]:
            raise ValueError("unexpected test boundary")
    elif (source, tests) != ("src/", "tests/"):
        # The original two-assertion template supported only the project root.
        raise ValueError("unrecognized legacy starter")
    modules = [PinnedModule(main.name, source, tests, main.cwd, frozenset(cases), main.pinned_test_source_digest)]
    for item in main.joint_suites:
        peer = suites[item.suite]
        # Only a built-in launcher may be a peer. Its final argument names the engine.
        modules.append(PinnedModule(peer.command[-1], item.source, peer.test_paths[0], peer.cwd,
                                    frozenset(item.cases), peer.pinned_test_source_digest))
    return tuple(modules)


@dataclass(frozen=True)
class ActiveCode:
    binding: tuple[str, ...]
    modules: tuple[PinnedModule, ...]

    @property
    def project_id(self) -> str:
        return self.binding[0]

    def view(self) -> dict[str, Any]:
        return {"activeSources": [m.source for m in self.modules], "activeEngines": [m.engine for m in self.modules]}

    def changed_sources(self, root: Path, plans: list[CodeDraft]) -> list[str]:
        """Read only previously approved test directories in a bounded, safe tree."""
        available = {(p.engine, p.write, p.tests, p.cwd) for p in plans if not p.blocked}
        changed = []
        for m in self.modules:
            if (m.engine, m.source, m.tests, m.cwd) in available:
                try:
                    if fingerprint_tests(root, m.tests) != m.digest:
                        changed.append(m.source)
                except (OSError, ValueError):
                    # A removed or unreadable test tree still requires a new probe.
                    changed.append(m.source)
        return changed

    def check_selection(self, selected: CodeDraft) -> None:
        # Peer IDs are positional. New checked dependencies can be appended, but
        # the write grant and every previously reviewed suite must keep their role.
        current = [m.scope for m in self.modules]
        requested = [(m.engine, m.write, m.tests, m.cwd) for m in selected.modules]
        if requested[:len(current)] != current:
            raise HostError("REFRESH_SCOPE_CHANGED", "Keep the existing modules and test engines.", status=409)

    def changes(self, checked: ProfileDraft) -> dict[str, int]:
        modules = _modules(checked)
        if [m.scope for m in modules[:len(self.modules)]] != [m.scope for m in self.modules]:
            raise stale_draft()
        added = removed = changed = 0
        for index, module in enumerate(modules):
            if index >= len(self.modules):
                added += len(module.cases)
                continue
            previous = self.modules[index]
            added += len(module.cases - previous.cases)
            removed += len(previous.cases - module.cases)
            changed += module.digest != previous.digest
        return {"added": added, "removed": removed, "changedModules": changed}


def active_code(data_dir: Path, record: dict[str, Any]) -> ActiveCode | None:
    """Explicit profiles are ineligible. Older Hosts used the same private
    generated layout without storing its digest in the registry."""
    path = Path(record["profilePath"])
    directory = path.parent
    if (record.get("hostCodeDigest", "") is None
            or path.name != "project.json" or directory.parent != data_dir
            or not directory.name.startswith("profile-")):
        return None
    try:
        if not stat.S_ISDIR(directory.lstat().st_mode):
            return None
        files = []
        for name in ("project.json", "checks.json", "runner.json"):
            file = directory / name
            info = file.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 8 * 1024 * 1024:
                return None
            files.append(json.loads(file.read_text(encoding="utf-8")))
        draft = ProfileDraft("", *files)
        if draft.profile != {
            "schemaVersion": "1", "source": record["sourcePath"],
            "workspace": {"defaultMode": "isolated_copy", "allowedModes": ["isolated_copy"]},
            "assertionPacks": ["checks.json"], "testRunnerConfig": "runner.json",
        }:
            return None
        digest = code_digest(draft)
        if record.get("hostCodeDigest", digest) != digest:
            return None
        binding = (record["projectId"], record["workerNodeId"], str(path), digest)
        return ActiveCode(binding, _modules(draft))
    except (OSError, KeyError, TypeError, ValueError, RecursionError):
        return None

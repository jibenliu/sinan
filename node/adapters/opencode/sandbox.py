"""Build a fixed native launcher. Paths are data, never profile source."""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

from node.core.application.guard import WritePolicy, normalize_rel_path

SANDBOX = "/usr/bin/sandbox-exec"

# The standalone CLI starts a private copy of itself on a dynamic localhost
# port. The network rules must apply to both processes. No shell, git, remote
# connection, project plugin, user config directory or shared OpenCode daemon.
_PROFILE = r"""
(version 1)
(allow default)
(deny network* process-exec file-write*)
(deny file-read* (subpath "/"))
(allow process-exec (literal (param "CLI")))
(allow file-read* (literal (param "CLI")) (literal "/")
    (subpath "/System/Library") (subpath "/usr/lib") (subpath "/usr/share/icu")
    (literal "/dev/random") (literal "/dev/urandom") (subpath (param "WORK")))
(allow file-read* file-write* (literal "/dev/null") (subpath (param "HOME")))
(allow network-bind network-inbound (local tcp "localhost:*"))
(allow network-outbound (remote tcp "localhost:*"))
"""
# Applied last, even if the goal grants a whole directory.
_EXCLUDE = r"""
(deny file-read* file-write* (require-all (subpath (param "WORK"))
    (regex #"/([.]git|[.]env[^/]*|[.]opencode|opencode[.]jsonc?|[.]agents|[.]claude|AGENTS[.]md|CLAUDE[.]md|bunfig[.]toml)(/|$)")))
"""


def _check_tree(work: Path) -> None:
    def fail(error: OSError) -> None:
        raise error

    for parent, dirs, files in os.walk(work, onerror=fail):
        for name in dirs + files:
            info = (Path(parent) / name).lstat()
            if stat.S_ISDIR(info.st_mode):
                continue
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError("OpenCode requires a link-free regular file tree")


def launcher(cli: Path, home: Path, work: Path, policy: WritePolicy) -> list[str]:
    if policy.invalid_paths or policy.conflicts:
        raise ValueError("invalid write policy")
    _check_tree(work)
    rules = [_PROFILE]
    params = {"CLI": cli, "HOME": home, "WORK": work}
    # A single approved file can require a directory that does not exist yet.
    # Allow only mkdir on those exact parents, never writes to their siblings.
    parents = set()
    for effect, group in (("allow", policy.allowed), ("deny", policy.denied)):
        for rule in group:
            if normalize_rel_path(rule.path) != rule.path:
                raise ValueError("noncanonical write policy")
            path = work / rule.path
            key = f"P{len(params)}"
            params[key] = path
            if effect == "allow":
                for ancestor in path.parents:
                    if ancestor == work or ancestor.is_dir() or ancestor in parents:
                        break
                    parents.add(ancestor)
                    slot = f"P{len(params)}"
                    params[slot] = ancestor
                    rules.append(
                        f'(allow file-write-create (require-all (vnode-type DIRECTORY) (literal (param "{slot}"))))'
                    )
            directory = effect == "deny" or rule.directory or path.is_dir()
            match = "subpath" if directory else "literal"
            rules.append(f'({effect} file-write* ({match} (param "{key}")))')
    rules.append(_EXCLUDE)
    argv = [SANDBOX, "-p", "\n".join(rules)]
    for name, value in params.items():
        argv.extend(["-D", f"{name}={value}"])
    return [*argv, str(cli)]


def environment(home: Path, url: str, model: str, policy: WritePolicy) -> dict[str, str]:
    config = {
        "enabled_providers": ["sinan"],
        "provider": {"sinan": {
            "name": "Sinan local",
            "npm": "@ai-sdk/openai-compatible",
            "options": {"baseURL": url, "apiKey": "offline"},
            "models": {model: {"name": model, "tool_call": True}},
        }},
        "model": f"sinan/{model}",
        "small_model": f"sinan/{model}",
        "permission": {
            "*": "deny",
            "external_directory": "deny",
            "read": "allow",
            "edit": "deny" if policy.read_only else "allow",
        },
        "agent": {"title": {"disable": True}, "summary": {"disable": True}},
        "lsp": False,
        "formatter": False,
        "snapshot": False,
        "share": "disabled",
        "autoupdate": False,
    }
    return {
        "HOME": str(home),
        "TMPDIR": str(home),
        "PATH": "/usr/bin:/bin",
        "OPENCODE_CONFIG_CONTENT": json.dumps(config),
        "OPENCODE_CONFIG_PROJECT_DISABLE": "1",
        "OPENCODE_DISABLE_MODELS_FETCH": "1",
        "OPENCODE_DISABLE_AUTOUPDATE": "1",
        "OPENCODE_DISABLE_CLAUDE_CODE": "1",
        "OPENCODE_DISABLE_FILEWATCHER": "1",
    }

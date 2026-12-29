#!/usr/bin/env python3
"""Pre-deployment checks for the Sinan pilot stack (formerly AgentConsistency).

Reads deploy/.env (or --env-file), validates configuration, TLS material,
OIDC/cookie secrets, node source/assertion mounts and renders the compose
configuration. It never prints secret values, never starts containers and
never modifies files.

Exit codes: 0 = all checks passed (warnings allowed), 1 = at least one failure.

Examples:

    python3 deploy/scripts/preflight.py
    python3 deploy/scripts/preflight.py --allow-example  # template validation
    python3 deploy/scripts/preflight.py --env-file /etc/sinan/pilot.env
"""

from __future__ import annotations

# Compatibility facade for the split implementation under ``preflight_lib/``:
#   preflight_lib/common.py  - constants, Check/Env, env parsing, path/mode helpers
#   preflight_lib/public.py  - public edge, placeholder, TLS and secret-file checks
#   preflight_lib/nodes.py   - node token, assertion mount and host-node profile checks
#   preflight_lib/compose.py - compose config check and collect_checks
#   preflight_lib/cli.py     - argparse parser and main() (re-exports --help epilog)
# The module docstring above is the historical CLI --help epilog (the CLI module
# carries the same text because argparse uses ``epilog=__doc__``).
#
# Retained verbatim so wildcard imports and attribute access keep exposing
# every historical module-level name after the split.
import argparse  # noqa: F401
import json  # noqa: F401
import os  # noqa: F401
import re  # noqa: F401
import shutil  # noqa: F401
import stat  # noqa: F401
import subprocess  # noqa: F401
import sys
from dataclasses import dataclass  # noqa: F401
from pathlib import Path
from typing import Mapping  # noqa: F401
from urllib.parse import urlsplit  # noqa: F401

SCRIPT_DIR = Path(__file__).resolve().parent
if __package__ in (None, ""):  # Direct script execution or PYTHONPATH import.
    _REPO_ROOT = Path(__file__).resolve().parents[2]
    if str(_REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(_REPO_ROOT))

from deploy.scripts.preflight_lib.cli import build_parser, main
from deploy.scripts.preflight_lib.common import (
    CONTAINER_ASSERTION_PREFIX,
    CONTAINER_CERT_PREFIX,
    HOST_PATTERN,
    PLACEHOLDER_PATTERN,
    REQUIRED_KEYS,
    Check,
    ComposeContext,
    DeployError,
    Env,
    _mode_warning,
    canonical,
    deploy_dir,
    parse_env_file,
    resolve_deploy_path,
)
from deploy.scripts.preflight_lib.compose import _check_compose_config, collect_checks
from deploy.scripts.preflight_lib.nodes import (
    _NODE_ID_RE,
    _check_host_node_profile,
    _check_node_mounts,
    _check_node_tokens,
    _node_map_token_problems,
)
from deploy.scripts.preflight_lib.public import (
    _check_placeholders,
    _check_public_edge,
    _check_secrets,
    _check_tls,
)


if __name__ == "__main__":
    raise SystemExit(main())

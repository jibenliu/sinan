"""Operator-side pilot metrics snapshot collector (Stage 22 M1).

Reads the existing read-only project overview (Q8
``GET /v1/projects/{project}/overview``) and appends a bounded, whitelisted
metrics snapshot to a local *sidecar* SQLite database. It never writes the
coordinator DB, never changes API/schema/state and stores no raw
goal/instruction/reason/boundFacts/evidence/actor detail.

Modes
-----
* collection (default ``--once`` or ``--loop``): fetch overview, validate its
  pinned shape with ``scripts.pilot_check.validate_overview_shape``, build a
  whitelist-only metrics object and upsert one row per ``(project, UTC bucket)``;
* range report (``--range 24h`` or ``--since/--until``): read-only report over
  the sidecar with first/last snapshots, count deltas, missing buckets and a
  wait-seconds trend;
* retention (``--retention-days N``): prune old buckets in the sidecar;
  **dry-run by default**, ``--apply`` actually deletes (optional ``--vacuum``).

Identity uses the same modes as ``pilot_check``: trusted headers
(``--actor``/``--projects``/``--roles``), dev ``--dev --actor`` (X-Actor), or
``--token`` bearer for an authenticating front proxy. Tokens and
Authorization headers are never printed; redirects are never followed.

Implementation lives in the ``scripts/metrics`` package and every historical
module-level name is re-exported from here:

* ``scripts.metrics.common``: constants, UTC clock/time helpers, canonical
  JSON/digest, whitelist normalization and bounded error output;
* ``scripts.metrics.build``: whitelist metrics builder and overview fetch;
* ``scripts.metrics.store``: sidecar SQLite schema, upsert and collection loop;
* ``scripts.metrics.range``: range/gap report and retention;
* ``scripts.metrics.cli``: argparse parser, mode validation and ``main``.
"""

from __future__ import annotations

import sys
from pathlib import Path

if __package__ in (None, ""):
    _REPO_ROOT = Path(__file__).resolve().parents[1]
    if str(_REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(_REPO_ROOT))

# Retained verbatim so wildcard imports and attribute access keep exposing
# every historical module-level name after the split.
import argparse
import hashlib
import json
import math
import os
import re
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping, Sequence
from urllib.parse import quote

from scripts import pilot_check

from scripts.metrics.common import (
    COLLECT_SCHEMA,
    DEFAULT_BUCKET_SECONDS,
    DEFAULT_INTERVAL_SECONDS,
    ERROR_SCHEMA,
    EXIT_ERROR,
    EXIT_OK,
    EXIT_USAGE,
    MAX_BUCKET_SECONDS,
    MAX_EXPECTED_BUCKETS,
    MAX_INTERVAL_SECONDS,
    MAX_MISSING_BUCKETS_LISTED,
    MAX_RANGE_SECONDS,
    MAX_RETENTION_DAYS,
    MAX_WAIT_TREND_ROWS,
    RANGE_SCHEMA,
    RETENTION_SCHEMA,
    SCHEMA_VERSION,
    TABLE,
    TOOL,
    USER_AGENT,
    _COUNT_FIXED_PATHS,
    _COUNT_MAP_PATHS,
    _canonical_json,
    _count_map,
    _emit_error,
    _iso_utc,
    _non_negative_int,
    _number_or_none,
    _parse_iso_utc,
    _utc_now,
    _wait_stat,
    bucket_start_for,
    metrics_digest,
)
from scripts.metrics.build import (
    build_metrics,
    fetch_overview,
)
from scripts.metrics.store import (
    _collect_one,
    _connect_read,
    _connect_write,
    _emit_collect,
    _ensure_private_file,
    _has_samples_table,
    _human_collect,
    run_collect,
    upsert_sample,
)
from scripts.metrics.range import (
    _count_entries,
    _human_range,
    _parse_duration,
    _row_view,
    build_range_report,
    run_retention,
)
from scripts.metrics.cli import (
    _positive_float,
    _positive_int,
    _validate_args,
    build_parser,
    main,
)


if __name__ == "__main__":
    raise SystemExit(main())

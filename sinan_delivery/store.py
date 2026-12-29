"""Local state, path safety, atomic writes and workspace initialisation.

This module deliberately knows nothing about Sinan's Python internals.  The
delivery state is a small JSON/Markdown tree rooted at
``<project>/.sinan-delivery/`` and is always written atomically.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from .errors import DeliveryError

DATA_DIRNAME = ".sinan-delivery"
SCHEMA_VERSION = 1

ROLES = ("research", "product", "architecture")
REQUIRED_PLAN_ROLES = ("product", "architecture")
ALL_SKILLS = (
    "research",
    "product",
    "architecture",
    "developer",
    "tester",
    "facilitator",
)

CAMPAIGN_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
CANDIDATE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,100}$")
TASK_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")

MAX_ARTIFACT_BYTES = 1_048_576
MAX_INPUT_BYTES = 1_048_576
MAX_BODY_BYTES = 65_536
MAX_SKILL_BYTES = 262_144
MAX_STATE_BYTES = 8_388_608
MAX_RESPONSE_BYTES = 8_388_608
MEMORY_PROMPT_CHARS = 6000
MEMORY_PROMPT_ENTRIES = 20

AGENT_DEFAULT_TIMEOUT = 300.0
AGENT_MAX_TIMEOUT = 86_400.0
AGENT_DEFAULT_MAX_OUTPUT_BYTES = 2_000_000
AGENT_MAX_OUTPUT_BYTES = 16_000_000
HTTP_DEFAULT_TIMEOUT = 15.0
HTTP_MAX_TIMEOUT = 600.0

MAX_TITLE_CHARS = 200
MAX_DESCRIPTION_CHARS = 20_000
MAX_LABEL_CHARS = 200
MAX_TAGS = 20
MAX_TAG_CHARS = 40
MAX_GOAL_INSTRUCTION_CHARS = 600


# ---------------------------------------------------------------------------
# Time


def utc_now(now: str | None = None) -> datetime:
    """Return an aware UTC datetime.

    ``now`` (when supplied) and the ``SINAN_DELIVERY_NOW`` environment
    variable make timestamps and generated IDs deterministic for tests.
    """

    raw = now if now is not None else os.environ.get("SINAN_DELIVERY_NOW")
    if raw:
        text = raw.strip()
        try:
            if text.endswith("Z"):
                text = text[:-1] + "+00:00"
            parsed = datetime.fromisoformat(text)
        except ValueError as exc:
            raise DeliveryError(
                "时间格式无效（需要 ISO-8601，例如 2026-01-02T03:04:05Z）"
            ) from exc
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    return datetime.now(timezone.utc)


def now_iso(now: str | None = None) -> str:
    """UTC timestamp with second precision, e.g. ``2026-01-02T03:04:05Z``."""

    return utc_now(now).strftime("%Y-%m-%dT%H:%M:%SZ")


def compact_stamp(now: str | None = None) -> str:
    """Compact UTC timestamp used in generated IDs."""

    return utc_now(now).strftime("%Y%m%dT%H%M%SZ")


# ---------------------------------------------------------------------------
# Validation helpers


def _has_control(value: str) -> bool:
    return any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value)


def validate_human_name(value: Any, field: str = "--by") -> str:
    if not isinstance(value, str):
        raise DeliveryError(f"{field} 必须是非空文本")
    text = value.strip()
    if not text:
        raise DeliveryError(f"{field} 必须是非空文本")
    if len(text) > MAX_LABEL_CHARS:
        raise DeliveryError(f"{field} 过长（最多 {MAX_LABEL_CHARS} 字符）")
    if _has_control(text):
        raise DeliveryError(f"{field} 不能包含控制字符")
    return text


def validate_actor(value: Any) -> str:
    if not isinstance(value, str):
        raise DeliveryError("actor 必须是文本")
    text = value.strip()
    if not text:
        raise DeliveryError("actor 不能为空")
    if len(text) > MAX_LABEL_CHARS or not re.fullmatch(r"[\x21-\x7e]{1,200}", text):
        raise DeliveryError(
            "actor 必须是 1–200 个可见 ASCII 字符（X-Actor 开发身份），不能含空格或控制字符"
        )
    return text


def validate_project_id(value: Any) -> str:
    if not isinstance(value, str):
        raise DeliveryError("project 必须是文本")
    text = value.strip()
    if not text:
        raise DeliveryError("project 不能为空")
    if len(text) > MAX_LABEL_CHARS:
        raise DeliveryError(f"project 过长（最多 {MAX_LABEL_CHARS} 字符）")
    if _has_control(text):
        raise DeliveryError("project 不能包含控制字符")
    return text


def normalize_api_url(value: Any) -> str:
    """Validate an API base URL without credentials, query or fragment.

    The URL is only ever used with GET.  Rejecting userinfo/query/fragment
    keeps credentials out of saved state and prevents accidental token
    logging.  A path prefix is allowed (for an API mounted below a prefix).
    """

    if not isinstance(value, str):
        raise DeliveryError("apiUrl 必须是文本")
    text = value.strip()
    if not text:
        raise DeliveryError("apiUrl 不能为空")
    if any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in text):
        raise DeliveryError("apiUrl 不能包含空白或控制字符")
    parts = urlsplit(text)
    if parts.scheme not in {"http", "https"}:
        raise DeliveryError("apiUrl 必须以 http:// 或 https:// 开头")
    if not parts.hostname:
        raise DeliveryError("apiUrl 缺少主机名")
    if parts.username is not None or parts.password is not None:
        raise DeliveryError(
            "apiUrl 不能包含用户名或密码；本工具只支持 X-Actor 开发身份，不保存其他凭据"
        )
    if parts.query or parts.fragment:
        raise DeliveryError("apiUrl 不能包含查询参数或片段（避免把凭据写进状态）")
    try:
        parts.port  # type: ignore[attr-defined]
    except ValueError as exc:
        raise DeliveryError("apiUrl 的端口无效") from exc
    path = parts.path.rstrip("/")
    if path and any(seg == ".." for seg in path.split("/")):
        raise DeliveryError("apiUrl 的路径不能包含 '..'")
    return urlunsplit((parts.scheme, parts.netloc, path, "", ""))


def validate_campaign_id(campaign_id: Any) -> str:
    if not isinstance(campaign_id, str) or not CAMPAIGN_ID_RE.fullmatch(campaign_id):
        raise DeliveryError(
            "campaign id 非法：只允许小写字母、数字和连字符，以字母/数字开头，最长 64 字符"
        )
    return campaign_id


def validate_candidate_id(candidate_id: Any) -> str:
    if not isinstance(candidate_id, str) or not CANDIDATE_ID_RE.fullmatch(candidate_id):
        raise DeliveryError(
            "candidate id 非法：只允许字母、数字、下划线和连字符，以字母/数字开头，最长 101 字符"
        )
    return candidate_id


def validate_task_id(task_id: Any) -> str:
    if not isinstance(task_id, str) or not TASK_ID_RE.fullmatch(task_id):
        raise DeliveryError(
            "taskId 非法：只允许字母、数字以及 . _ : -，以字母/数字开头，最长 128 字符"
        )
    return task_id


def validate_role(role: Any) -> str:
    if role not in ROLES:
        raise DeliveryError(
            f"未知角色 {role!r}；MVP 只支持起草 {', '.join(ROLES)}；"
            "developer/tester 的执行与验证交给 Sinan"
        )
    return role


def validate_title(title: Any) -> str:
    if not isinstance(title, str):
        raise DeliveryError("标题必须是文本")
    text = title.strip()
    if not text:
        raise DeliveryError("标题不能为空")
    if len(text) > MAX_TITLE_CHARS:
        raise DeliveryError(f"标题过长（最多 {MAX_TITLE_CHARS} 字符）")
    if _has_control(text):
        raise DeliveryError("标题不能包含控制字符（换行等）")
    return text


def validate_description(description: Any) -> str:
    if description is None:
        return ""
    if not isinstance(description, str):
        raise DeliveryError("描述必须是文本")
    if "\x00" in description:
        raise DeliveryError("描述不能包含 NUL")
    if len(description) > MAX_DESCRIPTION_CHARS:
        raise DeliveryError(f"描述过长（最多 {MAX_DESCRIPTION_CHARS} 字符）")
    return description.strip()


def validate_tags(tags: Any) -> list[str]:
    if tags is None:
        return []
    if isinstance(tags, str):
        raw_items = [tags]
    elif isinstance(tags, (list, tuple)):
        raw_items = []
        for item in tags:
            if not isinstance(item, str):
                raise DeliveryError("tags 必须是文本")
            raw_items.extend(item.split(","))
    else:
        raise DeliveryError("tags 必须是文本列表")
    result: list[str] = []
    seen: set[str] = set()
    for raw in raw_items:
        tag = raw.strip().lower()
        if not tag:
            continue
        if len(tag) > MAX_TAG_CHARS:
            raise DeliveryError(f"tag 过长（最多 {MAX_TAG_CHARS} 字符）: {tag[:20]}…")
        if _has_control(tag):
            raise DeliveryError("tag 不能包含控制字符")
        if tag not in seen:
            seen.add(tag)
            result.append(tag)
    if len(result) > MAX_TAGS:
        raise DeliveryError(f"tags 过多（最多 {MAX_TAGS} 个）")
    return result


def slugify(text: str, *, max_len: int = 32) -> str:
    normalized = unicodedata.normalize("NFKD", text)
    ascii_text = normalized.encode("ascii", "ignore").decode("ascii").lower()
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_text).strip("-")
    slug = re.sub(r"-+", "-", slug)
    if not slug:
        slug = "campaign"
    slug = slug[:max_len].strip("-")
    return slug or "campaign"


def validate_positive_timeout(value: Any, *, field: str, maximum: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise DeliveryError(f"{field} 必须是数字") from exc
    if not number > 0:
        raise DeliveryError(f"{field} 必须大于 0")
    if number > maximum:
        raise DeliveryError(f"{field} 过大（上限 {maximum:g} 秒）")
    return number


def validate_output_limit(value: Any) -> int:
    if isinstance(value, bool):
        raise DeliveryError("输出上限必须是整数")
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise DeliveryError("输出上限必须是整数") from exc
    if number <= 0:
        raise DeliveryError("输出上限必须大于 0")
    if number > AGENT_MAX_OUTPUT_BYTES:
        raise DeliveryError(f"输出上限过大（最多 {AGENT_MAX_OUTPUT_BYTES} 字节）")
    return number


# ---------------------------------------------------------------------------
# Paths and containment


def resolve_root(root: str | os.PathLike[str] | None = None) -> Path:
    candidate = Path(root).expanduser() if root else Path.cwd()
    return candidate.resolve()


def data_dir(root: str | os.PathLike[str]) -> Path:
    return Path(root).resolve() / DATA_DIRNAME


def config_path(root: str | os.PathLike[str]) -> Path:
    return data_dir(root) / "config.json"


def ensure_within(base: Path, target: Path, *, what: str = "路径") -> Path:
    """Resolve ``target`` (following existing symlinks) and require it in base."""

    base_resolved = base.resolve()
    target_resolved = target.resolve()
    if target_resolved != base_resolved and base_resolved not in target_resolved.parents:
        raise DeliveryError(f"{what}越界（不在允许的目录内）")
    return target_resolved


def campaigns_dir(root: str | os.PathLike[str]) -> Path:
    base = data_dir(root) / "campaigns"
    base.mkdir(parents=True, exist_ok=True)
    return base


def campaign_dir(root: str | os.PathLike[str], campaign_id: str) -> Path:
    cid = validate_campaign_id(campaign_id)
    base_resolved = (data_dir(root) / "campaigns").resolve()
    target = base_resolved / cid
    resolved = target.resolve()
    if base_resolved not in resolved.parents:
        raise DeliveryError("campaign 路径越界")
    return target


def existing_campaign_dir(root: str | os.PathLike[str], campaign_id: str) -> Path:
    target = campaign_dir(root, campaign_id)
    if not target.is_dir():
        raise DeliveryError(f"campaign 不存在: {campaign_id}")
    return target


def candidates_dir(root: str | os.PathLike[str]) -> Path:
    base = data_dir(root) / "memory" / "candidates"
    base.mkdir(parents=True, exist_ok=True)
    return base


def candidate_path(root: str | os.PathLike[str], candidate_id: str) -> Path:
    cid = validate_candidate_id(candidate_id)
    base_resolved = (data_dir(root) / "memory" / "candidates").resolve()
    target = base_resolved / f"{cid}.json"
    resolved = target.resolve()
    if base_resolved not in resolved.parents:
        raise DeliveryError("candidate 路径越界")
    return target


def memory_dir(root: str | os.PathLike[str]) -> Path:
    return data_dir(root) / "memory"


def skills_dir(root: str | os.PathLike[str]) -> Path:
    return data_dir(root) / "skills"


# ---------------------------------------------------------------------------
# Hashing and bounded reads


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: str | os.PathLike[str], *, limit: int | None = None) -> str:
    digest = hashlib.sha256()
    total = 0
    with open(path, "rb") as handle:
        while True:
            chunk = handle.read(1_048_576)
            if not chunk:
                break
            total += len(chunk)
            if limit is not None and total > limit:
                raise DeliveryError(f"文件过大（上限 {limit} 字节）: {path}")
            digest.update(chunk)
    return digest.hexdigest()


def read_limited_bytes(
    path: str | os.PathLike[str],
    limit: int,
    what: str,
) -> bytes:
    p = Path(path)
    if not p.exists():
        raise DeliveryError(f"{what}不存在: {p}")
    if not p.is_file():
        raise DeliveryError(f"{what}不是普通文件: {p}")
    try:
        with open(p, "rb") as handle:
            data = handle.read(limit + 1)
    except OSError as exc:
        raise DeliveryError(f"无法读取{what}: {p}: {exc.strerror or exc}") from exc
    if len(data) > limit:
        raise DeliveryError(f"{what}过大（上限 {limit} 字节）: {p}")
    return data


def decode_utf8(data: bytes, what: str, *, strip_bom: bool = False) -> str:
    encoding = "utf-8-sig" if strip_bom else "utf-8"
    try:
        return data.decode(encoding)
    except UnicodeDecodeError as exc:
        raise DeliveryError(f"{what}不是合法 UTF-8 文本") from exc


def read_text_limited(
    path: str | os.PathLike[str],
    limit: int,
    what: str,
    *,
    strip_bom: bool = False,
) -> str:
    return decode_utf8(read_limited_bytes(path, limit, what), what, strip_bom=strip_bom)


def read_json_file(
    path: str | os.PathLike[str],
    what: str,
    *,
    limit: int = MAX_STATE_BYTES,
) -> Any:
    raw = read_limited_bytes(path, limit, what)
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise DeliveryError(f"{what} JSON 损坏或不是 UTF-8: {path}") from exc


# ---------------------------------------------------------------------------
# Atomic writes


def atomic_write_bytes(path: str | os.PathLike[str], data: bytes) -> None:
    """Write bytes to a sibling temp file, fsync, then replace atomically."""

    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent)
    )
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, target)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def atomic_write_text(path: str | os.PathLike[str], text: str) -> None:
    atomic_write_bytes(path, text.encode("utf-8"))


def json_bytes(value: Any) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2, sort_keys=False) + "\n").encode(
        "utf-8"
    )


def atomic_write_json(path: str | os.PathLike[str], value: Any) -> None:
    atomic_write_bytes(path, json_bytes(value))


# ---------------------------------------------------------------------------
# Config and workspace initialisation


def _initial_memory_text(kind: str) -> str:
    label = "决策" if kind == "decision" else "教训"
    return (
        f"# 共享{label}记忆（人工批准）\n\n"
        f"> 这里只保存经人工 `promote` 的{label}。候选记忆在 `memory/candidates/`，"
        "绝不会被注入提示词。\n"
        "> 机器追加的条目以 `<!-- sinan-delivery-candidate: ... -->` 和 `## 标题` 开头；"
        "手工添加条目也请使用 `## 标题`。\n"
        "> 此文件是共享事实的单一来源，不复制到各角色；角色技能放在 `skills/`。\n"
    )


def memory_header(kind: str) -> str:
    return _initial_memory_text(kind)


def load_config(root: str | os.PathLike[str]) -> dict[str, Any]:
    path = config_path(root)
    if not path.exists():
        raise DeliveryError(
            f"尚未初始化交付工作区（缺少 {path}）。请先运行: python -m sinan_delivery --root <项目根> init"
        )
    cfg = read_json_file(path, "配置文件 config.json")
    if not isinstance(cfg, dict):
        raise DeliveryError(f"配置文件格式无效（应为 JSON 对象）: {path}")
    if cfg.get("schemaVersion") != SCHEMA_VERSION:
        raise DeliveryError(
            f"配置文件 schemaVersion={cfg.get('schemaVersion')!r} 不受支持（期望 {SCHEMA_VERSION}）"
        )
    for key in ("apiUrl", "projectId", "actor"):
        value = cfg.get(key)
        if value is None:
            continue
        if not isinstance(value, str):
            raise DeliveryError(f"配置项 {key} 必须是字符串或 null")
        if key == "apiUrl" and value:
            normalize_api_url(value)
        if key == "projectId" and value:
            validate_project_id(value)
        if key == "actor" and value:
            validate_actor(value)
    return cfg


def save_config(root: str | os.PathLike[str], cfg: dict[str, Any], now: str | None = None) -> None:
    cfg = dict(cfg)
    cfg["schemaVersion"] = SCHEMA_VERSION
    cfg["updatedAt"] = now_iso(now)
    atomic_write_json(config_path(root), cfg)


def builtin_skills_dir() -> Path:
    return Path(__file__).resolve().parent / "skills"


def init_workspace(
    root: str | os.PathLike[str] | None = None,
    *,
    api_url: str | None = None,
    project_id: str | None = None,
    actor: str | None = None,
    now: str | None = None,
) -> dict[str, Any]:
    """Create/refresh the local workspace without overwriting human content."""

    root_path = resolve_root(root)
    data_path = root_path / DATA_DIRNAME
    if data_path.exists() and not data_path.is_dir():
        raise DeliveryError(f"状态路径存在但不是目录: {data_path}")

    existing: dict[str, Any] | None = None
    if config_path(root_path).exists():
        # Validate before touching anything, and never overwrite a corrupt file.
        existing = load_config(root_path)

    normalized_url = normalize_api_url(api_url) if api_url is not None else None
    normalized_project = validate_project_id(project_id) if project_id is not None else None
    normalized_actor = validate_actor(actor) if actor is not None else None
    # Validate the injectable clock before touching the workspace, so a bad
    # SINAN_DELIVERY_NOW cannot leave a half-initialised tree.
    timestamp = now_iso(now)

    created: list[str] = []
    kept: list[str] = []
    data_path.mkdir(parents=True, exist_ok=True)
    for relative in ("memory/candidates", "skills", "campaigns"):
        directory = data_path / relative
        if not directory.is_dir():
            directory.mkdir(parents=True, exist_ok=True)
            created.append(relative + "/")
        else:
            kept.append(relative + "/")

    for kind, relative in (("decision", "memory/decisions.md"), ("lesson", "memory/lessons.md")):
        target = data_path / relative
        if target.exists():
            if not target.is_file():
                raise DeliveryError(f"{relative} 存在但不是文件")
            kept.append(relative)
        else:
            atomic_write_text(target, _initial_memory_text(kind))
            created.append(relative)

    builtin_dir = builtin_skills_dir()
    for role in ALL_SKILLS:
        source = builtin_dir / f"{role}.md"
        target = data_path / "skills" / f"{role}.md"
        if not source.is_file():
            raise DeliveryError(f"内置技能文件缺失: {source}")
        if target.exists():
            if not target.is_file():
                raise DeliveryError(f"技能文件路径不是普通文件: {target}")
            kept.append(f"skills/{role}.md")
            continue
        atomic_write_bytes(target, source.read_bytes())
        created.append(f"skills/{role}.md")

    config_existed = config_path(root_path).exists()
    cfg = dict(existing) if existing is not None else {
        "schemaVersion": SCHEMA_VERSION,
        "apiUrl": None,
        "projectId": None,
        "actor": None,
        "createdAt": timestamp,
        "updatedAt": timestamp,
    }
    changed = not config_existed
    for key, value in (
        ("apiUrl", normalized_url),
        ("projectId", normalized_project),
        ("actor", normalized_actor),
    ):
        if value is not None and cfg.get(key) != value:
            cfg[key] = value
            changed = True
    if changed:
        cfg["updatedAt"] = timestamp
        atomic_write_json(config_path(root_path), cfg)
        if config_existed:
            kept.append("config.json")
        else:
            created.append("config.json")
    else:
        kept.append("config.json")

    # Lazy import: validation.py itself builds on this module's storage helpers.
    from .validation import ensure_workspace_registry

    registry_info = ensure_workspace_registry(root_path)
    if registry_info["created"]:
        created.append(registry_info["path"])
    else:
        kept.append(registry_info["path"])

    return {
        "root": str(root_path),
        "dataRoot": str(data_path),
        "configPath": str(config_path(root_path)),
        "created": created,
        "kept": kept,
        "config": {
            "apiUrl": cfg.get("apiUrl"),
            "projectId": cfg.get("projectId"),
            "actor": cfg.get("actor"),
            "createdAt": cfg.get("createdAt"),
            "updatedAt": cfg.get("updatedAt"),
        },
    }


# ---------------------------------------------------------------------------
# Campaign state


def initial_stages(now: str | None = None) -> dict[str, dict[str, Any]]:
    timestamp = now_iso(now)
    stages: dict[str, dict[str, Any]] = {
        "research": {"status": "pending", "optional": True, "updatedAt": timestamp},
        "product": {"status": "pending", "updatedAt": timestamp},
        "architecture": {"status": "pending", "updatedAt": timestamp},
        "build": {"status": "pending", "updatedAt": timestamp},
        "acceptance": {"status": "pending", "updatedAt": timestamp},
        "learn": {"status": "pending", "updatedAt": timestamp},
    }
    return stages


def new_campaign_state(
    campaign_id: str,
    title: str,
    description: str,
    *,
    now: str | None = None,
) -> dict[str, Any]:
    timestamp = now_iso(now)
    return {
        "schemaVersion": SCHEMA_VERSION,
        "id": campaign_id,
        "title": title,
        "description": description,
        "createdAt": timestamp,
        "updatedAt": timestamp,
        "stages": initial_stages(now),
        "artifacts": {},
        "prompts": {},
        "gate": None,
        "handoff": None,
        "link": None,
        "memoryCandidates": [],
        "feedback": [],
        "validation": None,
    }


def campaign_state_path(root: str | os.PathLike[str], campaign_id: str) -> Path:
    return existing_campaign_dir(root, campaign_id) / "campaign.json"


def load_campaign_state(root: str | os.PathLike[str], campaign_id: str) -> dict[str, Any]:
    cid = validate_campaign_id(campaign_id)
    directory = existing_campaign_dir(root, cid)
    path = directory / "campaign.json"
    if not path.exists():
        raise DeliveryError(f"活动状态文件缺失: {cid}/campaign.json")
    state = read_json_file(path, f"活动状态 {cid}/campaign.json")
    if not isinstance(state, dict):
        raise DeliveryError(f"活动状态格式无效（应为 JSON 对象）: {cid}/campaign.json")
    if state.get("schemaVersion") != SCHEMA_VERSION:
        raise DeliveryError(f"活动 {cid} 的 schemaVersion 不受支持")
    if state.get("id") != cid:
        raise DeliveryError(f"活动状态 id 与目录不一致: {cid}/campaign.json")
    if not isinstance(state.get("stages"), dict):
        raise DeliveryError(f"活动状态缺少 stages 对象: {cid}/campaign.json")
    return state


def save_campaign_state(
    root: str | os.PathLike[str],
    state: dict[str, Any],
    *,
    now: str | None = None,
) -> None:
    cid = validate_campaign_id(state.get("id"))
    state = dict(state)
    state["schemaVersion"] = SCHEMA_VERSION
    state["updatedAt"] = now_iso(now)
    directory = existing_campaign_dir(root, cid)
    atomic_write_json(directory / "campaign.json", state)


def iter_campaign_states(root: str | os.PathLike[str]) -> list[dict[str, Any]]:
    base = data_dir(root) / "campaigns"
    if not base.exists():
        return []
    if not base.is_dir():
        raise DeliveryError(f"campaigns 路径不是目录: {base}")
    states: list[dict[str, Any]] = []
    for child in sorted(base.iterdir(), key=lambda item: item.name):
        if child.name.startswith("."):
            continue
        if not child.is_dir():
            continue
        if not CAMPAIGN_ID_RE.fullmatch(child.name):
            continue
        states.append(load_campaign_state(root, child.name))
    return states


def require_initialized(root: str | os.PathLike[str]) -> dict[str, Any]:
    return load_config(root)

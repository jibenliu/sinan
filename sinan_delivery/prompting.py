"""Role-mode prompt construction: skill + brief + prior artifacts + approved memory."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

from .errors import DeliveryError
from .memory import build_memory_section
from .store import (
    ALL_SKILLS,
    MAX_ARTIFACT_BYTES,
    MAX_INPUT_BYTES,
    MAX_SKILL_BYTES,
    MEMORY_PROMPT_CHARS,
    ROLES,
    builtin_skills_dir,
    decode_utf8,
    ensure_within,
    existing_campaign_dir,
    read_limited_bytes,
    sha256_bytes,
    skills_dir,
    validate_role,
)

ROLE_LABELS = {"research": "调研", "product": "产品", "architecture": "架构"}
MAX_PROMPT_BYTES = 4_000_000

_SKILL_VERSION_RE = re.compile(
    r"^(?:version|技能版本)[ \t]*[:：][ \t]*([^\s#]+)", re.IGNORECASE | re.MULTILINE
)

_OUTPUT_REQUIREMENTS = {
    "research": """输出一份调研记录（Markdown），至少包含：

## 发现
## 证据与出处
## 未知与风险
## 对产品/架构的建议

要求：区分“事实/证据”“推断/假设”“未知”；引用活动内提供的材料时写明文件或工件；没有依据的内容不要写成事实。不访问或编造外部来源。""",
    "product": """输出一份产品文档（Markdown），至少包含：

## 范围
（说明目标、用户/使用场景、纳入范围；可以另设“## 非目标”。）
## 关键假设
（列出为理解需求而作出的隐含业务假设；不要当作已确认事实。）
## 验收标准
（写成可被人和 Sinan 验收证据逐条核对的条件；优先可观察、可测试的表述。）
## 风险与未决问题
## 未知与待确认
（保留未知项；需要人工确认的问题单独列出，不要自行补全。）

要求：区分明确要求、隐含假设和未知；不要把架构方案细节混入范围；不要承诺 MVP 边界外能力；不要自行批准。""",
    "architecture": """输出一份架构方案（Markdown），至少包含：

## 架构约束
## 关键假设与未决问题
## 方案与组件
## 接口与数据
## 验收对应
## 风险与取舍

要求：逐条回应 product 工件的范围与验收标准；显式区分已确认事实、假设与未知；明确依赖、接口、数据流、失败处理与约束来源；不要修改断言包、approval 策略或 maker-checker 设置；只设计，不执行。""",
}


def _feedback_prompt_block(state: dict[str, Any]) -> str:
    raw = state.get("feedback")
    if not isinstance(raw, list):
        return ""
    entries = [item for item in raw if isinstance(item, dict)]
    if not entries:
        return ""
    lines: list[str] = []
    budget = 6000
    for item in entries[-20:]:
        identifier = str(item.get("id") or "?")
        kind = str(item.get("kind") or "?")
        by = str(item.get("by") or "?")
        at = str(item.get("recordedAt") or "?")
        status = str(item.get("status") or "?")
        question = item.get("question")
        text = str(item.get("text") or "")
        block_lines = [
            f"- [{identifier}] {kind} · by {by} · {at} · {status}",
        ]
        if isinstance(question, str) and question.strip():
            block_lines.append(f"  问题: {question.strip()[:1000]}")
        block_lines.append(f"  内容: {text[:2500]}")
        block = "\n".join(block_lines)
        if len(block) > budget:
            if not lines:
                lines.append(block[:budget] + "…（截断）")
            break
        lines.append(block)
        budget -= len(block)
    return "\n\n".join(lines)


def artifact_rel(role: str) -> str:
    validate_role(role)
    return f"artifacts/{role}.md"


def prompt_rel(role: str) -> str:
    validate_role(role)
    return f"prompts/{role}.md"


def artifact_path(root: str | os.PathLike[str], campaign_id: str, role: str) -> Path:
    validate_role(role)
    base = existing_campaign_dir(root, campaign_id)
    target = base / "artifacts" / f"{role}.md"
    ensure_within(base, target, what="工件路径")
    return target


def prompt_path(root: str | os.PathLike[str], campaign_id: str, role: str) -> Path:
    validate_role(role)
    base = existing_campaign_dir(root, campaign_id)
    target = base / "prompts" / f"{role}.md"
    ensure_within(base, target, what="提示词路径")
    return target


def brief_path(root: str | os.PathLike[str], campaign_id: str) -> Path:
    base = existing_campaign_dir(root, campaign_id)
    target = base / "brief.md"
    ensure_within(base, target, what="简报路径")
    return target


def read_brief(root: str | os.PathLike[str], campaign_id: str) -> dict[str, Any]:
    path = brief_path(root, campaign_id)
    if not path.exists():
        raise DeliveryError(
            f"brief.md 缺失: {campaign_id}/brief.md；请恢复活动简报后再起草"
        )
    if not path.is_file():
        raise DeliveryError(f"brief.md 不是普通文件: {campaign_id}/brief.md")
    raw = read_limited_bytes(path, MAX_INPUT_BYTES, "brief.md")
    text = decode_utf8(raw, "brief.md", strip_bom=True)
    if not text.strip():
        raise DeliveryError(f"brief.md 为空: {campaign_id}/brief.md")
    return {
        "role": "brief",
        "path": "brief.md",
        "sha256": sha256_bytes(raw),
        "bytes": len(raw),
        "text": text,
    }


def read_artifact(
    root: str | os.PathLike[str],
    campaign_id: str,
    role: str,
    *,
    required: bool = False,
) -> dict[str, Any] | None:
    path = artifact_path(root, campaign_id, role)
    if not path.exists():
        if required:
            raise DeliveryError(
                f"缺少工件 artifacts/{role}.md；请先起草/导入该工件"
            )
        return None
    if not path.is_file():
        raise DeliveryError(f"工件路径不是普通文件: artifacts/{role}.md")
    raw = read_limited_bytes(path, MAX_ARTIFACT_BYTES, f"工件 artifacts/{role}.md")
    text = decode_utf8(raw, f"工件 artifacts/{role}.md", strip_bom=True)
    if not text.strip():
        raise DeliveryError(f"工件为空: artifacts/{role}.md")
    return {
        "role": role,
        "path": f"artifacts/{role}.md",
        "sha256": sha256_bytes(raw),
        "bytes": len(raw),
        "text": text,
    }


def load_skill(root: str | os.PathLike[str], role: str) -> dict[str, Any]:
    """Project override in ``.sinan-delivery/skills/`` or package builtin."""

    if role not in ALL_SKILLS:
        raise DeliveryError(f"未知技能: {role}")
    project = skills_dir(root) / f"{role}.md"
    if project.exists():
        if not project.is_file():
            raise DeliveryError(f"技能路径不是普通文件: .sinan-delivery/skills/{role}.md")
        raw = read_limited_bytes(
            project, MAX_SKILL_BYTES, f"项目技能 skills/{role}.md"
        )
        source = "project"
        display_path = f".sinan-delivery/skills/{role}.md"
        text = decode_utf8(raw, f"项目技能 skills/{role}.md", strip_bom=True)
        if not text.strip():
            raise DeliveryError(
                f"项目技能文件为空: .sinan-delivery/skills/{role}.md；"
                "请填入内容或删除文件以回退到内置技能"
            )
    else:
        builtin = builtin_skills_dir() / f"{role}.md"
        if not builtin.is_file():
            raise DeliveryError(f"内置技能缺失: {role}.md")
        raw = read_limited_bytes(builtin, MAX_SKILL_BYTES, f"内置技能 {role}.md")
        source = "builtin"
        display_path = f"sinan_delivery/skills/{role}.md"
        text = decode_utf8(raw, f"内置技能 {role}.md", strip_bom=True)
    version_match = _SKILL_VERSION_RE.search(text)
    return {
        "role": role,
        "source": source,
        "path": display_path,
        "sha256": sha256_bytes(raw),
        "bytes": len(raw),
        "version": version_match.group(1) if version_match else "unversioned",
        "text": text,
    }


def build_prompt(
    root: str | os.PathLike[str],
    state: dict[str, Any],
    role: str,
) -> dict[str, Any]:
    """Render a role-mode prompt.

    Only approved memory (via ``build_memory_section``) can reach this prompt.
    Pending/rejected candidates are not read here at all.
    """

    validate_role(role)
    campaign_id = state["id"]
    title = state.get("title") or campaign_id
    description = state.get("description") or ""

    brief = read_brief(root, campaign_id)
    product = read_artifact(root, campaign_id, "product")
    if role == "architecture" and product is None:
        raise DeliveryError(
            "架构起草需要 product 工件已存在（artifacts/product.md）；"
            f"请先运行 draft {campaign_id} product --input <文件> 或 --agent-cmd/仅生成提示词，"
            "待 product 工件后再起草 architecture"
        )

    prior: list[dict[str, Any]] = []
    if role in ("product", "architecture"):
        research = read_artifact(root, campaign_id, "research")
        if research is not None:
            prior.append(research)
    if role == "architecture" and product is not None:
        prior.append(product)

    skill = load_skill(root, role)
    query_parts = [title, description, brief["text"][:8000]]
    for item in prior:
        query_parts.append(item["text"][:6000])
    memory = build_memory_section(
        root, "\n".join(query_parts), limit_chars=MEMORY_PROMPT_CHARS
    )

    label = ROLE_LABELS[role]
    lines: list[str] = [
        f"# Sinan Delivery — {label}起草：{title}",
        "",
        "> 你正在使用可切换的“角色工作模式”，不是常驻角色。项目事实只在活动简报、"
        "前置工件和“已批准共享记忆”中共享一份。你的输出是待人工审查的草稿，"
        "不是已验证事实，也不能代替人工审批。",
        "",
        "## 必须遵守的边界",
        "",
        "- 不代替人批准或拒绝；不创建/修改 Sinan approval；不开启 maker-checker；不修改断言包。",
        "- 不创建/修改 Sinan 任务，不调用 Sinan 写 API；D/C（执行与验证）交给 Sinan。",
        "- 不把候选记忆、猜测或未提供的材料当作事实；信息不足时写入未决问题或明确标注假设。",
        "- 不输出秘密、令牌、Cookie、Authorization 或私钥。",
        "- 只输出本角色的 Markdown 工件正文，不要用整篇代码围栏包裹，也不要输出客套话。",
        "",
        "## 角色技能（版本化操作程序）",
        "",
        f"- 来源: {skill['path']}（{'项目覆盖' if skill['source'] == 'project' else '包内置'}）",
        f"- 版本: {skill['version']}",
        f"- sha256: {skill['sha256']}",
        "",
        skill["text"].strip(),
        "",
        f"## 活动简报 brief.md（sha256: {brief['sha256']}）",
        "",
        brief["text"].strip(),
        "",
        "## 前置工件（尚未完成 P 阶段人工审批，仅作为当前输入）",
        "",
    ]
    if prior:
        for item in prior:
            lines.extend(
                [
                    f"### {item['role']} — {item['path']}（sha256: {item['sha256']}）",
                    "",
                    item["text"].strip(),
                    "",
                ]
            )
    else:
        lines.extend(["（无）", ""])
    feedback_block = _feedback_prompt_block(state)
    if feedback_block:
        lines.extend(
            [
                "## 用户补充信息与澄清记录（按原话记录；未决内容不得当作事实）",
                "",
                feedback_block,
                "",
                "注意：guidance 不改变验收规则；status=open 的 scope/acceptance/authority",
                "条目是尚未确认的变更请求，不能自行视为已批准。",
                "",
            ]
        )
    lines.extend(
        [
            "## 已批准共享记忆（仅人工 promote；按相关性和新近度选取，有字符上限）",
            "",
            memory["text"].strip(),
            "",
            "## 输出要求",
            "",
            _OUTPUT_REQUIREMENTS[role],
            "",
            "## 下游门禁",
            "",
            "- 你的输出只是草稿。人工需审阅工件并运行 approve-plan；approve-plan 会记录每个工件的 sha256 与批准人。",
            "- P 阶段门禁通过前不允许 handoff。人工编辑工件会使已有审批门禁失效。",
            "- research 是可选阶段；product 与 architecture 都起草后由人工一次性审批。",
            "",
        ]
    )
    prompt = "\n".join(lines)
    if len(prompt.encode("utf-8")) > MAX_PROMPT_BYTES:
        raise DeliveryError("生成的提示词过大（超过 4,000,000 字节）；请精简 brief/前置工件")
    return {
        "prompt": prompt,
        "skill": {
            "role": skill["role"],
            "source": skill["source"],
            "path": skill["path"],
            "version": skill["version"],
            "sha256": skill["sha256"],
            "bytes": skill["bytes"],
        },
        "brief": {"path": brief["path"], "sha256": brief["sha256"], "bytes": brief["bytes"]},
        "priorArtifacts": [
            {"role": item["role"], "path": item["path"], "sha256": item["sha256"]}
            for item in prior
        ],
        "memory": {
            "selected": memory["selected"],
            "available": memory["available"],
            "truncated": memory["truncated"],
            "warnings": memory["warnings"],
        },
    }

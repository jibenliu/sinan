"""Command-line interface for the Sinan delivery MVP.

Run from a repository checkout with ``python -m sinan_delivery --help``.
All messages are plain text; ``--json`` emits machine-readable JSON on stdout.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import traceback
from typing import Any, Callable

from . import memory
from .validation import intent_review, registry_view
from .delivery import (
    FEEDBACK_KINDS,
    analyze_campaign,
    approve_plan,
    draft_artifact,
    handoff,
    list_campaign_summaries,
    new_campaign,
    promote_memory,
    record_feedback,
    reject_memory,
    remember,
)
from .errors import DeliveryError
from .sinan import link_task, sync_task
from .store import (
    MAX_BODY_BYTES,
    data_dir,
    decode_utf8,
    init_workspace,
    load_campaign_state,
    read_limited_bytes,
    require_initialized,
    resolve_root,
)

DRAFT_ROLES = ("research", "product", "architecture")
STAGE_LABELS = {
    "research": "调研 research（可选）",
    "product": "产品 product",
    "architecture": "架构 architecture",
    "build": "构建/交付 build（Sinan 执行）",
    "acceptance": "验收 acceptance（Sinan）",
    "learn": "学习 learn（人工晋升）",
}
STATUS_LABELS = {
    "pending": "待开始",
    "prompted": "提示词已保存，尚无工件",
    "drafted": "已起草，待人工门禁",
    "approved": "已通过人工门禁",
    "invalid": "工件无法读取",
    "handoff_ready": "build-packet 已生成，待人工创建 Sinan 任务",
    "linked": "Sinan 任务已链接，待 sync",
    "in_progress": "Sinan 任务进行中",
    "completed": "Sinan 任务 phase=DONE",
    "closed": "Sinan 任务已关闭（CANCELLED/FAILED）",
    "stale": "已过期，需人工处理",
    "waiting_for_sync": "已链接，待 sync",
    "accepted": "已接受（DONE 且 FINAL DECIDED/ACCEPT）",
    "not_accepted": "未接受",
    "pending_human": "等待人工 FINAL 审批",
    "candidate_pending": "有候选待人工处理",
    "promoted": "已有候选晋升",
    "rejected": "候选均已拒绝",
    "open": "待人工确认",
    "acknowledged": "已随新门禁确认",
    "recorded": "已记录",
}
GATE_LABELS = {
    "not_approved": "未批准",
    "approved": "已批准",
    "stale": "已失效",
}
HANDOFF_LABELS = {
    "missing": "缺失",
    "untracked": "存在未登记 packet",
    "ready": "已生成且计划一致",
    "edited": "已生成（含人工编辑）且计划一致",
    "stale": "与当前计划不一致",
}
FEEDBACK_KIND_LABELS = {
    "guidance": "实现指导",
    "clarification": "需求澄清",
    "acceptance": "验收标准变更",
    "scope": "范围变更",
    "authority": "权限/数据边界变更",
}
FEEDBACK_STATUS_LABELS = {
    "recorded": "已记录（不改门禁）",
    "open": "待人工确认",
    "acknowledged": "已随修订计划确认",
}
INTENT_DECISION_LABELS = {
    "proceed": "可直接进入人工审批",
    "clarify": "建议先澄清",
    "human_review": "建议人工重点复核",
}
INTENT_RISK_LABELS = {
    "low": "低",
    "medium": "中",
    "high": "高",
    "critical": "严重",
}


# ---------------------------------------------------------------------------
# Argument parser


def _add_common(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--root",
        metavar="DIR",
        default=argparse.SUPPRESS,
        help="项目根目录（覆盖全局 --root）；状态位于 <DIR>/.sinan-delivery/",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        default=argparse.SUPPRESS,
        help="输出机器可读 JSON",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m sinan_delivery",
        description=(
            "Sinan 外置多角色交付 MVP：product/architecture/research 起草、单次人工计划门禁、"
            "可选 AI 需求影子分诊（注册表驱动）、build-packet、只读同步 Sinan 任务与证据、"
            "人工审核的记忆候选。不自动创建任务或审批。"
        ),
        epilog=(
            "典型流程:\n"
            "  init → new → draft product/architecture（可用 --input 或 --agent-cmd）\n"
            "  → feedback（可选，按影响决定是否需重审）\n"
            "  → intent-review（可选，AI 影子分诊，不改门禁）\n"
            "  → approve-plan → handoff\n"
            "  → 由人在 Sinan 创建任务 → link-task → sync\n"
            "  → remember → candidates → promote/reject\n"
            "所有命令支持 --help；--root 和 --json 可写在子命令前或后。"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--root",
        metavar="DIR",
        default=None,
        help="项目根目录（默认当前目录）；状态写入 <DIR>/.sinan-delivery/",
    )
    parser.add_argument("--json", action="store_true", help="输出机器可读 JSON")
    sub = parser.add_subparsers(dest="command", metavar="COMMAND", title="子命令")

    p = sub.add_parser(
        "init",
        help="初始化 .sinan-delivery/（config、memory、skills、campaigns、验证注册表）",
        description=(
            "初始化本地工作区：config.json、共享 memory 文件、memory/candidates/、"
            "skills/（从内置角色技能复制，不覆盖已有人工编辑）、campaigns/ 以及 "
            "validation/registry.json（不覆盖已有人工编辑）。可重复运行。"
        ),
    )
    _add_common(p)
    p.add_argument("--api-url", default=None, help="Sinan API base（如 http://127.0.0.1:8080）；不含凭据/查询参数")
    p.add_argument("--project", default=None, help="Sinan projectId（默认身份/项目）")
    p.add_argument("--actor", default=None, help="开发身份 X-Actor（如 actor:U7）；不是密码/令牌")

    p = sub.add_parser(
        "new",
        help="新建 campaign、brief.md 和各阶段记录",
        description="创建 campaign 目录（brief.md、artifacts/、prompts/、evidence/）并记录六个阶段；不调用任何模型或网络。",
    )
    _add_common(p)
    p.add_argument("title", help="活动标题")
    p.add_argument("--description", default="", help="活动描述（写入 brief.md，之后可由人直接编辑）")
    p.add_argument("--id", default=None, help="显式 campaign id（小写字母/数字/连字符；默认由标题+UTC时间生成）")

    p = sub.add_parser(
        "draft",
        help="为 product/architecture/research 生成提示词（可选导入/运行 agent）",
        description=(
            "按角色构造提示词：角色技能 + brief + 所需前置工件 + 只经人工晋升的共享记忆，保存到 prompts/。"
            "默认只保存提示词、不调用任何模型。--input 导入已有 Markdown；"
            "--agent-cmd 显式运行本地 agent（shlex 解析、不经 shell，提示词写 stdin，{project} 替换为项目根）。"
        ),
    )
    _add_common(p)
    p.add_argument("campaign", help="campaign id")
    p.add_argument("role", choices=DRAFT_ROLES, help="角色模式：research（可选）、product 或 architecture")
    source = p.add_mutually_exclusive_group()
    source.add_argument("--input", metavar="FILE", help="导入已有 Markdown 作为工件（最大 1 MiB）")
    source.add_argument(
        "--agent-cmd",
        metavar="TEMPLATE",
        help="显式本地 agent 命令模板；如 'codex exec --sandbox read-only -C {project} -'；stdout 存为工件",
    )
    p.add_argument("--timeout", type=float, default=None, help="agent 超时秒数（默认 300）")
    p.add_argument(
        "--max-output-bytes",
        type=int,
        default=None,
        help="agent stdout/stderr 各自上限（字节，默认 2000000）",
    )

    p = sub.add_parser(
        "approve-plan",
        help="P 阶段唯一人工门禁：记录 product/architecture（及已有 research）的 sha256 与批准人",
        description=(
            "人工运行的计划门禁。要求 product 与 architecture 工件已存在（research 可选，若存在则一并纳入）；"
            "记录每个工件 sha256、--by 声明身份、时间和备注。审批前不允许 handoff。"
            "可选提供 --router-cmd/--router-label：审批前自动运行或复用 AI 需求分诊（影子模式），"
            "分诊失败只警告、不阻断审批。此命令不创建/修改任何 Sinan approval，也不开启 maker-checker。"
        ),
    )
    _add_common(p)
    p.add_argument("campaign", help="campaign id")
    p.add_argument("--by", required=True, help="人工批准人显示名（本地声明身份，不是认证）")
    p.add_argument("--note", default=None, help="可选审批备注")
    p.add_argument(
        "--router-cmd",
        default=None,
        metavar="TEMPLATE",
        help="可选：审批前自动运行/复用 AI 需求分诊的本地 router 命令（影子建议，失败只警告）",
    )
    p.add_argument(
        "--router-label",
        default=None,
        help="可选：与 --router-cmd 配套的模型/提示词身份标识",
    )
    p.add_argument(
        "--timeout",
        type=float,
        default=None,
        help="可选：router 超时秒数（默认 300，仅与 --router-cmd 一起使用）",
    )
    p.add_argument(
        "--max-output-bytes",
        type=int,
        default=None,
        help="可选：router stdout/stderr 各自上限（仅与 --router-cmd 一起使用）",
    )

    p = sub.add_parser(
        "feedback",
        help="记录补充信息并分类：guidance/clarification 不改门禁，其余需重新审批计划",
        description=(
            "记录一条人工补充信息。kind=guidance/clarification 只归档，不改变 P 门禁；"
            "kind=acceptance/scope/authority 会形成待确认变更请求，旧计划门禁失效，"
            "需修订 product/architecture 工件并重新 approve-plan；已链接旧任务也不能用于新计划。"
            "可用 --answer-question 把这条反馈绑定为当前 AI 分诊问题的回答。"
            "本命令不修改工件、断言包、Sinan approval 或任务状态。"
        ),
    )
    _add_common(p)
    p.add_argument("campaign", help="campaign id")
    p.add_argument(
        "--kind",
        required=True,
        choices=FEEDBACK_KINDS,
        help="guidance=实现建议；clarification=澄清原意；acceptance/scope/authority=需重审的变更",
    )
    p.add_argument("--by", required=True, help="补充信息的人工记录人")
    p.add_argument("--question", default=None, help="可选：该补充回答的问题")
    p.add_argument(
        "--answer-question",
        default=None,
        metavar="QID",
        help="可选：回答当前 AI 需求分诊记录中的问题 ID（如 Q1）；问题文本自动带入，不能与 --question 同用",
    )
    body = p.add_mutually_exclusive_group(required=True)
    body.add_argument("--text-file", metavar="FILE", help="从 UTF-8 文件读取补充信息（最大 64 KiB）")
    body.add_argument("--text", help="补充信息正文")

    p = sub.add_parser(
        "intent-review",
        help="运行/复用 AI 需求分诊（影子模式）：候选解释、假设、未知和澄清问题",
        description=(
            "显式调用本地 router 命令对当前 brief 与 product/architecture 工件做需求分诊，"
            "按能力注册表校验 AI 输出，并记录影子建议。mode=shadow 时只记录建议，"
            "不修改工件、P 门禁、handoff、Sinan 任务或验收结论；最终仍由人 approve-plan。"
            "默认复用同一输入摘要的现有记录；--refresh 才显式重跑。"
        ),
    )
    _add_common(p)
    p.add_argument("campaign", help="campaign id")
    p.add_argument(
        "--router-cmd",
        required=True,
        metavar="TEMPLATE",
        help="本地 router 命令模板（shlex 解析、不经 shell；提示词写 stdin，stdout 必须是 JSON）",
    )
    p.add_argument(
        "--router-label",
        required=True,
        help="模型/提示词身份标识（写入输入摘要；变化会使旧分诊记录过期）",
    )
    p.add_argument("--timeout", type=float, default=None, help="router 超时秒数（默认 300）")
    p.add_argument(
        "--max-output-bytes",
        type=int,
        default=None,
        help="router stdout/stderr 各自上限（默认 2000000 字节）",
    )
    p.add_argument(
        "--refresh",
        action="store_true",
        help="显式重跑 AI 分诊；默认在输入和注册表未变时复用现有记录",
    )

    p = sub.add_parser(
        "capabilities",
        help="显示 AI 需求分诊能力注册表、策略与硬触发定义",
        description=(
            "只读显示 .sinan-delivery/validation/registry.json 中注册的能力、版本、"
            "启用状态、策略和硬触发词。当前版本注册表 mode 只允许 shadow。"
        ),
    )
    _add_common(p)

    p = sub.add_parser(
        "handoff",
        help="生成 build-packet.md（给人工在 Sinan 创建任务用）",
        description=(
            "在审批门禁通过且哈希一致时生成 build-packet.md：范围、验收标准、架构约束、风险、来源和人工确认要点。"
            "不自动创建任务。已存在 packet 且计划未变时保留（可能含人工编辑）；重建需 --force。"
        ),
    )
    _add_common(p)
    p.add_argument("campaign", help="campaign id")
    p.add_argument("--force", action="store_true", help="重建并覆盖已有 build-packet.md")

    p = sub.add_parser(
        "status",
        help="显示活动列表或某个 campaign 的阶段/工件/门禁/Sinan 状态",
        description="不带 campaign 时列出所有活动；带 campaign 时显示只读分析。支持 --json。",
    )
    _add_common(p)
    p.add_argument("campaign", nargs="?", default=None, help="campaign id（省略则列出活动）")

    p = sub.add_parser(
        "link-task",
        help="只读 GET 已由人创建的 Sinan 任务并链接（需先 approve-plan 与 handoff）",
        description=(
            "调用已有 GET /v1/tasks/{taskId}（可带 X-Actor 开发身份）验证 projectId（如响应提供），"
            "将原响应保存到 evidence/task.json。不新建任务、不 POST。参数缺失时回退到环境变量和 config。"
        ),
    )
    _add_common(p)
    p.add_argument("campaign", help="campaign id")
    p.add_argument("task_id", help="用户在 Sinan 中已经创建的任务 ID")
    p.add_argument("--api-url", default=None, help="Sinan API base（回退 SINAN_API_URL、config apiUrl）")
    p.add_argument("--project", default=None, help="期望 projectId（回退 SINAN_PROJECT_ID、config projectId）")
    p.add_argument("--actor", default=None, help="开发身份 X-Actor（回退 SINAN_ACTOR、config actor；可不提供）")
    p.add_argument("--timeout", type=float, default=None, help="HTTP 超时秒数（默认 15）")

    p = sub.add_parser(
        "sync",
        help="只读重新拉取任务与 evidence-bundles 并保存摘要",
        description=(
            "调用 GET /v1/tasks/{taskId} 与 GET /v1/tasks/{taskId}/evidence-bundles，"
            "保存 evidence/task.json、evidence-bundles.json、summary.json 并把摘要写入活动状态。"
            "仅当任务 phase=DONE 且最新 FINAL 审批为 DECIDED/ACCEPT 才记为已接受。不 POST。"
        ),
    )
    _add_common(p)
    p.add_argument("campaign", help="campaign id")
    p.add_argument("--timeout", type=float, default=None, help="HTTP 超时秒数（默认 15）")

    p = sub.add_parser(
        "remember",
        help="生成记忆候选（不写入 decisions.md/lessons.md）",
        description=(
            "生成 memory/candidates/<id>.json，引用 campaign、已批准工件哈希、当前 task/evidence 摘要。"
            "没有已保存的 Sinan 证据时明确标注为手工回顾来源。候选不会自动注入提示词。"
        ),
    )
    _add_common(p)
    p.add_argument("campaign", help="campaign id")
    p.add_argument("--kind", required=True, choices=("decision", "lesson"), help="候选类型")
    p.add_argument("--title", required=True, help="候选标题")
    body = p.add_mutually_exclusive_group(required=True)
    body.add_argument("--body-file", metavar="FILE", help="从 UTF-8 文件读取正文（最大 64 KiB）")
    body.add_argument("--body", help="便捷短文本正文")
    p.add_argument("--tags", nargs="*", default=[], metavar="TAG", help="标签（空格或逗号分隔）")

    p = sub.add_parser(
        "candidates",
        help="列出记忆候选及状态",
        description="列出 memory/candidates/ 中的候选（pending/promoted/rejected），不读取为事实。",
    )
    _add_common(p)

    p = sub.add_parser(
        "promote",
        help="人工审核后把候选晋升为共享记忆（追加到 decisions.md 或 lessons.md）",
        description=(
            "仅对 pending 候选生效：把正文追加到 memory/decisions.md（decision）或 memory/lessons.md（lesson），"
            "附来源、原证据引用、批准人和时间。自动修改 skills 或开启学习循环均不会发生。"
        ),
    )
    _add_common(p)
    p.add_argument("candidate", help="candidate id")
    p.add_argument("--by", required=True, help="人工批准人显示名")
    p.add_argument("--note", default=None, help="可选晋升备注")

    p = sub.add_parser(
        "reject",
        help="拒绝记忆候选（不进入共享记忆）",
        description="仅对 pending 候选生效：标记 rejected 并记录拒绝人、时间和原因；不修改共享记忆文件。",
    )
    _add_common(p)
    p.add_argument("candidate", help="candidate id")
    p.add_argument("--by", required=True, help="人工审核人显示名")
    p.add_argument("--reason", required=True, help="拒绝原因")
    return parser


# ---------------------------------------------------------------------------
# Human-readable output


def _rel(campaign_id: str, relative: str | None) -> str:
    if not relative:
        return "-"
    return f".sinan-delivery/campaigns/{campaign_id}/{relative}"


def _print_list(label: str, values: Any) -> None:
    if isinstance(values, list) and values:
        for item in values:
            print(f"  - {item}")
    else:
        print("  （无）")


def _human_init(result: dict[str, Any]) -> None:
    print(f"已初始化工作区: {result['root']}")
    print(f"状态目录: {result['dataRoot']}")
    cfg = result.get("config") or {}
    print(
        "配置: apiUrl={} projectId={} actor={}".format(
            cfg.get("apiUrl") or "（未设置）",
            cfg.get("projectId") or "（未设置）",
            cfg.get("actor") or "（未设置）",
        )
    )
    print("新建:")
    _print_list("created", result.get("created", []))
    print("保留（未覆盖人工内容）:")
    _print_list("kept", result.get("kept", []))
    print("下一步: 编辑 brief 并运行 new；或直接 new 创建活动。角色模式只改工作方式，不创建常驻 agent。")


def _human_new(result: dict[str, Any]) -> None:
    print(f"已创建 campaign: {result['campaignId']} — {result['title']}")
    print(f"目录: {result['path']}")
    print(f"简报: {result['briefPath']}（请人工补充内容；CLI 不会覆盖）")
    print("阶段: " + ", ".join(result.get("stages", [])))
    print(result.get("configHint", ""))


def _human_draft(result: dict[str, Any]) -> None:
    cid = result["campaignId"]
    print(f"角色模式: {result['role']}  来源: {result['source']}")
    print(f"提示词: {_rel(cid, result.get('promptPath'))}  sha256={result.get('promptSha256')}")
    skill = result.get("skill") or {}
    print(
        "技能: {}（source={}, version={}, sha256={}）".format(
            skill.get("path"), skill.get("source"), skill.get("version"), skill.get("sha256")
        )
    )
    memory_info = result.get("memory") or {}
    print(
        "已批准记忆注入: selected={}/available={} truncated={}".format(
            memory_info.get("selected"), memory_info.get("available"), memory_info.get("truncated")
        )
    )
    if result.get("artifactWritten"):
        print(f"工件: {_rel(cid, result.get('artifactPath'))}  sha256={result.get('artifactSha256')}")
        print("注意: 工件只是草稿，不是已验证事实；请人工审阅后再 approve-plan。")
    else:
        print("未写入工件（仅保存提示词）。" + str(result.get("next", "")))
    logs = result.get("logs") or {}
    for label, key in (("stderr 日志", "stderrLog"), ("agent 运行日志", "agentLog")):
        if logs.get(key):
            print(f"{label}: {_rel(cid, logs[key])}")


def _human_feedback(result: dict[str, Any]) -> None:
    item = result.get("feedback") or {}
    print(f"已记录补充信息: {item.get('id')}")
    print(
        "类型: {} [{}] · 记录人 {} · 时间 {}".format(
            FEEDBACK_KIND_LABELS.get(item.get("kind"), item.get("kind")),
            item.get("kind"),
            item.get("by"),
            item.get("recordedAt"),
        )
    )
    print("是否需要重新审批计划: " + ("是" if result.get("requiresReapproval") else "否"))
    if item.get("question"):
        print(f"问题: {item.get('question')}")
    print(f"内容: {item.get('text')}")
    answer = result.get("answersQuestion")
    if isinstance(answer, dict):
        print(
            "回答 AI 分诊问题: {}（runId={}；AI 标记影响验收={}）".format(
                answer.get("questionId"),
                answer.get("runId"),
                "是" if answer.get("affectsAcceptance") else "否",
            )
        )
    print(
        "当前 P 门禁: {} [{}]".format(
            GATE_LABELS.get(result.get("gateStatusAfter"), result.get("gateStatusAfter")),
            result.get("gateStatusAfter"),
        )
    )
    if result.get("requiresReapproval"):
        print("下一步（人工）:")
        print("  1) 把变更反映到 product/architecture 工件（人工修订，不能让 CLI 自动绕过门禁）")
        print("  2) 重新运行 approve-plan <campaign> --by <姓名>，确认工件哈希与变更")
        if item.get("kind") in ("acceptance", "scope", "authority"):
            print("  3) 若已链接旧任务，为修订后计划在 Sinan 新建任务并重新 link-task")
    else:
        print("下一步: 无需重新审批；记录已保留在活动状态，已批准计划的验收标准不变。")
    if isinstance(answer, dict):
        print("AI 分诊: 该回答已绑定到分诊记录 {}/{}；新增回答会使旧记录过期，下一次 intent-review 或带 router 参数的 approve-plan 会重新分诊。".format(
            answer.get("runId"), answer.get("questionId")
        ))
    for warning in result.get("warnings") or []:
        print(f"警告: {warning}")


def _intent_decision_text(value: Any) -> str:
    return "{} [{}]".format(INTENT_DECISION_LABELS.get(value, value), value)


def _intent_risk_text(value: Any) -> str:
    return "{} [{}]".format(INTENT_RISK_LABELS.get(value, value), value)


def _join_or_empty(values: Any) -> str:
    if isinstance(values, list) and values:
        return ", ".join(str(item) for item in values)
    return "（无）"


def _human_capabilities(result: dict[str, Any]) -> None:
    registry = result.get("registry") or {}
    print(f"能力注册表: .sinan-delivery/{result.get('path')}  sha256={result.get('sha256')}")
    print(f"模式: {registry.get('mode')}（影子建议；不改变审批门禁或验收结论）")
    policy = registry.get("policy") or {}
    print("策略:")
    print(f"  - maxQuestions: {policy.get('maxQuestions')}")
    print("  - requiredCapabilities: " + _join_or_empty(policy.get("requiredCapabilities")))
    print(
        "  - hardTriggerRequiredCapabilities: "
        + _join_or_empty(policy.get("hardTriggerRequiredCapabilities"))
    )
    print(
        "  - 硬触发最低建议: decision={} risk={}".format(
            policy.get("hardTriggerDecision"), policy.get("hardTriggerRisk")
        )
    )
    print(
        "  - requireHumanApproval={} allowAutoAccept={}".format(
            policy.get("requireHumanApproval"), policy.get("allowAutoAccept")
        )
    )
    print("能力:")
    for capability in registry.get("capabilities") or []:
        state = "enabled" if capability.get("enabled") else "disabled"
        print(
            "  - {} @ {} [{}] {} — {}".format(
                capability.get("id"),
                capability.get("version"),
                state,
                capability.get("algorithm"),
                capability.get("title"),
            )
        )
    print("硬触发:")
    triggers = registry.get("hardTriggers") or []
    if not triggers:
        print("  （无）")
    for trigger in triggers:
        print(
            "  - {}「{}」: {}".format(
                trigger.get("id"),
                trigger.get("label"),
                "、".join(trigger.get("terms") or []),
            )
        )
    print("备注: 当前版本只允许启用内置能力且 mode 必须为 shadow；非 shadow 或自动验收配置会被拒绝。")


def _human_intent_review(result: dict[str, Any]) -> None:
    cid = result["campaignId"]
    run = result.get("run") or {}
    ai = run.get("ai") or {}
    effective = run.get("effective") or {}
    router = run.get("router") or {}
    print(f"AI 需求分诊（影子模式）: {run.get('runId')}")
    if result.get("reused"):
        print("复用现有记录: " + str(result.get("reuseReason") or "输入未变化"))
    print(
        "routerLabel: {}  记录时间: {}".format(
            router.get("label"), run.get("createdAt")
        )
    )
    print(
        "AI 建议: {}  ·  策略后: {}  ·  风险: {}".format(
            _intent_decision_text(ai.get("decision")),
            _intent_decision_text(effective.get("decision")),
            _intent_risk_text(effective.get("riskLevel")),
        )
    )
    print("已选能力: " + _join_or_empty(ai.get("capabilities")))
    hard_triggers = run.get("hardTriggers") or []
    if hard_triggers:
        print("确定性硬触发:")
        for item in hard_triggers:
            print(
                "  - {}「{}」命中词: {}".format(
                    item.get("id"),
                    item.get("label"),
                    "、".join(item.get("matchedTerms") or []),
                )
            )
    print(f"理由: {ai.get('rationale')}")
    hypotheses = ai.get("hypotheses") or []
    if hypotheses:
        print("候选解释:")
        for item in hypotheses:
            print(f"  - {item.get('id')}: {item.get('summary')}")
            if item.get("assumptions"):
                print("      假设: " + "；".join(item["assumptions"]))
            if item.get("unknowns"):
                print("      未知: " + "；".join(item["unknowns"]))
    if ai.get("assumptions"):
        print("隐含假设:")
        for item in ai["assumptions"]:
            print(f"  - {item.get('text')}（依据: {item.get('basis')}）")
    if ai.get("unknowns"):
        print("未知:")
        for item in ai["unknowns"]:
            print(f"  - {item.get('text')}（影响: {item.get('impact')}）")
    questions = ai.get("questions") or []
    if questions:
        print("澄清问题:")
        for item in questions:
            scope = "影响验收" if item.get("affectsAcceptance") else "可选"
            print(f"  - {item.get('id')} [{scope}] {item.get('question')}")
            print(f"      原因: {item.get('why')}")
    risk_reasons = (ai.get("risk") or {}).get("reasons") or []
    if risk_reasons:
        print("AI 风险判断: " + "；".join(risk_reasons))
    for warning in result.get("warnings") or []:
        print(f"策略提示: {warning}")
    print(
        "说明: 以上只是影子建议；未修改工件、P 门禁、build-packet、Sinan 任务或验收结论。"
        "最终仍由人运行 approve-plan 并完成 Sinan FINAL 审批。"
    )
    if effective.get("decision") == "proceed":
        print("下一步: 可继续人工审阅并 approve-plan；计划、反馈或注册表变化后需重新分诊。")
    elif effective.get("decision") == "clarify":
        print("下一步: 人工确认上述问题，可用 feedback 记录回答并修订工件，再重新运行 intent-review；影子模式不阻止 approve-plan。")
    else:
        print("下一步: 人工重点复核相关范围/验收/权限风险，再决定是否 approve-plan；影子模式不阻止审批。")
    print(f"记录: {_rel(cid, result.get('runPath'))}")
    if router.get("stdoutPath"):
        print(f"原始输出: {_rel(cid, router.get('stdoutPath'))}")
    print(f"运行日志: {_rel(cid, router.get('stderrPath'))}")


def _human_approve(result: dict[str, Any]) -> None:
    if result.get("alreadyApproved"):
        print(result.get("message", "已有相同哈希的批准记录；未改动。"))
    else:
        print(f"已记录 P 阶段人工门禁: campaign {result['campaignId']}")
        if result.get("reapproved"):
            print(result.get("message", "已重新审批。"))
    gate = result.get("gate") or {}
    print(f"批准人: {gate.get('by')}  时间: {gate.get('approvedAt')}")
    if gate.get("note"):
        print(f"备注: {gate.get('note')}")
    print("纳入门禁的工件 (sha256):")
    for item in gate.get("artifacts", []):
        print(f"  - {item['role']}: {item['path']} sha256={item['sha256']} bytes={item.get('bytes')}")
    acknowledged = gate.get("acknowledgedChangeIds") or []
    if acknowledged:
        print("本次审批确认的变更请求: " + ", ".join(str(item) for item in acknowledged))
    intent = gate.get("intentReview")
    if isinstance(intent, dict):
        print(
            "AI 需求分诊快照（影子）: runId={}  建议={}  风险={}  问题={}/{}".format(
                intent.get("runId"),
                _intent_decision_text(intent.get("effectiveDecision")),
                _intent_risk_text(intent.get("riskLevel")),
                intent.get("blockingQuestionCount"),
                intent.get("questionCount"),
            )
        )
    auto = result.get("autoIntentReview")
    if isinstance(auto, dict):
        if auto.get("status") == "failed":
            print(
                "AI 需求分诊（自动，影子）: 运行失败（不阻断审批） — "
                + str(auto.get("error") or "未知错误")[:300]
            )
        else:
            print(
                "AI 需求分诊（自动，影子）: {} runId={}  建议={}  风险={}".format(
                    "复用现有记录" if auto.get("reused") else "已自动记录",
                    auto.get("runId"),
                    _intent_decision_text(auto.get("effectiveDecision")),
                    _intent_risk_text(auto.get("riskLevel")),
                )
            )
    for warning in result.get("warnings") or []:
        print(f"警告: {warning}")
    if not result.get("alreadyApproved"):
        print("下一步: handoff <campaign>（本门禁只覆盖本地计划工件，不涉及 Sinan approval 记录）。")


def _human_handoff(result: dict[str, Any]) -> None:
    cid = result["campaignId"]
    action = "生成/更新" if result.get("generated") else "复用现有"
    print(f"build-packet: {action} {_rel(cid, result.get('packetPath'))}")
    print(f"sha256={result.get('packetSha256')}  generatedAt={result.get('generatedAt')}")
    if result.get("message"):
        print(result.get("message"))
    warnings = result.get("warnings") or []
    if warnings:
        print("警告:")
        for item in warnings:
            print(f"  - {item}")
    print("创建 Sinan 任务前需要人工确认的要点（本工具不自动创建任务）:")
    for index, item in enumerate(result.get("checklist", []), start=1):
        print(f"  {index}. {item}")
    print(f"下一步: 由人在 Sinan 中创建任务，然后 link-task {cid} <taskId> --api-url ... --project ... --actor ...")


def _human_link(result: dict[str, Any]) -> None:
    print(f"已链接 Sinan 任务（只读 GET）: {result['taskId']}  （campaign {result['campaignId']}）")
    task = result.get("task") or {}
    print(f"task phase={task.get('phase')}  project={result.get('projectId')}  api={result.get('apiUrl')}")
    print(f"链接时读取是否已接受: {'是' if task.get('accepted') else '否'} — {task.get('acceptanceReason')}")
    print(f"任务原文: {_rel(result['campaignId'], result.get('evidencePath'))}  sha256={result.get('evidenceSha256')}")
    archived = result.get("archivedEvidence")
    if archived:
        print(f"旧证据已归档到: {archived['directory']}（保留原文件，未删除）")
    warnings = result.get("warnings") or []
    if warnings:
        print("警告:")
        for item in warnings:
            print(f"  - {item}")
    print(f"下一步: sync {result['campaignId']}（拉取 evidence-bundles 并记录是否已接受；不会 POST）。")


def _human_sync(result: dict[str, Any]) -> None:
    cid = result["campaignId"]
    task = result.get("task") or {}
    print(f"同步完成（只读 GET）: campaign {cid} task {result['taskId']}")
    print(f"任务阶段: {task.get('phase')}  是否已接受: {'是' if result.get('accepted') else '否'}")
    print(f"判定原因: {result.get('acceptanceReason')}")
    final = result.get("finalApproval")
    if isinstance(final, dict):
        print(
            "最新 FINAL 审批: state={} choice={} by={} at={} decisionCount={}/{}".format(
                final.get("state"),
                final.get("choice"),
                final.get("decidedBy"),
                final.get("decidedAt"),
                final.get("decisionCount"),
                final.get("requiredApprovals"),
            )
        )
    else:
        print("最新 FINAL 审批: 响应中没有 FINAL 记录（不能仅凭阶段判断接受）")
    evidence = result.get("evidence") or {}
    assertions = evidence.get("assertions") or {}
    print(
        "证据包: bundles={} acceptanceEligible={} truncated={} contentTruncated={} "
        "assertions(PASS={} FAIL={} UNKNOWN={} OTHER={})".format(
            evidence.get("bundleCount"),
            evidence.get("acceptanceEligibleCount"),
            evidence.get("truncated"),
            evidence.get("contentTruncated"),
            assertions.get("PASS", 0),
            assertions.get("FAIL", 0),
            assertions.get("UNKNOWN", 0),
            assertions.get("OTHER", 0),
        )
    )
    print(
        "已保存: task={}  bundles={}  summary={} (sha256={})".format(
            _rel(cid, "evidence/task.json"),
            _rel(cid, "evidence/evidence-bundles.json"),
            _rel(cid, "evidence/summary.json"),
            result.get("summarySha256"),
        )
    )
    warnings = result.get("warnings") or []
    if warnings:
        print("警告:")
        for item in warnings:
            print(f"  - {item}")
    if result.get("accepted"):
        print(f"下一步（人工）: 可运行 remember {cid} --kind decision|lesson ... 生成学习候选；不会自动写入记忆。")
    else:
        print("提示: 未判定为已接受；如需接受，只能由人在 Sinan 中完成 FINAL 审批后再次 sync。")


def _human_candidates(result: dict[str, Any]) -> None:
    counts = result.get("counts") or {}
    print(
        "候选: 待审={} 已晋升={} 已拒绝={} 总计={}".format(
            counts.get("pending", 0),
            counts.get("promoted", 0),
            counts.get("rejected", 0),
            counts.get("total", 0),
        )
    )
    candidates = result.get("candidates") or []
    if not candidates:
        print("没有记忆候选。")
    for item in candidates:
        print(f"- {item.get('id')}  [{item.get('status')}]  {item.get('kind')}  {item.get('title')}")
        print(f"    创建于 {item.get('createdAt')}；来源活动 {item.get('campaign', {}).get('id')}；来源类型 {item.get('sources', {}).get('origin')}")
        review = item.get("review")
        if isinstance(review, dict):
            if item.get("status") == "promoted":
                print(f"    晋升: by={review.get('by')} at={review.get('at')} -> {review.get('destination')}")
            elif item.get("status") == "rejected":
                print(f"    拒绝: by={review.get('by')} at={review.get('at')} reason={review.get('reason')}")
        print(f"    文件: .sinan-delivery/memory/candidates/{item.get('id')}.json")
    warnings = result.get("warnings") or []
    if warnings:
        print("警告:")
        for item in warnings:
            print(f"  - {item}")


def _human_remember(result: dict[str, Any]) -> None:
    print(f"已生成记忆候选: {result['candidateId']}  [{result['status']}]")
    print(f"文件: .sinan-delivery/{result['path']}")
    print(f"来源类型: {result['origin']}")
    print(result.get("note", ""))
    print("下一步（人工）: candidates；确认事实后用 promote <candidate> --by <姓名>，否则 reject ...。")


def _human_promote(result: dict[str, Any]) -> None:
    print(f"候选已晋升: {result['candidateId']} -> {result['memoryPath']}")
    print(f"批准人: {result.get('by')}  时间: {result.get('at')}")
    print("追加方式: " + ("新内容已追加" if result.get("appended") else "检测到候选标记，跳过重复追加"))
    print("skills/ 未被修改；候选不会自动再次写入。")
    warnings = result.get("campaignWarnings") or []
    if warnings:
        print("警告:")
        for item in warnings:
            print(f"  - {item}")


def _human_reject(result: dict[str, Any]) -> None:
    print(f"候选已拒绝: {result['candidateId']}")
    print(f"审核人: {result.get('by')}  时间: {result.get('at')}")
    print(f"原因: {result.get('reason')}")
    print("共享记忆文件未被修改；该候选不会被注入提示词。")
    warnings = result.get("campaignWarnings") or []
    if warnings:
        print("警告:")
        for item in warnings:
            print(f"  - {item}")


def _human_status_list(result: dict[str, Any]) -> None:
    print(f"数据目录: {result.get('dataRoot')}")
    campaigns = result.get("campaigns") or []
    if not campaigns:
        print("尚无 campaign。")
        print("下一步: new \"<标题>\" --description \"...\"")
        return
    for item in campaigns:
        gate = GATE_LABELS.get(item.get("gateStatus"), item.get("gateStatus"))
        handoff_label = HANDOFF_LABELS.get(item.get("handoffStatus"), item.get("handoffStatus"))
        if item.get("taskId"):
            if item.get("linkCurrentPlan") is False:
                task_text = (
                    f"{item['taskId']}（旧计划任务，不适用于当前计划；"
                    "需为当前计划新建任务并重新 link-task）"
                )
            elif item.get("synced"):
                task_text = (
                    f"{item['taskId']} phase={item.get('phase')} "
                    f"acceptedForCurrentPlan={item.get('acceptedForCurrentPlan')}"
                )
            else:
                task_text = f"{item['taskId']}（已链接，未 sync；不能判断接受）"
        else:
            task_text = "未链接"
        print(f"- {item.get('id')} — {item.get('title')}")
        print(f"    门禁={gate}[{item.get('gateStatus')}]  handoff={handoff_label}[{item.get('handoffStatus')}]")
        print(
            f"    Sinan={task_text}  待确认变更={item.get('openChanges', 0)} "
            f"待审候选={item.get('pendingCandidates')}  警告={len(item.get('warnings') or [])}"
        )
        if item.get("intentDecision"):
            suffix = "" if item.get("intentReviewCurrent") else "（已过期）"
            print(
                "    AI需求分诊（影子）={} 风险={}{}".format(
                    _intent_decision_text(item.get("intentDecision")),
                    _intent_risk_text(item.get("intentRisk")),
                    suffix,
                )
            )


def _human_status(result: dict[str, Any]) -> None:
    campaign = result["campaign"]
    print(f"活动: {campaign['id']} — {campaign.get('title')}")
    print(f"目录: {campaign.get('path')}  创建于 {campaign.get('createdAt')}  更新于 {campaign.get('updatedAt')}")
    print("阶段:")
    for name in ("research", "product", "architecture", "build", "acceptance", "learn"):
        info = result["stages"].get(name, {})
        status = info.get("status")
        print(
            "  - {}: {} [{}]  更新于 {}".format(
                STAGE_LABELS.get(name, name),
                STATUS_LABELS.get(status, status),
                status,
                info.get("updatedAt") or "-",
            )
        )
    print("工件:")
    for artifact in result.get("artifacts", []):
        if artifact.get("exists"):
            print(
                "  - {}: {} sha256={} bytes={}".format(
                    artifact["role"], artifact["path"], artifact.get("sha256"), artifact.get("bytes")
                )
            )
            if artifact.get("error"):
                print(f"    错误: {artifact['error']}")
            if artifact.get("approved"):
                print("    门禁: 已批准且哈希一致")
            elif artifact.get("approvedSha256"):
                print("    门禁: 与已批准哈希不一致（approve-plan 已失效）")
            else:
                print("    门禁: 未批准 / 未纳入")
        else:
            print(f"  - {artifact['role']}: 尚无 {artifact['path']}（{STATUS_LABELS.get(artifact.get('status'), artifact.get('status'))}）")
    gate = result.get("gate") or {}
    gate_status = gate.get("status")
    print(
        "P 阶段门禁: {} [{}]{}".format(
            GATE_LABELS.get(gate_status, gate_status),
            gate_status,
            f"：{gate.get('reason')}" if gate.get("reason") else "",
        )
    )
    if gate.get("by"):
        print(f"  批准人: {gate.get('by')}  时间: {gate.get('approvedAt')}")
    if gate.get("note"):
        print(f"  备注: {gate.get('note')}")
    for item in gate.get("artifacts", []):
        print(f"  - 批准工件 {item['role']}: {item['path']} sha256={item['sha256']}")
    ai_snapshot = gate.get("intentReview")
    if isinstance(ai_snapshot, dict):
        print(
            "  AI 需求分诊审批快照（影子）: runId={} 建议={} 风险={} 问题={}/{}".format(
                ai_snapshot.get("runId"),
                _intent_decision_text(ai_snapshot.get("effectiveDecision")),
                _intent_risk_text(ai_snapshot.get("riskLevel")),
                ai_snapshot.get("blockingQuestionCount"),
                ai_snapshot.get("questionCount"),
            )
        )
    handoff = result.get("handoff") or {}
    print(
        "build-packet: {} [{}]  generatedAt={}  sha256={}".format(
            HANDOFF_LABELS.get(handoff.get("status"), handoff.get("status")),
            handoff.get("status"),
            handoff.get("generatedAt") or "-",
            handoff.get("packetSha256") or "-",
        )
    )
    link = result.get("link")
    if not link:
        print("Sinan: 未链接（需先由人在 Sinan 创建任务，再 link-task）")
    else:
        print(
            "Sinan: taskId={} projectId={} api={} actor={} linkedAt={}".format(
                link.get("taskId"), link.get("projectId"), link.get("apiUrl"), link.get("actor") or "（无 X-Actor）", link.get("linkedAt")
            )
        )
        if not link.get("currentPlan"):
            print("  当前计划: 不适用 — " + str(link.get("currentPlanReason") or "旧计划任务"))
        if not link.get("synced"):
            print("  已链接但尚未 sync；不能判断是否已接受。")
        else:
            task = link.get("task") or {}
            print(
                "  最近同步: {}  phase={}  是否已接受: {}  — {}".format(
                    link.get("lastSyncedAt"),
                    task.get("phase"),
                    "是" if task.get("accepted") is True else "否",
                    task.get("acceptanceReason"),
                )
            )
            final = link.get("finalApproval")
            if isinstance(final, dict):
                print(
                    "  最新 FINAL 审批: state={} choice={} by={} at={}".format(
                        final.get("state"), final.get("choice"), final.get("decidedBy"), final.get("decidedAt")
                    )
                )
            else:
                print("  最新 FINAL 审批: 响应中没有 FINAL 记录")
            evidence = link.get("evidence") or {}
            assertions = evidence.get("assertions") or {}
            print(
                "  证据: bundles={} acceptanceEligible={} truncated={} contentTruncated={} "
                "PASS={} FAIL={} UNKNOWN={}".format(
                    evidence.get("bundleCount"),
                    evidence.get("acceptanceEligibleCount"),
                    evidence.get("truncated"),
                    evidence.get("contentTruncated"),
                    assertions.get("PASS", 0),
                    assertions.get("FAIL", 0),
                    assertions.get("UNKNOWN", 0),
                )
            )
    counts = result.get("candidates") or {}
    print(
        "记忆候选: 待审={} 已晋升={} 已拒绝={} 总计={}".format(
            counts.get("pending", 0), counts.get("promoted", 0), counts.get("rejected", 0), counts.get("total", 0)
        )
    )
    feedback = result.get("feedback") or []
    if feedback:
        print("需求补充与变更记录:")
        for item in feedback:
            print(
                "  - {} [{} / {}] {} · {} · {}".format(
                    item.get("id"),
                    item.get("kind"),
                    item.get("status"),
                    FEEDBACK_KIND_LABELS.get(item.get("kind"), item.get("kind")),
                    item.get("by"),
                    item.get("recordedAt"),
                )
            )
            if item.get("question"):
                print(f"    问题: {item.get('question')}")
            answer = item.get("answersQuestion")
            if isinstance(answer, dict):
                print(
                    "    回答 AI 分诊问题: {}（runId={}）".format(
                        answer.get("questionId"), answer.get("runId")
                    )
                )
            print(f"    内容: {str(item.get('text') or '').strip()[:300]}")
    intent = result.get("intentReview") or {}
    latest = intent.get("latest")
    if isinstance(latest, dict):
        print("AI 需求分诊（影子模式，不改变审批门禁）:")
        print(
            "  记录: {}  当前: {}  时间: {}  routerLabel: {}".format(
                latest.get("runId"),
                "是" if intent.get("current") else "否",
                latest.get("recordedAt"),
                latest.get("routerLabel"),
            )
        )
        print(
            "  建议: {}  风险: {}  AI原始建议: {}".format(
                _intent_decision_text(latest.get("effectiveDecision")),
                _intent_risk_text(latest.get("riskLevel")),
                latest.get("aiDecision"),
            )
        )
        record = intent.get("record")
        answered_ids = intent.get("answeredQuestionIds") or []
        unanswered_ids = intent.get("unansweredQuestionIds") or []
        if answered_ids:
            print("  已回答问题: " + ", ".join(str(item) for item in answered_ids))
        if isinstance(record, dict) and intent.get("current"):
            ai = record.get("ai") or {}
            print(
                "  候选解释={} 假设={} 未知={} 问题={}（影响验收 {}；已答 {} / 未答 {}）".format(
                    len(ai.get("hypotheses") or []),
                    len(ai.get("assumptions") or []),
                    len(ai.get("unknowns") or []),
                    len(ai.get("questions") or []),
                    sum(
                        1
                        for item in ai.get("questions") or []
                        if item.get("affectsAcceptance") is True
                    ),
                    len(answered_ids),
                    len(unanswered_ids),
                )
            )
            print("  已选能力: " + _join_or_empty(ai.get("capabilities")))
            hard_trigger_ids = latest.get("hardTriggerIds") or []
            if hard_trigger_ids:
                print("  硬触发: " + ", ".join(str(item) for item in hard_trigger_ids))
            for item in ai.get("questions") or []:
                scope = "影响验收" if item.get("affectsAcceptance") else "可选"
                print(f"  - 问题 {item.get('id')} [{scope}]: {item.get('question')}")
                print(f"    原因: {item.get('why')}")
        elif isinstance(record, dict):
            reasons = list(intent.get("staleReasons") or [])
            if intent.get("error"):
                reasons.append(str(intent["error"]))
            print("  已过期: " + ("；".join(reasons) or "当前输入与记录不一致"))
        else:
            print("  不可用: " + str(intent.get("error") or "分诊记录缺失或损坏"))
    warnings = result.get("warnings") or []
    if warnings:
        print("警告:")
        for item in warnings:
            print(f"  - {item}")
    print("下一步（人工）:")
    for item in result.get("nextSteps", []):
        print(f"  - {item}")


# ---------------------------------------------------------------------------
# Main


def _emit(result: dict[str, Any], json_mode: bool, human: Callable[[dict[str, Any]], None]) -> None:
    if json_mode:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        human(result)


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    ns = parser.parse_args(argv)
    command = getattr(ns, "command", None)
    if not command:
        parser.print_help()
        return 0
    json_mode = bool(getattr(ns, "json", False))
    try:
        root = resolve_root(getattr(ns, "root", None))
        if command == "init":
            result = init_workspace(
                root,
                api_url=ns.api_url,
                project_id=ns.project,
                actor=ns.actor,
            )
            _emit(result, json_mode, _human_init)
            return 0

        require_initialized(root)

        if command == "new":
            result = new_campaign(
                root, ns.title, ns.description, campaign_id=ns.id
            )
            _emit(result, json_mode, _human_new)
        elif command == "draft":
            result = draft_artifact(
                root,
                ns.campaign,
                ns.role,
                input_path=ns.input,
                agent_cmd=ns.agent_cmd,
                timeout=ns.timeout,
                max_output_bytes=ns.max_output_bytes,
            )
            _emit(result, json_mode, _human_draft)
        elif command == "approve-plan":
            result = approve_plan(
                root,
                ns.campaign,
                by=ns.by,
                note=ns.note,
                router_cmd=ns.router_cmd,
                router_label=ns.router_label,
                timeout=ns.timeout,
                max_output_bytes=ns.max_output_bytes,
            )
            _emit(result, json_mode, _human_approve)
        elif command == "feedback":
            if ns.text_file is not None:
                raw = read_limited_bytes(ns.text_file, MAX_BODY_BYTES, "--text-file")
                text = decode_utf8(raw, "--text-file", strip_bom=True)
            else:
                text = ns.text
            result = record_feedback(
                root,
                ns.campaign,
                kind=ns.kind,
                text=text,
                by=ns.by,
                question=ns.question,
                answer_question=ns.answer_question,
            )
            _emit(result, json_mode, _human_feedback)
        elif command == "intent-review":
            result = intent_review(
                root,
                ns.campaign,
                router_cmd=ns.router_cmd,
                router_label=ns.router_label,
                timeout=ns.timeout,
                max_output_bytes=ns.max_output_bytes,
                refresh=ns.refresh,
            )
            _emit(result, json_mode, _human_intent_review)
        elif command == "capabilities":
            result = registry_view(root)
            _emit(result, json_mode, _human_capabilities)
        elif command == "handoff":
            result = handoff(root, ns.campaign, force=ns.force)
            _emit(result, json_mode, _human_handoff)
        elif command == "status":
            if ns.campaign:
                state = load_campaign_state(root, ns.campaign)
                result = analyze_campaign(root, state)
                _emit(result, json_mode, _human_status)
            else:
                result = {
                    "dataRoot": str(data_dir(root)),
                    "campaigns": list_campaign_summaries(root),
                }
                _emit(result, json_mode, _human_status_list)
        elif command == "link-task":
            result = link_task(
                root,
                ns.campaign,
                ns.task_id,
                api_url=ns.api_url,
                project_id=ns.project,
                actor=ns.actor,
                timeout=ns.timeout,
            )
            _emit(result, json_mode, _human_link)
        elif command == "sync":
            result = sync_task(root, ns.campaign, timeout=ns.timeout)
            _emit(result, json_mode, _human_sync)
        elif command == "remember":
            if ns.body_file is not None:
                raw = read_limited_bytes(ns.body_file, MAX_BODY_BYTES, "--body-file")
                body = decode_utf8(raw, "--body-file", strip_bom=True)
            else:
                body = ns.body
            result = remember(
                root,
                ns.campaign,
                kind=ns.kind,
                title=ns.title,
                body=body,
                tags=ns.tags,
            )
            _emit(result, json_mode, _human_remember)
        elif command == "candidates":
            candidates, _ = memory.list_candidates(root, strict=True)
            counts = {"pending": 0, "promoted": 0, "rejected": 0}
            for candidate in candidates:
                status = candidate.get("status")
                if status in counts:
                    counts[status] += 1
            result = {
                "candidates": candidates,
                "counts": {**counts, "total": len(candidates)},
                "warnings": [],
            }
            _emit(result, json_mode, _human_candidates)
        elif command == "promote":
            result = promote_memory(root, ns.candidate, by=ns.by, note=ns.note)
            _emit(result, json_mode, _human_promote)
        elif command == "reject":
            result = reject_memory(root, ns.candidate, by=ns.by, reason=ns.reason)
            _emit(result, json_mode, _human_reject)
        else:  # pragma: no cover - argparse enforces known commands
            raise DeliveryError(f"未知命令: {command}", exit_code=2)
        return 0
    except DeliveryError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return exc.exit_code
    except BrokenPipeError:
        return 0
    except KeyboardInterrupt:
        print("错误：已中断", file=sys.stderr)
        return 130
    except OSError as exc:
        print(f"错误：文件操作失败：{exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # pragma: no cover - defensive
        if os.environ.get("SINAN_DELIVERY_DEBUG"):
            traceback.print_exc()
        print(f"错误：意外失败（{type(exc).__name__}）：{exc}", file=sys.stderr)
        return 1

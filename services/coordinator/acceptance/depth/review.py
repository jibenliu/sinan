"""Read-only second review of source obligations and admitted candidate evidence."""
from __future__ import annotations

import re
from collections import defaultdict
from copy import deepcopy

from .counterexamples import counterexamples

# Deliberately read the original text first. Never derive the required scope
# from a proposed method, a writer's summary, or a claimed parent verdict.
_OBLIGATIONS = {
    "ids.multiset@1": r"导出|下载|不重不漏|export|download",
    "ids.ordered@1": r"翻页|分页|页首|排序|顺序|pagination|in order",
    "animation.motion@1": r"旋转|转动|动画|spin|rotat|animat",
    "wheel.sector.equals@1": r"指针|扇区|pointer|sector",
}
_HUMAN = {
    "SUBJECTIVE": (r"美观|好看|协调|顺滑|流畅|自然|手感|舒适|审美|体验|beautiful|smooth|look and feel",
                   "请查看候选版本和关键帧，确认主观体验符合原文。"),
    "VISUAL": (r"遮挡|溢出|可见性|命中区域|重叠|布局|overflow|occlu|layout|hit target",
               "请在约定视口核对可见性、布局和点击命中，当前规则无法独立证明。"),
    "IMPACT": (r"生产环境|上线|不可逆|永久删除|清空|扣款|退款|批量写入|权限变更|drop table|production|irreversible",
               "请核对高影响操作的授权范围与变更证据。确认此项不会授予执行权限。"),
    "DISPUTE": (r"或者|二选一|存在分歧|有争议|禁止|不得|不要|不允许|must not|either|ambiguous",
                "请对照原文确认否定条件或不同解释的适用范围。"),
}
_UNCOVERED = "请核对原文中尚无对应必验检查的要求，记录解释或修订目标。"


def _risks(requirement, contract):
    for n, line in enumerate(requirement.splitlines(), 1):
        text = line.casefold()
        if not text.strip():
            continue
        expected = {ref for ref, pattern in _OBLIGATIONS.items() if re.search(pattern, text)}
        source = f"{contract['requirementRef']}#p{n}"
        for code, (pattern, prompt) in _HUMAN.items():
            if re.search(pattern, text):
                yield source, code, prompt
        checks = [check for item in contract["criteria"]
                  if item["required"] and item["sourceRef"] == source for check in item["checks"]]
        covered = {check["comparatorRef"] for check in checks}
        if not checks or not expected or expected - covered:
            yield source, "UNCOVERED", _UNCOVERED


def review_questions(requirement, contract, project):
    """Freeze human questions before approval, using the existing vote and answer gate."""
    questions = deepcopy(project.get("reviewQuestions", []))
    risks = list(_risks(requirement, contract))
    if project.get("requireDepthReview") is True:
        risks.append((contract["requirementRef"] + "#p1", "PROJECT", "请核对原文、变更和逐项证据。"))
    used = {q["id"] for q in questions}
    number = 0
    for source, code, prompt in risks:
        while True:
            number += 1
            key = f"depth-{code}-{number}"
            if key not in used:
                break
        questions.append({"id": key, "sourceRef": source, "text": prompt, "requiresHuman": True})
    return questions


def _visual(check, fixture, identity, frames):
    obs = check.get("observation", {})
    result = {**identity, "frameIds": frames, "viewport": fixture.get("viewport"),
              "uncertainty": "仅核对几何和帧采样，观感、遮挡及点击区域需结合原图人工复核。"}
    if not frames or check["status"] == "UNKNOWN":
        result["observation"] = "FRAME_UNAVAILABLE" if not frames else "INCONCLUSIVE"
    elif check["comparatorRef"] == "animation.motion@1" and obs.get("value"):
        series = obs["value"]
        result.update(observation="ANGLE_SERIES", samples=len(series),
                      moved=min(series) != max(series), stable=len(set(series[-3:])) == 1)
    elif "localDeg" in obs:
        local = obs["localDeg"]
        # Include proximity to either edge so a reviewer can spot fragile
        # judgments without changing the comparator's registered tolerance.
        margin = min(abs(local - edge) for left, right, _ in obs["sectors"] for edge in (left, right))
        result.update(observation="POINTER_GEOMETRY", localDeg=local, edgeDistanceDeg=margin,
                      agrees=obs.get("expectedPrize") == obs.get("displayed"))
    else:
        result["observation"] = "INCONCLUSIVE"
    return result


def review_depth(*, sample, catalog, report):
    """Attach advice to an evaluated report. Never replace eligibility, votes or decisions."""
    contract = sample["contract"]
    refs = {item["id"]: item["sourceRef"] for item in contract["criteria"]}
    fixtures = {c["id"]: catalog["fixtures"][c["inputs"]["fixture"]]
                for item in contract["criteria"] for c in item["checks"]}
    available = {e["evidenceId"]: e["kind"] for e in report["evidence"]
                 if e.get("availability") == "AVAILABLE" and e.get("digest") and e.get("byteSize")}
    candidate = defaultdict(list)
    for trace in report["methodTrace"]:
        if trace["workspaceRev"] == "W1":
            candidate[trace["checkId"], trace["instanceId"]].extend(trace.get("evidenceIds", []))
    semantic, visual = [], []
    for check in report["checks"]:
        key = check["checkId"]
        identity = {k: check[k] for k in ("criterionId", "checkId", "instanceId")}
        identity["sourceRef"] = refs[check["criterionId"]]
        linked = set(check["evidenceIds"])
        ids = [e for e in candidate[key, check["instanceId"]] if e in linked and e in available]
        semantic.append({**identity, "evidenceIds": ids, "baseline": check.get("baselineStatus", "UNKNOWN"),
                         "candidate": check["status"], "observations": list(check["reasonCodes"]),
                         "uncertain": check["status"] == "UNKNOWN" or "RESULT_CONFLICT" in check["reasonCodes"]})
        if check["comparatorRef"] in {"animation.motion@1", "wheel.sector.equals@1"}:
            visual.append(_visual(check, fixtures[key], identity, [e for e in ids if available[e] == "screenshot"]))
    return {
        "mode": "LOCAL_RULES", "advisoryOnly": True, "externalModelCalls": 0,
        "risks": [{"sourceRef": ref, "code": code, "observation": prompt}
                  for ref, code, prompt in _risks(sample["requirement"], contract)],
        "humanQuestionIds": [q["id"] for q in contract["reviewQuestions"] if q["requiresHuman"]],
        "semantic": semantic, "visual": visual, "counterexamples": counterexamples(sample, catalog, report),
    }

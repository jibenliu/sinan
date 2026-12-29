"""Conservative local matching over approved fixtures and observation types."""

from __future__ import annotations

import re

from .controls import control_id, expected_for


class PlanningError(ValueError):
    def __init__(self, code: str, location: str):
        self.code = code
        self.location = location
        super().__init__(f"{code}: {location}")


# Match observable outcomes, not project names, task ids, or action sequences.
_OBSERVATIONS = {
    "counts": r"导出|下载|不重不漏|恰好一次|export|download|exactly once",
    "orderedIds": r"翻页|分页|页首|页末|排序|顺序|pagination|page order|sort order",
    "starts": r"旋转|转动|起转|动画|spin|rotat|animat",
    "allMatch": r"指针|扇区|pointer|sector",
}
_ALL = re.compile(r"所有|全部|跨页|每一?页|全量|all (?:pages|filtered|results|records)")
_CURRENT = re.compile(r"本页|当前页(?!面)|current page|this page")
_PRESERVE = re.compile(r"保留|保持|维持|不得破坏|preserve|keep|regression")
_FIX = re.compile(r"修复|修正|纠正|fix|bug")
_FILTER = re.compile(r"筛选|过滤|filter")
_NEGATED = re.compile(
    r"(?:禁止|不得|无需|不要|不允许|不支持|do not |don't |must not |never )"
    r"(?:" + "|".join(_OBSERVATIONS.values()) + ")"
)
_NUMERALS = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5,
             "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}


def _trials(text):
    match = re.search(r"(?:连续|重复|试验|测试|验证)\s*([零一二两三四五六七八九十百]+|[0-9]+)\s*次"
                      r"|([0-9]+)\s*(?:trials|times)", text)
    if not match:
        return 1
    raw = match[1] or match[2]
    if raw.isascii():
        return int(raw)
    if raw in _NUMERALS:
        return _NUMERALS[raw]
    if "十" in raw and raw.count("十") == 1 and "百" not in raw:
        tens, ones = raw.split("十")
        if (not tens or tens in _NUMERALS) and (not ones or ones in _NUMERALS):
            return 10 * _NUMERALS.get(tens, 1) + _NUMERALS.get(ones, 0)
    raise PlanningError("INVALID_TRIALS", "requirement")


def _scopes(text):
    return {kind for kind, rx in (("all", _ALL), ("current", _CURRENT)) if rx.search(text)}


def _scope(text, facts):
    explicit = _scopes(text)
    if explicit:
        return explicit
    defaults, alternatives = set(), set()
    for item in facts:
        fact = item["fact"].casefold()
        for part in re.split(r"[。，,；;\n]", fact):
            choices = _scopes(part)
            if re.search(r"默认|约定|default", part):
                defaults.update(choices)
            alternatives.update(choices)
    return defaults or alternatives


def _candidates(text, catalog, signals):
    for ref, fixture in sorted(catalog["fixtures"].items()):
        terms = fixture.get("triggerTerms", [])
        if terms and not any(term.casefold() in text for term in terms):
            continue
        for comparator in fixture["comparators"]:
            rule = catalog["comparators"].get(comparator)
            if not rule:
                continue
            fields = set(rule["expectedFields"])
            if not (fields & signals or (terms and not signals)):
                continue
            if "orderedIds" in fields and bool(fixture.get("filter")) != bool(_FILTER.search(text)):
                continue
            yield ref, comparator, rule


def _select(text, facts, catalog):
    if _NEGATED.search(text):
        return [], {"code": "NEGATED_OUTCOME", "description": "当前比较器不能证明禁止的行为未发生。"}
    signals = {name for name, rx in _OBSERVATIONS.items() if re.search(rx, text)}
    if "counts" in signals:
        if re.search(r"顺序|排序|sort order|in order", text):
            return [], {"code": "ORDER_UNCOVERED", "description": "仅核对每个 ID 的次数无法验证文件顺序。"}
        # Page navigation is part of the data collection path in a download.
        signals.discard("orderedIds")
    candidates = list(_candidates(text, catalog, signals))
    grouped = {}
    if any("counts" in rule["expectedFields"] for _, _, rule in candidates):
        scopes = _scope(text, facts)
        if len(scopes) > 1:
            return [], {"code": "AMBIGUOUS_SCOPE", "question": "应包含全部筛选结果，还是仅当前页？",
                        "factRefs": [f["ref"] for f in facts if _scopes(f["fact"].casefold())]}
        if scopes:
            candidates = [
                (ref, comparator, rule) for ref, comparator, rule in candidates
                if "counts" not in rule["expectedFields"]
                or catalog["fixtures"][ref].get("scope", "all") in scopes
            ]
    for ref, comparator, rule in candidates:
        grouped.setdefault(comparator, []).append((ref, comparator, rule))
    for comparator, entries in grouped.items():
        explicit = [e for e in entries if catalog["fixtures"][e[0]].get("triggerTerms")]
        if explicit:
            entries = explicit
            grouped[comparator] = entries
        if len(entries) > 1:
            return [], {"code": "AMBIGUOUS_FIXTURE", "question": "哪些数据应作为验证依据？",
                        "fixtures": [entry[0] for entry in entries]}
    observed = {field for _, _, rule in candidates for field in rule["expectedFields"]}
    if not grouped or signals - observed:
        return [], {"code": "NO_MATCHING_FIXTURE", "description": "缺少匹配目标的独立夹具或比较器。"}
    return [entries[0] for entries in grouped.values()], None


def _check(ref, comparator, rule, catalog, controls, number, trials):
    fixture = catalog["fixtures"][ref]
    expected = expected_for(comparator, fixture)
    if not all(expected.values()) or not fixture.get("oracle"):
        raise ValueError("MISSING_ORACLE")
    key = control_id(fixture, comparator, controls) or f"check-{number}"
    return {
        "id": key, "inputs": {"fixture": ref, "trials": trials},
        "probeRef": rule["probeRef"], "comparatorRef": comparator,
        "expectedSourceRef": fixture["oracle"], "expected": expected,
        "requiredEvidence": list(rule["evidence"]), "minimumEvidence": "INDEPENDENT_VERIFIER",
        "selfCheckRef": rule["selfCheckRef"],
    }


def infer_criteria(requirement, requirement_ref, facts, catalog, controls, mandatory=()):
    """Infer outcome clauses from the original text, preserving paragraph links."""
    criteria, gaps, selected = [], [], {}
    matched_mandatory = False
    if len(mandatory) > 32:
        raise PlanningError("INVALID_CRITERIA", "mandatory_criteria")
    reserved = {item["id"] for item in mandatory}
    fixed = {check["id"]: (item["objective"], check) for item in mandatory for check in item["checks"]}
    parent_ids = (f"AC{i:02d}" for i in range(1, 129) if f"AC{i:02d}" not in reserved)
    for paragraph, line in enumerate(requirement.splitlines(), 1):
        source = f"{requirement_ref}#p{paragraph}"
        clauses = re.split(r"[。！？!?；;]|[，,]\s*(?=保留|保持|修复|修正|另外|同时|还需|还要|另需|preserve|keep|fix|also)", line, flags=re.I)
        for clause in (s.strip() for s in clauses if s.strip()):
            text = clause.casefold()
            if _PRESERVE.search(text):
                objective = "PRESERVE"
            elif _FIX.search(text):
                objective = "BUGFIX"
            else:
                objective = "FEATURE"
            choices, issue = _select(text, facts, catalog)
            if issue:
                gaps.append({**issue, "sourceRef": source, "requirement": clause})
                continue
            for ref, comparator, rule in choices:
                trials = _trials(text)
                prior = selected.get((ref, comparator))
                if prior:
                    if prior["objective"] != objective:
                        gaps.append({"code": "AMBIGUOUS_OBJECTIVE", "sourceRef": source,
                                     "question": "相同结果的基线要求不一致，应修复缺陷还是保持已有行为？"})
                    else:
                        # One check owns this result. Repetition cannot lower its sample count.
                        inputs = prior["checks"][0]["inputs"]
                        inputs["trials"] = max(inputs["trials"], trials)
                    continue
                number = len(criteria) + 1
                if number > 32:
                    raise PlanningError("INVALID_CRITERIA", "criteria")
                try:
                    check = _check(ref, comparator, rule, catalog, controls, number, trials)
                except (KeyError, TypeError, ValueError, ZeroDivisionError, StopIteration, OverflowError):
                    gaps.append({"code": "MISSING_ORACLE", "sourceRef": source, "fixture": ref})
                    continue
                if fixed.get(check["id"]) == (objective, check):
                    matched_mandatory = True
                    continue
                criteria.append({
                    "id": next(parent_ids), "description": clause, "source": "USER_REQUIREMENT",
                    "sourceRef": source, "objective": objective, "required": True, "checks": [check],
                })
                selected[ref, comparator] = criteria[-1]
    if not criteria and not gaps and not matched_mandatory:
        gaps.append({"code": "NO_MATCHING_FIXTURE", "description": "尚未识别可复核的目标。"})
    return criteria, gaps


def merge_criteria(criteria, mandatory):
    """An echoed project criterion must match the server copy exactly."""
    project = {item["id"]: item for item in mandatory}
    result, seen, checks = [], set(), set()
    for item in criteria:
        key = item["id"]
        if key in seen:
            raise PlanningError("DUPLICATE_CRITERION", key)
        seen.add(key)
        if key in project:
            if item != project[key]:
                raise PlanningError("MANDATORY_CRITERION_CHANGED", key)
        elif item["source"] != "USER_REQUIREMENT":
            raise PlanningError("INVALID_CRITERION_SOURCE", key)
        else:
            result.append(item)
    result.extend(mandatory)
    if len(result) > 32 or len(project) != len(mandatory):
        raise PlanningError("INVALID_CRITERIA", "criteria")
    count = 0
    for item in result:
        if not item["checks"] or len(item["checks"]) > 16:
            raise PlanningError("INVALID_CHECKS", item["id"])
        for check in item["checks"]:
            if check["id"] in checks:
                raise PlanningError("DUPLICATE_CHECK", check["id"])
            checks.add(check["id"])
            trials = check["inputs"]["trials"]
            if type(trials) is not int or not 1 <= trials <= 128:
                raise PlanningError("INVALID_TRIALS", check["id"])
            count += trials
            if count > 128:
                raise PlanningError("TOO_MANY_INSTANCES", check["id"])
    return result

"""Seven-criterion local project. The frozen A1 catalog and samples stay unchanged."""

from copy import deepcopy

from services.coordinator.tests.acceptance_fixture import project

SOURCE = "req:wheel7:1"
REQUIREMENT = (
    "页面打开后能点击抽奖，奖品支持新增、改名和删除，扇区同步更新。"
    "点击后转盘旋转并停止，连续两轮展示本轮结果。三次停止时指针和文案一致，中奖项属于当前列表。"
    "在 320 和 390 CSS 像素宽的手机上可以编辑、抽奖和查看结果。"
)
DESCRIPTIONS = (
    "抽奖入口可见且可操作", "编辑后列表与扇区同步", "点击后真实旋转并稳定停止",
    "连续两轮的完成事件与最终文案一致", "指针落点与结果一致",
    "删除及改名后中奖项属于当前列表", "手机视口完成编辑、抽奖和查看",
)
TRACE = "interaction.trace@1"
SESSION = "wheel.session@1"
DESKTOP = [1024, 768]


def _state(event):
    return {"event": event, "enabled": True, "visible": True, "hit": True, "inside": True}


def _session(kind, initial, viewport):
    """Declare allowable raw observations separately from the implementation under test."""
    if kind not in ("entry", "edit", "rounds", "membership", "mobile"):
        raise ValueError(kind)
    allowed = []
    mobile = kind == "mobile"
    current = initial
    if kind == "entry":
        allowed.append([_state("spin")])
        fault = ("disabled", 0, {"enabled": False})
    if kind in ("edit", "membership", "mobile"):
        current = ["B2", *initial[2:], "C"]
        for event, labels, tap in (
            ("initial", initial, None), ("add", [*initial, "C"], "tapAdd"),
            ("rename", ["A", *current], "tapEdit"), ("remove", current, "tapRemove"),
        ):
            if mobile and tap:
                allowed.append([_state(tap)])
            allowed.append([{"event": event, "inputs": labels, "sectors": labels}])
        if kind == "edit":
            fault = ("stale-sector", 3, {"sectors": ["B", "C"]})
    if kind in ("rounds", "membership", "mobile"):
        for number, degrees in enumerate((210, 90), 1):
            # First alternative is the known positive control. Membership accepts
            # every remaining label, independent of the AC05 geometry check.
            i = (360 - degrees) * len(current) // 360
            labels = current[i:] + current[:i]
            if kind == "membership":
                if number == 1:
                    fault = ("deleted-result", len(allowed), {"text": "A"})
                allowed.append([{"event": "prize", "text": prize} for prize in labels])
                continue
            if mobile:
                allowed.append([_state("tapSpin")])
            allowed.append([{
                "event": "draw", "target": "spin", "text": prize, "stopped": True,
                "completions": [{"round": str(number), "text": prize}],
            } for prize in labels])
            if mobile:
                allowed.append([_state("read")])
        if mobile:
            fault = ("hidden-result", len(allowed) - 1, {"visible": False})
            width, height = viewport
            allowed.append([{"event": "layout", "width": width, "height": height, "scrollWidth": width}])
        elif kind == "rounds":
            fault = ("skip-round", 1, {"completions": [{"round": "3", "text": current[-1]}]})
    variant, index, mutation = fault
    return {
        "session": kind, "mobile": mobile, "prizes": initial, "viewport": viewport,
        "oracle": "interaction@1", "comparators": [TRACE], "allowedEvents": allowed,
        "negativeControl": {"variant": variant, "index": index, "event": {**allowed[index][0], **mutation}},
    }


def _catalog(config):
    old = config["catalog"]
    actions = {k: old["actions"][k] for k in ("browser.open@1", "wheel.spin@1")}
    actions[SESSION] = {
        "inputType": "page", "outputType": "interactionTrace", "successSignal": "observed",
        "evidence": ["interactionTrail", "screenshot"], "timeoutMs": 5000,
        "maxCalls": 1, "perPage": False, "fallbacks": [],
    }
    rules = {k: old["comparators"][k] for k in ("animation.motion@1", "wheel.sector.equals@1")}
    rules[TRACE] = {
        "probeRef": SESSION, "inputType": "interactionTrace", "evidence": actions[SESSION]["evidence"],
        "selfCheckRef": "interactionMismatch@1", "expectedFields": ["allMatch"],
    }
    config["catalog"] = {"version": "wheel7@1", "actions": actions, "comparators": rules, "fixtures": {}}
    config["effectivePolicy"].update(
        allowedActions=list(actions), budget={"toolCalls": 52, "durationMs": 260000, "modelCostMicros": 0},
    )
    config["nodes"]["N3"]["availableActions"] = list(actions)
    config["controls"] = {}


def settings():
    config = project("wheel")
    _catalog(config)
    config["requirements"] = {SOURCE: REQUIREMENT}
    config["scope"]["allow"] = ["fixture.json"]
    config["projectFacts"] = [{
        "ref": "wheel.facts@2",
        "fact": "隔离转盘有可编辑奖品列表、SVG 扇区、固定指针和带本轮完成标记的结果区域。",
    }]
    criteria = [{
        "id": f"AC{i:02d}", "description": description, "source": "USER_REQUIREMENT",
        "sourceRef": SOURCE + "#p1", "required": True, "objective": "FEATURE", "checks": [],
    } for i, description in enumerate(DESCRIPTIONS, 1)]

    def register(number, key, comparator, fixture, positive, negative, trials=1):
        ref = key + "@1"
        catalog = config["catalog"]
        catalog["fixtures"][ref] = {**fixture, "checkIds": {comparator: key}}
        rule = catalog["comparators"][comparator]
        config["controls"][key] = {"positive": positive, "negative": negative}
        criteria[number - 1]["checks"].append({
            "id": key, "probeRef": rule["probeRef"], "comparatorRef": comparator,
            "inputs": {"fixture": ref, "trials": trials}, "expectedSourceRef": fixture["oracle"],
            "expected": dict.fromkeys(rule["expectedFields"], True),
            "requiredEvidence": list(dict.fromkeys(["navigation", *rule["evidence"], "screenshot"])),
            "minimumEvidence": "INDEPENDENT_VERIFIER", "selfCheckRef": rule["selfCheckRef"],
        })

    abc = ["A", "B", "C"]
    geometry = {"prizes": abc, "viewport": DESKTOP, "pointerDegrees": 0, "oracle": "geometry@1"}
    motion, pointer = "animation.motion@1", "wheel.sector.equals@1"
    register(3, "wheel.motion", motion, {**geometry, "comparators": [motion]},
             [0, 90, 210, 210, 210], [0, 0, 0, 0, 0], trials=3)
    register(5, "wheel.pointer", pointer, {**geometry, "comparators": [pointer]},
             {"rotation": 210, "display": "B"}, {"rotation": 210, "display": "A"}, trials=3)
    for number, key, kind, labels, viewport in (
        (1, "entry", "entry", abc, DESKTOP), (2, "edit", "edit", ["A", "B"], DESKTOP),
        (4, "rounds", "rounds", abc, DESKTOP),
        (6, "pair", "membership", ["A", "B"], DESKTOP),
        (6, "trio", "membership", ["A", "B", "D"], DESKTOP),
        (7, "phone320", "mobile", ["A", "B"], [320, 568]),
        (7, "phone390", "mobile", ["A", "B"], [390, 844]),
    ):
        fixture = _session(kind, labels, viewport)
        fault = fixture["negativeControl"]
        positive = deepcopy([options[0] for options in fixture["allowedEvents"]])
        negative = deepcopy(positive)
        negative[fault["index"]] = deepcopy(fault["event"])
        register(number, "wheel." + key, TRACE, fixture, positive, negative)
    return config, {"projectId": "P9", "nodeId": "N3", "harness": "codex",
                    "requirementRef": SOURCE, "requirement": REQUIREMENT, "criteria": criteria}

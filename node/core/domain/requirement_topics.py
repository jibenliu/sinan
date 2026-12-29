"""Local, bounded topic hints. Never treat a keyword as proof of a behavior.

This module is also loaded by file path from the isolated test launcher.
Keep it self-contained and do not read repository files or the environment.
"""
from __future__ import annotations

import re

_PATTERNS = {
    "normal": r"正常|成功|(?<!非)合法|(?<!无)有效输入|正数|常规|\b(?:normal|valid|success(?:ful)?|happy path|positive|basic)\b",
    "empty": r"空值|空白|为空|空(?:列表|输入|数组|字符|对象|数据|集|参数|格)|未填|缺失|无数据|\b(?:empty|null|nil|none|missing|blank|undefined)\b",
    "boundary": r"边界|临界|上限|下限|至多|至少|最多|最少|最大|最小|负数|零值|溢出|不超过|超过|大于|小于|等于|范围|[<>≤≥]|\b(?:zero|negative|overflow|underflow|min(?:imum)?|max(?:imum)?|limit|bounds?|boundar(?:y|ies)|threshold|range|edge|at least|at most)\b",
    "invalid": r"无效|非法|格式错|错误输入|错误参数|校验|拒绝|异常输入|数据格式错误|\b(?:invalid|malformed|validation|reject(?:ed)?|bad input|out of range)\b",
    "permission": r"权限|授权|越权|访问控制|角色|未登录|跨租户|只读|\b(?:permissions?|access|authori[sz]\w*|unauthori[sz]ed|forbidden|denied|unauthenticated|read only|roles?|tenant)\b",
    "concurrency": r"并发|同时|竞争|争抢|竞态|原子性|加锁|\b(?:concurrent(?:ly)?|concurrency|simultaneous|parallel|race|atomic|locking)\b",
    "duplicate": r"重复|幂等|去重|重放|只[能可]?一次|一次性|双击|不重不漏|\b(?:duplicates?|dedup\w*|idempoten\w*|exactly once|double click|replay|only once)\b",
    "recovery": r"超时|断网|重试|回滚|恢复|中断|故障|失败|\b(?:time ?outs?|retr(?:y|ies)|rollback|recover\w*|interrupt\w*|offline|failures?)\b",
    "compatibility": r"兼容|保持|仍然|不变|原有|回归|保留|\b(?:compatib\w*|preserv\w*|unchanged|regression|backwards?)\b",
}
TOPICS = tuple(_PATTERNS)
_MATCHERS = {key: re.compile(value) for key, value in _PATTERNS.items()}


def case_topics(key: str, *, limit: int = 2048) -> list[str]:
    # Bound the source before splitting camelCase. Only the fixed vocabulary
    # crosses the built-in sandbox boundary, never the original test names.
    words = re.sub(r"([a-z])([A-Z])", r"\1 \2", key[:limit])
    text = re.sub(r"[_./:\-]+", " ", words.casefold())
    return [label for label, pattern in _MATCHERS.items() if pattern.search(text)]

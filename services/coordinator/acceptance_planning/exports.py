"""Check the bounds of an inferred ID-count comparison before composing a method."""

from __future__ import annotations

import re

# Treat a negative selector as one token. In particular "unpaid" never matches
# "paid". An exclusion changes the selector, not the polarity of the download.
_SELECTOR = re.compile(
    r"(?P<exclude>(?:排除|(?:不|不得|不要|不能|不应)(?:含|包含|包括)|"
    r"\b(?:exclude|excluding|except|without|no|(?:do not|must not) include)\b)\s*(?:所有|全部|任何|any |all )?)?"
    r"(?:(?P<unpaid>(?:未|待|尚未|没有|非)(?:付款|支付|付清)|\b(?:unpaid|not (?:yet )?paid)\b)"
    r"|(?P<paid>已(?:经)?(?:付款|支付|付清|付)|(?:付款|支付)成功|付款|\bpaid\b)"
    r"|(?P<unreceived>(?:未|待)签收|\b(?:unreceived|not received)\b)"
    r"|(?P<received>已签收|\breceived\b))"
)
_OPPOSITE = {"paid": "unpaid", "unpaid": "paid", "received": "unreceived", "unreceived": "received"}
_LABELS = {"paid": "已付款", "unpaid": "未付款", "received": "已签收", "unreceived": "未签收"}
_ORDERS = re.compile(r"订单号?|\borders?\b")
_RETURNS = re.compile(r"退件|\breturns?\b")
_PAGE_COUNT = re.compile(r"([一二两三四五六七八九十]|[0-9]+)\s*页|\b(both|one|two|three|[0-9]+) pages?\b")
_NUMBERS = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8,
            "九": 9, "十": 10, "both": 2, "one": 1, "two": 2, "three": 3}
_NAVIGATION = re.compile(r"翻(?:到|至)第([一二两三四五六七八九十]|[0-9]+)页后?再?(?:导出|下载)也?(?:一样|一致|相同)")
# Context nouns are useful before the action. An additional output after it
# (e.g. "并生成对账资料") is a separate obligation, even with the same nouns.
_CONTEXT = re.compile(
    r"^(?:从|供|财务|仓库|台账|对账|资料|复盘|报表|附件|时|的|须|[，,\s]|(?:异步)?生成(?=[^，,]*时[，,]))+"
    r"(?=导出|下载)"
)

# Consume only language for the observable operation, rows, pages and ID
# multiplicity. Unknown qualifiers and obligations (even without punctuation)
# remain visible as gaps. Project-specific subjects come from triggerTerms.
_KNOWN = re.compile(
    r"导出|下载|生成清单|筛选|过滤|保留|保持|维持|修复|修正|纠正|"
    r"所有|全部|全量|跨页|每一?页|逐页|按页|分页|本页|当前|页面?|结果|记录|清单|"
    r"编号|列|读回|读取|解析|各|每一?(?:笔|条|个|行|张)|出现|恰好|正好|仅?一次|"
    r"不重不漏|(?:不|不能|不得|无)(?:重复|遗漏|漏单)(?:或遗漏|或重复)?|不多不少|"
    r"文件|附件|格式|包含|包括|例如|请|需要|支持|必须|应当|能够|可以|并且|同时|"
    r"[在从将把为按的上下只仅并且和与都要需须应能可再到成]|"
    r"(?a:\b(?:for example|please|export|download|filter(?:ed)?|preserve|keep|fix|repeat|"
    r"all|every|each|current|this|across|pages?|records?|rows?|results?|ids?|column|"
    r"format|files?|include|including|contain|containing|appears?|exactly|once|one row per|"
    r"(?:no|without) (?:any )?(?:duplicates?|omissions?|missing)(?: or (?:duplicates?|omissions?|missing))?|"
    r"the|a|an|for|from|of|as|to|in|on|with|and|only|must|should|be|can)\b)|"
    r"[\s，,。、.：:（）()]"
)


def _selectors(text):
    for match in _SELECTOR.finditer(text):
        key = match.lastgroup
        yield _OPPOSITE[key] if match["exclude"] else key


def _number(raw):
    return int(raw) if raw.isdecimal() else _NUMBERS[raw]


def export_gap(text, fixture, scopes):
    """Match a registered fixture, never synthesize a new oracle from the text."""
    selector = fixture.get("filter")
    if any(requested != selector for requested in _selectors(text)):
        return {"code": "FILTER_MISMATCH", "description": "现有夹具的筛选条件与原文不符，请补充对应记录和独立期望。"}
    if scopes and fixture.get("scope", "all") not in scopes:
        return {"code": "SCOPE_MISMATCH", "description": "现有导出检查的分页范围与要求不符。"}
    size = len(fixture.get("pages", []))
    if any(not 1 <= _number(page[1]) <= size for page in _NAVIGATION.finditer(text)):
        return {"code": "PAGE_COUNT_MISMATCH", "description": "夹具未覆盖指定页，无法核对该页的导出行为。"}
    text = _NAVIGATION.sub(" ", text)
    if any(_number(pages[1] or pages[2]) != size for pages in _PAGE_COUNT.finditer(text)):
        return {"code": "PAGE_COUNT_MISMATCH", "description": "夹具页数与要求不符，无法证明所需范围。"}

    for term in fixture.get("triggerTerms", ()):
        text = text.replace(term.casefold(), " ")
    if selector in {"paid", "unpaid"}:
        text = _ORDERS.sub(" ", text)
    if selector in {"received", "unreceived"}:
        text = _RETURNS.sub(" ", text)
    if fixture.get("format") == "csv":
        text = re.sub(r"(?a:\bcsv\b)", " ", text)
    text = _SELECTOR.sub(" ", _PAGE_COUNT.sub(" ", text))
    if _KNOWN.sub("", _CONTEXT.sub(" ", text)):
        return {"code": "UNCOVERED_EXPORT_CONDITION",
                "description": "当前检查只能核对指定记录的编号和出现次数。请核对导出对象，并为额外条件补充独立检查。"}
    return None


def export_description(clause, fixture):
    """Expose an inferred default in the same text the operator confirms."""
    selector = fixture.get("filter")
    if selector and not _SELECTOR.search(clause.casefold()):
        scope = "当前页" if fixture.get("scope") == "current" else "全部页面"
        default = f"验收默认按{_LABELS.get(selector, selector)}筛选，范围为{scope}"
        description = f"{clause}（{default}）"
        # A criterion and the original requirement each have a 2048-character limit.
        return description if len(description) <= 2048 else default
    return clause

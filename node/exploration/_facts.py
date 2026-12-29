"""Extract candidate facts without copying prose, test bodies, scripts or logs."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Iterator

from ._reader import safe_name


@dataclass(frozen=True)
class Fact:
    kind: str
    text: str
    line: int | None = None
    topic: str | None = None


_TEST_FILE = re.compile(
    r"(?:^test_.*\.py|.*_test\.(?:py|go)|.*\.(?:spec|test)\.[jt]sx?|.*Test\.(?:java|kt))$"
)
_ROUTE = re.compile(
    r"^\s*(?:@?[\w.]+\.)?(?P<method>get|post|put|delete|patch|route)"
    r"(?:\s*\(\s*['\"]|\s+)(?P<path>/[\w./{}:-]{1,96})(?=['\"\s]|$)", re.I,
)
_DOC_TOPICS = (
    ("exportScope", "当前页", re.compile(r"当前页|本页|current[ _-]page", re.I)),
    ("exportScope", "全部筛选结果", re.compile(
        r"(?:所有|全部|全量)(?:已)?(?:筛选|过滤|匹配)|(?:筛选|过滤)(?:下|后的?)的?(?:所有|全部|全量)|"
        r"all[ _-](?:filtered|matching)", re.I,
    )),
    ("pageSize", "每页条数", re.compile(
        r"(?:每页|page[ _-]?size)\s*[:=：]?\s*([1-9]\d{0,4})(?!\d)", re.I,
    )),
)
_LABELS = {"exportScope": "导出范围", "pageSize": "分页"}
_SENSITIVE = re.compile(
    r"password|passwd|secret|credential|authorization|bearer|token|cookie|"
    r"api[-_ ]?key|private[-_ ]?key|密钥|密码|凭据|://", re.I,
)


def _route(path: str, method: str = "", line: int | None = None) -> Fact | None:
    if not re.fullmatch(r"/[\w./{}:-]{1,96}", path):
        return None
    if not all(safe_name(part.strip("{}:")) for part in path.strip("/").split("/")):
        return None
    verb = method.upper() + " " if method and method.lower() != "route" else ""
    return Fact("interface", f"接口线索 {verb}{path}", line)


def _json_facts(name: str, text: str, project: str, version: str) -> Iterator[Fact]:
    data = json.loads(text)
    if name == "package.json":
        scripts = data.get("scripts") if isinstance(data, dict) else None
        if isinstance(scripts, dict) and isinstance(scripts.get("test"), str) and scripts["test"].strip():
            yield Fact("test", "测试清单含 scripts.test 入口。")
    elif name in {"openapi.json", "swagger.json"}:
        paths = data.get("paths") if isinstance(data, dict) else None
        if isinstance(paths, dict):
            for path in sorted(paths):
                if route := _route(path):
                    yield route
    else:
        if isinstance(data, dict):
            if data.get("projectId", project) != project or data.get("version", version) != version:
                return
            rows = data.get("failures", data.get("results"))
        else:
            rows = data
        if isinstance(rows, list):
            for row in rows:
                if not isinstance(row, dict) or row.get("projectId", project) != project:
                    continue
                if row.get("version", version) != version:
                    continue
                status = row.get("status", row.get("outcome"))
                if status not in ("failed", "fail", "FAILED", "FAIL", "ERROR", "error"):
                    continue
                test = row.get("testId", row.get("test"))
                if isinstance(test, str) and safe_name(test) and test.isidentifier():
                    yield Fact("failure", f"历史失败测试 {test}。")


def _document_line(line: str, number: int) -> Iterator[Fact]:
    # Ambiguous negative statements require a human to consult the document.
    if re.search(r"不|禁止|不得|排除|\b(?:not|never|forbid)\b", line, re.I):
        return
    export = re.search(r"导出|export", line, re.I)
    for topic, label, pattern in _DOC_TOPICS:
        if topic == "exportScope" and not export:
            continue
        match = pattern.search(line)
        if match:
            value = label + (match.group(1) if match.groups() else "")
            yield Fact("document", f"文档提及{_LABELS[topic]}为{value}。", number, topic)
    for extension in re.findall(r"\b(csv|xlsx|pdf|json)\b", line, re.I):
        yield Fact("document", f"文档提及{'导出' if export else ''} {extension.upper()} 文件格式。", number)


def extract(path: str, data: bytes | None, project: str, version: str) -> Iterator[Fact]:
    if data is None:
        yield Fact("directory", f"可查阅目录 {path.rsplit('/', 1)[-1]}。")
        return
    name = path.rsplit("/", 1)[-1]
    text = data.decode("utf-8-sig")
    if "\0" in text:
        raise ValueError("binary content")
    if name.lower().endswith(".json"):
        yield from _json_facts(name.lower(), text, project, version)
        return
    if _TEST_FILE.fullmatch(name):
        yield Fact("test", f"候选测试入口 {name}。")
        return
    document = name.lower().endswith((".md", ".rst", ".txt"))
    schema = name.lower().endswith((".yaml", ".yml"))
    for number, line in enumerate(text.splitlines(), start=1):
        if len(line) > 512 or _SENSITIVE.search(line):
            continue
        if document:
            yield from _document_line(line, number)
        if schema:
            if match := re.fullmatch(r"\s+(/[^\s]+):\s*", line):
                if route := _route(match[1], line=number):
                    yield route
        elif match := _ROUTE.match(line):
            if route := _route(match["path"], match["method"], number):
                yield route

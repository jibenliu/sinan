"""Chinese and English lexical rules in match priority order."""

from __future__ import annotations

import re


_ALLOW_ACTIONS_CN = (
    "修改|改动|改写|改|写入|写|创建|新建|开发|编辑|调整|更新"
)
_DENY_ACTIONS_CN = (
    "修改|改动|改写|改|写入|写|创建|新建|删除|删|更新|变更|调整|重写|"
    "操作|开发|编辑|新增|回填"
)
_DENY_PREFIX_CN = (
    "禁止|不得|不要|不能|不可|不允许|不许|不准|严禁|请勿|切勿|切忌|勿|别|"
    "无需|不用|无须|不应|不应当|不应该"
)
_DENY_MODIFIER_CN = "随意|擅自|直接|再|去|乱|偷偷|顺便"

_ALLOW_VERB_CN_RE = re.compile(
    r"(?:(?:只能|仅能|只能够|仅能够|只可|仅可)\s*(?:"
    + _ALLOW_ACTIONS_CN
    + r")|(?:只|仅)(?:允许|可以|可|能|能够)?\s*(?:"
    + _ALLOW_ACTIONS_CN
    + r")|(?:允许|可以)\s*(?:"
    + _ALLOW_ACTIONS_CN
    + r")|(?:只|仅)?可\s*(?:"
    + _ALLOW_ACTIONS_CN
    + r")|负责\s*(?:"
    + _ALLOW_ACTIONS_CN
    + r"))"
)
_BARE_ALLOW_VERB_CN_RE = re.compile(r"(?:写入|创建|新建)")
_DENY_VERB_CN_RE = re.compile(
    r"(?:(?:"
    + _DENY_PREFIX_CN
    + r")\s*(?:(?:"
    + _DENY_MODIFIER_CN
    + r")\s*)?(?:"
    + _DENY_ACTIONS_CN
    + r")|不(?:应|应当|应该)?(?:(?:"
    + _DENY_MODIFIER_CN
    + r")\s*)?(?:"
    + _DENY_ACTIONS_CN
    + r"))"
)
_ALLOW_VERB_EN_RE = re.compile(
    r"(?:(?:only\s+(?:modify|change|edit|write|create|touch|update|develop|implement|work\s+on))"
    r"|(?:(?:may|can|allowed\s+to|permitted\s+to|authorized\s+to|allow(?:s|ed)?|permit(?:s|ted)?)"
    r"\s+(?:to\s+)?(?:modify|change|edit|write|create|touch|update|develop|implement|"
    r"modifying|changing|editing|writing|creating|touching|updating|developing|implementing))"
    r"|(?:(?:modify|change|edit|write|create|touch|update)\s+only)"
    # An imperative at the start of a clause is an explicit write request
    # (e.g. the wizard's English example: "Update the page copy in
    # web/index.html ... Do not modify ac/store.py.").  Without this the
    # compiler only saw the DENY clause and produced an ALLOW-empty task that
    # the agent could not modify -> AC01 failed -> stuck VERIFYING.
    r"|^(?:please\s+)?(?:update|modify|change|edit|touch|fix|implement|develop|add|remove|delete|rename)\b)",
    re.IGNORECASE,
)
_BARE_ALLOW_VERB_EN_RE = re.compile(r"\b(?:write|create)\b", re.IGNORECASE)
_DENY_VERB_EN_RE = re.compile(
    r"(?:(?:(?:do\s+not|don't|must\s+not|mustn't|shall\s+not|should\s+not|cannot|can't|"
    r"may\s+not|will\s+not|never)\s+(?:modify|change|edit|write|create|touch|update|delete|"
    r"remove|mutate|overwrite|alter))"
    r"|(?:(?:forbid|forbids|forbidden|prohibit|prohibits|prohibited|disallow|disallows|"
    r"disallowed)\s+(?:to\s+)?(?:modify|change|edit|write|create|touch|update|delete|"
    r"remove|mutate|overwrite|alter))"
    r"|(?:(?:no|without)\s+(?:modifying|changing|editing|writing|creating|touching|"
    r"updating|deleting|removing|mutating|overwriting|altering))"
    r"|(?:(?:is|are)\s+(?:forbidden|prohibited|disallowed)\s+(?:to|from)\s+"
    r"(?:modify|change|edit|write|create|touch|update|delete|remove|mutate|overwrite|alter|"
    r"modifying|changing|editing|writing|creating|touching|updating|deleting|removing|"
    r"mutating|overwriting|altering))"
    r"|(?:no\s+(?:modifications?|changes?|edits?|writes?)\s+to)"
    r"|(?:^|[;,]\s*)(?:not)\s+(?:modify|change|edit|write|create|touch|update|delete))",
    re.IGNORECASE,
)

_QUERY_READONLY_RE = re.compile(
    r"(?:只读(?:的)?查询(?:入口|层|接口|端口|模块|能力)?"
    r"|查询(?:入口|层|接口|端口|模块)?\s*(?:必须|应当|需|需要|须|保持|是|为)?\s*只读"
    r"|查询(?:入口|层|接口|端口|模块)?\s*(?:只能|仅能|仅可)\s*(?:读|读取)"
    r"|read[- ]?only\s+quer(?:y|ies)(?:\s+(?:entry|layer|port|endpoint|interface|module|api))?"
    r"|quer(?:y|ies)\s+(?:is|are|must\s+be|should\s+be|remains?|stays?)\s+read[- ]?only"
    r"|(?:quer(?:y|ies)(?:\s+(?:endpoints?|layer|entry|port|interface|module|api))?)\s+"
    r"(?:(?:must|should|shall)\s+)?(?:remain|stay|be|are|is)?\s*read[- ]?only"
    r"|(?:keep|leave)\s+(?:the\s+)?quer(?:y|ies)(?:\s+(?:endpoints?|layer|entry|port|interface|module|api))?\s+read[- ]?only"
    r"|read[- ]?only\s+querying)",
    re.IGNORECASE,
)
_QUERY_WRITEBACK_DENY_RE = re.compile(
    r"(?:(?:禁止|不得|不要|不能|不可|不允许|严禁|请勿)\s*(?:随意|擅自|直接)?\s*"
    r"(?:修改|改动|写入|写)?\s*(?:任何)?\s*(?:查询)?回填"
    r"|查询\s*(?:不得|不能|不可|禁止|不要|严禁|不允许|不应|不应当|不应该)\s*"
    r"(?:回填|写入|修改|改写|改变|写)"
    r"|(?:no|forbid|forbids|forbidden|prohibit|prohibits|prohibited|without|must\s+not|"
    r"do\s+not|may\s+not|should\s+not|cannot)\s+(?:any\s+)?(?:query\s+)?write[-\s]?back"
    r"|(?:query\s+)?write[-\s]?back\s+(?:is|must\s+be)\s+(?:forbidden|prohibited|disallowed)"
    r"|quer(?:y|ies)\s+(?:must\s+not|may\s+not|should\s+not|cannot|do\s+not|will\s+not)"
    r"\s+(?:write\s+back|writeback|write\s+to|mutate|update)"
    r"|no\s+query\s+write[-\s]?back|without\s+write[-\s]?back|"
    r"不得回填|禁止回填|不回填)",
    re.IGNORECASE,
)
_QUERY_WRITEBACK_ALLOW_RE = re.compile(
    r"(?:(?:允许|可以|可|只允许|仅允许)\s*(?:修改|改动|写入|写)?\s*"
    r"(?:任何)?\s*(?:查询)?回填"
    r"|(?:allow|permit)\s+(?:any\s+)?(?:query\s+)?write[-\s]?back"
    r"|(?:allow|permit)\s+(?:the\s+)?quer(?:y|ies)\s+to\s+(?:write\s+back|writeback|mutate))",
    re.IGNORECASE,
)
_AGENT_READONLY_RE = re.compile(
    r"(?:(?:agent|智能体|代理)\s*(?:全程|始终|全程保持|一直)?\s*"
    r"(?:只读|只能读|仅能读|仅可读|仅读|无写权限)"
    r"|(?:全程|始终)?\s*只读\s*(?:agent|智能体|代理)"
    r"|(?:keep|leave)\s+(?:the\s+)?agent\s+read[- ]?only"
    r"|no\s+agent\s+writes?|agent\s+writes?\s+(?:are|must\s+be)\s+(?:forbidden|prohibited|disallowed)"
    r"|agent\s+(?:is|must\s+be|should\s+be|remains?|stays?)\s+(?:read[- ]?only|readonly)"
    r"|read[- ]?only\s+agent"
    r"|agent\s+(?:has\s+)?no\s+write"
    r"|agent\s+(?:may|can|must)\s+only\s+read"
    r"|agent\s+(?:may\s+not|must\s+not|cannot|can't|should\s+not)\s+write"
    r"|agent\s+(?:is\s+)?(?:not\s+allowed|forbidden|prohibited)\s+to\s+write)",
    re.IGNORECASE,
)
_AGENT_WRITE_DENY_RE = re.compile(
    r"(?:(?:禁止|不得|不要|不能|不可|不允许|严禁|请勿)\s*(?:Agent|智能体|代理|agent)\s*"
    r"(?:写入|修改|改动|写|改|删除|操作|编辑|创建)"
    r"|(?:Agent|智能体|代理|agent)\s*(?:不得|不能|不可|禁止|不要|严禁)\s*"
    r"(?:写入|修改|改动|写|改|删除|操作|编辑|创建)"
    r"|(?:do\s+not|must\s+not|may\s+not|should\s+not|cannot|never|forbid|prohibit)\s+"
    r"(?:let\s+|allow\s+)?(?:the\s+)?agent\s+(?:to\s+)?"
    r"(?:write|modify|change|edit|delete|touch|mutate)"
    r"|agent\s+(?:must\s+not|may\s+not|should\s+not|cannot|can't|is\s+forbidden\s+to|"
    r"is\s+not\s+allowed\s+to)\s+(?:write|modify|change|edit|delete|touch|mutate))",
    re.IGNORECASE,
)
_AGENT_WRITE_ALLOW_RE = re.compile(
    r"(?:(?:允许|可以|可|只允许|仅允许)\s*(?:Agent|智能体|代理|agent)\s*"
    r"(?:写入|修改|改动|写|改|编辑|创建|删除|操作)"
    r"|(?:allow|permit)\s+(?:the\s+)?agent\s+(?:to\s+)?"
    r"(?:write|modify|change|edit|create|delete|touch))",
    re.IGNORECASE,
)
_READ_EXPLORATION_RE = re.compile(
    r"(?:读取|查看|只读|读懂|查阅|检查|read|inspect|examine|look\s+at)"
    r"[^。；;，,\n]{0,30}?"
    r"(调度模块|调度逻辑|调度代码|调度|scheduling(?:\s+(?:module|logic|code))?|"
    r"interface|接口|table\s+names?|表名|表结构|数据库结构)",
    re.IGNORECASE,
)
_EVENT_AUDIT_RE = re.compile(
    r"事件\s*n|event\s*n\b|审计\s*rev|audit\s+rev\b",
    re.IGNORECASE,
)
_BARE_SENSITIVE_WRITE_RE = re.compile(
    r"(?:改写|重写|修改|写入|删除|调整)\s*"
    r"(调度模块|调度逻辑|调度代码|调度|数据库结构|数据库表结构|表结构|表名|"
    r"interface|table\s+names?)",
    re.IGNORECASE,
)
_NEW_DELIVERABLE_RE = re.compile(
    r"(?:新增|增加|添加|实现|构建|引入|add|implement|introduce|build)\s*"
    r"(?:一个|新的|新|a\s+|an\s+|the\s+)?"
    r"([^，,。；;、和与及\n]{1,40})",
    re.IGNORECASE,
)
_OLD_TIME_RE = re.compile(
    r"旧记录|历史记录|缺少时间|无绝对时间|没有时间|显示未知|"
    r"show\s+unknown|display\s+unknown|unknown\s+time|missing\s+time",
    re.IGNORECASE,
)
_NEGATIVE_TEST_CUES = {
    "out_of_order": re.compile(r"错序|乱序|顺序错|out[- ]of[- ]order", re.IGNORECASE),
    "cross_task": re.compile(r"跨任务|cross[- ]task", re.IGNORECASE),
    "query_side_effect": re.compile(
        r"查询副作用|query\s+side[- ]?effect", re.IGNORECASE
    ),
    "fabricated_time": re.compile(
        r"伪造时间|fabricated\s+time|fake\s+time|forged\s+time", re.IGNORECASE
    ),
}
_NEGATIVE_TEST_CUE_RE = re.compile(
    r"反例|counter[- ]?example|counterexample|negative\s+test",
    re.IGNORECASE,
)

_CATEGORY_PATTERNS: tuple[tuple[str, re.Pattern[str], str], ...] = (
    (
        "query",
        re.compile(
            r"只读(?:的)?查询(?:入口|层|接口|端口|模块)?|查询入口|"
            r"read[- ]?only\s+quer(?:y|ies)(?:\s+(?:entry|layer|port|endpoint|interface|module|api))?|"
            r"query\s+entry",
            re.IGNORECASE,
        ),
        "path:query",
    ),
    (
        "frontend",
        re.compile(
            r"前端(?:页面|界面|组件|代码|开发|时间线)?|"
            r"front[- ]?end(?:\s+(?:page|ui|component|code|development|timeline))?|"
            r"web\s+(?:ui|frontend)",
            re.IGNORECASE,
        ),
        "path:frontend",
    ),
    (
        "tests",
        re.compile(
            r"对应测试|测试(?:用例|代码|文件)?|tests?(?:\s+(?:suite|files?))?",
            re.IGNORECASE,
        ),
        "path:tests",
    ),
)

_BROAD_OBJECT_RE = re.compile(
    r"^(?:all|any|every|everything|anything|all\s+files?|any\s+files?|all\s+paths?|"
    r"any\s+paths?|all\s+directories|everything|whole\s+repo|entire\s+repo|"
    r"any\s+code|all\s+code|任意文件|任意路径|任意代码|所有文件|全部文件|任何文件|"
    r"所有路径|全部路径|所有代码|整个仓库|全仓库|整个项目|整个代码库|任何东西)$",
    re.IGNORECASE,
)
_BROAD_ITEM_CUES = (
    "任意文件",
    "任意路径",
    "任意代码",
    "所有文件",
    "全部文件",
    "任何文件",
    "所有路径",
    "全部路径",
    "所有代码",
    "整个仓库",
    "全仓库",
    "整个项目",
    "整个代码库",
    "all files",
    "any file",
    "any files",
    "any path",
    "all paths",
    "everything",
    "anything",
    "all code",
    "any code",
)
_PATH_BROAD_RE = re.compile(r"^(?:\*+|\*+/\*+|\*+\.\*+|/|\./|\*\*/\*+)$")
_PATH_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9_./\\-])[A-Za-z0-9_.@+*\\:/-]+"
    r"(?![A-Za-z0-9_./\\-])"
)
_QUOTED_PATH_RE = re.compile(
    r"`([^`\n]{1,200})`|“([^”\n]{1,200})”|「([^」\n]{1,200})」|"
    r"『([^』\n]{1,200})』|\"([^\"\n]{1,200})\""
)
_CITATION_QUOTE_RE = re.compile(
    r"“([^”\n]{1,400})”|「([^」\n]{1,400})」|『([^』\n]{1,400})』|"
    r"\"([^\"\n]{1,400})\""
)
_EXAMPLE_CUE_RE = re.compile(
    r"示例|例子|样例|例如|比如|for\s+example|e\.g\.|error\s+message|错误提示|"
    r"文档说|仓库说明|引用",
    re.IGNORECASE,
)
_EXCEPTION_CUE_RE = re.compile(
    r"除了|除[^。；;，,\n]{0,20}?外|except|other\s+than|excluding|unless|but\s+not",
    re.IGNORECASE,
)
_QUESTION_RE = re.compile(
    r"是否|能否|可否|要不要|该不该|应不应该|whether|should\s+we|can\s+we|may\s+we|"
    r"is\s+it\s+allowed|are\s+we\s+allowed",
    re.IGNORECASE,
)
_KEEP_UNCHANGED_CN_RE = re.compile(
    r"(?:保持|维持)\s*([^。；;，,\n]{1,40}?)\s*(?:不变|保持不变|不变更)"
    r"|([\u4e00-\u9fffA-Za-z0-9_./-]{1,30}?)\s*(?:保持不变|不变)"
)
_KEEP_UNCHANGED_EN_RE = re.compile(
    r"(?:keep|leave)\s+([^.;,\n]{1,60}?)\s+(?:unchanged|intact)"
    r"|([^.;,\n]{1,60}?)\s+(?:must|should|shall)?\s*(?:remain|stay)\s+unchanged",
    re.IGNORECASE,
)
_AC_RANGE_RE = re.compile(
    r"(?<![A-Za-z0-9_])AC(\d+)\s*[-~～至到]\s*AC(\d+)(?![0-9])"
)
_AC_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9_])AC\d+(?![0-9])")

_STOP_ITEMS = {
    "the",
    "a",
    "an",
    "to",
    "of",
    "for",
    "in",
    "on",
    "at",
    "under",
    "with",
    "and",
    "or",
    "corresponding",
    "related",
    "existing",
    "current",
    "files",
    "file",
    "code",
    "changes",
    "change",
    "modification",
    "modifications",
    "write",
    "writes",
    "writing",
    "修改",
    "改动",
    "写入",
    "写",
    "删除",
    "创建",
    "代码",
    "文件",
    "内容",
    "部分",
    "相关",
    "对应",
    "现有",
    "当前",
    "以及",
    "等",
    "它",
    "这个",
    "这些",
}
_SENSITIVE_OBJECT_TERMS = (
    "调度",
    "数据库",
    "表结构",
    "表名",
    "事件写入",
    "interface",
    "schema",
    "table",
    "scheduling",
)

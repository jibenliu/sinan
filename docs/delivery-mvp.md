# 外置多角色交付 MVP（`sinan_delivery`）

> 状态：仓库内的独立 MVP 实现，尚未发布，也未经过生产环境验证。只读的 Q1/Q10 响应已对本地真实
> Sinan QA 实例做联调；完整发布流程仍需人工在 Sinan 中创建任务并走完审批。
> 本文描述的是当前开发分支中新增的包与行为，不代表已经上线。

## 1. 定位与边界

`sinan_delivery` 是围绕 Sinan 的**薄、本地、单用户、单项目**交付工作流：

- 用可切换的“工作模式”（research / product / architecture）把 brief 变成计划和可人工审批的工件；
- 在本地执行**唯一一次** P 阶段人工计划门禁（`approve-plan`），记录工件 sha256 与批准人；
- 生成给开发者/人工在 Sinan 创建任务时使用的 `build-packet.md`；
- 只通过 Sinan 既有的**只读** REST API 获取用户已经创建的任务与证据；
- 生成记忆候选，只有人工 `promote` 后才进入共享记忆。
- 记录人工补充信息、澄清与变更请求（`feedback`），把不改变验收的指导与必须重审的变更分开；计划变化后旧审批与旧任务证据不再自动适用于当前计划（V8-lite，见 4.5）。
- 通过可编辑的能力注册表和本地 AI 命令做需求影子分诊（`intent-review`；也可在 `approve-plan` 中显式配置 router 参数自动运行/复用）：生成候选解释、假设、未知与澄清问题，并支持回答问题后重新分诊；只记录建议，不改变审批门禁（见 4.6）。

### 需求理解的 V8-lite 按需取用

当前落地的是与“计划门禁”直接相关的轻量能力：product/architecture 要求区分明确要求、关键假设与未知；人工记录的补充信息按 kind 分类并进入下一次起草提示词；变更重新审批时，已确认的反馈与工件哈希一起冻结进 `gate.feedbackAtApproval`；计划变化后旧任务链接不再算当前计划证据。

影子分诊提供三个 AI 生成（不是独立验证）的能力：A1-lite 在需求可能有多种解释时生成至少两个候选解释；A2-lite 提取隐含假设与未知；A7-lite 在预算内提出高影响澄清问题。AI 只能选择 `.sinan-delivery/validation/registry.json` 中启用的能力，输出必须通过确定性 schema 与一致性校验；硬触发会抬高最低建议，AI 不能降低。

**没有实现**完整 V8 的 A1 多模型并行/多数投票与确定性语义变异、A3 证据图谱与有效独立证据数、A4/A5 自动区分性反例与反事实业务 Oracle、A6 数值风险评分、A7 信息熵自动提问；A2 没有假设依赖图或影响度计算；A8 仍只做到本地单次计划门禁的哈希冻结、变更失效与上一版审批记录，没有完整契约编译器、冻结条件完备性检查或自动放行状态机。`feedback` 的 kind 由记录人声明，不是由模型从自由文本自动判定；没有独立业务预期时，任何推断都不会自动成为验收事实。

当前只开放 **L0 影子运行**：AI 建议不修改工件、门禁、handoff 或 Sinan 状态，也不会在后台自动触发。product/architecture 起草后，由人显式运行 `intent-review`，或在 `approve-plan` 中提供 router 参数，让它在人工审批前自动运行/复用一次；两种情况都必须显式配置本地命令和模型标识。L1 强制执行、L2 减负和 L3 低风险自治验收尚未启用，注册表会拒绝非 `shadow` 模式或自动验收配置。注册表目前只允许启用内置能力；外部验证器、证据源、业务 Oracle 和模型提供方的注册尚未实现。

Sinan 仍是以下事项的唯一权威：

- 任务创建、目标、执行（D）与验证（C）；
- 断言包与 evidence；
- CORRECTION / FINAL 等审批和最终验收。

### 明确不做的事

- 不新增角色表或记忆表，不修改 coordinator 的 API/DB/数据结构。
- 不自动创建 Sinan 任务，不调用 `POST /v1/tasks`。
- 不创建、修改、批准或拒绝任何 Sinan approval，不发送控制命令，不自动开启 maker-checker。
- 不修改断言包；不重做 Sinan 的执行或验证，也不在本包中运行受控任务。
- 不默认调用任何模型；只有在显式传入 `--agent-cmd` 或 `--router-cmd` 时才运行本地命令。
- 不在后台自动触发 AI 需求分诊，也不自动批准或自动验收；只有 `approve-plan` 显式带 router 参数时才在人工审批前自动运行/复用一次分诊，且失败不阻断审批。AI 建议不阻断也不替代 `approve-plan` 与 Sinan FINAL 人工审批。
- 不自动写入 `memory/decisions.md` / `memory/lessons.md`，不自动修改 `skills/`。
- 不实现多用户认证、Web UI、服务端或跨项目调度。
- 不把阶段、断言 PASS 或 `acceptanceEligible` 猜测成“已接受”，判定口径见第 5 节。

## 2. 本地数据与共享事实

`--root DIR` 表示**项目根目录**（省略时为当前工作目录）；所有状态位于 `<root>/.sinan-delivery/`。`--root` 可写在子命令前或后。

```text
<project>/.sinan-delivery/
├── config.json                    # schemaVersion、可选 apiUrl/projectId/actor
├── memory/
│   ├── decisions.md               # 人工晋升的共享决策（单一事实来源）
│   ├── lessons.md                 # 人工晋升的共享教训
│   └── candidates/<id>.json       # 待人工审核的候选（不会被注入提示词）
├── skills/<role>.md               # 项目级技能覆盖；init 时从内置复制，可人工编辑
├── validation/
│   └── registry.json              # AI 分诊能力、策略与硬触发注册表；人工可编辑
└── campaigns/<campaign-id>/
    ├── brief.md                   # 人工可随时编辑；CLI 不会覆盖
    ├── campaign.json              # 阶段、工件、提示词、门禁、handoff、link、sync、feedback 与分诊摘要
    ├── artifacts/<role>.md        # research / product / architecture 工件
    ├── prompts/<role>.md          # 最新提示词
    ├── prompts/<role>.stderr.log  # agent 的 stderr（成功或失败都会写）
    ├── prompts/<role>.agent.json  # agent 元数据（不含命令、提示词或环境）
    ├── build-packet.md            # handoff 生成，可人工编辑
    ├── validation/
    │   ├── runs/<run-id>.json     # AI 分诊记录（输入摘要、AI 原始建议、策略后建议）
    │   ├── prompts/<run-id>.md    # 实际发送给 router 的提示词
    │   └── logs/<run-id>.*        # 原始输出、stderr 与 agent 元数据（不含命令）
    └── evidence/
        ├── task.json              # Sinan Q1 原始响应
        ├── evidence-bundles.json  # Sinan Q10 原始响应
        ├── summary.json           # 同步摘要
        └── archive/...            # 重新 link 时旧证据的归档
```

约定：

- 角色是工作模式，不是常驻 agent；共享事实只在 `memory/` 保存一份，`skills/` 只放操作程序，不复制项目事实。
- 所有 JSON/文本以 UTF-8 写入，状态、工件、记忆采用同目录临时文件 + `fsync` + `os.replace` 的原子写入。
- `brief.md` 与工件不会被后台任务重写。审批后手工修改工件会使门禁失效；CLI 不允许在已有门禁后再次用 `draft` 覆盖工件，需要人工复核并重新 `approve-plan`。
- `feedback` 是 `campaign.json` 中的追加式记录，不会写回工件；`approve-plan` 只把截至该次审批的记录 ID 固定到门禁中。改变范围、验收或权限时必须人工修订工件并重新审批，CLI 不会自动改写。
- `validation/registry.json` 由 `init` 创建且不会被覆盖；AI 也只能从中选择启用的能力。注册表里未实现的能力 id、非 `shadow` 模式或自动验收配置会被拒绝。
- AI 分诊记录只是影子建议，不是已验证事实；`campaign.json.validation` 只保存最新摘要与记录 sha256。记录缺失、被改动或与当前计划不一致时，`status` 会告警，过期的记录不会进入人工审批快照。
- `build-packet.md` 已存在且计划未变时，`handoff` 默认保留现有内容（可能含人工编辑）；重建需要显式 `--force`。
- `evidence/*.json` 是工具维护的原始证据，`sync` 会覆盖它们；重新 `link-task` 会先把旧文件移到 `evidence/archive/`。人工笔记请另存，不要写进这些固定文件名。
- `--id` 可显式指定 campaign id（小写字母、数字、连字符）。测试/复现可用环境变量 `SINAN_DELIVERY_NOW=<ISO-8601>` 固定时间；候选 id 由时间与内容确定性生成。默认使用真实 UTC 时间。
- 非法 campaign/candidate id、`..`、路径分隔符以及指向活动目录之外的符号链接会被拒绝。

## 3. 运行方式

要求 Python ≥ 3.10，仅使用标准库；不需要安装新依赖。默认不需要网络：仅 `link-task`/`sync` 会只读访问 Sinan；`draft --agent-cmd`、`intent-review` 以及带 router 参数的 `approve-plan` 只有在显式提供本地命令时才会执行可能联网的 agent。

从仓库根目录运行（`sinan_delivery/` 与仓库根相对）：

```bash
python -m sinan_delivery --help
# 或 python3 -m sinan_delivery --help
```

每个子命令都有帮助：

```bash
python -m sinan_delivery draft --help
python -m sinan_delivery link-task --help
```

`--json` 可写在子命令前或后，输出机器可读 JSON；所有命令的出错信息写到 stderr，非零退出码表示失败（参数用法错误通常为 2）。

## 4. 快速开始

下面示例在仓库根目录执行，用临时目录承载演示状态，避免把 `.sinan-delivery/` 写进仓库。实际使用时省略 `--root` 即在当前项目根写入 `.sinan-delivery/`。

```bash
DEMO_ROOT="$(mktemp -d)"
sd() { python -m sinan_delivery --root "$DEMO_ROOT" "$@"; }

# 1) 初始化：config、memory、candidates、skills、campaigns
sd init \
  --api-url http://127.0.0.1:8080 \
  --project '<PROJECT_ID>' \
  --actor actor:U7

# 2) 新建 campaign（省略 --id 时由标题和 UTC 时间生成），然后编辑 brief.md
sd new "费用报销 MVP" --description "为小团队提供离线费用报销流程" --id demo
$EDITOR "$DEMO_ROOT/.sinan-delivery/campaigns/demo/brief.md"
```

`init` 可重复执行：不会覆盖已有人工编辑的技能、记忆或额外配置；需要更新的 `apiUrl/projectId/actor` 可用显式参数覆盖。`apiUrl` 不允许包含用户名、密码、查询参数或片段。

### 4.1 起草工件

research 是可选阶段；product 无前置依赖；architecture 要求 product 工件已经存在（不要求 product 先单独审批）。

```bash
# 可选调研：导入已有 Markdown
sd draft demo research --input research.md

# product：只生成提示词（默认不调用模型）
sd draft demo product
# 或导入已有 Markdown 作为工件
sd draft demo product --input product.md

# architecture：product 工件必须存在
sd draft demo architecture --input architecture.md
```

`draft` 每次都会把构造好的提示词保存到 `prompts/<role>.md`，其中包含：

1. 角色技能（`skills/<role>.md` 存在则用项目覆盖，否则用包内置 `sinan_delivery/skills/<role>.md`）；
2. 活动 `brief.md`；
3. 所需前置工件（research 可选；architecture 还包含 product）；
4. **仅经人工 `promote` 的共享记忆**（按相关性与新近度选取，最多 6000 字符 / 20 条）；
5. 最近的补充信息与澄清记录（最多 20 条 / 6000 字符，按原话记录；未决的变更请求不得当作已批准）；
6. 输出要求与边界（不代替审批、不创建任务、不输出秘密等）。

候选记忆不会被读取为事实，也不会注入提示词。

内置 product/architecture 技能（版本 `0.2.0`）要求输出“关键假设”与“未知与待确认/未决问题”，并区分已确认事实、假设与未知；架构技能还会逐条回应 product 的验收标准。

#### 显式运行本地 agent（可选）

不传 `--input` / `--agent-cmd` 时只保存提示词，不调用任何模型。显式传入命令后才运行本地 agent：

```bash
sd draft demo product \
  --agent-cmd 'codex exec --sandbox read-only -C {project} -'

sd draft demo architecture \
  --agent-cmd 'codex exec --sandbox read-only -C {project} -' \
  --timeout 300 --max-output-bytes 2000000
```

行为与限制：

- 模板由 `shlex` 解析，**不经 shell**；shell 元字符不会被执行。`{project}` 替换为项目根路径。
- 提示词写入命令的 stdin；stdout 原样保存为 `artifacts/<role>.md`；stderr 保存到 `prompts/<role>.stderr.log`。
- 默认超时 300 秒，stdout/stderr 各自默认上限 2,000,000 字节；超时或超限会终止整个进程组。
- 命令失败、超时、输出超限、stdout 非 UTF-8 或为空时：**不写入/不破坏工件，不改变阶段状态**，只保存提示词与失败日志，并返回非零退出码。
- agent 元数据日志不保存命令、提示词或环境变量，避免把命令模板中的秘密写入磁盘。
- `codex exec` 的 `-` 等参数需按你本机安装的 CLI 版本核实；本 MVP 不内置或验证任何具体 agent。stdout 只是草稿，不是已验证事实，人工需检查后再进入门禁。

### 4.2 人工计划门禁与 handoff

```bash
# 产品与架构都起草后，由人执行一次审批；research 若已有工件会一并纳入
sd approve-plan demo --by "张三" --note "范围、验收标准与架构约束已评审"

# 生成给人工创建 Sinan 任务用的构建包
sd handoff demo
```

- `approve-plan` 要求 `artifacts/product.md` 与 `artifacts/architecture.md` 都存在；若 `artifacts/research.md` 存在也计算哈希并纳入。
- 它记录每个工件 sha256、`--by` 人工显示名、时间和可选备注。`--by` 是本地声明身份，**不是认证**；没有额外的逐文档审批步骤。
- `approve-plan` 只写本地 `campaign.json`，不会创建或修改 Sinan approval，也不会启用 maker-checker。
- `approve-plan` 可选同时提供 `--router-cmd` / `--router-label`，在人工审批前自动运行或复用一次 AI 需求影子分诊；分诊失败只产生警告，不阻断人工审批，详见 4.6。
- 审批前 `handoff` 会被拒绝。手工改动任一工件会使门禁失效，`handoff`/`link-task` 会拒绝继续，直到人工复核并重新 `approve-plan`。
- 审批后记录 `acceptance` / `scope` / `authority` 类 `feedback` 会使旧门禁失效；`handoff`、`link-task` 被阻断。此时 `approve-plan` 要求先修订 product/architecture 工件：若工件哈希与上一版完全相同会被拒绝；修订后重新批准会在 `gate.previous` 保留旧审批，并记录 `feedbackAtApproval`、`acknowledgedChangeIds`。详见 4.5。
- `handoff` 生成 `build-packet.md`，包含：范围、验收标准、架构约束、风险、来源、人工确认清单、创建 Sinan 任务时需要人确认的要点、截至本门禁的“需求澄清与已确认变更”，以及来源工件全文附录。若工件缺少具名章节，会给出明确警告并使用 brief/描述或要求人工补齐，但不会编造内容。
- 重新批准后，属于旧计划的 `build-packet.md` 必须用 `handoff --force` 重建；属于旧计划的 Sinan 任务链接也不再适用于当前计划（见 4.3）。

### 4.3 由人在 Sinan 创建任务，再只读链接与同步

**本工具不会创建任务。** 请由人本人在 Sinan 中创建任务、设置目标/验收并完成执行与审批流程；断言包与审批策略保持不变。拿到任务 ID 后：

```bash
sd link-task demo <taskId> \
  --api-url http://127.0.0.1:8080 \
  --project '<PROJECT_ID>' \
  --actor actor:U7

sd sync demo
sd status demo
sd status demo --json
```

- `link-task` 只调用 `GET /v1/tasks/{taskId}`；要求 P 门禁有效且 `handoff` 生成的 packet 与当前计划一致。响应中的 `projectId`（若提供）必须匹配 `--project`，`taskId` 必须与请求一致。
- 新链接会保存当前门禁工件的 `planArtifacts` 快照。计划工件变化、门禁失效或快照与当前计划不一致时，链接会显示 `currentPlan=false`，`sync` 会直接拒绝且不发送网络请求；请为当前计划在 Sinan 新建任务后重新 `link-task`。升级前创建、没有 `planArtifacts` 的链接同样视为未绑定当前计划。
- `api-url`、`project`、`actor` 的解析优先级为：命令行参数 → 环境变量（`SINAN_API_URL`、`SINAN_PROJECT_ID`、`SINAN_ACTOR`）→ `config.json`。`actor` 可省略（开发模式通常需要它；受信任模式见第 7 节）。
- `sync` 只调用 `GET /v1/tasks/{taskId}` 和 `GET /v1/tasks/{taskId}/evidence-bundles`，把原始响应对应保存为 `evidence/task.json`、`evidence/evidence-bundles.json`，并生成 `evidence/summary.json`；摘要同时写入 `campaign.json` 的 `link.sync`。
- 任何网络错误、401/403/404、非 JSON、响应过大、taskId/projectId 不匹配都会明确失败且返回非零；`sync` 会在两个请求都成功后才写文件，失败不会覆盖上一次成功保存的证据或活动状态。
- 只发送 `GET`；不会调用任务创建、approval、控制命令、hold、goals 等端点。

`status` 的 JSON 主要字段：

```text
campaign, stages, artifacts, gate, handoff, link, candidates, feedback, openChangeIds, intentReview, warnings, nextSteps
```

`link.accepted` 保留 Sinan 响应摘要的原始结论；只有 `link.currentPlan=true` 且该结论为已接受时，`link.acceptedForCurrentPlan` 才为 true。旧计划任务即使曾经被接受，也不计入当前计划验收。

`intentReview` 是 AI 影子分诊的当前视图（最新摘要、记录、`current`、`staleReasons` 以及已回答/未回答问题），不是验收依据；`gate.intentReview` 则是人工审批时记录的快照。两者都不改变上述“已接受”口径。

不带 campaign 的 `sd status`（或 `--json`）列出所有活动的门禁、handoff、任务/接受状态与待审候选数；没有活动时会给出提示。

### 4.4 学习：先候选，后人工晋升

学习不阻塞交付；可以在任务结束后（或任何需要人工回顾时）创建候选：

```bash
sd remember demo \
  --kind lesson \
  --title "FINAL 未 DECIDED/ACCEPT 时不要宣布已接受" \
  --body-file notes.md \
  --tags acceptance sinan

sd candidates
sd promote <candidate-id> --by "李四" --note "已人工核对"
# 或
sd reject <candidate-id> --by "李四" --reason "不具普遍性"
```

`remember` 会生成 `memory/candidates/<candidate-id>.json`，引用：

- 活动与已批准计划（工件 role/path/sha256、批准人/时间；若审批已失效会标记 `stale`）；
- 当前已链接且属于当前计划的任务摘要（taskId、phase、是否已接受、最新 FINAL 审批与原因）；
- 当前保存的原始证据引用与摘要（`evidence/task.json`、`evidence-bundles.json`、`summary.json` 的 sha256 与证据包统计）。

若尚未链接任务，或已保存证据缺失/与同步记录不一致，候选会明确标注 `origin: manual_review`（手工回顾来源），不会伪装成已验证事实。`--body` 可代替 `--body-file` 写短文本。

若链接任务属于旧计划、当前计划门禁已失效，或升级前链接没有 `planArtifacts`，候选同样标记为 `origin: manual_review`：不引用该任务或旧证据，`originNote` 说明旧计划原因。旧证据可以继续留在 `evidence/archive/` 供审计，但不会自动变成当前计划的验收证据。

`promote` 只在显式人审后执行：把正文追加到 `memory/decisions.md`（decision）或 `memory/lessons.md`（lesson），附带候选/活动/批准工件/任务/原始证据引用、批准人、时间与备注。重复执行有候选标记去重保护，不会重复追加。`reject` 只标记候选为拒绝，不进入共享记忆。候选在被晋升前不会出现在任何提示词中。

共享记忆文件也可由人手工维护：提示词只会读取已批准记忆文件中以 `## ` 开头的条目；自动晋升的条目同样使用 `## ` 标题并带机器可追溯来源。

### 4.5 需求补充、澄清与变更（V8-lite）

审批之后的补充信息先按影响分类记录，再决定是否重审计划：

```bash
# 只影响做法，不改变什么算成功：不改门禁
sd feedback demo --kind guidance --by "张三" --text "实现时复用现有导出组件"

# 澄清原意：记录但不改门禁
sd feedback demo --kind clarification --by "张三" \
  --question "金额按哪个时区统计？" --text "按 UTC 自然日统计"

# 改变验收标准、范围或权限/数据边界：旧计划门禁失效
sd feedback demo --kind acceptance --by "张三" --text "AC-1 增加离线可用要求"
sd feedback demo --kind scope --by "张三" --text "新增 CSV 导出"
sd feedback demo --kind authority --by "张三" --text "允许把导出文件写入本地磁盘"

# 人工把变更反映到 product/architecture 工件后重新审批
sd approve-plan demo --by "张三" --note "已确认 AC-1 与范围变更"
sd handoff demo --force

# 原任务属于旧计划；在 Sinan 为当前计划新建任务后
sd link-task demo <newTaskId> --project '<PROJECT_ID>' --actor actor:U7
sd sync demo
```

| kind | 语义 | 是否要求重新审批 |
| --- | --- | --- |
| `guidance` | 实现建议或偏好，不改变验收边界 | 否（状态 `recorded`） |
| `clarification` | 解释原需求，不改变验收边界 | 否（状态 `recorded`） |
| `acceptance` | 改变验收标准 | 是（状态 `open`） |
| `scope` | 改变范围或非目标 | 是（状态 `open`） |
| `authority` | 改变权限、数据边界或不可逆操作条件 | 是（状态 `open`） |

- 反馈只追加到 `campaign.json` 的 `feedback`；不会自动修改工件、断言包、Sinan approval 或任务，也不会把变更自动写成已批准。`--text-file` 可读入较长文本。文本上限 20,000 字符、问题 2,000 字符、最多 200 条；ID 由 UTC 时间与内容哈希生成。
- `acceptance` / `scope` / `authority` 记录后（即使尚未有门禁）都是 `open`，现有门禁随即 `stale`。`handoff`、`link-task` 被拒绝，旧链接也不能再 `sync` 拉取证据。
- 重新批准前必须先把变更反映到 product/architecture 工件；若哈希与上一版完全相同，`approve-plan` 会拒绝并要求先修订。首次审批前记录的高影响反馈由这次首次审批确认。
- 重新批准后：`gate.feedbackAtApproval` 记录截至该次审批的全部 feedback ID，`gate.acknowledgedChangeIds` 列出本次确认的待处理变更；对应条目状态改为 `acknowledged`（记录确认人与时间），旧审批保留在 `gate.previous`。
- `handoff` 生成的构建包包含“需求澄清与已确认变更（截至本门禁）”章节，列出 `gate.feedbackAtApproval` 中的记录；它是溯源信息，不替代验收标准。
- 下一次 `draft` 的提示词注入最近 20 条 feedback（6000 字符预算），并提醒 guidance 不改变验收、`open` 的变更不得视为已批准。
- 计划变更后旧链接为 `currentPlan=false`，`sync` 不发送请求；需要为当前计划新建 Sinan 任务并 `link-task`。旧证据只在 `evidence/archive/` 保留，`remember` 不会把它当作当前计划证据。**本工具不会自动取消、修改或重开 Sinan 任务；是否停止旧任务由人在 Sinan 中决定。**

### 4.6 AI 需求影子分诊与能力注册表（L0）

`intent-review` 是显式触发的 AI 需求分诊，不是新的审批步骤。它读取当前 brief、product/architecture（以及可选的 research）和 feedback 内容，要求本地 router 命令返回结构化 JSON，再由确定性策略校验和合并。也可以让人工审批动作自动运行/复用同样的分诊：

```bash
# 查看注册表、策略与硬触发词
sd capabilities

# product 与 architecture 起草后，由人显式运行影子分诊
sd intent-review demo \
  --router-cmd 'codex exec --sandbox read-only -C {project} -' \
  --router-label 'codex-cli/<版本或模型名>'

# 或在人工审批前自动运行/复用影子分诊（失败只警告，不阻断审批）
sd approve-plan demo --by "张三" \
  --router-cmd 'codex exec --sandbox read-only -C {project} -' \
  --router-label 'codex-cli/<版本或模型名>'

sd status demo
```

- `--router-cmd` 由 `shlex` 解析、**不经 shell**；提示词写入 stdin，命令的 stdout 必须是 JSON（最多容忍一个 `json` 代码围栏，额外说明会导致校验失败）。默认超时 300 秒，stdout/stderr 各上限 2,000,000 字节；可分别用 `--timeout`、`--max-output-bytes` 调整。`--router-label` 必填，用于标识模型/提示词身份；命令模板不会写入状态。
- 必须等 product 与 architecture 工件存在后才允许运行；research 若存在会一并提供给 router。
- `approve-plan` 可选同时传入 `--router-cmd` 与 `--router-label`（可带 `--timeout`、`--max-output-bytes`）：审批前自动运行或复用一次 `intent-review`；输入未变则复用，不重复调用模型。router 失败只产生警告并继续记录人工审批，不阻断门禁；结果中的 `autoIntentReview` 记录 `recorded` / `reused` / `failed`、runId/建议/风险或错误。**自动运行只发生在这类显式审批调用中**，不会在草稿、后台或 answer 后自行调用；仍属于 L0 影子建议。
- AI 输出包含：`decision`（`proceed` / `clarify` / `human_review`）、`risk`、`capabilities`、`hypotheses`、`assumptions`、`unknowns`、`questions` 和 `rationale`。`proceed` 只表示“不需要额外澄清，可进入正常人工审批”；`clarify` 表示建议先问少量高影响问题；`human_review` 表示需要人重点复核。**这些全部是影子建议，`readyForHumanApproval` 不等于批准。**
- AI 只能选择注册表中 `enabled=true` 的能力，且必须包含 `policy.requiredCapabilities`；命中硬触发时还必须包含 `policy.hardTriggerRequiredCapabilities`。未选择能力却输出对应数据、选择能力但数据不足、问题超过预算、能力 id 未注册等都会被拒绝。
- 当前内置能力如下（`capabilities` 命令可查看版本与启停状态）：

| 能力 id | 算法 | 本版本实际提供 |
| --- | --- | --- |
| `intent.multi-hypothesis` | A1-lite | 至少 2 个候选业务解释及其假设、未知；**没有**多模型投票或确定性语义变异 |
| `intent.assumption-extraction` | A2-lite | AI 提取隐含假设与未知；**没有**假设依赖图或影响度计算 |
| `intent.clarification-questions` | A7-lite | AI 在预算内提出高影响问题；**没有**信息熵或候选集合完备性保证 |

默认策略始终要求 `intent.assumption-extraction`（允许两个数组为空）；硬触发时要求同时选择 `intent.multi-hypothesis`，因此候选解释至少需要 2 项。AI 可以生成更多/更谨慎的问题，但不能跳过策略要求的能力或降低硬触发决定的最低建议。

**回答问题与重验**：分诊记录提出问题时，可用 `feedback` 回答并绑定具体问题：

```bash
sd feedback demo --kind clarification --by "张三" \
  --answer-question Q1 --text "本期不做离线导出。"
```

- `Q1` 必须存在于最新分诊记录；问题文本自动带入，不能同时传 `--question`。反馈条目会保存 `answersQuestion`（`runId`、`questionId`、问题哈希、AI 的 `affectsAcceptance` 标记和记录摘要等）。
- 同一最新记录可以连续回答多个问题：只要记录仅因新增反馈内容而过期，仍可回答剩余问题；若 brief、工件、注册表、提示词契约或 `routerLabel` 已变化，必须先重新运行分诊。
- 回答后旧分诊记录立即过期；下一次 `intent-review` 或带 router 参数的 `approve-plan` 会重新分诊。`feedback` 的 kind 仍由人决定并决定门禁是否失效：若 AI 标记问题影响验收，而人选择 `guidance` / `clarification`，只产生警告，不自动升级门禁动作。
- `status.intentReview` 会给出 `answeredQuestionIds`、`unansweredQuestionIds`、`unansweredBlockingQuestionIds` 与 `answerLinks`；自动重验的分诊记录会把回答 feedback 作为输入内容。

**确定性硬触发**：注册表 `hardTriggers` 中的词表会扫描标题、描述、brief、全部分析/设计工件和 feedback 内容；命中 `authority`、`destructive`、`production`、`privacy` 等类别时，策略把最低建议提升为 `human_review`、最低风险提升为 `high`。AI 给出更乐观的结论也不能降低。它是关键词式的兜底，可能误报（例如“不做支付”也会命中）也可能漏报，不能代替完整的权限/风险分析。

**影子结果、审批与 Sinan 的关系**：

- `intent-review` 只写 `campaign.json` 的 `validation` 摘要和 `validation/` 下的记录、提示词与日志；不修改工件、feedback、P 门禁、build-packet、Sinan 任务或验收结论。
- `approve-plan` 只把“与当前计划输入一致”的分诊记录快照到 `gate.intentReview`，说明人工审批时看到的是哪一次建议；若 AI 建议 `clarify` / `human_review` 或命中硬触发，或记录已过期，只在结果 `warnings` 中提示，**不阻断审批**。若记录已过期/不可用，则不做快照。
- `status` 的 `intentReview` 给出最新摘要、完整记录、当前是否一致及过期原因；审批门禁中的 `gate.intentReview` 是审批当时的快照，两者可能随时间不同。
- **Sinan 的 FINAL 审批与验收仍完全由人与 Sinan 决定**；本层不自动接受任务，也不构成状态机中的第二个审批源。

**过程与结果一致性**：

- 每次分诊记录都绑定一个输入摘要，覆盖：标题、描述、brief 内容、全部工件哈希、feedback 内容、注册表规范化摘要、router 提示词契约摘要、协议版本与 `routerLabel`。流程状态（例如 feedback 是 `open` 还是 `acknowledged`）不进入内容摘要，因此 `approve-plan` 确认变更不会单独使记录过期；但需求内容、工件、feedback 内容、注册表、提示词契约或 router 身份变化一定会使旧记录过期。
- 默认复用同一输入摘要的现有记录，不重复调用模型；`--refresh` 才显式重跑。重跑会产生新的 run（保留旧 run 文件），并记录 `supersedes`；同一计划未变化时不会在后台静默改变建议。
- 记录文件保存原始 stdout、stderr、提示词与 agent 元数据；`campaign.json.validation` 保存记录文件的 sha256，读取时校验。缺失、损坏或被手工改动会显示警告，不能被当作当前记录。
- router 输出先按字段、类型和策略校验，再成为状态；校验失败或命令失败都不会更新活动状态（只保留提示词和日志）。模型仍可能误读、被提示词注入或被共享来源误导，因此 A3/A4/A5 的独立证据与业务 Oracle 问题并没有因此解决。

**注册表的当前边界**：注册表由 `init` 写入，之后可由人编辑，重复 `init` 不会覆盖；升级已有工作区后重新运行 `init` 会补充缺失的注册表但不改动既有文件。它目前只能启用/停用内置实现并配置策略、问题预算、必需能力和硬触发词；`mode` 必须是 `shadow`，`allowAutoAccept` 必须是 `false`，`requireHumanApproval` 必须是 `true`，否则校验失败。当前没有外部验证器插件、证据源/Oracle 注册、模型提供方注册或按风险自动升级自治级别的能力；L1 强制执行、L2 减负与 L3 低风险自治验收均未开放。

**仍未实现的核心算法**：A3 证据图谱/有效独立证据数、A4 区分性反例、A5 反事实业务 Oracle、A6 数值风险评分、A7 信息熵提问、A1 多模型/确定性变异、完整 A8 冻结条件和状态机。本阶段只建立可审计的 L0 影子入口与一致性边界；在是否有足够影子样本、误判/漏判率和人工否决率之前，不应把它升级成自动接受或强制执行。

## 5. 状态、验收与证据口径

“是否已接受”是 `sync` 从 Sinan 响应计算出的**摘要结论**，不是本工具代替 Sinan 做的审批决定：

```text
已接受 ⇔ 任务 phase == "DONE"
       且 最新一条 FINAL 审批 state == "DECIDED" 且 choice == "ACCEPT"
```

- 最新 FINAL 取 `GET /v1/tasks/{taskId}` 响应 `approvals[]` 中的第一条 FINAL 记录；Sinan 契约说明该列表按新到旧排序。仅 `phase=DONE`、缺少 FINAL、FINAL 尚为 `PENDING`、FINAL 选择非 ACCEPT（如 RETURN）都不算已接受。
- `link-task` 的响应摘要会展示任务当前状态，但只有 `sync` 之后 acceptance 阶段才进入 `accepted` / `not_accepted` / `pending_human` 等状态。
- 证据断言只作摘要统计（PASS/FAIL/UNKNOWN/OTHER、`acceptanceEligibleCount` 等），**不覆盖**人审审批结论。
- 响应中的 `truncated` / `contentTruncated` 会原样记录并在状态/提示中警告。Q10 默认只返回当前页（最多 20 个包）；本 MVP 不自动翻页，也不自动拉取 Q13 证据原文。
- 证据文件完整性（与同步记录 sha256 对比）会在 `status` 警告；原始文件缺失或被人工改动不会让 `accepted` 悄悄变成 True 或 False，但你必须先处理该警告。

本地门禁阶段（product/architecture 是否 `approved`）与 Sinan 审批是两件事：本工具的门禁只关于本地计划工件；Sinan 的 FINAL 审批才是任务接受依据。

只有 `link.currentPlan=true` 且摘要结论为已接受时，`link.acceptedForCurrentPlan` 才为 true。计划变更或门禁失效后，旧链接的 `accepted` 可能仍来自旧任务摘要，但不再算当前计划验收（见 4.5）。

## 6. 技能与学习循环的下一步

- 内置技能位于 `sinan_delivery/skills/*.md`，带 `version:` 行；`init` 会把 research/product/architecture/developer/tester/facilitator 复制到 `.sinan-delivery/skills/`。
- 起草使用项目技能覆盖（存在且非空即用）；删除项目文件后回退到包内置技能。提示词头部记录技能来源、版本与 sha256，便于审计。
- `developer` / `tester` / `facilitator` 技能文件已提供，但本 MVP 不把 D/C 作为可执行角色；执行与验证交给 Sinan。
- **本 MVP 不自动修改任何技能**。当前学习循环只沉淀决策/教训候选并经人晋升为记忆。
- 后续可评估的方向：为技能变更增加版本候选、离线评测与人工晋升（例如基于已接受/未接受样本的技能对比）。该能力未在当前实现中；引入前需要单独的边界与安全评审。

## 7. 与 Sinan 的 API / 开发身份约束

- 只读端点：`GET /v1/tasks/{taskId}`、`GET /v1/tasks/{taskId}/evidence-bundles`。代码中没有创建任务、提交审批或发送控制命令的路径。
- 认证只支持可选的 `X-Actor` 开发身份头（`--actor` / `SINAN_ACTOR` / config）。**`X-Actor` 只是 Sinan dev 模式的本地开发身份桩，不是安全边界。**
- 不支持受信任/ OIDC 模式的浏览器 Cookie 或 `Authorization`；若目标 Sinan 需要它们，请勿使用本工具，或先在其本机 dev 环境运行。
- 不发送 Cookie、`Authorization`、节点令牌或任何其他凭据。`apiUrl` 拒绝用户名/密码、查询参数和片段；状态中只保存可选 `X-Actor` 与规范化后的 API base。
- 不跟随 HTTP 重定向（避免把身份头带到其他主机）；仅接受 HTTP/HTTPS；响应大小、超时均有限制。
- `projectId` 是必填设置（参数/环境/配置）。响应提供 `projectId` 时必须匹配；响应未提供时不强行判定。`taskId` 必须与请求一致。
- 本包不导入 Sinan 的 Python 模块，不访问其数据库或内部 API；它只依赖上述 REST 投影。接口假设来自仓库 `contracts/api/v1/openapi.yaml` 的当前契约，并已用本地 Sinan QA fixture 的真实 Q1/Q10 只读响应核对了解析与接受判定。fixture 的受信任请求头由测试 transport 补充；本 CLI 本身仍只支持 `X-Actor` 开发身份，不验证受信任/OIDC 会话。

## 8. 测试与验证

测试全部使用标准库 `unittest`，不访问公网；Sinan 集成测试使用本地 `127.0.0.1` mock HTTP server，并断言所有已记录请求都是 `GET`、只发往两个允许的端点。

```bash
python3 -m unittest discover -s sinan_delivery/tests -t . -v
```

（也可用仓库已有的 Python 3.10+ 虚拟环境解释器；不需要安装依赖。最后一次本地验证：113 个测试全部通过。另用本地 Sinan QA fixture 的 `task-1` 做了真实 Q1/Q10 只读联调：只发出三个 GET，识别 `phase=DONE` 且最新 `FINAL=DECIDED/ACCEPT`，同步到 1 个 bundle / 1 条 PASS 断言。AI 分诊测试使用本地假 router 脚本，不调用真实模型或公网。）

覆盖重点：

- `init` 可重复、配置校验、损坏配置不被覆盖、路径遍历/符号链接越界、candidate/任务 id 校验、原子写入失败不破坏原文件；
- `new`、阶段记录、确定性时间/id；
- product 前置、architecture 依赖 product、research 可选；`--input`；skill 覆盖与回退；brief 人工编辑保留并进入提示词；
- agent 成功（`{project}`、stdin、stdout 工件、stderr 日志、无命令日志）、失败不写半成品且保留旧工件/阶段、超时、输出上限、非 shell 执行、先决条件/门禁先于 agent 检查；
- `approve-plan` 哈希门禁、research 纳入、重复审批幂等、手工改动后失效与重新审批；
- `feedback` 分类与门禁影响：guidance/clarification 不改门禁、高影响变更使门禁失效、同哈希重审被拒、修订后重审与 `feedbackAtApproval`/`acknowledgedChangeIds`、首次批准确认、提示词与 packet 注入、参数与 `--text-file` 校验；
- 计划快照与旧任务隔离：计划变化后 `currentPlan=false`、`sync` 不发网络请求、重新链接归档旧证据、`remember` 不把旧计划任务/证据当作当前证据；
- 能力注册表：`init` 创建且不覆盖人工编辑、`capabilities` 展示、未实现能力/非 shadow 模式/自动验收配置被拒绝；
- 需求影子分诊：AI 输出字段与能力策略校验、必需能力与硬触发提升、问题预算、复用同一输入、`--refresh` 生成新 run 并保留旧记录、反馈/工件/注册表变化使记录过期、过期记录不进入审批快照、审批仍可继续、router 失败/坏 JSON 不更新状态、缺少 product/architecture 时不调用 router；
- 自动触发与问答闭环：`approve-plan` 带 router 参数自动运行/复用、失败只警告并仍记录人工审批、router 参数必须配对、问题 ID 绑定与问题文本自动带入、多问题连续回答、重复/不存在问题被拒绝、plan 变化后拒绝回答旧问题、回答后旧记录过期并在下次审批自动重验、`affectsAcceptance` 与低影响 kind 不一致时给出警告；
- `handoff` 必需章节、来源哈希、人工编辑保留、`--force`、未登记 packet、fallback 警告；
- 只读 `link-task`/`sync`：已接受、未接受（PENDING、DONE+RETURN、DONE 无 FINAL）、404/401/403/网络/坏 JSON/projectId 与 taskId 不匹配、仅 GET、X-Actor 与无 Authorization/Cookie、环境变量回退、actor 可省略、重链归档；
- 记忆候选不自动进入共享记忆、不注入提示词；按关键词/新近度选取与上限；`promote`/`reject`、证据引用保留、损坏候选、人工记忆保留、候选晋升后注入；
- CLI 顶层与每个子命令 `--help`、`--root` 位置、子进程离线端到端 smoke。

## 9. 明确未做与已知限制

- 未发布，未在生产环境验证；已做本地真实 Sinan QA fixture 的 Q1/Q10 只读联调，但未执行真实人工创建任务→执行→FINAL 审批的全链路。
- 不提供 Web UI、多用户、并发写入锁、加密静态存储、备份或迁移工具；默认本地单用户串行使用。
- 不支持受信任身份模式；不读取/写入 Sinan approval；不创建任务；不修改断言包；不启用 maker-checker。
- 不自动更新 skills；不做带评测的技能晋升；不做候选自动晋升。
- **仍是 V8-lite，不是完整 V8**：A1-lite 只做单模型候选解释，没有多模型并行/多数投票或确定性语义变异；A2-lite 只做 AI 提取假设/未知，没有假设依赖图或影响度计算；A7-lite 只做提示词内的提问建议，没有信息熵或候选集合完备性保证；A3 证据溯源图谱与有效独立证据数、A4/A5 自动区分性反例和反事实业务 Oracle、A6 数值风险评分、A8 完整冻结条件与状态机仍未实现。
- **AI 分诊仍是 L0 影子**：默认不会调用模型；只有显式 `intent-review` 或带 router 参数的 `approve-plan` 才会运行，后者只在审批前自动运行/复用一次，不在后台常驻。router 失败只警告、不阻断人工审批；建议不阻断或放行 `approve-plan`，也不自动验收。注册表只支持内置能力与 `shadow` 模式，外部验证器、证据源、Oracle 和模型提供方注册，以及 L1 强制执行/L2 减负/L3 低风险自治验收均未实现。
- **问答重验的边界**：回答只绑定最新分诊记录，不自动修改工件；若 AI 标记问题影响验收而人选择 `guidance`/`clarification`，只产生警告，不自动升级门禁动作。自动重验只在下一次 `intent-review` 或带 router 参数的 `approve-plan` 发生，不是后台自动重跑；工件的实质修订仍由人完成并重新审批。
- **AI 输出不是独立证据**：同一模型、共享来源或被提示词注入材料都可能共同误读；没有独立业务预期时保留未知，AI 不能证明需求理解或验收契约正确。默认硬触发只是关键词兜底，可能误报或漏报；`feedback` 的 kind 也由人声明，不由模型自动判断。
- AI 分诊会把 brief、工件与 feedback 内容发送给你配置的本地命令；是否联网、是否合规导出数据取决于该命令本身。请使用只读沙箱与最小权限，不要把凭据放进 `--router-cmd` 或 `--router-label`（本工具不保存命令，但不会审计该命令的外部网络访问）。运行记录只增不减，当前没有自动清理。
- `feedback` 只追加，不提供编辑或删除；达到 200 条后拒绝新记录，需要人工整理状态文件或新建活动。它记录的是人的声明，不是已验证的业务事实。
- **变更证据需要人重跑**：计划修改后旧任务被标记为不再适用于当前计划，但本工具不会取消或修改 Sinan 任务；是否终止旧任务、如何为新计划重跑验收由人决定。旧证据仅归档保留，不会进入 `remember` 的当前计划证据。
- **版本记录有限**：`gate.previous` 只保留上一版审批，不做完整工件历史、diff 或迁移；升级前创建、未记录 `planArtifacts` 的任务链接会被视为未绑定当前计划，需要重新 `link-task`（可能需要在 Sinan 新建任务）。
- 不自动拉取 Q13 证据原文，不做证据分页；`truncated` / `contentTruncated` 只如实用标志记录。
- 每次 `sync` 会更新 `evidence/task.json`、`evidence-bundles.json`、`summary.json`；历史证据不会自动保留（重新 `link-task` 会归档旧文件）。需要长期保留时请自行复制/提交到你的证据归档。
- 最终审批取 `approvals[]` 第一条 FINAL 的假设依赖当前 Sinan Q1 排序契约；若上游排序改变，需要同步调整并补充契约测试。
- 网络请求依赖本机 Python 环境（含代理配置）；HTTP 重定向被拒绝；未对 Windows 的进程终止降级路径做系统级验证（POSIX 使用进程组）。
- 生成的文件不包含 Sinan 的执行或验证结论之外的“真实性证明”：证据由 Sinan 产生，本工具只读保存并摘要。

## 10. 文件与命令速查

包内文件（相对仓库根）：

```text
sinan_delivery/
├── __init__.py, __main__.py
├── cli.py            # argparse CLI 与输出
├── store.py          # 路径安全、时间/ID、校验、原子写、config/工作区初始化
├── delivery.py       # campaign、draft、approve-plan、handoff、status、记忆审核入口
├── validation.py     # 能力注册表、AI 需求影子分诊、输入摘要与审批快照
├── prompting.py      # 角色技能/上下文/提示词构建
├── memory.py         # 共享记忆解析与选取、候选存储/晋升/拒绝
├── agent.py          # 显式本地 agent 进程（shlex、无 shell、超时/输出上限）
├── sinan.py          # 只读 GET 客户端、响应摘要、link-task/sync
├── skills/*.md       # 6 个内置角色技能（版本化 Markdown）
└── tests/            # unittest 测试与本地 mock server
docs/delivery-mvp.md  # 本文档
```

子命令：

| 命令 | 作用 |
| --- | --- |
| `init` | 初始化 config、memory、candidates、skills、campaigns 与验证能力注册表 |
| `new "<title>" --description ...` | 新建活动、brief 与阶段记录；可加 `--id` |
| `draft <campaign> <role>` | 生成提示词；可选 `--input FILE` 或 `--agent-cmd TEMPLATE` |
| `feedback <campaign> --kind ... --by NAME` | 记录补充信息并分类；高影响变更使旧计划门禁失效；可加 `--answer-question QID` 绑定并回答 AI 分诊问题 |
| `intent-review <campaign> --router-cmd ... --router-label ...` | AI 需求影子分诊：记录候选解释、假设、未知与问题；默认复用，`--refresh` 重跑；不改门禁 |
| `capabilities` | 查看能力注册表、策略、启用状态与硬触发词 |
| `approve-plan <campaign> --by NAME` | P 阶段唯一人工门禁，记录工件 sha256 与批准人；可选 `--router-cmd/--router-label` 在审批前自动运行/复用影子分诊（失败只警告） |
| `handoff <campaign>` | 生成 build-packet 与人工确认清单 |
| `status [<campaign>]` | 活动列表或单个活动详情；`--json` 可用 |
| `link-task <campaign> <taskId>` | 只读链接已由人创建的 Sinan 任务 |
| `sync <campaign>` | 只读刷新任务/证据并计算接受状态 |
| `remember <campaign> ...` | 生成记忆候选（不写入共享记忆） |
| `candidates` | 列出候选及状态 |
| `promote <candidate> --by NAME` | 人工审核后追加到共享记忆 |
| `reject <candidate> --by NAME --reason ...` | 拒绝候选，不进入共享记忆 |

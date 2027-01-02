# Sinan 个人工作台改进计划

目标是让一个人从说清想做什么，到看懂结果、决定是否保留，全程使用同一身份。Sinan 保存项目、任务、边界、检查结果和交付物。不同命令行工具负责执行各自擅长的工作。换工具时，用户仍能知道做过什么、哪些已验证、下一步能做什么。

## 两轮审核后的取舍

- **先修会造成错误决定的问题。** 在基线 `3262e2b`，选择双人模板再回简易创建，实际提交会回到单人。订单导出预览可能把未付款解释成已付款。换文档路径后，原本的内容检查可能只剩目录限制。不同机器的检查和材料来源也可能串在一起。
- **用结果描述操作。** 初次使用只需知道选哪个项目、希望做什么、怎么判断完成。默认给推荐方案，写清允许改的地方、检查内容和需要本人决定的风险。细节页保留原始编号、节点、协议和证据供排查。团队要求其他人签字时明确说明，不提示自己换角色。
- **把自动化用在能核实的地方。** 选择可用工具、匹配检查、记住草稿、准备交付摘要。缺信息时指出具体缺口。不得把猜测当用户要求、把执行成功当检查通过、把通过当成已合入。
- **先把一个新工具接通，再扩展。** 分开记录可执行、能否写文件、能否生成计划、能否中止和恢复等能力。仅发现可执行文件不足以授予权限。参考 Orca 的工具选择体验，保留独立本地运行能力，不绑定桌面应用。

## 当前进展

前六阶段已在本地验证。[第六阶段](#第六阶段)记录已接入项目重查、跨模块影响和联合验收。初次使用请看[个人指南](personal-guide.md)。想体验代码接入，可以直接选择[示例项目](../examples/code-project/README.md)。[第二阶段](#第二阶段)记录导出回执、工具选择和工作版本，[第三阶段](#第三阶段)记录从选择代码目录到核对改动的实测结果。各阶段的数字分别统计，不累加。

## 第一阶段工作清单

本轮以 Web、Host 和协调服务为交付范围。操作说明见[个人使用指南](personal-guide.md)。下表的状态只表示当前工作区的验证结果。

| 顺序与状态 | 代码范围 | 面向使用者的说明 | 面向维护者的说明 | 验收与依赖 |
| --- | --- | --- | --- | --- |
| 1 审批保护 · 本地已验 | Web 创建、模板、确认动作 | 个人默认与团队签字提示 | 创建请求与授权回归 | 直接打开、切换模式、恢复草稿均保留审批人数和身份限制，模板不可用时阻止降级。无前置 |
| 2 可信检查 · 本地已验 | 验收规划、节点检查目录、文档交付 | 如何理解默认假设、如何改输出路径 | 检查类型与路径映射、反例 | 已付与未付不混淆，额外要求无法验证时说明缺口，改路径或取消关键检查不能缩水。无前置 |
| 3 项目与执行位置 · 本地已验 | Web 材料、项目切换、节点选择、协调服务 | 当前项目和可读文件范围 | 心跳、授权和目录绑定 | 两项目同名文件、离线机器、选中机器变化、过期响应均不串用。无前置 |
| 4 个人创建 · 本地已验 | Web 中英文创建页、草稿、移动端 | 从一句话到确认范围 | 草稿保留、异步失效规则 | 依赖 1–3。无需输入检查编号，手机可用，编辑不被晚到的计划覆盖 |
| 5 结果与下一步 · 本地已验 | 任务详情、审核和导出状态 | 查看改动、继续修改、保留结果 | 交付状态与证据来源 | 依赖 1。区分检查、确认、导出与合入，能找到导出步骤和核对方法 |
| 6 工具能力与第三方接入 · 模拟已验 | 节点适配器、Host、运行器、Web 选择 | 哪些工具能用于当前工作 | 注册、能力限制、离线契约测试 | 依赖 3。用 DeepSeek Harness 验证只读上下文分析，不能当代码编辑器。未知能力保守处理 |
| 7 接入已有项目 · 本地已验 | 本地项目检查建议、配置预检 | 新项目从何开始 | 建议来源、授权和验证边界 | 依赖 2、3。无预设的项目可先看建议，缺检查不宣称可交付，不自动执行仓库脚本 |
| 8 跨工具延续 · 草稿已验 | 任务交接摘要、后续任务入口 | 换工具后如何继续 | 上下文、来源与不继承项 | 依赖 5、6。新任务可带入可复核的摘要并选择其他在线工具，重新验证范围与权限，不复用其他工具私有会话或审批 |

## 第一阶段交付记录

在本工作区逐批修改代码与文档，记录本地回归、失败和未验边界。另一工作区的单人交付草稿独立保留。默认不推送、合入、发布或调用付费模型。

- **基线** 已用隔离的浏览器和本地服务复现审批丢失、文档路径改变后检查不完整。新接入的工具先使用可控替身验证命令行协议，真实模型可用性单独记录。

### 第一阶段实现与证据

| 工作 | 已交付的行为 | 复查入口 |
| --- | --- | --- |
| 1 | 简易模式继续使用已选模板和审批人数。个人自动确认默认关闭，只能主动授权一次中间确认。最后决定始终留给人 | [创建控制器](../clients/web/console/wizard/simple.js)、[确认动作](../clients/web/console/actions/auto.js)、[浏览器回归](../quality/ui/run_personal_checks.mjs) |
| 2 | 导出验收核对筛选、范围、页数和额外要求。预览披露默认筛选。文档路径缺少应有的检查时阻止开始 | [需求推断](../services/coordinator/acceptance_planning/exports.py)、[预览说明](acceptance.md)、[文档检查](analysis-doc.md) |
| 3 | 按项目登记目录读取资料。只展示选中机器的检查。提交时重查目标。任务创建不再改写执行工具或伪造在线状态 | [材料读取](materials.md)、[节点目录](../services/coordinator/queries/nodes.py)、[任务校验](../services/coordinator/operations/creation.py)、[API](../contracts/api/v1/openapi.yaml) |
| 4 | 表单用自然语言展示检查，保留区分大小写的内部引用。原需求与交付偏好按项目和账号保存，过期响应不会覆盖新编辑 | [创建页](../clients/web/console/wizard/simple/view.js)、[草稿](../clients/web/console/core/goal/draft.js)、[Web 说明](../clients/web/README.md) |
| 5 | 概览展示确认状态、可改范围和导出步骤。实际导出结果仍要按执行机器的清单核对 | [结果页](../clients/web/console/panels/delivery.js)、[交付说明](outputs.md) |
| 6 | Host 和运行器共用显式注册清单。已验证两个内置工具和一个只读扩展的注册路径。生成方案与执行任务的能力分开处理 | [适配说明](adapters.md)、[只读扩展](../node/adapters/dsh/capability.json)、[命令行测试](../node/tests/test_dsh_adapter.py) |
| 7 | 缺配置时，根据项目根目录的常见文件名提出测试或文档检查建议。跳过软链接，仅有建议不能启动执行 | [接入说明](projects.md)、[预览](../node/host/discovery.py)、[Host 测试](../node/tests/test_host.py) |
| 8 | 个人任务的摘要可作为新需求，换工具后重新核对。已有草稿优先。团队和独立验收保留摘要与原流程 | [使用步骤](personal-guide.md)、[交接范围](outputs.md)、[新建任务测试](../quality/ui/run_personal_checks.mjs) |

### 验证方法与边界

- 本地隔离环境中，协调服务 519 项、契约 70 项、节点相关 164 项、Web 服务 180 项 Python 测试全部通过，共 933 项。契约快照校验通过。缺少配置、无效配置和故障回滚测试产生了预期的警告或异常日志。导出语义规则仅用于自动推断。陌生表述可能需要补充说明，显式输入的验收条件仍需人工核对。
- 节点测试覆盖 `test_adapter_conformance`、`test_adapter_registry`、`test_host`、`test_runner`、`test_execution_guard`、`test_project_profile`、`test_execution_integrity`、`test_dsh_adapter`、`test_acceptance_catalog`、`test_delivery_profiles`、`test_material_citations`、`test_workspace_sessions`。
- [浏览器测试](../quality/ui/README.md)使用临时服务、合成数据和模拟方案。模板测试在创建后通过接口回读策略。命令行扩展通过本地替身、真实工作进程和协调服务验证，未调用真实模型。工具可用性、模型输出质量与操作系统级隔离仍需单独验证。
- 个人流程 14 项、控制台 38 项、审批 13 项、验收报告 12 项浏览器检查通过。控制台覆盖 61 个布局视图，48 次无障碍扫描未发现严重或关键问题。首次审批检查期间页面文案仍在修改，源码一致性校验失败。停止编辑后完整重跑 13 项通过。
- 创建页、控制台、工作台和项目的脚本测试通过。Node 单独运行时提示未配置浏览器本地存储，草稿恢复和资料隔离已用浏览器另测。重复提交、响应丢失、离线缓存升级、独立验收必选和可选场景均已回归。
- 回归期间发现并修正草稿白名单不完整、选择项取消后消失、工作区错误被检查错误遮挡、旧执行器领取任务后在线状态缺失。检查说明和按钮文案变化同步更新了中英文测试。

### 与另一条开发分支的关系

本轮基于 `3262e2b`。只读对比时，`feat/solo-live-delivery-mvp` 工作区有 16 个同路径改动，其中 10 个文件的三方比较提示可能发生文本冲突，集中在创建页、审批自动化、翻译、测试和说明文档。未改动该工作区。将来整合时先核对最终确认与交付状态的含义，再复跑个人、团队和独立验收场景。

## 第二阶段

把上轮的四项建议落实到可操作的流程。样例从一个只有 `package.json` 的目录开始。用户验证文档规则，亲自确认启用，选择 OpenCode，检查方案并开始。网页创建任务和两次决定使用同一账号。执行机器将分析文档写入隔离副本，核对四类规则，收到最终确认后导出。浏览器展示的回执与本地文件核对一致。当时的验收口径是原目录保持不变；当前版本已为 Host 生成的草稿增加最终验收后写回项目的路径，见[已验收产物](outputs.md#applying-to-the-project)。

### 交付清单

| 工作与状态 | 代码 | 用户文档 | 开发文档 | 依赖和验收 |
| --- | --- | --- | --- | --- |
| 交付回执 · 本地已验 | [导出](../node/output_export.py)、[补报](../node/runner/outputs.py)、[接收](../services/coordinator/operations/output_receipts.py)、[结果页](../clients/web/console/panels/delivery.js) | [如何核对结果](personal-guide.md#查看结果) | [输出协议与恢复](outputs.md)、[HTTP 契约](../contracts/api/v1/openapi.yaml) | 依赖第一阶段第 1、5 项和迁移 027。只有已确认的当前执行可以上报。区分导出、仅删除、无改动、跳过、失败和未知。断线先回读，已保存的结果不会重复写入。回执不能改变审批、任务版本或合入状态 |
| 其他命令行工具 · 本地协议已验 | [OpenCode](../node/adapters/opencode/harness.py)、[启动权限](../node/adapters/opencode/sandbox.py)、[DeepSeek Harness 试跑](../node/tests/dsh_loopback.py) | [如何选用工具](personal-guide.md#选用其他工具) | [工具接入与限制](adapters.md) | 依赖第一阶段第 3、6 项和受信任的本机安装。真实 OpenCode 读写获准文件、拒绝越界和不完整响应，超时结果保留为未知。真实 dsh 只接收给定文字。两者均使用本机模拟模型，未验真实模型效果 |
| 新项目起步 · 全流程本地已验 | [配置草稿](../node/host/profile_draft.py)、[启用](../node/host/onboarding.py)、[文档方案](../clients/web/console/wizard/simple.js) | [添加项目](personal-guide.md#添加其他项目) | [项目接入协议](projects.md)、[完整浏览器测试](../quality/ui/README.md#optional-local-opencode-test) | 依赖第一阶段第 2、3、7 项及可写工具。用正反例核对存在性、修改范围、资料引用和章节。十分钟内单次确认，变化后重新验证。空目录、已有配置或文件、只读工具不直接启用。混合语言项目不安装依赖，不执行仓库脚本。仅支持指定文档 |
| 工作版本延续 · 同项目同机器已验 | [选择](../clients/web/console/wizard/simple/sessions.js)、[创建与领取](../services/coordinator/operations/sessions.py)、[Git 核对](../node/workspace/git_worktree.py) | [换工具](personal-guide.md#继续工作或换工具) | [版本协议](development-sessions.md) | 依赖第一阶段第 8 项、迁移 026 和支持此功能的执行端。默认显示名称和更新时间，编号与提交放到详情。可打开上次任务核对。核对前次任务、基线和分支最新提交。版本变化要求重新选择，领取后变化会拒绝执行并回报阻塞。不会自动跨机器复制代码、迁移工具对话或复用审批 |
| 手机端同步 · 核心逻辑和联调已验 | [Android 工具选择](../native/android/core/src/main/kotlin/com/agentconsistency/nodeclient/core/logic/ProjectTaskTools.kt)、[iOS 结果](../native/ios/NodeClientCore/Sources/NodeClientCore/Logic/TaskOutputReceipt.swift) | [手机端范围](../native/README.md) | [Android](../native/android/README.md)、[iOS](../native/ios/README.md) | 依赖项目工具清单和回执。选择当前项目在线工具，只读任务不得带写权限。无回执或关联不符时显示未确认。验证具体工作版本仍用网页。未验真机界面 |

### 验证与复查

- 核心 Python 回归共 1,113 项通过。协调服务 525 项，执行端相关 335 项，Web 182 项，契约 71 项。契约样例快照一致。另有 14 项文档工具测试通过。故障注入、缺失或损坏的配置、证据未被接受的测试保留了预期错误和警告日志。
- [浏览器回归](../quality/ui/README.md)通过个人流程 22 项、中英文版本选择 2 项、控制台 38 项、审批 13 项、重复创建与离线恢复 3 项、独立验收预览 3 项、报告 12 项。另有 [OpenCode 网页全流程](../quality/ui/run_opencode_starter.py)通过，使用真实本地服务、Chrome、执行进程与临时样例。创建、项目、控制台和工作台脚本也已通过。独立 Node 进程提示缺少浏览器存储，草稿恢复用浏览器另测。
- [执行端](../node/tests/test_runner.py)覆盖中途掉线、响应丢失、重启、重试耗尽、目录权限、错误节点、确认前上报和回执冲突。[文件测试](../node/tests/test_output_export.py)覆盖旧目录、清单篡改、文件替换、只有删除和验收绑定。[独立验收测试](../services/coordinator/tests/test_acceptance_depth.py)核对两人分别签字，回执的基线或候选记录不符均被拒绝。
- 工具登记 4 项有效。macOS arm64 上运行 OpenCode 2.7.0 和 dsh 0.4.0-rc.2。OpenCode 使用受限的本机启动策略，仍可连接其他本机 TCP 端口，只适用于可信机器。两个扩展均未提供原生中断、运行中指导或对话恢复。没有连接真实模型或验证其他操作系统。
- Swift 核心测试在本地服务下 295 项通过，另跑 iOS 本地联调通过，macOS 无签名构建成功。Android 常规测试 285 项通过，默认跳过的联调项已单独启用并通过，调试包构建成功。构建有 App Intents 元数据和原生库符号处理提示。当前 Xcode 缺少 iOS 18.2 平台，模拟器构建未通过。未测 iOS 或 Android 真机。
- 回归中修正了新文档上级目录缺失、领取后版本变化未释放、任务版本不变时回执未刷新等问题。更新了过期的复制提示、节点在线和只读校验断言。Android 首次联调在离线演练后沿用了失效的机器状态，改为重新确认来源机器在线后通过。网页联调中，快速跳转中止过一次读取，退出时还出现过长轮询晚于临时数据库关闭的情况。测试改为等待页面就绪，使用短轮询，并在关库前等待请求退出。完整复跑通过。

### 接入与协作边界

先更新协调服务到 [026](../services/coordinator/migrations/026_session_version.sql) 和 [027](../services/coordinator/migrations/027_output_receipts.sql)，再更新执行端和客户端。旧任务没有回执时保持未知，旧式会话请求仍保持兼容。这里只验证了本地临时数据，未在业务环境执行迁移。

两阶段都基于 `3262e2b`，保留为本地可审阅改动。与另一工作区 `feat/solo-live-delivery-mvp` 只读比较，累计 17 个同路径文件，其中 10 个三方比较提示文本冲突。优先核对创建流程、翻译和最终确认的含义。没有在另一工作区改动文件或尝试合入。

## 第三阶段

本阶段优先让一个人接入已有代码项目。选目录，查看识别结果，决定是否信任并运行测试。测试通过后单独确认启用。新任务复用这次选择，核对改动范围后再调用工具。

### 代码接入清单

| 事项和实测状态 | 代码 | 用户文档 | 开发文档与验证 | 依赖与验收标准 |
| --- | --- | --- | --- | --- |
| 识别项目 · 已验 | [目录识别](../node/host/code_draft.py)、[项目选择](../clients/web/console/shell/projects/helpers.js) | [添加项目](personal-guide.md#接入代码项目) | [接入协议](projects.md#starting-with-code-checks)、[界面测试](../clients/web/tests/projects_behavior.mjs) | 依赖第二阶段新项目起步。按文件名和目录识别测试，即使没有包清单也能识别。混合项目手动选择一组，检查目录时不运行代码。已有配置优先，无法自动接入时说明原因 |
| 核对并试跑 · 已验 | [启用流程](../node/host/onboarding.py)、[受限启动器](../node/starter_tests.py)、[Node.js 报告](../node/starter_tests.mjs) | [测试范围](personal-guide.md#接入代码项目) | [本机测试边界](test-runners.md#restricted-starter-tests-on-macos)、[接入测试](../node/tests/test_host_code_draft.py)、[启动器测试](../node/tests/test_starter_tests.py) | 依赖可写工具、本机受限运行环境及本人确认。展示匹配文件数、运行条件、示意命令和时限。仅完整通过可启用，过期、换项目或文件变化必须重新核对。并发请求不能重复启动，注册失败回收新配置 |
| 生成代码方案 · 已验 | [简单创建](../clients/web/console/wizard/simple.js)、[范围建议](../clients/web/console/wizard/simple/acceptance.js)、[工具刷新](../clients/web/console/wizard/acceptance.js) | [双语言示例](../examples/code-project/README.md) | [网页流程](../clients/web/README.md#personal-task-creation-and-review)、[创建测试](../clients/web/tests/wizard_behavior.mjs) | 依赖启用的项目和在线工具。工具延迟上线时保留输入，等待期间只读刷新。明确提到单个文件时可以点选缩小范围。生成方案不调用模型，不让用户填写检查编号或切换角色，权限和检查有变动时阻止开始 |
| 验证与交付 · 已验 | [范围约束](../node/core/domain/code_starter.py)、[执行复核](../node/core/application/managed_turn.py)、[测试执行](../node/test_runs.py) | [查看结果](personal-guide.md#查看结果) | [证据规则](test-runners.md#execution-and-evidence)、[浏览器验收](../quality/ui/README.md#optional-local-opencode-test) | 依赖前面三项及第二阶段导出回执。仅允许一个源码范围。对两份独立副本运行同组测试，检测测试文件或用例集合变化。失败不能进入最终确认或导出。验收后核对文件内容、回执和原目录 |

### 本轮验证

- [样例](../examples/code-project/README.md)有两份等价实现。直接检查仓库子目录和在临时目录接入都能识别两种语言。各选一次，分别得到三项通过。Python 的 `unittest` 和 JavaScript 的 `node:test` 都走受限启动器。实测环境为 macOS、Python 3.15.0、Node.js 22.23.3。
- [五条完整流程](../quality/ui/run_opencode_starter.py)使用本机 Chrome、真实 OpenCode 2.7.0 和脚本化的本地模型。中文 Python 和 390 像素英文 JavaScript 两条成功流程都由一个账号完成。范围缩小到单个文件，导出后核对文件和回执，原目录内容不变。原项目失败时没有注册、任务和模型请求。故意引入回归时，范围检查通过，测试失败，没有最终确认和导出。原文档流程也通过。
- 协调服务 526 项、执行端相关测试 406 项、网页服务 182 项和契约 71 项通过。测试覆盖只读工具、变更和过期、失败回收、依赖缺失、跳过、超时、范围偏移、团队授权及独立验收。无效配置、工作进程退出、故障回滚、拒收证据和回执延迟用例会产生预期警告或错误日志。单独运行 Node 脚本时缺少浏览器存储，草稿恢复另用浏览器验证。
- [浏览器回归](../quality/ui/README.md)通过控制台 38 项、审批 13 项、验收报告 12 项。控制台检查 61 个布局视图，48 次自动无障碍扫描未发现严重或关键问题。随后精简代码项目的单选项和确认页，重新检查个人流程 22 项、工作版本 2 项、独立验收预览 3 项、离线与重复提交 3 项，以及上面的五条完整流程。项目、创建、控制台和工作台脚本通过。
- 早期试跑发现新项目的工具可能来不及上线。首次读取为空时，创建页会短暂重查，仍可主动刷新。通过[延迟上线用例](../quality/ui/run_personal_checks.mjs)验证输入保留。工具发现不会再次提交任务或运行测试。

### 已知边界

- 自动配置限于受信任的小型项目、macOS 受限测试环境和固定的 `src/`、`tests/` 结构。一次选择一个测试框架，测试目录外的用例、其他语言和未写进用例的新需求都要另外核对。受限执行仍需信任项目。没有评估真实模型的推理质量。
- 使用隔离副本，不接续 Git 工作版本。当前没有直接更新已启用测试集合的界面。调整测试后需核对新配置。其他系统、依赖安装、手机界面和真实业务项目不在本次实测范围。
- 继续保留本地改动。与另一工作区的比较只读，三阶段累计 17 个同路径文件，10 个文件三方文本比较提示冲突。没有合入、推送或发布。

## 第四阶段

这次复核发现，简化页面后，原有的确定性验证、团队授权和独立验收仍然存在。代码快捷方案原先只约束范围和已有回归测试。新功能的边界没有自动得到证明。协调服务还可能在同组只收到第一项通过时允许最终验收。已在本地复现并修复。

### 代码接入与验收

| 事项和实测状态 | 代码 | 用户文档 | 开发文档与验证 | 依赖与验收标准 |
| --- | --- | --- | --- | --- |
| 验收完整性 · 已验 | [固定成员](../services/coordinator/operations/check_members.py)、[核对结果](../services/coordinator/operations/bundles.py) | [个人指南](personal-guide.md#接入代码项目) | [检查规则](assertion-packs.md)、[协调服务回归](../services/coordinator/tests/test_service.py) | 依赖工作机声明与本地测试库结构 028。新目标逐项核对，漏报、重复、自报和改目标时缩减同组成员均不能通过。旧目标维持原语义 |
| 代码边界 · 已验 | [检查实现](../node/core/application/check_registry.py)、[生成检查](../node/host/code_draft.py)、[向导](../clients/web/console/wizard/simple/acceptance.js) | [项目接入](personal-guide.md#接入代码项目) | [检查包](assertion-packs.md)、[验证器测试](../node/tests/test_verifier.py) | 新方案要有实际改动，改动限于授权路径，保护测试目录及子目录。相邻同名前缀不受影响。工具范围不一致时禁止沿用旧确认 |
| 处理检查异常 · 已验 | [测试执行](../node/test_runs.py)、[原地复验](../node/runner/code_recheck.py)、[任务概览](../clients/web/console/panels/overview.js) | [异常处理](personal-guide.md#接入代码项目) | [复验流程](projects.md#rechecking-a-saved-change)、[复验测试](../node/tests/test_code_recheck.py) | 同一份受信任测试在改前改后发现相同新增用例时全部纳入。复制失败只在启动前重试一次。报告异常可先看已确认过的差异，修复环境后主动复验。真实失败、缺项、团队及独立验收不开放此入口 |
| 框架扩展 · 已验 | [受限启动器](../node/starter_tests.py)、[本机登记](../node/host/code_adapters.py)、[项目选择](../clients/web/console/shell/projects/helpers.js) | [其他框架](personal-guide.md#其他语言和框架)、[示例](../examples/code-adapters/README.md) | [报告契约](test-runners.md)、[适配测试](../node/tests/test_code_adapters.py) | 依赖受信任的环境及明确授权。pytest 支持参数化。Ruby 使用 JSON，Go 使用 JUnit。网页和待测仓库不能指定任意命令。启动器变化后拒绝运行 |

### 实测与限制

- [十条完整流程](../quality/ui/README.md)使用临时仓库、独立本机服务、浏览器和真实 OpenCode 2.7.0，模型为本地脚本。含文档、unittest、node:test、pytest、Ruby、Go、原项目失败、改后失败、报告损坏和复验恢复。恢复样例保留同一次运行的两份报告，只产生一次改动确认。所有样例都核对了原文件保持不变。
- 当前本机验证环境为 macOS、Python 3.15、pytest 9.2.0、受限 Node.js 22.23.3、Minitest 5.11.3 和 Go 1.25.14。执行端相关回归 421 项，独立受限启动器环境 22 项，协调服务 528 项，网页服务 182 项，接口契约 71 项，另有 30 项浏览器回归。均已通过。注入的超时、服务报错和失效配置产生预期日志。Node.js 26 的模拟界面测试提示未配置本地存储文件。
- 自动增加用例只对本次验证生效。修改测试源码、删除已确认的用例、变更执行程序或跨机器接续均不自动沿用旧确认。未能验证的结果不能正式导出。面向本机的复验请求由空闲工作机消费，执行后失去结果时不会自动重放。
- 一次选择一套测试，要求源码和测试目录不交叠。自定义工具有本机权限，依赖和底层解释器由维护人管理。现有测试通过无法证明新增业务规则正确。其他操作系统、跨机器验证、真实模型推理质量和业务环境未测。

## 第五阶段

优先做需求驱动的验收。沿用已确认的测试集合，先解决「旧测试通过，新行为仍错误」和「多个模块选错目录」两个问题。更新已接入项目的测试集合仍需单独实现，不影响验证新项目。

| 事项和实测状态 | 代码 | 用户文档 | 开发文档与验证 | 依赖与验收标准 |
| --- | --- | --- | --- | --- |
| 需求核对 · 本地已验 | [需求解析](../node/core/domain/requirement_plan.py)、[分类](../node/core/domain/requirement_topics.py)、[预览与结果](../clients/web/console/core/requirement-review.js) | [按需求核对结果](personal-guide.md#按需求核对结果) | [网页链路](../clients/web/README.md#requirement-review-for-code-projects)、[解析测试](../node/tests/test_requirement_plan.py) | 依赖固定测试目录和用例。区分用户要求、建议补查和未匹配示例。现有名称只产生线索。整数限制提示两侧值，参考资料不生成示例 |
| 可执行示例 · 本地已验 | [数据交换](../node/behavior_examples.py)、[比较器](../node/core/domain/example_values.py)、[测试执行](../node/test_runs.py) | [使用示例工具](../examples/code-adapters/README.md#按任务里的示例验收) | [跨框架协议](test-runners.md#optional-example-protocol)、[异常数据测试](../node/tests/test_behavior_examples.py) | 依赖已固定的测试、工具和明确的函数声明。输入单独传递，结果有序、完整、类型一致。旧功能可用与新增示例同时验证。缺报告保留未核实，真实回归不得掩盖 |
| 绑定与独立复核 · 本地已验 | [固定方案](../services/coordinator/operations/check_members.py)、[资格判断](../services/coordinator/operations/bundles.py)、[任务结果](../services/coordinator/queries/tasks.py) | [结果复核](personal-guide.md#按需求核对结果) | [断言约定](assertion-packs.md)、[接口](../contracts/api/v1/openapi.yaml)、[服务测试](../services/coordinator/tests/test_service.py) | 依赖 029 及新工作机。固定目标版本、需求和套件。修订时重新预览，减少示例也要重新确认。三项汇总全通过时，缺少对应的独立证据仍不能最终确认。保留旧目标、团队权限和版本化验收流程 |
| 多模块选择 · 本地已验 | [目录识别](../node/host/code_draft.py)、[选择与核对](../clients/web/console/core/projects.js)、[受限执行](../node/starter_tests.py) | [接入代码项目](personal-guide.md#接入代码项目) | [主机提案](projects.md#starting-with-code-checks)、[接入回归](../node/tests/test_host_code_draft.py) | 同一引擎的不同模块必须明确选择，验证凭据不能混用。受限测试不能读取相邻模块，越界改动、替换测试、通过父目录链接覆盖文件均受阻 |

### 验证与限制

- [12 个浏览器交付场景](../quality/ui/README.md)覆盖文档、Python 标准库、pytest、Node、Go、Ruby、双模块、新行为错误、原版失败、改动回归、报告异常和原地复验。使用真实 OpenCode CLI，模型响应由本机脚本提供。源目录内容保持一致。未测真实模型推理、业务仓库、其他系统或线上部署。
- Ruby 反例中，修改前后各 3 个回归用例通过。候选代码只对 −4 返回错误值，新增示例阻止最终确认和导出。另一条流程先发现原版错误，修改后 2 个示例都符合预期，正常确认导出。Go 使用 JUnit 和同一份示例交换协议。购物车样例验证了结构化输入输出。双模块样例的未选模块一经导入即报错，最终只有订单模块目标文件导出。
- 本机测试通过协调服务 532 项、节点相关 446 项、受限启动器 27 项、网页 183 项、接口契约 71 项、部署静态检查 57 项及浏览器回归 30 项。各组可能重叠。隔离目录核对了打包的网页服务，缺少身份时返回 401，提供测试身份时成功预览。未启动容器和真实身份服务。
- 规则按中英文关键词和逐行示例识别。未登记函数时只能提示手动核对。登记的本机工具由维护人信任，具有本机账号权限。一次选择一个方案，支持最多 8 个完整嵌套模块，尚未联合验证多个模块或同目录测试。已有任务不追补新检查。
- 本轮在本地修改。另一工作区按只读方式比较，累计 18 个同路径文件，其中 10 个文件存在三方文本冲突风险。没有推送、合入或发布。

## 第六阶段

在已登记项目里更新检查，并让一次小改动接受多个模块的验证。主模块拥有唯一可写目录，关联模块只参加回归。无需创建另一个项目，也无需更换身份。

| 交付与状态 | 代码 | 用户和维护说明 | 依赖与验收标准 |
| --- | --- | --- | --- |
| 项目重查 · 本地已验 | [读取原配置](../node/host/code_profile.py)、[更新](../node/host/refresh.py)、[协调端](../services/coordinator/operations/projects.py) | [使用步骤](personal-guide.md#重查测试与联合验收)、[更新协议](projects.md#refreshing-a-registered-code-project) | 依赖已确认的代码方案。扫描不运行代码，试跑后显示增减，过期、并发、删除旧用例和未结束任务均不能替换配置。服务重启后保持原项目身份。 |
| 影响分析 · 本地已验 | [依赖和反向引用](../node/core/domain/module_impact.py)、[需求核对](../node/core/domain/requirement_plan.py)、[结果视图](../clients/web/console/core/requirement-review.js) | [核对影响](personal-guide.md#重查测试与联合验收)、[影响线索与限制](test-runners.md#joint-module-checks) | 依赖用户选定的目录。区分直接提及、直接依赖、间接使用及保守回归。循环依赖可终止，同名目录不靠短名猜测。提示不减少测试。 |
| 联合验收 · 本地已验 | [预检](../node/host/code_draft.py)、[运行与证据](../node/test_runs.py)、[冻结方案](../services/coordinator/operations/check_members.py) | [项目配置](projects.md#starting-with-code-checks)、[端到端复现](../quality/ui/README.md#optional-local-opencode-test) | 依赖独立验证和按模块固定的用例。每个模块核对原版与候选，范围外写入、遗漏或重复回执、关联模块失败、结果未知时均不能最终交付。既有单模块凭据仍可使用。 |

### 实测与边界

- 真实本机 Host、协调服务、浏览器和 OpenCode 配合本地脚本模型跑了 15 个场景。原订单项目从 3 项增加到 4 项，再加账单 1 项。两次快照全部通过，只导出订单的一个文件。另一组保留主模块 3 项全绿，账单验证折扣失败，未发出最终确认或导出。
- [节点测试](../node/tests/test_joint_acceptance.py)覆盖依赖环、传递影响、同名用例、报告缺失和工具漂移。[重查测试](../node/tests/test_host_refresh.py)覆盖凭据绑定、运行中拒绝、故障恢复和重启。[协调端测试](../services/coordinator/tests/test_service.py)验证汇总通过也不能替代逐个模块的独立证据。
- 已验证 Python、pytest 和 Node 的受限组合，以及登记的本机工具作为主模块。每个模块都能独立准备和运行时适用。尚未覆盖任意构建系统、动态依赖、真机跨端接续或真实模型质量。
- 两份本地改动在独立副本中整合，保留单人交付工具和运行中补充说明。自动确认默认关闭。代码接入项目、模板、团队和独立验收均保留人工最终决定。原有普通个人任务的额外自动接受选项仍需单独勾选。文档样例已验证取消勾选会重置，并在再次明确选择后完成两项决定。
- 本地复查记录在主工作区 `.artifacts/reviews/sinan-joint-checks.json`。各测试组有重叠，按组列出，未计算总覆盖率。

## 下一步建议

| 顺序 | 代码和文档 | 前置与验收 | 状态 |
| --- | --- | --- | --- |
| 1 | 扩展[示例协议](test-runners.md#optional-example-protocol)和[个人指南](personal-guide.md#按需求核对结果)，让更多项目能实测新行为 | 依赖可信输入输出约定和独立运行环境。优先补 Python、JavaScript 的显式函数绑定、异常结果与多步状态检查。验证不能从需求执行代码 | 待实施 |
| 2 | 扩展[本机工具](../node/host/code_adapters.py)及[接入指南](projects.md)，支持同目录测试和需要共同构建的模块 | 依赖逐文件隔离清单。验证候选代码不能改写测试输入、脚本或依赖锁，构建证据可以逐项追溯 | 待实施 |
| 3 | 复用[工具试跑](adapters.md)比较真实本地模型，补齐中断、离线和失败的用户提示 | 有可信本地模型和非业务样例。分别记录工具协议、模型质量、写入范围和耗时。没有结果时不自动重试有副作用的操作 | 待验证 |
| 4 | 扩展[工作版本](development-sessions.md)的跨工具交接，给手机增加复核界面 | 在两种工具和两台隔离测试机器上验证实际文件交接。接收前比对版本和文件摘要，重新选择权限。用真机或可用模拟器检查关键路径 | 待实施 |

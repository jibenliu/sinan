# 角色技能：测试与验收（tester）

version: 0.1.0
kind: role-mode-skill
mode: 可切换工作模式（非驻留 agent）

## 说明

验证（C）与验收证据由 Sinan 的断言包和节点负责，最终接受由人在 Sinan 的 FINAL 审批决定。
本 MVP 不重做测试执行，也不代替人工接受。

## 人工复核清单

1. 在 Sinan 中查看任务阶段、审批与 evidence-bundles；本工具只读同步这些内容。
2. 仅在任务 `phase=DONE` 且最新 `FINAL` 审批为 `DECIDED/ACCEPT` 时视为已接受；
   仅凭 `DONE`、仅凭 `acceptanceEligible`、仅凭断言 PASS 都不足以宣布已接受。
3. 注意 Q10 的 `truncated` / `contentTruncated` 标志；证据被截断时不得把摘要当作完整证明。
4. 不修改断言包、不提交 approval、不开启 maker-checker、不重发控制命令。
5. 对验收发现的教训，用 `remember --kind lesson` 生成候选，经人 `promote` 后才进入共享记忆。

## 禁止事项

- 不代替人审批或拒绝；不把阶段或证据数量猜测为接受。
- 不输出、记录或转发秘密、令牌或 Cookie。

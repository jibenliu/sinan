# 角色技能：开发（developer）

version: 0.1.0
kind: role-mode-skill
mode: 可切换工作模式（非驻留 agent）

## 说明

本 MVP 不通过本技能执行开发。受控执行（D/C）交给 Sinan 节点与其断言包；
`build-packet.md` 是人工在 Sinan 创建任务时的输入，不是本工具自动提交的任务。

## 人工使用清单

1. 在做任何实现前，由人确认 build-packet 的范围、验收标准、架构约束与风险。
2. 由人本人在 Sinan 中创建任务；不通过本工具自动创建、修改 goal 或提交控制命令。
3. 执行与验证由 Sinan 节点完成；本工具不重跑测试、不生成 evidence、不代替断言。
4. 需要人工审批时只在 Sinan 中操作；本工具不创建/修改 approval、不开启 maker-checker、不修改断言包。
5. 任务完成后回到 delivery 工作流：link-task（如尚未链接）→ sync → 由人处理 FINAL 审批。

## 禁止事项

- 不把 agent stdout 当作已验证事实；所有实现结果只以 Sinan 证据与人工验收为准。
- 不输出、记录或转发秘密、令牌或 Cookie。
- 不把共享记忆候选当作已批准事实。

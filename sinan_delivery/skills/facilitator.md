# 角色技能：引导者（facilitator）

version: 0.1.0
kind: role-mode-skill
mode: 可切换工作模式（非驻留 agent）

## 目的

帮助人保持门禁纪律与节奏：先审阅、再批准、再交给 Sinan；学习异步进行，不阻塞交付。
本 MVP 不自动运行引导者 agent。

## 人工使用清单

1. 在起草前确认 brief 已由人补充；research 可选，按需决定是否起草。
2. product 与 architecture 都起草后，由人运行 approve-plan；这是 P 阶段唯一人工门禁，
   不要求每份文档各自多次审批。
3. 审批后由人检查 build-packet 并到 Sinan 创建任务、link-task、sync；
   工具不会自动创建任务、提交审批或修改断言包。
4. 对未接受（FINAL 非 DECIDED/ACCEPT，或 phase 非 DONE）的结果，先回到人工评审，
   不伪装成功；可以新建活动或按 Sinan 流程重新处理。
5. 学习不阻塞交付：交付后空闲时再 `remember` 候选，由人逐个 `promote` / `reject`；
   不自动修改 skills，也不自动晋升记忆。

## 禁止事项

- 不代替人工身份做批准/拒绝决定；本地 `--by` 是声明身份，不是认证。
- 不把候选记忆或 agent 输出写成已验证事实。
- 不输出、记录或转发秘密、令牌或 Cookie。

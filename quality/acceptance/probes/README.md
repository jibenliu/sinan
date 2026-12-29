# B-2 隔离验证样例

在仓库根目录运行离线套件。套件会启动只绑定本机回环地址的临时 HTTP 应用。

```sh
uv run --frozen python -m unittest node.tests.test_verification_probes -v
```

实测套件需要 macOS 系统 Chrome、Node.js 和项目 `quality/ui` 已锁定的 playwright-core 1.66.1。缺环境时套件失败，实际验证请求返回 UNKNOWN。运行时不会下载浏览器。

```sh
uv run --frozen python -m unittest quality.acceptance.probes.live -v
```

## 输入与输出

- 用 `quality.acceptance.probes.write_fixture(root, variant)` 为 W0、W1 分别创建 `fixture.json`。可选值见 [fixtures.json](fixtures.json)。分页缺陷使用 `duplicate` 和 `good`，筛选回归使用 `regression`。
- `node.verification.probes.run_probes(sample, catalog, baseline, candidate, *, attempt_id, output_dir)` 接收受信契约、受信目录和两个只读副本。每轮使用独立的空证据目录。文件名为证据编号最后的序号。摘要覆盖原始 PNG 或规范化 JSON。
- 动作只访问[合成页面](app.html)及已登记的惰性配置。浏览器使用全新上下文，本地拦截导航，阻止其他请求。固定测试入口以独立 Python 进程运行。候选中的脚本和测试不会执行。试点证据只能说明这个合成应用的表现。
- 每项先跑正常与单故障对照，只有指定的错误被检出才启动该项 W0、W1 验证。每个实例独立操作。动作、实际分支、耗时和证据在 `methodTrace` 中，对照结果另见 `controlDetails`。协调端负责最终判定。
- 转盘从渲染的 SVG 边界和逐帧变换计算落点。距扇区边界小于 0.5° 时返回 UNKNOWN。A1 原样例仍由 [mobile.mjs](mobile.mjs) 补测手机编辑和两轮抽奖。[独立七项配置](../wheel7/README.md) 将这些操作和两个手机视口纳入同一份协调端报告。
- 组合动作在每页只点一次下载，等待下载事件后解析文件。按 ID 计数输出缺失与多出的次数。HTTP 快照测试与静态清单检查独立运行，不能替代交互证据。

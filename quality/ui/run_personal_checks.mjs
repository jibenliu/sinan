// Personal workflow regression. Temporary fixture, deterministic draft, no model calls.
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { createSimpleAutoAdvance } from "../../clients/web/console/actions/auto.js";
import { launchBrowser, openActorPage, startFixture, urlFor, waitForConsole, REPO_ROOT } from "./lib/harness.mjs";

const { draft, catalog, starter } = JSON.parse(execFileSync("python3", ["-B", "-c", `
import json
from clients.web.goal_draft import build_compiler_response
from node.runner.acceptance import _load_assertions, acceptance_catalog_for_specs
from node.core.application.verifier import AssertionSpec, load_assertion_pack
from node.host.profile_draft import build_draft
from node.host.discovery import suggested_checks, inspect_source
from tempfile import TemporaryDirectory
from pathlib import Path
with TemporaryDirectory() as tmp:
    source = Path(tmp).resolve()
    (source / "package.json").write_text("{}")
    info = inspect_source(str(source), requested_kind=None, home=Path.home())
    build_draft(info, suggested_checks(source)).write(source)
    starter = acceptance_catalog_for_specs(load_assertion_pack(source / "checks.json"))
text = "更新 web/index.html 的登录提示，保留现有流程。"
checks = _load_assertions(["examples/demo/ac01.json"])
checks.append(AssertionSpec(assertion_id="AC07", kind="file_not_modified", path="ac/store.py"))
print(json.dumps({
    "draft": build_compiler_response(text, "codex", {
        "instruction": text, "allowPaths": ["web/index.html"],
        "denyPaths": ["ac/store.py"], "acceptanceRefs": ["AC01"], "assumptions": [],
    }),
    "starter": starter,
    "catalog": acceptance_catalog_for_specs(checks)
}))
`], { cwd: REPO_ROOT, encoding: "utf8" }));

async function check(browser, state, flow) {
  const { context, page } = await openActorPage(browser, state, "carol", {
    lang: "zh", viewport: { width: 390, height: 844 },
  });
  page.setDefaultTimeout(6500);
  const errors = [];
  page.on("pageerror", (error) => errors.push(error.message));
  let changed = false, releaseDraft, reads = 0;
  const submissions = [], materials = [];
  const gate = new Promise((resolve) => { releaseDraft = resolve; });
  const node = (nodeId, checks, online = true) => ({
    nodeId, online, environment: { harness: "codex" }, capabilityRef: "K1", acceptanceChecks: checks,
  });
  await page.route("**/api/v1/**", async (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (path.endsWith("/nodes") && !["switch", "link", "restore"].includes(flow)) {
      if (flow === "starter") {
        if (++reads === 1) return route.fulfill({ json: { nodes: [] } });
        return route.fulfill({ json: { nodes: [{ ...node("selected", starter),
          availableActions: ["read", "write"], environment: { harness: "opencode" } }] } });
      }
      return route.fulfill({ json: { nodes: [
        node("selected", flow === "mapped" ?
          [{ ...catalog[0], acceptanceId: "check.Login-copy" }] : catalog, !changed),
        node("backup", [{ ...catalog[0], summary: "wrong machine" }]),
        node("offline", [{ ...catalog[0], acceptanceId: "AC99", summary: "offline check" }], false),
      ] } });
    }
    if (path.endsWith("/materials/resolve")) {
      materials.push(request.postDataJSON());
      return route.fulfill({ json: { errors: [], materials: [{
        id: "material:0123456789abcdef", source: "docs/spec.md", digest: "sha256:abc",
        excerpt: "fixture-only excerpt", chars: 20,
      }] } });
    }
    if (path.endsWith("/goal-drafts")) {
      assert.notEqual(flow, "starter");
      if (flow === "stale") await gate;
      return route.fulfill({ json: draft });
    }
    if (request.method() === "POST" && path.endsWith("/tasks")) {
      submissions.push(request.postDataJSON());
      if (!["switch", "link", "restore"].includes(flow)) {
        return route.fulfill({ status: 400, json: { code: "INVALID_REQUEST" } });
      }
    }
    return route.continue();
  });
  try {
    await page.goto(urlFor(state, { view: "create", project: "P9", lang: "zh",
      ...(flow === "link" ? { scenario: "dual-approval" } : {}) }));
    const input = page.locator("#wizardRequirement");
    await input.waitFor();
    if (flow === "switch" || flow === "restore") {
      await page.locator("#wizardSwitchAdvanced").click();
      await page.locator('button[data-pack-id="dual-approval"]').click();
      await page.locator("#wizardSwitchSimple").click();
      if (flow === "restore") {
        await page.waitForFunction(() => Object.values(localStorage).some((x) =>
          x.includes('"scenarioPackId":"dual-approval"')));
        await page.reload();
      }
    }
    if (["switch", "link", "restore"].includes(flow)) {
      await page.locator("[data-simple-policy]").filter({ hasText: "2" }).waitFor();
      await page.locator("#wizardAgentDraftCodex").click();
      await page.locator("#wizardSimpleRun:enabled").waitFor();
      assert.equal(await page.locator("#wizardSimpleAuto").count(), 0);
      const response = page.waitForResponse((r) => r.request().method() === "POST" &&
        new URL(r.url()).pathname.endsWith("/tasks"));
      await page.locator("#wizardSimpleRun").click();
      const created = await response;
      assert.equal(created.status(), 201);
      assert.equal(submissions.length, 1);
      assert.equal(submissions[0].scenarioPackId, "dual-approval");
      const taskId = (await created.json()).taskId;
      const task = await (await context.request.get(state.webUrl + "/api/v1/tasks/" + taskId)).json();
      assert.equal(task.approvalPolicy.makerChecker, true);
      assert.equal(task.approvalPolicy.requiredApprovals, 2);
      return;
    }
    await page.waitForFunction(() => document.getElementById("wizardRequirement")?.clientWidth > 260);
    const panel = page.locator("#wizardSimplePanel");
    assert.doesNotMatch(await panel.innerText(), /AC\d+|Worker|FINAL/);
    if (flow === "starter") {
      await page.locator('[data-action="wizard-discover-tools"]').waitFor();
      await input.fill("写一份关于登录页的分析报告。");
      await page.locator("#wizardTool-opencode").waitFor();
      assert.equal(await input.inputValue(), "写一份关于登录页的分析报告。");
      assert.equal(submissions.length, 0);
      assert.equal(await page.locator("#wizardSimpleDelivery").inputValue(), "analysis");
      await page.locator("#wizardTool-opencode").click();
      await page.locator("#wizardSimpleReview").waitFor();
      assert.doesNotMatch(await panel.innerText(), /ANALYSISDOC/);
      await page.locator("#wizardSimpleRun:enabled").click();
      await page.locator("[data-simple-create-error]").waitFor();
      assert.equal(submissions.length, 1);
      assert.equal(submissions[0].deliveryType, "analysis");
      assert.equal(submissions[0].harness, "opencode");
      assert.deepEqual(submissions[0].goal.acceptanceRefs, ["ANALYSISDOC"]);
      assert.deepEqual(submissions[0].goal.allow.map((c) => c.objectRef), ["path:docs/analysis.md"]);
      return;
    }
    await input.fill("更新 web/index.html 的登录提示，保留现有流程。");
    if (flow === "custom" || flow === "missing") {
      await page.waitForFunction(() => Object.keys(localStorage).some((key) => key.endsWith(".draft")));
      await page.evaluate((kind) => {
        const key = Object.keys(localStorage).find((key) => key.endsWith(".draft"));
        const entry = JSON.parse(localStorage.getItem(key));
        Object.assign(entry.value, kind === "custom"
          ? { customMakerChecker: true, requiredApprovals: 2 }
          : { scenarioPackId: "removed-template", scenarioPackVersion: "1.0.0" });
        localStorage.setItem(key, JSON.stringify(entry));
      }, flow);
      await page.reload();
      await page.locator("[data-simple-policy]").waitFor();
    }
    if (flow === "materials") {
      await page.locator("#wizardSimpleOptions summary").click();
      await page.locator("#wizardSimpleMaterials").fill("docs/spec.md");
    }
    if (flow.startsWith("docs/")) {
      await page.locator("#wizardSimpleDelivery").selectOption("analysis");
      await page.locator("#wizardSimpleAnalysisPath").fill(flow);
    }
    const draftStarted = page.waitForRequest("**/api/v1/goal-drafts");
    await page.locator("#wizardAgentDraftCodex").click();
    await draftStarted;
    if (flow === "stale") {
      await input.fill("保留这条更新后的目标");
      releaseDraft();
      await page.locator("#wizardAgentDraftStatus").filter({ hasText: "已保留" }).waitFor();
      assert.equal(await input.inputValue(), "保留这条更新后的目标");
      assert.equal(await page.locator("#wizardSimpleReview").count(), 0);
      return;
    }
    await page.locator("#wizardSimpleAcceptanceChoices").waitFor();
    assert.doesNotMatch(await panel.innerText(), /AC\d+|wrong machine|offline check/);
    // A project without a version-capable worker needs no session controls.
    assert.equal(await page.locator("#wizardSimpleDevelopmentSession").count(), 0);
    const start = page.locator("#wizardSimpleRun");
    if (flow === "missing" || flow === "custom") {
      assert.equal(await page.locator("#wizardSimpleAuto").count(), 0);
      if (flow === "missing") {
        assert.ok(await start.isDisabled());
        assert.equal(submissions.length, 0);
      } else {
        await start.click();
        await page.locator("[data-simple-create-error]").waitFor();
        assert.deepEqual(submissions.map((r) => r.approvalPolicy), [{ makerChecker: true, requiredApprovals: 2 }]);
      }
      return;
    }
    assert.equal(await page.locator("#wizardSimpleAuto").isChecked(), false);
    if (flow === "materials") {
      assert.deepEqual(materials, [{ links: [], paths: ["docs/spec.md"], projectId: "P9" }]);
      await page.waitForFunction(() => Object.values(localStorage).some((x) =>
        x.includes('"needsMaterials":true') && x.includes('"step":2')));
      const saved = await page.evaluate(() => Object.values(localStorage).join(""));
      assert.doesNotMatch(saved, /fixture-only excerpt|docs\/spec\.md|material:0123456789abcdef/);
      await page.reload();
      assert.match(await page.locator("#wizardSimpleMaterialsStatus").innerText(), /重新添加/);
      assert.equal(await page.locator("#wizardSimpleMaterials").inputValue(), "");
      return;
    }
    if (flow === "mapped") {
      assert.doesNotMatch(await panel.innerText(), /check\.Login-copy/);
      await start.click();
      await page.locator("[data-simple-create-error]").waitFor();
      assert.deepEqual(submissions.map((request) => request.goal.acceptanceRefs), [["check.Login-copy"]]);
      return;
    }
    if (flow === "docs/plan.md") {
      await page.locator("[data-simple-incomplete]").waitFor();
      assert.ok(await start.isDisabled());
      await page.waitForFunction(() => Object.values(localStorage).some((x) =>
        x.includes('"path":"docs/plan.md"') && x.includes('"type":"analysis"')));
      await page.reload();
      assert.equal(await page.locator("#wizardSimpleDelivery").inputValue(), "analysis");
      assert.equal(await page.locator("#wizardSimpleAnalysisPath").inputValue(), flow);
    } else if (flow === "docs/analysis.md") {
      assert.ok(await start.isEnabled());
      await page.locator('[data-simple-acceptance-choice="AC06"]').click();
      assert.ok(await start.isDisabled());
      await page.locator('[data-simple-acceptance-choice="AC06"]').click();
      assert.ok(await start.isEnabled());
    } else {
      await page.locator('[data-simple-acceptance-choice="AC07"]').click();
      assert.ok(await page.locator('[data-simple-acceptance-choice="AC07"]').isChecked());
      changed = true;
      await start.click();
      await page.locator("[data-simple-create-error]").waitFor();
      assert.equal(await page.locator("#wizardSimpleTarget").getAttribute("data-simple-target-node"), "backup");
    }
    assert.equal(submissions.length, 0);
  } finally {
    releaseDraft();
    await context.close();
    assert.deepEqual(errors, []);
  }
}

async function checkDelivery(browser, state, personal) {
  const { context, page, diag } = await openActorPage(browser, state, "carol", { lang: "zh" });
  page.setDefaultTimeout(6500);
  const id = state.tasks.done.taskId;
  const taskPath = "/api/v1/tasks/" + id;
  const task = await (await context.request.get(state.webUrl + taskPath)).json();
  const writes = [], lookups = [];
  if (personal) {
    task.scenarioPack = null;
    task.approvalPolicy = { makerChecker: false, requiredApprovals: 1 };
    task.goal.instructionRef = "更新登录按钮\nReference materials (private excerpt)";
    task.goal.allow = [{ objectRef: "path:web/index.html" }];
  }
  try {
    await page.route("**/api/v1/**", async (route) => {
      const request = route.request();
      const url = new URL(request.url());
      if (request.method() === "POST" && !url.pathname.endsWith("/goals/compile")) {
        writes.push(url.pathname);
        return route.abort();
      }
      if (url.pathname === taskPath) return route.fulfill({ json: task });
      if (url.pathname.endsWith("/nodes")) {
        lookups.push(url.searchParams.get("requiredMode"));
        return route.fulfill({ json: { nodes: [
          { nodeId: "external", online: true, environment: { harness: "dsh" }, availableActions: ["read"] },
          { nodeId: "old", online: false, environment: { harness: "claude" }, availableActions: ["write"] },
        ] } });
      }
      return route.continue();
    });
    await page.goto(urlFor(state, { project: "P9", task: id, lang: "zh", extra: { tab: "overview" } }));
    const panel = page.locator("#consoleAcceptedResult");
    await panel.waitFor();
    assert.match(await panel.innerText(), /还没收到执行机器的导出结果/);
    await panel.locator('[data-action="result-export"]').click();
    assert.ok(await page.locator("#consoleDeliveryCommand").isVisible());
    await panel.locator("summary").click();
    const follow = panel.locator('[data-action="continue-task"]');
    if (personal) {
      assert.doesNotMatch(await panel.innerText(), /private excerpt/);
      await follow.click();
      await page.locator("#wizardTool-dsh").waitFor();
      assert.equal(await page.locator("#wizardAgentDraftClaude, #wizardAgentDraftCodex").count(), 0);
      const next = await page.locator("#wizardRequirement").inputValue();
      assert.ok(next.includes(id) && next.includes("更新登录按钮") && next.includes("web/index.html"));
      assert.doesNotMatch(next, /private excerpt|AC01|sessionId/);
      const read = page.waitForRequest((req) => new URL(req.url()).searchParams.get("requiredMode") === "READ_ONLY");
      await page.locator("#wizardTool-dsh").click();
      await read;
      assert.ok(lookups.includes("READ_ONLY"));
    } else {
      assert.equal(await follow.count(), 0);
      assert.match(await panel.innerText(), /指定的验收或审批规则/);
    }
    assert.deepEqual(writes, []);
    assert.deepEqual(diag.pageErrors, []);
  } finally {
    await context.close();
  }
}

async function checkReceipts(browser, state) {
  const { context, page, diag } = await openActorPage(browser, state, "carol", {
    lang: "zh", viewport: { width: 390, height: 844 },
  });
  const id = state.tasks.done.taskId;
  const path = "/api/v1/tasks/" + id;
  const task = await (await context.request.get(state.webUrl + path)).json();
  const receipt = {
    nodeId: task.currentRunNodeId, taskId: id, runId: task.currentRunId, projectId: task.projectId,
    recordedAt: "2026-12-24T09:00:00Z",
  };
  const prior = "sha256:" + "1".repeat(64);
  const changed = {
    ...receipt, status: "EXPORTED", reasonCode: "EXPORTED", directoryName: id,
    fileCount: 2, deletedCount: 1, baselineDigest: prior,
    markerDigest: "sha256:" + "a".repeat(64), manifestDigest: "sha256:" + "b".repeat(64),
  };
  const empty = {
    ...receipt, status: "SKIPPED", reasonCode: "NO_CHANGES", fileCount: 0,
    deletedCount: 0, baselineDigest: prior, manifestDigest: prior,
  };
  const writes = [];
  try {
    await page.route("**/api/v1/**", (route) => {
      const req = route.request();
      if (req.method() !== "GET") {
        writes.push(req.method());
        return route.abort();
      }
      return new URL(req.url()).pathname === path ? route.fulfill({ json: task }) : route.continue();
    });
    for (const [data, status, message, lang] of [
      [changed, "exported", /已导出 2 个文件.*1 个删除项/, "zh"],
      [{...changed, appliedToSource: true}, "exported", /2 个文件应用到项目.*1 个删除项/, "zh"],
      [{...changed, fileCount: 0}, "exported", /exported 0 files and recorded 1 deletions/, "en"],
      [empty, "skipped", /无需导出/, "zh"],
      [{...receipt, status: "FAILED", reasonCode: "PERMISSION_DENIED"}, "failed", /读写权限/, "zh"],
      [{...receipt, status: "FAILED", reasonCode: "APPLY_CONFLICT"}, "failed", /结果没有写回项目/, "zh"],
      [{...changed, runId: "other"}, "unknown", /还没收到/, "zh"],
      [{...changed, directoryName: "../data"}, "unknown", /还没收到/, "zh"],
    ]) {
      task.outputReceipt = data;
      await page.goto(urlFor(state, { project: "P9", task: id, lang, extra: { tab: "overview" } }));
      const line = page.locator("#consoleOutputStatus");
      await line.waitFor({timeout: 6000});
      assert.equal(await line.getAttribute("data-result"), status);
      assert.match(await line.innerText(), message);
      const proof = page.locator("#consoleOutputProof");
      if (status === "exported") {
        await proof.locator("summary").click();
        assert.ok((await proof.innerText()).includes(changed.markerDigest));
        assert.ok((await proof.innerText()).includes(id + "/.sinan-output.json"));
        assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));
      } else {
        assert.equal(await proof.count(), 0);
      }
      console.log("PASS", lang, status, message.source);
    }
    // A receipt arrives after acceptance without changing the task revision.
    task.outputReceipt = changed;
    await page.locator("#consoleRefresh").click();
    await page.locator('#consoleOutputStatus[data-result="exported"]').waitFor({ timeout: 7000 });
    console.log("PASS late receipt without revision change");
    const apply = {
      ...receipt, status: "FAILED", reasonCode: "APPLY_CONFLICT", attempt: 0,
      conflictCount: 2, conflictPaths: ["web/index.html", "web/app.js"],
    };
    task.outputReceipt = changed;
    task.outputApply = apply;
    task.latestOutputApplyRetry = null;
    await page.goto(urlFor(state, { project: "P9", task: id, lang: "zh", extra: { tab: "overview" } }));
    await page.locator("#consoleOutputApplyStatus").waitFor();
    assert.match(await page.locator("#consoleOutputApplyStatus").innerText(), /结果没有写回项目/);
    assert.match(await page.locator("#consoleOutputApplyConflictPaths").innerText(), /web\/index\.html.*web\/app\.js/);
    assert.ok(await page.locator("#consoleRetryOutputApply").isEnabled());
    console.log("PASS project apply conflict paths and retry entry");
    task.outputApply = { ...apply, status: "FAILED", reasonCode: "APPLY_FAILED", conflictCount: 0, conflictPaths: [] };
    task.latestOutputApplyRetry = { ...{
      commandId: "cmd-pending", kind: "RETRY_OUTPUT_APPLY", status: "PENDING",
      runId: task.currentRunId, epoch: task.currentRunEpoch, expectedPhase: "DONE",
      instruction: null, targetNodeId: task.currentRunNodeId, claimedBy: null,
      nativeReceipt: null, createdAt: "2026-12-24T09:00:00Z", updatedAt: "2026-12-24T09:00:00Z",
    } };
    await page.reload();
    await page.locator("#consoleOutputApplyStatus").waitFor();
    assert.match(await page.locator("#consoleOutputApplyStatus").innerText(), /无法把已验收文件应用到项目/);
    assert.ok(await page.locator("#consoleRetryOutputApply").isDisabled());
    assert.match(await page.locator("#consoleOutputApplyRetryState").innerText(), /已有重试在进行/);
    console.log("PASS project apply retry in flight");
    task.outputApply = { ...apply, status: "APPLIED", reasonCode: "APPLIED", conflictCount: 0, conflictPaths: [] };
    task.latestOutputApplyRetry = null;
    await page.reload();
    await page.locator("#consoleOutputStatus").waitFor();
    assert.match(await page.locator("#consoleOutputStatus").innerText(), /2 个文件应用到项目/);
    assert.equal(await page.locator("#consoleOutputApplyStatus").count(), 0);
    console.log("PASS retry-applied state without top-level appliedToSource");
    assert.deepEqual(writes, []);
    assert.deepEqual(diag.pageErrors, []);
  } finally {
    await context.close();
  }
}

async function checkOutputApplyRetry(browser, state) {
  const { context, page, diag } = await openActorPage(browser, state, "carol", {
    lang: "en", viewport: { width: 1024, height: 800 },
  });
  const id = state.tasks.done.taskId;
  const path = "/api/v1/tasks/" + id;
  const task = await (await context.request.get(state.webUrl + path)).json();
  const digest = "sha256:" + "b".repeat(64);
  const baseline = "sha256:" + "1".repeat(64);
  task.outputReceipt = {
    nodeId: task.currentRunNodeId, taskId: id, runId: task.currentRunId, projectId: task.projectId,
    recordedAt: "2026-12-24T09:00:00Z", status: "EXPORTED", reasonCode: "EXPORTED",
    directoryName: id, fileCount: 1, deletedCount: 0, baselineDigest: baseline,
    markerDigest: "sha256:" + "a".repeat(64), manifestDigest: digest,
  };
  task.outputApply = {
    nodeId: task.currentRunNodeId, taskId: id, runId: task.currentRunId, projectId: task.projectId,
    recordedAt: "2026-12-24T09:00:00Z", status: "FAILED", reasonCode: "APPLY_CONFLICT",
    attempt: 0, conflictCount: 1, conflictPaths: ["web/index.html"],
  };
  task.latestOutputApplyRetry = null;
  let resolveRequest;
  const requestPromise = new Promise((resolve) => { resolveRequest = resolve; });
  const onRequest = (req) => {
    if (req.method() === "POST" && new URL(req.url()).pathname === path + "/commands") {
      page.off("request", onRequest);
      resolveRequest(req);
    }
  };
  page.on("request", onRequest);
  try {
    await page.route("**/api/v1/**", (route) => {
      const req = route.request();
      const url = new URL(req.url());
      if (req.method() === "POST" && url.pathname === path + "/commands") {
        return route.fulfill({ status: 202, json: {
          taskId: id, commandId: "cmd-retry", kind: "RETRY_OUTPUT_APPLY",
          status: "PENDING", phase: "DONE", taskRev: task.rev,
          commandUrl: "/v1/commands/cmd-retry",
        } });
      }
      return req.method() === "GET" && url.pathname === path
        ? route.fulfill({ json: task })
        : route.continue();
    });
    await page.goto(urlFor(state, { project: "P9", task: id, lang: "en", extra: { tab: "overview" } }));
    await page.waitForFunction(() => {
      const button = document.getElementById("consoleRetryOutputApply");
      return Boolean(button && !button.disabled);
    });
    await page.evaluate(() => document.getElementById("consoleRetryOutputApply")?.click());
    const request = await Promise.race([
      requestPromise,
      new Promise((_, reject) => setTimeout(() => reject(new Error("retry request was not sent")), 10000)),
    ]);
    const body = request.postDataJSON();
    assert.equal(body.kind, "RETRY_OUTPUT_APPLY");
    assert.equal(body.runId, task.currentRunId);
    assert.equal(body.epoch, task.currentRunEpoch);
    assert.equal(body.expectedTaskRev, task.rev);
    assert.match(request.headers()["idempotency-key"], /^output-apply-retry:/);
    console.log("PASS project apply retry command request");
    assert.deepEqual(diag.pageErrors, []);
  } finally {
    await context.close();
  }
}

async function checkIntermediateOnly() {
  for (const [kind, team, expected] of [["FINAL", false, []], ["CORRECTION", true, []], ["CORRECTION", false, ["CORRECT"]]]) {
    const writes = [];
    const { autoAdvanceSimpleTask } = createSimpleAutoAdvance({
      bridge: {
        refreshAll: async () => {},
        api: async (_, options) => {
          if (options?.method === "POST") {
            writes.push(options.body.choice);
            return {};
          }
          return { phase: "WAITING_DECISION", approvalPolicy: { makerChecker: team },
            approvals: [{ kind, state: "PENDING", approvalId: "a1", choices: ["CORRECT", "ACCEPT"],
              taskRev: "1", approvalRev: "2", boundDigest: "digest" }] };
        },
      },
      setNotice: (message, tone) => assert.equal(tone, "info", message),
    });
    await autoAdvanceSimpleTask("personal");
    assert.deepEqual(writes, expected);
  }
  console.log("PASS intermediate confirmation only");
}

async function checkHostProjectConfiguration(browser, state) {
  const { context, page } = await openActorPage(browser, state, "carol", {
    lang: "en", viewport: { width: 1024, height: 900 },
  });
  page.setDefaultTimeout(8000);
  const calls = [];
  const activeFailures = { output: 1, setup: 1, reset: 1 };
  const outputSettings = {
    applyToSource: true, directory: null,
    effectiveDirectory: "/data/out", defaultDirectory: "/data/out",
  };
  const hostProject = () => ({
    projectId: "P9", worker: { nodeId: "worker-1" },
    profileSummary: { hasTestRunnerConfig: true },
    canRefreshCode: true,
    canConfigureOutput: true, outputSettings,
    canConfigureTestSetup: true, testSetup: null,
    canResetProfile: true, profileResetKind: "remove-tests",
  });
  const busy = (route) => route.fulfill({
    status: 409,
    json: { code: "PROJECT_HAS_ACTIVE_TASKS", message: "Wait for the worker to be idle." },
  });
  await page.route("**/api/v1/**", async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const path = url.pathname;
    if (request.method() === "GET" && path === "/api/v1/projects") {
      return route.fulfill({ json: { projects: [{
        projectId: "P9", displayName: "Fixture project", kind: "folder",
        registered: true, sourceLabel: "fixture", hostId: "host-ui",
        workerNodeId: "worker-1", workerOnline: true,
        nodeCount: 1, onlineNodeCount: 1,
      }] } });
    }
    if (request.method() === "GET" && path === "/api/v1/host/capabilities") {
      return route.fulfill({ json: {
        available: true, canListProjects: true, canAddProject: true,
        canBrowseDirectories: true, hostId: "host-ui", hostLabel: "UI Host",
      } });
    }
    if (request.method() === "GET" && path === "/api/v1/host/projects") {
      return route.fulfill({ json: { projects: [hostProject()] } });
    }
    if (request.method() === "POST" && path === "/api/v1/host/projects/P9/output") {
      const body = request.postDataJSON();
      calls.push({ kind: "output", body });
      if (activeFailures.output-- > 0) return busy(route);
      return route.fulfill({ json: { project: {
        projectId: "P9",
        outputSettings: {
          applyToSource: body.applyToSource,
          directory: body.directory,
          effectiveDirectory: body.directory || "/data/out",
          defaultDirectory: "/data/out",
        },
      } } });
    }
    if (request.method() === "POST" && path === "/api/v1/host/projects/P9/test-setup") {
      const body = request.postDataJSON();
      calls.push({ kind: "test-setup", body });
      if (activeFailures.setup-- > 0) return busy(route);
      return route.fulfill({ json: { project: {
        projectId: "P9",
        testSetup: {
          command: ["npm", "ci", "--ignore-scripts"],
          commandText: "npm ci --ignore-scripts",
          timeoutSeconds: 120,
        },
        canConfigureTestSetup: true,
      } } });
    }
    if (request.method() === "POST" && path === "/api/v1/host/projects/P9/reset-profile") {
      const body = request.postDataJSON();
      calls.push({ kind: "reset-profile", body });
      if (activeFailures.reset-- > 0) return busy(route);
      return route.fulfill({ json: { project: {
        projectId: "P9", canRefreshCode: true, canResetProfile: false,
        profileResetKind: null, canConfigureTestSetup: false,
        canConfigureOutput: true, outputSettings, testSetup: null,
      } } });
    }
    return route.continue();
  });
  try {
    await page.goto(urlFor(state, { lang: "en" }));
    await waitForConsole(page);
    const openSwitcher = async () => {
      if (await page.locator("#consoleProjectSwitcherPanel").isHidden()) {
        await page.locator("#consoleProjectSwitcherButton").click();
      }
      await page.locator('[data-project-test-setup="P9"]').waitFor();
    };

    await openSwitcher();
    await page.locator('[data-project-output="P9"]').click();
    await page.locator("#projectOutputSave").click();
    await page.locator("#projectOutputError").waitFor();
    assert.match(await page.locator("#projectOutputError").innerText(), /running tasks/i);
    await page.locator("#projectOutputSave").click();
    await page.locator("#consoleProjectModal").waitFor({ state: "detached" });

    await openSwitcher();
    await page.locator('[data-project-test-setup="P9"]').click();
    await page.locator("#projectTestSetupEnabled").check();
    await page.locator("#projectTestSetupCommand").fill("npm ci --ignore-scripts");
    await page.locator("#projectTestSetupTimeout").fill("120");
    assert.equal(await page.locator("#projectTestSetupSave").isDisabled(), true);
    await page.locator("#projectTestSetupConfirm").check();
    await page.locator("#projectTestSetupSave").click();
    await page.locator("#projectTestSetupError").waitFor();
    assert.match(await page.locator("#projectTestSetupError").innerText(), /running tasks/i);
    await page.locator("#projectTestSetupSave").click();
    await page.locator("#consoleProjectModal").waitFor({ state: "detached" });

    await openSwitcher();
    await page.locator('[data-project-reset-profile="P9"]').click();
    assert.equal(await page.locator("#projectResetSave").isDisabled(), true);
    await page.locator("#projectResetConfirm").check();
    await page.locator("#projectResetSave").click();
    await page.locator("#projectResetError").waitFor();
    assert.match(await page.locator("#projectResetError").innerText(), /running tasks/i);
    await page.locator("#projectResetSave").click();
    await page.locator("#consoleProjectModal").waitFor({ state: "detached" });

    assert.deepEqual(calls, [
      { kind: "output", body: { applyToSource: true, directory: null } },
      { kind: "output", body: { applyToSource: true, directory: null } },
      { kind: "test-setup", body: {
        enabled: true, command: "npm ci --ignore-scripts",
        timeoutSeconds: 120, confirmSetup: true,
      } },
      { kind: "test-setup", body: {
        enabled: true, command: "npm ci --ignore-scripts",
        timeoutSeconds: 120, confirmSetup: true,
      } },
      { kind: "reset-profile", body: { confirmReset: true } },
      { kind: "reset-profile", body: { confirmReset: true } },
    ]);
    assert.deepEqual(page.__diag.pageErrors, []);
    console.log("PASS Host project setup/reset/output active-task browser flow");
  } finally {
    await context.close();
  }
}

assert(!process.env.AC_UI_STATE_FILE, "use a fresh local fixture");
await checkIntermediateOnly();
const fixture = await startFixture();
try {
  const { browser } = await launchBrowser();
  try {
    await checkReceipts(browser, fixture.state);
    await checkOutputApplyRetry(browser, fixture.state);
    await checkHostProjectConfiguration(browser, fixture.state);
    for (const personal of [false, true]) {
      await checkDelivery(browser, fixture.state, personal);
      console.log("PASS", personal ? "new task with read-only tool" : "protected handoff");
    }
    for (const flow of ["starter", "switch", "link", "restore", "stale", "docs/plan.md", "docs/analysis.md", "target", "mapped", "custom", "missing", "materials"]) {
      await check(browser, fixture.state, flow);
      console.log("PASS", flow);
    }
  } finally {
    await browser.close();
  }
} finally {
  await fixture.stop();
}

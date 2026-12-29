// Only run via python -m quality.ui.run_opencode_starter on its temporary fixture.
import { appendFile } from "node:fs/promises";
import assert from "node:assert/strict";
import { setTimeout as delay } from "node:timers/promises";
import { launchBrowser, urlFor } from "./lib/harness.mjs";

const [webUrl, source, scenario, target] = process.argv.slice(2);
const delegateDocument = scenario === "document-auto";
const code = !delegateDocument && scenario !== "document";
const node = scenario === "node";
const ruby = ["ruby", "recover", "invalid", "behavior"].includes(scenario);
const joint = ["joint", "joint-regression"].includes(scenario);
const modules = scenario === "modules" || joint;
const peer = '[name="projectRelated"][data-related-source="apps/accounts/src/"]';
const go = scenario === "go";
const engine = go ? "local-go" : ruby ? "local-minitest" : node ? "node-test" : scenario === "pytest" ? "pytest" : "unittest";
const writeRoot = modules ? "apps/orders/src/" : go ? "shop/calc/" : ruby ? "billing/lib/" : "src/";
assert.match(webUrl, /^http:\/\/127\.0\.0\.1:\d+$/);
assert.match(source, /\/sinan-starter-[^/]+\/starter$/);
const { browser } = await launchBrowser();
const page = await browser.newPage(node ? { viewport: { width: 390, height: 844 } } : {});
page.setDefaultTimeout(go ? 38000 : 10000);
const url = (options = {}) => urlFor({ webUrl }, { lang: node ? "en" : "zh", ...options });
const errors = [];
let actor;
page.on("pageerror", (error) => errors.push(error.message));
page.on("request", (request) => {
  actor = request.headers()["x-actor"] || actor;
  if (request.url().endsWith("/goal-drafts")) errors.push("Unexpected model draft request");
});

async function submit(selector, path, status) {
  const [response] = await Promise.all([
    page.waitForResponse((r) => r.request().method() === "POST" && r.url().endsWith(path)),
    page.locator(selector).click(),
  ]);
  assert.equal(response.status(), status, path);
  return response.json();
}

async function waitForTask(task, predicate) {
  let phase;
  for (let i = 0; i < (go ? 190 : 50); i++) {
    const response = await page.request.get(webUrl + "/api/v1/tasks/" + task, {
      headers: actor ? { "X-Actor": actor } : {},
    });
    assert.equal(response.status(), 200);
    const item = await response.json();
    if (predicate(item)) return item;
    phase = item.phase;
    await delay(400);
  }
  assert.fail("Timed out waiting for the worker. Last task phase " + phase);
}

async function run() {
  await page.goto(url());
  await page.locator("#consoleProjectSwitcherButton").click();
  await page.locator("#consoleAddProject:enabled").click();
  await page.locator("#projectBrowseContinue:enabled").waitFor();
  await page.locator("#projectBrowsePath").fill(source);
  await Promise.all([
    page.waitForResponse((r) => r.url().includes("/host/") && r.request().method() === "GET"),
    page.locator("#projectBrowseGo").click(),
  ]);
  await page.locator("#projectBrowseContinue:enabled").click();
  if (code) {
    if (ruby || go) {
      const choice = page.locator('[id^="projectDraftChoice-adapter-"]');
      await page.locator('[id^="projectDraftChoice-adapter-"], #projectCodeTrust').first().waitFor();
      if (await choice.count()) await choice.check();
    } else if (modules) {
      const choices = page.locator('[id^="projectDraftChoice-module-"]');
      await choices.first().waitFor();
      assert.equal(await choices.count(), 2);
      for (const choice of await choices.all()) assert.equal(await choice.isChecked(), false);
      await choices.nth(1).check();
      if (scenario === "joint-regression") await page.locator(peer).check();
    } else {
      for (const name of ["node-test", "unittest", "document"]) {
        assert.equal(await page.locator("#projectDraftChoice-" + name).isChecked(), false);
      }
      await page.locator("#projectDraftChoice-" + engine).check();
    }
    await page.locator("#projectCodeTrust").waitFor();
    const scope = await page.locator("#projectCodeScope").innerText();
    const details = go ? ["shop/checks/", "JUnit"] : ruby ? ["billing/spec/", "JSON"] : ["tests/", node ? "node --test" : engine];
    for (const value of [writeRoot, ...details]) assert.ok(scope.includes(value), scope);
    if (ruby || go) assert.match(await page.locator("#projectCodeTrust").innerText(), /联网/);
    assert.ok(await page.locator("#projectAddSubmit").isDisabled());
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    const preview = await submit("#projectValidateCode", "/host/projects/preview", 200);
    const checked = preview.codeDrafts.filter((draft) => draft.validation);
    assert.equal(checked.length, 1);
    assert.equal(checked[0].engine, engine);
    assert.equal(checked[0].validation[scenario === "broken" ? "failed" : "passed"], scenario === "joint-regression" ? 4 : 3);
    const status = scenario === "broken" ? "failed" : "passed";
    await page.locator('#projectCodeValidation[data-code-status="' + status + '"]').waitFor();
    if (scenario === "broken") {
      assert.ok(await page.locator("#projectAddSubmit").isDisabled());
      return;
    }
  } else {
    await page.locator("#projectDraftChoice-document").check();
    await page.locator("#projectValidateDraft").click();
    await page.locator("#projectDraftValidated").waitFor();
  }
  const added = await submit("#projectAddSubmit:enabled", "/host/projects", 201);
  const project = added.project.projectId;
  console.log("PASS", code ? "reviewed and activated the selected code checks" :
    "project draft, sample validation and explicit activation");

  await page.locator("#projectAddSubmit").waitFor({ state: "detached" });
  await page.waitForLoadState("networkidle");
  if (scenario === "joint") {
    // Simulate a local edit after the initial three-test profile was activated.
    await appendFile(source + "/apps/orders/tests/test_double.py",
      "\n    def test_one(self):\n        self.assertEqual(double(1), 2)\n");
    await page.locator("#consoleProjectSwitcherButton").click();
    const route = "/host/projects/refresh";
    const prior = await submit(`[data-project-refresh="${project}"]`, route, 200);
    assert.equal(prior.previousCount, 3);
    assert.deepEqual(prior.changedSources, [writeRoot]);
    await page.locator("#projectChangedTests").waitFor();
    await page.locator(peer).check();
    const check = await submit("#projectValidateCode", route, 200);
    assert.deepEqual(check.validation.changes, { added: 2, removed: 0, changedModules: 1 });
    assert.equal(check.validation.passed, 5);
    await page.locator("#projectRefreshChanges").waitFor();
    const refreshed = await submit("#projectRefreshApply:enabled", route, 200);
    assert.deepEqual(refreshed.activeSources, [writeRoot, "apps/accounts/src/"]);
    assert.equal(refreshed.applied, true);
    await page.locator("#projectRefreshApply").waitFor({ state: "detached" });
    console.log("PASS updated test files and related module enabled on the original project");
  }
  await page.goto(url({ view: "create", project }));
  await page.locator("#wizardTool-opencode").waitFor();
  assert.equal(await page.locator("#wizardSimpleDelivery").inputValue(), code ? "code" : "analysis");
  if (code) assert.equal(await page.locator("#wizardSimpleCodeMode").inputValue(), "tests");
  else assert.equal(await page.locator("#wizardSimpleCodeMode").count(), 0);
  const request = page.locator("#wizardRequirement");
  if (code) {
    const input = page.locator("#wizardSimpleCodePath");
    const examples = ruby || go ? "\ndouble(-4) → -8\ndouble(5) -> 10" : "\ndouble(5) -> 10";
    if (scenario === "ruby") {
      await request.fill("Check the limit.\ndouble(1000001) -> 2000002");
      await submit("#wizardTool-opencode", "/requirement-checks", 400);
      await page.getByText(/请检查示例格式/).first().waitFor();
      assert.equal(await page.locator("#wizardSimpleRun").count(), 0);
    }
    await request.fill("In " + target + " use multiplication for double. Check negative inputs." + examples);
    assert.equal(await input.inputValue(), writeRoot);
    await page.locator("#wizardUseCodeFile").click();
    assert.equal(await input.inputValue(), target);
    assert.equal(await page.locator("#wizardUseCodeFile").isVisible(), false);
  } else await request.fill("写一份关于登录页的分析报告。");
  await page.locator("#wizardTool-opencode").click();
  await page.locator("#wizardSimpleReview").waitFor();
  assert.doesNotMatch(await page.locator("#wizardSimpleReview").innerText(), /ANALYSISDOC|CODEUNIT/);
  if (code) {
    await page.locator("[data-simple-code]").waitFor();
    const preview = page.locator('[data-requirement-review="preview"]');
    await preview.waitFor();
    if (joint) {
      assert.equal(await preview.locator("[data-module-result]").count(), 2);
      assert.match(await preview.innerText(), /可能使用改动后的代码/);
    }
    assert.equal(await preview.locator("[data-example-result]").count(), ruby || go ? 2 : 0);
    if (!(ruby || go)) assert.match(await preview.innerText(), /单独核对|separately/);
    assert.doesNotMatch(await preview.innerText(), /requirement-checks|CODEUNIT|sha256|reviewTopic_|review[A-Z]/);
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  }
  if (code) assert.equal(await page.locator("#wizardSimpleAutoAcceptFinal").count(), 0);
  if (delegateDocument) {
    const start = page.locator("#wizardSimpleAuto"), accept = page.locator("#wizardSimpleAutoAcceptFinal");
    assert.equal(await start.isChecked(), false);
    await start.check();
    assert.equal(await accept.isChecked(), false);
    await accept.check();
    await start.uncheck();
    assert.equal(await accept.isChecked(), false);
    await start.check();
    await accept.check();
  }
  const { taskId: task } = await submit("#wizardSimpleRun:enabled", "/tasks", 201);
  for (const [kind, choice] of delegateDocument ? [] : [["CORRECTION", "CORRECT"], ["FINAL", "ACCEPT"]]) {
    if (kind === "FINAL" && ["regression", "recover", "invalid", "behavior", "joint-regression"].includes(scenario)) {
      await waitForTask(task, (q) => q.phase === "VERIFYING");
      await page.waitForLoadState("networkidle");
      await page.goto(url({ project, task, extra: { tab: "overview" } }));
      const unknown = ["recover", "invalid"].includes(scenario);
      if (scenario === "joint-regression") {
        await page.locator('[data-module-result="FAIL"]').first().waitFor();
        assert.match(await page.locator('[data-module-result="FAIL"]').first().innerText(), /accounts/);
      }
      if (scenario === "behavior") {
        const mismatch = page.locator('[data-example-result="FAIL"]');
        await mismatch.waitFor();
        assert.match(await mismatch.innerText(), /double\(-4\)/);
        assert.match(await mismatch.innerText(), /修改后不符/);
      }
      await page.getByText(unknown ? "测试结果暂时无法确认" : "改动未通过测试", { exact: true }).first().waitFor();
      assert.equal(await page.locator("#consoleUnverifiedReview").count(), unknown ? 1 : 0);
      if (unknown) {
        await page.locator("#consoleUnverifiedReview summary").click();
        assert.match(await page.locator("#consoleUnverifiedReview").innerText(), /2 \* n/);
      }
      if (scenario !== "recover") return;
      const receipt = await submit("#consoleRecheckTests:enabled", "/host/projects/recheck", 202);
      assert.equal(receipt.queued, true);
    }
    const pending = (q) => q.approvals.find((a) => a.kind === kind && a.state === "PENDING");
    const ticket = pending(await waitForTask(task, pending));
    await page.waitForLoadState("networkidle");
    await page.goto(url({ project, task, approval: ticket.approvalId, extra: { tab: "approvals" } }));
    if (kind === "FINAL" && code) {
      await page.locator('#consoleApprovals [data-requirement-review="result"]').waitFor();
    }
    await submit('#consoleApprovalChoices [data-choice="' + choice + '"]', "/decisions", 200);
  }
  const item = await waitForTask(task, (q) => q.outputReceipt);
  assert.equal(item.phase, "DONE");
  assert.deepEqual(item.approvals.map((a) => a.decidedBy), [item.creator, item.creator]);
  assert.equal(item.outputReceipt.status, "EXPORTED");
  await page.waitForLoadState("networkidle");
  await page.goto(url({ project, task, extra: { tab: "overview" } }));
  await page.locator("#consoleOutputStatus[data-result=exported]").waitFor();
  if (joint) {
    await page.locator('[data-module-result="PASS"]').first().waitFor();
    assert.equal(await page.locator('[data-module-result="PASS"]').count(), 2);
  }
  if (ruby || go) {
    await page.locator('[data-requirement-review="result"]').waitFor();
    assert.equal(await page.locator('[data-example-result="PASS"]').count(), 2);
  }
  await page.locator("#consoleOutputProof summary").click();
  assert.ok((await page.locator("#consoleOutputProof").innerText()).includes(item.outputReceipt.markerDigest));
  console.log("PASS single-user creation, both decisions and visible output receipt");
}

try {
  await run();
  await page.waitForLoadState("networkidle");
  assert.deepEqual(errors, []);
} finally {
  await browser.close();
}

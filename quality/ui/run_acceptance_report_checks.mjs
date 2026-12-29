// B-4. Playwright on the local UI fixture. All writes and the new report responses are intercepted.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { launchBrowser, openActorPage, REPO_ROOT, startFixture, urlFor } from "./lib/harness.mjs";

const { contract, requirement } = JSON.parse(readFileSync(
  `${REPO_ROOT}/contracts/acceptance/v1/samples/pagination.json`, "utf8",
));
const questions = [
  { id: "q1", text: "Does the page order match?", requiresHuman: true },
  { id: "q2", text: "Are labels legible?", requiresHuman: true },
  { id: "q3", text: "Any suggestions?", requiresHuman: false },
];
const mode = "ACCEPTANCE_V1";
const facts = {
  attemptId: "attempt-2", reportDigest: "report-2", contractDigest: "contract-1",
  candidateDigest: "candidate-2", verificationPlanDigest: "plan-2", artifactRef: "version-2",
};
const previous = { attemptNo: 1, attemptId: "attempt-1", outcome: "FAIL", state: "CLOSED" };

function projection(task, { fail = false, history = false, canDecide = true, correction = false, name } = {}) {
  const attempt = {
    ...facts, attemptNo: 2, state: "CLOSED", outcome: fail ? "FAIL" : "PASS", eligible: !fail,
    blockers: fail ? ["MISSING_EVIDENCE"] : [],
    diagnosis: { category: fail ? "MISSING_OBSERVATION" : "PASS" },
    methodTrace: [{ command: "test paging", fixture: "list@1" }],
    ...history ? previous : {},
  };
  const criteria = contract.criteria.map((spec, i) => ({
    criterionId: spec.id, objective: spec.objective, required: spec.required,
    status: fail ? i ? "UNKNOWN" : "FAIL" : "PASS", reasonCodes: [],
    checks: [{
      checkId: spec.checks[0].id, instanceId: `case-${i}`, status: fail ? i ? "UNKNOWN" : "FAIL" : "PASS",
      reasonCode: fail ? i ? "BROWSER_UNAVAILABLE" : "RESULT_MISMATCH" : "",
      observation: fail ? i ? null : { orderedIds: ["A", "B", "B", "D"] } : spec.checks[0].expected,
      baselineObservation: { reproduction: "repeated boundary row" },
      evidenceIds: [`${attempt.attemptId}:${i}`],
    }],
  }));
  attempt.checks = criteria.flatMap((row) => row.checks.map((check) => ({ ...check, criterionId: row.criterionId })));
  return {
    mode, canDecide, taskRev: Number(task.rev), contractDigest: facts.contractDigest,
    contract: { ...contract, reviewQuestions: name === "single" ? [] : questions }, attempt: correction ? null : attempt,
    criteria: criteria.map((row) => ({ ...row, checks: row.checks.map((check) => `${check.checkId}/${check.instanceId}`) })),
    history: [attempt, previous], nextCursor: "earlier", historical: history,
    remainingBudget: { toolCalls: 2, durationMs: 30000, reworks: 0, reverifies: 0 }, methodHistory: [], summary: {},
    // Historical actions must also be suppressed locally on a malformed response.
    allowedActions: fail ? ["REVERIFY"] : name === "reopen" ? ["REOPEN_FINAL"] : [],
    reopen: name === "reopen" ? { approvalId: "expired", expectedApprovalRev: 2, boundDigest: "signed" } : null,
  };
}

async function scenario(browser, state, name, verify) {
  const mobile = name === "failure";
  const { page, context, diag } = await openActorPage(browser, state, "carol", mobile
    ? { viewport: { width: 390, height: 844 }, lang: "zh", theme: "dark" } : {});
  page.setDefaultTimeout(6500);
  const { taskId, approvalId } = state.tasks.pendingQuorumZero;
  const taskPath = `/api/v1/tasks/${taskId}`;
  const approvalPath = `/api/v1/approvals/${approvalId}`;
  const reportPath = taskPath + "/acceptance";
  const decisionPath = `/api/v1/acceptance/approvals/${approvalId}/decisions`;
  const reads = [], writes = [];
  const fail = mobile || name === "reverify";
  const legacy = name === "legacy";
  const correction = name === "correction";
  try {
    const get = async (path) => {
      const response = await context.request.get(state.webUrl + path);
      assert.equal(response.status(), 200);
      return response.json();
    };
    const [task, approval] = await Promise.all([get(taskPath), get(approvalPath)]);
    if (!legacy) {
      Object.assign(task, { acceptanceMode: mode, acceptanceRequirement: requirement });
      approval.boundFacts = { ...facts };
    }
    if (fail) task.phase = "VERIFYING";
    if (name === "single") {
      task.approvalPolicy.requiredApprovals = 1;
      Object.assign(approval, { requiredApprovals: 1, approvalsRemaining: 1 });
    }
    if (name === "stale") approval.boundFacts.reportDigest = "stale";
    if (correction) {
      task.phase = "WAITING_DECISION";
      Object.assign(approval, { kind: "CORRECTION", choices: ["CORRECT", "CANCEL"], boundFacts: {} });
    }
    task.approvals = fail ? [] : [approval];
    const opts = { name, fail, canDecide: name !== "readOnly", correction };
    await page.route("**/api/v1/**", async (route) => {
      const req = route.request();
      const { pathname: path, searchParams } = new URL(req.url());
      if (req.method() !== "GET") {
        writes.push({ path, key: req.headers()["idempotency-key"], body: req.postDataJSON() });
        if (name === "failure" || name === "uncertain") return route.abort("connectionreset");
        if (path === reportPath + "/actions") {
          task.rev = String(Number(task.rev) + 1);
          if (name === "reopen") return route.fulfill({ status: 202, json: { approvalId: "new" } });
          return route.fulfill({ status: 202, json: { actionId: "a", commandId: "c", rev: task.rev } });
        }
        if (path === decisionPath || path === approvalPath + "/decisions") {
          const vote = { actor: state.actors.carol.subject, choice: writes[0].body.choice };
          if (name === "single") {
            task.phase = "DONE";
            task.rev = String(Number(task.rev) + 1);
            Object.assign(approval, {
              state: "DECIDED", decisionCount: 1, decisions: [vote], approvalsRemaining: 0, approvalRev: "2",
              taskRev: task.rev, choice: vote.choice, executable: false,
            });
            return route.fulfill({ json: { approvalState: "DECIDED", taskPhase: "DONE", taskRev: task.rev } });
          }
          Object.assign(approval, { decisionCount: 1, decisions: [vote], approvalsRemaining: 1, approvalRev: "2" });
          return route.fulfill({ json: {
            approvalState: "PENDING", decisionCount: 1, requiredApprovals: 2, approvalsRemaining: 1,
          } });
        }
        return route.abort();
      }
      reads.push(path);
      if (path === taskPath) return route.fulfill({ json: task });
      if (path === approvalPath) return route.fulfill({ json: approval });
      if (path === reportPath) {
        if (searchParams.get("cursor") === "earlier") return route.fulfill({ json: {
          history: [{ attemptId: "void", attemptNo: 0, state: "VOID" }], nextCursor: null,
        } });
        const history = searchParams.get("attemptId") === previous.attemptId;
        return route.fulfill({ json: projection(task, { ...opts, history }) });
      }
      if (path.startsWith(reportPath + "/evidence/")) {
        if (decodeURIComponent(path).endsWith(":1")) return route.fulfill({ status: 410, json: { code: "EXPIRED" } });
        return route.fulfill({ json: {
          kind: "browserTrace", digest: "trace-1", availability: "LOCAL_ONLY",
          redaction: "REDACTED", preview: "<img src=x> trace summary",
        } });
      }
      return route.continue();
    });
    await page.goto(urlFor(state, {
      project: state.populatedProject, task: taskId, approval: fail || name === "reopen" ? "" : approvalId,
      lang: mobile ? "zh" : "en", legacy: name === "legacyBound", extra: { tab: fail || name === "reopen" ? "overview" : "approvals" },
    }));
    await verify({ page, task, approval, writes, reads, reportPath, decisionPath, approvalPath });
    assert.deepEqual(diag.pageErrors, []);
    assert(writes.every((write) => write.key));
    console.log("PASS", name, writes.length, "write(s)");
  } catch (error) {
    if (diag.pageErrors.length) console.error(diag.pageErrors);
    throw error;
  } finally {
    await context.close();
  }
}

async function failure({ page, task, writes, reads, reportPath }) {
  await page.locator("#consoleAcceptanceSummary button").click();
  const report = page.locator("#consoleAcceptanceReport");
  await report.locator('[data-result="FAIL"]').waitFor();
  await report.locator('[data-result="UNKNOWN"]').waitFor();
  for (const label of ["必验通过 0/2", "请先补齐缺少的观察", "工具 2 次", "浏览器不可用", "repeated boundary row", "RESULT_MISMATCH"]) {
    assert((await report.innerText()).includes(label), label);
  }
  await report.getByText("查看证据 attempt-2:0", { exact: true }).click();
  await report.getByText("<img src=x> trace summary", { exact: true }).waitFor();
  assert.equal(await report.locator("img").count(), 0);
  await report.getByText("查看证据 attempt-2:1", { exact: true }).click();
  await report.getByText("证据已过保留期。").waitFor();
  assert(await report.evaluate((box) => box.scrollWidth <= box.clientWidth + 1));
  await report.getByRole("button", { name: "加载更早的记录" }).click();
  await report.getByText("第 0 次验证 · 未完成验证").waitFor();
  await report.locator('[data-attempt-id="attempt-1"]').click();
  await report.getByText(/历史报告 · 只读/).waitFor();
  assert.equal(await report.locator("#consoleReverify").count(), 0);
  await report.getByRole("button", { name: "返回最新报告" }).click();
  await page.locator("#consoleReverifyReason").fill("浏览器已恢复");
  const before = reads.filter((path) => path === reportPath).length;
  const refresh = page.waitForResponse((r) => new URL(r.url()).pathname === reportPath);
  await page.locator("#consoleReverify").evaluate((button) => { button.click(); button.click(); });
  await refresh;
  await report.getByText(/正在核对结果/).waitFor();
  assert(reads.filter((path) => path === reportPath).length > before);
  assert.equal(await report.locator("#consoleReverify").count(), 0);
  assert.equal(writes.length, 1);
  assert.equal(writes[0].path, reportPath + "/actions");
  assert.deepEqual(writes[0].body, {
    action: "REVERIFY", attemptId: facts.attemptId, expectedTaskRev: Number(task.rev),
    contractDigest: facts.contractDigest, reason: "浏览器已恢复",
  });
}

async function decisionTest(name, { page, writes, task, approval, reads, decisionPath, approvalPath, reportPath }) {
  const button = (choice) => page.locator(`#consoleApprovalChoices [data-choice="${choice}"]`);
  const legacy = name === "legacy";
  const correction = name === "correction";
  const choice = correction ? "CORRECT" : name === "return" ? "RETURN" : "ACCEPT";
  if (name === "legacyBound") {
    const link = page.locator("#approvalCard .choices a");
    await link.waitFor();
    assert.equal(await page.locator("#approvalCard .choices button").count(), 0);
    await link.click();
    await button("ACCEPT").waitFor();
    assert(await button("ACCEPT").isDisabled());
    assert.equal(writes.length, 0);
    return;
  }
  if (name === "stale" || name === "readOnly") {
    const expected = name === "stale" ? /no longer matches/ : /read-only access/;
    await page.locator("#consoleApprovalDetail").getByText(expected).waitFor();
    assert.equal(await button("ACCEPT").count(), 0);
    assert.equal(writes.length, 0);
    return;
  }
  await button(choice).waitFor();
  const expected = {
    choice, expectedTaskRev: legacy ? task.rev : Number(task.rev),
    expectedApprovalRev: legacy ? approval.approvalRev : Number(approval.approvalRev), boundDigest: approval.boundDigest,
  };
  if (name === "single") {
    const bindings = { attemptId: facts.attemptId, contractDigest: facts.contractDigest, reportDigest: facts.reportDigest };
    Object.assign(expected, bindings);
    assert(await button(choice).isEnabled());
    await page.locator("#consoleApprovalDetail .ac-report-link button").click();
    await page.locator('[data-attempt-id="attempt-1"]').click();
    await page.locator("#consoleAcceptanceReport").getByText(/Historical report/).waitFor();
    await page.locator('[role="tab"][data-tab="approvals"]').click();
    assert.equal(await button(choice).count(), 0);
    await page.locator("#consoleApprovalDetail .ac-report-link button").click();
    await page.getByRole("button", { name: "Return to the latest report" }).click();
    await page.getByRole("button", { name: "Review and sign" }).click();
  } else if (!legacy && !correction) {
    const answer = (index, value) => page.locator(
      `#consoleAcceptanceQuestions input[name="acceptance-review-${index}"][value="${value}"]`,
    ).check();
    assert(await button("ACCEPT").isDisabled());
    await answer(0, true);
    assert(await button("ACCEPT").isDisabled());
    await answer(1, false);
    assert(await button("ACCEPT").isDisabled());
    if (choice === "ACCEPT") await answer(1, true);
    assert(await button(choice).isEnabled());
    Object.assign(expected, {
      attemptId: facts.attemptId, contractDigest: facts.contractDigest, reportDigest: facts.reportDigest,
      reviewAnswers: [{ id: "q1", answer: true }, { id: "q2", answer: choice === "ACCEPT" }],
    });
  }
  assert.equal(writes.length, 0);
  await button(choice).click();
  if (choice === "RETURN") {
    expected.reason = "Please fix the labels.";
    await page.locator("#consoleConfirmReason").fill(expected.reason);
    await page.locator("#consoleConfirmSubmit").click();
  }
  if (name === "uncertain") {
    await page.locator("#consoleDecisionError").getByText(/Checking the result/).waitFor();
    assert.equal(await button(choice).count(), 0);
  } else {
    const partial = name !== "single";
    await page.locator(`#consoleDecisionNotice[data-partial="${partial}"]`).waitFor();
    assert.equal(await button(choice).count(), 0);
  }
  assert.equal(writes.length, 1);
  assert.equal(writes[0].path, legacy ? approvalPath + "/decisions" : decisionPath);
  assert.deepEqual(writes[0].body, expected);
  if (legacy) assert(!reads.includes(reportPath));
}

const fixture = await startFixture();
try {
  const { state } = fixture;
  assert(state.devOnly && new URL(state.webUrl).hostname === "127.0.0.1");
  const { browser } = await launchBrowser();
  try {
    await scenario(browser, state, "failure", failure);
    await scenario(browser, state, "reverify", async ({ page, writes }) => {
      await page.locator("#consoleAcceptanceSummary button").click();
      await page.locator("#consoleReverifyReason").fill("Environment restored");
      await page.locator("#consoleReverify").click();
      await page.getByText(/Request received/).waitFor();
      assert.equal(writes.length, 1);
    });
    await scenario(browser, state, "reopen", async ({ page, writes }) => {
      await page.locator("#consoleAcceptanceSummary button").click();
      await page.locator("#consoleReverifyReason").fill("Expired after one vote");
      await page.getByRole("button", { name: "Reopen final review" }).click();
      await page.getByText(/New approval created/).waitFor();
      assert.equal(writes.length, 1);
      assert.equal(writes[0].body.action, "REOPEN_FINAL");
      assert.equal(writes[0].body.expectedApprovalRev, 2);
      assert.equal(writes[0].body.approvalId, "expired");
    });
    for (const name of ["final", "single", "return", "uncertain", "stale", "readOnly", "correction", "legacyBound", "legacy"]) {
      await scenario(browser, state, name, (context) => decisionTest(name, context));
    }
  } finally {
    await browser.close();
  }
} finally {
  await fixture.stop();
}

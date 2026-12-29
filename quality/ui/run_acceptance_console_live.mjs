// Run with python -m quality.acceptance.console_live. Observe the actual proxy without routing requests.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { isDeepStrictEqual } from "node:util";
import { launchBrowser, openActorPage, urlFor } from "./lib/harness.mjs";

const state = JSON.parse(readFileSync(0, "utf8"));
assert(/^http:\/\/127\.0\.0\.1:\d+$/.test(state.webUrl));
const { task, approval, decision } = state;
const base = state.webUrl + "/api/v1/";
const reportUrl = base + "tasks/" + encodeURIComponent(task) + "/acceptance";
const decisionUrl = base + "acceptance/approvals/" + encodeURIComponent(approval) + "/decisions";
const { browser } = await launchBrowser({
  extraArgs: ["--no-proxy-server", "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"],
});
try {
  const { context, page, diag } = await openActorPage(browser, state, "signer", { lang: "zh" });
  page.setDefaultTimeout(10000);
  const writes = () => diag.requests.filter((r) => r.method !== "GET");
  try {
    const [loaded] = await Promise.all([
      page.waitForResponse(reportUrl),
      page.goto(urlFor(state, { project: "P9", task, approval, lang: "zh", extra: { tab: "approvals" } })),
    ]);
    assert.equal(loaded.status(), 200);
    const { attempt, canDecide, historical } = await loaded.json();
    assert(canDecide && !historical && attempt.eligible && attempt.outcome === "PASS");
    assert.equal(attempt.reportDigest, decision.reportDigest);
    await page.locator("#consoleApprovalDetail .ac-report-link button").click();
    const report = page.locator("#consoleAcceptanceReport");
    const required = attempt.criteria.filter((item) => item.required);
    assert(required.length > 0);
    await report.getByText(`必验通过 ${required.length}/${required.length}`, { exact: false }).waitFor();

    const evidenceId = attempt.checks.flatMap((item) => item.evidenceIds ?? [])[0];
    const evidence = attempt.evidence.find((item) => item.evidenceId === evidenceId);
    assert(evidence?.preview && evidence.digest);
    const label = page.getByText(`查看证据 ${evidenceId}`, { exact: true });
    const row = report.locator('article[data-result="PASS"] > details').filter({ has: label }).first();
    await row.locator(":scope > summary").click();
    const preview = row.locator("details").filter({ has: label }).first();
    const [response] = await Promise.all([
      page.waitForResponse(reportUrl + "/evidence/" + encodeURIComponent(evidenceId)),
      preview.locator("summary").click(),
    ]);
    assert.equal(response.status(), 200);
    const proof = await response.json();
    assert.equal(proof.digest, evidence.digest);
    assert(proof.preview === evidence.preview);
    await preview.getByText(proof.digest, { exact: true }).waitFor();
    const rendered = preview.locator('[role="status"] > pre');
    await rendered.waitFor();
    assert(await rendered.textContent() === proof.preview);

    await report.getByRole("button", { name: "查看审批并签收" }).click();
    assert.equal(writes().length, 0);
    const accept = page.locator('#consoleApprovalChoices [data-choice="ACCEPT"]');
    const [signed] = await Promise.all([page.waitForResponse(decisionUrl), accept.click()]);
    assert.equal(signed.status(), 200);
    assert(signed.request().headers()["idempotency-key"]);
    assert(isDeepStrictEqual(signed.request().postDataJSON(), decision), "signature bindings differ");
    assert.equal((await signed.json()).taskPhase, "DONE");
    await page.locator('#consoleDecisionNotice[data-partial="false"]').filter({ hasText: "已完成" }).waitFor();
    assert.equal(await accept.count(), 0);
    assert.equal(writes().length, 1);
    assert(writes()[0].method === "POST" && writes()[0].url === decisionUrl);
    assert(diag.requests.every((r) => new URL(r.url).origin === state.webUrl));
    assert.equal(diag.pageErrors.length, 0);
    assert.deepEqual(diag.httpErrors.map((r) => r.status), []);
    console.log("PASS browser → report → evidence preview → one FINAL decision");
  } finally {
    await context.close();
  }
} finally {
  await browser.close();
}

// Run with python -m quality.acceptance.live. All requests reach local services.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { launchBrowser, openActorPage, urlFor } from "./lib/harness.mjs";

const state = JSON.parse(readFileSync(0, "utf8"));
assert.match(state.webUrl, /^http:\/\/127\.0\.0\.1:\d+$/);
state.fixedNow = new Date().toISOString();
state.actors = { carol: { headers: {
  "X-Authenticated-Subject": "carol", "X-Authenticated-Projects": "P9",
} } };
const { browser } = await launchBrowser();
try {
  const { context, page, diag } = await openActorPage(browser, state, "carol", { lang: "zh" });
  page.setDefaultTimeout(9000);
  try {
    await page.goto(urlFor(state, { view: "create", project: "P9", lang: "zh" }));
    await page.locator("#wizardAcceptancePreview").waitFor();
    await page.locator("#wizardRequirement").fill(state.requirement);
    const first = page.waitForResponse("**/api/v1/acceptance/preview");
    await page.locator("#wizardAcceptancePreview").click();
    assert.equal((await (await first).json()).previewState, "EXPLORING");
    await page.locator('[data-preview-state="READY"]').waitFor();
    const submitted = page.waitForResponse("**/api/v1/acceptance/tasks");
    await page.locator("#wizardAcceptanceCreate").click();
    const response = await submitted;
    const result = await response.json();
    assert.equal(response.status(), 201, result.message);
    assert.equal(result.mode, "ACCEPTANCE_V1");
    await page.waitForURL((url) => url.searchParams.get("task") === result.taskId);
    assert.deepEqual(diag.pageErrors, []);
    assert(!diag.requests.some((r) => r.method === "POST" && r.url.endsWith("/api/v1/tasks")));
    console.log("PASS browser → web proxy → preview → node facts → READY → confirmed creation");
  } catch (error) {
    console.error(diag.httpErrors.slice(-5), diag.pageErrors, (await page.locator("body").innerText()).slice(0, 560));
    throw error;
  } finally {
    await context.close();
  }
} finally {
  await browser.close();
}

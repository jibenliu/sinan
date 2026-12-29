// Temporary local service, deterministic planner and version responses, no model calls.
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { launchBrowser, openActorPage, startFixture, urlFor, REPO_ROOT } from "./lib/harness.mjs";

const draft = JSON.parse(execFileSync("python3", ["-B", "-c", `
import json
from clients.web.goal_draft import build_compiler_response
text = "Update the login button in web/index.html."
print(json.dumps(build_compiler_response(text, "codex", {
    "instruction": text, "allowPaths": ["web/index.html"], "denyPaths": [],
    "acceptanceRefs": ["AC01"], "assumptions": [],
})))
`], { cwd: REPO_ROOT, encoding: "utf8" }));

async function check(browser, state, lang) {
  const { context, page, diag } = await openActorPage(browser, state, "carol", {
    lang, viewport: { width: 390, height: 844 },
  });
  page.setDefaultTimeout(6500);
  const submitted = [], reads = [];
  const source = {
    nodeId: "original", projectId: "P9", sessionId: "iter-login", branch: "sinan/iter-login",
    state: "ACTIVE", activeTaskId: null, latestTaskId: "task-1", latestTaskState: "ACCEPTED",
    baseCommit: "b".repeat(40), headCommit: "a".repeat(40), updatedAt: "2026-12-31T08:10:00Z",
  };
  let current = source;
  await page.route("**/api/v1/**", async (route) => {
    const request = route.request();
    const { pathname, searchParams } = new URL(request.url());
    if (pathname.endsWith("/nodes")) {
      return route.fulfill({ json: { nodes: [{
        nodeId: "original", online: true, environment: { harness: "codex" }, capabilityRef: "K1",
        workspace: { supportsDevelopmentSessions: true, supportsSessionVersion: true },
        acceptanceChecks: [{ acceptanceId: "AC01", summary: "Login button", paths: ["web/index.html"] }],
      }] } });
    }
    if (pathname.endsWith("/goal-drafts")) return route.fulfill({ json: draft });
    if (pathname.endsWith("/development-sessions/earlier")) {
      return route.fulfill({ json: { ...source, sessionId: "earlier", branch: "sinan/earlier" } });
    }
    if (pathname.endsWith("/development-sessions")) {
      reads.push(searchParams.get("nodeId"));
      return route.fulfill({ json: { hasMore: true, items: [
        current,
        { ...source, sessionId: "sess-1", branch: "sinan/sess-1" },
        { ...source, sessionId: "sess-2", branch: "sinan/sess-2" },
        { ...source, sessionId: "other", nodeId: "other" },
        { ...source, sessionId: "sync", state: "NEEDS_SYNC" },
        { ...source, sessionId: "busy", activeTaskId: "task-3" },
      ] } });
    }
    if (pathname.endsWith("/tasks") && request.method() === "POST") {
      submitted.push(request.postDataJSON());
      current = { ...source, latestTaskId: "task-4", headCommit: "c".repeat(40) };
      return route.fulfill({ status: 409, json: { code: "DEVELOPMENT_SESSION_VERSION_MISMATCH" } });
    }
    return route.continue();
  });
  try {
    await page.goto(urlFor(state, { view: "create", project: "P9", lang }));
    await page.locator("#wizardRequirement").fill("Update the login button in web/index.html.");
    await page.locator("#wizardAgentDraftCodex").click();
    const picker = page.locator("#wizardSimpleDevelopmentSessionSelect");
    const start = page.locator("#wizardSimpleRun");
    const detail = page.locator("[data-simple-session]");
    await picker.waitFor();
    assert.equal(await picker.inputValue(), "");
    const generated = await picker.locator("option[value^='sess-']").allTextContents();
    assert.equal(new Set(generated).size, 2);
    assert.ok(generated.every((label) => label.includes("2026-12-31") && !label.includes("sess-")));
    assert.doesNotMatch(await picker.innerText(), /task-1|aaaaaaaa/);
    assert.equal(await picker.locator("option[value='other']").count(), 0);
    assert.equal(await picker.locator("option:disabled").count(), 2);
    await page.locator("#wizardSimpleDevelopmentSession summary").click();
    await page.locator("#wizardSessionLookup").fill("earlier");
    await page.locator("[data-action='wizard-lookup-session']").click();
    await picker.locator("option[value='earlier']").waitFor({ state: "attached" });
    assert.ok(await start.isDisabled());
    await picker.selectOption("earlier");
    const expand = page.locator("#wizardSessionDetails summary");
    assert.ok(await detail.isHidden());
    await expand.click();
    assert.ok((await detail.innerText()).includes("sinan/earlier"));
    await picker.selectOption(source.sessionId);
    assert.ok(await detail.isHidden());
    const previous = page.locator("[data-previous-task]");
    const previousUrl = new URL(await previous.getAttribute("href"), page.url());
    assert.equal(previousUrl.searchParams.get("project"), "P9");
    assert.equal(previousUrl.searchParams.get("task"), "task-1");
    await expand.click();
    const summary = await detail.innerText();
    for (const value of ["original", "sinan/iter-login", "task-1", "a".repeat(12), "b".repeat(12)]) {
      assert.ok(summary.includes(value), summary);
    }
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    await start.click();
    await page.locator("[data-simple-create-error]").waitFor();
    await picker.locator("option[value='iter-login']").waitFor({ state: "attached" });
    assert.equal(await previous.count(), 0);
    assert.deepEqual(reads, ["original", "original"]);
    assert.equal(submitted.length, 1);
    assert.equal(submitted[0].developmentSession, source.sessionId);
    assert.deepEqual(submitted[0].expectedSessionVersion, {
      latestTaskId: "task-1", baseCommit: source.baseCommit, headCommit: source.headCommit,
    });
    assert.ok(await start.isDisabled());
    await picker.selectOption(source.sessionId);
    await expand.click();
    assert.ok((await detail.innerText()).includes("task-4"));
    assert.ok(await start.isEnabled());
    await picker.selectOption("");
    assert.equal(await detail.count(), 0);
    assert.equal(await previous.count(), 0);
    assert.ok(await start.isEnabled());
    assert.deepEqual(diag.pageErrors, []);
    assert.equal(submitted.length, 1);
    console.log("PASS", lang, "version selection, conflict, explicit reselect and separate start");
  } finally {
    await context.close();
  }
}

assert(!process.env.AC_UI_STATE_FILE, "use a fresh local fixture");
const fixture = await startFixture();
try {
  const { browser } = await launchBrowser();
  try {
    for (const lang of ["zh", "en"]) await check(browser, fixture.state, lang);
  } finally {
    await browser.close();
  }
} finally {
  await fixture.stop();
}

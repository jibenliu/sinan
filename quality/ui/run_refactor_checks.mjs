// Regression of the current creation flow on the isolated UI fixture.
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import {
  launchBrowser,
  openActorPage,
  REPO_ROOT,
  startFixture,
  urlFor,
  waitForLegacy,
} from "./lib/harness.mjs";

const requirement = "Update web/index.html. Do not modify ac/store.py. Verify AC01.";
// Use the real local normalizer with a deterministic draft. No model or CLI runs.
const draft = JSON.parse(execFileSync("python3", ["-c", `
import json, sys
from clients.web.goal_draft import build_compiler_response
text = sys.argv[1]
print(json.dumps(build_compiler_response(text, "codex", {
    "instruction": text,
    "allowPaths": ["web/index.html"],
    "denyPaths": ["ac/store.py"],
    "acceptanceRefs": ["AC01"],
    "assumptions": [],
}, generated_at="2026-12-22T09:00:00Z")))
`, requirement], { cwd: REPO_ROOT, encoding: "utf8" }));

async function checkCreation(browser, state, retry) {
  const { context, page, diag } = await openActorPage(browser, state, "carol");
  page.setDefaultTimeout(7000);
  const writes = [];
  page.on("request", (req) => {
    const path = new URL(req.url()).pathname;
    if (req.method() === "GET" || !path.startsWith("/api/")) return;
    writes.push({
      path,
      method: req.method(),
      key: req.headers()["idempotency-key"],
      body: req.postDataJSON(),
    });
  });
  await page.route("**/api/v1/goal-drafts", (route) => route.fulfill({ json: draft }));
  try {
    await page.goto(urlFor(state, { view: "create", project: "P9", lang: "en" }));
    const input = page.locator("#wizardRequirement");
    await input.fill(requirement);
    await page.locator("#wizardSwitchAdvanced").click();
    assert.equal(await input.inputValue(), requirement);
    await page.locator('[data-action="wizard-switch-simple"]').click();
    assert.equal(await input.inputValue(), requirement);
    await page.locator("#wizardAgentDraftCodex").click();
    await page.locator("#wizardSimpleAuto").uncheck();
    await page.locator("#wizardSimpleRun:enabled").waitFor();
    let hiddenTaskId;
    if (retry) {
      let attempt = 0;
      await page.route("**/api/v1/tasks", async (route) => {
        if (route.request().method() !== "POST") return route.continue();
        attempt++;
        if (attempt === 1) {
          return route.fulfill({ status: 409, json: { code: "REV_CONFLICT", message: "stale" } });
        }
        if (attempt === 2) {
          // The write succeeds at the coordinator but its reply is lost.
          const reply = await route.fetch();
          assert.equal(reply.status(), 201);
          hiddenTaskId = (await reply.json()).taskId;
          return route.abort("connectionreset");
        }
        return route.continue();
      });
      for (const count of [1, 2]) {
        const failed = page.waitForEvent(count === 1 ? "requestfinished" : "requestfailed", {
          predicate: (req) => req.method() === "POST" && req.url().endsWith("/api/v1/tasks"),
        });
        await page.locator("#wizardSimpleRun:enabled").click();
        await failed;
        await page.locator("[data-simple-create-error]").waitFor();
        await page.locator("#wizardSimpleRun:enabled").waitFor();
        assert.equal(writes.length, count + 1);
        assert.equal(writes.at(-1).key, writes[1].key);
        assert.deepEqual(writes.at(-1).body, writes[1].body);
      }
    }
    const created = page.waitForResponse((res) =>
      new URL(res.url()).pathname === "/api/v1/tasks" && res.request().method() === "POST"
    );
    await page.locator("#wizardSimpleRun").evaluate((button) => {
      button.click();
      button.click();
    });
    const response = await created;
    const task = await response.json();
    assert.equal(response.status(), 201, JSON.stringify(task));
    await page.waitForURL((url) => url.searchParams.get("task") === task.taskId);
    if (retry) {
      assert.equal(task.taskId, hiddenTaskId);
      assert.deepEqual(writes[3], writes[1]);
    }
    assert.deepEqual(writes.map(({ method, path }) => [method, path]), [
      ["POST", "/api/v1/goal-drafts"],
      ...Array(retry ? 3 : 1).fill(["POST", "/api/v1/tasks"]),
    ]);
    const { key, body } = writes[1];
    assert(key && body.clientTaskId);
    assert.equal(body.nodeId, "N10");
    assert.equal(body.projectId, "P9");
    assert.deepEqual(body.goal.acceptanceRefs, ["AC01"]);
    assert.equal(task.phase, "QUEUED");
    assert(writes[0].body.harness === "codex");
    assert.equal(writes[0].body.requirement, requirement);
    await page.goto(urlFor(state, { legacy: true, project: "P9", lang: "en" }));
    await waitForLegacy(page);
    assert.equal(writes.length, retry ? 4 : 2);
    assert.deepEqual(diag.pageErrors, []);
    console.log("PASS", retry ? "409 + lost response" : "double click", task.phase, body.nodeId, body.goal.acceptanceRefs, "one creation, legacy loaded");
  } catch (error) {
    console.error("Creation failed", { retry });
    console.error(diag.pageErrors, writes.map((w) => w.path));
    throw error;
  } finally {
    await context.close();
  }
}

async function checkOfflineUpgrade(browser, state) {
  const context = await browser.newContext({
    extraHTTPHeaders: state.actors.carol.headers,
    serviceWorkers: "allow",
  });
  try {
    const page = await context.newPage();
    page.setDefaultTimeout(15000);
    const url = urlFor(state, { project: "P9", lang: "en" });
    // Seed old storage before the application has a chance to register its worker.
    await page.goto(new URL("/styles.css", url).href);
    await page.evaluate(async () => {
      const old = await caches.open("ac-web-shell-v3");
      await old.put("/app.js", new Response("stale"));
      await caches.open("unrelated-cache");
    });
    await page.goto(url);
    await page.waitForFunction(() => navigator.serviceWorker.controller !== null);
    const { names, paths } = await page.evaluate(async () => {
      const names = await caches.keys();
      const shell = await caches.open("ac-web-shell-v4");
      return { names, paths: (await shell.keys()).map((r) => new URL(r.url).pathname) };
    });
    assert.deepEqual(names.sort(), ["ac-web-shell-v4", "unrelated-cache"]);
    assert(!paths.some((path) => path.startsWith("/api/") || path === "/identity"));
    const scripts = paths.filter((path) => path.endsWith(".js"));
    assert(scripts.includes("/console/main.js") && scripts.includes("/app.js"));
    await context.setOffline(true);
    const fromWorker = new Set();
    page.on("response", (response) => {
      if (response.fromServiceWorker() && response.ok()) {
        fromWorker.add(new URL(response.url()).pathname);
      }
    });
    const shell = await page.reload({ waitUntil: "load" });
    assert(shell && shell.fromServiceWorker());
    for (const path of scripts) assert(fromWorker.has(path), "missing offline script " + path);
    assert(await page.evaluate(() => Boolean(globalThis.ACBridge)));
    console.log("PASS v3 to v4 upgrade and offline reload", scripts.length, "scripts");
  } finally {
    await context.close();
  }
}

assert(!process.env.AC_UI_STATE_FILE, "this write test requires a new, local fixture");
const fixture = await startFixture();
try {
  const { browser } = await launchBrowser();
  try {
    await checkCreation(browser, fixture.state, false);
    await checkCreation(browser, fixture.state, true);
    await checkOfflineUpgrade(browser, fixture.state);
  } finally {
    await browser.close();
  }
} finally {
  await fixture.stop();
}

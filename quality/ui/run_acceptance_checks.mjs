// A-5. Run with node quality/ui/run_acceptance_checks.mjs on a fresh local fixture.
// The coordinator responses for new routes are A-1 messages. No external draft or task writes.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createSimpleAutoAdvance } from "../../clients/web/console/actions/auto.js";
import { launchBrowser, openActorPage, REPO_ROOT, startFixture, urlFor } from "./lib/harness.mjs";

function sample(name) {
  return JSON.parse(readFileSync(`${REPO_ROOT}/contracts/acceptance/v1/${name}.json`, "utf8"));
}

const { requirement } = sample("samples/paid-export");
const creation = sample("messages/create");
const { mode, capabilityRef, sopRef, goal, requirementRef } = creation.request;
const ready = {
  ...sample("messages/preview").response, requirementRef, goal,
  creationDefaults: { mode, capabilityRef, sopRef },
};
const planOnly = sample("messages/plan-only").response;

async function checkBrowser(browser, state, recover) {
  const { page, context, diag } = await openActorPage(browser, state, "carol", recover ? {
    viewport: { width: 390, height: 844 }, lang: "zh", theme: "dark",
  } : {});
  page.setDefaultTimeout(8000);
  const tasks = [];
  const previews = [];
  const unexpected = [];
  const capabilities = {
    mode: recover ? "OPTIONAL" : "REQUIRED", catalogVersion: ready.contract.catalogVersion,
    availableActions: ready.effectivePolicy.allowedActions, canExplore: true,
  };
  const nodes = [
    { nodeId: "N1", online: true, harness: "codex" },
    ...["N3", "N4"].map((nodeId) => ({
      nodeId, online: true, environment: { harness: "codex" }, acceptanceCapabilities: capabilities,
    })),
  ];
  const { taskId } = state.tasks.queued;
  let lookup = 0;
  let respond = () => ready;
  await page.route("**/api/v1/**", async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const path = url.pathname;
    if (request.method() === "GET") {
      if (path === "/api/v1/projects/P9/nodes") return route.fulfill({ json: { nodes } });
      if (tasks.length && path === "/api/v1/tasks" && url.searchParams.has("creator")) {
        lookup++;
        const item = {
          taskId, projectId: "P9", creator: state.actors.carol.subject,
          clientTaskId: tasks.at(-1).body.clientTaskId,
        };
        return route.fulfill({ json: { items: recover ? [item] : [] } });
      }
      if (tasks.length && path === `/api/v1/tasks/${taskId}`) {
        const original = await route.fetch();
        return route.fulfill({ json: { ...await original.json(), acceptanceMode: "ACCEPTANCE_V1" } });
      }
      return route.continue();
    }
    if (path === "/api/v1/acceptance/preview") {
      const body = request.postDataJSON();
      previews.push(body);
      return route.fulfill({ json: await respond(body) });
    }
    if (path === "/api/v1/acceptance/tasks") {
      tasks.push({ key: request.headers()["idempotency-key"], body: request.postDataJSON() });
      if (!recover && tasks.length === 1) {
        return route.fulfill({ status: 409, json: { code: "PREVIEW_STALE", message: "catalog changed" } });
      }
      if (tasks.length === (recover ? 1 : 2)) return route.abort("connectionreset");
      return route.fulfill({ status: 201, json: { ...creation.response, taskId } });
    }
    unexpected.push(path);
    return route.abort();
  });

  const input = page.locator("#wizardRequirement");
  const preview = page.locator("#wizardAcceptancePreview");
  const result = page.locator("#wizardAcceptanceResult");
  const create = page.locator("#wizardAcceptanceCreate");
  const expectState = (value) => page.locator(`[data-preview-state="${value}"]`).waitFor();
  try {
    await page.goto(urlFor(state, { view: "create", project: "P9", lang: recover ? "zh" : "en" }));
    await preview.waitFor();
    await input.fill(requirement);
    if (recover) {
      await page.locator("#wizardSwitchAdvanced").click();
      assert.equal(await input.inputValue(), requirement);
      await page.locator("#wizardSwitchSimple").click();
      assert.equal(await input.inputValue(), requirement);
      await page.locator("#wizardAcceptanceTemplate").selectOption({ index: 1 });
      assert((await input.inputValue()).startsWith(requirement + "\n"));
      await input.fill(requirement);
    } else {
      assert.equal(await page.locator("#wizardSwitchAdvanced, #wizardSimpleAuto, #wizardAgentDraftCodex").count(), 0);
      assert(await page.locator("#wizardAcceptanceTemplate option").count() > 1);
      await input.fill("导出订单");
      respond = ({ contextRef }) => contextRef ? {
        previewState: "NEEDS_INPUT", canCreate: false, contextRef, projectFacts: ready.projectFacts,
        unresolved: [{ question: "本页还是全部页面？", factRefs: ["paid-export.facts@1"] }],
      } : { previewState: "EXPLORING", contextRef: ready.contextRef, canCreate: false };
      await preview.click();
      await expectState("EXPLORING");
      assert.equal(await create.count(), 0);
      await expectState("NEEDS_INPUT");
      assert.match(await result.innerText(), /本页还是全部页面/);
      assert.equal(previews.length, 2);
      assert.deepEqual(previews[1], { ...previews[0], contextRef: ready.contextRef });
      await input.fill(requirement);
      respond = () => planOnly;
      await preview.click();
      await expectState("PLAN_ONLY");
      assert.match(await result.innerText(), /file.parseCsv@1/);
      assert.match(await result.innerText(), /CAPABILITY_UNAVAILABLE/);
      assert.equal(await create.count(), 0);
      // Manual proposals are validated through a fresh preview. A late response
      // for the previous node cannot restore its stale confirmation button.
      await page.locator('[data-action="wizard-acceptance-manual"]').click();
      await page.locator('[data-action="wizard-acceptance-copy"]').click();
      const criteria = page.locator("#wizardAcceptanceCriteria");
      assert.deepEqual(JSON.parse(await criteria.inputValue()), ready.contract.criteria);
      const { promise, resolve } = Promise.withResolvers();
      respond = () => promise;
      const started = page.waitForRequest("**/api/v1/acceptance/preview");
      const finished = page.waitForResponse("**/api/v1/acceptance/preview");
      await preview.click();
      await started;
      await page.locator("#wizardAcceptanceNode").selectOption("N4");
      resolve(ready);
      await finished;
      assert.deepEqual(previews.at(-1).criteria, planOnly.contract.criteria);
      assert.deepEqual(previews.at(-1).methodProposal, planOnly.methodProposal);
      assert.equal(await create.count(), 0);
      await criteria.fill("{");
      await preview.click();
      await result.getByRole("alert").waitFor();
      assert.equal(previews.length, 4);
      await criteria.fill("");
      await page.locator("#wizardAcceptanceMethod").fill("");
      await page.locator('[data-action="wizard-acceptance-manual"]').click();
      respond = () => ready;
      await preview.click();
      await create.waitFor();
      assert.equal(previews.at(-1).nodeId, "N4");
      await page.locator("#wizardAcceptanceNode").selectOption("N3");
      assert.equal(await create.count(), 0);
      await preview.click();
      await create.waitFor();
      await input.fill(requirement + " 保持原顺序。");
      assert.equal(await create.count(), 0);
      await input.fill(requirement);
      respond = () => ({ ...ready, canCreate: false, unresolved: ["Coverage unavailable"] });
      await preview.click();
      await result.getByRole("alert").waitFor();
      assert.match(await result.innerText(), /Coverage unavailable/);
      assert.equal(await create.count(), 0);
      assert.equal(await page.locator('[data-preview-state="READY"]').count(), 0);
      respond = () => ready;
    }

    await preview.click();
    await create.waitFor();
    assert.deepEqual(previews.at(-1), {
      projectId: "P9", nodeId: "N3", harness: "codex", requirement, requestedPolicy: {},
    });
    for (const text of [ready.contract.criteria[0].description, ready.methodProposal.reason,
                        "path:web/orders.js", "path:tests/"]) {
      assert((await result.innerText()).includes(text), text);
    }
    assert(await page.locator("#wizardAcceptance").evaluate((el) => el.scrollWidth <= el.clientWidth + 1));
    assert.equal(tasks.length, 0);
    if (!recover) {
      await create.click();
      await result.getByRole("alert").waitFor();
      assert.match(await result.innerText(), /catalog changed/);
      assert.equal(await create.count(), 0);
      await preview.click();
      await create.waitFor();
    }
    await create.evaluate((element) => { element.click(); element.click(); });
    await result.getByRole("alert").waitFor();
    assert.equal(tasks.length, recover ? 1 : 2);
    assert(await input.isDisabled());
    assert(tasks.at(-1).key && tasks.at(-1).body.clientTaskId);
    assert.deepEqual(tasks.at(-1).body, {
      ...creation.request, requestedPolicy: {}, clientTaskId: tasks.at(-1).body.clientTaskId,
    });
    await create.click();
    await page.waitForURL((url) => url.searchParams.get("task") === taskId);
    assert(lookup > 0);
    assert.equal(tasks.length, recover ? 1 : 3);
    if (!recover) assert.deepEqual(tasks[2], tasks[1]);
    assert.deepEqual(unexpected, []);
    assert.deepEqual(diag.pageErrors, []);
    console.log("PASS", capabilities.mode, recover ? "mobile, recovered without re-post" :
      "four states, edits, stale response, same-key retry", previews.length, "previews");
  } finally {
    await context.close();
  }
}

async function checkAutoGuard() {
  const requests = [];
  const { autoAdvanceSimpleTask } = createSimpleAutoAdvance({
    bridge: { api: async (path) => {
      requests.push(path);
      return { acceptanceMode: "ACCEPTANCE_V1", phase: "RUNNING",
        approvals: [{ kind: "FINAL", state: "PENDING", approvalId: "a1" }] };
    } },
    setNotice: assert.fail,
  });
  await autoAdvanceSimpleTask("t1");
  assert.deepEqual(requests, ["/v1/tasks/t1"]);
  console.log("PASS acceptance tasks never enter the classic auto-signature flow");
}

assert(!process.env.AC_UI_STATE_FILE, "use a fresh local fixture");
await checkAutoGuard();
const fixture = await startFixture();
try {
  const { browser } = await launchBrowser();
  try {
    await checkBrowser(browser, fixture.state, false);
    await checkBrowser(browser, fixture.state, true);
  } finally {
    await browser.close();
  }
} finally {
  await fixture.stop();
}

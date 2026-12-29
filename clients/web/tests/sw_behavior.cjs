"use strict";

// Behavioural tests for clients/web/sw.js (offline shell safety).
// Run with: node clients/web/tests/sw_behavior.cjs

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const SW_JS = path.resolve(__dirname, "..", "sw.js");
const ORIGIN = "https://app.example.test";

function makeResponse(body, { ok = true, type = "basic", status = 200 } = {}) {
  return {
    ok,
    type,
    status,
    body,
    clone() {
      return makeResponse(body, { ok, type, status });
    },
  };
}

function makeRequest(pathname, { method = "GET", mode = "cors" } = {}) {
  const url = pathname.startsWith("http") ? pathname : ORIGIN + pathname;
  return {
    url,
    method,
    mode,
    headers: { has: () => false },
  };
}

function createServiceWorker() {
  const listeners = new Map();
  const cacheStore = new Map();
  const deletedCaches = [];
  const fetchCalls = [];
  let skipWaitingCalls = 0;
  let claimCalls = 0;
  let fetchImpl = async (request) =>
    makeResponse("network:" + (request.url || request));

  const caches = {
    async open(name) {
      if (!cacheStore.has(name)) cacheStore.set(name, new Map());
      const store = cacheStore.get(name);
      return {
        async addAll(urls) {
          for (const url of urls) {
            store.set(url, makeResponse("precache:" + url));
          }
        },
        async put(key, response) {
          const cacheKey = typeof key === "string" ? key : key.url;
          store.set(cacheKey, response);
        },
        async match(key) {
          const cacheKey = typeof key === "string" ? key : key.url;
          return store.get(cacheKey);
        },
      };
    },
    async keys() {
      return [...cacheStore.keys()];
    },
    async delete(name) {
      deletedCaches.push(name);
      return cacheStore.delete(name);
    },
  };

  const self = {
    location: { origin: ORIGIN },
    addEventListener(type, listener) {
      listeners.set(type, listener);
    },
    skipWaiting() {
      skipWaitingCalls += 1;
      return Promise.resolve();
    },
    clients: {
      claim() {
        claimCalls += 1;
        return Promise.resolve();
      },
    },
  };

  const context = {
    self,
    caches,
    URL,
    Promise,
    Set,
    console,
    fetch(request) {
      fetchCalls.push(request);
      return fetchImpl(request);
    },
  };
  vm.createContext(context);
  vm.runInContext(fs.readFileSync(SW_JS, "utf8"), context, {
    filename: "sw.js",
  });

  async function dispatchLifecycle(type) {
    let promise = null;
    listeners.get(type)({
      waitUntil(value) {
        promise = Promise.resolve(value);
      },
    });
    assert.ok(promise, `${type} listener did not call waitUntil`);
    await promise;
  }

  async function dispatchFetch(request) {
    let responsePromise = null;
    listeners.get("fetch")({
      request,
      waitUntil() {},
      respondWith(value) {
        responsePromise = Promise.resolve(value);
      },
    });
    return responsePromise ? await responsePromise : undefined;
  }

  return {
    caches,
    cacheStore,
    deletedCaches,
    fetchCalls,
    dispatchLifecycle,
    dispatchFetch,
    setFetch(handler) {
      fetchImpl = handler;
    },
    skipWaitingCalls: () => skipWaitingCalls,
    claimCalls: () => claimCalls,
  };
}

const tests = [];
function test(name, fn) {
  tests.push({ name, fn });
}

test("install precaches only the static shell", async () => {
  const sw = createServiceWorker();
  await sw.dispatchLifecycle("install");
  assert.equal(sw.skipWaitingCalls(), 1);
  const shell = sw.cacheStore.get("ac-web-shell-v4");
  assert.ok(shell, "expected versioned shell cache");
  for (const pathname of [
    "/",
    "/index.html",
    "/app.js",
    "/styles.css",
    "/console/console.css",
    "/console/css/base.css",
    "/console/css/final.css",
    "/console/main.js",
    "/console/core/prefs.js",
    "/console/core/i18n.js",
    "/console/core/i18n/en-shell.js",
    "/console/core/i18n/zh-shell.js",
    "/console/core/theme.js",
    "/console/core/format.js",
    "/console/core/tasks.js",
    "/console/core/dom.js",
    "/console/core/goal.js",
    "/console/core/goal/constants.js",
    "/console/core/goal/compiler.js",
    "/console/core/goal/draft.js",
    "/console/core/goal/normalize.js",
    "/console/core/goal/request.js",
    "/console/core/goal/scenarios.js",
    "/console/core/goal/validation.js",
    "/console/core/sop.js",
    "/console/core/workbench.js",
    "/console/core/workbench/decisions.js",
    "/console/core/workbench/feeds.js",
    "/console/core/workbench/handoff.js",
    "/console/core/workbench/insight.js",
    "/console/core/workbench/model.js",
    "/console/core/workbench/preview.js",
    "/console/core/stage3b.js",
    "/console/core/stage3b/constants.js",
    "/console/core/stage3b/controls.js",
    "/console/core/stage3b/goal.js",
    "/console/core/stage3b/takeover.js",
    "/console/core/stage3b/utils.js",
    "/console/core/control.js",
    "/console/core/ui.js",
    "/console/wizard.js",
    "/console/shell/projects.js",
    "/console/shell/projects/helpers.js",
    "/console/shell/projects/modal-view.js",
    "/console/shell/projects/modal.js",
    "/console/wizard/simple.js",
    "/console/wizard/simple/acceptance.js",
    "/console/wizard/simple/delivery.js",
    "/console/wizard/simple/materials.js",
    "/console/wizard/simple/sessions.js",
    "/console/wizard/simple/view.js",
    "/engine/controls.js",
    "/engine/controls/actions.js",
    "/engine/controls/model.js",
    "/engine/controls/specs.js",
    "/engine/controls/view.js",
    "/manifest.webmanifest",
    "/icons/icon-192.png",
    "/icons/icon-512.png",
  ]) {
    assert.ok(shell.has(pathname), `expected ${pathname} in shell cache`);
  }
  for (const key of shell.keys()) {
    assert.ok(!key.startsWith("/api"), `API route cached: ${key}`);
    assert.notEqual(key, "/identity");
    assert.notEqual(key, "/sw.js");
  }
});

test("activate removes only old shell caches", async () => {
  const sw = createServiceWorker();
  await sw.dispatchLifecycle("install");
  sw.cacheStore.set("ac-web-shell-v3", new Map([["/app.js", makeResponse("v3")]]));
  sw.cacheStore.set("ac-web-shell-v0", new Map([["/", makeResponse("old")]]));
  sw.cacheStore.set("unrelated-cache", new Map([["/", makeResponse("x")]]));
  await sw.dispatchLifecycle("activate");
  assert.deepEqual(sw.deletedCaches.sort(), ["ac-web-shell-v0", "ac-web-shell-v3"]);
  assert.ok(sw.cacheStore.has("ac-web-shell-v4"));
  assert.ok(!sw.cacheStore.has("ac-web-shell-v3"));
  assert.ok(!sw.cacheStore.has("ac-web-shell-v0"));
  assert.ok(sw.cacheStore.has("unrelated-cache"));
  assert.equal(sw.claimCalls(), 1);
});

test("upgrade keeps every installed script usable offline", async () => {
  const sw = createServiceWorker();
  await sw.dispatchLifecycle("install");
  await sw.dispatchLifecycle("activate");
  sw.setFetch(() => { throw new Error("offline"); });
  for (const folder of ["engine", "legacy", "console"]) {
    const root = path.resolve(__dirname, "..", folder);
    const scripts = fs.readdirSync(root, { recursive: true }).filter((name) => name.endsWith(".js"));
    assert.ok(scripts.length, folder);
    for (const file of scripts) {
      const route = "/" + folder + "/" + file.split(path.sep).join("/");
      const response = await sw.dispatchFetch(makeRequest(route));
      assert.equal(response.body, "precache:" + route, route);
    }
  }
});

test("API, identity, non-GET and cross-origin requests are never intercepted", async () => {
  const sw = createServiceWorker();
  await sw.dispatchLifecycle("install");
  assert.equal(
    await sw.dispatchFetch(makeRequest("/api/v1/tasks")),
    undefined
  );
  assert.equal(
    await sw.dispatchFetch(makeRequest("/api/v1/tasks", { method: "POST" })),
    undefined
  );
  assert.equal(
    await sw.dispatchFetch(makeRequest("/identity")),
    undefined
  );
  assert.equal(
    await sw.dispatchFetch(makeRequest("/api/v1/health", { mode: "navigate" })),
    undefined
  );
  assert.equal(
    await sw.dispatchFetch(makeRequest("/healthz")),
    undefined
  );
  assert.equal(
    await sw.dispatchFetch(
      makeRequest("https://elsewhere.example/app.js")
    ),
    undefined
  );
  assert.equal(sw.fetchCalls.length, 0);
});

test("navigation is network-first and falls back to the cached shell offline", async () => {
  const sw = createServiceWorker();
  await sw.dispatchLifecycle("install");

  sw.setFetch(async () => makeResponse("<html>fresh shell</html>"));
  const online = await sw.dispatchFetch(makeRequest("/", { mode: "navigate" }));
  assert.equal(online.body, "<html>fresh shell</html>");
  assert.equal(
    sw.cacheStore.get("ac-web-shell-v4").get("/index.html").body,
    "<html>fresh shell</html>"
  );

  sw.setFetch(async () => {
    throw new Error("offline");
  });
  const offline = await sw.dispatchFetch(
    makeRequest("/", { mode: "navigate" })
  );
  assert.equal(offline.body, "<html>fresh shell</html>");
});

test("navigation deep links with query fall back to the cached shell", async () => {
  const sw = createServiceWorker();
  await sw.dispatchLifecycle("install");

  const deepLink = "/?task=task-1&approval=approval-1&project=P9";
  sw.setFetch(async () => makeResponse("<html>deep-link shell</html>"));
  const online = await sw.dispatchFetch(
    makeRequest(deepLink, { mode: "navigate" })
  );
  assert.equal(online.body, "<html>deep-link shell</html>");
  assert.equal(
    sw.cacheStore.get("ac-web-shell-v4").get("/index.html").body,
    "<html>deep-link shell</html>"
  );
  assert.equal(sw.fetchCalls.length, 1);
  assert.equal(sw.fetchCalls[0].url, ORIGIN + deepLink);

  sw.setFetch(async () => {
    throw new Error("offline");
  });
  const offline = await sw.dispatchFetch(
    makeRequest(deepLink, { mode: "navigate" })
  );
  assert.equal(offline.body, "<html>deep-link shell</html>");
  // Query deep links are never cached under the full query URL.
  for (const key of sw.cacheStore.get("ac-web-shell-v4").keys()) {
    assert.ok(!key.includes("?task="), `query URL cached: ${key}`);
  }
});

test("shell assets are network-first and served from cache when offline", async () => {
  const sw = createServiceWorker();
  await sw.dispatchLifecycle("install");

  sw.setFetch(async (request) => makeResponse("fresh:" + request.url));
  const online = await sw.dispatchFetch(makeRequest("/app.js"));
  assert.equal(online.body, "fresh:" + ORIGIN + "/app.js");
  assert.equal(
    sw.cacheStore.get("ac-web-shell-v4").get("/app.js").body,
    "fresh:" + ORIGIN + "/app.js"
  );

  sw.setFetch(async () => {
    throw new Error("offline");
  });
  const offline = await sw.dispatchFetch(makeRequest("/app.js"));
  assert.equal(offline.body, "fresh:" + ORIGIN + "/app.js");
});

test("non-OK responses are not cached", async () => {
  const sw = createServiceWorker();
  await sw.dispatchLifecycle("install");
  sw.setFetch(async () =>
    makeResponse("error", { ok: false, status: 500 })
  );
  const response = await sw.dispatchFetch(makeRequest("/app.js"));
  assert.equal(response.status, 500);
  assert.equal(
    sw.cacheStore.get("ac-web-shell-v4").get("/app.js").body,
    "precache:/app.js"
  );
});

async function main() {
  let failures = 0;
  for (const { name, fn } of tests) {
    try {
      await fn();
      process.stdout.write(`ok - ${name}\n`);
    } catch (error) {
      failures += 1;
      process.stderr.write(`not ok - ${name}\n${error.stack || error}\n`);
    }
  }
  if (failures) {
    process.stderr.write(`${failures} service worker check(s) failed\n`);
    process.exitCode = 1;
    return;
  }
  process.stdout.write(`${tests.length} service worker checks passed\n`);
}

main().catch((error) => {
  process.stderr.write(`${error.stack || error}\n`);
  process.exitCode = 1;
});

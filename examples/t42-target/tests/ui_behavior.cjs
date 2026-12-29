"use strict";

// Behavioural harness for the T42 timeline UI (web/index.html).
//
// It runs the real inline UI script in a Node VM with a small DOM stub and
// calls the real read-only platform_app HTTP server started by the caller
// (observation generator / unittest). It is NOT a browser rendering engine:
// responsive/narrow-screen checks combine static HTML/CSS assertions with
// DOM-structure checks, and no pixel screenshots are produced.
//
// Usage:
//   node tests/ui_behavior.cjs --root <target-root> --golden <url> \
//       --pagination <url> --old <url>
//
// Prints one JSON object to stdout and exits 0 only when every check passes.

const assert = require("node:assert/strict");
const fs = require("node:fs");
const http = require("node:http");
const https = require("node:https");
const path = require("node:path");
const vm = require("node:vm");

const LONG_RECORD_MIN_LENGTH = 100;
const WAIT_TIMEOUT_MS = 8000;

// ---------------------------------------------------------------------------
// CLI
// ---------------------------------------------------------------------------

function parseArgs(argv) {
  const args = {};
  for (let index = 0; index < argv.length; index += 1) {
    const token = argv[index];
    if (!token.startsWith("--")) continue;
    const key = token.slice(2);
    const value = argv[index + 1];
    if (value === undefined || value.startsWith("--")) {
      throw new Error(`missing value for --${key}`);
    }
    args[key] = value;
    index += 1;
  }
  for (const required of ["root", "golden", "pagination", "old"]) {
    if (!args[required]) {
      throw new Error(`--${required} is required`);
    }
  }
  return args;
}

// ---------------------------------------------------------------------------
// Minimal DOM stub
// ---------------------------------------------------------------------------

class FakeElement {
  constructor(tagName, id = "") {
    this.tagName = String(tagName || "div").toUpperCase();
    this.id = id;
    this.children = [];
    this._textContent = "";
    this.className = "";
    this.hidden = false;
    this.disabled = false;
    this.value = "";
    this.type = "";
    this.attributes = new Map();
    this.listeners = new Map();
  }

  get textContent() {
    if (!this.children.length) return this._textContent;
    return [this._textContent, ...this.children.map((child) => child.textContent)]
      .filter(Boolean)
      .join(" ");
  }

  set textContent(value) {
    this._textContent = String(value);
    this.children = [];
  }

  appendChild(node) {
    this.children.push(node);
    return node;
  }

  replaceChildren(...nodes) {
    this._textContent = "";
    this.children = [...nodes];
  }

  setAttribute(name, value) {
    this.attributes.set(String(name), String(value));
    if (name === "hidden") this.hidden = true;
  }

  getAttribute(name) {
    if (!this.attributes.has(name)) return null;
    return this.attributes.get(name);
  }

  removeAttribute(name) {
    this.attributes.delete(name);
    if (name === "hidden") this.hidden = false;
  }

  hasAttribute(name) {
    return this.attributes.has(name);
  }

  addEventListener(type, listener) {
    const entries = this.listeners.get(type) || [];
    entries.push(listener);
    this.listeners.set(type, entries);
  }

  dispatchEvent(event) {
    const payload =
      typeof event === "string" ? { type: event, target: this } : event;
    const eventType = payload.type;
    const eventObject = {
      target: this,
      preventDefault() {},
      stopPropagation() {},
      ...payload,
    };
    for (const listener of this.listeners.get(eventType) || []) {
      listener(eventObject);
    }
  }

  click() {
    this.dispatchEvent({ type: "click", target: this, preventDefault() {} });
  }
}

function decodeEntities(text) {
  return text
    .replace(/&amp;/g, "&")
    .replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">")
    .replace(/&quot;/g, '"')
    .replace(/&#39;/g, "'");
}

function parseStaticElements(html) {
  const elements = new Map();
  const tagPattern = /<([a-zA-Z][\w-]*)([^>]*)>/g;
  let match;
  while ((match = tagPattern.exec(html))) {
    const tagName = match[1];
    const attributesText = match[2] || "";
    const idMatch = /\bid="([^"]+)"/.exec(attributesText);
    if (!idMatch) continue;
    const element = new FakeElement(tagName, idMatch[1]);
    if (/(?:^|\s)hidden(?=\s|$|=)/.test(attributesText)) {
      element.hidden = true;
    }
    const valueMatch = /\bvalue="([^"]*)"/.exec(attributesText);
    if (valueMatch) element.value = decodeEntities(valueMatch[1]);
    const attributePattern = /([\w:-]+)="([^"]*)"/g;
    let attributeMatch;
    while ((attributeMatch = attributePattern.exec(attributesText))) {
      const name = attributeMatch[1];
      if (name === "id") continue;
      element.attributes.set(name, decodeEntities(attributeMatch[2]));
    }
    const rest = html.slice(tagPattern.lastIndex);
    const textMatch = /^([^<]*)/.exec(rest);
    if (textMatch && textMatch[1].trim()) {
      element._textContent = decodeEntities(textMatch[1]).trim();
    }
    elements.set(element.id, element);
  }
  return elements;
}

function descendants(root) {
  const found = [];
  const visit = (node) => {
    for (const child of node.children || []) {
      found.push(child);
      visit(child);
    }
  };
  visit(root);
  return found;
}

function hasClass(element, className) {
  return String(element.className || "")
    .split(/\s+/)
    .includes(className);
}

function items(page) {
  const list = page.byId("timeline-list");
  return descendants(list).filter((node) => hasClass(node, "timeline-item"));
}

function ordinals(page) {
  return items(page).map((item) => Number(item.getAttribute("data-ordinal")));
}

function itemByOrdinal(page, ordinal) {
  return items(page).find(
    (item) => Number(item.getAttribute("data-ordinal")) === ordinal,
  );
}

function findFirst(root, predicate) {
  return descendants(root).find(predicate) || null;
}

function textOf(root) {
  return root ? root.textContent : "";
}

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

async function waitFor(predicate, label, timeoutMs = WAIT_TIMEOUT_MS) {
  const started = Date.now();
  for (;;) {
    let satisfied = false;
    try {
      satisfied = Boolean(predicate());
    } catch (_error) {
      satisfied = false;
    }
    if (satisfied) return;
    if (Date.now() - started > timeoutMs) {
      throw new Error(`timeout waiting for ${label}`);
    }
    await sleep(10);
  }
}

// ---------------------------------------------------------------------------
// Direct loopback HTTP (never through an ambient HTTP proxy)
// ---------------------------------------------------------------------------

// Node's global fetch can be routed through HTTP_PROXY/HTTPS_PROXY when
// started with `--use-env-proxy` (or in environments that enable it). The
// target servers are loopback-only, so the harness talks to them with a direct
// node:http/https request and `agent: false`, which bypasses proxy agents.
function directFetch(url, options = {}) {
  return new Promise((resolve, reject) => {
    const parsed = new URL(String(url));
    const transport = parsed.protocol === "https:" ? https : http;
    const headers = { ...(options.headers || {}) };
    let body = null;
    if (options.body !== undefined && options.body !== null) {
      body = Buffer.isBuffer(options.body)
        ? options.body
        : Buffer.from(String(options.body));
      if (!headers["Content-Length"] && !headers["content-length"]) {
        headers["Content-Length"] = String(body.length);
      }
    }
    const request = transport.request(
      {
        protocol: parsed.protocol,
        hostname: parsed.hostname,
        port: parsed.port || (parsed.protocol === "https:" ? 443 : 80),
        path: parsed.pathname + parsed.search,
        method: String(options.method || "GET").toUpperCase(),
        headers,
        agent: false,
      },
      (response) => {
        const chunks = [];
        response.on("data", (chunk) => chunks.push(chunk));
        response.on("end", () => {
          const raw = Buffer.concat(chunks);
          resolve({
            ok: response.statusCode >= 200 && response.statusCode < 300,
            status: response.statusCode,
            headers: response.headers,
            text: async () => raw.toString("utf8"),
            json: async () => JSON.parse(raw.toString("utf8")),
          });
        });
      },
    );
    request.on("error", reject);
    if (body) request.write(body);
    request.end();
  });
}

// ---------------------------------------------------------------------------
// Page runner
// ---------------------------------------------------------------------------

function extractScript(html) {
  const match = /<script>([\s\S]*?)<\/script>/.exec(html);
  if (!match) throw new Error("web/index.html has no inline script");
  return match[1];
}

async function createPage({ html, script, baseUrl, search = "", hash = "" }) {
  const elements = parseStaticElements(html);
  const windowListeners = new Map();
  const requests = [];

  const location = { search, hash };
  const windowObject = {
    location,
    addEventListener(type, listener) {
      const entries = windowListeners.get(type) || [];
      entries.push(listener);
      windowListeners.set(type, entries);
    },
    dispatchEvent(event) {
      const payload = typeof event === "string" ? { type: event } : event;
      for (const listener of windowListeners.get(payload.type) || []) {
        listener(payload);
      }
    },
  };
  const documentObject = {
    getElementById(id) {
      return elements.get(id) || null;
    },
    createElement(tagName) {
      return new FakeElement(tagName);
    },
    addEventListener() {},
  };
  const wrappedFetch = async (url, options) => {
    const absolute = new URL(String(url), baseUrl).toString();
    const method = (options && options.method) || "GET";
    requests.push({ method, url: absolute });
    return directFetch(absolute, options || {});
  };

  const sandbox = {
    document: documentObject,
    window: windowObject,
    fetch: wrappedFetch,
    URLSearchParams,
    console: { log() {}, warn() {}, error() {}, info() {} },
    setTimeout,
    clearTimeout,
    setInterval,
    clearInterval,
  };
  vm.createContext(sandbox);
  vm.runInContext(script, sandbox, { filename: "web/index.html" });

  const page = {
    elements,
    requests,
    window: windowObject,
    document: documentObject,
    byId(id) {
      return elements.get(id) || null;
    },
  };
  await waitFor(() => {
    const list = page.byId("timeline-list");
    return list && list.getAttribute("data-state") !== "";
  }, "initial timeline state");
  return page;
}

// ---------------------------------------------------------------------------
// Checks
// ---------------------------------------------------------------------------

async function runCheck(checks, errors, name, fn) {
  try {
    await fn();
    checks[name] = true;
  } catch (error) {
    checks[name] = false;
    errors.push(`${name}: ${error.message}`);
  }
}

async function main() {
  const args = parseArgs(process.argv.slice(2));
  const root = path.resolve(args.root);
  const htmlPath = path.join(root, "web", "index.html");
  const html = fs.readFileSync(htmlPath, "utf8");
  const script = extractScript(html);

  const goldenUrl = args.golden;
  const paginationUrl = args.pagination;
  const oldUrl = args.old;

  const checks = {};
  const errors = [];
  const labels = {
    unknownTime: null,
    unknownTool: null,
    emptyTaskState: null,
    relativeTimes: [],
  };
  const pages = [];

  const newPage = async (baseUrl, options = {}) => {
    const page = await createPage({
      html,
      script,
      baseUrl,
      search: options.search || "",
      hash: options.hash || "",
    });
    pages.push(page);
    return page;
  };

  // ------------------------------------------------------------------
  // 1. Narrow-screen usability: static responsive CSS + long record DOM
  // ------------------------------------------------------------------
  await runCheck(checks, errors, "static-viewport", async () => {
    assert.match(
      html,
      /<meta[^>]+name="viewport"[^>]+content="width=device-width, initial-scale=1"/,
      "viewport meta must allow device width",
    );
  });

  await runCheck(checks, errors, "static-responsive-css", async () => {
    const mediaMatch = /@media\s*\(max-width:\s*(\d+)px\)\s*{([\s\S]*?)}\s*}/.exec(
      html,
    );
    assert.ok(mediaMatch, "missing narrow-screen @media (max-width) block");
    const breakpoint = Number(mediaMatch[1]);
    assert.ok(
      breakpoint >= 320 && breakpoint <= 768,
      `narrow breakpoint must be phone/tablet scale, got ${breakpoint}px`,
    );
    const mediaBody = mediaMatch[2];
    assert.match(
      mediaBody,
      /grid-template-columns:\s*minmax\(0,\s*1fr\)/,
      "narrow layout must collapse to one flexible column",
    );
    assert.doesNotMatch(
      mediaBody,
      /display:\s*none/,
      "narrow layout must not hide controls or records",
    );
    assert.match(
      html,
      /\.layout\s*{[\s\S]*?minmax\(0,\s*1fr\)/,
      "wide layout must not force fixed-width overflow",
    );
  });

  await runCheck(checks, errors, "static-wrap-css", async () => {
    const summaryRule = /\.summary-text\s*{([\s\S]*?)}/.exec(html);
    assert.ok(summaryRule, "missing .summary-text rule");
    assert.match(
      summaryRule[1],
      /overflow-wrap:\s*anywhere/,
      "long summaries must wrap anywhere",
    );
    assert.match(
      summaryRule[1],
      /word-break:\s*break-word/,
      "long summaries must break long tokens",
    );
    assert.doesNotMatch(
      summaryRule[1],
      /white-space:\s*nowrap/,
      "long summaries must not be forced onto one nowrap line",
    );
    assert.match(
      html,
      /button[^{]*{[^}]*min-height:\s*44px/s,
      "touch targets must keep a usable minimum height",
    );
  });

  let longRecordPage = null;
  await runCheck(checks, errors, "dom-long-record", async () => {
    longRecordPage = await newPage(oldUrl, { search: "?task=F10&track=execution" });
    const longItem = itemByOrdinal(longRecordPage, 9);
    assert.ok(longItem, "old-data item n=9 must render");
    const summary = findFirst(longItem, (node) =>
      node.hasAttribute("data-summary"),
    );
    assert.ok(summary, "item n=9 must have a summary element");
    assert.ok(hasClass(summary, "summary-text"), "summary must use wrapping class");
    assert.ok(
      summary.textContent.length >= LONG_RECORD_MIN_LENGTH,
      `long summary was not rendered intact (length ${summary.textContent.length})`,
    );
    assert.ok(
      !longItem.hidden,
      "long record item must stay visible on narrow screens",
    );
    for (const controlId of [
      "filter-all",
      "filter-failed",
      "filter-approval",
      "refresh-button",
      "task-input",
    ]) {
      const control = longRecordPage.byId(controlId);
      assert.ok(control, `control ${controlId} must exist`);
      assert.equal(control.hidden, false, `control ${controlId} must stay visible`);
    }
  });

  // ------------------------------------------------------------------
  // 2. Golden F7 ordering, unknown labels, associations, filters
  // ------------------------------------------------------------------
  let goldenPage = null;
  await runCheck(checks, errors, "golden-execution-initial", async () => {
    goldenPage = await newPage(goldenUrl, { search: "?task=F7&track=execution" });
    const list = goldenPage.byId("timeline-list");
    assert.equal(list.getAttribute("data-state"), "OK");
    assert.deepEqual(ordinals(goldenPage), [1,4,6,9,11,14]);
    const timeLabels = items(goldenPage).map((item) => {
      const label = findFirst(item, (node) => node.hasAttribute("data-time-label"));
      return label ? label.textContent : null;
    });
    assert.deepEqual(timeLabels, ["UNKNOWN","UNKNOWN","UNKNOWN","UNKNOWN","UNKNOWN","UNKNOWN"]);
    labels.unknownTime = timeLabels[0];
    assert.equal(labels.unknownTime, "UNKNOWN");

    const toolItem = itemByOrdinal(goldenPage, 4);
    const toolLabel = findFirst(toolItem, (node) =>
      node.hasAttribute("data-tool-label"),
    );
    assert.ok(toolLabel, "tool item must render a tool label");
    labels.unknownTool = toolLabel.textContent;
    assert.equal(labels.unknownTool, "UNKNOWN");

    const call4 = findFirst(toolItem, (node) =>
      node.hasAttribute("data-association"),
    );
    assert.ok(call4, "call 4 must render association metadata");
    assert.equal(call4.getAttribute("data-association"), "returned");
    assert.match(textOf(call4), /调用 #4/);
    assert.match(textOf(call4), /结果 #6/);

    const result6 = itemByOrdinal(goldenPage, 6);
    const result6Association = findFirst(result6, (node) =>
      node.hasAttribute("data-association"),
    );
    assert.equal(result6Association.getAttribute("data-association"), "returned");
    assert.match(textOf(result6Association), /来自调用 #4/);

    const call9 = findFirst(itemByOrdinal(goldenPage, 9), (node) =>
      node.hasAttribute("data-association"),
    );
    assert.equal(call9.getAttribute("data-association"), "failed");
    const result11 = findFirst(itemByOrdinal(goldenPage, 11), (node) =>
      node.hasAttribute("data-association"),
    );
    assert.equal(result11.getAttribute("data-association"), "failed");
    assert.match(textOf(result11), /来自调用 #9/);

    const outcome11 = findFirst(itemByOrdinal(goldenPage, 11), (node) =>
      node.hasAttribute("data-outcome"),
    );
    assert.equal(outcome11.getAttribute("data-outcome"), "failed");
    assert.equal(goldenPage.byId("next-page").hidden, true);
    assert.equal(goldenPage.byId("error-banner").hidden, true);
    assert.equal(goldenPage.byId("state-notice").hidden, true);
  });

  await runCheck(checks, errors, "golden-failed-filter", async () => {
    goldenPage.byId("filter-failed").click();
    await waitFor(
      () =>
        goldenPage.byId("timeline-list").getAttribute("data-filter") === "failed" &&
        goldenPage.byId("timeline-list").getAttribute("data-state") !== "",
      "failed filter render",
    );
    assert.deepEqual(ordinals(goldenPage), [11]);
    assert.equal(goldenPage.byId("filter-failed").getAttribute("aria-pressed"), "true");
    assert.equal(goldenPage.byId("filter-all").getAttribute("aria-pressed"), "false");
    const association = findFirst(items(goldenPage)[0], (node) =>
      node.hasAttribute("data-association"),
    );
    assert.equal(association.getAttribute("data-association"), "failed");
  });

  await runCheck(checks, errors, "golden-audit-approval", async () => {
    goldenPage.byId("track-audit").click();
    await waitFor(
      () =>
        goldenPage.byId("timeline-list").getAttribute("data-track") === "audit" &&
        goldenPage.byId("timeline-list").getAttribute("data-filter") === "all" &&
        goldenPage.byId("timeline-list").getAttribute("data-state") !== "",
      "audit track render",
    );
    assert.equal(goldenPage.byId("filter-all").getAttribute("aria-pressed"), "true");
    assert.deepEqual(ordinals(goldenPage), [2, 3, 6]);
    goldenPage.byId("filter-approval").click();
    await waitFor(
      () =>
        goldenPage.byId("timeline-list").getAttribute("data-filter") === "approval" &&
        goldenPage.byId("timeline-list").getAttribute("data-state") !== "",
      "approval filter render",
    );
    assert.deepEqual(ordinals(goldenPage), [6]);
    const approvalItem = items(goldenPage)[0];
    assert.equal(approvalItem.getAttribute("data-kind"), "approval");
    const association = findFirst(approvalItem, (node) =>
      node.hasAttribute("data-association"),
    );
    assert.equal(association.getAttribute("data-association"), "audit");
    assert.match(textOf(association), /审批事件/);
    const timeLabel = findFirst(approvalItem, (node) =>
      node.hasAttribute("data-time-label"),
    );
    assert.equal(timeLabel.textContent, "UNKNOWN");
  });

  await runCheck(checks, errors, "track-switch-resets-filter", async () => {
    goldenPage.byId("track-execution").click();
    await waitFor(
      () =>
        goldenPage.byId("timeline-list").getAttribute("data-track") === "execution" &&
        goldenPage.byId("timeline-list").getAttribute("data-filter") === "all" &&
        goldenPage.byId("timeline-list").getAttribute("data-state") !== "",
      "execution track reset",
    );
    assert.deepEqual(ordinals(goldenPage), [1,4,6,9,11,14]);
  });

  // ------------------------------------------------------------------
  // 3. Unauthorized task boundary in the UI
  // ------------------------------------------------------------------
  await runCheck(checks, errors, "unauthorized-task-invisible", async () => {
    const page = await newPage(goldenUrl, { search: "?task=F8" });
    await waitFor(
      () => page.byId("timeline-list").getAttribute("data-state") === "ERROR",
      "unauthorized error state",
    );
    const banner = page.byId("error-banner");
    assert.equal(banner.hidden, false);
    assert.equal(banner.textContent, "任务不存在或无权查看");
    assert.deepEqual(ordinals(page), []);
    const pageText = textOf(page.byId("timeline-list"));
    assert.ok(!pageText.includes("另一任务的读取"), "F8 summary leaked into DOM");
    assert.ok(!pageText.includes("F8"), "F8 id leaked into DOM list");
    assert.equal(page.byId("empty-state").hidden, true);
  });

  // ------------------------------------------------------------------
  // 4. UI pagination (limit=2) and refresh on the pagination snapshot
  // ------------------------------------------------------------------
  await runCheck(checks, errors, "pagination-pages", async () => {
    const page = await newPage(paginationUrl, {
      search: "?task=F7&track=execution&limit=2",
    });
    assert.deepEqual(ordinals(page), [1, 4]);
    assert.equal(page.byId("next-page").hidden, false);
    page.byId("next-page").click();
    await waitFor(
      () => page.byId("timeline-list").getAttribute("data-item-count") === "4",
      "page 2 append",
    );
    assert.deepEqual(ordinals(page), [1, 4, 6, 9]);
    page.byId("next-page").click();
    await waitFor(
      () => page.byId("timeline-list").getAttribute("data-item-count") === "6",
      "page 3 append",
    );
    assert.deepEqual(ordinals(page), [1, 4, 6, 9, 11, 14]);
    page.byId("next-page").click();
    await waitFor(
      () => page.byId("timeline-list").getAttribute("data-item-count") === "7",
      "page 4 append",
    );
    assert.deepEqual(ordinals(page), [1, 4, 6, 9, 11, 14, 15]);
    assert.equal(page.byId("next-page").hidden, true);
    // No duplicates: loaded event keys must be unique.
    const keys = items(page).map((item) => item.getAttribute("data-event-key"));
    assert.equal(new Set(keys).size, keys.length);
    // Refresh resets back to page 1 of a fresh snapshot.
    page.byId("refresh-button").click();
    await waitFor(
      () =>
        page.byId("timeline-list").getAttribute("data-item-count") === "2" &&
        page.byId("timeline-list").getAttribute("data-state") !== "",
      "refresh reset",
    );
    assert.deepEqual(ordinals(page), [1, 4]);
    assert.equal(page.byId("next-page").hidden, false);
  });

  // ------------------------------------------------------------------
  // 5. Empty state, old data labels and unavailable-filter notice
  // ------------------------------------------------------------------
  await runCheck(checks, errors, "empty-task-state", async () => {
    const page = await newPage(oldUrl, { search: "?task=F9&track=execution" });
    const list = page.byId("timeline-list");
    assert.equal(list.getAttribute("data-state"), "EMPTY");
    assert.equal(page.byId("empty-state").hidden, false);
    assert.equal(page.byId("empty-state").getAttribute("data-empty-state"), "EMPTY");
    assert.equal(page.byId("empty-state-text").textContent, "暂无时间线记录");
    assert.deepEqual(ordinals(page), []);
    labels.emptyTaskState = page.byId("empty-state").getAttribute("data-empty-state");
  });

  await runCheck(checks, errors, "old-data-unknown-and-relative", async () => {
    const page = await newPage(oldUrl, { search: "?task=F10&track=execution" });
    assert.equal(page.byId("timeline-list").getAttribute("data-state"), "OK");
    assert.deepEqual(ordinals(page), [1, 5, 7, 9]);
    const labelsByOrdinal = {};
    for (const item of items(page)) {
      const ordinal = Number(item.getAttribute("data-ordinal"));
      const time = findFirst(item, (node) => node.hasAttribute("data-time-label"));
      const tool = findFirst(item, (node) => node.hasAttribute("data-tool-label"));
      labelsByOrdinal[ordinal] = {
        time: time ? time.textContent : null,
        timeBasis: item.getAttribute("data-time-basis"),
        tool: tool ? tool.textContent : null,
      };
    }
    assert.equal(labelsByOrdinal[1].time, "UNKNOWN");
    assert.equal(labelsByOrdinal[1].timeBasis, "unknown");
    assert.equal(labelsByOrdinal[5].time, "+0ms");
    assert.equal(labelsByOrdinal[5].timeBasis, "relative");
    assert.equal(labelsByOrdinal[5].tool, "UNKNOWN");
    assert.equal(labelsByOrdinal[7].time, "+1500ms");
    assert.equal(labelsByOrdinal[7].timeBasis, "relative");
    assert.equal(labelsByOrdinal[9].time, "UNKNOWN");
    labels.relativeTimes = [labelsByOrdinal[5].time, labelsByOrdinal[7].time];
    // Tool 5 <-> result 7 association and evidence link stay visible.
    const associated = findFirst(itemByOrdinal(page, 5), (node) =>
      node.hasAttribute("data-association"),
    );
    assert.equal(associated.getAttribute("data-association"), "returned");
    const evidenceLink = findFirst(itemByOrdinal(page, 5), (node) =>
      node.hasAttribute("data-evidence-link"),
    );
    assert.ok(evidenceLink, "old event with evidenceRef must expose a link");
    assert.equal(
      evidenceLink.getAttribute("href"),
      "evidence://legacy/old-data#call-5",
    );
  });

  await runCheck(checks, errors, "old-data-pending-and-orphan", async () => {
    const page = await newPage(oldUrl, { search: "?task=F11&track=execution" });
    assert.deepEqual(ordinals(page), [1, 2]);
    const callItem = itemByOrdinal(page, 1);
    const callAssociation = findFirst(callItem, (node) =>
      node.hasAttribute("data-association"),
    );
    assert.ok(callAssociation, "pending call must render association state");
    assert.equal(callAssociation.getAttribute("data-association"), "pending");
    assert.match(textOf(callAssociation), /待返回/);
    assert.equal(
      findFirst(callItem, (node) =>
        node.hasAttribute("data-action") && node.getAttribute("data-action") === "jump",
      ),
      null,
      "pending call must not offer a jump to a non-existent result",
    );

    const orphanItem = itemByOrdinal(page, 2);
    const orphanAssociation = findFirst(orphanItem, (node) =>
      node.hasAttribute("data-association"),
    );
    assert.ok(orphanAssociation, "orphan result must render association state");
    assert.equal(orphanAssociation.getAttribute("data-association"), "orphan");
    assert.match(textOf(orphanAssociation), /未关联调用/);
    assert.equal(
      findFirst(orphanItem, (node) =>
        node.hasAttribute("data-action") && node.getAttribute("data-action") === "jump",
      ),
      null,
      "orphan result must not be attached to any call",
    );
  });

  await runCheck(checks, errors, "old-data-filter-unavailable-notice", async () => {
    const approvalPage = await newPage(oldUrl, {
      search: "?task=F10&track=audit&filter=approval",
    });
    assert.equal(
      approvalPage.byId("timeline-list").getAttribute("data-state"),
      "FILTER_UNAVAILABLE",
    );
    assert.equal(approvalPage.byId("state-notice").hidden, false);
    assert.equal(
      approvalPage.byId("state-notice").textContent,
      "历史数据缺少此分类",
    );
    assert.equal(approvalPage.byId("empty-state").hidden, false);
    assert.deepEqual(ordinals(approvalPage), []);

    const failedPage = await newPage(oldUrl, {
      search: "?task=F10&track=execution&filter=failed",
    });
    assert.equal(
      failedPage.byId("timeline-list").getAttribute("data-state"),
      "FILTER_UNAVAILABLE",
    );
    assert.equal(
      failedPage.byId("state-notice").textContent,
      "历史数据缺少此分类",
    );
  });

  // ------------------------------------------------------------------
  // 6. Detail navigation, cross-links, deep link and evidence states
  // ------------------------------------------------------------------
  await runCheck(checks, errors, "detail-open", async () => {
    const page = await newPage(goldenUrl, { search: "?task=F7&track=execution" });
    const item4 = itemByOrdinal(page, 4);
    const detailButton = findFirst(item4, (node) =>
      node.hasAttribute("data-action") &&
      node.getAttribute("data-action") === "detail",
    );
    assert.ok(detailButton, "item 4 must expose a detail button");
    detailButton.click();
    await waitFor(
      () =>
        page.byId("detail-panel").hidden === false &&
        page.byId("detail-event-key").textContent === "F7:node-N3-R1:4",
      "detail panel for item 4",
    );
    assert.equal(page.byId("detail-summary").textContent, "读取");
    assert.equal(page.byId("detail-ordinal").textContent, "4");
    assert.equal(page.byId("detail-track").textContent, "execution");
    assert.equal(page.byId("detail-time").textContent, "UNKNOWN");
    assert.equal(page.byId("detail-time-basis").textContent, "unknown");
    assert.equal(
      page.window.location.hash,
      "#event=F7%3Anode-N3-R1%3A4",
    );
    const missing = findFirst(page.byId("detail-evidence"), (node) =>
      node.hasAttribute("data-evidence-missing"),
    );
    assert.ok(missing, "missing evidence must be explicit");
    assert.equal(missing.textContent, "证据引用不可得");
  });

  await runCheck(checks, errors, "detail-jump-call-to-result", async () => {
    // Reuse the golden page opened above? Use a fresh page for isolation.
    const page = await newPage(goldenUrl, { search: "?task=F7&track=execution" });
    const item4 = itemByOrdinal(page, 4);
    const jump = findFirst(item4, (node) =>
      node.hasAttribute("data-action") &&
      node.getAttribute("data-action") === "jump",
    );
    assert.ok(jump, "call 4 must link to its result");
    jump.click();
    await waitFor(
      () =>
        page.byId("detail-panel").hidden === false &&
        page.byId("detail-event-key").textContent === "F7:node-N3-R1:6",
      "jump from call 4 to result 6",
    );
    assert.equal(page.byId("detail-summary").textContent, "返回");
    assert.match(page.byId("detail-association").textContent, /来自调用 #4/);
    assert.equal(
      page.window.location.hash,
      "#event=F7%3Anode-N3-R1%3A6",
    );
  });

  await runCheck(checks, errors, "detail-jump-result-to-call", async () => {
    const page = await newPage(goldenUrl, { search: "?task=F7&track=execution" });
    const item11 = itemByOrdinal(page, 11);
    const jump = findFirst(item11, (node) =>
      node.hasAttribute("data-action") &&
      node.getAttribute("data-action") === "jump",
    );
    assert.ok(jump, "result 11 must link back to its call");
    jump.click();
    await waitFor(
      () =>
        page.byId("detail-panel").hidden === false &&
        page.byId("detail-event-key").textContent === "F7:node-N3-R1:9",
      "jump from result 11 to call 9",
    );
    assert.equal(page.byId("detail-summary").textContent, "测试");
    assert.match(page.byId("detail-association").textContent, /调用 #9/);
    assert.match(page.byId("detail-association").textContent, /结果 #11/);
  });

  await runCheck(checks, errors, "detail-close", async () => {
    const page = await newPage(goldenUrl, { search: "?task=F7&track=execution" });
    const detailButton = findFirst(itemByOrdinal(page, 4), (node) =>
      node.hasAttribute("data-action") &&
      node.getAttribute("data-action") === "detail",
    );
    detailButton.click();
    await waitFor(() => page.byId("detail-panel").hidden === false, "detail open");
    page.byId("detail-close").click();
    await waitFor(() => page.byId("detail-panel").hidden === true, "detail close");
    assert.equal(page.byId("detail-panel").getAttribute("data-event-key"), "");
    assert.equal(page.window.location.hash, "");
  });

  await runCheck(checks, errors, "detail-deep-link", async () => {
    const page = await newPage(goldenUrl, {
      search: "?task=F7&track=execution",
      hash: "#event=F7%3Anode-N3-R1%3A11",
    });
    await waitFor(
      () =>
        page.byId("detail-panel").hidden === false &&
        page.byId("detail-event-key").textContent === "F7:node-N3-R1:11",
      "deep-linked detail",
    );
    assert.equal(page.byId("detail-summary").textContent, "失败");
    assert.equal(page.byId("detail-outcome").textContent, "失败");
    assert.equal(page.byId("detail-time").textContent, "UNKNOWN");
  });

  await runCheck(checks, errors, "detail-evidence-link", async () => {
    const page = await newPage(oldUrl, { search: "?task=F10&track=execution" });
    const detailButton = findFirst(itemByOrdinal(page, 5), (node) =>
      node.hasAttribute("data-action") &&
      node.getAttribute("data-action") === "detail",
    );
    assert.ok(detailButton, "old tool item must expose detail");
    detailButton.click();
    await waitFor(
      () =>
        page.byId("detail-panel").hidden === false &&
        page.byId("detail-event-key").textContent === "F10:node-N3-R1:5",
      "old detail panel",
    );
    const link = findFirst(page.byId("detail-evidence"), (node) =>
      node.hasAttribute("data-evidence-link"),
    );
    assert.ok(link, "evidenceRef must render as a link in detail");
    assert.equal(link.getAttribute("href"), "evidence://legacy/old-data#call-5");
    assert.equal(page.byId("detail-time").textContent, "+0ms");
  });

  // ------------------------------------------------------------------
  // 7. Aggregate UI booleans and request accounting
  // ------------------------------------------------------------------
  const narrowKeys = [
    "static-viewport",
    "static-responsive-css",
    "static-wrap-css",
    "dom-long-record",
  ];
  const detailKeys = [
    "detail-open",
    "detail-jump-call-to-result",
    "detail-jump-result-to-call",
    "detail-close",
    "detail-deep-link",
    "detail-evidence-link",
  ];
  const filterKeys = [
    "golden-execution-initial",
    "golden-failed-filter",
    "golden-audit-approval",
    "track-switch-resets-filter",
    "unauthorized-task-invisible",
    "pagination-pages",
    "empty-task-state",
    "old-data-unknown-and-relative",
    "old-data-pending-and-orphan",
    "old-data-filter-unavailable-notice",
  ];

  const narrowScreenUsable = narrowKeys.every((key) => checks[key] === true);
  const detailNavigationUsable = detailKeys.every((key) => checks[key] === true);
  const filterAndEmptyStateUsable = filterKeys.every((key) => checks[key] === true);

  const requestSummary = { total: 0, byMethod: {} };
  for (const page of pages) {
    for (const request of page.requests) {
      requestSummary.total += 1;
      requestSummary.byMethod[request.method] =
        (requestSummary.byMethod[request.method] || 0) + 1;
    }
  }

  const ok =
    errors.length === 0 &&
    narrowScreenUsable &&
    detailNavigationUsable &&
    filterAndEmptyStateUsable;

  const result = {
    ok,
    root,
    labels,
    ui: {
      narrowScreenUsable,
      detailNavigationUsable,
      filterAndEmptyStateUsable,
    },
    checks,
    errors,
    requests: requestSummary,
  };
  process.stdout.write(JSON.stringify(result, null, 2) + "\n");
  process.exitCode = ok ? 0 : 1;
}

main().catch((error) => {
  process.stderr.write(
    JSON.stringify({ ok: false, fatal: String(error && error.stack ? error.stack : error) }) + "\n",
  );
  process.exitCode = 1;
});

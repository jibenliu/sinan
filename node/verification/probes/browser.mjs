// One isolated browser per batch. Only this bundled document can be routed.
import { session } from "./session.mjs";
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { performance } from "node:perf_hooks";
import { pathToFileURL } from "node:url";

const app = readFileSync(new URL("../../../quality/acceptance/probes/app.html", import.meta.url), "utf8");
const { chromium } = createRequire(import.meta.url)(process.argv[2]);
const origin = "http://127.0.0.1";
const timeout = () => Object.assign(new Error(), { code: "STEP_TIMEOUT" });

async function step(trace, spec, fn) {
  const entry = { id: spec.id, evidence: {}, durationMs: 0 };
  trace.push(entry);
  const start = performance.now();
  let timer;
  try {
    const deadline = new Promise((_, reject) => {
      timer = setTimeout(() => reject(timeout()), spec.timeoutMs);
    });
    await Promise.race([fn(entry), deadline]);
  } finally {
    clearTimeout(timer);
    entry.durationMs = Math.ceil(performance.now() - start);
  }
}

async function click(page, entry, spec, name, id) {
  const role = page.getByRole("button", { name, exact: true });
  for (const branch of spec.fallbacks) {
    const target = branch === "role" ? role : page.locator("#" + id);
    if (await target.isVisible()) {
      entry.branch = branch;
      if (spec.tap) await target.tap();
      else await target.click();
      return;
    }
  }
  throw Object.assign(new Error(), { code: "LOCATOR_UNAVAILABLE" });
}

export async function wheel(page, entry, spec) {
  // Read geometry before the result exists. SVG paths consist of one arc and
  // two radii. Reading the transformed drawing avoids consulting app variables.
  const geometry = await page.evaluate(() => {
    const board = document.querySelector("#wheel");
    const { x, y, width, height } = board.getBoundingClientRect();
    const pointer = document.querySelector("#pointer").getBoundingClientRect();
    const angle = (dx, dy) => (Math.atan2(dx, -dy) * 180 / Math.PI + 360) % 360;
    const pointerDeg = angle(pointer.x + pointer.width/2 - x - width/2, pointer.y + pointer.height/2 - y - height/2);
    const { width: vw, height: vh } = board.viewBox.baseVal;
    const sectors = Array.from(board.querySelectorAll("g"), group => {
      const path = group.querySelector("path");
      const start = path.getPointAtLength(0);
      const radius = Math.hypot(start.x - vw/2, start.y - vh/2);
      const end = path.getPointAtLength(path.getTotalLength() - 2 * radius);
      const degrees = p => Math.round(angle(p.x - vw/2, p.y - vh/2) * 100) / 100;
      return [degrees(start) % 360, degrees(end) % 360 || 360, group.querySelector("text").textContent];
    });
    // Capture frames independently, starting at the user gesture.
    window.sampled = false;
    window.samples = [];
    const previousRound = document.querySelector("#result").dataset.round;
    document.querySelector("#spin").addEventListener("click", () => {
      let stopped = 0;
      const sample = () => {
        const matrix = new DOMMatrixReadOnly(getComputedStyle(board).transform);
        const degrees = (Math.atan2(matrix.b, matrix.a) * 180 / Math.PI + 360) % 360;
        window.samples.push(Math.round(degrees * 100) / 100);
        if (document.querySelector("#result").dataset.round !== previousRound) stopped++;
        if (stopped < 3) requestAnimationFrame(sample);
        else window.sampled = true;
      };
      sample();
    }, {once: true, capture: true});
    return { pointerDeg, sectors };
  });
  await click(page, entry, spec, "抽奖", "spin");
  entry.evidence.click = { target: "spin" };
  await page.waitForFunction(() => window.sampled);
  const series = await page.evaluate(() => window.samples);
  Object.assign(entry.evidence, {
    geometry: { ...geometry, rotationDeg: series.at(-1) },
    angleSeries: series,
    resultText: await page.locator("#result").innerText(),
    screenshot: (await page.screenshot({ type: "png" })).toString("base64"),
  });
}

async function filter(page, entry, spec) {
  const button = page.locator("#filter");
  const before = await button.getAttribute("aria-pressed");
  if (spec) await click(page, entry, spec, "筛选", "filter");
  else await button.click();
  if (spec) entry.evidence.interaction = { target: "filter", before };
  entry.evidence.filterState = await button.getAttribute("aria-pressed");
  if (before !== "false" || entry.evidence.filterState !== "true") {
    throw Object.assign(new Error(), { code: "FILTER_NOT_APPLIED" });
  }
}

async function pages(page, limit, visit) {
  const trail = [], pages = [];
  for (let n = 1; n <= limit; n++) {
    if (n > 1) await page.getByRole("button", { name: "下一页" }).click();
    trail.push(Number(await page.locator("#number").innerText()));
    pages.push(await page.locator("li:visible").allInnerTexts());
    if (visit) await visit(n);
    if (await page.locator("#next").isDisabled()) break;
  }
  if (trail.length !== limit || trail.some((n, i) => n !== i + 1) ||
      !await page.locator("#next").isDisabled()) {
    throw Object.assign(new Error(), { code: "PAGE_TRAIL_INCOMPLETE" });
  }
  return { trail, pages };
}

async function download(page, entry, number) {
  entry.branch = "completionEvent";
  // Arm the completion listener before the single click, including async UIs.
  const [file] = await Promise.all([
    page.waitForEvent("download"),
    page.locator("#download").click(),
  ]);
  if (await file.failure()) throw Object.assign(new Error(), { code: "DOWNLOAD_FAILED" });
  const data = readFileSync(await file.path());
  if (data.length > 65536) throw Object.assign(new Error(), { code: "FILE_LIMIT" });
  entry.content = data.toString("base64");
  entry.evidence.downloadEvent = { page: number, clicks: 1, bytes: data.length };
  entry.evidence.artifactDigest = "sha256:" + createHash("sha256").update(data).digest("hex");
}

export async function openContext(browser, { fixture, config, trial }) {
  const [width, height] = fixture.viewport ?? [1024, 768];
  const context = await browser.newContext({
    viewport: { width, height }, deviceScaleFactor: 1, acceptDownloads: true,
    isMobile: fixture.mobile === true, hasTouch: fixture.mobile === true,
    locale: "zh-CN", timezoneId: "UTC", serviceWorkers: "block",
  });
  await context.route("**/*", route => {
    const req = route.request();
    if (req.method() === "GET" && [origin + "/", origin + "/view"].includes(req.url())) {
      return route.fulfill({ contentType: "text/html; charset=utf-8", body: app });
    }
    return route.abort();
  });
  // The application needs the initial labels, never the session oracle or fault controls.
  const inputFixture = fixture.prizes ? { prizes: fixture.prizes } : fixture;
  await context.addInitScript(input => { window.input = input; }, { fixture: inputFixture, config, trial });
  return context;
}

async function execute(browser, job) {
  const { fixture, steps } = job;
  const context = await openContext(browser, job);
  const trace = [];
  try {
    const page = await context.newPage();
    const fileStep = steps.find(s => s.actionRef === "browser.download@1");
    for (const spec of steps) {
      page.setDefaultTimeout(spec.timeoutMs);
      if (spec.actionRef === "file.parseCsv@1") continue; // Python's strict CSV reader.
      if (spec.actionRef === "browser.download@1") continue; // Consumes pages as they are visited.
      const walk = spec.actionRef === "browser.pages@1";
      const budget = walk ? { ...spec, timeoutMs: spec.timeoutMs + fileStep.timeoutMs * fixture.pages.length } : spec;
      await step(trace, budget, async entry => {
        switch (spec.actionRef) {
          case "browser.open@1":
          case "browser.menu@1": {
            const menu = spec.actionRef === "browser.menu@1";
            await page.goto(origin + (menu ? "/" : "/view"));
            if (menu) await click(page, entry, spec, "打开", "menu");
            await page.locator("main").waitFor({ state: "visible" });
            entry.evidence.navigation = { menu, ...page.viewportSize() };
            if (await page.getByRole("alert").isVisible()) {
              throw Object.assign(new Error(), { code: "APP_ERROR" });
            }
            break;
          }
          case "wheel.spin@1": return wheel(page, entry, spec);
          case "wheel.session@1": return session(page, entry, fixture, wheel);
          case "project.paging@1": {
            if (fixture.filter) await filter(page, entry);
            else entry.evidence.filterState = await page.locator("#filter").getAttribute("aria-pressed");
            const rows = fixture.filter ? fixture[fixture.filter] : fixture.rows;
            const result = await pages(page, Math.ceil(rows.length / fixture.pageSize));
            entry.evidence.browserTrace = result.trail;
            entry.evidence.visibleIds = result.pages;
            break;
          }
          case "browser.filter@1": return filter(page, entry, spec);
          case "browser.pages@1": {
            entry.branch = "nextButton";
            const result = await pages(page, fixture.pages.length, n =>
              step(trace, fileStep, item => download(page, item, n)));
            entry.evidence.pageTrail = result.trail;
            break;
          }
          default: throw Object.assign(new Error(), { code: "UNAVAILABLE_ACTION" });
        }
      });
      if (walk) {
        const walkEntry = trace.find(item => item.id === spec.id);
        const downloads = trace.filter(item => item.id === fileStep.id);
        const waiting = downloads.reduce((total, item) => total + item.durationMs, 0);
        walkEntry.durationMs = Math.max(0, walkEntry.durationMs - waiting);
        if (walkEntry.durationMs > spec.timeoutMs) throw timeout();
      }
    }
    return { trace };
  } catch (error) {
    return { trace, reason: error.name === "TimeoutError" ? "STEP_TIMEOUT" : error.code || "DRIVER_ERROR" };
  } finally {
    await context.close();
  }
}

export function launch() {
  return chromium.launch({
    executablePath: process.argv[3], headless: true, timeout: 10000,
    args: ["--no-first-run", "--disable-background-networking", "--disable-component-update",
      "--disable-sync", "--disable-features=Translate,MediaRouter", "--host-resolver-rules=MAP * ~NOTFOUND"],
  });
}

if (pathToFileURL(process.argv[1]).href === import.meta.url) {
  const jobs = JSON.parse(readFileSync(0, "utf8"));
  const browser = await launch();
  try {
    const results = [];
    for (const job of jobs) results.push(await execute(browser, job));
    process.stdout.write(JSON.stringify({ version: browser.version(), results }));
  } finally {
    await browser.close();
  }
}

/*
 * Dev-only UI Stage 1 browser harness helpers.
 *
 * Uses playwright-core with the system Chrome (no browser download). Never
 * imported by the runtime web image and never required by clients/web.
 */

import { spawn, spawnSync } from "node:child_process";
import crypto from "node:crypto";
import fs from "node:fs";
import fsp from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";

import { chromium } from "playwright-core";

export const UI_DIR = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
export const REPO_ROOT = path.resolve(UI_DIR, "..", "..");
export const UI_ARTIFACTS = path.join(REPO_ROOT, ".artifacts", "ui");
export const EVIDENCE_DIR = path.join(UI_ARTIFACTS, "stage1");
export const FIXTURE_SCRIPT = path.join(UI_DIR, "run_fixture.py");
export const SMOKE_DIR = path.join(UI_ARTIFACTS, ".smoke");
export const AXE_PATH = path.join(UI_DIR, "node_modules/axe-core/axe.min.js");
export const DEFAULT_CHROME =
  "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome";
export const CHROME_PATH = process.env.AC_UI_CHROME || DEFAULT_CHROME;
export const FIXED_VIEWPORTS = Object.freeze({
  desktop: { name: "1440x900", width: 1440, height: 900 },
  mobile: { name: "390x844", width: 390, height: 844 },
  spot: { name: "1024x768", width: 1024, height: 768 },
});
export const THEMES = Object.freeze(["light", "dark"]);
export const LANGS = Object.freeze(["zh", "en"]);

export function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

export function assert(condition, message) {
  if (!condition) throw new Error(message);
}

export function sha256Text(value) {
  return crypto.createHash("sha256").update(value).digest("hex");
}

export function sha256File(filePath) {
  return crypto.createHash("sha256").update(fs.readFileSync(filePath)).digest("hex");
}

export function relPath(filePath) {
  const rel = path.relative(REPO_ROOT, filePath);
  // Historical metadata can live outside the checkout. Never embed its local path.
  if (rel.startsWith(`..${path.sep}`) && process.env.SINAN_UI_HISTORY) {
    const archived = path.relative(process.env.SINAN_UI_HISTORY, filePath);
    if (!archived.startsWith(`..${path.sep}`)) return archived.split(path.sep).join("/");
  }
  return rel.split(path.sep).join("/");
}

export function runSync(command, args, options = {}) {
  const result = spawnSync(command, args, {
    cwd: options.cwd || REPO_ROOT,
    encoding: "utf8",
    maxBuffer: 32 * 1024 * 1024,
    env: { ...process.env, ...(options.env || {}) },
    timeout: options.timeoutMs || 60000,
  });
  return {
    command: [command, ...args].join(" "),
    status: result.status,
    stdout: (result.stdout || "").trim(),
    stderr: (result.stderr || "").trim(),
    error: result.error ? String(result.error) : null,
  };
}

export function hashTree(rootDir, { exclude = [] } = {}) {
  const files = [];
  const excluded = new Set(exclude);
  const walk = (dir) => {
    for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
      const rel = path.relative(rootDir, path.join(dir, entry.name)).split(path.sep).join("/");
      if (excluded.has(entry.name) || excluded.has(rel)) continue;
      if (entry.name === "node_modules" || entry.name === "__pycache__" || entry.name === ".smoke") continue;
      const full = path.join(dir, entry.name);
      if (entry.isDirectory()) walk(full);
      else if (entry.isFile() && !entry.name.endsWith(".pyc") && entry.name !== ".DS_Store") {
        files.push(rel);
      }
    }
  };
  if (!fs.existsSync(rootDir)) return { files: 0, bytes: 0, sha256: null };
  walk(rootDir);
  files.sort();
  const hash = crypto.createHash("sha256");
  let bytes = 0;
  for (const rel of files) {
    const full = path.join(rootDir, rel);
    hash.update(rel);
    hash.update("\0");
    hash.update(fs.readFileSync(full));
    hash.update("\0");
    bytes += fs.statSync(full).size;
  }
  return { files: files.length, bytes, sha256: hash.digest("hex") };
}

function parseShortstat(text) {
  const value = (text || "").trim();
  const match = value.match(/(\d+) files? changed(?:, (\d+) insertions?\(\+\))?(?:, (\d+) deletions?\(-\))?/);
  return {
    text: value,
    files: match ? Number(match[1]) : 0,
    insertions: match && match[2] ? Number(match[2]) : 0,
    deletions: match && match[3] ? Number(match[3]) : 0,
  };
}

function parseNameStatus(text) {
  const entries = [];
  for (const line of (text || "").split("\n").filter(Boolean)) {
    const parts = line.split("\t");
    const status = parts[0] || "";
    if (status.startsWith("R") && parts.length >= 3) {
      entries.push({ status: "R", path: parts[2], from: parts[1] });
    } else if (parts.length >= 2) {
      entries.push({ status: status.charAt(0), path: parts[1] });
    }
  }
  return entries;
}

export function loadTestBaseline() {
  return JSON.parse(fs.readFileSync(path.join(UI_DIR, "test_baseline.json"), "utf8"));
}

export function gitBaseline() {
  // A source archive can live inside an unrelated checkout. Never record that checkout.
  const git = (...args) => fs.existsSync(path.join(REPO_ROOT, ".git"))
    ? runSync("git", args)
    : { status: null, stdout: "" };
  const head = git("rev-parse", "HEAD");
  const writeTree = git("write-tree");
  const status = git("status", "--porcelain=v1");
  const indexTree = writeTree.status === 0 ? writeTree.stdout : null;
  const statusLines = status.stdout ? status.stdout.split("\n").filter(Boolean) : [];
  const untrackedPaths = statusLines.filter((line) => line.startsWith("??")).map((line) => line.slice(3));
  const untrackedBytes = untrackedPaths.reduce((sum, rel) => {
    const full = path.join(REPO_ROOT, rel);
    try {
      return sum + fs.statSync(full).size;
    } catch {
      return sum;
    }
  }, 0);

  const baseTree = loadTestBaseline().stage0Tree;
  assert(/^[0-9a-f]{40}$/.test(baseTree), "invalid Stage 0 tree ID");
  const baseTreeExists = git("cat-file", "-t", baseTree).stdout === "tree";
  const diffShortstat = (args) => parseShortstat(git("diff", "--shortstat", ...args).stdout);
  const diffNameStatus = (args) => parseNameStatus(git("diff", "--name-status", ...args).stdout);

  const baseToIndex = baseTreeExists && indexTree
    ? { ...diffShortstat([baseTree, indexTree]), entries: diffNameStatus([baseTree, indexTree]) }
    : { text: "base tree unavailable", files: 0, insertions: 0, deletions: 0, entries: [] };
  // `git diff <baseTree>` compares the base tree with the current working tree
  // for index-tracked paths; untracked files are counted separately below.
  const baseToWorkingTracked = baseTreeExists
    ? { ...diffShortstat([baseTree]), entries: diffNameStatus([baseTree]) }
    : { text: "base tree unavailable", files: 0, insertions: 0, deletions: 0, entries: [] };
  const indexToWorking = {
    ...diffShortstat([]),
  };

  const changedMap = new Map();
  for (const entry of baseToWorkingTracked.entries) {
    const prior = changedMap.get(entry.path);
    changedMap.set(entry.path, { status: entry.status, from: entry.from || null, prior });
  }
  for (const rel of untrackedPaths) {
    if (!changedMap.has(rel)) changedMap.set(rel, { status: "??", from: null, untracked: true });
  }
  const countStatus = (statusChar) => Array.from(changedMap.values()).filter((item) => item.status === statusChar).length;
  const changedSummary = {
    total: changedMap.size,
    tracked: baseToWorkingTracked.entries.length,
    untracked: untrackedPaths.length,
    untrackedBytes,
    added: countStatus("A"),
    modified: countStatus("M"),
    deleted: countStatus("D"),
    renamed: countStatus("R"),
    untrackedStatus: countStatus("??"),
  };
  const workingTreeDigests = {
    web: hashTree(path.join(REPO_ROOT, "clients/web")),
    coordinator: hashTree(path.join(REPO_ROOT, "services/coordinator")),
    harness: hashTree(UI_DIR),
    docsPilot: hashTree(path.join(REPO_ROOT, "docs/pilot")),
  };
  return {
    base: {
      commit: head.stdout || null,
      tree: baseTree,
      treeExists: baseTreeExists,
      source: "quality/ui/test_baseline.json#stage0Tree",
    },
    candidate: {
      indexTree,
      workingTreeDigests,
      baseToIndex: {
        shortstat: baseToIndex.text,
        files: baseToIndex.files,
        insertions: baseToIndex.insertions,
        deletions: baseToIndex.deletions,
        added: baseToIndex.entries.filter((e) => e.status === "A").length,
        modified: baseToIndex.entries.filter((e) => e.status === "M").length,
        deleted: baseToIndex.entries.filter((e) => e.status === "D").length,
        renamed: baseToIndex.entries.filter((e) => e.status === "R").length,
      },
      baseToWorkingTree: {
        shortstat: baseToWorkingTracked.text,
        files: baseToWorkingTracked.files,
        insertions: baseToWorkingTracked.insertions,
        deletions: baseToWorkingTracked.deletions,
        trackedFiles: baseToWorkingTracked.entries.length,
        untrackedFiles: untrackedPaths.length,
      },
      indexToWorkingTree: {
        shortstat: indexToWorking.text,
        files: indexToWorking.files,
        insertions: indexToWorking.insertions,
        deletions: indexToWorking.deletions,
        untrackedCount: untrackedPaths.length,
        untrackedBytes,
        clean: status.status === 0 ? indexToWorking.files === 0 && untrackedPaths.length === 0 : null,
      },
      changedFiles: changedSummary,
      dirtyPaths: status.status === 0 ? statusLines.length : null,
      statusDigest: status.status === 0 ? sha256Text(statusLines.join("\n")) : null,
    },
  };
}

export function environmentInfo() {
  const chromeVersion = fs.existsSync(CHROME_PATH)
    ? runSync(CHROME_PATH, ["--version"]).stdout
    : null;
  return {
    node: process.version,
    platform: `${process.platform}-${process.arch}`,
    npm: runSync("npm", ["--version"]).stdout || null,
    python: runSync("python3", ["--version"]).stdout || null,
    chromeExecutable: path.basename(CHROME_PATH),
    chromeVersion,
    playwrightCore: JSON.parse(
      fs.readFileSync(path.join(UI_DIR, "node_modules/playwright-core/package.json"), "utf8")
    ).version,
    axeCore: JSON.parse(
      fs.readFileSync(path.join(UI_DIR, "node_modules/axe-core/package.json"), "utf8")
    ).version,
    timezone: "Asia/Shanghai",
    reducedMotion: "reduce",
    serviceWorkers: "blocked",
    deviceScaleFactor: 1,
    headless: true,
  };
}

// -- fixture lifecycle -----------------------------------------------------

export async function startFixture({ timeoutMs = 90000, extraArgs = [] } = {}) {
  if (process.env.AC_UI_STATE_FILE) {
    const statePath = path.resolve(process.env.AC_UI_STATE_FILE);
    const state = JSON.parse(fs.readFileSync(statePath, "utf8"));
    return {
      state,
      statePath,
      reused: true,
      stop: async () => {},
      log: async () => "<reused external fixture>",
    };
  }
  await fsp.mkdir(SMOKE_DIR, { recursive: true });
  const runDir = await fsp.mkdtemp(path.join(SMOKE_DIR, `harness-${process.pid}-`));
  const statePath = path.join(runDir, "fixture-state.json");
  const logPath = path.join(runDir, "fixture.log");
  const logStream = fs.createWriteStream(logPath, { flags: "a" });
  const child = spawn(
    "python3",
    [FIXTURE_SCRIPT, "--serve", "--state-file", statePath, ...extraArgs],
    { cwd: REPO_ROOT, env: process.env, stdio: ["ignore", "pipe", "pipe"] }
  );
  child.stdout.on("data", (chunk) => logStream.write(chunk));
  child.stderr.on("data", (chunk) => logStream.write(chunk));
  let exited = null;
  child.on("exit", (code, signal) => {
    exited = { code, signal };
  });
  const readLog = async () => {
    try {
      return await fsp.readFile(logPath, "utf8");
    } catch {
      return "<no fixture log>";
    }
  };
  const stop = async () => {
    if (child.exitCode === null && !child.killed) {
      child.kill("SIGTERM");
      const deadline = Date.now() + 12000;
      while (child.exitCode === null && Date.now() < deadline) {
        await sleep(100);
      }
      if (child.exitCode === null) {
        child.kill("SIGKILL");
        await sleep(300);
      }
    }
    logStream.end();
    await sleep(100);
    try {
      await fsp.rm(runDir, { recursive: true, force: true });
    } catch {
      // best-effort temp cleanup
    }
    try {
      const remaining = await fsp.readdir(SMOKE_DIR);
      if (remaining.length === 0) await fsp.rmdir(SMOKE_DIR);
    } catch {
      // best-effort empty dir cleanup
    }
  };
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    if (fs.existsSync(statePath)) {
      try {
        const raw = await fsp.readFile(statePath, "utf8");
        const state = JSON.parse(raw);
        if (state.fixtureReady === true) {
          return { state, statePath, logPath, reused: false, stop, log: readLog };
        }
      } catch {
        // state file may be mid-write; retry
      }
    }
    if (exited) {
      const log = await readLog();
      await stop();
      throw new Error(
        `fixture exited before ready (code=${exited.code}, signal=${exited.signal}):\n${log.slice(-4000)}`
      );
    }
    await sleep(150);
  }
  const log = await readLog();
  await stop();
  throw new Error(`fixture did not become ready within ${timeoutMs}ms:\n${log.slice(-4000)}`);
}

// -- browser lifecycle -----------------------------------------------------

export async function launchBrowser({ extraArgs = [] } = {}) {
  if (!fs.existsSync(CHROME_PATH)) {
    throw new Error(
      `system Chrome not found at ${CHROME_PATH}; set AC_UI_CHROME or install Google Chrome (no browser download is performed)`
    );
  }
  const args = [
    "--no-first-run",
    "--no-default-browser-check",
    "--disable-background-networking",
    "--disable-component-update",
    "--disable-sync",
    "--force-color-profile=srgb",
    "--metrics-recording-only",
    "--disable-features=Translate,MediaRouter,OptimizationHints,InterestFeedContentSuggestions",
    "--hide-scrollbars=false",
    ...extraArgs,
  ];
  const browser = await chromium.launch({
    executablePath: CHROME_PATH,
    headless: true,
    args,
  });
  return { browser, version: browser.version(), args };
}

export async function openActorPage(
  browser,
  state,
  actorName,
  {
    viewport = FIXED_VIEWPORTS.desktop,
    lang = "en",
    theme = "light",
    pauseClock = false,
  } = {}
) {
  const actor = state.actors[actorName];
  assert(actor, `unknown fixture actor: ${actorName}`);
  const context = await browser.newContext({
    viewport: { width: viewport.width, height: viewport.height },
    deviceScaleFactor: 1,
    locale: lang === "zh" ? "zh-CN" : "en-US",
    timezoneId: state.timezone || "Asia/Shanghai",
    colorScheme: theme === "dark" ? "dark" : "light",
    reducedMotion: "reduce",
    serviceWorkers: "block",
    extraHTTPHeaders: actor.headers,
    acceptDownloads: false,
  });
  const page = await context.newPage();
  page.setDefaultTimeout(20000);
  const diag = {
    actor: actorName,
    consoleErrors: [],
    pageErrors: [],
    requestFailures: [],
    httpErrors: [],
    requests: [],
    responses: [],
  };
  page.__diag = diag;
  page.on("console", (message) => {
    if (message.type() === "error") {
      diag.consoleErrors.push(message.text());
    }
  });
  page.on("pageerror", (error) => {
    diag.pageErrors.push(String(error && error.message ? error.message : error));
  });
  page.on("requestfailed", (request) => {
    const failure = request.failure();
    diag.requestFailures.push({
      method: request.method(),
      url: request.url(),
      error: failure ? failure.errorText : "unknown",
    });
  });
  page.on("request", (request) => {
    const entry = {
      method: request.method(),
      url: request.url(),
      resourceType: request.resourceType(),
      postData: request.postData() || null,
    };
    diag.requests.push(entry);
  });
  page.on("response", (response) => {
    diag.responses.push({ status: response.status(), url: response.url() });
    if (response.status() >= 400) {
      diag.httpErrors.push({ status: response.status(), url: response.url() });
    }
  });
  await page.clock.install({ time: new Date(state.fixedNow) });
  if (pauseClock) {
    await page.clock.pauseAt(new Date(state.fixedNow));
  }
  return { context, page, diag };
}

export async function freezeClock(page, state) {
  try {
    await page.clock.pauseAt(new Date(state.fixedNow));
  } catch {
    // Clock pause is best-effort for deterministic screenshots; checks do not rely on it.
  }
}

export async function resumeClock(page) {
  try {
    await page.clock.resume();
  } catch {
    // ignore
  }
}

export function urlFor(state, options = {}) {
  const params = new URLSearchParams();
  const order = [
    "lang",
    "theme",
    "view",
    "project",
    "scenario",
    "step",
    "task",
    "approval",
  ];
  for (const key of order) {
    if (options[key] !== undefined && options[key] !== null && options[key] !== "") {
      params.set(key, String(options[key]));
    }
  }
  if (options.legacy) params.set("legacy", "1");
  for (const [key, value] of Object.entries(options.extra || {})) {
    if (value !== undefined && value !== null && value !== "") {
      params.set(key, String(value));
    }
  }
  const query = params.toString();
  return `${state.webUrl}/${query ? `?${query}` : ""}`;
}

export async function waitForConsole(page, timeoutMs = 20000) {
  const deadline = Date.now() + timeoutMs;
  let last = null;
  while (Date.now() < deadline) {
    try {
      last = await page.evaluate(() => {
        const root = document.querySelector("#consoleRoot");
        const legacy = document.querySelector("#legacyShell");
        const rootText = root ? (root.innerText || "").trim() : "";
        // Stage 6A: #legacyShell can remain display:block in workspace mode with all
        // legacy sections hidden (empty main padding only). Count it as visible only
        // when it actually renders legacy text/content.
        const legacyVisible = Boolean(
          legacy &&
            !legacy.hidden &&
            getComputedStyle(legacy).display !== "none" &&
            legacy.getBoundingClientRect().height > 0 &&
            (legacy.innerText || "").trim().length > 0
        );
        return {
          hasRoot: Boolean(root),
          rootChildren: root ? root.children.length : 0,
          rootTextLen: rootText.length,
          legacyVisible,
          readyState: document.readyState,
        };
      });
      if (last.hasRoot && last.rootChildren > 0 && last.rootTextLen > 0 && !last.legacyVisible) {
        return last;
      }
    } catch (error) {
      last = { error: String(error) };
    }
    await sleep(100);
  }
  throw new Error(`console did not become ready: ${JSON.stringify(last)}`);
}

export async function waitForLegacy(page, timeoutMs = 20000) {
  await page.waitForFunction(
    () => {
      const shell = document.querySelector("#legacyShell");
      const display = document.querySelector("#identityDisplay");
      return Boolean(
        shell &&
          !shell.hidden &&
          getComputedStyle(shell).display !== "none" &&
          shell.getBoundingClientRect().height > 0 &&
          display &&
          (display.textContent || "").trim().length > 0
      );
    },
    { timeout: timeoutMs }
  );
}

export async function settle(page, { waitMs = 350 } = {}) {
  await page.waitForLoadState("domcontentloaded").catch(() => {});
  await page.waitForLoadState("networkidle", { timeout: 8000 }).catch(() => {});
  await page.waitForTimeout(waitMs);
}

export async function visibleText(page) {
  return page.evaluate(() => {
    const root = document.querySelector("#consoleRoot");
    const legacy = document.querySelector("#legacyShell");
    const legacyVisible = Boolean(
      legacy &&
        !legacy.hidden &&
        getComputedStyle(legacy).display !== "none" &&
        legacy.getBoundingClientRect().height > 0 &&
        (legacy.innerText || "").trim().length > 0
    );
    if (root && root.children.length > 0 && !legacyVisible) {
      return (root.innerText || "").trim();
    }
    return (document.body.innerText || "").trim();
  });
}

export function containsGoalJson(text) {
  const patterns = [
    /"instructionRef"\s*:/,
    /"acceptanceRefs"\s*:/,
    /"sourceRefs"\s*:/,
    /"clauseId"\s*:/,
    /"polarity"\s*:\s*"(?:ALLOW|DENY)"/,
    /"allow"\s*:\s*\[/,
    /"deny"\s*:\s*\[/,
    /\\"instructionRef\\"\s*:/,
  ];
  return patterns.filter((pattern) => pattern.test(text)).map((pattern) => String(pattern));
}

export async function screenshot(page, filePath, { fullPage = false } = {}) {
  await fsp.mkdir(path.dirname(filePath), { recursive: true });
  await page.screenshot({
    path: filePath,
    fullPage,
    animations: "disabled",
    caret: "hide",
    scale: "css",
  });
  const stat = await fsp.stat(filePath);
  return {
    path: relPath(filePath),
    absolutePath: filePath,
    bytes: stat.size,
    sha256: sha256File(filePath),
  };
}

// -- page audits -----------------------------------------------------------

export async function layoutAudit(page) {
  return page.evaluate(() => {
    const vw = window.innerWidth;
    const vh = window.innerHeight;
    const doc = document.documentElement;
    const body = document.body;
    const scrollWidth = Math.max(doc ? doc.scrollWidth : 0, body ? body.scrollWidth : 0);
    const scrollHeight = Math.max(doc ? doc.scrollHeight : 0, body ? body.scrollHeight : 0);
    const isVisible = (el) => {
      const style = getComputedStyle(el);
      const rect = el.getBoundingClientRect();
      if (style.display === "none" || style.visibility === "hidden" || Number(style.opacity) === 0) {
        return false;
      }
      if (rect.width <= 0 || rect.height <= 0) return false;
      if (el.closest("[hidden]")) return false;
      return true;
    };
    const describe = (el) => {
      const rect = el.getBoundingClientRect();
      const text = (el.innerText || el.getAttribute("aria-label") || el.value || "")
        .replace(/\s+/g, " ")
        .trim()
        .slice(0, 70);
      return {
        tag: el.tagName.toLowerCase(),
        id: el.id || null,
        cls: typeof el.className === "string" ? el.className.slice(0, 100) : "",
        type: el.getAttribute("type"),
        role: el.getAttribute("role"),
        ariaLabel: el.getAttribute("aria-label"),
        inLegacy: Boolean(el.closest && el.closest("#legacyShell")),
        text,
        rect: {
          x: Math.round(rect.x * 10) / 10,
          y: Math.round(rect.y * 10) / 10,
          width: Math.round(rect.width * 10) / 10,
          height: Math.round(rect.height * 10) / 10,
          right: Math.round(rect.right * 10) / 10,
          bottom: Math.round(rect.bottom * 10) / 10,
        },
      };
    };
    // Controls inside an internal horizontal scroll container (e.g. the Stage 4
    // mobile workbench nav or a code/diff <pre>) may extend beyond the viewport
    // while the page itself does not overflow; they are reachable by scrolling
    // that container and are not "clipped primary" defects.
    const inInternalXScroll = (el) => {
      let node = el.parentElement;
      while (node && node !== document.body && node !== document.documentElement) {
        const style = getComputedStyle(node);
        if (/(auto|scroll)/.test(style.overflowX) && node.scrollWidth > node.clientWidth + 1) return true;
        node = node.parentElement;
      }
      return false;
    };
    const controls = Array.from(
      document.querySelectorAll(
        'button, a[href], input:not([type="hidden"]), select, textarea, [role="button"], [role="tab"], [role="link"], [role="menuitem"]'
      )
    ).filter(isVisible);
    const clipped = controls.filter((el) => {
      const rect = el.getBoundingClientRect();
      return (rect.left < -1 || rect.right > vw + 1) && !inInternalXScroll(el);
    });
    const primarySelector = [
      "button",
      '[role="button"]',
      "nav a",
      "nav button",
      ".ac-button",
      ".ac-nav-item",
      ".ac-mobile-nav a",
      ".ac-mobile-nav button",
      ".ac-primary",
      ".ac-icon-button",
      "input:not([type=hidden])",
      "select",
      "textarea",
      ".ac-input",
      ".ac-select",
      "label.ac-toggle",
    ].join(",");
    const primaries = Array.from(document.querySelectorAll(primarySelector))
      .filter(isVisible)
      .filter((el, index, list) => list.indexOf(el) === index);
    // A checkbox/radio inside a <label> inherits the label's clickable area; do
    // not report the 20px native input as the touch target.
    const touchCandidates = primaries
      .map((el) => {
        if (
          el.matches &&
          el.matches('input[type="checkbox"], input[type="radio"]')
        ) {
          return el.closest("label") || el;
        }
        return el;
      })
      .filter((el, index, list) => list.indexOf(el) === index);
    const smallTargets = touchCandidates
      .map((el) => ({ el, rect: el.getBoundingClientRect() }))
      .filter(({ rect }) => rect.width < 44 - 0.5 || rect.height < 44 - 0.5)
      .map(({ el }) => describe(el));
    const smallConsoleTargets = smallTargets.filter((item) => !item.inLegacy);
    const smallLegacyTargets = smallTargets.filter((item) => item.inLegacy);
    const primaryClipped = primaries
      .filter((el) => {
        const rect = el.getBoundingClientRect();
        return (rect.left < -1 || rect.right > vw + 1) && !inInternalXScroll(el);
      })
      .map(describe);
    const focusableSelector =
      'a[href], button, input:not([type=hidden]):not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';
    const focusables = Array.from(document.querySelectorAll(focusableSelector)).filter(isVisible);
    const landmarks = {
      main: Boolean(document.querySelector("main, [role=main]")),
      nav: Boolean(document.querySelector("nav, [role=navigation]")),
      header: Boolean(document.querySelector("header, [role=banner]")),
    };
    // Topbar items must not overlap one another (e.g. project/pending/identity
    // squeezed at 1024px). Ancestor/descendant pairs (label > input) are
    // excluded; only distinct topbar items are compared.
    const topbar = document.querySelector("#consoleTopbar");
    let topbarOverlaps = [];
    if (topbar) {
      const items = Array.from(
        topbar.querySelectorAll(
          'button, a[href], input:not([type=hidden]), #consoleIdentity, .ac-project-field'
        )
      ).filter(isVisible);
      for (let i = 0; i < items.length; i += 1) {
        for (let j = i + 1; j < items.length; j += 1) {
          const a = items[i];
          const b = items[j];
          if (a.contains(b) || b.contains(a)) continue;
          const ra = a.getBoundingClientRect();
          const rb = b.getBoundingClientRect();
          const overlapW = Math.min(ra.right, rb.right) - Math.max(ra.left, rb.left);
          const overlapH = Math.min(ra.bottom, rb.bottom) - Math.max(ra.top, rb.top);
          if (overlapW > 2 && overlapH > 2) {
            topbarOverlaps.push({
              a: describe(a),
              b: describe(b),
              overlap: { width: Math.round(overlapW * 10) / 10, height: Math.round(overlapH * 10) / 10 },
            });
          }
        }
      }
    }
    // The console <main> must not keep the legacy global `main` two-column
    // grid from styles.css; the view should fill the main content width.
    const mainEl = document.querySelector("#consoleMain");
    const viewEl = document.querySelector("#consoleView");
    let contentLayout = { hidden: true };
    if (mainEl && viewEl) {
      const mr = mainEl.getBoundingClientRect();
      const vr = viewEl.getBoundingClientRect();
      const mainVisible =
        mr.height > 0 && getComputedStyle(mainEl).display !== "none";
      const viewVisible =
        vr.height > 0 && getComputedStyle(viewEl).display !== "none";
      if (mainVisible && viewVisible) {
        contentLayout = {
          hidden: false,
          main: {
            x: Math.round(mr.x),
            width: Math.round(mr.width),
            display: getComputedStyle(mainEl).display,
            gridTemplateColumns: getComputedStyle(mainEl).gridTemplateColumns,
          },
          view: {
            x: Math.round(vr.x),
            width: Math.round(vr.width),
          },
          widthRatio: Math.round((vr.width / mr.width) * 1000) / 1000,
          leftOffset: Math.round(vr.x - mr.x),
          fullWidth: vr.width >= mr.width * 0.75,
          leftAligned: vr.x - mr.x <= 80,
        };
      }
    }
    return {
      viewport: { width: vw, height: vh },
      scrollWidth,
      scrollHeight,
      horizontalOverflow: scrollWidth > vw + 1,
      overflowPx: Math.max(0, scrollWidth - vw),
      visibleControls: controls.length,
      clippedControls: clipped.map(describe),
      primaryControls: primaries.length,
      smallTargets,
      smallConsoleTargets,
      smallLegacyTargets,
      primaryClipped,
      focusableCount: focusables.length,
      landmarks,
      topbarOverlaps,
      contentLayout,
    };
  });
}

export async function axeScan(page, { include = null } = {}) {
  await page.addScriptTag({ path: AXE_PATH });
  const raw = await page.evaluate(async (selector) => {
    const context = selector ? document.querySelector(selector) || document : document;
    const results = await window.axe.run(context, {
      runOnly: {
        type: "tag",
        values: ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "best-practice"],
      },
      resultTypes: ["violations", "incomplete"],
    });
    const simplify = (items) =>
      items.map((item) => ({
        id: item.id,
        impact: item.impact,
        help: item.help,
        helpUrl: item.helpUrl,
        tags: item.tags,
        nodes: item.nodes.slice(0, 12).map((node) => ({
          target: node.target,
          html: (node.html || "").slice(0, 220),
          failureSummary: (node.failureSummary || "").slice(0, 320),
        })),
        nodeCount: item.nodes.length,
      }));
    return {
      violations: simplify(results.violations || []),
      incomplete: simplify(results.incomplete || []),
      passes: (results.passes || []).length,
    };
  }, include);
  const counts = { critical: 0, serious: 0, moderate: 0, minor: 0 };
  for (const violation of raw.violations) {
    const impact = violation.impact || "minor";
    counts[impact] = (counts[impact] || 0) + 1;
  }
  return {
    counts,
    violations: raw.violations,
    incomplete: raw.incomplete,
    passes: raw.passes,
  };
}

export async function storageAudit(page) {
  return page.evaluate(() => {
    const local = {};
    try {
      for (let i = 0; i < localStorage.length; i += 1) {
        const key = localStorage.key(i);
        local[key] = localStorage.getItem(key);
      }
    } catch (error) {
      local.__error = String(error);
    }
    const session = {};
    try {
      for (let i = 0; i < sessionStorage.length; i += 1) {
        const key = sessionStorage.key(i);
        session[key] = sessionStorage.getItem(key);
      }
    } catch (error) {
      session.__error = String(error);
    }
    const cookies = document.cookie || "";
    return {
      localStorage: local,
      sessionStorage: session,
      cookieNames: cookies
        ? cookies.split(";").map((item) => item.split("=")[0].trim())
        : [],
    };
  });
}

export function storageFindings(storage) {
  const findings = [];
  const localKeys = Object.keys(storage.localStorage || {});
  for (const key of localKeys) {
    if (!key.startsWith("ac.ui.v1")) {
      findings.push(`unexpected localStorage key outside ac.ui.v1: ${key}`);
    }
    const value = String(storage.localStorage[key] ?? "");
    // Server task/approval ids use numeric suffixes (task-1, approval-5). The
    // draft legitimately stores the client-generated idempotency key
    // `ui-task-<uuid>` and goal text, so match server-id shapes, not the bare
    // "task-"/"approval-" prefix (which false-positived on the idempotency key).
    for (const [label, pattern] of [
      ["server task id", /(^|[^-\w])task-\d+\b/i],
      ["server approval id", /(^|[^-\w])approval-\d+\b/i],
    ]) {
      if (pattern.test(value)) {
        findings.push(`localStorage ${key} contains forbidden data marker: ${label}`);
      }
    }
    for (const forbidden of [
      "boundFacts",
      "previewDigest",
      "manifest",
      "X-Authenticated",
      "authorization",
      "Bearer ",
      "evidenceBundle",
      "workspacePreview",
    ]) {
      if (value.includes(forbidden)) {
        findings.push(`localStorage ${key} contains forbidden data marker: ${forbidden}`);
      }
    }
  }
  if (Object.keys(storage.sessionStorage || {}).length > 0) {
    findings.push(`sessionStorage is not empty: ${Object.keys(storage.sessionStorage).join(", ")}`);
  }
  return findings;
}

export function writeRequests(diag, { excludePaths = [] } = {}) {
  return diag.requests.filter((request) => {
    if (!["POST", "PUT", "PATCH", "DELETE"].includes(request.method)) return false;
    const url = new URL(request.url);
    if (!url.pathname.startsWith("/api/")) return false;
    return !excludePaths.some((path) => url.pathname.startsWith(path));
  });
}

export function decisionPosts(diag) {
  return diag.requests.filter((request) => {
    if (request.method !== "POST") return false;
    const url = new URL(request.url);
    return /\/api\/v1\/approvals\/[^/]+\/decisions$/.test(url.pathname);
  });
}

export async function overviewFromApi(page, projectId) {
  return page.evaluate(async (pid) => {
    const response = await fetch(`/api/v1/projects/${encodeURIComponent(pid)}/overview`, {
      headers: { Accept: "application/json" },
      cache: "no-store",
    });
    return { status: response.status, body: await response.json().catch(() => null) };
  }, projectId);
}

export async function approvalFromApi(page, approvalId) {
  return page.evaluate(async (id) => {
    const response = await fetch(`/api/v1/approvals/${encodeURIComponent(id)}`, {
      headers: { Accept: "application/json" },
      cache: "no-store",
    });
    return { status: response.status, body: await response.json().catch(() => null) };
  }, approvalId);
}

export async function taskFromApi(page, taskId) {
  return page.evaluate(async (id) => {
    const response = await fetch(`/api/v1/tasks/${encodeURIComponent(id)}`, {
      headers: { Accept: "application/json" },
      cache: "no-store",
    });
    return { status: response.status, body: await response.json().catch(() => null) };
  }, taskId);
}

export function makeCheckRecorder() {
  const checks = [];
  const record = (id, name, status, details = null) => {
    checks.push({ id, name, status, details });
    const icon = status === "pass" ? "PASS" : status === "fail" ? "FAIL" : status.toUpperCase();
    const suffix = details && status !== "pass" ? ` :: ${JSON.stringify(details).slice(0, 600)}` : "";
    console.log(`  [${icon}] ${name}${suffix}`);
  };
  return {
    checks,
    pass: (id, name, details = null) => record(id, name, "pass", details),
    fail: (id, name, details = null) => record(id, name, "fail", details),
    skip: (id, name, details = null) => record(id, name, "skip", details),
    warn: (id, name, details = null) => record(id, name, "warn", details),
    summary: () => ({
      total: checks.length,
      pass: checks.filter((check) => check.status === "pass").length,
      fail: checks.filter((check) => check.status === "fail").length,
      skip: checks.filter((check) => check.status === "skip").length,
      warn: checks.filter((check) => check.status === "warn").length,
    }),
  };
}

export async function writeJson(filePath, value) {
  await fsp.mkdir(path.dirname(filePath), { recursive: true });
  await fsp.writeFile(filePath, `${JSON.stringify(value, null, 2)}\n`, "utf8");
}

export function pngDimensions(filePath) {
  const buffer = fs.readFileSync(filePath);
  if (buffer.length < 24) return null;
  return { width: buffer.readUInt32BE(16), height: buffer.readUInt32BE(20) };
}

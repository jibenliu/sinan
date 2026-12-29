#!/usr/bin/env node
/* Stage 16 targeted axe probe.
 * Changed views only: Needs/topbar badge, default Overview, and Jump Palette
 * empty-query open (tabs/See more, blocked/expired Overview variant, confirm
 * dialog and handoff are behavior/static-tested, NOT axe-scanned here), at
 * 1440 en light + 390 dark zh. Uses the Stage 7 fixture (real coordinator +
 * web, trusted headers); no route mocks. Read-only (no decisions submitted).
 */
import fs from "node:fs";
import path from "node:path";
import {
  UI_ARTIFACTS,
  startFixture,
  launchBrowser,
  openActorPage,
  urlFor,
  waitForConsole,
  settle,
  axeScan,
  FIXED_VIEWPORTS,
} from "./lib/harness.mjs";

const OUT = process.env.STAGE16_PROBE_OUT || path.join(UI_ARTIFACTS, "stage16", "axe.json");
fs.mkdirSync(path.dirname(OUT), { recursive: true });
const fixture = await startFixture({ extraArgs: ["--stage7"] });
const state = fixture.state;
const { browser } = await launchBrowser();
const results = [];

async function scan(name, actor, { viewport, lang, theme, view, palette = false }) {
  const { context, page } = await openActorPage(browser, state, actor, {
    viewport,
    lang,
    theme,
  });
  await page.goto(urlFor(state, { view, lang, theme, project: "P9" }));
  await waitForConsole(page);
  await settle(page, { waitMs: 700 });
  if (palette) {
    await page.keyboard.press("Control+K");
    await page.locator("#consolePaletteInput").waitFor({ state: "visible", timeout: 10000 });
    await settle(page, { waitMs: 300 });
  }
  const axe = await axeScan(page);
  const serious = axe.violations.filter((v) => ["critical", "serious"].includes(v.impact));
  results.push({
    name,
    actor,
    view,
    viewport: viewport.name,
    lang,
    theme,
    palette,
    counts: axe.counts,
    seriousIds: serious.map((v) => v.id),
    violations: axe.violations.map((v) => ({ id: v.id, impact: v.impact, nodeCount: v.nodeCount })),
  });
  await context.close();
}

const scenarios = [
  ["desktop-needs-en-light", "carol", FIXED_VIEWPORTS.desktop, "en", "light", "needs-you", false],
  ["mobile-needs-zh-dark", "carol", FIXED_VIEWPORTS.mobile, "zh", "dark", "needs-you", false],
  ["desktop-overview-en-light", "carol", FIXED_VIEWPORTS.desktop, "en", "light", "overview", false],
  ["mobile-overview-zh-dark", "carol", FIXED_VIEWPORTS.mobile, "zh", "dark", "overview", false],
  ["desktop-palette-en-light", "carol", FIXED_VIEWPORTS.desktop, "en", "light", "tasks", true],
  ["mobile-palette-zh-dark", "carol", FIXED_VIEWPORTS.mobile, "zh", "dark", "tasks", true],
];

for (const [name, actor, viewport, lang, theme, view, palette] of scenarios) {
  await scan(name, actor, { viewport, lang, theme, view, palette });
}

await browser.close();
await fixture.stop();
const summary = {
  ok: results.every((r) => r.counts.critical === 0 && r.counts.serious === 0),
  scenarios: results.length,
  results,
};
fs.writeFileSync(OUT, JSON.stringify(summary, null, 2));
for (const r of results) {
  console.log(`${r.name}: critical=${r.counts.critical} serious=${r.counts.serious} moderate=${r.counts.moderate} minor=${r.counts.minor} violations=${r.violations.length}`);
}
console.log(`Stage 16 axe probe: ${summary.ok ? "PASS" : "FAIL"} (${results.length} scenarios) -> ${OUT}`);
process.exit(summary.ok ? 0 : 1);

// Supplementary mobile journey. Does not change the frozen A1 criteria.
import assert from "node:assert/strict";
import { launch, openContext, wheel } from "../../../node/verification/probes/browser.mjs";

const browser = await launch();
try {
  const fixture = { viewport: [390, 844], prizes: ["A", "B"] };
  const context = await openContext(browser, { fixture, config: {}, trial: 1 });
  const page = await context.newPage();
  page.setDefaultTimeout(5000);
  await page.goto("http://127.0.0.1/view");
  assert(await page.getByRole("button", { name: "抽奖" }).isEnabled());
  await page.getByRole("button", { name: "新增" }).click();
  const fields = page.getByRole("textbox");
  assert.equal(await fields.nth(2).inputValue(), "C");
  await fields.nth(1).fill("B2");
  await fields.nth(1).press("Tab");
  await page.getByRole("button", { name: "删除" }).first().click();
  const prizes = await fields.evaluateAll(inputs => inputs.map(input => input.value));
  assert.deepEqual(prizes, ["B2", "C"]);
  assert.deepEqual(await page.locator("svg text").allTextContents(), prizes);
  const results = [];
  for (let round = 1; round <= 2; round++) {
    const entry = { evidence: {} };
    await wheel(page, entry, { fallbacks: ["role"] });
    const { geometry, angleSeries, resultText } = entry.evidence;
    assert(new Set(angleSeries).size > 1 && new Set(angleSeries.slice(-3)).size === 1);
    assert.equal(await page.locator("#result").getAttribute("data-round"), String(round));
    assert(prizes.includes(resultText));
    const local = (geometry.pointerDeg - geometry.rotationDeg + 360) % 360;
    const sector = geometry.sectors.find(([left, right]) => left <= local && local < right);
    assert.equal(sector[2], resultText);
    const box = await page.locator("#result").boundingBox();
    assert(box && box.x >= 0 && box.y >= 0 && box.x + box.width <= 390 && box.y + box.height <= 844);
    results.push({ round, geometry, angleSeries, resultText });
  }
  assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  console.log(JSON.stringify({ viewport: fixture.viewport, prizes, results }));
} finally {
  await browser.close();
}

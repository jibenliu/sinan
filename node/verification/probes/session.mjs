// Fixed, bounded interactions for the reviewed wheel application. The page only
// receives its initial labels and inert variant, never the accepted event sets.
async function state(locator, event) {
  return locator.evaluate((element, event) => {
    const { x, y, width, height, right, bottom } = element.getBoundingClientRect();
    const style = getComputedStyle(element);
    const hit = document.elementFromPoint(x + width / 2, y + height / 2);
    return {
      event, enabled: !element.disabled, hit: element.contains(hit),
      visible: style.visibility === "visible" && style.opacity !== "0" && width > 0 && height > 0,
      inside: x >= 0 && y >= 0 && right <= innerWidth && bottom <= innerHeight,
    };
  }, event);
}

async function edit(page, trail, mobile) {
  const button = name => page.getByRole("button", { name, exact: true }).first();
  const inputs = page.getByRole("textbox");
  async function snapshot(event) {
    trail.push({
      event, inputs: await inputs.evaluateAll(nodes => nodes.map(node => node.value)),
      sectors: await page.locator("#wheel text").allTextContents(),
    });
  }
  async function activate(target, event) {
    if (mobile) {
      trail.push(await state(target, event));
      await target.tap();
    } else await target.click();
  }
  await snapshot("initial");
  await activate(button("新增"), "tapAdd");
  await snapshot("add");
  const second = inputs.nth(1);
  await activate(second, "tapEdit");
  await second.fill("B2");
  await second.press("Tab");
  await snapshot("rename");
  await activate(button("删除"), "tapRemove");
  await snapshot("remove");
}

async function draw(page, trail, fixture, wheel) {
  const spin = page.getByRole("button", { name: "抽奖", exact: true });
  const result = page.locator("#result");
  // Observe the DOM write, its rendered angle, and the eventual visible text
  // separately. A stale label alone cannot substitute for this round's event.
  await result.evaluate(output => {
    window.completions = [];
    new MutationObserver(records => {
      const board = document.querySelector("#wheel");
      const matrix = new DOMMatrixReadOnly(getComputedStyle(board).transform);
      const angle = (Math.atan2(matrix.b, matrix.a) * 180 / Math.PI + 360) % 360;
      for (const _ of records) window.completions.push({
        round: output.dataset.round, text: output.innerText,
        angle: Math.round(angle * 100) / 100,
      });
    }).observe(output, { attributes: true, attributeFilter: ["data-round"] });
  });
  for (let i = 0; i < 2; i++) {
    if (fixture.mobile) trail.push(await state(spin, "tapSpin"));
    const entry = { evidence: {} };
    await wheel(page, entry, { fallbacks: ["role"], tap: fixture.mobile });
    const { angleSeries, resultText, click } = entry.evidence;
    const events = await page.evaluate(() => window.completions.splice(0));
    if (fixture.session === "membership") {
      trail.push({ event: "prize", text: resultText });
    } else {
      trail.push({
        event: "draw", target: click.target, text: resultText,
        completions: events.map(({ round, text }) => ({ round, text })),
        stopped: events.length === 1 && angleSeries.slice(-3).every(a => a === events[0].angle),
      });
    }
    if (fixture.mobile) trail.push(await state(result, "read"));
  }
}

export async function session(page, entry, fixture, wheel) {
  const trail = [];
  if (fixture.session === "entry") {
    trail.push(await state(page.locator("#spin"), "spin"));
  }
  if (["edit", "membership", "mobile"].includes(fixture.session)) {
    await edit(page, trail, fixture.mobile);
  }
  if (["rounds", "membership", "mobile"].includes(fixture.session)) {
    await draw(page, trail, fixture, wheel);
  }
  if (fixture.mobile) {
    const layout = await page.evaluate(() => ({
      width: innerWidth, height: innerHeight, scrollWidth: document.documentElement.scrollWidth,
    }));
    trail.push({ event: "layout", ...layout });
  }
  entry.evidence.interactionTrail = trail;
  entry.evidence.screenshot = (await page.screenshot({ type: "png" })).toString("base64");
}

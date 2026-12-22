import { expect, test, type Locator } from "@playwright/test";

async function gap(above: Locator, below: Locator) {
  const top = (await above.boundingBox())!;
  const bottom = (await below.boundingBox())!;
  return Math.round(bottom.y - top.y - top.height);
}

async function contrast(item: Locator, property: "color" | "backgroundColor" = "color") {
  return item.evaluate((el, property) => {
    const context = document.createElement("canvas").getContext("2d")!;
    function luminance(color: string) {
      // Resolve both OKLCH and RGB tokens to sRGB before comparing them.
      context.clearRect(0, 0, 1, 1);
      context.fillStyle = color;
      context.fillRect(0, 0, 1, 1);
      const pixel = context.getImageData(0, 0, 1, 1).data;
      if (pixel[3] !== 255) throw new Error(`Expected opaque color, got ${color}`);
      const [r, g, b] = Array.from(pixel).map(c => c / 255)
        .map(c => c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4);
      return 0.2126 * r + 0.7152 * g + 0.0722 * b;
    }
    let surface = property === "color" ? el : el.parentElement!;
    while (getComputedStyle(surface).backgroundColor === "rgba(0, 0, 0, 0)") {
      surface = surface.parentElement!;
    }
    const a = luminance(getComputedStyle(el)[property]);
    const b = luminance(getComputedStyle(surface).backgroundColor);
    return (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);
  }, property);
}

for (const theme of ["light", "dark"]) {
  test(`Analytics hover and sorting retain contrast in ${theme}`, async ({ page }) => {
    await page.addInitScript(t => localStorage.setItem("brain.theme", t), theme);
    await page.goto("/#/demo/analytics");
    const table = page.locator(".coverage-card .table").first();
    const row = table.locator("tbody tr").first();
    for (const sort of [false, true]) {
      if (sort) await table.getByRole("button", { name: /Stage/ }).click();
      await row.hover();
      for (const selector of [".strong", ".num", ".stage-note", ".share-value"]) {
        expect(await contrast(row.locator(selector)), selector).toBeGreaterThanOrEqual(4.5);
      }
      expect(await contrast(row.locator(".bar span"), "backgroundColor")).toBeGreaterThanOrEqual(3);
      for (const icon of await table.locator(".sort-button svg").all()) {
        expect(await contrast(icon)).toBeGreaterThanOrEqual(3);
      }
    }
  });

  test(`Activate uses one focus ring and readable evidence in ${theme}`, async ({ page }) => {
    await page.addInitScript(t => localStorage.setItem("brain.theme", t), theme);
    await page.goto("/#/demo/activate");
    const search = page.getByRole("searchbox");
    await search.focus();
    await expect(search).toHaveCSS("border-width", "0px");
    await expect(search).toHaveCSS("outline-style", "none");
    await expect(page.locator(".search-field")).toHaveCSS("outline-style", "solid");
    await expect(page.locator(".search-field")).toHaveCSS("outline-width", "2px");
    const evidence = page.locator(".evidence-row").first();
    expect(await contrast(evidence.locator(".evidence-box svg"))).toBeGreaterThanOrEqual(3);
    await evidence.press("Space");
    await expect(evidence).toHaveAttribute("aria-pressed", "false");
    await expect(evidence).toHaveCSS("opacity", "1");
    expect(await contrast(evidence.locator("strong"))).toBeGreaterThanOrEqual(4.5);
  });
}

for (const width of [320, 1440]) {
  test(`Form and card spacing at ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    await page.emulateMedia({ reducedMotion: "reduce" });
    await page.goto("/#/demo/ask");
    const question = page.getByLabel("Question", { exact: true });
    await expect(question).toHaveCSS("padding", "12px");
    expect(await gap(question, page.locator(".ask-actions"))).toBe(16);

    await page.goto("/#/demo/people");
    if (width <= 880) await page.getByRole("button", { name: "Filters" }).click();
    const select = page.getByLabel("Filter by kind");
    await expect(select).toHaveCSS("height", "44px");
    await expect(select).toHaveCSS("padding-right", "36px");

    await page.goto("/#/demo/studio");
    await page.locator(".studio-card").first().click();
    const heading = page.locator(".studio-detail .card-heading");
    await expect(heading).toHaveCSS("padding", "16px");
    expect(await gap(heading.locator(".status-chip"), heading.locator("h2"))).toBe(8);
    expect(await gap(heading.locator("h2"), heading.locator(".studio-meta"))).toBe(8);

    await page.goto("/#/demo/activate");
    const preview = page.locator(".context-lines");
    await expect(preview).toHaveCSS("margin-inline", "16px");
    const actions = page.locator(".pack-actions");
    expect(await gap(preview, actions)).toBe(12);
    expect(await gap(actions, page.locator(".pack-note"))).toBe(12);

    await page.goto("/#/demo/connectors");
    const provider = page.getByLabel("Provider", { exact: true });
    await expect(provider).toBeVisible();
    expect(await gap(page.locator('label[for="connector-provider"]'), provider)).toBe(8);
    expect(await gap(page.locator('label[for="connector-doc"]'), page.locator("#connector-doc"))).toBe(8);
  });
}

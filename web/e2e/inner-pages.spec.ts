import { expect, test } from "@playwright/test";

for (const width of [320, 390, 1440]) {
  const phone = width < 880;
  const height = width === 320 ? 640 : phone ? 844 : 900;
  test.describe(`${width}px library`, () => {
    test.use({ viewport: { width, height }, hasTouch: phone, reducedMotion: width === 320 ? "reduce" : "no-preference" });
    for (const view of ["brain", "sources"]) {
      test(`${view} keeps search, selection, focus and position`, async ({ page }) => {
        await page.addInitScript(dark => localStorage.setItem("brain.theme", dark ? "dark" : "light"), width === 390);
        await page.goto(`/#/demo/${view}`);
        const search = page.getByRole("searchbox");
        const rows = page.locator(view === "brain" ? ".knowledge-table-row" : ".source-table-row");
        await expect(rows).toHaveCount(2);
        const bottom = phone ? (await page.locator(".ob-bottomnav").boundingBox())!.y : height;
        for (const control of [search, rows.first()]) {
          const box = (await control.boundingBox())!;
          expect(box.y).toBeGreaterThanOrEqual(0);
          expect(box.y + box.height).toBeLessThanOrEqual(bottom);
        }
        await search.fill("unmatched");
        await expect(rows).toHaveCount(0);
        await search.fill("customer");
        await expect(rows).toHaveCount(1);
        const filters = page.getByRole("button", { name: /^Filters/ });
        if (phone) await filters.tap();
        if (view === "sources") await page.getByLabel("Filter source visibility").selectOption("internal");
        else await page.getByLabel("Sort approved knowledge").selectOption({ label: "Sort: Most revised" });
        if (phone) {
          await page.getByRole("button", { name: "Show results" }).tap();
          await expect(filters).toBeFocused();
        }
        await expect(page.getByRole("button", { name: "Reset filters" })).toBeVisible();
        await rows.first().scrollIntoViewIfNeeded();
        const y = await page.evaluate(() => scrollY);
        if (phone) await rows.first().tap();
        else await rows.first().click();
        const dialog = page.getByRole("dialog");
        await expect(dialog).toBeVisible();
        await expect(rows.first()).toHaveAttribute("aria-current", "true");
        await expect(dialog).toHaveCSS("animation-name", width === 320 ? "none" : "ob-drawer");
        expect(await dialog.evaluate(el => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1);
        await page.keyboard.press("Escape");
        await expect(dialog).toHaveCount(0);
        await expect(rows.first()).toBeFocused();
        expect(await page.evaluate(() => scrollY)).toBe(y);
        await expect(search).toHaveValue("customer");
        await page.getByRole("button", { name: "Reset filters" }).click();
        await expect(search).toHaveValue("customer");
        await search.clear();
        await expect(rows).toHaveCount(2);
      });
    }
  });
}

test("Ask follows a citation and returns to the invoking reference", async ({ page }) => {
  await page.goto("/#/demo/ask");
  await page.getByLabel("Question", { exact: true }).fill("What is the first customer step?");
  await page.getByRole("button", { name: "Ask the Brain", exact: true }).click();
  const trigger = page.getByRole("button", { name: "Show evidence 1" }).first();
  await trigger.click();
  const evidence = page.locator("#answer-source-1");
  await expect(evidence.locator("summary")).toBeFocused();
  await expect(evidence.locator("blockquote")).toContainText("Assign one named owner");
  await evidence.getByRole("button", { name: "Back to answer" }).click();
  await expect(trigger).toBeFocused();
});

test("phone Ask assigns shared research and opens the verified result from Home", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/#/demo/ask");
  const question = "Who owns the first customer week?";
  await page.getByLabel("Question", { exact: true }).fill(question);
  const assign = page.getByRole("button", { name: "Assign a goal" });
  await assign.click();
  await page.keyboard.press("Escape");
  await expect(assign).toBeFocused();
  await assign.click();
  await page.getByLabel("Due date (optional)").fill("2027-01-31");
  await page.getByRole("button", { name: "Assign research" }).click();
  const drawer = page.getByRole("dialog", { name: "Run details" });
  await expect(drawer.getByRole("heading", { name: question })).toBeVisible();
  await expect(drawer).toContainText("Due 2027-01-31");
  await expect(drawer.getByRole("blockquote")).toContainText("Assign one named owner");
  expect(await drawer.evaluate(el => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1);
  await drawer.getByRole("button", { name: "Verify result" }).click();
  await expect(drawer).toContainText("Verified by Demo workspace");
  await page.keyboard.press("Escape");
  await expect(drawer).toHaveCount(0);
  await page.goto("/#/demo/overview");
  await page.getByRole("button", { name: "Verified 1" }).click();
  await page.getByRole("button", { name: /Who owns the first customer week/ }).click();
  await expect(drawer).toContainText("Verified by Demo workspace");
});

test("failed copy leaves the pack accessible without success feedback", async ({ page }) => {
  await page.addInitScript(() => Object.defineProperty(navigator, "clipboard", {
    value: { writeText: async () => { throw new Error("Denied"); } },
  }));
  await page.goto("/#/demo/activate");
  const preview = page.getByRole("region", { name: "Context pack preview" });
  await preview.focus();
  await expect(preview).toBeFocused();
  await page.getByRole("button", { name: "Copy pack" }).click();
  await expect(page.getByRole("alert")).toContainText("Copy failed");
  await expect(page.getByText("Context pack copied to the clipboard.")).toHaveCount(0);
});

test("closing a direct link without an opener focuses the page", async ({ page }) => {
  await page.goto("/#/demo/sources?record=sample-source-1");
  await page.getByRole("button", { name: "Close details" }).click();
  await expect(page.getByRole("main")).toBeFocused();
});

test("a graph drag interrupts easing and Fit restores it", async ({ page }) => {
  await page.goto("/#/demo/graph");
  const world = page.locator(".ob-graph-world");
  await expect(world).toBeVisible();
  const canvas = (await page.locator(".ob-graph-canvas").boundingBox())!;
  await page.getByRole("button", { name: "Zoom in" }).click();
  await page.mouse.move(canvas.x + 30, canvas.y + 40);
  await page.mouse.down();
  await page.mouse.move(canvas.x + 70, canvas.y + 60);
  await expect(world).toHaveCSS("transition-duration", "0s");
  await page.mouse.up();
  await page.getByRole("button", { name: "Fit graph to screen" }).click();
  await expect(world).toHaveCSS("transition-duration", "0.22s");
});

test("switching history during drawer exit cannot close a reopened record", async ({ page }) => {
  await page.setViewportSize({ width: 844, height: 390 });
  await page.goto("/#/demo/sources");
  const row = page.locator(".source-table-row").first();
  await row.click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toBeVisible();
  await page.keyboard.press("Escape");
  await page.goBack();
  await expect(dialog).toHaveCount(0);
  await page.goForward();
  await expect(dialog).toBeVisible();
  await dialog.evaluate(el => Promise.allSettled(el.getAnimations().map(a => a.finished)));
  await expect(dialog).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(row).toBeFocused();
});

test("keyboard search keeps the active option in view and closes before the drawer", async ({ page }) => {
  await page.goto("/#/demo/brain");
  await page.locator(".knowledge-table-row").first().click();
  const close = page.getByRole("button", { name: "Close details" });
  await close.focus();
  await page.keyboard.press("Control+k");
  const input = page.getByRole("textbox", { name: /Search knowledge, sources/ });
  await expect(input).toBeFocused();
  await input.press("ArrowUp");
  const active = page.getByRole("listbox").getByRole("option", { selected: true });
  await expect(active).toBeInViewport({ ratio: 1 });
  await expect(input).toHaveAttribute("aria-activedescendant", (await active.getAttribute("id"))!);
  await input.press("Escape");
  await expect(close).toBeFocused();
});

test.describe("local workspace fixtures", () => {
  test.use({ viewport: { width: 320, height: 640 }, hasTouch: true });

  test.beforeEach(async ({ page }) => {
    await page.addInitScript(() => sessionStorage.setItem("brain.token", "test-fixture"));
    const sources = Array.from({ length: 45 }, (_, index) => ({
      id: `example-${index}`, title: `Research ${index} ${"A".repeat(80)}`, kind: "note", sensitivity: "internal",
      content: "Evidence ".repeat(250), created_at: new Date(2026, 0, index + 1).toISOString(),
      proposal_count: 0, current_version: 1, content_hash: "a".repeat(64),
    }));
    await page.route("**/api/**", route => {
      const path = new URL(route.request().url()).pathname;
      const data: Record<string, unknown> = {
        "/api/v1/sources": sources,
        "/api/v1/overview": { sources: sources.length, canonical: 0, pending_reviews: 0, recent_activity: [] },
        "/api/v1/integrity": { stale_count: 0, conflict_count: 0, issues: [] },
        "/api/v1/workspaces": [{ id: "sample", name: "Sample", slug: "sample" }],
      };
      return route.fulfill({ json: data[path] ?? [] });
    });
  });

  test("a long list keeps the 30th row through Back, Forward and Escape", async ({ page }) => {
    await page.goto("/#/console/sources");
    const search = page.getByRole("searchbox");
    await search.fill("research");
    await page.getByRole("button", { name: "Filters" }).tap();
    await page.getByLabel("Filter sources by kind").selectOption("note");
    await page.getByRole("button", { name: "Show results" }).tap();
    await expect(page.getByRole("dialog")).toHaveCount(0);
    const row = page.locator(".source-table-row").nth(29);
    await row.evaluate(el => el.scrollIntoView({ block: "center" }));
    const position = await page.evaluate(() => scrollY);
    expect(position).toBeGreaterThan(1000);
    await row.tap();
    const dialog = page.getByRole("dialog");
    await expect(dialog).toBeVisible();
    expect(await dialog.evaluate(el => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1);
    await page.goBack();
    await expect(row).toBeFocused();
    await page.goForward();
    await expect(dialog).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(row).toBeFocused();
    await expect(search).toHaveValue("research");
    await expect(page.getByRole("button", { name: "Filters (1)" })).toBeVisible();
    expect(await page.evaluate(() => scrollY)).toBe(position);
  });

  test("Backup tabs expose the last operation and restore focus", async ({ page }) => {
    await page.goto("/#/console/sources");
    const account = page.getByRole("button", { name: "Account and workspace" });
    await account.tap();
    await page.getByRole("button", { name: "Backup and restore workspace" }).tap();
    await page.getByRole("tab", { name: "Export" }).press("End");
    const move = page.getByRole("tab", { name: "Move a Brain here" });
    await expect(move).toBeFocused();
    await expect(move).toBeInViewport({ ratio: 1 });
    await move.press("Enter");
    await expect(page.getByRole("button", { name: "Preview transfer" })).toBeDisabled();
    await page.keyboard.press("Escape");
    await expect(account).toBeFocused();
  });
});

test.describe("phone tabs", () => {
  test.use({ hasTouch: true, viewport: { width: 320, height: 640 } });
  test("Settings keeps the selected section visible on return", async ({ page }) => {
    await page.goto("/#/demo/settings");
    const navigation = page.getByRole("navigation", { name: "Settings navigation" });
    const account = navigation.getByRole("button", { name: /Account/ });
    await account.tap();
    await expect(account).toHaveAttribute("aria-current", "page");
    await navigation.getByRole("button", { name: "Back" }).tap();
    await expect(navigation).toBeHidden();
    await page.goBack();
    await expect(account).toHaveAttribute("aria-current", "page");
    await expect(account).toBeInViewport({ ratio: 1 });
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(320);
  });

  test("Studio keeps the follow-up action inside the card", async ({ page }) => {
    await page.goto("/#/demo/studio");
    await page.locator(".studio-card").first().tap();
    await page.getByLabel("Follow-up question").fill("How did it go?");
    const add = page.getByRole("button", { name: "Add", exact: true });
    await add.scrollIntoViewIfNeeded();
    await expect(add).toBeInViewport({ ratio: 1 });
    await expect(add).toBeEnabled();
  });

  test("Import keeps a draft across keyboard and touch changes", async ({ page }) => {
    await page.goto("/#/demo/import");
    const text = page.getByRole("tab", { name: "Text" });
    const title = page.getByLabel("Title", { exact: true });
    await title.fill("My sample draft");
    await text.press("ArrowRight");
    await expect(page.getByRole("tab", { name: "Files" })).toBeFocused();
    await page.keyboard.press("Enter");
    await expect(title).toBeHidden();
    await text.tap();
    await expect(title).toHaveValue("My sample draft");
  });
});

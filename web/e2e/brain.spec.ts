import { test, expect } from "@playwright/test";

test.describe("Open Intelligence Brain E2E Suite", () => {
  test.beforeEach(async ({ page }) => {
    await page.goto("/#/demo/overview");
  });

  test("loads the Overview dashboard with Today items and navigation", async ({ page }) => {
    await expect(page).toHaveTitle(/Open Brain/i);
    await expect(page.locator("h1")).toContainText(/Personal Brain/i);

    // Verify Today section with actionable review counters
    await expect(page.getByRole("heading", { name: "Today" })).toBeVisible();
    await expect(page.getByRole("button", { name: /suggestions to review/i })).toBeVisible();

    await expect(page.getByLabel("Workspace statistics")).toContainText(/\d+ approved facts?\s*\d+ to review\s*\d+ sources?/i);
  });

  test("the brain on Home stops when paused and never moves under reduced motion", async ({ page }) => {
    const drawing = () => page.locator(".ob-brain-field").evaluate((canvas) => (canvas as HTMLCanvasElement).toDataURL());
    const moves = async () => { const first = await drawing(); await page.waitForTimeout(400); return first !== await drawing(); };
    await expect(page.locator(".ob-brain-field")).toBeVisible();
    await page.waitForTimeout(1500);
    expect(await moves()).toBe(true);
    await page.getByRole("button", { name: "Pause movement" }).click();
    await page.waitForTimeout(100);
    expect(await moves()).toBe(false);
    await page.getByRole("button", { name: "Resume movement" }).click();
    expect(await moves()).toBe(true);

    await page.emulateMedia({ reducedMotion: "reduce" });
    await page.reload();
    await expect(page.locator(".ob-brain-field")).toBeVisible();
    await expect(page.getByRole("button", { name: /movement/ })).toBeHidden();
    expect(await moves()).toBe(false);
  });

  test("renders Graph with one page heading and switches to its accessible outline", async ({ page }) => {
    await page.goto("/#/demo/graph");
    await expect(page.getByRole("heading", { name: "Graph", level: 1 })).toHaveCount(1);
    await expect(page.locator("#main-content")).toHaveAttribute("data-layout", "canvas");
    await page.getByRole("tab", { name: "Outline" }).click();
    await expect(page.getByRole("tree", { name: "Brain knowledge graph" })).toBeVisible();
  });

  test("Inbox review flow: inspect candidate proposals and batch governance", async ({ page }) => {
    await page.goto("/#/demo/inbox");
    await expect(page.locator("h1")).toContainText(/Review/i);

    // Verify proposal review card with editable wording
    const statementBox = page.getByRole("textbox", { name: "Proposed wording" });
    await expect(statementBox).toBeVisible();
    await expect(statementBox).toHaveValue(/Send a written recap after every setup call/);

    // Verify governance action buttons
    await expect(page.getByRole("button", { name: "Approve wording" })).toBeVisible();
    await expect(page.getByRole("button", { name: "Reject" })).toBeVisible();
  });

  test("Knowledge base and time-travel inspection", async ({ page }) => {
    await page.goto("/#/demo/brain");
    await expect(page.locator("h1")).toContainText(/Your Brain/i);

    // Verify bi-temporal time-travel controls (Bit 5 / v2.1.0)
    await page.locator("summary").filter({ hasText: "History" }).click();
    await expect(page.locator('input[type="datetime-local"]')).toBeVisible();
    await expect(page.getByRole("checkbox", { name: "Include superseded" })).toBeVisible();

    // Verify search box and canonical knowledge items
    const searchInput = page.getByRole("searchbox", { name: "Search approved knowledge" });
    await expect(searchInput).toBeVisible();
    await expect(page.getByText("Assign one named owner for the first customer week.")).toBeVisible();
  });

  test("Working memory and agent scratchpad flow", async ({ page }) => {
    await page.goto("/#/demo/working-memory");
    await expect(page.locator("h1")).toContainText(/Working memory/i);

    // Verify agent note is rendered
    await expect(page.getByText(/renewal pricing/i).first()).toBeVisible();
  });

  test("Connections and staged actions hub (M6)", async ({ page }) => {
    await page.goto("/#/demo/connections");
    // Verify Connections / staged actions view
    await expect(page.locator("h1, h2").first()).toBeVisible();
    await expect(page.getByText(/Connections/i).first()).toBeVisible();
  });
});

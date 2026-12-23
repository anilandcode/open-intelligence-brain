import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";

const criticalRoutes = [
  { route: "/#/login", name: "login" },
  { route: "/#/demo/overview", name: "overview" },
  { route: "/#/demo/inbox", name: "inbox" },
  { route: "/#/demo/graph", name: "graph" },
] as const;

const otherDemoViews = [
  "brain",
  "ask",
  "studio",
  "activate",
  "sources",
  "analytics",
  "audit",
  "import",
  "connectors",
  "connections",
  "people",
  "checkup",
  "working-memory",
  "api-keys",
  "workspaces",
  "agents",
  "requests",
  "insights",
  "turns",
  "proactivity",
  "settings",
] as const;

type Theme = "light" | "dark";

async function openRoute(page: Page, route: string, theme: Theme) {
  await page.addInitScript((selectedTheme) => {
    localStorage.setItem("brain.theme", selectedTheme);
  }, theme);
  await page.goto(route);
  const view = route.split("/").pop();
  if (view === "login") await page.getByRole("heading").first().waitFor({ state: "visible" });
  else await page.locator(`[data-view="${view}"] main h1`).first().waitFor();
  await page.evaluate(async () => {
    await document.fonts.ready;
    await Promise.allSettled(document.getAnimations().filter(a => a.effect?.getTiming().iterations === 1).map(a => a.finished));
  });
}

function violationSummary(violations: Awaited<ReturnType<AxeBuilder["analyze"]>>["violations"]) {
  return violations.map(({ id, impact, nodes }) => `${id} (${impact ?? "unknown"}, ${nodes.length} nodes)`);
}

for (const theme of ["light", "dark"] as const) {
  for (const { route, name } of criticalRoutes) {
    test(`axe ${name} has no WCAG 2 A/AA violations in ${theme} theme`, async ({ page }) => {
      await openRoute(page, route, theme);
      const results = await new AxeBuilder({ page })
        .withTags(["wcag2a", "wcag2aa"])
        .analyze();
      expect(violationSummary(results.violations), `${name} (${theme})`).toEqual([]);
    });
  }

  test(`axe finds no WCAG 2 A/AA violations on other demo views in ${theme} theme`, async ({ page }) => {
    test.setTimeout(180_000);

    for (const view of otherDemoViews) {
      await openRoute(page, `/#/demo/${view}`, theme);
      const results = await new AxeBuilder({ page })
        .withTags(["wcag2a", "wcag2aa"])
        .analyze();
      expect.soft(violationSummary(results.violations), `${view} (${theme})`).toEqual([]);
    }
  });
}

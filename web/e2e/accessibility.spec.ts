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
  await page.getByRole("heading").first().waitFor({ state: "visible" });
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

  test(`axe reports WCAG 2 A/AA findings on other demo views in ${theme} theme`, async ({ page }) => {
    test.setTimeout(180_000);
    const totals = new Map<string, number>();
    let totalViolations = 0;

    for (const view of otherDemoViews) {
      await openRoute(page, `/#/demo/${view}`, theme);
      const results = await new AxeBuilder({ page })
        .withTags(["wcag2a", "wcag2aa"])
        .analyze();
      const summary = violationSummary(results.violations);
      const count = results.violations.reduce((total, violation) => total + violation.nodes.length, 0);
      totalViolations += count;
      if (summary.length > 0) {
        console.log(`[axe] ${theme} / ${view}: ${summary.join("; ")}`);
      }
      for (const violation of results.violations) {
        totals.set(violation.id, (totals.get(violation.id) ?? 0) + violation.nodes.length);
      }
    }

    console.log(
      `[axe] ${theme}: scanned ${otherDemoViews.length} non-critical demo views; ${totalViolations} violation nodes` +
        (totals.size > 0 ? ` (${[...totals].map(([id, count]) => `${id}: ${count}`).join(", ")})` : ""),
    );
  });
}

import { expect, test, type APIRequestContext, type Page } from "@playwright/test";

const API_URL = (process.env.E2E_API_URL || "http://localhost:8000").replace(/\/$/, "");
const WEB_URL = (process.env.E2E_WEB_URL || "http://localhost:5173").replace(/\/$/, "");
const BRIDGE_URL = (process.env.E2E_BRIDGE_URL || "http://127.0.0.1:8799").replace(/\/$/, "");
const OWNER_TOKEN = process.env.E2E_OWNER_TOKEN || "local-dev-token";

const LOOPBACK_HOSTS = new Set(["localhost", "127.0.0.1", "::1"]);

function assertLocalUrl(label: string, rawUrl: string) {
  const parsed = new URL(rawUrl);
  if (!LOOPBACK_HOSTS.has(parsed.hostname)) {
    throw new Error(
      `Refusing to run launch E2E against non-local ${label} (${rawUrl}). Never target production (brain.trulyagentic.io).`,
    );
  }
}

assertLocalUrl("E2E_API_URL", API_URL);
assertLocalUrl("E2E_WEB_URL", WEB_URL);
assertLocalUrl("E2E_BRIDGE_URL", BRIDGE_URL);

let apiKey = "";

async function provisionWorkspace(request: APIRequestContext): Promise<string> {
  const reset = await request.post(`${BRIDGE_URL}/__e2e/reset`);
  expect(reset.ok(), "mock bridge reset failed").toBe(true);

  const ownerHeaders = { "X-Brain-Token": OWNER_TOKEN };

  for (const pluginId of ["x", "linkedin"]) {
    const enable = await request.patch(`${API_URL}/api/v1/plugins/${pluginId}`, {
      headers: ownerHeaders,
      data: { enabled: true, services: ["posts"] },
    });
    expect(enable.status(), `enabling plugin ${pluginId} failed: ${await enable.text()}`).toBe(200);
  }

  // Bridge accounts require a hashed API key (with credential_id) or human session.
  const minted = await request.post(`${API_URL}/api/v1/workspaces/default/tokens`, {
    headers: ownerHeaders,
    data: { role: "admin" },
  });
  expect(minted.status(), `minting API key failed: ${await minted.text()}`).toBe(201);
  const body = (await minted.json()) as { principal: string };
  expect(body.principal).toBeTruthy();
  return body.principal;
}

async function signIn(page: Page, token: string) {
  await page.goto("/#/login");
  await page.locator("#brain-token").fill(token);
  await page.getByRole("button", { name: "Open the Brain" }).click();
  await expect(page.locator('[data-view="overview"] main h1').first()).toBeVisible();
}

test.describe("Open Brain launch E2E (local API + web + bridge)", () => {
  test.beforeAll(async ({ request }) => {
    apiKey = await provisionWorkspace(request);
  });

  test("bridge staged-action flow end to end: stage, approve to URN, and reject client-staged action", async ({
    page,
    request,
  }) => {
    await signIn(page, apiKey);

    await page.goto("/#/console/connections");
    const bridgeSection = page.locator("#bridge-connections");
    await expect(bridgeSection).toBeVisible();
    await expect(bridgeSection.getByRole("heading", { name: "Connected accounts", exact: true })).toBeVisible();
    await expect(bridgeSection.locator(".connection-alias", { hasText: "personal-linkedin" })).toBeVisible();
    await expect(bridgeSection.locator(".connection-alias", { hasText: "personal-x" })).toBeVisible();

    const postText = "Launch E2E check: governed LinkedIn publish";
    await bridgeSection.locator("#stage-tool").selectOption("LINKEDIN_CREATE_POST");
    await bridgeSection.locator("#stage-alias").selectOption("personal-linkedin");
    await bridgeSection.locator("#stage-text").fill(postText);
    await bridgeSection.getByRole("button", { name: "Stage for approval" }).click();

    const stagedRow = bridgeSection.locator(".connection-row", { hasText: postText });
    await expect(stagedRow).toBeVisible();
    await expect(stagedRow.locator(".status-pill", { hasText: "PENDING" })).toBeVisible();

    await stagedRow.getByRole("button", { name: "Approve & publish" }).click();

    await expect(stagedRow.locator(".status-pill", { hasText: "EXECUTED" })).toBeVisible();
    await expect(stagedRow).toContainText(/urn:li:share:e2e-\d+/);

    // Confirm the real API forwarded the approved call to the local bridge.
    const bridgeCallsRes = await request.get(`${BRIDGE_URL}/__e2e/calls`);
    expect(bridgeCallsRes.ok()).toBe(true);
    const bridgeCalls = (await bridgeCallsRes.json()) as {
      calls: Array<{ kind: string; tool_name?: string; arguments?: { text?: string; account?: string } }>;
    };
    const publishedCall = bridgeCalls.calls.find(
      (call) => call.kind === "call_tool" && call.arguments?.text === postText,
    );
    expect(publishedCall).toBeDefined();
    expect(publishedCall?.tool_name).toBe("LINKEDIN_CREATE_POST");
    expect(publishedCall?.arguments?.account).toBe("personal-linkedin");

    // External client stages an action via API -> appears in console -> rejected without publishing.
    const rejectedText = "External agent draft to reject";
    const clientStage = await request.post(`${API_URL}/api/v1/staged-actions`, {
      headers: { "X-Brain-Token": apiKey },
      data: {
        tool_name: "X_CREATE_POST",
        account_alias: "personal-x",
        payload: { text: rejectedText },
      },
    });
    expect(clientStage.status()).toBe(201);

    await page.reload();
    const rejectedRow = page.locator("#bridge-connections .connection-row", { hasText: rejectedText });
    await expect(rejectedRow).toBeVisible();
    await expect(rejectedRow).toContainText("Staged by an agent key");
    await expect(rejectedRow.locator(".status-pill", { hasText: "PENDING" })).toBeVisible();

    await rejectedRow.getByRole("button", { name: "Reject" }).click();
    await expect(rejectedRow.locator(".status-pill", { hasText: "REJECTED" })).toBeVisible();

    const afterRejectRes = await request.get(`${BRIDGE_URL}/__e2e/calls`);
    const afterReject = (await afterRejectRes.json()) as {
      calls: Array<{ kind: string; arguments?: { text?: string } }>;
    };
    expect(
      afterReject.calls.some((call) => call.kind === "call_tool" && call.arguments?.text === rejectedText),
    ).toBe(false);
  });

  test("failure case: bridge execution error surfaces FAILED status and alert in console", async ({
    page,
    request,
  }) => {
    const failingText = "[FAIL_BRIDGE] Simulated upstream provider failure";
    const staged = await request.post(`${API_URL}/api/v1/staged-actions`, {
      headers: { "X-Brain-Token": apiKey },
      data: {
        tool_name: "LINKEDIN_CREATE_POST",
        account_alias: "personal-linkedin",
        payload: { text: failingText },
      },
    });
    expect(staged.status()).toBe(201);
    const stagedBody = (await staged.json()) as { id: string };

    await signIn(page, apiKey);
    await page.goto("/#/console/connections");

    const bridgeSection = page.locator("#bridge-connections");
    const failRow = bridgeSection.locator(".connection-row", { hasText: failingText });
    await expect(failRow).toBeVisible();
    await expect(failRow.locator(".status-pill", { hasText: "PENDING" })).toBeVisible();

    await failRow.getByRole("button", { name: "Approve & publish" }).click();

    await expect(bridgeSection.getByRole("alert")).toContainText("Action status: FAILED");
    await expect(failRow.locator(".status-pill", { hasText: "FAILED" })).toBeVisible();
    await expect(failRow).not.toContainText("urn:li:share:");

    // Confirm the backend recorded the FAILED state and error code.
    const listRes = await request.get(`${API_URL}/api/v1/staged-actions`, {
      headers: { "X-Brain-Token": apiKey },
    });
    expect(listRes.ok()).toBe(true);
    const rows = (await listRes.json()) as Array<{ id: string; status: string; error: string | null }>;
    const row = rows.find((item) => item.id === stagedBody.id);
    expect(row?.status).toBe("FAILED");
    expect(row?.error).toBe("provider_rate_limited");
  });

  test("failure case: Access Gate refuses an invalid credential", async ({ page }) => {
    await page.goto("/#/login");
    await page.locator("#brain-token").fill("brn_live_invalid_e2e_credential");
    await page.getByRole("button", { name: "Open the Brain" }).click();

    await expect(page.getByRole("alert")).toContainText(/refused/i);
    await expect(page.locator("#brain-token")).toBeVisible();
  });

  test("mobile-viewport live console smoke test (390x844)", async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await signIn(page, apiKey);

    await expect(page.locator(".ob-bottomnav")).toBeVisible();
    const overviewOverflow = await page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
    );
    expect(overviewOverflow).toBeLessThanOrEqual(1);

    await page.goto("/#/console/connections");
    const bridgeSection = page.locator("#bridge-connections");
    await expect(bridgeSection).toBeVisible();
    await expect(bridgeSection.getByRole("heading", { name: "Connected accounts", exact: true })).toBeVisible();
    await expect(bridgeSection.getByRole("heading", { name: "Staged actions" })).toBeVisible();
    await expect(bridgeSection.locator(".connection-alias", { hasText: "personal-linkedin" })).toBeVisible();

    const connectionsOverflow = await page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
    );
    expect(connectionsOverflow).toBeLessThanOrEqual(1);
  });
});

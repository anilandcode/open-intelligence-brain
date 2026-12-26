import { existsSync } from "node:fs";
import path from "node:path";
import { defineConfig, devices } from "@playwright/test";

const WEB_URL = process.env.E2E_WEB_URL || "http://localhost:5173";
const API_URL = process.env.E2E_API_URL || "http://localhost:8000";
const BRIDGE_URL = process.env.E2E_BRIDGE_URL || "http://127.0.0.1:8799";
const BRIDGE_TOKEN = process.env.E2E_BRIDGE_TOKEN || "local-e2e-bridge-token";
const OWNER_TOKEN = process.env.E2E_OWNER_TOKEN || "local-dev-token";

const LOOPBACK_HOSTS = new Set(["localhost", "127.0.0.1", "::1"]);

function assertLocalTarget(label: string, rawUrl: string) {
  const parsed = new URL(rawUrl);
  if (!LOOPBACK_HOSTS.has(parsed.hostname)) {
    throw new Error(
      `Refusing to run launch E2E against non-local ${label} (${rawUrl}). Never point this suite at production (e.g. brain.trulyagentic.io).`,
    );
  }
}

assertLocalTarget("E2E_WEB_URL", WEB_URL);
assertLocalTarget("E2E_API_URL", API_URL);
assertLocalTarget("E2E_BRIDGE_URL", BRIDGE_URL);

function resolveChromiumPath(): string | undefined {
  const candidates = [
    process.env.CHROMIUM_PATH,
    "/usr/bin/chromium",
    "/usr/bin/chromium-browser",
    "/usr/bin/google-chrome",
    `${process.env.HOME || ""}/.local/bin/google-chrome`,
  ].filter((candidate): candidate is string => Boolean(candidate));

  return candidates.find((candidate) => existsSync(candidate));
}

const executablePath = resolveChromiumPath();
const repoRoot = path.resolve(import.meta.dirname, "..");
const bridgePort = new URL(BRIDGE_URL).port || "8799";
const apiDbPath = path.join(repoRoot, "data", "e2e-launch.db");

export default defineConfig({
  testDir: "./e2e",
  testMatch: /launch-bridge\.spec\.ts/,
  fullyParallel: false,
  workers: 1,
  timeout: 60_000,
  expect: {
    timeout: 15_000,
  },
  reporter: [["list"], ["html", { open: "never", outputFolder: "playwright-report/launch" }]],
  use: {
    baseURL: WEB_URL,
    trace: "retain-on-failure",
    screenshot: process.env.E2E_SCREENSHOTS === "1" ? "on" : "only-on-failure",
    video: process.env.E2E_RECORD_VIDEO === "1" ? "on" : "off",
    headless: true,
    launchOptions: {
      ...(executablePath ? { executablePath } : {}),
      args: ["--no-sandbox", "--disable-setuid-sandbox", "--disable-dev-shm-usage"],
    },
  },
  webServer: [
    {
      command: `E2E_BRIDGE_PORT=${bridgePort} E2E_BRIDGE_TOKEN=${BRIDGE_TOKEN} E2E_WEB_URL=${WEB_URL} node e2e/mock-bridge.mjs`,
      url: `${BRIDGE_URL}/health`,
      reuseExistingServer: !process.env.CI,
      timeout: 30_000,
    },
    {
      command: `mkdir -p "${path.dirname(apiDbPath)}" && rm -f "${apiDbPath}" && make -C "${repoRoot}" dev-api`,
      url: `${API_URL}/health/ready`,
      reuseExistingServer: process.env.E2E_REUSE_API === "1",
      timeout: 60_000,
      env: {
        ...process.env,
        BRAIN_DATABASE_URL: `sqlite:///${apiDbPath}`,
        BRAIN_OWNER_TOKEN: OWNER_TOKEN,
        BRAIN_SEED_DEMO: "true",
        BRAIN_CORS_ORIGINS: WEB_URL,
        BRAIN_MAB_BRIDGE_URL: BRIDGE_URL,
        BRAIN_MAB_SERVICE_TOKEN: BRIDGE_TOKEN,
        BRAIN_RATE_LIMIT_ENABLED: "false",
      },
    },
    {
      command: `make -C "${repoRoot}" dev-web`,
      url: WEB_URL,
      reuseExistingServer: !process.env.CI,
      timeout: 60_000,
      env: {
        ...process.env,
        VITE_API_URL: API_URL,
      },
    },
  ],
  projects: [
    {
      name: "launch-chromium",
      use: { ...devices["Desktop Chrome"] },
    },
  ],
});

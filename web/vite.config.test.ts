import { afterEach, describe, expect, it, vi } from "vitest";
import config from "./vite.config";

describe("Vite development proxy", () => {
  afterEach(() => vi.unstubAllEnvs());

  it.each([
    ["", "http://localhost:8000"],
    ["http://localhost:9000", "http://localhost:9000"],
  ])("routes API and MCP to the target for VITE_API_URL=%j", (override, target) => {
    vi.stubEnv("VITE_API_URL", override);

    expect(config({ command: "serve", mode: "development" }).server).toMatchObject({
      host: "127.0.0.1",
      proxy: { "/api": target, "/mcp": target },
    });
  });
});

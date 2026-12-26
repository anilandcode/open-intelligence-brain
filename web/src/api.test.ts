import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

describe("dev API origin", () => {
  beforeEach(() => {
    vi.resetModules();
    vi.stubEnv("DEV", true);
    vi.stubEnv("VITE_API_URL", undefined);
  });

  afterEach(() => {
    vi.unstubAllEnvs();
    vi.unstubAllGlobals();
  });

  it("starts plugin and MCP catalog OAuth on the browser's origin", async () => {
    const fetchMock = vi.fn().mockResolvedValue(new Response("{}"));
    vi.stubGlobal("fetch", fetchMock);
    const { api, mcpServerUrl } = await import("./api");
    const origin = window.location.origin;

    await api.startPluginOAuth("google", "work");
    expect(fetchMock).toHaveBeenLastCalledWith(
      `${origin}/api/v1/plugins/google/oauth/start`,
      expect.objectContaining({ method: "POST", body: '{"alias":"work"}' }),
    );

    fetchMock.mockResolvedValue(new Response("{}"));
    await api.connectMcpCatalog("notion");
    expect(fetchMock).toHaveBeenLastCalledWith(
      `${origin}/api/v1/mcp-catalog/notion/connect`,
      expect.objectContaining({ method: "POST", body: '{"alias":"default"}' }),
    );
    expect(mcpServerUrl()).toBe(`${origin}/mcp`);
  });

  it("honors an explicit API origin and reports OAuth startup errors", async () => {
    const override = "https://api.example.test";
    vi.stubEnv("VITE_API_URL", override);
    const fetchMock = vi.fn().mockResolvedValue(Response.json({ detail: "oauth_not_configured" }, { status: 503 }));
    vi.stubGlobal("fetch", fetchMock);
    const { api, mcpServerUrl } = await import("./api");

    await expect(api.startPluginOAuth("google", "work")).rejects.toThrow("oauth_not_configured");
    expect(fetchMock).toHaveBeenCalledWith(`${override}/api/v1/plugins/google/oauth/start`, expect.any(Object));
    expect(mcpServerUrl()).toBe(`${override}/mcp`);
  });
});

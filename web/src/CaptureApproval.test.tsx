import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { AgentToken, WorkspacePolicy } from "./api";
import { AgentAccessView } from "./LivePages";
import { PreviewPage } from "./PreviewPages";
import { BrainClientContext, type BrainClient } from "./client";
import { createDemoClient } from "./demo";

const policy: WorkspacePolicy = {
  capture_approval_mode: "always_review",
  auto_approve_enabled: false,
  auto_approve_types: "fact,preference",
  auto_approve_max_sensitivity: "internal",
  require_clean_critic: true,
  require_zero_conflicts: true,
};

describe("capture approval settings", () => {
  it("shows four modes and saves the selected radio option", async () => {
    const updateWorkspacePolicy = vi.fn(async (_slug: string, next: Partial<WorkspacePolicy>) => ({
      ...policy,
      ...next,
    }));
    const client = {
      ...createDemoClient(),
      getWorkspacePolicy: vi.fn(async () => policy),
      updateWorkspacePolicy,
    } as unknown as BrainClient;

    render(
      <BrainClientContext.Provider value={client}>
        <PreviewPage
          view="settings"
          demo={false}
          onNavigate={vi.fn()}
          theme="dark"
          onTheme={vi.fn()}
          settingsSection="Governance"
        />
      </BrainClientContext.Provider>,
    );

    expect(await screen.findAllByRole("radio")).toHaveLength(4);
    fireEvent.click(screen.getByRole("radio", { name: "By sensitivity" }));
    fireEvent.click(screen.getByRole("button", { name: "Save Governance Policy" }));

    await waitFor(() =>
      expect(updateWorkspacePolicy).toHaveBeenCalledWith(
        "default",
        expect.objectContaining({
          capture_approval_mode: "by_sensitivity",
          auto_approve_enabled: true,
        }),
      ),
    );
  });
});

describe("trusted API keys", () => {
  function renderAgentAccess(role: "owner" | "admin" | "member") {
    const token: AgentToken = {
      id: "cred_1",
      workspace_id: "ws_1",
      principal_preview: "brn_live_…cred1",
      role: "member",
      name: "Research agent",
      max_sensitivity: "internal",
      scope: "sources:write",
      scopes: ["sources:write"],
      expires_at: null,
      created_at: "2026-01-01T00:00:00Z",
      last_used_at: null,
      revoked_at: null,
      legacy_read_access: false,
      kind: "api_key",
      trusted: false,
    };
    const setAgentTrusted = vi.fn(async () => ({ ...token, trusted: true }));
    const client = {
      ...createDemoClient(),
      workspaces: vi.fn(async () => [
        { id: "ws_1", slug: "default", name: "Default", created_at: "2026-01-01T00:00:00Z" },
      ]),
      me: vi.fn(async () => ({
        user: { id: "user_1" },
        memberships: [{ workspace_id: "ws_1", role }],
      })),
      agentTokens: vi.fn(async () => [token]),
      agentActivity: vi.fn(async () => []),
      plugins: vi.fn(async () => []),
      toolGrants: vi.fn(async () => []),
      setAgentTrusted,
    } as unknown as BrainClient;

    render(
      <BrainClientContext.Provider value={client}>
        <AgentAccessView onNotice={vi.fn()} onError={vi.fn()} />
      </BrainClientContext.Provider>,
    );
    return { setAgentTrusted };
  }

  it("lets a human owner or admin toggle trust", async () => {
    const { setAgentTrusted } = renderAgentAccess("admin");
    const toggle = await screen.findByRole("checkbox", { name: "Trusted Research agent" });
    fireEvent.click(toggle);
    await waitFor(() =>
      expect(setAgentTrusted).toHaveBeenCalledWith("cred_1", true, "default"),
    );
  });

  it("hides the trust toggle from workspace members", async () => {
    renderAgentAccess("member");
    await screen.findByText("Research agent");
    expect(screen.queryByRole("checkbox", { name: "Trusted Research agent" })).toBeNull();
  });
});

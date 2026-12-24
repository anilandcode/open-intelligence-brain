import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { AgentToken } from "./api";
import { BrainClientContext, type BrainClient } from "./client";
import { createDemoClient } from "./demo";
import { AgentAccessView } from "./LivePages";

const legacyToken: AgentToken = {
  id: "credential-1",
  workspace_id: "workspace-1",
  principal_preview: "brn_live_…demo",
  role: "member",
  name: "legacy reader",
  max_sensitivity: "internal",
  scope: null,
  scopes: ["brain:ask"],
  expires_at: null,
  created_at: "2026-12-01T12:00:00Z",
  last_used_at: null,
  revoked_at: null,
  legacy_read_access: true,
  kind: "api_key",
  trusted: false,
};

function renderAgentAccess(role: string) {
  const onNotice = vi.fn();
  const client = {
    ...createDemoClient(),
    workspaces: vi.fn(async () => [
      { id: "workspace-1", slug: "default", name: "Demo", created_at: "2026-12-01T12:00:00Z" },
    ]),
    me: vi.fn(async () => ({
      user: {
        id: "user-1",
        provider: "test",
        email: "person@example.test",
        display_name: "Test person",
      },
      memberships: [
        {
          workspace_id: "workspace-1",
          workspace_slug: "default",
          workspace_name: "Demo",
          role,
        },
      ],
    })),
    agentTokens: vi.fn(async () => [legacyToken]),
    agentActivity: vi.fn(async () => []),
    plugins: vi.fn(async () => []),
    toolGrants: vi.fn(async () => []),
    restrictAgentTokenReadAccess: vi.fn(async () => undefined),
  } as unknown as BrainClient;
  render(
    <BrainClientContext.Provider value={client}>
      <AgentAccessView onNotice={onNotice} onError={vi.fn()} />
    </BrainClientContext.Provider>,
  );
  return { client, onNotice };
}

describe("agent key legacy read access", () => {
  it("shows the badge and lets an owner restrict a legacy key", async () => {
    const { client, onNotice } = renderAgentAccess("owner");
    expect(await screen.findByText("Broad read (legacy)")).toBeInTheDocument();
    expect(screen.getByText("This existing key keeps broad REST read access until you restrict it.")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Restrict to its scopes" }));
    await waitFor(() =>
      expect(client.restrictAgentTokenReadAccess).toHaveBeenCalledWith("credential-1", "default"),
    );
    expect(onNotice).toHaveBeenCalledWith("legacy reader is restricted to its scopes.");
  });

  it("does not expose the legacy restriction action to a member", async () => {
    renderAgentAccess("member");
    expect(await screen.findByText("legacy reader")).toBeInTheDocument();
    expect(screen.queryByText("Broad read (legacy)")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Restrict to its scopes" })).not.toBeInTheDocument();
  });
});

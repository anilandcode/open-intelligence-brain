import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import type { BrainClient } from "./client";
import { BrainClientContext } from "./client";
import { ProfileView } from "./Profile";

function renderProfile(client: Partial<BrainClient>, props: Partial<Parameters<typeof ProfileView>[0]> = {}) {
  const onOpenKnowledge = props.onOpenKnowledge ?? vi.fn();
  const onNotice = props.onNotice ?? vi.fn();
  const onError = props.onError ?? vi.fn();
  render(
    <BrainClientContext.Provider value={client as BrainClient}>
      <ProfileView onOpenKnowledge={onOpenKnowledge} onNotice={onNotice} onError={onError} />
    </BrainClientContext.Provider>
  );
  return { onOpenKnowledge, onNotice, onError };
}

describe("ProfileView", () => {
  it("renders static and dynamic sections with clickable citations and supports rebuild", async () => {
    const user = userEvent.setup();
    const sample = {
      workspace_id: "ws_default",
      owner_key: "workspace",
      user_id: null,
      static: [
        {
          text: "Anil prefers local-first tools with strict provenance.",
          knowledge_id: "kn_static_1",
          source_id: "src_1",
          source_title: "Principles",
          type: "preference",
          sensitivity: "public",
          approved_at: "2026-12-24T00:00:00Z",
          expires_at: null,
        },
      ],
      dynamic: [
        {
          text: "Currently building the native owner profile view.",
          knowledge_id: "kn_dynamic_1",
          source_id: "src_2",
          source_title: "Weekly plan",
          type: "fact",
          sensitivity: "internal",
          approved_at: "2026-12-24T00:00:00Z",
          expires_at: null,
        },
      ],
      total_items: 2,
      version: 1,
      generator: "deterministic",
      built_at: "2026-12-24T00:00:00Z",
    };

    const profile = vi.fn().mockResolvedValue(sample);
    const rebuildProfile = vi.fn().mockResolvedValue({ ...sample, version: 2 });
    const { onOpenKnowledge, onNotice } = renderProfile({ profile, rebuildProfile });

    expect(await screen.findByText("Anil prefers local-first tools with strict provenance.")).toBeInTheDocument();
    expect(screen.getByText("Currently building the native owner profile view.")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Cite kn_static_1" }));
    expect(onOpenKnowledge).toHaveBeenCalledWith("kn_static_1");

    await user.click(screen.getByRole("button", { name: /Rebuild profile/i }));
    await waitFor(() => expect(rebuildProfile).toHaveBeenCalledTimes(1));
    expect(onNotice).toHaveBeenCalledWith("Profile rebuilt (v2, 2 items).");
  });

  it("shows an empty state when no approved canonical knowledge exists", async () => {
    const profile = vi.fn().mockResolvedValue({
      workspace_id: "ws_default",
      owner_key: "workspace",
      user_id: null,
      static: [],
      dynamic: [],
      total_items: 0,
      version: 1,
      generator: "deterministic",
      built_at: "2026-12-24T00:00:00Z",
    });
    renderProfile({ profile, rebuildProfile: vi.fn() });

    expect(await screen.findByText("No profile items yet")).toBeInTheDocument();
  });
});

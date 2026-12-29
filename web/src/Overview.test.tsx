import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import type { Gardening, Integrity, Knowledge, Overview, Proposal, Source } from "./api";
import { BrainClientContext } from "./client";
import { createDemoClient } from "./demo";
import { AnalyticsPreview, OverviewView } from "./LivePages";

const overview: Overview = {
  sources: 1,
  proposals: 2,
  canonical: 1,
  pending_reviews: 1,
  active_canonical: 1,
  proposals_by_status: { proposed: 1, approved: 1, rejected: 0 },
  recent_activity: [],
  engine: { name: "local", available: true, detail: "Local engine", container_tag: "", degraded: false },
};

function source(id: string, title: string, kind = "note", created_at = "2026-12-01T12:00:00Z"): Source {
  return {
    id,
    title,
    kind,
    sensitivity: "private",
    content: "Source content",
    created_at,
    proposal_count: 0,
    current_version: 1,
    content_hash: "hash",
  };
}

function proposal(id: string, source_id: string): Proposal {
  return {
    id,
    source_id,
    source_title: "Project notes",
    type: "principle",
    statement: `Proposal ${id}`,
    rationale: "Grounded in the source.",
    source_excerpt: "The exact source excerpt.",
    status: "proposed",
    critic_notes: "",
    created_at: "2026-12-01T12:00:00Z",
  };
}

function knowledge(id: string, statement: string): Knowledge {
  return {
    id,
    proposal_id: `proposal-${id}`,
    source_id: "source-1",
    source_title: "Project notes",
    type: "principle",
    statement,
    rationale: "Grounded in the source.",
    source_excerpt: "The exact source excerpt.",
    status: "canonical",
    version: 2,
    approved_at: "2026-12-01T12:00:00Z",
    revision_count: 1,
    stale: false,
    conflict_ids: [],
  };
}

function gardeningReport(total: number): Gardening {
  return {
    generated_at: "2026-12-01T12:00:00Z",
    due_for_review: [],
    expired: [],
    source_changed: [],
    conflicts: [],
    duplicates: [],
    unused: [],
    counts: {
      due_for_review: 0,
      expired: 0,
      source_changed: 0,
      conflicts: 0,
      duplicates: 0,
      unused: 0,
    },
    total,
  };
}

type HomeProps = Parameters<typeof OverviewView>[0];

describe("Intelligence analytics", () => {
  it("shows the proposal breakdown separately from active canonical knowledge", () => {
    render(<AnalyticsPreview overview={{
      ...overview,
      canonical: 8,
      active_canonical: 4,
      pending_reviews: 2,
      proposals: 9,
      proposals_by_status: { proposed: 2, approved: 7, rejected: 0 },
    }} knowledge={[]} integrity={null}/>);
    const coverage = within(screen.getByRole("heading", { name: "Knowledge coverage" }).closest("article")!);
    for (const [label, value] of [
      ["Waiting for review", "2"],
      ["Approved proposals", "7"],
      ["Rejected proposals", "0"],
      ["Canonical atoms", "4"],
    ]) {
      const row = coverage.getByRole("row", { name: new RegExp(label) });
      expect(within(row).getAllByRole("cell")[1]).toHaveTextContent(value);
    }
  });

  it("handles an unavailable overview without presenting a proposal breakdown", () => {
    render(<AnalyticsPreview overview={null} knowledge={[]} integrity={null}/>);
    expect(screen.queryByText("Approved proposals")).not.toBeInTheDocument();
    expect(screen.queryByText("Rejected proposals")).not.toBeInTheDocument();
    expect(screen.getByText("No approved knowledge yet.", { exact: false })).toBeInTheDocument();
  });
});

function renderHome(overrides: Partial<HomeProps> = {}, client = createDemoClient()) {
  const props: HomeProps = {
    overview,
    proposals: [],
    knowledge: [],
    sources: [],
    integrity: null,
    onNavigate: vi.fn(),
    onAsk: vi.fn(),
    onCapture: vi.fn(),
    ...overrides,
  };
  render(
    <BrainClientContext.Provider value={client}>
      <OverviewView {...props}/>
    </BrainClientContext.Provider>,
  );
  return props;
}

describe("Home overview", () => {
  it("shows singular labels for one fact and one source", () => {
    renderHome();
    expect(screen.getByLabelText("Workspace statistics")).toHaveTextContent(/1 approved fact\s*1 to review\s*1 source$/);
  });

  it("pluralizes fact and source counts", () => {
    renderHome({ overview: { ...overview, canonical: 2, sources: 3, pending_reviews: 0 } });
    expect(screen.getByLabelText("Workspace statistics")).toHaveTextContent(/2 approved facts\s*0 to review\s*3 sources$/);
  });

  it("shows the gardening report total as the attention count", async () => {
    const client = createDemoClient();
    vi.spyOn(client, "gardening").mockResolvedValue(gardeningReport(3));
    renderHome({}, client);

    expect(await screen.findByRole("button", { name: /3 need attention/ })).toBeInTheDocument();
    expect(client.gardening).toHaveBeenCalledOnce();
  });

  it("ignores integrity counts when the gardening total is zero", async () => {
    const client = createDemoClient();
    vi.spyOn(client, "gardening").mockResolvedValue(gardeningReport(0));
    const integrity: Integrity = { stale_count: 5, conflict_count: 4, issues: [] };
    renderHome({ integrity }, client);

    await waitFor(() => expect(client.gardening).toHaveBeenCalledOnce());
    expect(screen.queryByRole("button", { name: /need attention/ })).not.toBeInTheDocument();
  });

  it("keeps the attention button hidden when gardening fails", async () => {
    const client = createDemoClient();
    vi.spyOn(client, "gardening").mockRejectedValue(new Error("Gardening unavailable"));
    renderHome({}, client);

    await waitFor(() => expect(client.gardening).toHaveBeenCalledOnce());
    expect(screen.queryByRole("button", { name: /need attention/ })).not.toBeInTheDocument();
  });

  it("switches activity tabs with arrow, Home and End keys", async () => {
    const user = userEvent.setup();
    renderHome({ knowledge: [knowledge("knowledge-1", "Recently approved decision")] });

    const sourcesTab = screen.getByRole("tab", { name: "Sources" });
    const approvedTab = screen.getByRole("tab", { name: "Recently approved" });
    expect(sourcesTab).toHaveAttribute("aria-selected", "true");
    sourcesTab.focus();

    await user.keyboard("{ArrowRight}");
    expect(approvedTab).toHaveAttribute("aria-selected", "true");
    expect(approvedTab).toHaveFocus();
    expect(approvedTab).toHaveAttribute("tabindex", "0");
    expect(screen.getByRole("tabpanel", { name: "Recently approved" })).toHaveTextContent("Recently approved decision");

    await user.keyboard("{Home}");
    expect(sourcesTab).toHaveAttribute("aria-selected", "true");
    expect(sourcesTab).toHaveFocus();
    await user.keyboard("{End}");
    expect(approvedTab).toHaveAttribute("aria-selected", "true");
    expect(approvedTab).toHaveFocus();
    await user.keyboard("{ArrowLeft}");
    expect(sourcesTab).toHaveAttribute("aria-selected", "true");
    expect(sourcesTab).toHaveFocus();
  });

  it("shows source review counts and navigates to the selected source", async () => {
    const user = userEvent.setup();
    const onNavigate = vi.fn();
    renderHome({
      sources: [
        source("source-1", "Project notes", "note", "2026-12-02T12:00:00Z"),
        source("source-2", "Interview", "interview", "2026-12-01T12:00:00Z"),
      ],
      proposals: [proposal("proposal-1", "source-1"), proposal("proposal-2", "source-1")],
      onNavigate,
    });

    const pendingRow = screen.getByRole("button", { name: "Open source: Project notes" });
    const currentRow = screen.getByRole("button", { name: "Open source: Interview" });
    expect(within(pendingRow).getByText("2 to review")).toBeInTheDocument();
    expect(within(currentRow).getByText("Up to date")).toBeInTheDocument();
    expect(pendingRow).toHaveAccessibleDescription("2 to review");
    expect(currentRow).toHaveAccessibleDescription("Up to date");
    await user.click(pendingRow);
    expect(onNavigate).toHaveBeenCalledWith("sources", "source-1");
  });

  it("submits the trimmed Ask question", async () => {
    const user = userEvent.setup();
    const onAsk = vi.fn();
    renderHome({ onAsk });

    const input = screen.getByRole("textbox", { name: "Ask a question about anything you've saved" });
    const submit = screen.getByRole("button", { name: "Ask" });
    expect(submit).toBeDisabled();
    await user.type(input, "  What changed about the pilot?  ");
    expect(submit).toBeEnabled();
    await user.click(submit);
    expect(onAsk).toHaveBeenCalledOnce();
    expect(onAsk).toHaveBeenCalledWith("What changed about the pilot?");
  });
});

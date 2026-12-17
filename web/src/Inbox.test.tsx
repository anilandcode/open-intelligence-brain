import { describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { InboxView } from "./LivePages";
import { BrainClientContext, type BrainClient } from "./client";
import { createDemoClient } from "./demo";
import type { Proposal } from "./api";

function proposal(id: string, sourceId: string, title: string, statement: string): Proposal {
  return { id, source_id: sourceId, source_title: title, type: "decision", statement, rationale: "", source_excerpt: statement, status: "proposed", critic_notes: "", tags: "[]", created_at: "2026-10-27T10:00:00Z" };
}

const queue = [
  proposal("p1", "s1", "Pricing notes", "Enterprise customers pay annually."),
  proposal("p2", "s1", "Pricing notes", "Monthly billing is retired for new accounts."),
  proposal("p3", "s2", "Hiring notes", "We hire a second designer this quarter."),
];

function renderInbox(client: Partial<BrainClient>, onOpenSource?: (sourceId: string) => void) {
  const onChanged = vi.fn(async () => {});
  const onNotice = vi.fn();
  render(
    <BrainClientContext.Provider value={{ ...createDemoClient(), ...client } as BrainClient}>
      <InboxView proposals={queue} onChanged={onChanged} onNotice={onNotice} onError={vi.fn()} onOpenSource={onOpenSource}/>
    </BrainClientContext.Provider>,
  );
  return { onChanged, onNotice };
}

describe("review inbox", () => {
  it("groups proposals by source", () => {
    renderInbox({});
    expect(screen.getByRole("group", { name: "Pricing notes" })).toBeTruthy();
    expect(screen.getByRole("group", { name: "Hiring notes" })).toBeTruthy();
  });

  it("approves the selected proposals as written", async () => {
    const reviewProposals = vi.fn(async () => ({ approved: ["k1", "k2"], rejected: [], skipped: [] }));
    const { onChanged, onNotice } = renderInbox({ reviewProposals });
    fireEvent.click(screen.getByLabelText("Select: Enterprise customers pay annually."));
    fireEvent.click(screen.getByLabelText("Select: We hire a second designer this quarter."));
    expect(screen.getByText("2 selected")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /Approve as written/ }));
    await waitFor(() => expect(reviewProposals).toHaveBeenCalledWith(["p1", "p3"], "approve", undefined));
    await waitFor(() => expect(onNotice).toHaveBeenCalledWith("2 approved to the Brain."));
    expect(onChanged).toHaveBeenCalled();
  });

  it("asks once more before dismissing the rest of a source", async () => {
    const dismissSourceProposals = vi.fn(async () => ({ source_id: "s1", rejected: 2 }));
    renderInbox({ dismissSourceProposals });
    const pricing = screen.getByRole("group", { name: "Pricing notes" });
    const actions = within(pricing).getByRole("button", { name: "Actions for Pricing notes" });
    fireEvent.click(actions);
    expect(actions).toHaveAttribute("aria-expanded", "true");
    expect(dismissSourceProposals).not.toHaveBeenCalled();
    expect(within(pricing).getByText("Reject the 2 remaining from this source? The source stays unchanged.")).toBeInTheDocument();
    fireEvent.click(within(pricing).getByRole("button", { name: "Reject 2" }));
    await waitFor(() => expect(dismissSourceProposals).toHaveBeenCalledWith("s1", "Dismissed the rest of this source from the review queue"));
  });

  it("shows what an update would revise and can add it as a separate item", async () => {
    const approveProposal = vi.fn(async () => ({}) as Awaited<ReturnType<BrainClient["approveProposal"]>>);
    const update: Proposal = { ...proposal("p9", "s9", "Pricing 2026", "Enterprise customers pay 1500 per seat."), relation: "update", target_knowledge_id: "k1", target_statement: "Enterprise customers pay 1200 per seat.", confidence: 0.82 };
    const onNotice = vi.fn();
    render(
      <BrainClientContext.Provider value={{ ...createDemoClient(), approveProposal } as BrainClient}>
        <InboxView proposals={[update]} onChanged={vi.fn(async () => {})} onNotice={onNotice} onError={vi.fn()} />
      </BrainClientContext.Provider>,
    );
    expect(screen.getByText("Updates existing")).toBeTruthy();
    expect(screen.getByText("82% confident")).toBeTruthy();
    expect(screen.getByText("Enterprise customers pay 1200 per seat.")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /Approve as revision/ }));
    await waitFor(() => expect(approveProposal).toHaveBeenCalledWith("p9", update.statement, "", [], false, [], { review_by: null }));
    await waitFor(() => expect(onNotice).toHaveBeenCalledWith("Approved. The existing item was revised and keeps its history."));
    fireEvent.click(screen.getByLabelText("Add as a separate item instead of revising it"));
    expect(screen.getByRole("button", { name: /Approve wording/ })).toBeTruthy();
  });

  it("sends the reviewer's people, companies and projects with the approval", async () => {
    const approveProposal = vi.fn(async () => ({}) as Awaited<ReturnType<BrainClient["approveProposal"]>>);
    const suggested: Proposal = { ...proposal("p7", "s7", "Renewals", "Dana Lee owns the Acme renewal."), entities: [{ name: "Dana Lee", kind: "person" }, { name: "Renewals", kind: "topic" }] };
    render(
      <BrainClientContext.Provider value={{ ...createDemoClient(), approveProposal } as BrainClient}>
        <InboxView proposals={[suggested]} onChanged={vi.fn(async () => {})} onNotice={vi.fn()} onError={vi.fn()} />
      </BrainClientContext.Provider>,
    );
    const field = screen.getByLabelText("People, companies and projects") as HTMLInputElement;
    expect(field.value).toBe("Dana Lee (person), Renewals");
    fireEvent.change(field, { target: { value: "Dana Lee (person), Acme (company), acme (company)" } });
    fireEvent.click(screen.getByRole("button", { name: /Approve wording/ }));
    await waitFor(() => expect(approveProposal).toHaveBeenCalledWith("p7", suggested.statement, "", [], false, [{ name: "Dana Lee", kind: "person" }, { name: "Acme", kind: "company" }], { review_by: null }));
  });

  it("suggests a review date for a time-sensitive claim and sends the chosen dates", async () => {
    const approveProposal = vi.fn(async () => ({}) as Awaited<ReturnType<BrainClient["approveProposal"]>>);
    const price: Proposal = { ...proposal("p8", "s8", "Pricing", "Enterprise pays 1200 dollars per seat."), time_sensitive: true };
    render(
      <BrainClientContext.Provider value={{ ...createDemoClient(), approveProposal } as BrainClient}>
        <InboxView proposals={[price]} onChanged={vi.fn(async () => {})} onNotice={vi.fn()} onError={vi.fn()} />
      </BrainClientContext.Provider>,
    );
    const reviewBy = screen.getByLabelText("Review by") as HTMLInputElement;
    expect(reviewBy.value).toMatch(/^\d{4}-\d{2}-\d{2}$/);
    fireEvent.change(reviewBy, { target: { value: "2027-01-15" } });
    fireEvent.change(screen.getByLabelText("True as of"), { target: { value: "2026-10-01" } });
    fireEvent.click(screen.getByRole("button", { name: /Approve wording/ }));
    await waitFor(() => expect(approveProposal).toHaveBeenCalledWith("p8", price.statement, "", [], false, [], { review_by: "2027-01-15T00:00:00Z", as_of: "2026-10-01T00:00:00Z" }));
  });

  it("opens proposal details on mobile and returns to the queue", () => {
    vi.stubGlobal("matchMedia", () => ({ matches: true, addEventListener: vi.fn(), removeEventListener: vi.fn() }));
    renderInbox({});
    const review = document.querySelector(".ob-review");
    expect(review).toHaveAttribute("data-pane", "queue");
    fireEvent.click(screen.getByRole("button", { name: /Enterprise customers pay annually/ }));
    expect(review).toHaveAttribute("data-pane", "detail");
    fireEvent.click(screen.getByRole("button", { name: "Back to queue" }));
    expect(review).toHaveAttribute("data-pane", "queue");
  });

  it("changes the selected proposal with the pager", () => {
    renderInbox({});
    const desktopPager = () => document.querySelector(".ob-review-pager--desktop") as HTMLElement;
    fireEvent.click(within(desktopPager()).getByRole("button", { name: "Next proposal" }));
    expect(screen.getByRole("textbox", { name: "Proposed wording" })).toHaveValue(queue[1].statement);
    fireEvent.click(within(desktopPager()).getByRole("button", { name: "Previous proposal" }));
    expect(screen.getByRole("textbox", { name: "Proposed wording" })).toHaveValue(queue[0].statement);
  });

  it("opens the exact source when requested", () => {
    const onOpenSource = vi.fn();
    renderInbox({}, onOpenSource);
    const sourceLink = screen.getByRole("button", { name: "Open source Pricing notes" });
    expect(sourceLink).toHaveTextContent("Pricing notes");
    expect(sourceLink).not.toHaveTextContent("Open source");
    fireEvent.click(sourceLink);
    expect(onOpenSource).toHaveBeenCalledWith("s1");
  });

  it("opens date details by default for time-sensitive proposals", () => {
    const price: Proposal = { ...proposal("p8", "s8", "Pricing", "Enterprise pays 1200 dollars per seat."), time_sensitive: true };
    render(
      <BrainClientContext.Provider value={createDemoClient()}>
        <InboxView proposals={[price]} onChanged={vi.fn(async () => {})} onNotice={vi.fn()} onError={vi.fn()}/>
      </BrainClientContext.Provider>,
    );
    expect(screen.getByText("Dates, people and projects").closest("details")).toHaveAttribute("open");
  });
});

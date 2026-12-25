import { describe, expect, it, vi } from "vitest";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { InboxView } from "./LivePages";
import { BrainClientContext, type BrainClient } from "./client";
import { createDemoClient } from "./demo";
import type { DreamRun, Proposal, SourceVersion } from "./api";

function proposal(id: string, sourceId: string, title: string, statement: string): Proposal {
  return { id, source_id: sourceId, source_title: title, type: "decision", statement, rationale: "", source_excerpt: statement, status: "proposed", critic_notes: "", tags: "[]", created_at: "2026-10-27T10:00:00Z" };
}

const queue = [
  proposal("p1", "s1", "Pricing notes", "Enterprise customers pay annually."),
  proposal("p2", "s1", "Pricing notes", "Monthly billing is retired for new accounts."),
  proposal("p3", "s2", "Hiring notes", "We hire a second designer this quarter."),
];

function renderInbox(client: Partial<BrainClient>, proposals = queue, canRunDreaming = false) {
  const onChanged = vi.fn(async () => {});
  const onNotice = vi.fn();
  render(
    <BrainClientContext.Provider value={{ ...createDemoClient(), ...client } as BrainClient}>
      <InboxView proposals={proposals} canRunDreaming={canRunDreaming} onChanged={onChanged} onNotice={onNotice} onError={vi.fn()}/>
    </BrainClientContext.Provider>,
  );
  return { onChanged, onNotice };
}

describe("review inbox", () => {
  it("shows dreaming stats and lets workspace admins queue a pass", async () => {
    const run: DreamRun = {
      id: "dream-1",
      status: "done",
      requested_at: "2026-12-24T12:00:00Z",
      not_before: "2026-12-24T12:00:00Z",
      started_at: "2026-12-24T12:00:00Z",
      finished_at: "2026-12-24T12:01:00Z",
      stats: { duplicates_flagged: 2, relations_refreshed: 1, derived_created: 3 },
      error: "",
    };
    const dreaming = vi.fn(async () => [run]);
    const runDreaming = vi.fn(async () => ({ ...run, id: "dream-2", status: "pending" as const }));
    const { onNotice } = renderInbox({ dreaming, runDreaming }, queue, true);

    expect(await screen.findByText(/2 duplicates flagged, 1 relations refreshed, 3 inferred proposals/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Run now" }));
    await waitFor(() => expect(runDreaming).toHaveBeenCalledOnce());
    expect(onNotice).toHaveBeenCalledWith("Dreaming pass queued.");
  });

  it("polls a queued dreaming pass and refreshes proposals when it completes", async () => {
    vi.useFakeTimers();
    const queued: DreamRun = {
      id: "dream-poll",
      status: "pending",
      requested_at: "2026-12-24T12:00:00Z",
      not_before: "2026-12-24T12:00:00Z",
      started_at: null,
      finished_at: null,
      stats: {},
      error: "",
    };
    const running: DreamRun = { ...queued, status: "running", started_at: "2026-12-24T12:00:03Z" };
    const done: DreamRun = {
      ...running,
      status: "done",
      finished_at: "2026-12-24T12:00:06Z",
      stats: { duplicates_flagged: 1, relations_refreshed: 0, derived_created: 2 },
    };
    const dreaming = vi.fn()
      .mockResolvedValueOnce([])
      .mockResolvedValueOnce([running])
      .mockResolvedValueOnce([done]);
    const runDreaming = vi.fn(async () => queued);
    const { onChanged } = renderInbox({ dreaming, runDreaming }, queue, true);
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    fireEvent.click(screen.getByRole("button", { name: "Run now" }));
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(screen.getByText("Dreaming pass queued")).toBeTruthy();

    await act(async () => {
      await vi.advanceTimersByTimeAsync(3000);
    });
    expect(screen.getByText("Dreaming pass running")).toBeTruthy();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(3000);
    });
    expect(screen.getByText(/1 duplicates flagged, 0 relations refreshed, 2 inferred proposals/)).toBeTruthy();
    expect(onChanged).toHaveBeenCalledOnce();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(6000);
    });
    expect(dreaming).toHaveBeenCalledTimes(3);
    vi.useRealTimers();
  });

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

  it("labels extensions and displays readable inferred premises", () => {
    const extension: Proposal = {
      ...proposal("extends", "s3", "Northstar notes", "Northstar stores backups in Europe."),
      relation: "extends",
      target_knowledge_id: "k3",
      target_statement: "Northstar is a launch service.",
    };
    const derived: Proposal = {
      ...proposal("derives", "s4", "Northstar notes", "Northstar may expand to Europe."),
      relation: "derives",
      inferred: true,
      derived_from: ["k3", "k4"],
      premises: [
        { id: "k3", statement: "Northstar is a launch service." },
        { id: "k4", statement: "Northstar stores backups in Europe." },
      ],
    };
    renderInbox({}, [extension, derived]);
    expect(screen.getByRole("button", { name: "Approve as extension" })).toBeInTheDocument();
    expect(screen.getByText(/Adds detail to:/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /Northstar may expand to Europe/ }));
    expect(screen.getByText("Inferred from:")).toBeInTheDocument();
    expect(screen.getByText("Inferred")).toBeInTheDocument();
    expect(screen.getAllByText("Northstar stores backups in Europe.").length).toBeGreaterThan(0);
  });

  it("uses extension approval wording and notice unless approving as new", async () => {
    const approveProposal = vi.fn(async () => ({}) as Awaited<ReturnType<BrainClient["approveProposal"]>>);
    const extension: Proposal = {
      ...proposal("p10", "s10", "Northstar notes", "Northstar stores backups in Europe."),
      relation: "extends",
      target_knowledge_id: "k10",
      target_statement: "Northstar is a launch service.",
    };
    const onNotice = vi.fn();
    render(
      <BrainClientContext.Provider value={{ ...createDemoClient(), approveProposal } as BrainClient}>
        <InboxView proposals={[extension]} onChanged={vi.fn(async () => {})} onNotice={onNotice} onError={vi.fn()} />
      </BrainClientContext.Provider>,
    );

    fireEvent.click(screen.getByRole("button", { name: "Approve as extension" }));
    await waitFor(() =>
      expect(approveProposal).toHaveBeenCalledWith(
        "p10",
        extension.statement,
        "",
        [],
        false,
        [],
        { review_by: null },
      ),
    );
    await waitFor(() =>
      expect(onNotice).toHaveBeenCalledWith("Approved as a new item that adds detail. Both items stay current."),
    );

    await waitFor(() =>
      expect(screen.getByRole("button", { name: /Approve as extension/ })).not.toBeDisabled(),
    );
    fireEvent.click(screen.getByLabelText("Approve without an extension link"));
    const approveAsNew = screen.getByRole("button", { name: /Approve wording/ });
    expect(approveAsNew).toBeInTheDocument();
    fireEvent.click(approveAsNew);
    await waitFor(() =>
      expect(approveProposal).toHaveBeenLastCalledWith(
        "p10",
        extension.statement,
        "",
        [],
        true,
        [],
        { review_by: null },
      ),
    );
    await waitFor(() =>
      expect(onNotice).toHaveBeenLastCalledWith("Proposal approved and added to canonical knowledge."),
    );
  });

  it("places the conflict panel before the proposed wording in document order", () => {
    const conflict: Proposal = { ...proposal("conflict", "s1", "Pricing notes", "The price is changing."), conflict_with_id: "k1" };
    renderInbox({}, [conflict]);
    const conflictPanel = screen.getByRole("alert");
    const conflictWording = screen.getByRole("textbox", { name: "Proposed wording" });
    expect(conflictPanel.compareDocumentPosition(conflictWording) & Node.DOCUMENT_POSITION_FOLLOWING).not.toBe(0);
  });

  it("places the relation panel before the proposed wording in document order", () => {
    const update: Proposal = { ...proposal("update", "s2", "Renewal notes", "Renewals are annual."), relation: "update", target_knowledge_id: "k2", target_statement: "Renewals are monthly." };
    render(
      <BrainClientContext.Provider value={createDemoClient()}>
        <InboxView proposals={[update]} onChanged={vi.fn(async () => {})} onNotice={vi.fn()} onError={vi.fn()}/>
      </BrainClientContext.Provider>,
    );
    const relationPanel = screen.getByText(/This looks like a change to an approved item:/).closest(".ob-relation-panel")!;
    const relationWording = screen.getByRole("textbox", { name: "Proposed wording" });
    expect(relationPanel.compareDocumentPosition(relationWording) & Node.DOCUMENT_POSITION_FOLLOWING).not.toBe(0);
  });

  it("keeps proposal details and exact evidence in keyboard-reachable regions", () => {
    renderInbox({});
    const details = screen.getByRole("region", { name: "Proposal details" });
    const evidence = screen.getByRole("region", { name: "Exact evidence" });
    expect(details).toHaveAttribute("tabindex", "0");
    expect(details.parentElement).toContainElement(evidence);
    expect(evidence).toHaveAttribute("tabindex", "0");
    expect(screen.getByRole("button", { name: "Reject" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Approve wording/ })).toBeInTheDocument();
  });

  it("does not use review shortcuts while typing in a proposal field", () => {
    renderInbox({});
    const pager = document.querySelector('[data-pager-variant="desktop"]') as HTMLElement;
    fireEvent.keyDown(screen.getByRole("textbox", { name: "Proposed wording" }), { key: "j" });
    expect(within(pager).getByText("1 of 3")).toBeInTheDocument();
  });

  it("keeps arrow keys available for scrolling focused review regions", () => {
    renderInbox({});
    const pager = document.querySelector('[data-pager-variant="desktop"]') as HTMLElement;
    fireEvent.keyDown(screen.getByRole("region", { name: "Proposal details" }), { key: "ArrowDown" });
    expect(within(pager).getByText("1 of 3")).toBeInTheDocument();
  });

  it("keeps unsaved wording when ArrowDown starts on a control inside evidence", () => {
    renderInbox({});
    const pager = document.querySelector('[data-pager-variant="desktop"]') as HTMLElement;
    const wording = screen.getByRole("textbox", { name: "Proposed wording" });
    fireEvent.change(wording, { target: { value: "Unsaved wording stays with this proposal." } });
    fireEvent.keyDown(screen.getByRole("button", { name: "Open source Pricing notes" }), { key: "ArrowDown" });
    expect(within(pager).getByText("1 of 3")).toBeInTheDocument();
    expect(wording).toHaveValue("Unsaved wording stays with this proposal.");
  });

  it("navigates to the next proposal when ArrowDown starts on a queue item", () => {
    renderInbox({});
    const pager = () => document.querySelector('[data-pager-variant="desktop"]') as HTMLElement;
    const queueItem = document.querySelector(".ob-queue-item-button")!;
    fireEvent.keyDown(queueItem, { key: "ArrowDown", bubbles: true });
    expect(within(pager()).getByText("2 of 3")).toBeInTheDocument();
    expect(screen.getByRole("textbox", { name: "Proposed wording" })).toHaveValue(queue[1].statement);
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

  it("prefills the suggested expiry and omits it when cleared", async () => {
    const approveProposal = vi.fn(async () => ({}) as Awaited<ReturnType<BrainClient["approveProposal"]>>);
    const temporary: Proposal = {
      ...proposal("p-expiry", "s-expiry", "Staging", "We are using the staging DB until Friday."),
      suggested_expires_at: "2026-10-30T23:59:59.999999Z",
      expiry_phrase: "until Friday",
    };
    render(
      <BrainClientContext.Provider value={{ ...createDemoClient(), approveProposal } as BrainClient}>
        <InboxView proposals={[temporary]} onChanged={vi.fn(async () => {})} onNotice={vi.fn()} onError={vi.fn()} />
      </BrainClientContext.Provider>,
    );
    expect(screen.getByText(/Temporary: expires .* \(from “until Friday”\)/)).toBeInTheDocument();
    const expires = screen.getByLabelText("Expires") as HTMLInputElement;
    expect(expires.value).toBe("2026-10-30");
    fireEvent.change(expires, { target: { value: "" } });
    fireEvent.click(screen.getByRole("button", { name: /Approve wording/ }));
    await waitFor(() => expect(approveProposal).toHaveBeenCalled());
    const clearedDates = (approveProposal.mock.calls[0] as unknown[])[6];
    expect(clearedDates).not.toHaveProperty("expires_at");
  });

  it("sends the suggested expiry timestamp unchanged when its date is kept", async () => {
    const approveProposal = vi.fn(async () => ({}) as Awaited<ReturnType<BrainClient["approveProposal"]>>);
    const temporary: Proposal = {
      ...proposal("p-expiry-unchanged", "s-expiry-unchanged", "Staging", "The staging DB is in use until Friday."),
      suggested_expires_at: "2026-10-30T23:59:59.999999Z",
      expiry_phrase: "until Friday",
    };
    render(
      <BrainClientContext.Provider value={{ ...createDemoClient(), approveProposal } as BrainClient}>
        <InboxView proposals={[temporary]} onChanged={vi.fn(async () => {})} onNotice={vi.fn()} onError={vi.fn()} />
      </BrainClientContext.Provider>,
    );
    expect(screen.getByLabelText("Expires")).toHaveValue("2026-10-30");
    fireEvent.click(screen.getByRole("button", { name: /Approve wording/ }));
    await waitFor(() => expect(approveProposal).toHaveBeenCalled());
    const unchangedDates = (approveProposal.mock.calls[0] as unknown[])[6];
    expect(unchangedDates).toHaveProperty(
      "expires_at",
      "2026-10-30T23:59:59.999999Z",
    );
  });

  it("sends a reviewer-changed expiry", async () => {
    const approveProposal = vi.fn(async () => ({}) as Awaited<ReturnType<BrainClient["approveProposal"]>>);
    const temporary: Proposal = {
      ...proposal("p-expiry-change", "s-expiry-change", "Staging", "The staging DB is in use until Friday."),
      suggested_expires_at: "2026-10-30T23:59:59.999999Z",
      expiry_phrase: "until Friday",
    };
    render(
      <BrainClientContext.Provider value={{ ...createDemoClient(), approveProposal } as BrainClient}>
        <InboxView proposals={[temporary]} onChanged={vi.fn(async () => {})} onNotice={vi.fn()} onError={vi.fn()} />
      </BrainClientContext.Provider>,
    );
    fireEvent.change(screen.getByLabelText("Expires"), { target: { value: "2026-11-02" } });
    fireEvent.click(screen.getByRole("button", { name: /Approve wording/ }));
    await waitFor(() => expect(approveProposal).toHaveBeenCalled());
    const changedDates = (approveProposal.mock.calls[0] as unknown[])[6];
    expect(changedDates).toHaveProperty("expires_at", "2026-11-02T23:59:59.999999Z");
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

  it("navigates the grouped queue order with the pager and j shortcut", () => {
    const interleaved = [
      proposal("a2", "a", "Source A", "A2"),
      proposal("b1", "b", "Source B", "B1"),
      proposal("a1", "a", "Source A", "A1"),
    ];
    renderInbox({}, interleaved);
    const pager = () => document.querySelector('[data-pager-variant="desktop"]') as HTMLElement;
    fireEvent.click(within(pager()).getByRole("button", { name: "Next proposal" }));
    expect(screen.getByRole("textbox", { name: "Proposed wording" })).toHaveValue("A1");
    expect(within(pager()).getByText("2 of 3")).toBeInTheDocument();

    fireEvent.click(within(pager()).getByRole("button", { name: "Previous proposal" }));
    fireEvent.keyDown(window, { key: "j" });
    expect(screen.getByRole("textbox", { name: "Proposed wording" })).toHaveValue("A1");
    expect(within(pager()).getByText("2 of 3")).toBeInTheDocument();
  });

  it("keeps desktop pager focus after selection and moves it off the disabled boundary button", () => {
    renderInbox({});
    const pager = () => document.querySelector('[data-pager-variant="desktop"]') as HTMLElement;
    fireEvent.click(within(pager()).getByRole("button", { name: "Next proposal" }));
    expect(pager().querySelector('[data-pager="next"]')).toHaveFocus();
    fireEvent.click(pager().querySelector('[data-pager="next"]')!);
    expect(screen.getByRole("textbox", { name: "Proposed wording" })).toHaveValue(queue[2].statement);
    expect(pager().querySelector('[data-pager="prev"]')).toHaveFocus();
  });

  it("shows the newest version containing the excerpt and marks its first occurrence", async () => {
    const item = proposal("source-dialog", "s1", "Pricing notes", "Exact quote from the source.");
    const version = (id: string, number: number, content: string): SourceVersion => ({
      id,
      source_id: "s1",
      version: number,
      content_hash: `hash-${id}`,
      content,
      parser_version: "test",
      change_note: "",
      created_at: `2026-10-${String(number + 1).padStart(2, "0")}T10:00:00Z`,
      span_count: 1,
      proposal_count: 1,
    });
    const sourceVersions = vi.fn(async () => [
      version("v1", 1, `Earlier text. ${item.source_excerpt} Later text.`),
      version("v2", 2, "The latest version no longer contains the quoted text."),
    ]);
    renderInbox({ sourceVersions }, [item]);
    fireEvent.click(screen.getByRole("button", { name: "Open source Pricing notes" }));
    const dialog = await screen.findByRole("dialog", { name: "Pricing notes" });
    await waitFor(() => expect(dialog).toHaveTextContent("Version 1 of 2"));
    expect(dialog.querySelector("mark")?.textContent).toBe(item.source_excerpt);
    expect(within(dialog).getByRole("region", { name: "Source text" })).toHaveAttribute("tabindex", "0");
    expect(sourceVersions).toHaveBeenCalledWith("s1");
  });

  it("ignores review shortcuts while source evidence is open", async () => {
    const sourceVersions = vi.fn(async (): Promise<SourceVersion[]> => []);
    renderInbox({ sourceVersions });
    const pager = () => document.querySelector('[data-pager-variant="desktop"]') as HTMLElement;
    fireEvent.click(screen.getByRole("button", { name: "Open source Pricing notes" }));
    await screen.findByRole("dialog", { name: "Pricing notes" });
    fireEvent.keyDown(window, { key: "j" });
    fireEvent.keyDown(window, { key: "x" });
    expect(within(pager()).getByText("1 of 3")).toBeInTheDocument();
    expect(screen.getByLabelText("Select: Enterprise customers pay annually.")).not.toBeChecked();
  });

  it("preserves wording edits and restores focus after closing source evidence", async () => {
    const item = proposal("source-dialog-edit", "s1", "Pricing notes", "Exact quote from the source.");
    const sourceVersions = vi.fn(async (): Promise<SourceVersion[]> => [{
      id: "v1",
      source_id: "s1",
      version: 1,
      content_hash: "hash-v1",
      content: `Before. ${item.source_excerpt} After.`,
      parser_version: "test",
      change_note: "Original",
      created_at: "2026-10-28T10:00:00Z",
      span_count: 1,
      proposal_count: 1,
    }]);
    renderInbox({ sourceVersions }, [item]);
    const wording = screen.getByRole("textbox", { name: "Proposed wording" });
    fireEvent.change(wording, { target: { value: "Edited wording stays in the editor." } });
    const trigger = screen.getByRole("button", { name: "Open source Pricing notes" });
    fireEvent.click(trigger);
    const close = await screen.findByRole("button", { name: "Close source evidence" });
    expect(close).toHaveFocus();
    fireEvent.click(close);
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "Pricing notes" })).not.toBeInTheDocument());
    expect(wording).toHaveValue("Edited wording stays in the editor.");
    expect(trigger).toHaveFocus();
  });

  it("shows the latest source version and warning when no version contains the excerpt", async () => {
    const item = proposal("source-dialog-missing", "s1", "Pricing notes", "Quoted text missing from history.");
    const sourceVersions = vi.fn(async (): Promise<SourceVersion[]> => [
      { id: "v1", source_id: "s1", version: 1, content_hash: "hash-v1", content: "Original content.", parser_version: "test", change_note: "Original", created_at: "2026-10-27T10:00:00Z", span_count: 1, proposal_count: 1 },
      { id: "v2", source_id: "s1", version: 2, content_hash: "hash-v2", content: "Latest content.", parser_version: "test", change_note: "Edited", created_at: "2026-10-28T10:00:00Z", span_count: 1, proposal_count: 1 },
    ]);
    renderInbox({ sourceVersions }, [item]);
    fireEvent.click(screen.getByRole("button", { name: "Open source Pricing notes" }));
    const dialog = await screen.findByRole("dialog", { name: "Pricing notes" });
    await waitFor(() => expect(dialog).toHaveTextContent("Version 2 of 2"));
    expect(dialog).toHaveTextContent("Latest content.");
    expect(dialog).toHaveTextContent("The quoted text isn't in any stored version of this source.");
    expect(dialog.querySelector("mark")).toBeNull();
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

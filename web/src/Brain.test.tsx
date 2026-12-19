import { describe, expect, it, vi } from "vitest";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { BrainView } from "./LivePages";
import { BrainClientContext, type BrainClient } from "./client";
import { createDemoClient } from "./demo";
import type { Knowledge } from "./api";
import { calendarDate, shortDate } from "./dates";

const due: Knowledge = { id: "k1", proposal_id: "p1", source_id: "s1", source_title: "Pricing", type: "fact", statement: "Enterprise pays 1200 dollars per seat.", rationale: "", source_excerpt: "Enterprise pays 1200 dollars per seat.", status: "canonical", version: 1, approved_at: "2026-01-01T00:00:00Z", revision_count: 1, stale: false, conflict_ids: [], review_by: "2026-02-01T00:00:00Z", due_for_review: true, expired: false };
const fine: Knowledge = { ...due, id: "k2", statement: "Lessons stay true.", review_by: null, due_for_review: false };

describe("brain dates", () => {
  it("counts due items as needing attention and confirms one as still true", async () => {
    const markReviewed = vi.fn(async () => ({ ...due, due_for_review: false }));
    const onNotice = vi.fn();
    render(
      <BrainClientContext.Provider value={{ ...createDemoClient(), markReviewed } as BrainClient}>
        <BrainView recordId="k1" onSelect={vi.fn()} initial={[due, fine]} onChanged={vi.fn(async () => {})} onNotice={onNotice} onError={vi.fn()} />
      </BrainClientContext.Provider>,
    );
    expect(screen.getByRole("button", { name: /^Needs attention \d/ }).textContent).toBe("Needs attention 1");
    expect(screen.getByText("Due for review")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /Still true/ }));
    await waitFor(() => expect(markReviewed).toHaveBeenCalledWith("k1", 90));
    expect(onNotice).toHaveBeenCalledWith("Marked as still true. Next review in 90 days.");
  });
});

describe("brain list totals", () => {
  it("ignores slow history responses after a search and after returning to live data", async () => {
    const client = createDemoClient();
    let finish!: (rows: Knowledge[]) => void;
    vi.spyOn(client, "knowledge")
      .mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }))
      .mockResolvedValueOnce([fine])
      .mockRejectedValueOnce(new Error("History offline"));
    const error = vi.fn();
    render(
      <BrainClientContext.Provider value={client}>
        <BrainView onSelect={vi.fn()} initial={[due]} onChanged={vi.fn()} onNotice={vi.fn()} onError={error} />
      </BrainClientContext.Provider>,
    );
    fireEvent.click(screen.getByText("History"));
    fireEvent.click(screen.getByLabelText("Include superseded"));
    expect(screen.getByRole("status")).toHaveTextContent("Loading history");
    const search = screen.getByRole("searchbox");
    fireEvent.change(search, { target: { value: "Lessons" } });
    await screen.findByText(fine.statement);
    await act(async () => finish([]));
    expect(screen.getByRole("status")).toHaveTextContent("1 historical item");
    fireEvent.change(search, { target: { value: "" } });
    await screen.findByText("History unavailable");
    expect(error).toHaveBeenCalledWith("History offline");
    expect(screen.queryByText("No approved matches")).toBeNull();
    fireEvent.click(screen.getByText("Reset to live"));
    expect(screen.getByText(due.statement)).toBeVisible();
  });

  it("shows the loaded knowledge count against the workspace total", () => {
    render(
      <BrainClientContext.Provider value={createDemoClient()}>
        <BrainView
          recordId={undefined}
          onSelect={vi.fn()}
          initial={[due, fine]}
          total={197}
          onChanged={vi.fn(async () => {})}
          onNotice={vi.fn()}
          onError={vi.fn()}
        />
      </BrainClientContext.Provider>,
    );
    expect(screen.getByText("2 canonical items · Showing 2 of 197")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "All knowledge 2" })).toBeInTheDocument();
  });

  it("fetches a selected record that is not in the initial list", async () => {
    const client = createDemoClient();
    const record = await client.knowledgeRecord("sample-knowledge-old");
    const knowledgeRecord = vi.spyOn(client, "knowledgeRecord");
    render(
      <BrainClientContext.Provider value={client}>
        <BrainView
          recordId={record.id}
          onSelect={vi.fn()}
          initial={[due, fine]}
          onChanged={vi.fn(async () => {})}
          onNotice={vi.fn()}
          onError={vi.fn()}
        />
      </BrainClientContext.Provider>,
    );
    expect(await screen.findByRole("heading", { name: record.statement })).toBeInTheDocument();
    expect(screen.getByText("Replaced")).toBeInTheDocument();
    expect(knowledgeRecord).toHaveBeenCalledWith(record.id);
  });

  it("resets the date form when switching selected records", async () => {
    const client = createDemoClient();
    const props = {
      onSelect: vi.fn(),
      initial: [due, fine],
      onChanged: vi.fn(async () => {}),
      onNotice: vi.fn(),
      onError: vi.fn(),
    };
    const { rerender } = render(
      <BrainClientContext.Provider value={client}>
        <BrainView recordId={due.id} {...props} />
      </BrainClientContext.Provider>,
    );
    await screen.findByRole("heading", { name: due.statement });
    fireEvent.click(screen.getByText(/^Dates/));
    expect(screen.getByLabelText("Review by")).toHaveValue("2026-02-01");

    rerender(
      <BrainClientContext.Provider value={client}>
        <BrainView recordId={fine.id} {...props} />
      </BrainClientContext.Provider>,
    );
    await screen.findByRole("heading", { name: fine.statement });
    fireEvent.click(screen.getByText(/^Dates/));
    expect(screen.getByLabelText("Review by")).toHaveValue("");
  });

  it("refetches an unlisted record after a successful mutation", async () => {
    const client = createDemoClient();
    const record = await client.knowledgeRecord("sample-knowledge-1");
    const knowledgeRecord = vi.spyOn(client, "knowledgeRecord");
    knowledgeRecord.mockClear();
    const onChanged = vi.fn(async () => {});
    render(
      <BrainClientContext.Provider value={client}>
        <BrainView
          recordId={record.id}
          onSelect={vi.fn()}
          initial={[due, fine]}
          onChanged={onChanged}
          onNotice={vi.fn()}
          onError={vi.fn()}
        />
      </BrainClientContext.Provider>,
    );
    await screen.findByRole("heading", { name: record.statement });
    await waitFor(() => expect(knowledgeRecord).toHaveBeenCalledTimes(1));
    fireEvent.click(screen.getByText(/^Dates/));
    fireEvent.click(screen.getByRole("button", { name: /Still true, review again in 90 days/ }));
    await waitFor(() => expect(onChanged).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(knowledgeRecord).toHaveBeenCalledTimes(2));
  });

  it("keeps replaced records read-only while showing their evidence and history", async () => {
    const client = createDemoClient();
    const record = {
      ...(await client.knowledgeRecord("sample-knowledge-old")),
      review_by: "2026-12-15T00:00:00Z",
      expires_at: "2027-01-31T00:00:00Z",
      last_reviewed_at: "2026-06-01T00:00:00Z",
    };
    vi.spyOn(client, "knowledgeRecord").mockResolvedValue(record);
    render(
      <BrainClientContext.Provider value={client}>
        <BrainView
          recordId={record.id}
          onSelect={vi.fn()}
          initial={[due, fine]}
          onChanged={vi.fn(async () => {})}
          onNotice={vi.fn()}
          onError={vi.fn()}
        />
      </BrainClientContext.Provider>,
    );
    await screen.findByRole("heading", { name: record.statement });

    expect(screen.getByText("Replaced")).toBeInTheDocument();
    const dates = screen.getByText(/Dates · last confirmed/).closest("details");
    expect(dates).toBeInTheDocument();
    const dateList = within(dates!);
    expect(dateList.getByText("True as of").nextElementSibling).toHaveTextContent("—");
    expect(dateList.getByText("Review by").nextElementSibling).toHaveTextContent(calendarDate(record.review_by));
    expect(dateList.getByText("Stop using after").nextElementSibling).toHaveTextContent(calendarDate(record.expires_at));
    expect(dateList.getByText("Last confirmed").nextElementSibling).toHaveTextContent(shortDate(record.last_reviewed_at));
    expect(screen.queryByRole("button", { name: /Still true/ })).toBeNull();
    expect(screen.queryByRole("button", { name: "Save dates" })).toBeNull();
    expect(screen.queryByLabelText("New canonical wording")).toBeNull();
    expect(screen.queryByRole("button", { name: "Approve new revision" })).toBeNull();
    expect(screen.queryByText(/inspect or supersede/)).toBeNull();
    expect(screen.getByText(/inspect history/)).toBeInTheDocument();
    const evidence = screen.getByRole("region", { name: "Exact source evidence" });
    expect(within(evidence).getByText(record.source_excerpt)).toBeInTheDocument();

    fireEvent.click(screen.getByText(/inspect history/));
    expect(await screen.findByText("Revision 1")).toBeInTheDocument();
  });
});

const stylesheets = import.meta.glob("./*.css", { query: "?raw", import: "default", eager: true }) as Record<string, string>;

describe("time-travel bar theming", () => {
  it("styles the bar from theme tokens instead of inline light colours", () => {
    const { container } = render(
      <BrainClientContext.Provider value={createDemoClient()}>
        <BrainView recordId={undefined} onSelect={vi.fn()} initial={[fine]} onChanged={vi.fn(async () => {})} onNotice={vi.fn()} onError={vi.fn()} />
      </BrainClientContext.Provider>,
    );
    const bar = container.querySelector<HTMLElement>(".time-travel-bar");
    expect(bar).toBeTruthy();
    for (const el of [bar!, ...bar!.querySelectorAll<HTMLElement>("*")]) {
      expect(el.style.background, el.outerHTML).toBe("");
      expect(el.style.backgroundColor, el.outerHTML).toBe("");
      expect(el.style.color, el.outerHTML).toBe("");
    }
  });

  it("only references custom properties that the themes define", () => {
    const css = Object.values(stylesheets).join("\n");
    const defined = new Set([...css.matchAll(/(--[\w-]+)\s*:/g)].map((m) => m[1]));
    const rules = [...css.matchAll(/([^{}]*\.time-travel-bar[^{}]*)\{([^{}]*)\}/g)];
    expect(rules.length).toBeGreaterThan(0);
    const used = rules.flatMap(([, , body]) => [...body.matchAll(/var\(\s*(--[\w-]+)/g)].map((m) => m[1]));
    expect(used).toContain("--surface-soft");
    expect(used.filter((name) => !defined.has(name))).toEqual([]);
  });
});

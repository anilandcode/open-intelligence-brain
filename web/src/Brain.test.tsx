import { describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { BrainView } from "./LivePages";
import { BrainClientContext, type BrainClient } from "./client";
import { createDemoClient } from "./demo";
import type { Knowledge } from "./api";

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

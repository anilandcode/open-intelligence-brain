import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { BrainClientContext } from "./client";
import { createDemoClient } from "./demo";
import { AgentRuns } from "./AgentRuns";

afterEach(cleanup);

function setup(client = createDemoClient()) {
  render(<BrainClientContext.Provider value={client}><AgentRuns /></BrainClientContext.Provider>);
  return { client, view: within(screen.getByRole("region", { name: "Agent Orchestrator" })) };
}

describe("AgentRuns", () => {
  it("shows the run tree, routing decision, attempts, evidence and unreviewed draft", async () => {
    const { view } = setup();
    fireEvent.click(await view.findByRole("button", { name: /Draft a handoff for the first week/ }));
    const detail = within(view.getByRole("group", { name: "Run detail" }));
    expect(detail.getByText("Research, draft and verify is the default for an open request.")).toBeTruthy();
    expect(detail.getByText(/Rule: default_pipeline/)).toBeTruthy();
    for (const agent of ["researcher", "summarizer", "verifier"]) expect(detail.getByText(agent)).toBeTruthy();
    expect(detail.getByText("Worker stopped; lease expired.")).toBeTruthy();
    expect(detail.getByText(/Attempt 2 · worker-2/)).toBeTruthy();
    expect(detail.getByText("Verifier: pass")).toBeTruthy();
    expect(detail.getByText("Unreviewed")).toBeTruthy();
    expect(detail.getByText("who sends the first recap")).toBeTruthy();
    expect(detail.getByRole("link", { name: /Onboarding playbook/ }).getAttribute("href")).toContain("sources?record=sample-source-1");
    expect(detail.queryByRole("button", { name: "Cancel run" })).toBeNull();
  });

  it("says when the agents abstained", async () => {
    const { view } = setup();
    fireEvent.click(await view.findByRole("button", { name: /renewal discount policy/ }));
    expect(view.getByText("The agents abstained: no approved evidence answers this.")).toBeTruthy();
  });

  it("dispatches agents on a job and cancels the pending run", async () => {
    const client = createDemoClient();
    const dispatch = vi.spyOn(client, "dispatchAgentRun");
    const { view } = setup(client);
    fireEvent.click(await view.findByRole("button", { name: "Dispatch agents" }));
    const form = within(await view.findByRole("form", { name: "Dispatch agents" }));
    fireEvent.change(form.getByLabelText(/Question/), { target: { value: "Who owns onboarding?" } });
    fireEvent.click(form.getByRole("button", { name: "Dispatch" }));
    const detail = within(await view.findByRole("group", { name: "Run detail" }));
    expect(dispatch).toHaveBeenCalledWith(expect.objectContaining({
      job_id: "sample-job-1", agent: "auto", client: "web", question: "Who owns onboarding?",
      idempotency_key: expect.any(String),
    }));
    expect(detail.getByRole("heading", { name: "Who owns onboarding?" })).toBeTruthy();
    fireEvent.click(detail.getByRole("button", { name: "Cancel run" }));
    expect((await detail.findAllByText("Canceled by Demo workspace")).length).toBeGreaterThan(0);
    expect(detail.queryByRole("button", { name: "Cancel run" })).toBeNull();
  });

  it("disables an agent in the registry and records the fallback on the next run", async () => {
    const { view } = setup();
    const registry = within(await view.findByRole("group", { name: "Agent registry" }));
    const toggles = await registry.findAllByRole("checkbox", { name: "Enabled" });
    expect(toggles).toHaveLength(3);
    expect(registry.getAllByText("Cannot: approval, canonical_write, external_write")).toHaveLength(3);
    fireEvent.click(toggles[2]);
    await vi.waitFor(() => expect((registry.getAllByRole("checkbox", { name: "Enabled" })[2] as HTMLInputElement).checked).toBe(false));
    fireEvent.click(view.getByRole("button", { name: "Dispatch agents" }));
    fireEvent.click(within(await view.findByRole("form", { name: "Dispatch agents" })).getByRole("button", { name: "Dispatch" }));
    expect(await view.findByText("verifier is disabled in this workspace; its step was skipped.")).toBeTruthy();
  });

  it("offers a retry when runs cannot be loaded", async () => {
    const client = createDemoClient();
    const list = vi.spyOn(client, "listAgentRuns").mockRejectedValueOnce(new Error("Workspace offline."));
    const { view } = setup(client);
    fireEvent.click(await view.findByRole("button", { name: "Retry agent runs" }));
    expect(await view.findByRole("button", { name: /renewal discount policy/ })).toBeTruthy();
    expect(list).toHaveBeenCalledTimes(2);
  });
});

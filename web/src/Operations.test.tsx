import { fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { api } from "./api";
import { BrainClientContext } from "./client";
import { createDemoClient } from "./demo";
import { Operations } from "./Operations";

function setup(client = createDemoClient()) {
  render(<BrainClientContext.Provider value={client}><Operations onNavigate={vi.fn()} /></BrainClientContext.Provider>);
  return within(screen.getByRole("region", { name: "Shared-Context Jobs & Handoff" }));
}

async function openSample(jobs: ReturnType<typeof within>) {
  fireEvent.click(await jobs.findByRole("button", { name: /Prepare the onboarding handoff/ }));
  await jobs.findByRole("heading", { name: "Prepare the onboarding handoff" });
}

function fillCheckpoint(jobs: ReturnType<typeof within>) {
  fireEvent.change(jobs.getByLabelText("Summary"), { target: { value: "Reviewed the kickoff outline." } });
  fireEvent.change(jobs.getByLabelText(/Next steps \(one per line\)/), { target: { value: "Send the recap\n\nInvite the owner" } });
  fireEvent.change(jobs.getByLabelText("Status"), { target: { value: "paused" } });
}

afterEach(() => vi.unstubAllGlobals());

describe("Operations shared-context jobs", () => {
  it("shows both timeline clocks and exact evidence links for the selected job", async () => {
    const client = createDemoClient();
    const timeline = vi.spyOn(client, "timeline");
    const jobs = setup(client);
    await openSample(jobs);
    fireEvent.click(jobs.getByRole("button", { name: "Show Job Timeline" }));
    const history = within(jobs.getByRole("region", { name: "Job Timeline" }));
    const source = (await history.findByText("Customer interview captured after the call.")).closest("li")!;
    expect(within(source).getByText("Occurred")).toBeVisible();
    expect(within(source).getByText("Recorded")).toBeVisible();
    const [occurred, recorded] = source.querySelectorAll("time");
    expect(occurred.dateTime).not.toBe(recorded.dateTime);
    expect(within(source).getByRole("link", { name: "Original source" })).toHaveAttribute("href", "#/console/sources?record=sample-source-1");
    expect(history.getByRole("link", { name: "Revision history" })).toHaveAttribute("href", "#/console/brain?record=sample-knowledge-1");
    fireEvent.change(history.getByLabelText("Order by"), { target: { value: "recorded_at" } });
    expect(timeline).toHaveBeenLastCalledWith({ job_id: "sample-job-1", clock: "recorded_at" });
    expect(await history.findByText("Customer interview captured after the call.")).toBeVisible();
  });

  it("allows retrying an unavailable timeline and shows an empty state", async () => {
    const client = createDemoClient();
    vi.spyOn(client, "timeline").mockRejectedValueOnce(new Error("offline")).mockResolvedValue([]);
    const jobs = setup(client);
    await openSample(jobs);
    fireEvent.click(jobs.getByRole("button", { name: "Show Job Timeline" }));
    const history = within(jobs.getByRole("region", { name: "Job Timeline" }));
    expect(await history.findByRole("alert")).toHaveTextContent("Couldn’t load the timeline");
    fireEvent.click(history.getByRole("button", { name: "Retry timeline" }));
    expect(await history.findByText("No timeline events yet.")).toBeVisible();
  });
  it("lists job status, sensitivity, version and last client", async () => {
    const jobs = setup();
    const row = within(await jobs.findByRole("button", { name: /Prepare the onboarding handoff/ }));
    for (const text of ["active", "internal", "v2", "Last client: codex"]) expect(row.getByText(text)).toBeVisible();
  });

  it("resumes a job with cited canonical knowledge separate from unreviewed drafts and a copyable brief", async () => {
    const jobs = setup();
    await openSample(jobs);
    for (const text of ["Collected first-week guidance and drafted the kickoff outline.", "Confirm the first-week owner.",
      "Keep the handoff to one page.", "Who will send the first recap?", "Kickoff outline"]) expect(jobs.getByText(text)).toBeVisible();
    const approved = within(jobs.getByRole("region", { name: "Cited Canonical Knowledge" }));
    const drafts = within(jobs.getByRole("region", { name: "Unreviewed Drafts" }));
    const statement = "Assign one named owner for the first customer week.";
    const draft = "Draft: send the kickoff agenda a day early.";
    expect(approved.getByText(statement)).toBeVisible();
    expect(approved.getByRole("link", { name: "Customer onboarding interview" })).toHaveAttribute("href", "#/console/sources?record=sample-source-1");
    expect(approved.queryByText(draft)).toBeNull();
    expect(drafts.getByText(draft)).toBeVisible();
    expect(drafts.queryByText(statement)).toBeNull();
    const brief = jobs.getByRole<HTMLTextAreaElement>("textbox", { name: "Handoff brief" });
    expect(brief).toHaveAttribute("readonly");
    expect(brief.value).toContain("## Approved canonical knowledge");
    expect(brief.value).toContain("## Unreviewed drafts");
  });

  it("creates a job from an empty list and opens its empty context", async () => {
    const client = createDemoClient();
    vi.spyOn(client, "listJobs").mockResolvedValue([]);
    const create = vi.spyOn(client, "createJob");
    const jobs = setup(client);
    expect(await jobs.findByText(/No jobs yet/)).toBeVisible();
    fireEvent.click(jobs.getByRole("button", { name: "New job" }));
    fireEvent.change(jobs.getByLabelText("Title"), { target: { value: "Review results" } });
    fireEvent.change(jobs.getByLabelText("Goal"), { target: { value: "Compare the survey results" } });
    fireEvent.change(jobs.getByLabelText("Sensitivity"), { target: { value: "private" } });
    fireEvent.change(jobs.getByLabelText("Client"), { target: { value: "hermes" } });
    fireEvent.click(jobs.getByRole("button", { name: "Create job" }));
    expect(await jobs.findByText("Compare the survey results")).toBeVisible();
    expect(create).toHaveBeenCalledWith({ title: "Review results", goal: "Compare the survey results", sensitivity: "private", client: "hermes" });
    expect(jobs.getByRole("button", { name: /Review results active private v1 Last client: hermes/ })).toBeVisible();
    expect(jobs.getByText("No checkpoint yet.")).toBeVisible();
  });

  it("submits a web checkpoint and updates the version and status", async () => {
    const client = createDemoClient();
    const save = vi.spyOn(client, "checkpointJob");
    const jobs = setup(client);
    await openSample(jobs);
    fillCheckpoint(jobs);
    fireEvent.click(jobs.getByRole("button", { name: "Save checkpoint" }));
    expect(await jobs.findByText("Reviewed the kickoff outline.")).toBeVisible();
    expect(save).toHaveBeenCalledWith("sample-job-1", expect.objectContaining({
      expected_version: 2, summary: "Reviewed the kickoff outline.", client: "web", status: "paused",
      next_steps: ["Send the recap", "Invite the owner"], decisions: ["Keep the handoff to one page."],
    }));
    expect(jobs.getByRole("button", { name: /paused internal v3 Last client: web/ })).toBeVisible();
  });

  it("handles a REST 409 without overwriting newer context or discarding the draft", async () => {
    const client = createDemoClient();
    const jobs = setup({ ...client, checkpointJob: api.checkpointJob });
    await openSample(jobs);
    const latest = await client.checkpointJob("sample-job-1", { expected_version: 2, summary: "Hermes saved first.", client: "hermes" });
    const fetch = vi.fn().mockResolvedValue(new Response(JSON.stringify({
      detail: { current_version: latest.job.version, latest_checkpoint: latest.latest_checkpoint },
    }), { status: 409 }));
    vi.stubGlobal("fetch", fetch);
    fillCheckpoint(jobs);
    fireEvent.click(jobs.getByRole("button", { name: "Save checkpoint" }));
    expect(await jobs.findByRole("alert")).toHaveTextContent(/409 Conflict: another client updated this job to v3/);
    expect(jobs.getByRole("button", { name: "Save checkpoint" })).toBeDisabled();
    expect(fetch).toHaveBeenCalledTimes(1);
    fireEvent.click(jobs.getByRole("button", { name: "Reload context" }));
    expect(await jobs.findByText("Hermes saved first.")).toBeVisible();
    expect(jobs.getByLabelText("Summary")).toHaveValue("Reviewed the kickoff outline.");
    expect(jobs.getByRole("button", { name: "Save checkpoint" })).toBeEnabled();
  });
});

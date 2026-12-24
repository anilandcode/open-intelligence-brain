import { describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { CheckupView } from "./Checkup";
import { BrainClientContext, type BrainClient } from "./client";
import { createDemoClient } from "./demo";

function setup(client: BrainClient = createDemoClient()) {
  const onChanged = vi.fn(async () => {});
  const onNotice = vi.fn();
  const onError = vi.fn();
  const view = render(
    <BrainClientContext.Provider value={client}>
      <CheckupView onChanged={onChanged} onNotice={onNotice} onError={onError} />
    </BrainClientContext.Provider>,
  );
  return { client, onChanged, onNotice, onError, ...view };
}
const fact = (name: string) => screen.findByRole("heading", { level: 2, name });
const FIRST = "Assign one named owner for the first customer week.";
const SECOND = "Record the rationale behind each product decision.";

describe("fact check", () => {
  it("keeps one, retires one by keyboard, then restores it", async () => {
    const { client, onChanged, unmount } = setup();
    await fact(FIRST);
    expect(screen.getByRole("status")).toHaveTextContent("0 of 2 checked, 2 to go");
    fireEvent.click(screen.getByRole("button", { name: /^Keep/ }));
    const second = await fact(SECOND);
    await waitFor(() => expect(second).toHaveFocus());

    fireEvent.keyDown(document, { key: "r" });
    expect(await screen.findByText("Every fact is checked")).toBeTruthy();
    expect((await client.knowledge()).map((item) => item.statement)).toEqual([FIRST]);
    fireEvent.click(screen.getByText("Retired facts (1)"));
    fireEvent.click(screen.getByRole("button", { name: `Restore ${SECOND}` }));
    await fact(SECOND);

    expect(onChanged).not.toHaveBeenCalled();
    unmount();
    expect(onChanged).toHaveBeenCalledTimes(1);
  });

  it("offers the full sentence for a cut-off fact and saves the correction", async () => {
    const client = createDemoClient();
    const report = await client.checkup();
    report.items[0].problems = ["cut_off"];
    report.items[0].suggestion = "Assign one named owner for the first customer week, on northwind.example.";
    client.checkup = async () => report;
    const save = vi.spyOn(client, "supersedeKnowledge");
    setup(client);
    await fact(FIRST);
    expect(screen.getByText("Looks cut off")).toBeTruthy();
    fireEvent.keyDown(document, { key: "f" });
    const field = screen.getByLabelText("Corrected wording") as HTMLTextAreaElement;
    expect(field.value).toBe(report.items[0].suggestion);
    // Letters typed into the field are words, not shortcuts.
    fireEvent.keyDown(field, { key: "r" });
    expect(screen.getByLabelText("Corrected wording")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Save correction" }));
    await fact(SECOND);
    expect(save).toHaveBeenCalledWith("sample-knowledge-1", report.items[0].suggestion, expect.any(String), expect.any(String));
  });

  it("skips without deciding, ignores browser shortcuts, and stays put when a save fails", async () => {
    const client = createDemoClient();
    client.retireKnowledge = vi.fn(async () => { throw new Error("Offline"); });
    const { onError } = setup(client);
    await fact(FIRST);
    fireEvent.keyDown(document, { key: "s" });
    await fact(SECOND);
    fireEvent.keyDown(document, { key: "r", metaKey: true });
    expect(client.retireKnowledge).not.toHaveBeenCalled();
    fireEvent.keyDown(document, { key: "r" });
    await waitFor(() => expect(onError).toHaveBeenCalledWith("Offline"));
    expect(screen.getByRole("heading", { level: 2, name: SECOND })).toBeTruthy();
    expect(screen.getByRole("status")).toHaveTextContent("0 of 2 checked");
  });
});

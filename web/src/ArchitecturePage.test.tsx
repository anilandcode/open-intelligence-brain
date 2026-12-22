import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";
import ArchitecturePage from "./ArchitecturePage";

it("offers the other theme", async () => {
  const change = vi.fn();
  const { rerender } = render(<ArchitecturePage theme="light" onThemeChange={change} />);
  await userEvent.click(screen.getByRole("button", { name: "Switch to dark theme" }));
  expect(change).toHaveBeenLastCalledWith("dark");
  rerender(<ArchitecturePage theme="dark" onThemeChange={change} />);
  await userEvent.click(screen.getByRole("button", { name: "Switch to light theme" }));
  expect(change).toHaveBeenLastCalledWith("light");
});

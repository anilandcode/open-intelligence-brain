import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { AuthUser } from "../api";
import { AccountMenu } from "./AccountMenu";

const profile: AuthUser = {
  id: "usr_ada",
  provider: "google",
  email: "ada@example.com",
  display_name: "Ada Lovelace",
  picture_url: "https://lh3.googleusercontent.com/a/ada",
};

function renderMenu(user?: AuthUser | null) {
  return render(
    <AccountMenu
      demo={false}
      user={user}
      status="Hosted interface"
      engineStatus="available"
      onChangeAccessToken={vi.fn()}
      onBackup={vi.fn()}
      onSignOut={vi.fn()}
    />,
  );
}

describe("AccountMenu identity", () => {
  it("renders a profile picture without sending a referrer", () => {
    const { container } = renderMenu(profile);
    const picture = container.querySelector(".ob-avatar-disc img")!;

    expect(picture).toHaveAttribute("src", profile.picture_url);
    expect(picture).toHaveAttribute("referrerpolicy", "no-referrer");
  });

  it("falls back to initials when the profile picture fails", () => {
    const { container } = renderMenu(profile);
    const picture = container.querySelector(".ob-avatar-disc img");

    fireEvent.error(picture!);

    expect(screen.getByText("AL")).toBeInTheDocument();
    expect(container.querySelector(".ob-avatar-disc img")).toBeNull();
  });

  it("shows an email initial when there is no picture or display name", () => {
    renderMenu({ ...profile, display_name: "", picture_url: "" });

    expect(screen.getByText("A")).toBeInTheDocument();
  });

  it("keeps the generic icon when there is no signed-in user", () => {
    const { container } = renderMenu(null);

    expect(screen.getByRole("button", { name: "Account and workspace" })).toBeInTheDocument();
    expect(container.querySelector(".ob-avatar-disc svg")).not.toBeNull();
    expect(container.querySelector(".ob-avatar-disc img")).toBeNull();
  });

  it("shows the signed-in person's name and email in the popover", () => {
    renderMenu(profile);

    fireEvent.click(screen.getByRole("button", { name: "Account: Ada Lovelace" }));

    expect(screen.getByText("Ada Lovelace")).toBeInTheDocument();
    expect(screen.getByText("ada@example.com")).toBeInTheDocument();
  });

  it("provides a sign-out action for a signed-in person", () => {
    const onSignOut = vi.fn();
    render(
      <AccountMenu
        demo={false}
        user={profile}
        status="Hosted interface"
        engineStatus="available"
        onChangeAccessToken={vi.fn()}
        onBackup={vi.fn()}
        onSignOut={onSignOut}
      />,
    );

    fireEvent.click(screen.getByRole("button", { name: "Account: Ada Lovelace" }));
    fireEvent.click(screen.getByRole("button", { name: "Sign out" }));

    expect(onSignOut).toHaveBeenCalledOnce();
  });
});

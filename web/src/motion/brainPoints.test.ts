import { describe, expect, it } from "vitest";
import { assignRoles } from "./brainPoints";

const count = (roles: string[], role: string) => roles.filter((item) => item === role).length;

describe("brain squares", () => {
  it("draws exactly one square per item while they fit", () => {
    const roles = assignRoles(1000, 12, 4);
    expect([count(roles, "approved"), count(roles, "held")]).toEqual([12, 4]);
  });
  it("keeps proportion past the grid and never hides a held item", () => {
    const roles = assignRoles(1000, 50_000, 1);
    expect([count(roles, "approved"), count(roles, "held")]).toEqual([999, 1]);
  });
  it("stays empty for an empty workspace", () => {
    expect(count(assignRoles(50, 0, 0), "empty")).toBe(50);
  });
});

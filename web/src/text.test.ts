import { describe, expect, it } from "vitest";
import { plainText } from "./text";

describe("plainText", () => {
  it("removes bold delimiters and leading list markers", () => {
    expect(plainText("**Decision supported:** yes")).toBe("Decision supported: yes");
    expect(plainText("- **Agent Debugger** tool")).toBe("Agent Debugger tool");
    expect(plainText("* list item")).toBe("list item");
    expect(plainText("__double underscore__ text")).toBe("double underscore text");
  });

  it("removes inline code markers and markdown links", () => {
    expect(plainText("Use `plain text` and [the source](https://example.com)")).toBe(
      "Use plain text and the source",
    );
  });

  it("removes leading quote and heading markers", () => {
    expect(plainText('> "Conversion-ready" d')).toBe('"Conversion-ready" d');
    expect(plainText("### Heading\n- item")).toBe("Heading item");
  });

  it("drops an unterminated trailing citation", () => {
    expect(plainText("Employers want X ([Palantir FDSE](https://jobs.")).toBe(
      "Employers want X",
    );
    expect(plainText("Keep this([label](https://example.com")).toBe("Keep this");
  });

  it("collapses whitespace and trims", () => {
    expect(plainText("  one \n\t two   ")).toBe("one two");
  });
});

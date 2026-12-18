import { describe, expect, it } from "vitest";

const designCss = import.meta.glob("./*.css", { query: "?raw", import: "default", eager: true }) as Record<string, string>;
const shellTsx = import.meta.glob("../shell/*.tsx", { query: "?raw", import: "default", eager: true }) as Record<string, string>;
const designTsx = import.meta.glob("./*.tsx", { query: "?raw", import: "default", eager: true }) as Record<string, string>;
const tokenCss = designCss["./tokens.css"];

function blockFor(selector: string): string {
  const escaped = selector.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const match = tokenCss.match(new RegExp(`${escaped}\\s*\\{([\\s\\S]*?)\\}`));
  if (!match) throw new Error(`Missing token block ${selector}`);
  return match[1];
}

describe("console design tokens", () => {
  it("keeps raw color literals in tokens.css only", () => {
    const rawColor = /#[\da-f]{3,8}\b|\b(?:rgb|hsl|hwb|oklch|oklab|lab|lch)\s*\(/i;
    const matches = Object.entries(designCss)
      .filter(([path, content]) => path !== "./tokens.css" && rawColor.test(content))
      .map(([path]) => path);
    expect(matches).toEqual([]);
  });

  it("defines every design-system and shell token reference", () => {
    const references = [
      ...Object.values(designCss),
      ...Object.values(shellTsx),
      ...Object.values(designTsx),
    ].flatMap((content) =>
      [...content.matchAll(/var\(\s*(--ob-[\w-]+)/g)].map((match) => match[1]),
    );
    const defined = new Set([...tokenCss.matchAll(/(--ob-[\w-]+)\s*:/g)].map((match) => match[1]));
    expect([...new Set(references)].filter((token) => !defined.has(token))).toEqual([]);
  });

  it("defines every light color token in dark mode", () => {
    const lightTokens = blockFor(':root[data-surface="console"]');
    const darkTokens = blockFor(':root[data-surface="console"][data-theme="dark"]');
    const lightColors = [...lightTokens.matchAll(/(--ob-color-[\w-]+)\s*:/g)].map((match) => match[1]);
    const darkColors = new Set([...darkTokens.matchAll(/(--ob-color-[\w-]+)\s*:/g)].map((match) => match[1]));
    expect(lightColors.filter((token) => !darkColors.has(token))).toEqual([]);
  });

  it("defines brand, success, and focus colors in both themes", () => {
    const lightTokens = blockFor(':root[data-surface="console"]');
    const darkTokens = blockFor(':root[data-surface="console"][data-theme="dark"]');
    for (const token of ["--ob-color-brand", "--ob-color-success", "--ob-color-focus"]) {
      expect(lightTokens).toMatch(new RegExp(`${token}\\s*:\\s*#[\\da-f]{6};`, "i"));
      expect(darkTokens).toMatch(new RegExp(`${token}\\s*:\\s*#[\\da-f]{6};`, "i"));
    }
  });
});

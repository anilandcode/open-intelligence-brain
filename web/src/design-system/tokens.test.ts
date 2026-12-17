import { readdirSync, readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

const designSystemDirectory = dirname(fileURLToPath(import.meta.url));
const sourceDirectory = dirname(designSystemDirectory);
const tokenCss = readFileSync(join(designSystemDirectory, "tokens.css"), "utf8");

function filesUnder(directory: string, extension: string): string[] {
  return readdirSync(directory, { withFileTypes: true }).flatMap((entry) => {
    const path = join(directory, entry.name);
    return entry.isDirectory()
      ? filesUnder(path, extension)
      : entry.name.endsWith(extension)
        ? [path]
        : [];
  });
}

function blockFor(selector: string): string {
  const escaped = selector.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const match = tokenCss.match(new RegExp(`${escaped}\\s*\\{([\\s\\S]*?)\\}`));
  if (!match) throw new Error(`Missing token block ${selector}`);
  return match[1];
}

describe("console design tokens", () => {
  it("keeps raw color literals in tokens.css only", () => {
    const rawColor = /#[\da-f]{3,8}\b|\b(?:rgb|hsl|hwb|oklch|oklab|lab|lch)\s*\(/i;
    const files = filesUnder(designSystemDirectory, ".css")
      .filter((path) => path !== join(designSystemDirectory, "tokens.css"));
    const matches = files.filter((path) => rawColor.test(readFileSync(path, "utf8")));
    expect(matches).toEqual([]);
  });

  it("defines every design-system and shell token reference", () => {
    const references = [
      ...filesUnder(designSystemDirectory, ".css"),
      ...filesUnder(join(sourceDirectory, "shell"), ".tsx"),
      ...filesUnder(designSystemDirectory, ".tsx"),
    ].flatMap((path) =>
      [...readFileSync(path, "utf8").matchAll(/var\(\s*(--ob-[\w-]+)/g)].map((match) => match[1]),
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
});

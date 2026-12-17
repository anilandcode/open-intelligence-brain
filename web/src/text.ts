export function plainText(value: string): string {
  return value
    .replace(/\s*\(?\s*\[[^\]]*\]\([^)]*$/, "")
    .replace(/\[([^\]]+)\]\([^)]*\)/g, "$1")
    .replace(/(^|\n)\s*(?:[-*+]\s+|>\s+|#{1,6}\s+)/g, "$1")
    .replace(/(\*\*|__)(.*?)\1/g, "$2")
    .replace(/`+/g, "")
    .replace(/\s+/g, " ")
    .trim();
}

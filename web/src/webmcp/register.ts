import type { PageTool } from "./tools";

type Options = { signal: AbortSignal };
type Registry = { registerTool: (tool: object, options: Options) => unknown };

/**
 * WebMCP is still moving. The specification registers tools on
 * `window.toolManager` (since 14 December 2026) with the descriptions nested;
 * Chrome's origin trial still ships `document.modelContext` with a flat tool.
 * Prefer the new one, fall back to the shipped one, and do nothing elsewhere.
 */
export function registerPageTools(tools: PageTool[]): () => void {
  const manager = (window as unknown as { toolManager?: Registry }).toolManager;
  const context = (document as unknown as { modelContext?: Registry }).modelContext;
  const modern = typeof manager?.registerTool === "function";
  const registry = modern ? manager : context;
  if (typeof registry?.registerTool !== "function") return () => undefined;

  const controller = new AbortController();
  for (const { name, execute, ...language } of tools) {
    const tool = modern ? { name, naturalLanguageProperties: language, execute } : { name, ...language, execute };
    // A browser that refuses one tool must not break the console.
    try {
      Promise.resolve(registry.registerTool(tool, { signal: controller.signal })).catch((error: unknown) => report(name, error));
    } catch (error) {
      report(name, error);
    }
  }
  return () => controller.abort();
}

function report(name: string, error: unknown) {
  if (error instanceof DOMException && error.name === "AbortError") return;
  console.warn(`WebMCP tool "${name}" was not registered.`, error);
}

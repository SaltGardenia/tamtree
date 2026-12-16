/**
 * Pure helpers over a tool's MCP `annotations` (`lib/api/tools.ts`'s `Tool.annotations`) —
 * a server's own, unverified hints about itself. Per the MCP spec these are
 * hints from a possibly-untrusted server and must never be relied on for a
 * security decision — everything here only *orders* a human's review and
 * *pre-selects* a set for a bulk action (`McpServerToolsSection`'s "Says it
 * only reads data" sub-group). A human always confirms; nothing here writes
 * `side_effecting` or otherwise changes a tool's governed risk.
 *
 * React-free and unit-tested in `tool-annotations.test.ts`.
 */

export interface AnnotatedTool {
  annotations: Record<string, boolean>;
}

/**
 * True only when the tool claims to read data and does not also claim to be
 * destructive. A tool declaring both hints is contradicting itself — that's
 * treated as not-read-only, the safe reading, rather than trusting either
 * claim. Missing keys read as false (the server sends a key only when it
 * reported an actual boolean — `{}` is the common "told us nothing" case).
 */
export function declaresReadOnly(tool: AnnotatedTool): boolean {
  return tool.annotations.readOnlyHint === true && tool.annotations.destructiveHint !== true;
}

/** Sub-group header copy for the tools that declare read-only, count-suffixed. */
export function readOnlySubgroupLabel(count: number): string {
  return `Says it only reads data · ${count}`;
}

/** Sub-group header copy for everything else in "Asks a person" — silence
 *  and an explicit destructive claim read the same way here: neither one
 *  earns pre-selection. */
export function otherSubgroupLabel(count: number): string {
  return `Doesn’t say, or says it makes changes · ${count}`;
}

/** The bulk-action button's label, over the read-only sub-group's own
 *  (already filtered) count — never the server's full tool count. */
export function markReadOnlyLabel(count: number): string {
  return count === 1 ? 'Mark this tool read-only' : `Mark these ${count} read-only`;
}

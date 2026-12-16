/**
 * subflow-expansion — which steps are expanded, remembered per flow.
 *
 * Expansion is a *view* preference, not a property of the workflow: it never
 * enters the history reducer, never dirties the draft, and survives undo. It
 * outlives a reload because re-expanding the same frames on every visit is the
 * kind of small tax that makes a feature feel like work — n8n remembers its
 * canvas groups' expand state per user for the same reason.
 *
 * `localStorage` *throws* rather than returning in a locked-down browser, so
 * every access is guarded, exactly as `lib/ui/list-view.ts` guards its own.
 */

const KEY_PREFIX = 'tamtree.flow.';

function keyFor(flowId: string): string {
  return `${KEY_PREFIX}${flowId}.expanded`;
}

export function readExpandedSteps(flowId: string): ReadonlySet<string> {
  if (!flowId) return new Set();
  try {
    const raw = localStorage.getItem(keyFor(flowId));
    if (!raw) return new Set();
    const parsed: unknown = JSON.parse(raw);
    return Array.isArray(parsed)
      ? new Set(parsed.filter((id): id is string => typeof id === 'string'))
      : new Set();
  } catch {
    return new Set();
  }
}

export function writeExpandedSteps(flowId: string, steps: ReadonlySet<string>): void {
  if (!flowId) return;
  try {
    if (steps.size === 0) localStorage.removeItem(keyFor(flowId));
    else localStorage.setItem(keyFor(flowId), JSON.stringify([...steps]));
  } catch {
    /* A browser that refuses storage still gets working expand/collapse; it
       just forgets between visits. Not worth surfacing. */
  }
}

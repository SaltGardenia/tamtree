/**
 * agent-config-drawer — the pure logic behind the canvas agent-config drawer:
 * which section a read-through tile scrolls to, and whether a tile
 * click belongs to the drawer at all. Pure and React-free so the
 * `.tsx` stays a thin renderer.
 *
 * Dirty-state derivation, which the task also lists here, lives instead with the
 * form it inspects (`components/attachments/agent-form.ts::isAgentFormDirty`,
 * surfaced as `useAgentEditor().dirty`) — it needs the form's shape, not the
 * drawer's, and the page can use it too. The close prompt itself reuses the
 * app-wide `lib/ui/guarded-close`, the existing precedent for drawers with unsaved
 * work, rather than a second implementation.
 */

import { AGENT_SECTION_ANCHORS, type AgentFacet } from '../../components/attachments/agent-anchors';

/** The DOM id `AgentConfigSections` renders for a facet, or null for "no
 *  particular section" (open at the top). */
export function facetAnchorId(facet: AgentFacet | null | undefined): string | null {
  return facet ? AGENT_SECTION_ANCHORS[facet] : null;
}

/** The modifier/button state of a click, as much of it as the decision needs. */
export interface TileClickIntent {
  /** 0 = primary, 1 = middle. */
  button?: number;
  metaKey?: boolean;
  ctrlKey?: boolean;
  shiftKey?: boolean;
  altKey?: boolean;
}

/**
 * Should this tile click open the in-canvas drawer (true), or be left to the
 * browser to navigate the tile's `href` (false)?
 *
 * The default click stays in the canvas — that is the whole point of DoD-3. But
 * the tiles remain real links, so ⌘/Ctrl-click, middle-click, shift-click and
 * "open in new tab" keep working as they do everywhere else in the app; taking
 * those over would be a worse regression than the redirect this replaces.
 */
export function opensInCanvas(event: TileClickIntent): boolean {
  if (event.button != null && event.button !== 0) return false;
  return !(event.metaKey || event.ctrlKey || event.shiftKey || event.altKey);
}

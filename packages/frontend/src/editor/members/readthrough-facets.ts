/**
 * readthrough-facets — the primitives both capability strips are built from:
 * the label/glyph/ink table, the count phrasing, and the side-effecting
 * ("needs approval") enrichment. Extracted from `agent-readthrough.ts` at
 *  so the member strip reuses these derivations instead of growing a
 * second copy that could drift on the one thing that matters — the approval
 * count.
 *
 * Pure and React-free. Everything here is phrased for the canvas reader,
 * not the schema: "3 · approval", never `side_effecting`.
 */

import { Brain, Cpu, GraduationCap, ShieldCheck, UserRound, Wrench, BookOpen } from 'lucide-react';
import type { LucideIcon } from 'lucide-react';

import type { AgentFacet } from '../../components/attachments/agent-anchors';
import type { ModelCollection } from '../../lib/api/model-collections';
import type { Tool } from '../../lib/api/tools';

/** The seven read-through facets — the keys of the agent-config anchor table, so
 *  a tile and the section it opens can never disagree. */
export type ReadthroughKind = AgentFacet;

export interface ReadthroughTile {
  kind: ReadthroughKind;
  /** The facet name, e.g. "Tools". */
  label: string;
  /** Plain-language specifics, e.g. "3 · approval". */
  detail: string;
  glyph: LucideIcon;
  /** The icon's colour (`mock/agent-rail-footer` option 1a — `tokens.css`'s
   *  `--facet-*` tokens). Model/Tools/Memory each carry the mock's own hue;
   *  the four facets it never shows configured (Skills/Knowledge/Persona/
   *  Guardrails) share `--facet-accent`, its own empty-chip hover colour. */
  ink: string;
  /** Deep link into the agent-detail section that edits this facet, or `null`
   *  when there is no agent page behind the facet — a crew member's own inline
   *  tools live in the inspector, not on any agent. */
  href: string | null;
  /** Nothing attached (an unset persona, zero tools…) — render muted. */
  empty: boolean;
  /** A short qualifier rendered as a pill on the tile and appended to its
   *  accessible name, e.g. a member facet that overrides the agent it is based
   *  on. Absent on the lead's tiles — they have nothing to qualify. */
  badge?: string;
}

/** Catalogs that enrich bare id lists into plain-language detail. Optional: when
 *  a catalog is absent the affected tile falls back to a plain count. Pass the
 *  same react-query results the agent detail page already loads (key `['tools']`)
 *  so editing the agent invalidates and refreshes the canvas for free. */
export interface ReadthroughCatalogs {
  /** Tool risk lookup — lets the tools tile surface the side-effecting (approval)
   *  count, the one enrichment the demo calls out (`refunds✋`). */
  tools?: readonly Pick<Tool, 'id' | 'side_effecting'>[];
  /** Model collections, so the model tile can name the one an agent routes
   *  through. Stored data holds a **slug**, and the collection behind it may
   *  have been renamed or deleted — absent (still loading, or gone) degrades to
   *  the slug itself rather than to a wrong name. */
  collections?: readonly Pick<ModelCollection, 'slug' | 'name'>[];
}

/** What one facet says, before it becomes a tile. */
export interface FacetDetail {
  detail: string;
  empty: boolean;
}

export const FACET_META: Record<ReadthroughKind, { label: string; glyph: LucideIcon; ink: string }> = {
  model: { label: 'Model', glyph: Cpu, ink: 'var(--facet-model)' },
  tools: { label: 'Tools', glyph: Wrench, ink: 'var(--facet-tools)' },
  skills: { label: 'Skills', glyph: GraduationCap, ink: 'var(--facet-accent)' },
  knowledge: { label: 'Knowledge', glyph: BookOpen, ink: 'var(--facet-accent)' },
  persona: { label: 'Persona', glyph: UserRound, ink: 'var(--facet-accent)' },
  memory: { label: 'Memory', glyph: Brain, ink: 'var(--facet-memory)' },
  guardrails: { label: 'Guardrails', glyph: ShieldCheck, ink: 'var(--facet-accent)' },
};

export function plural(count: number, noun: string, plate = `${noun}s`): string {
  return `${count} ${count === 1 ? noun : plate}`;
}

/** `"3 · approval"` when any attached tool is side-effecting, else `"3 tools"`
 *  — the approval count is the whole reason the tools tile takes a catalog,
 *  but the strip only needs to flag *that* something needs approval (the
 *  icon's warn dot is the same signal); the specific how-many lives on the
 *  agent page this tile links to. Ids the catalog does not know are counted
 *  as tools (they still bind if the catalog is merely still loading) but
 *  never as risky: claiming approval from missing data would be the wrong
 *  lie. */
export function toolsDetail(
  toolIds: readonly string[],
  catalogs: ReadthroughCatalogs = {},
): FacetDetail {
  const count = toolIds.length;
  if (count === 0) return { detail: 'No tools yet', empty: true };
  const risk = catalogs.tools;
  const risky = risk
    ? toolIds.filter((id) => risk.find((tool) => tool.id === id)?.side_effecting).length
    : 0;
  return {
    detail: risky > 0 ? `${count} · approval` : plural(count, 'tool'),
    empty: false,
  };
}

/** A plain "n things" facet with its own zero-copy. */
export function countDetail(
  count: number,
  noun: string,
  emptyCopy: string,
  plate?: string,
): FacetDetail {
  return count === 0
    ? { detail: emptyCopy, empty: true }
    : { detail: plural(count, noun, plate), empty: false };
}

/** The agent-page section that edits a facet — where an inherited member tile
 *  and every lead tile point. */
export function agentFacetHref(agentId: string, anchor: string): string {
  return `/agents/${agentId}#${anchor}`;
}

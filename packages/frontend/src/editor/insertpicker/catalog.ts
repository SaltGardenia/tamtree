/**
 * The reusable insert picker's data model (design spec).
 *
 * Deliberately **not** a tree of `ContractField`. The picker has to serve a
 * Code step (whose groups are upstream *steps*), an expression field (whose
 * groups are also steps, spelled `{{ }}` instead), and — later — a mapping
 * table. One flat-per-step shape covers all three; a contract-shaped model
 * would leak `items[0]["json"]` into a picker that writes `{{ }}`.
 *
 * Every adopter writes its own small adapter (`code-adapter.ts` is Code's)
 * that turns its own data into this shape. Nothing in here, or in
 * `insert-strategy.ts`, knows Code exists.
 */

import type { RefSource } from '../params/pill-types';
import type { NodeManifest } from '../types';

export interface CatalogField {
  /** Stable within its step. Used for favourites, recents and keyboard focus. */
  id: string;
  /** What the row prints — `body.email`, `metadata.last_login`. */
  label: string;
  /** Machine path, for the strategy to spell. Never rendered. */
  path: string;
  type: 'string' | 'integer' | 'number' | 'boolean' | 'array' | 'object' | 'unknown';
  /** From a real run or pinned data. Absent = declared, not observed. */
  sample?: string | null;
  /** Nesting depth, for the 16px-per-level indent. */
  depth: number;
  description?: string | null;
}

export interface CatalogStep {
  id: string;
  name: string;
  /** The manifest's own words — "Webhook", "HTTP", "Edit Fields". */
  kindLabel: string;
  // `tileFor` only reads `category` and `kind` (see `editor/canvas/tiles.ts`) — the
  // spec's `NodeManifest` pick also names `type`, but no such field exists on
  // `NodeManifest`; this is the field `tileFor` actually consumes.
  manifest: Pick<NodeManifest, 'category' | 'kind'>;
  /** True for the step whose items arrive at `items` — the only directly
   *  readable one. Drives the "direct" vs "needs a row" split.
   *
   *  An expression catalogue sets this on *every* group: `{{ $node("id") }}`
   *  reaches any upstream step, so the split — which exists because a
   *  **sandbox** can only bind one step's items — has no meaning there. */
  direct: boolean;
  /** Where this group's fields come from, when that is not "the step with this
   *  id". Only the expression adapter sets it, for the two sources that are
   *  not steps at all — the flow's variables and a trigger's own payload — and
   *  `pill-types.ts`'s `RefSource` is already the type that answers exactly
   *  this question, so the picker borrows it rather than growing a second
   *  vocabulary for the same three cases. Absent means `stepSource(step.id)`,
   *  which is what Code's catalogue has always meant. */
  source?: RefSource;
  /** True when the fields came off real data rather than a declaration. */
  live: boolean;
  fields: CatalogField[];
  /** What an *empty* group says, when the default ("nothing is known about
   *  this step's output yet — run the flow, pin some data") would be a lie.
   *  A group that is not a step at all has a different reason for being empty
   *  and a different way out of it: a flow that declares no variables needs
   *  Flow settings, not a run. Warn-don't-hide is the rule either way — the
   *  group still renders, it just says the true thing. */
  emptyState?: {
    text: string;
    /** One way out, never two. Selecting it closes the picker first — the
     *  action always leads somewhere else. */
    action?: { label: string; onSelect: () => void };
    /** Workbench redesign: draw it as one dashed card with the action as a
     *  button inside, for an empty group whose way out *is* the next step
     *  (a flow with no variables yet: add one). */
    card?: boolean;
  };
}

export interface Catalog {
  steps: CatalogStep[];
  /** Rendered as the picker's footer CTA when present. Code's loop snippet
   *  inserts `text`; an empty Variables group's "Declare one in Flow
   *  settings" is the same chrome with `onSelect` instead — close, then go. */
  snippets?: {
    id: string;
    label: string;
    text?: string;
    onSelect?: () => void;
  }[];
}

/** Design spec: what a dragged field's `dataTransfer` carries, alongside a
 *  `text/plain` fallback of the already-spelled accessor — a drag into a
 *  non-editor target (another app, a plain textarea) still yields correct
 *  text, because that fallback is all a target outside Tamtree ever reads. */
export const FIELD_DRAG_MIME = 'application/x-tamtree-field';

/** `stepId::fieldId` — the one encoding both `FieldRow`'s drag source and a
 *  drop target's resolver agree on, so the two cannot drift into two
 *  different ideas of what the payload means. */
export function fieldDragKey(stepId: string, fieldId: string): string {
  return `${stepId}::${fieldId}`;
}

/** The inverse: a dropped key, resolved back against the same `Catalog` the
 *  picker rendered from. `null` for a key from a stale catalogue (the step or
 *  field it named is no longer there) — a drop target treats that as a no-op,
 *  the same way a click on a row that has since vanished would be. */
export function resolveFieldDragKey(
  catalog: Catalog,
  key: string,
): { step: CatalogStep; field: CatalogField } | null {
  const sep = key.indexOf('::');
  if (sep < 0) return null;
  const stepId = key.slice(0, sep);
  const fieldId = key.slice(sep + 2);
  const step = catalog.steps.find((s) => s.id === stepId);
  const field = step?.fields.find((f) => f.id === fieldId);
  return step && field ? { step, field } : null;
}

/** `["company"]["name"]` / `["items"][0]["sku"]` → `company.name` /
 *  `items[0].sku`: an expression subscript path as the dotted path Code's
 *  catalogue keys its fields by. `null` when it is not a subscript path. */
export function dottedPath(expression: string): string | null {
  const parts: string[] = [];
  const pattern = /\["((?:[^"\\]|\\.)*)"\]|\[(\d+)\]/gy;
  let match: RegExpExecArray | null;
  let consumed = 0;
  while ((match = pattern.exec(expression)) !== null) {
    consumed = pattern.lastIndex;
    if (match[2] !== undefined) parts.push(`[${match[2]}]`);
    else parts.push(`${parts.length ? '.' : ''}${JSON.parse(`"${match[1]}"`)}`);
  }
  return parts.length && consumed === expression.length ? parts.join('') : null;
}

/** `resolveFieldDragKey`, also accepting a key from another adopter's
 *  catalogue: the workbench's Input pane keys fields by their expression path,
 *  Code's catalogue by the dotted one. The field then spells itself the way
 *  *this* catalogue's strategy does, so Code gets code and never `{{ }}`. */
export function resolveFieldDragKeyLoose(
  catalog: Catalog,
  key: string,
): { step: CatalogStep; field: CatalogField } | null {
  const exact = resolveFieldDragKey(catalog, key);
  if (exact) return exact;
  const sep = key.indexOf('::');
  if (sep < 0) return null;
  const dotted = dottedPath(key.slice(sep + 2));
  return dotted ? resolveFieldDragKey(catalog, `${key.slice(0, sep)}::${dotted}`) : null;
}

/**
 * (plan3.4) — the Schema Builder's type vocabulary: a human label
 * for each `RowType`, and the glyph that stands in for it on a field card.
 *
 * Glyphs carry the type; colour does not. `IconChip`'s own rule is that tone
 * has to derive from something true about the item, and its tone vocabulary
 * is *status* (brand / warn / danger / …). A field's type is not a status —
 * colouring `string` blue and `object` amber would spend the one channel this
 * design system reserves for state on taxonomy instead, and then the drift
 * badge and a "field missing" warning — the two things on this panel that are
 * genuinely urgent — would have to shout over a rainbow. So every glyph here
 * renders in the same neutral tone; only the character (or icon) changes.
 *
 * The picker built on this map shows the human label first and the stored
 * JSON Schema name second (`schemaLabel`) — an author who has to paste this
 * schema elsewhere still needs to read `integer`, not just "Whole number".
 */

import { ToggleLeft } from 'lucide-react';

import type { RowType } from './schema-rows';
import { cn } from '../../lib/ui/utils';

export interface TypeMeta {
  /** What a two-character glyph can't say, e.g. "Whole number" for `integer`. */
  label: string;
  /** The literal JSON Schema `type` this row serializes to, shown as the
   *  picker's secondary text. `any` has no JSON Schema `type` at all. */
  schemaName: string;
  /** A one-or-two-character stand-in for the type. `null` for the one type
   *  (`boolean`) better carried by an icon than by text. */
  glyph: string | null;
}

export const TYPE_META: Record<RowType, TypeMeta> = {
  string: { label: 'Text', schemaName: 'string', glyph: 'Aa' },
  integer: { label: 'Whole number', schemaName: 'integer', glyph: '12' },
  number: { label: 'Number', schemaName: 'number', glyph: '#' },
  boolean: { label: 'True / false', schemaName: 'boolean', glyph: null },
  object: { label: 'Group', schemaName: 'object', glyph: '{}' },
  array: { label: 'List', schemaName: 'array', glyph: '[]' },
  any: { label: 'Anything', schemaName: '(any)', glyph: '?' },
};

/**
 * A field card's name/example `Input`s: borderless at rest so the card reads
 * as data rather than as a form, gaining the ordinary field border and
 * surface on hover or focus — except on `pointer: coarse`, where there is no
 * hover to reveal it (`ghost-input-floor` in `index.css`, the same touch
 * split the utilities use). Layered as an override *onto* `Input`'s own
 * field recipe via `cn`/`tailwind-merge`, not a replacement of it — the
 * border/background/focus-ring styling stays exactly Input's; only the
 * resting border and background are swapped for transparent.
 */
export const GHOST_INPUT_CLASS = cn(
  'touch-target ghost-input-floor font-mono text-sm',
  'border-transparent bg-transparent',
  'hover:border-line-2 hover:bg-surface',
  'focus:bg-surface',
);

/** Schema field rows are a dense list — shorter than a full param control. */
export const SCHEMA_GHOST_INPUT_CLASS = cn(GHOST_INPUT_CLASS, 'py-1 text-sm');

/** The leading badge on a field card. Resting rows use neutral; the picker
 *  trigger uses brand tone so it reads as the one control that opens the type
 *  menu — still one colour for every type, not a per-type rainbow. */
export function TypeGlyph({
  type,
  className,
  compact = false,
  picker = false,
  accent = false,
}: {
  type: RowType;
  className?: string;
  /** Slightly smaller glyph for the tight field list. */
  compact?: boolean;
  /** Prominent, clickable trigger that opens the type menu. */
  picker?: boolean;
  /** Same look as `picker`, for read-only rows (e.g. test output). */
  accent?: boolean;
}) {
  const meta = TYPE_META[type];
  return (
    <span
      aria-hidden
      className={cn(
        'grid shrink-0 place-items-center rounded-md font-mono font-semibold',
        compact ? 'size-6 text-xs' : 'size-7 text-xs',
        picker || accent
          ? 'border border-brand-soft-2 bg-brand-soft text-brand-ink'
          : 'bg-neutral-soft text-ink-2',
        className,
      )}
    >
      {meta.glyph ?? <ToggleLeft size={16} strokeWidth={2} />}
    </span>
  );
}

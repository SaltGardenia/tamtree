/**
 * Text that may be long — a model's reasoning, what a tool returned — shown
 * clamped with **Show more** rather than cut. Clamping is a view choice, so the
 * whole text is always in the page (find-in-page reaches it) and one click
 * away; a short text gets no button at all.
 *
 * The rule the knowledge playground's chunks already used, lifted here so the
 * run trace can share it.
 */

import { useState, type ReactNode } from 'react';

import { cn } from '../../lib/ui/utils';

/** Past either of these the text is clamped. A character count stands in for
 *  measuring layout, which jsdom cannot and which would reflow on resize. */
const LONG_CHARS = 280;
const LONG_LINES = 4;

/** `maxLines` is the clamp's own line count: a text that fits in what the
 *  clamp would show is not long, so it gets no clamp and no button. */
export function isLongText(text: string, maxLines: number = LONG_LINES): boolean {
  return text.length > LONG_CHARS || text.split('\n').length > maxLines;
}

export function ExpandableText({
  text,
  lines = 4,
  prefix,
  className,
  note,
}: {
  text: string;
  /** Lines shown while clamped: 2, 4 or 6. */
  lines?: 2 | 4 | 6;
  /** Inline before the text (a member's chip), kept outside the clamp's count. */
  prefix?: ReactNode;
  className?: string;
  /** Shown under the text once it is open: why it ends where it does. */
  note?: ReactNode;
}) {
  const [open, setOpen] = useState(false);
  const long = isLongText(text, lines);
  const clamp = { 2: 'line-clamp-2', 4: 'line-clamp-4', 6: 'line-clamp-6' }[lines];
  return (
    <div className={className}>
      <p className={cn('break-words whitespace-pre-wrap', long && !open && clamp)}>
        {prefix}
        {text}
      </p>
      {long && (
        <button
          type="button"
          className="mt-1 text-xs text-brand-ink hover:underline"
          aria-expanded={open}
          onClick={() => setOpen((was) => !was)}
        >
          {open ? 'Show less' : 'Show more'}
        </button>
      )}
      {(open || !long) && note}
    </div>
  );
}

/**
 * A 16px soft disc carrying a one-letter or one-glyph state mark, in the
 * state's tone. Born as the /flows publish-state icon and reused on
 * /runs, so it lives with the primitives.
 *
 * The letter is 9px, below the type scale's smallest step: like
 * `ModelChip`'s provider abbreviation, it is a badge glyph sized to its disc,
 * not running text. That is why it sits in `components/ui/`, which the page
 * conformance scan leaves alone, rather than in a feature folder.
 *
 * Accessibility: `role="img"` with the label as `aria-label` and a native
 * `title`, not a `Tooltip` — that needs a focusable trigger, which would add a
 * tab stop to every table row. Callers give each state its own mark as well
 * as its tone, so colour is never the only cue.
 */

import type { ReactNode } from 'react';

import { cn } from '../../lib/ui/utils';

export type StatusDiscTone = 'neutral' | 'good' | 'warn' | 'danger';

const TONE: Record<StatusDiscTone, string> = {
  neutral: 'bg-neutral-soft text-neutral-ink',
  good: 'bg-good-soft text-good-ink',
  warn: 'bg-warn-soft text-warn-ink',
  danger: 'bg-danger-soft text-danger-ink',
};

export interface StatusDiscProps {
  tone: StatusDiscTone;
  /** A single letter, or an 8px lucide glyph (`h-2 w-2`, `strokeWidth={3}`). */
  mark: ReactNode;
  /** The state as words: the accessible name and the hover title. */
  label: string;
  className?: string;
}

export function StatusDisc({ tone, mark, label, className }: StatusDiscProps) {
  return (
    <span
      role="img"
      aria-label={label}
      title={label}
      className={cn(
        'inline-grid h-4 w-4 shrink-0 place-items-center rounded-full',
        'text-[9px] leading-none font-bold',
        // The wash's own edge, as RunStatusMark: a pale disc on a pale row needs one.
        '[box-shadow:inset_0_0_0_1px_color-mix(in_srgb,currentColor_32%,transparent)]',
        TONE[tone],
        className,
      )}
    >
      <span aria-hidden>{mark}</span>
    </span>
  );
}

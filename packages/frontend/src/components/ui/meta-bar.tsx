/**
 * The dot-separated fact row that sits above a page title — "v3 · Used by 2
 * workflows · 1,247 runs" — and the haloed status dot that can lead it.
 *
 * Extracted from the agent-page mock. Kept generic because the
 * same row belongs on flows, runs and the agents list: a handful of short,
 * equally-weighted facts, none of which earns a badge.
 */

import { useLayoutEffect, useRef, type ReactNode } from 'react';

import { cn } from '../../lib/ui/utils';

export type StatusTone = 'good' | 'warn' | 'danger' | 'neutral' | 'running';

/* The halo is `0 0 0 3px <tone>-soft`, so the dot reads at a glance without
   growing. Tone never travels alone — `label` is the load-bearing
   signal and is always rendered. */
const DOT_TONE: Record<StatusTone, string> = {
  good: 'bg-good shadow-[0_0_0_3px_var(--good-soft)]',
  warn: 'bg-warn shadow-[0_0_0_3px_var(--warn-soft)]',
  danger: 'bg-danger shadow-[0_0_0_3px_var(--danger-soft)]',
  neutral: 'bg-ink-3 shadow-[0_0_0_3px_var(--neutral-soft)]',
  running: 'bg-running shadow-[0_0_0_3px_var(--running-soft)]',
};

const LABEL_TONE: Record<StatusTone, string> = {
  good: 'text-good-ink',
  warn: 'text-warn-ink',
  danger: 'text-danger-ink',
  neutral: 'text-ink-3',
  running: 'text-running-ink',
};

export function StatusDot({
  tone = 'neutral',
  label,
  className,
}: {
  tone?: StatusTone;
  label: string;
  className?: string;
}) {
  return (
    <span className={cn('inline-flex items-center gap-2 font-medium', LABEL_TONE[tone], className)}>
      <span aria-hidden className={cn('size-[7px] shrink-0 rounded-full', DOT_TONE[tone])} />
      {label}
    </span>
  );
}

export interface MetaBarProps {
  /** Short facts, rendered in order and separated by `·`. Falsy entries are
   *  dropped, so a caller can inline a condition without building an array. */
  items: ReactNode[];
  /**
   * `md` is the page measure this was extracted at — 13px facts above a title,
   * with room to breathe.
   *
   * `sm` is the same row inside a strip of chrome: the run drawer's header is a
   * 38px bar carrying a summary, a version chip and three controls, and 13px
   * facts at `gap-2` wrap it onto a second line. `RunHeadline` had forked the
   * whole component over exactly this — its own `<Dot/>`, its own flex row — so
   * one dotted fact row was two components that disagreed about the separator's
   * colour. A size is the honest difference; a second component was not.
   */
  size?: 'sm' | 'md';
  /** Keep the row on one line, clipping rather than wrapping. For a fact row in
   *  a fixed-height bar, where a wrap would push the bar's controls out of it. */
  nowrap?: boolean;
  className?: string;
}

/** A `·`-separated row of small facts. The separators are decorative — screen
 *  readers get the items, not the punctuation.
 *
 *  Each separator **trails** the fact before it rather than leading the one
 *  after, and a separator whose next fact has wrapped onto a new line is
 *  hidden. A leading separator put a stray `·` at the start of every wrapped
 *  line (the run hero's eyebrow, beside a four-button cluster, wraps at most
 *  widths). The CSS-only cure — a clipped negative gutter that swallows the
 *  first `·` on each line — also clips the status dot's halo and any focus
 *  ring on the first fact, so the wrap is measured instead.
 *
 *  Trailing is what makes measuring safe: the hidden separator sits at the
 *  *end* of its line and keeps its width (`visibility`, not `display`), so
 *  hiding it can never pull the next fact back up and flip the wrap — no
 *  measure → hide → re-wrap loop. Nothing measures in `nowrap` mode, where
 *  there is no second line. */
export function MetaBar({ items, size = 'md', nowrap, className }: MetaBarProps) {
  const shown = items.filter(Boolean);
  const ref = useRef<HTMLDivElement>(null);

  useLayoutEffect(() => {
    const row = ref.current;
    if (!row || nowrap) return;
    const mark = () => {
      const facts = Array.from(row.children) as HTMLElement[];
      facts.forEach((fact, i) => {
        const sep = fact.querySelector<HTMLElement>(':scope > [data-sep]');
        const next = facts[i + 1];
        if (!sep || !next) return;
        // Same line: the two overlap vertically (`items-center` can offset
        // their tops by a pixel or two). A new line starts below this one's
        // bottom, past the row gap.
        const wrapped = next.offsetTop >= fact.offsetTop + fact.offsetHeight;
        sep.toggleAttribute('data-wrapped', wrapped);
      });
    };
    mark();
    // Width changes re-wrap the row; a fact changing size (a copied tick, a
    // status flip) can too, so each fact is watched as well as the row.
    const observer = new ResizeObserver(mark);
    observer.observe(row);
    Array.from(row.children).forEach((fact) => observer.observe(fact));
    return () => observer.disconnect();
  });

  if (shown.length === 0) return null;
  const gap = size === 'sm' ? 'gap-1.5' : 'gap-2';
  return (
    <div
      ref={ref}
      className={cn(
        'flex items-center text-ink-3',
        gap,
        size === 'sm' ? 'text-xs' : 'text-sm',
        nowrap ? 'min-w-0 flex-nowrap' : 'flex-wrap',
        className,
      )}
    >
      {shown.map((item, i) => (
        // Index keys are correct here: these are positional facts with no
        // identity of their own, and the list is never reordered in place.
        <span key={i} className={cn('inline-flex min-w-0 items-center', gap)}>
          {item}
          {i < shown.length - 1 && (
            <span aria-hidden data-sep className="text-ink-3/60 data-[wrapped]:invisible">
              ·
            </span>
          )}
        </span>
      ))}
    </div>
  );
}

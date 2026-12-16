/**
 * A titled section of a page or a drawer, in two densities.
 *
 * Replaces `components/attachments/Section.tsx`, which put a
 * 14px title *inside* a card with a four-word hint — so every section carried
 * the same visual weight and none of them explained itself.
 *
 * - `density="page"` — the mock's shape: a 22px heading **outside** the
 *   container, an optional count beside it, a teaching sentence under it, and
 *   the children in an unadorned bordered box. This is what gives a page real
 *   hierarchy and lets the copy do the teaching.
 * - `density="compact"` — the previous in-card look, kept for the canvas config
 *   drawer's narrow column, where a 22px heading per section would be absurd.
 *
 * `anchorId` must keep resolving in **both** densities: the crew canvas drawer
 * scrolls to these ids (`AGENT_SECTION_ANCHORS`), and `scroll-mt` clears the
 * sticky page header.
 */

import { useId, type ReactNode } from 'react';
import type { LucideIcon } from 'lucide-react';

import { cn } from '../../lib/ui/utils';

export interface SectionProps {
  title: ReactNode;
  /** Rendered before the title at the same optical size as the
   *  heading, in both densities — decoration only, `aria-hidden`; the title
   *  text alone stays the accessible name. A prop rather than callers passing
   *  a `<span>` into `title`, so every section's icon sits the same way. */
  icon?: LucideIcon;
  /** A plain-language sentence under the title. Page density only — the
   *  drawer has no room for it. */
  description?: ReactNode;
  /** Rendered after the title in muted weight, e.g. "· 8 selected". */
  count?: ReactNode;
  /** Right-aligned controls beside the heading, e.g. "Browse all 112". */
  actions?: ReactNode;
  /** Scroll target for the read-through tiles and the config drawer. */
  anchorId?: string;
  density?: 'page' | 'compact';
  /** Small print under the container. */
  footnote?: ReactNode;
  /**
   * Draws the bordered container around `children`. Page density only.
   *
   * `false` is for a section whose content is *already* framed — a `StatStrip`
   * of individually-bordered tiles, a grid of cards — where the container would
   * be a second border around a first. Trust's "Recent activity" is the case
   * this exists for: without it that panel kept its own
   * `<h2 className="text-lg font-semibold">`, which is a fourth heading
   * treatment in a product that has one.
   */
  frame?: boolean;
  className?: string;
  children: ReactNode;
}

export function Section({
  title,
  icon: Icon,
  description,
  count,
  actions,
  anchorId,
  density = 'page',
  footnote,
  frame = true,
  className,
  children,
}: SectionProps) {
  // The a11y pass: every section names itself to assistive tech via
  // `aria-labelledby`, not just a visual `<h2>` — `anchorId` doubles as a
  // stable heading id where present (scroll targets are already unique
  // page-wide), `useId()` covers the sections that render without one.
  const fallbackId = useId();
  const headingId = anchorId ? `${anchorId}-heading` : fallbackId;

  if (density === 'compact') {
    return (
      <section
        id={anchorId}
        aria-labelledby={headingId}
        className={cn(
          'scroll-mt-20 rounded border border-line bg-surface p-4',
          className,
        )}
      >
        <div className="mb-3 flex items-baseline justify-between gap-3">
          <h2 id={headingId} className="flex items-center gap-1.5 text-sm font-[580] text-ink">
            {Icon && <Icon size={14} aria-hidden className="shrink-0 text-ink-3" />}
            {title}
            {count && <span className="ml-1 font-medium text-ink-3">{count}</span>}
          </h2>
          {actions ?? (description && <span className="text-xs text-ink-3">{description}</span>)}
        </div>
        {children}
        {footnote && <p className="mt-3 text-xs text-ink-3">{footnote}</p>}
      </section>
    );
  }

  return (
    <section id={anchorId} aria-labelledby={headingId} className={cn('scroll-mt-20', className)}>
      <div className="mb-4 flex flex-wrap items-end justify-between gap-x-4 gap-y-2">
        <div className="min-w-0 flex-1">
          <h2 id={headingId} className="flex items-center gap-2 text-xl font-[620] tracking-[-0.01em] text-ink">
            {Icon && <Icon size={20} aria-hidden className="shrink-0 text-ink-3" />}
            {title}
            {count && <span className="ml-1.5 font-medium text-ink-3">{count}</span>}
          </h2>
          {description && (
            <p className="mt-1.5 max-w-[600px] text-sm text-ink-2">{description}</p>
          )}
        </div>
        {actions && <div className="flex shrink-0 items-center gap-2">{actions}</div>}
      </div>
      {frame ? (
        <div className="rounded border border-line bg-surface">{children}</div>
      ) : (
        children
      )}
      {footnote && <p className="mt-2 text-xs text-ink-3">{footnote}</p>}
    </section>
  );
}

/**
 * A card in a page's right rail: an uppercase micro-label, an optional right
 * slot, and a body..
 *
 * The mock's best structural instinct is that the left column is where you
 * *change* things and the rail is where you *learn* what they cost — so this
 * is read-only context by construction, not more form.
 *
 * `RailStat` is the label/value line the rail repeats. Values are
 * `tabular-nums` so a column of figures aligns and does not jitter as it
 * updates.
 */

import type { LucideIcon } from 'lucide-react';
import type { ReactNode } from 'react';

import { cn } from '../../lib/ui/utils';

export interface RailWidgetProps {
  label: string;
  /** Rendered before the label at the same micro-label size and
   *  ink — decoration only, `aria-hidden`; the heading text alone is still the
   *  accessible name. */
  icon?: LucideIcon;
  /** Small right-aligned text in the head — usually the window, e.g. "7 days". */
  right?: ReactNode;
  className?: string;
  children: ReactNode;
}

export function RailWidget({ label, icon: Icon, right, className, children }: RailWidgetProps) {
  return (
    <section className={cn('rounded border border-line-2 bg-surface p-4', className)}>
      <div className="mb-3 flex items-center gap-2">
        {/* The micro-label's own grey, as every other label in the system.
            It was brand ink, which put orange headings down the whole right
            rail of every detail page; orange is kept for the primary action,
            the active nav item, focus and links. */}
        <h3 className="flex flex-1 items-center gap-1.5 text-xs font-semibold tracking-[0.06em] text-ink-3 uppercase">
          {Icon && <Icon size={13} aria-hidden />}
          {label}
        </h3>
        {right && <span className="text-xs text-ink-3">{right}</span>}
      </div>
      {children}
    </section>
  );
}

export function RailStat({
  label,
  value,
  className,
}: {
  label: ReactNode;
  value: ReactNode;
  className?: string;
}) {
  return (
    <div className={cn('flex items-center justify-between gap-3 py-1 text-sm', className)}>
      <span className="min-w-0 text-ink-2">{label}</span>
      <span className="shrink-0 font-medium text-ink tabular-nums">{value}</span>
    </div>
  );
}

/**
 * The rail's empty state. Exists as its own export because IA10 makes this the
 * *common* case for a new agent, not an edge case: with no runs in the window
 * there is nothing measured, and a zero would read as a measurement.:
 * italic and one step smaller than `RailStat`'s value text, so it reads as
 * *absence*, not as data — this hits every rail empty state, which is the
 * point.
 */
export function RailEmpty({ children }: { children: ReactNode }) {
  return <p className="text-xs text-ink-3 italic">{children}</p>;
}

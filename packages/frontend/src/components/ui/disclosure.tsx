/**
 * A collapsible block with an icon, a title and an honest subtitle —
 * "Advanced settings · You usually don't need to touch these"..
 *
 * Built on native `<details>`/`<summary>` on purpose: keyboard operation, the
 * expanded/collapsed state for assistive tech, and find-in-page all come free
 * and correct. A `useState` reimplementation would have to re-earn each of
 * those, and would get at least one wrong.
 *
 * This is the delivery mechanism for the overview's progressive-disclosure
 * promise: the plumbing (model, tier, memory, sub-agents) stops competing with
 * the writing for attention, without being hidden on another page.
 */

import { ChevronDown, type LucideIcon } from 'lucide-react';
import type { ReactNode } from 'react';

import { IconChip } from './icon-chip';
import { cn } from '../../lib/ui/utils';

export interface DisclosureProps {
  icon?: LucideIcon;
  title: ReactNode;
  /** Say plainly who this is for and when they'd need it. */
  description?: ReactNode;
  defaultOpen?: boolean;
  /** One line at body-text size, for a list of many (a trace's tool calls):
   *  the full-size row is a section header, and forty of them are a wall. */
  dense?: boolean;
  /** Dense only: what sits at the right of the row, before the chevron. */
  aside?: ReactNode;
  className?: string;
  children: ReactNode;
}

export function Disclosure({
  icon,
  title,
  description,
  defaultOpen = false,
  dense = false,
  aside,
  className,
  children,
}: DisclosureProps) {
  if (dense) {
    return (
      <details
        open={defaultOpen}
        className={cn('group rounded border border-line bg-surface', className)}
      >
        <summary
          className={cn(
            'flex cursor-pointer list-none items-center gap-2 px-2.5 py-1.5 text-sm hover:bg-hover',
            '[&::-webkit-details-marker]:hidden',
          )}
        >
          {icon && <IconChip icon={icon} tone="neutral" size={20} />}
          <span className="flex min-w-0 flex-1 items-center gap-2 text-ink-2">{title}</span>
          {aside}
          <ChevronDown
            aria-hidden
            className="size-3.5 shrink-0 text-ink-3 transition-transform group-open:rotate-180"
          />
        </summary>
        <div className="border-t border-line px-3 py-2.5">{children}</div>
      </details>
    );
  }
  return (
    <details
      open={defaultOpen}
      className={cn('group rounded border border-line-2 bg-surface', className)}
    >
      <summary
        className={cn(
          'flex cursor-pointer list-none items-center gap-3 px-4 py-4 hover:bg-hover',
          // Safari still paints the default triangle without this.
          '[&::-webkit-details-marker]:hidden',
        )}
      >
        {icon && <IconChip icon={icon} tone="neutral" size={32} />}
        <span className="min-w-0 flex-1">
          <span className="block text-base font-semibold text-ink">{title}</span>
          {description && (
            <span className="mt-0.5 block text-xs text-ink-3">{description}</span>
          )}
        </span>
        <ChevronDown
          aria-hidden
          className="size-4 shrink-0 text-ink-3 transition-transform group-open:rotate-180"
        />
      </summary>
      <div className="border-t border-line px-4 py-4">{children}</div>
    </details>
  );
}

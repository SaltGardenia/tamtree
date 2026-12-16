/**
 * A bordered list of rows with hairline dividers and an "add" footer row —
 * the shape the mock uses for tools, knowledge and skills..
 *
 * Generic on purpose: the same list serves the agent page's attachments, the
 * MCP server's tool list, knowledge sources, crew members and credentials. It
 * knows nothing about agents.
 *
 * **Layout note that has bitten this codebase once already**: any grid track
 * holding a `Row` needs `minmax(0, …)`. A bare `fr` takes its minimum from the
 * content's min-content width, and a row's one-line meta is `truncate`
 * (`nowrap`) — so one long description sized a track to ~7700px at a 1440px
 * viewport and pushed the next column off screen. The zero minimum is what
 * lets `truncate` truncate.
 */

import { Plus } from 'lucide-react';
import type { ReactNode } from 'react';

import { cn } from '../../lib/ui/utils';

export function RowList({
  className,
  children,
}: {
  className?: string;
  children: ReactNode;
}) {
  return <div className={cn('flex flex-col', className)}>{children}</div>;
}

export interface RowProps {
  /** Leading glyph — usually an `IconChip`. */
  icon?: ReactNode;
  title: ReactNode;
  /** One truncating line under the title: what it does, where it came from. */
  meta?: ReactNode;
  /** Status pill, right of the meta. */
  badge?: ReactNode;
  /** Trailing controls, e.g. a remove button. */
  actions?: ReactNode;
  className?: string;
}

export function Row({ icon, title, meta, badge, actions, className }: RowProps) {
  return (
    <div
      className={cn(
        'flex items-center gap-3 border-b border-line px-4 py-3 last:border-0',
        className,
      )}
    >
      {icon}
      {/* min-w-0 is what allows the truncation below to actually happen. */}
      <div className="min-w-0 flex-1">
        <div className="truncate text-base font-medium text-ink">{title}</div>
        {meta && <div className="truncate text-xs text-ink-3">{meta}</div>}
      </div>
      {badge}
      {actions}
    </div>
  );
}

export interface RowAddButtonProps {
  label: string;
  onClick: () => void;
  /** How many are available to add. **Omitted when unknown — never guessed**;
   *  the mock's "Add a tool from 112 available" is only honest with a count in
   *  hand. */
  available?: number;
  disabled?: boolean;
}

/** The full-width footer row of a `RowList`. A row, not a floating button —
 *  that is the mock's affordance and it reads as part of the list. */
export function RowAddButton({ label, onClick, available, disabled }: RowAddButtonProps) {
  return (
    <button
      type="button"
      onClick={onClick}
      disabled={disabled}
      className="group flex w-full items-center gap-3 border-t border-line px-4 py-3 text-left text-sm font-medium text-ink-3 transition-colors hover:text-brand-ink disabled:pointer-events-none disabled:opacity-65"
    >
      <span
        aria-hidden
        className="grid size-8 shrink-0 place-items-center rounded-md bg-nested text-ink-3 transition-colors group-hover:bg-brand-soft group-hover:text-brand-ink"
      >
        <Plus className="size-4" />
      </span>
      <span>
        {label}
        {available !== undefined && (
          <span className="text-ink-3"> — {available} available</span>
        )}
      </span>
    </button>
  );
}

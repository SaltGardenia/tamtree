/**
 * The left pane of every run view, in one style (run-view consistency, batch
 * 2): a crew's step list (`CrewTranscript`'s `StepList`) and a workflow's
 * execution tree (`RunTree`) draw their rows and their header strip from here,
 * so the two read as one product.
 *
 * A row is one 13px line, at least 30px tall: what kind of step it is (a crew's
 * kind icon, a workflow's status mark), its name, and its numbers on the right.
 * A workflow row that asks for a second line (`subtitles`) grows to fit it;
 * nothing here fixes a height. The picked row is the product's selection: a
 * brand tint with a 3px bar down its inside edge, an inset shadow so the row
 * does not move when it is picked.
 *
 * What stays each type's own: a workflow's twisty, guide lines and table
 * columns; a crew's turns and indent by delegation.
 */

import type { ReactNode } from 'react';

import { cn } from '../../lib/ui/utils';

export const STEP_ROW =
  'relative flex min-h-[30px] cursor-pointer items-center gap-2 py-1 pr-3 text-sm ' +
  'hover:bg-nested focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-focus';

export const STEP_ROW_SELECTED = 'bg-brand-soft shadow-[inset_3px_0_0_var(--brand)]';

/** A row's name: body ink, semibold only when picked. */
export function stepRowName(selected: boolean): string {
  return cn('min-w-0 truncate text-ink', selected && 'font-semibold');
}

/** A row's numbers, on the right. */
export const STEP_ROW_ASIDE = 'ml-auto shrink-0 text-xs tabular-nums text-ink-3';

/** The kind icon or status mark at a row's start. */
export const STEP_ROW_MARK_PX = 16;

/**
 * The strip over a left pane: a caption on the left, the pane's own controls on
 * the right. A crew's says how many turns and offers Download; a workflow's
 * offers Problems only and Collapse all.
 */
export function PaneStrip({
  caption,
  children,
  className,
}: {
  caption?: ReactNode;
  children?: ReactNode;
  className?: string;
}) {
  return (
    <div
      className={cn(
        'flex min-h-[40px] shrink-0 items-center gap-2 border-b border-line px-3 py-1',
        className,
      )}
    >
      <div className="min-w-0 flex-1 text-xs text-ink-3">{caption}</div>
      {children && <div className="flex shrink-0 items-center gap-0.5">{children}</div>}
    </div>
  );
}

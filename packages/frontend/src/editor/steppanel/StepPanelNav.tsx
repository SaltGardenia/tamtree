/**
 * `◂ parity` · `step 3 of 6` · `combine ▸`.
 *
 * A six-step flow should be reviewable without going back to the canvas between
 * each step. Today the only route from one step's panel to the next is: close,
 * find the tile, click it. That is three actions and a visual search, per step,
 * and it is why nobody reviews a flow step by step.
 *
 * The neighbours are **named**, not just arrowed. `◂ parity` tells you where
 * the press lands; a bare `◂` makes you press it to find out, and pressing it
 * to find out is how you lose your place. `step 3 of 6` is the other half —
 * position is what tells you whether you have seen the whole flow yet.
 */

import { ChevronLeft, ChevronRight } from 'lucide-react';

import { cn } from '../../lib/ui/utils';
import type { StepNeighbours } from './step-order';

export interface StepPanelNavProps {
  neighbours: StepNeighbours;
  onSelectStep: (id: string) => void;
  className?: string;
}

function NavButton({
  id,
  direction,
  onSelect,
}: {
  id: string | null;
  direction: 'previous' | 'next';
  onSelect: (id: string) => void;
}) {
  const Icon = direction === 'previous' ? ChevronLeft : ChevronRight;
  // Disabled rather than absent at the ends: the pair keeps its width, so the
  // step counter between them does not slide sideways as you walk the flow.
  return (
    <button
      type="button"
      disabled={!id}
      onClick={() => id && onSelect(id)}
      aria-label={
        id
          ? `Go to the ${direction} step, ${id}`
          : `No ${direction} step — this is the ${direction === 'previous' ? 'first' : 'last'}`
      }
      className={cn(
        'touch-target flex min-w-0 items-center gap-0.5 rounded-sm px-1 py-0.5 text-xs text-ink-2',
        'hover:bg-surface/80 hover:text-ink disabled:pointer-events-none disabled:opacity-40',
        direction === 'next' && 'flex-row-reverse',
      )}
    >
      <Icon className="size-3.5 shrink-0" aria-hidden />
      <span className="max-w-[90px] truncate">{id ?? ''}</span>
    </button>
  );
}

export function StepPanelNav({ neighbours, onSelectStep, className }: StepPanelNavProps) {
  const { position, total, previous, next } = neighbours;
  // One step is not a sequence, and a step the order does not know (mid-delete)
  // has no position to print.
  if (total < 2 || position === 0) return null;

  return (
    <nav
      aria-label="Step navigation"
      className={cn('flex items-center justify-between gap-2', className)}
    >
      <NavButton id={previous} direction="previous" onSelect={onSelectStep} />
      <span className="shrink-0 text-xs tabular-nums text-ink-3">
        step {position} of {total}
      </span>
      <NavButton id={next} direction="next" onSelect={onSelectStep} />
    </nav>
  );
}

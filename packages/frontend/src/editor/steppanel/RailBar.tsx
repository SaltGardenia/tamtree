/** The collapsed rail a workbench pane folds into. Moved out of `StepWorkbench.tsx`. */

import {
  Check,
  ChevronLeft,
  ChevronRight,
  CircleCheck,
  CircleX,
} from 'lucide-react';
import {
  Menu,
  MenuContent,
  MenuItem,
  MenuTrigger,
} from '../../components/ui';
import { type Rail, type RailStep, carriedInput } from './step-rail';

/** 4.3: ◂ previous · current · next ▸. A branch or join is a choice by port. */
/** One side of the rail as a real 30px chevron button in `ink-2`,
 *  the neighbour named on hover and to a screen reader. A join or a branch has
 *  several neighbours on a side; the chevron then opens a menu of them, so
 *  every one stays a click away. An end of the flow keeps a disabled chevron,
 *  so the pair holds its width and the position chip does not slide. */
function RailChevron({
  flowId,
  direction,
  steps,
  onMove,
}: {
  flowId?: string;
  direction: 'previous' | 'next';
  steps: RailStep[];
  onMove: (target: RailStep, direction: 'previous' | 'next') => void;
}) {
  const Icon = direction === 'previous' ? ChevronLeft : ChevronRight;
  const word = direction === 'previous' ? 'Previous' : 'Next';
  const shortcut = `⌥${direction === 'previous' ? '[' : ']'}`;
  const chevron =
    'touch-target relative flex h-[30px] min-w-[30px] shrink-0 items-center justify-center gap-0.5 rounded-btn border border-line-2 px-1 text-ink-2 hover:border-line-strong hover:text-ink disabled:pointer-events-none disabled:opacity-40';
  const label = (step: RailStep) => (step.port !== 'main' ? `${step.id} · ${step.port}` : step.id);
  const ready = (step: RailStep) => direction === 'next' && carriedInput(flowId, step.id) !== undefined;

  if (steps.length === 0) {
    return (
      <button type="button" disabled aria-label={`No ${direction} step`} className={chevron}>
        <Icon className="size-4" aria-hidden />
      </button>
    );
  }
  if (steps.length === 1) {
    const step = steps[0];
    return (
      <button
        type="button"
        onClick={() => onMove(step, direction)}
        aria-label={`${word} step, ${label(step)}${ready(step) ? ', input ready' : ''}`}
        title={`${word} step: ${label(step)} (${shortcut})`}
        className={chevron}
        data-testid={`rail-${direction}`}
      >
        <Icon className="size-4" aria-hidden />
        {ready(step) && (
          <span className="absolute -right-0.5 -top-0.5 size-2 rounded-full bg-good" aria-hidden />
        )}
      </button>
    );
  }
  return (
    <Menu>
      <MenuTrigger asChild>
        <button
          type="button"
          aria-label={`${word} steps: ${steps.map(label).join(', ')}`}
          title={`${word} steps (${shortcut} goes to ${label(steps[0])})`}
          className={chevron}
          data-testid={`rail-${direction}`}
        >
          {direction === 'previous' && <Icon className="size-4" aria-hidden />}
          <span className="text-xs font-[650] tabular-nums">{steps.length}</span>
          {direction === 'next' && <Icon className="size-4" aria-hidden />}
        </button>
      </MenuTrigger>
      <MenuContent align="start">
        {steps.map((step) => (
          <MenuItem key={`${step.id}:${step.port}`} onSelect={() => onMove(step, direction)}>
            {label(step)}
            {ready(step) && (
              <Check className="ml-auto size-3.5 text-good-ink" aria-label="input ready" />
            )}
          </MenuItem>
        ))}
      </MenuContent>
    </Menu>
  );
}

/** The bar's left side — the rail's chevrons with the step's position
 *  in the flow between them, then where you are: `Workflows / <flow> / <step>`,
 *  with the latest attempt's pass or fail beside the step. Moving forward along
 *  the rail still carries the newest attempt as the next step's input (4.3). */
export function RailBar({
  flowId,
  flowName,
  current,
  rail,
  position,
  latestStatus,
  onMove,
}: {
  flowId?: string;
  flowName?: string;
  current: string;
  rail?: Rail;
  position?: { position: number; total: number };
  latestStatus?: string;
  onMove: (target: RailStep, direction: 'previous' | 'next') => void;
}) {
  const showPosition = position && position.total > 1 && position.position > 0;
  return (
    <nav aria-label="Step rail" className="flex min-w-0 items-center gap-1.5">
      {rail && <RailChevron flowId={flowId} direction="previous" steps={rail.previous} onMove={onMove} />}
      {showPosition && (
        <span
          className="shrink-0 rounded-full bg-surface-2 px-2 py-0.5 text-xs font-[650] tabular-nums text-ink-2"
          title={`Step ${position.position} of ${position.total} in the order the flow runs`}
          data-testid="step-position"
        >
          {position.position} of {position.total}
        </span>
      )}
      {rail && <RailChevron flowId={flowId} direction="next" steps={rail.next} onMove={onMove} />}
      {(rail || showPosition) && <span className="mx-1 h-5 w-px shrink-0 bg-line-2" aria-hidden />}
      <p className="flex min-w-0 items-center gap-1 text-sm" data-testid="step-breadcrumb">
        <span className="hidden shrink-0 text-ink-3 @min-[720px]/bar:inline">Workflows</span>
        <span className="hidden shrink-0 text-ink-3 @min-[720px]/bar:inline" aria-hidden>/</span>
        {flowName && (
          <>
            <span className="min-w-0 max-w-[24ch] truncate text-ink-3" title={flowName}>
              {flowName}
            </span>
            <span className="shrink-0 text-ink-3" aria-hidden>/</span>
          </>
        )}
        <span className="min-w-0 truncate font-[650] text-ink" title={current}>
          {current}
        </span>
        {latestStatus === 'succeeded' && (
          <CircleCheck className="size-4 shrink-0 text-good-ink" aria-label="passed" />
        )}
        {latestStatus === 'failed' && (
          <CircleX className="size-4 shrink-0 text-danger-ink" aria-label="failed" />
        )}
      </p>
    </nav>
  );
}

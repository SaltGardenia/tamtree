/**
 * The run's steps on a shared time axis — one row per step, each bar
 * offset by when the step started and as wide as it ran. It answers the
 * question the step list cannot: *where did the time actually go*, and what
 * overlapped.
 *
 * **Status is the only color**, drawn from the reserved status tokens (never
 * the categorical ramp), and it is never color-alone: every row carries the
 * step's name and its duration in text, and the list below repeats the status
 * as a labelled badge.
 *
 * Laid out in HTML/CSS rather than SVG — the rest of the app's charts are
 * inline SVG, but a Gantt strip is a row of proportional boxes with text in
 * them, which percentage widths express directly. It keeps the labels crisp at
 * any width and makes each row a real `<button>`, so keyboard and screen-reader
 * users get the same affordance as the list. Still no chart dependency.
 *
 * Steps whose duration was never measured have no width to draw; they get a
 * marker at their finish rather than a bar, because a bar would claim a
 * duration nobody recorded.
 */

import type { ReactNode } from 'react';

import type { StepOut } from '../../lib/api/flows';
import { formatDuration } from '../../lib/ui/format';
import { cn } from '../../lib/ui/utils';
import { TIMELINE_MIN_SHARE, type TimelineBar } from './step-tree';

/**
 * Reserved status tokens — the same vocabulary `RunStatusBadge` speaks, at the
 * design's own weights (`tamtreerundetail.html`, `.tl-bar`).
 *
 * **A finished step is `--line-strong`, not green.** That is the design's
 * choice and it is the same argument the corner badge makes: *success is the
 * expected outcome — it is marked, not shouted.* Every bar green is a chart
 * with one colour on it, and the failed step it exists to help you find has to
 * compete with forty of them. Neutral bars leave red, amber and blue meaning
 * something.
 */
const BAR_COLOR: Record<string, string> = {
  succeeded: 'var(--line-strong)',
  failed: 'var(--danger)',
  running: 'var(--running)',
  awaiting_human: 'var(--warn)',
  cancelled: 'var(--ink-3)',
  skipped: 'var(--ink-3)',
  queued: 'var(--ink-3)',
};

/** A step's window in epoch ms, or null when it cannot be placed. */
function windowOf(step: StepOut): { start: number; end: number } | null {
  if (!step.started_at || !step.finished_at) return null;
  const start = new Date(step.started_at).getTime();
  const end = new Date(step.finished_at).getTime();
  if (Number.isNaN(start) || Number.isNaN(end) || end < start) return null;
  return { start, end };
}

export interface TimelineRow {
  step: StepOut;
  label: string;
  /** Left edge as a percentage of the run's span. */
  offsetPct: number;
  /** Width as a percentage of the run's span; 0 for an unplaceable step. */
  widthPct: number;
  placed: boolean;
}

/**
 * Steps → bar geometry. Exported so the arithmetic can be tested without a DOM.
 *
 * The axis spans the earliest start to the latest finish. A zero-length span
 * (every step instant, or a single step) would divide by zero, so it falls back
 * to full-width bars — visually honest for "this took no measurable time".
 */
export function timelineRows(steps: StepOut[], label: (step: StepOut) => string): TimelineRow[] {
  const windows = steps.map(windowOf);
  const placed = windows.filter((w): w is { start: number; end: number } => w !== null);
  const t0 = placed.length ? Math.min(...placed.map((w) => w.start)) : 0;
  const t1 = placed.length ? Math.max(...placed.map((w) => w.end)) : 0;
  const span = t1 - t0;

  return steps.map((step, index) => {
    const w = windows[index];
    if (!w) return { step, label: label(step), offsetPct: 0, widthPct: 0, placed: false };
    if (span <= 0) return { step, label: label(step), offsetPct: 0, widthPct: 100, placed: true };
    return {
      step,
      label: label(step),
      offsetPct: ((w.start - t0) / span) * 100,
      widthPct: Math.max(((w.end - w.start) / span) * 100, 1.5), // keep a fast step visible
      placed: true,
    };
  });
}

interface Props {
  steps: StepOut[];
  /** Display name for a step — the node manifest's, when there is one. */
  label: (step: StepOut) => string;
  selectedNodeId: string | null;
  onSelect: (nodeId: string) => void;
  /**
   * What the axis's right-hand end is worth — the run's own wall clock, already
   * formatted. The bars are drawn as proportions of it, and a proportion with
   * nothing named at either end is a picture of a ratio nobody can convert back
   * into seconds.
   *
   * Optional: a caller with no total to name draws the rows and no axis, which
   * is what an unlabelled axis would have been anyway.
   */
  totalLabel?: string;
  /** The panel around it. Its section draws no frame — the map beside it needs
   *  an interior of its own — so the two views each carry theirs. */
  className?: string;
}

/** The design's `.tl-row` / `.tl-axis`: a fixed name column, the track, and a
 *  fixed number column. One declaration, because the axis under the rows is
 *  only an axis if its ends line up with the track above it — which is what a
 *  second copy of these widths eventually stops doing. */
const ROW_GRID = 'grid grid-cols-[150px_minmax(0,1fr)_76px] items-center gap-2.5';

/** One drawn row, whatever it was read from: a workflow's step row or a crew's
 *  step-tree bar. The two timelines share this so they cannot drift apart. */
interface TimelineViewRow {
  key: string;
  label: string;
  /** A member's own step, under its delegation. */
  indent: boolean;
  offsetPct: number;
  widthPct: number;
  placed: boolean;
  /** CSS colour. */
  color: string;
  /** Nothing answered it. */
  faded: boolean;
  duration: string;
  ariaLabel: string;
  selected: boolean;
  /** Absent: a disabled row, as a step with no node id has always been. */
  onSelect?: () => void;
}

function TimelineList({
  rows,
  totalLabel,
  className,
  children,
}: {
  rows: readonly TimelineViewRow[];
  totalLabel?: string;
  className?: string;
  /** Small print under the rows. */
  children?: ReactNode;
}) {
  return (
    /* `.tl` — 18px/20px of padding and a 7px rhythm between rows, which is
       three of the row's own vertical padding plus the gap. A stack of
       flush-touching tracks reads as one striped block rather than as a row per
       step. */
    <div
      className={cn('flex flex-col gap-px px-5 pt-4.5 pb-3.5', className)}
      data-testid="run-timeline"
    >
      {rows.map((row) => (
        <button
          key={row.key}
          type="button"
          disabled={!row.onSelect}
          onClick={row.onSelect}
          aria-label={row.ariaLabel}
          className={cn(
            /* The design's row: 13px type on a 7px rhythm, the name in a
               column of its own so every track starts on the same pixel. A
               flex row with a `w-28` name sized each track to its own label
               and left the bars stepping in and out down the panel. */
            ROW_GRID,
            'w-full rounded px-1 py-[3px] text-left text-sm hover:bg-surface-2',
            row.selected && 'bg-surface-2',
          )}
        >
          <span className={cn('truncate text-ink-2', row.indent && 'pl-4')}>{row.label}</span>
          {/* `.tl-track` — 14px on the small radius, not a pill. A capsule
              track reads as a progress meter that is partly full; this is an
              axis with a span drawn on it. */}
          <span className="relative h-3.5 rounded-sm bg-surface-2">
            {row.placed ? (
              <span
                className={cn('absolute inset-y-0 rounded-sm', row.faded && 'opacity-40')}
                style={{
                  left: `${row.offsetPct}%`,
                  width: `${row.widthPct}%`,
                  backgroundColor: row.color,
                }}
              />
            ) : (
              <span
                className="absolute inset-y-0 right-0 w-1 rounded-sm opacity-60"
                style={{ backgroundColor: row.color }}
                title="No duration was recorded for this step."
              />
            )}
          </span>
          <span className="text-right tabular-nums text-ink-3">{row.duration}</span>
        </button>
      ))}

      {children}

      {/* `.tl-axis` — the two ends of the span the bars are proportions of,
          under the track column and nowhere else, so `start` sits on the same
          pixel every bar starts from. */}
      {totalLabel && (
        <div className={cn(ROW_GRID, 'px-1 pt-1.5 text-xs text-ink-3')} aria-hidden>
          <span />
          <span className="flex justify-between tabular-nums">
            <span>start</span>
            <span>{totalLabel}</span>
          </span>
          <span />
        </div>
      )}
    </div>
  );
}

export function RunTimeline({
  steps,
  label,
  selectedNodeId,
  onSelect,
  totalLabel,
  className,
}: Props) {
  const rows = timelineRows(steps, label).map((row, index): TimelineViewRow => {
    const { step } = row;
    const nodeId = step.node_id;
    const duration = formatDuration(step.duration_ms);
    return {
      key: `${step.step_index}-${nodeId ?? index}`,
      label: row.label,
      indent: false,
      offsetPct: row.offsetPct,
      widthPct: row.widthPct,
      placed: row.placed,
      color: BAR_COLOR[step.status] ?? 'var(--ink-3)',
      faded: false,
      duration,
      ariaLabel: `${row.label}, ${step.status}, ${duration}`,
      selected: nodeId != null && nodeId === selectedNodeId,
      onSelect: nodeId != null ? () => onSelect(nodeId) : undefined,
    };
  });
  return <TimelineList rows={rows} totalLabel={totalLabel} className={className} />;
}

/** The span a crew's bars are fractions of, in ms: any bar with a width knows
 *  it, as `TimeWent` reads it. 0 when none has one. */
export function crewTimelineSpan(bars: readonly TimelineBar[]): number {
  const sized = bars.find((bar) => bar.width > 0);
  return sized ? sized.ms / sized.width : 0;
}

/**
 * A crew's Timing view.
 *
 * A crew's step rows are bookkeeping (`crew-usage:…`, `delegate:…`) with no
 * windows of their own, so `RunTimeline` drew every one as a full-width stub.
 * What a crew did is in its step tree: the lead's model calls, its tools, the
 * members it asked and each member's own steps. `turnTimeline` already lays
 * those out on the turn's span; this draws them in the same rows the workflow
 * timeline uses.
 */
export function CrewTimeline({
  bars,
  selectedId,
  onSelect,
  className,
}: {
  bars: readonly TimelineBar[];
  selectedId?: string | null;
  onSelect?: (stepId: string) => void;
  className?: string;
}) {
  const drawn = bars.filter((bar) => bar.width >= TIMELINE_MIN_SHARE);
  const left = bars.length - drawn.length;
  const span = crewTimelineSpan(bars);
  const rows = drawn.map((bar): TimelineViewRow => {
    const duration = `${formatDuration(bar.ms)}${bar.open ? '+' : ''}`;
    return {
      key: bar.id,
      label: bar.label,
      indent: bar.depth === 2,
      offsetPct: bar.offset * 100,
      widthPct: Math.max(bar.width * 100, 1.5),
      placed: true,
      color: bar.open ? 'var(--warn)' : 'var(--line-strong)',
      faded: bar.open,
      duration,
      ariaLabel: bar.open ? `${bar.label}, no answer, ${duration}` : `${bar.label}, ${duration}`,
      selected: bar.id === selectedId,
      onSelect: onSelect ? () => onSelect(bar.id) : undefined,
    };
  });
  return (
    <TimelineList
      rows={rows}
      totalLabel={span > 0 ? formatDuration(span) : undefined}
      className={className}
    >
      {bars.length === 0 ? (
        <p className="px-1 text-sm text-ink-3">This turn’s steps recorded no timings.</p>
      ) : (
        left > 0 && (
          <p className="px-1 pt-1 text-xs text-ink-3">
            {drawn.length === 0
              ? `${left} steps, each under 1% of the turn.`
              : `And ${left} shorter ${left === 1 ? 'step' : 'steps'}, each under 1% of the turn.`}
          </p>
        )
      )}
    </TimelineList>
  );
}

/**
 * ModeChip — the toolbar's status chip outside the draft.
 *
 * In the draft the bar's chip is live status; on a run's data, a run as it
 * ran, or a published version, it says which of those the canvas is instead
 * (design rule 1, "Left: where you are"). It wears the mode band's colour, so
 * the chip and the band under the bar read as one statement.
 *
 * Test case mode has its own chip — `TestsMenu`, which switches cases — so it
 * is not one of these.
 *
 * On a run it is the only chip once the run has settled (`showRunChip`), so it
 * takes over what the run chip said: the run's outcome, as its glyph in place
 * of the mode's and its headline ("Run finished", `Failed at "enrich"`) as the
 * status a screen reader hears and the tooltip shows; and the way to the run's
 * own page — given `detailsTo`, the chip is a link there.
 */

import { Eye, History } from 'lucide-react';
import { Link } from 'react-router';

import { RUN_STATUS_ICON } from '../components/runs/run-status';
import { cn } from '../lib/ui/utils';
import type { CanvasMode } from './canvas/CanvasModeStrip';
import { formatDayMonth } from '../lib/ui/format';

export type ModeChipMode = Extract<CanvasMode, { kind: 'run-data' | 'run-view' | 'version-view' }>;

/** "published 12 Oct" — the date only; the band carries who. */
function publishedOn(at: string | null): string | null {
  return at ? `published ${formatDayMonth(at)}` : null;
}

/** The chip's words, exported so the copy is testable without rendering. */
export function modeChipText(mode: ModeChipMode): string {
  switch (mode.kind) {
    case 'run-data':
      return [`${mode.runLabel} data`, mode.version && `ran ${mode.version}`].filter(Boolean).join(' · ');
    case 'run-view':
      return [mode.runLabel, mode.version && `ran ${mode.version}`, 'read-only'].filter(Boolean).join(' · ');
    case 'version-view':
      return [`v${mode.version}`, publishedOn(mode.publishedAt), 'read-only'].filter(Boolean).join(' · ');
  }
}

export interface ModeChipRun {
  /** The run's status (`succeeded`, `failed`, …) — picks the glyph. */
  status: string;
  /** `runChipStatus`'s headline: "Run finished", `Failed at "enrich"`. */
  headline: string;
}

export function ModeChip({
  mode,
  run,
  detailsTo,
}: {
  mode: ModeChipMode;
  /** The run on screen, in run-data and run-view; absent while it loads. */
  run?: ModeChipRun | null;
  detailsTo?: string | null;
}) {
  const onRun = mode.kind !== 'version-view';
  const outcome = onRun ? run : null;
  const Icon = outcome
    ? (RUN_STATUS_ICON[outcome.status] ?? RUN_STATUS_ICON.idle)
    : mode.kind === 'run-view'
      ? Eye
      : History;
  const link = onRun && detailsTo ? detailsTo : null;
  const className = cn(
    'inline-flex h-7 min-w-0 shrink items-center gap-1.5 rounded-full px-2.5 text-sm font-semibold',
    mode.kind === 'run-data' ? 'bg-mode-data text-mode-data-on' : 'bg-mode-run text-mode-run-on',
    link && 'hover:underline',
  );
  const content = (
    <>
      {outcome ? (
        <span role="status" className="inline-flex shrink-0">
          <Icon className="h-4 w-4" aria-hidden />
          <span className="sr-only">{outcome.headline}</span>
        </span>
      ) : (
        <Icon className="h-4 w-4 shrink-0" aria-hidden />
      )}
      <span className="truncate">{modeChipText(mode)}</span>
    </>
  );
  const title = [outcome?.headline, link && 'Open run page'].filter(Boolean).join(' · ') || undefined;
  if (link) {
    return (
      <Link to={link} data-testid="mode-chip" data-mode={mode.kind} title={title} className={className}>
        {content}
      </Link>
    );
  }
  return (
    <span data-testid="mode-chip" data-mode={mode.kind} title={title} className={className}>
      {content}
    </span>
  );
}

/**
 * The drawer's one-line answer, in its header: which run, when, how it went,
 * how long it took, and how much came out.
 *
 * `#<short id> · just now · Succeeded · 0.9 s · 5 items out`
 *
 * Every segment is a fact somebody would otherwise have to open the run detail
 * page to get, and together they are the whole of "what happened" for the
 * majority of runs — which is why the drawer is worth having collapsed. Status
 * is a **word and** a colour, never colour alone: a green dot is not a status
 * anyone can name, and 1.4.1 is not the only reason.
 *
 * **The row itself is `MetaBar`**. This file had its own `<Dot/>` and its
 * own flex row — a second implementation of the app's dotted fact row, at a
 * different size and a different separator colour, on a page that draws the
 * primitive twenty pixels away. What was actually different was the *scale*, so
 * that is what `MetaBar` grew: `size="sm"`. What is still assembled here is the
 * run's facts and their order, which is this component's whole job.
 */

import { MetaBar } from '../../components/ui';
import { formatRelativeTime } from '../run/last-run';
import { formatUsd } from '../../lib/ui/format';
import { TrustStatusBadge } from '../../trust/TrustStatusBadge';
import {
  itemCount,
  runDurationLabel,
  statusWord,
  type RunOverallStatus,
} from '../../components/runs/runtree/run-detail';
import { runStatusTone } from '../../components/runs/run-status';
import { cn } from '../../lib/ui/utils';

export interface RunHeadlineProps {
  /** The run's short id, already trimmed — `#<short id>`. */
  label: string;
  /** When the run started, ISO. Absent for a run this session started, whose
   *  start the client stamped itself (see `RunProgress.startedAt`). */
  startedIso?: string;
  status: RunOverallStatus;
  runFinished: boolean;
  durationMs?: number;
  /** The run's rolled-up output count, when it was measured. */
  itemsOut?: number;
  /**
   * What the run cost, from `runUsage`: the run row's rollup once it is
   * terminal, the sum of its steps until then.
   *
   * **Omitted at zero, not printed as `free`.** A run that called no model has
   * no cost story, and a sixth segment saying so on every `set_fields` workflow
   * is a fact that never varies and therefore never informs. The canvas already
   * prints a per-tile `$0.002` (`editor/run/last-run.ts`), so the editor is not
   * cost-free by policy; `RunRow`'s deliberate omission of a Cost column is
   * about a *table of many runs*, and this is the one run you have open.
   *
   * It is in the headline rather than in expanded mode's fold because the
   * headline is what a collapsed drawer still shows: a run's cost that is only
   * visible expanded is a run's cost you go and look up.
   */
  costUsd?: number;
  /**
   * The worst thing the guardrails did to this run. Renders nothing when
   * it is `clean` (the badge's own rule), which is most runs.
   *
   * It earns a place beside the status word precisely because it is
   * *independent* of it: a blocked run can still have succeeded, because the
   * platform substituted a refusal and the flow carried on. The drawer's run
   * list already **filters** on this field and no row or header has ever shown
   * it — offering a filter for the half of the outcome you hide.
   */
  trustStatus?: string;
  /**
   * The published version this run executed, when that is not what the
   * canvas is showing. The canvas is always the *draft*; a run of `v3` ran
   * something else, and once any run can be pinned that gap stops being
   * theoretical: a step in the tree may have no tile, and a tile may not have
   * existed when the run went through. `useRunTree` already handles it
   * correctly and quietly — a row may only claim a canvas selection when its
   * step is on this canvas — so nothing breaks. What was missing was anyone
   * saying it, which is what leaves "why is this step not clickable"
   * unanswered. Undefined for a manual test of the draft (`flow_version === 0`),
   * which *is* what the canvas holds.
   */
  ranOnVersion?: number;
  /** Open `ranOnVersion` on the canvas, read-only. */
  onViewVersion?: (version: number) => void;
  now?: number;
}

export function RunHeadline({
  label,
  startedIso,
  status,
  runFinished,
  durationMs,
  itemsOut,
  costUsd,
  trustStatus,
  ranOnVersion,
  onViewVersion,
  now = Date.now(),
}: RunHeadlineProps) {
  return (
    <span className="flex min-w-0 items-center gap-1.5">
      <MetaBar
        size="sm"
        /* The drawer's header is a fixed 38px bar carrying this row, a
           version chip and three controls. A fact row that wraps in there
           pushes the controls out of the bar, so this one clips instead. */
        nowrap
        items={[
          <b key="id" className="shrink-0 font-semibold text-ink">
            {label}
          </b>,
          startedIso && (
            <span key="when" className="truncate">
              {formatRelativeTime(startedIso, now)}
            </span>
          ),
          /* The shared ink, and it fixes a hole: this file's own table had
             four entries, so `awaiting_human` fell through to `text-ink-2` —
             the one state a reader has to act on rendered as neutral grey, in
             the header of the drawer that is supposed to be telling them to
             act. */
          <span
            key="status"
            className={cn('shrink-0 font-semibold', runStatusTone(status).ink)}
          >
            {statusWord(status, runFinished)}
          </span>,
          durationMs !== undefined && (
            <span key="took" className="shrink-0 tabular-nums">
              {runDurationLabel(durationMs)}
            </span>
          ),
          itemsOut !== undefined && (
            <span key="items" className="truncate tabular-nums">
              {itemCount(itemsOut)} out
            </span>
          ),
          costUsd !== undefined && costUsd > 0 && (
            <span key="cost" className="shrink-0 tabular-nums">
              {formatUsd(costUsd)}
            </span>
          ),
        ]}
      />
      {/* **Outside the dot chain, deliberately.** The rest of the line is
          dotted facts about the run; a badge and a chip carry their own frame,
          and a `·` in front of one reads as a fact that has been given a box
          for no reason. That was true of the hand-rolled row too — this keeps
          it rather than letting the primitive impose a separator. */}
      {trustStatus && <TrustStatusBadge dense status={trustStatus} />}
      {/* A chip rather than another dotted segment: the rest of this line
          describes the run, and this one sentence is about the *disagreement*
          between the run and what is drawn behind it. Neutral, not a warning —
          nothing is wrong, the reader simply needs to know which of the two
          things on screen the tiles are. */}
      {ranOnVersion !== undefined && (
        <span className="shrink-0 whitespace-nowrap rounded-full bg-surface-2 px-1.5 py-0.5 text-xs font-semibold text-ink-2">
          ran on v{ranOnVersion} · canvas shows the draft
        </span>
      )}
      {ranOnVersion !== undefined && onViewVersion && (
        <button
          type="button"
          className="shrink-0 whitespace-nowrap text-xs font-semibold text-brand-ink hover:underline"
          onClick={() => onViewVersion(ranOnVersion)}
        >
          View v{ranOnVersion}
        </button>
      )}
    </span>
  );
}

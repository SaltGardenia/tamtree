/**
 * A workflow's publish state as one icon, beside `FlowKindIcon` in the /flows
 * table's Name cell. A Status column of
 * "Published" / "Draft" words was wasteful and repeated itself down every row,
 * so the state is a small lettered disc beside the kind icon and the word
 * moves into the tooltip.
 *
 * Each state differs by mark as well as tone, so colour is never the only cue.
 *
 * Same accessibility register as `FlowKindIcon` (see `StatusDisc`): the word
 * is the `aria-label` and a native `title`, with no tab stop per row.
 */

import { Clock, X } from 'lucide-react';
import type { ReactNode } from 'react';

import { StatusDisc, type StatusDiscTone } from '../ui';
import { flowStatus, flowStatusKey } from '../../lib/flows/flow-card';
import type { StudioFlowSummary } from '../../lib/api/flows';

/* The resting states carry their initial ("D" and "P"); the
   two attention states carry a glyph, so a "P" can never be misread as
   "Pending". The disc itself is the `StatusDisc` primitive. */
const MARK: Record<ReturnType<typeof flowStatusKey>, { mark: ReactNode; tone: StatusDiscTone }> = {
  draft: { mark: 'D', tone: 'neutral' },
  published: { mark: 'P', tone: 'good' },
  pending_gate: { mark: <Clock className="h-2 w-2" strokeWidth={3} aria-hidden />, tone: 'warn' },
  blocked: { mark: <X className="h-2 w-2" strokeWidth={3} aria-hidden />, tone: 'danger' },
};

export function FlowStatusIcon({
  flow,
  className,
}: {
  flow: StudioFlowSummary;
  className?: string;
}) {
  return (
    <FlowStatusDisc status={flowStatusKey(flow)} label={flowStatus(flow).label} className={className} />
  );
}

/** The disc alone, for a surface that knows the state without a flow summary:
 *  /runs marks which definition a run executed, D for the draft and P for a
 *  published version: the same icons as /flows. */
export function FlowStatusDisc({
  status,
  label,
  className,
}: {
  status: ReturnType<typeof flowStatusKey>;
  label: string;
  className?: string;
}) {
  const spec = MARK[status];
  return <StatusDisc tone={spec.tone} mark={spec.mark} label={label} className={className} />;
}

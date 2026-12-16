/**
 * A run's guardrail rollup (`runs.trust_status`) as a badge — the
 * worst thing the checks did to that run, in the same plain-language voice
 * `RunStatusBadge` uses ("Sent to a human", never `escalate_to_human`).
 *
 * `clean` renders nothing. Most runs are clean, and a badge on every row
 * would spend the reader's attention on the runs that need none — the column
 * exists to make the handful that were acted on findable at a glance.
 *
 * Colour is never the only signal here either: the outcome word carries the
 * meaning, and the tone only has to be defensible (same rule as the Trust
 * feed's `actionTone`).
 */

import { cn } from '../lib/ui/utils';

const BADGE: Record<string, { label: string; className: string }> = {
  flagged: { label: 'Flagged', className: 'bg-warn-soft text-warn-ink' },
  redacted: { label: 'Redacted', className: 'bg-neutral-soft text-ink-2' },
  regenerated: { label: 'Regenerated', className: 'bg-neutral-soft text-ink-2' },
  escalated: { label: 'Sent to a human', className: 'bg-warn-soft text-warn-ink' },
  blocked: { label: 'Blocked', className: 'bg-danger-soft text-danger-ink' },
};

/** The label alone, for prose and for tests. Empty string for `clean`. */
export const trustStatusLabel = (status: string): string => BADGE[status]?.label ?? '';

/** Whether `TrustStatusBadge` draws anything for this status. A list of
 *  separated facts (`MetaBar`) has to ask first: the badge is a truthy element
 *  even when it renders nothing, and the row would draw a separator around it. */
export const hasTrustBadge = (status: string): boolean => status in BADGE;

export function TrustStatusBadge({ status, dense }: { status: string; dense?: boolean }) {
  const spec = BADGE[status];
  if (!spec) return null; // clean, or a rung this build does not know
  return (
    <span
      className={cn(
        'inline-flex items-center whitespace-nowrap rounded-full font-semibold',
        /* `dense` is the editor drawer's scale — the same prop name, meaning
           the same thing, that `ApprovalBanner` and `RunFailureBanner`
           (Bucket 4) grew for the same surface. The drawer's headline is a
           `text-xs` line of five facts; a `text-sm` badge in it would be the
           largest thing on the row and would read as the headline's subject
           rather than as its footnote. */
        dense ? 'px-1.5 py-0.5 text-xs' : 'px-2 py-0.5 text-sm',
        spec.className,
      )}
    >
      {spec.label}
    </span>
  );
}

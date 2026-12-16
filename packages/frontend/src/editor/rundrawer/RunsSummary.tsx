/**
 * The collapsed drawer's one-line answer in list mode: what the flow's last
 * run did, or that it has never run. A folded drawer used to say only
 * "Runs" — true of every flow that has ever existed, and no reason to open
 * it. This is the same glance a CI badge gives: status and freshness, no
 * click required.
 *
 * Reuses `RunStatusBadge` rather than a bespoke dot — the icon-and-word
 * pairing (WCAG 1.4.1) is already the app's one vocabulary for a run's
 * state, and a second copy of it here would drift from `RunListView`'s the
 * first time either changed.
 */

import { History } from 'lucide-react';

import type { StudioRun } from '../../lib/api/flows';
import { formatRelativeTime } from '../run/last-run';
import { RunStatusBadge } from '../../components/runs/RunStatusBadge';

export interface RunsSummaryProps {
  /** The flow's most recent run, or `null` once it is known there is none.
   *  `undefined` (still loading) renders nothing — see below. */
  latest: StudioRun | null | undefined;
  now?: number;
}

export function RunsSummary({ latest, now = Date.now() }: RunsSummaryProps) {
  // Nothing yet rather than a placeholder: the header bar has room for one
  // short line, and a skeleton that is only ever on screen for a beat is
  // more flicker than information.
  if (latest === undefined) return null;

  if (latest === null) {
    return (
      <span className="flex min-w-0 items-center gap-1.5 text-xs text-ink-3">
        <History aria-hidden className="size-3.5 shrink-0" />
        <span className="truncate">No runs yet</span>
      </span>
    );
  }

  return (
    <span className="flex min-w-0 items-center gap-1.5 text-xs text-ink-3">
      {/* A run, never a conversation — with a crew's list grouped by chat,
          an unlabelled status could be read as a whole chat's. */}
      <span className="shrink-0">Last run</span>
      <RunStatusBadge dense status={latest.status} />
      <span className="truncate">{formatRelativeTime(latest.created_at, now)}</span>
    </span>
  );
}

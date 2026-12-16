/**
 * The checks whose firing rate has moved, at the top of the Trust
 * page — above the summary, because "something changed this week" is what a
 * person came here to find out and the rest of the page is the steady state.
 *
 * Renders nothing when nothing is drifting. A panel that says "no drift" every
 * day is a panel people stop reading, and the alert is edge-triggered on the
 * server for the same reason.
 *
 * The copy is a comparison, never a verdict: a rate that doubled is a thing to
 * go and look at, and the page cannot know whether the flow got worse or the
 * traffic did.
 */

import { useQuery } from '@tanstack/react-query';
import { Link } from 'react-router';

import { detectorCopy, listDriftAlerts, type GuardrailDriftAlert } from '../lib/api/guardrails';

/** Firings per run as a percentage of runs — "on 40% of runs", not "0.4". */
const asPercent = (rate: number): string => `${Math.round(rate * 100)}%`;

/** The comparison in one clause, with the "never before" case spelled out. */
export function driftSummary(alert: GuardrailDriftAlert): string {
  const now = `on ${asPercent(alert.rate)} of runs`;
  if (alert.baseline_rate === 0) return `${now} — it wasn’t firing here at all before`;
  return `${now}, up from ${asPercent(alert.baseline_rate)}`;
}

export function DriftAlerts() {
  const alerts = useQuery({ queryKey: ['guardrail-drift-alerts'], queryFn: listDriftAlerts });
  const items = alerts.data?.items ?? [];
  if (items.length === 0) return null;

  return (
    <div
      className="overflow-hidden rounded border border-warn-soft bg-warn-soft"
      data-testid="drift-alerts"
    >
      <div className="flex items-center gap-2 px-4 py-2.5">
        <span className="h-2 w-2 shrink-0 rounded-full bg-warn" aria-hidden />
        <h2 className="text-sm font-semibold text-warn-ink">
          {items.length === 1
            ? '1 check is firing more than it used to'
            : `${items.length} checks are firing more than they used to`}
        </h2>
      </div>
      <ul className="border-t border-warn-soft">
        {items.map((alert) => (
          <li
            key={`${alert.detector}:${alert.flow_id}:${alert.flow_version}`}
            className="border-b border-warn-soft/60 last:border-b-0"
          >
            <Link
              to={`/runs?flow=${alert.flow_id}&trust=flagged,redacted,regenerated,escalated,blocked`}
              className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5 px-4 py-2.5 hover:bg-warn-soft/60"
            >
              <span className="font-medium text-ink">{detectorCopy(alert.detector).name}</span>
              <span className="text-sm text-ink-2">
                on {alert.flow_name ?? 'a workflow'} v{alert.flow_version} — {driftSummary(alert)}
              </span>
              <span className="text-sm text-ink-3">
                · {alert.events} in the last {alert.runs} runs
              </span>
            </Link>
          </li>
        ))}
      </ul>
    </div>
  );
}

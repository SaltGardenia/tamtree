/**
 * GateStatusBanner — promotion-gate feedback under the editor toolbar.
 *
 * When the latest version is running its gate (`pending_gate`) it polls
 * `GET /api/flows/{id}/publish-status` and shows each suite's live score; when
 * the gate settles it calls `onSettled` so the flow refetches (the toolbar
 * chip flips to the published version or `blocked`). A `blocked` version keeps
 * the last result visible so the author can see which suite fell short.
 */

import { useEffect, useRef } from 'react';
import { useQuery } from '@tanstack/react-query';

import { getPublishStatus, type GateResult, type PublishStatus } from '../../lib/api/flows';
import { noticeBox, noticeInk } from '../../components/ui';
import { cn } from '../../lib/ui/utils';

export interface GateStatusBannerProps {
  flowId: string;
  publishStatus: 'idle' | 'pending_gate' | 'blocked';
  /** Called once the gate leaves `pending_gate`, with where it went. */
  onSettled: (status: PublishStatus['status']) => void;
}

function gateLabel(gate: GateResult): { text: string; className: string } {
  if (gate.passed === true)
    return { text: `${gate.score?.toFixed(2)} ✓`, className: 'text-good-ink' };
  if (gate.passed === false)
    return {
      text: gate.score === null ? 'no score ✕' : `${gate.score.toFixed(2)} ✕`,
      className: 'text-danger-ink',
    };
  return { text: 'running…', className: 'text-ink-3' };
}

export function GateStatusBanner({ flowId, publishStatus, onSettled }: GateStatusBannerProps) {
  const gating = publishStatus === 'pending_gate';
  const query = useQuery({
    queryKey: ['publish-status', flowId],
    queryFn: () => getPublishStatus(flowId),
    enabled: publishStatus !== 'idle',
    refetchInterval: gating ? 2000 : false,
  });

  // When the gate leaves pending_gate, refetch the flow so the toolbar updates.
  const wasGating = useRef(false);
  useEffect(() => {
    if (query.data?.status === 'pending_gate') wasGating.current = true;
    else if (wasGating.current && query.data) {
      wasGating.current = false;
      onSettled(query.data.status);
    }
  }, [query.data, onSettled]);

  if (publishStatus === 'idle') return null;
  const status = query.data;

  const blocked = publishStatus === 'blocked' || status?.status === 'blocked';
  const headline = gating
    ? 'Running promotion gate — evaluating this version before it publishes…'
    : blocked
      ? 'Publish blocked — this version didn’t meet its eval gate and was not activated.'
      : 'Promotion gate passed.';

  return (
    /* (phase 4): floats over the canvas with the issues banner rather than
       pushing it down — see `FlowIssuesBanner` for why. */
    <div
      data-testid="gate-status-banner"
      /* The shared box. This banner carried a flat `border-line` — the one
         callout in the product whose edge said nothing about what it was
         announcing, so a blocked promotion and a passed one were told apart by
         their fill alone. */
      className={cn(
        'pointer-events-auto flex w-full max-w-2xl flex-wrap items-center gap-x-4 gap-y-1 rounded-btn border px-4 py-2 text-sm shadow-pop backdrop-blur',
        noticeBox(blocked ? 'error' : 'warn'),
        noticeInk(blocked ? 'error' : 'warn'),
      )}
    >
      <span className="font-semibold">{headline}</span>
      {(status?.gates ?? []).map((gate) => {
        const label = gateLabel(gate);
        return (
          <span key={gate.suite_id} className="text-ink-2">
            {gate.suite_name}{' '}
            <span className={`font-semibold ${label.className}`}>{label.text}</span>
            <span className="text-ink-3"> / {gate.threshold.toFixed(2)}</span>
          </span>
        );
      })}
    </div>
  );
}

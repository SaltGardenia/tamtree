/**
 * "listen for a test event", on the webhook trigger's Test tab.
 *
 * The catch-hook moment, which Zapier has and we did not: copy a URL, send one
 * real request from whatever system will be calling you, and the payload you
 * get back becomes the trigger's declared shape in one click — so every step
 * downstream can offer its fields before the flow has ever run.
 *
 * Why it matters more here than it looks: a webhook trigger is the one step in
 * a flow whose output *nobody can know*. A manifest cannot declare it, no
 * inference can guess it, and until the flow is published and something fires
 * it, there is no run to observe. Before this, the only way to fill in
 * `input_schema` for a webhook was to type JSON Schema by hand, or to paste a
 * payload you had lying around into Generate from sample. This closes
 * the loop with the real sender.
 *
 * Three states, all said plainly: not listening, listening (with the URL, a
 * countdown, and a Stop), and caught something (with the payload and the "Use
 * these fields" button). A window that closes with nothing is its own state —
 * "we waited 15 minutes and nothing arrived" is a different piece of news from
 * "you never started".
 *
 * The delivery is stored server-side and never starts a run; the arming window
 * and the storage rules are `server/webhook_capture.py`.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';

import { Button } from '../../components/ui';
import {
  armWebhookCapture,
  getWebhookCapture,
  stopWebhookCapture,
  type WebhookCapture,
} from '../../lib/api/flows';
import { cn } from '../../lib/ui/utils';
import { rowsFromSample, schemaFromRows } from '../params/schema-rows';
import { formatTime } from '../../lib/ui/format';

/** How often to ask "has anything arrived". Two seconds is the gate banner's
 *  cadence and is fast enough that the answer feels immediate on a URL you
 *  just pasted into another product's test button. */
const POLL_MS = 2000;

export interface WebhookCaptureSectionProps {
  flowId: string;
  nodeId: string;
  /** Adopt the caught payload as the trigger's declared shape — the same
   *  `input_schema` the Schema Builder edits, written through the ordinary
   *  param change so it is one undo entry. */
  onUseFields: (schema: unknown) => void;
  /** Take the caught delivery as the trigger's **test data**, not only as its
   *  shape. Arm-and-catch and "what does this run start with" used to be two
   *  places asking one question; when this is given, one press answers both. */
  onUsePayload?: (payload: Record<string, unknown>) => void;
}

export function WebhookCaptureSection({
  flowId,
  nodeId,
  onUseFields,
  onUsePayload,
}: WebhookCaptureSectionProps) {
  const client = useQueryClient();
  const [copied, setCopied] = useState(false);
  const key = ['webhook-capture', flowId, nodeId];

  const capture = useQuery<WebhookCapture>({
    queryKey: key,
    queryFn: () => getWebhookCapture(flowId, nodeId),
    // Poll only while something is actually listening — a step whose window is
    // closed should cost nothing to have open in the panel.
    refetchInterval: (query) => {
      const data = query.state.data;
      return data?.armed && !data.captured_at && !data.expired ? POLL_MS : false;
    },
  });

  const arm = useMutation({
    mutationFn: () => armWebhookCapture(flowId, nodeId),
    onSuccess: (next) => client.setQueryData(key, next),
  });
  const stop = useMutation({
    mutationFn: () => stopWebhookCapture(flowId, nodeId),
    onSuccess: () => client.setQueryData(key, { armed: false } as WebhookCapture),
  });

  const state = capture.data;
  const listening = Boolean(state?.armed && !state.captured_at && !state.expired);
  const caught = Boolean(state?.armed && state.captured_at);

  return (
    <section className="flex flex-col gap-2 rounded-btn border border-line bg-surface-2 p-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="text-sm font-[650] text-ink-2">Listen for a test event</h3>
        {listening && (
          <span className="flex items-center gap-1.5 text-xs font-semibold text-running-ink">
            <span className="size-2 animate-pulse rounded-full bg-running" aria-hidden />
            Listening
          </span>
        )}
      </div>

      {!state?.armed && (
        <>
          <p className="text-sm text-ink-3">
            Send one real request and we’ll turn it into this trigger’s fields — so every step
            after it can offer them before the flow has run.
          </p>
          <Button
            variant="primary"
            className="self-start pointer-coarse:h-11"
            onClick={() => arm.mutate()}
            disabled={arm.isPending}
          >
            {arm.isPending ? 'Starting…' : 'Start listening'}
          </Button>
        </>
      )}

      {listening && state?.url && (
        <>
          <p className="text-sm text-ink-2">
            Post to this URL from whatever will be calling this workflow. It listens for one
            request, {expiryPhrase(state.expires_at)}.
          </p>
          <div className="flex items-center gap-1.5">
            <code className="min-w-0 flex-1 truncate rounded-btn border border-line-2 bg-surface px-2 py-1.5 font-mono text-xs text-ink">
              {state.url}
            </code>
            <Button
              className="pointer-coarse:h-11"
              onClick={() => {
                void navigator.clipboard?.writeText(state.url!);
                setCopied(true);
                setTimeout(() => setCopied(false), 1500);
              }}
            >
              {copied ? 'Copied' : 'Copy'}
            </Button>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <Button
              className="pointer-coarse:h-11"
              onClick={() => stop.mutate()}
              disabled={stop.isPending}
            >
              Stop listening
            </Button>
            <span className="text-sm text-ink-3">
              Nothing has arrived yet — this URL never starts a run.
            </span>
          </div>
        </>
      )}

      {state?.expired && !caught && (
        <>
          <p className="text-sm text-warn-ink">
            The window closed and nothing arrived. Check the URL was reachable from the sender,
            then try again.
          </p>
          <Button
            variant="primary"
            className="self-start pointer-coarse:h-11"
            onClick={() => arm.mutate()}
          >
            Listen again
          </Button>
        </>
      )}

      {caught && (
        <>
          <p className="text-sm text-good-ink">
            Caught one. Here is what arrived — check it looks right before using it.
          </p>
          <pre
            data-testid="capture-payload"
            className="max-h-[260px] overflow-auto rounded-btn border border-line bg-surface p-2 font-mono text-xs leading-relaxed text-ink"
          >
            {JSON.stringify(state?.payload ?? null, null, 2)}
          </pre>
          <div className="flex flex-wrap items-center gap-2">
            <Button
              variant="primary"
              className="pointer-coarse:h-11"
              onClick={() => {
                // The same conversion Generate from sample uses, so a
                // caught payload and a pasted one produce the identical rows —
                // nulls become untyped fields, nothing is auto-required.
                onUseFields(schemaFromRows(rowsFromSample(state?.payload)));
                const payload = state?.payload;
                if (payload && typeof payload === 'object' && !Array.isArray(payload)) {
                  onUsePayload?.(payload as Record<string, unknown>);
                }
              }}
            >
              {onUsePayload ? 'Use this delivery' : 'Use these fields'}
            </Button>
            <Button
              className="pointer-coarse:h-11"
              onClick={() => arm.mutate()}
              disabled={arm.isPending}
            >
              Listen again
            </Button>
            <Button
              className={cn('pointer-coarse:h-11')}
              onClick={() => stop.mutate()}
              disabled={stop.isPending}
            >
              Discard
            </Button>
          </div>
        </>
      )}
    </section>
  );
}

/** "until 14:32" rather than a live countdown: a ticking clock in a panel is a
 *  re-render a second for a number nobody is watching, and the only question
 *  the author has is "do I still have time to go and set the sender up". */
function expiryPhrase(expiresAt: string | null): string {
  if (!expiresAt) return 'for a short while';
  const when = new Date(expiresAt);
  if (Number.isNaN(when.getTime())) return 'for a short while';
  return `until ${formatTime(when)}`;
}

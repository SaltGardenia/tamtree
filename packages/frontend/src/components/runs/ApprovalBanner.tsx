/**
 * The parked-run banner: what a `tamtree.approval` gate is asking, and the two
 * buttons that answer it.
 *
 * Extracted from `pages/RunDetailPage.tsx` so the workflow editor's run drawer
 * mounts *this* banner rather than a second one of its own (Bucket 1). The
 * 409 path is why: two reviewers opening the same run is the expected case, not
 * an edge case, and a hand-rolled copy of that handling is where the two
 * surfaces would first disagree.
 *
 * `dense` is the drawer's scale, the precedent `Table dense` and
 * `RunStatusBadge dense` already set — the drawer is a 300px dock sharing space
 * with a canvas, so the banner there is the ask, the note field and the two
 * buttons, and nothing else.
 */

import { useState, type ReactNode } from 'react';
import { useMutation } from '@tanstack/react-query';

import { Button, Input } from '../ui';
import { ApiError } from '../../lib/api/api';
import { postRunDecision } from '../../lib/api/flows';
import {
  approvalAttachmentUrl,
  type ApprovalAttachment,
  type PendingApproval,
} from '../../lib/run-approval';
import { humaniseNodeId } from './runtree/run-tree';
import { noticeBox } from '../ui';
import { cn } from '../../lib/ui/utils';

export function ApprovalBanner({
  runId,
  pending,
  onAnswered,
  onFocusStep,
  dense,
  stepName,
  className,
}: {
  runId: string;
  pending: PendingApproval;
  onAnswered: () => void;
  /** Show me the step this is parked on — selects the gate's row, and its tile. */
  onFocusStep?: () => void;
  /** The run drawer's scale. */
  dense?: boolean;
  /**
   * What the gate is *called* — `Approve refund`, not `approve_refund`. The
   * design's identity line reads `Approve refund · 3 items waiting`; only a
   * caller holding the run tree can name the step, so this falls back to
   * humanising the node id. Same prop, same fallback, same reason as
   * `RunFailureBanner.stepName`.
   */
  stepName?: string;
  className?: string;
}) {
  const [note, setNote] = useState('');
  const decide = useMutation({
    mutationFn: (decision: 'approve' | 'reject') =>
      postRunDecision(runId, { node_id: pending.nodeId, decision, message: note }),
    onSettled: onAnswered,
  });
  const raced = decide.error instanceof ApiError && decide.error.status === 409;

  return (
    <div
      /* `.banner.approval` — the shared box (`--warn-ink` at 30%, this
         banner's measured value and now every callout's), `padding:16px 18px`. */
      className={cn(
        'rounded border',
        noticeBox('warn'),
        dense ? 'p-3' : 'px-[18px] py-4',
        className,
      )}
    >
      <div className={cn('flex flex-wrap items-start', dense ? 'gap-2' : 'gap-3')}>
        <div className="min-w-0 flex-[1_1_380px]">
          <h2 className={cn('font-[650] text-warn-ink', dense ? 'text-base' : 'text-lg')}>
            {pending.title}
          </h2>
          <p className={cn('mt-1 text-ink-2', dense ? 'text-sm' : 'text-base')}>
            {pending.message || 'This run is waiting for you before it goes any further.'}
          </p>
          {/* `.ident` — the step by the name it has in the workflow, and what
              it is holding. It printed the raw `node_id` and pushed the count
              into the paragraph above: the one line whose job is to say *where*
              and *how much* was saying neither in the design's words. */}
          <p className={cn('mt-1.5 flex flex-wrap items-center gap-2 font-mono text-ink-3', dense ? 'text-xs' : 'text-sm')}>
            <span>
              {stepName || humaniseNodeId(pending.nodeId)}
              {/* A gate holding one item and a gate holding four hundred are
                  different decisions, and the payload has always said which. */}
              {pending.itemsCount !== null && (
                <> · {pending.itemsCount} item{pending.itemsCount === 1 ? '' : 's'} waiting</>
              )}
            </span>
            {onFocusStep && (
              <button
                type="button"
                className="font-sans underline underline-offset-2 hover:text-ink-2"
                onClick={onFocusStep}
              >
                Show me the step
              </button>
            )}
          </p>
        </div>
        {/* `.acts` — the design's two answers, and they are answers rather than
            verbs: a reader deciding on a refund is being asked a question, and
            "Reject" beside "Approve" reads as a pair of controls. Both are real
            bordered buttons at the design's `.btn` height; the reject was a
            `ghost`, which is the shape the product uses for *dismiss*. */}
        <div className={cn('flex shrink-0 items-center', dense ? 'ml-auto gap-1.5' : 'ml-auto gap-2')}>
          <Button
            variant="secondary"
            size={dense ? 'sm' : 'md'}
            disabled={decide.isPending}
            onClick={() => decide.mutate('reject')}
          >
            No, reject
          </Button>
          <Button
            size={dense ? 'sm' : 'md'}
            disabled={decide.isPending}
            onClick={() => decide.mutate('approve')}
          >
            {decide.isPending ? 'Sending…' : 'Yes, approve'}
          </Button>
        </div>
      </div>
      {pending.subject && (
        /* What exactly is being decided — the same string the audit row
           records, so the reviewer can see what their answer will say. */
        <p className={cn('mt-2 break-all font-mono text-ink-2', dense ? 'text-xs' : 'text-sm')}>
          Approving · {pending.subject}
        </p>
      )}
      {pending.attachments.length > 0 && (
        <ul
          aria-label="What you are approving"
          className={cn('mt-3 grid gap-3', dense ? 'grid-cols-1' : 'grid-cols-[repeat(auto-fill,minmax(220px,1fr))]')}
        >
          {pending.attachments.map((attachment) => (
            <AttachmentPreview
              key={attachment.binaryId}
              runId={runId}
              attachment={attachment}
              dense={dense}
            />
          ))}
        </ul>
      )}
      <Input
        className="mt-3"
        aria-label="Note on this decision"
        placeholder="Add a note (optional) — it travels with the decision"
        value={note}
        disabled={decide.isPending}
        onChange={(event) => setNote(event.target.value)}
      />
      {decide.isError && (
        <p className={cn('mt-2 text-danger-ink', dense ? 'text-sm' : 'text-base')}>
          {raced
            ? 'Someone already answered this — refreshing.'
            : decide.error instanceof Error
              ? decide.error.message
              : 'Couldn’t send that decision.'}
        </p>
      )}
    </div>
  );
}

function formatBytes(bytes: number | null): string {
  if (bytes === null) return '';
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(0)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

/**
 * One piece of media the gate is holding, playable where the browser can play
 * it, and always downloadable. The download link is the fallback that matters:
 * a codec the browser cannot decode renders an empty player, and the reviewer
 * still has to be able to see what they are approving.
 *
 * The id is shown because it is what the decision records — a reviewer
 * comparing a draft against the final can tell them apart by it.
 *
 * A player that errors may be a codec the browser lacks, or bytes that are
 * gone (an old gate whose run's scratch was swept). Only a 404 from
 * the route means gone, so the error asks it before saying so; a codec
 * problem keeps the download link, which is the fallback for that.
 */
function AttachmentPreview({
  runId,
  attachment,
  dense,
}: {
  runId: string;
  attachment: ApprovalAttachment;
  dense?: boolean;
}) {
  const src = approvalAttachmentUrl(runId, attachment.binaryId);
  const label = attachment.fileName || attachment.name || 'attachment';
  const [gone, setGone] = useState(false);
  const checkGone = () => {
    const request = new AbortController();
    fetch(src, { signal: request.signal, credentials: 'same-origin' })
      .then((response) => {
        request.abort(); // the status is all we wanted, not the bytes
        if (response.status === 404) setGone(true);
      })
      .catch(() => {
        // offline or aborted: leave the player and its download link be
      });
  };
  if (gone) {
    return (
      <li className="min-w-0">
        <p
          className={cn(
            'rounded border border-line bg-surface-2 p-3 text-ink-2',
            dense ? 'text-xs' : 'text-sm',
          )}
        >
          {attachment.name || label} is no longer stored.
        </p>
      </li>
    );
  }
  const media = cn('w-full rounded bg-surface-2', dense ? 'max-h-48' : 'max-h-[420px]');
  let player: ReactNode = null;
  if (attachment.mimeType.startsWith('video/')) {
    player = (
      <video
        controls
        preload="metadata"
        src={src}
        onError={checkGone}
        className={cn(media, 'object-contain')}
      >
        Your browser cannot play this video — download it below.
      </video>
    );
  } else if (attachment.mimeType.startsWith('audio/')) {
    player = (
      <audio controls preload="metadata" src={src} onError={checkGone} className="w-full" />
    );
  } else if (attachment.mimeType.startsWith('image/')) {
    player = (
      <img src={src} alt={label} onError={checkGone} className={cn(media, 'object-contain')} />
    );
  }
  return (
    <li className="min-w-0">
      {player}
      <p className={cn('mt-1 flex flex-wrap items-center gap-x-2 text-ink-3', dense ? 'text-xs' : 'text-sm')}>
        <a href={src} download={label} className="underline underline-offset-2 hover:text-ink-2">
          Download {attachment.name || label}
        </a>
        {attachment.sizeBytes !== null && <span>{formatBytes(attachment.sizeBytes)}</span>}
        <span className="break-all font-mono">{attachment.binaryId}</span>
      </p>
    </li>
  );
}

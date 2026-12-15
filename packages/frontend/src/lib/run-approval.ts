/**
 * What a run parked on `tamtree.approval` is asking, read off its persisted
 * trace.
 *
 * Extracted from `pages/RunDetailPage.tsx` so the workflow editor's run drawer
 * can mount the same reader over the same query. Two readers of one gate is how
 * two surfaces end up disagreeing about whether it has been answered.
 *
 * **Read from the trace, not from the stream.** A run can sit parked for a day,
 * and whoever eventually opens it was almost certainly not watching the stream
 * when it parked — the editor has the harder version of the same problem, since
 * it can pin a run it never streamed at all. The stream's `awaiting_human` frame
 * only invalidates this query; it never feeds a second reader.
 */

import type { RunEventOut, StudioRun } from './api/flows';

/** What a parked run is asking, read off the `awaiting_human` frame. */
export interface PendingApproval {
  nodeId: string;
  title: string;
  message: string;
  /**
   * The `run_steps` row the gate is parked on — what lets a caller select the
   * gate's row in a tree, or its tile on a canvas. Always present in practice:
   * `park_for_approval` writes the step row before it publishes the frame.
   */
  stepId: string;
  /**
   * How many items the gate is holding. A gate over one item and a gate over
   * four hundred are different decisions, and the payload has said so all
   * along. `null` where the engine sent no count.
   */
  itemsCount: number | null;
  /**
   * What exactly is being decided — a digest, an invoice number — as the
   * gate's `subject` param resolved it. Shown to the reviewer and recorded on
   * the decision's audit row. Empty when the gate sets none.
   */
  subject: string;
  /**
   * The media the gate put in front of its reviewer: video, audio or
   * raster images from the items it is holding, bounded by the engine. Each
   * is served by `approvalAttachmentUrl`, which only serves what a park of
   * this run listed.
   */
  attachments: ApprovalAttachment[];
}

export interface ApprovalAttachment {
  binaryId: string;
  /** The attachment name on its item — `video`, `audio`, `data`. */
  name: string;
  mimeType: string;
  sizeBytes: number | null;
  fileName: string;
}

export const approvalAttachmentUrl = (runId: string, binaryId: string) =>
  `/api/runs/${encodeURIComponent(runId)}/approval-attachments/${encodeURIComponent(binaryId)}`;

function readAttachments(raw: unknown): ApprovalAttachment[] {
  if (!Array.isArray(raw)) return [];
  const out: ApprovalAttachment[] = [];
  for (const entry of raw) {
    if (!entry || typeof entry !== 'object') continue;
    const e = entry as Record<string, unknown>;
    if (typeof e.binary_id !== 'string' || typeof e.mime_type !== 'string') continue;
    out.push({
      binaryId: e.binary_id,
      name: typeof e.attachment === 'string' ? e.attachment : '',
      mimeType: e.mime_type,
      sizeBytes: typeof e.size_bytes === 'number' && Number.isFinite(e.size_bytes) ? e.size_bytes : null,
      fileName: typeof e.file_name === 'string' ? e.file_name : '',
    });
  }
  return out;
}

/**
 * The gate a run is currently parked on, or null.
 *
 * The last frame wins: a flow with two gates parks on each in turn.
 */
export function pendingApproval(
  run: Pick<StudioRun, 'status'>,
  events: RunEventOut[],
): PendingApproval | null {
  if (run.status !== 'awaiting_human') return null;
  for (let i = events.length - 1; i >= 0; i -= 1) {
    const { event, payload } = events[i];
    if (event !== 'awaiting_human' || payload.kind !== 'approval') continue;
    const detail = (payload.payload ?? {}) as Record<string, unknown>;
    const nodeId = typeof detail.node_id === 'string' ? detail.node_id : '';
    if (!nodeId) continue; // a crew's gate — answered through its conversation
    const items = detail.items_count;
    return {
      nodeId,
      title: typeof payload.prompt === 'string' ? payload.prompt : 'Approval needed',
      message: typeof detail.message === 'string' ? detail.message : '',
      stepId: typeof detail.step_id === 'string' ? detail.step_id : nodeId,
      itemsCount: typeof items === 'number' && Number.isFinite(items) ? items : null,
      subject: typeof detail.subject === 'string' ? detail.subject : '',
      attachments: readAttachments(detail.attachments),
    };
  }
  return null;
}

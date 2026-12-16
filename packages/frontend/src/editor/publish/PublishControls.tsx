/**
 * PublishControls — the editor toolbar's Publish button.
 *
 * Phase-4 folded the version chip, the Active toggle and Publish into one
 * split button whose ▾ half was labelled with the draft's state. toolbar-modes
 * TB2 took it apart again along a different seam: the ▾ half held the Active
 * switch, which is about the *live version's* triggers and nothing to do with
 * the draft, and people who published never found it. Live status is now its
 * own chip (`LiveStatusChip`), and this is the verb alone:
 *
 * - **Publish** with the count of changes waiting to go live as a badge.
 * - **Publish…** before the first publish (it opens the note dialog either way;
 *   the ellipsis says the first one asks more of you).
 * - Hidden by the page when the draft matches the live version — there is
 *   nothing to publish (`toolbarLayout`).
 *
 * The lint-blocked reason and the promotion-gate states stay on the button.
 */

import { Upload } from 'lucide-react';

import { Button } from '../../components/ui';
import type { FlowDiff } from '../history/diff';

export interface PublishControlsProps {
  publishedVersion: number;
  publishPending: boolean;
  /** Promotion-gate state of the latest version. */
  publishStatus?: 'idle' | 'pending_gate' | 'blocked';
  /** When set, Publish is disabled — the draft has crew lint errors
   *  (dead step, no lead, second lead). The reason is shown as the button title. */
  publishBlockedReason?: string | null;
  onPublish: () => void;
  /** Changed steps + connections between the live version and the draft
   *  (`draftChangeCount`); `null` while unknown. */
  changeCount?: number | null;
}

/** How far the draft has moved from the live version: changed steps plus
 *  changed connections, from `diffDefinitions(active, draft)`. */
export function draftChangeCount(diff: FlowDiff): number {
  return (
    diff.nodesAdded.length +
    diff.nodesRemoved.length +
    diff.nodesChanged.length +
    diff.connectionsAdded.length +
    diff.connectionsRemoved.length
  );
}

export function PublishControls({
  publishedVersion,
  publishPending,
  publishStatus = 'idle',
  publishBlockedReason,
  onPublish,
  changeCount = null,
}: PublishControlsProps) {
  const published = publishedVersion > 0;
  const gating = publishStatus === 'pending_gate';
  const title =
    publishBlockedReason ??
    (gating
      ? 'A promotion gate is running its eval suites before this version publishes'
      : publishStatus === 'blocked'
        ? 'The last publish did not meet its eval-gate threshold and was not activated'
        : undefined);
  const count = published && changeCount !== null && changeCount > 0 ? changeCount : null;
  const countTitle =
    count === null
      ? undefined
      : `${count} ${count === 1 ? 'change' : 'changes'} since v${publishedVersion}, which is live`;

  return (
    <span title={title ?? countTitle} className="shrink-0">
      <Button
        variant="secondary"
        size="sm"
        onClick={onPublish}
        disabled={publishPending || gating || Boolean(publishBlockedReason)}
        icon={<Upload className="h-4 w-4" aria-hidden />}
        /* The name stays "Publish" whatever the label shows: the ellipsis and
           the count are what the eye needs, and a name that changes with the
           draft is a selector that breaks with it. The count is the title's. */
        aria-label={publishPending || gating ? undefined : 'Publish'}
      >
        {publishPending ? 'Publishing…' : gating ? 'Gating…' : published ? 'Publish' : 'Publish…'}
        {count !== null && !publishPending && !gating && (
          <span
            aria-hidden
            data-testid="publish-change-count"
            className="rounded-full bg-brand-soft px-1.5 text-xs font-semibold tabular-nums text-brand-ink"
          >
            {count}
          </span>
        )}
      </Button>
    </span>
  );
}

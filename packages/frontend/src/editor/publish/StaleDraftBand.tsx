/**
 * StaleDraftBand — "Changed by Alice 3 min ago".
 *
 * The edit lock keeps two editor tabs apart, but not every writer has a tab:
 * a `tamtree push`, an import, an API save, or a tab that lost its lock. When
 * one of them wrote the draft after this canvas loaded it, the next save is
 * refused (409 `stale_draft`) and autosave holds off until the author picks:
 * look at what changed (Draft history), take the latest instead (their edits
 * on screen are dropped — Draft history still has the ones that were saved),
 * or overwrite with what is on screen (theirs stays in Draft history).
 */
import { TriangleAlert } from 'lucide-react';

import { Button, Timestamp } from '../../components/ui';
import { SOURCE_LABEL } from '../history/draft-summary';
import type { DraftSource } from '../../lib/api/flows';

export function StaleDraftBand({
  changedBy,
  changedAt,
  source,
  overwriting,
  onReview,
  onLoadLatest,
  onOverwrite,
}: {
  changedBy: string | null;
  changedAt: string | null;
  source: string | null;
  overwriting: boolean;
  onReview: () => void;
  onLoadLatest: () => void;
  onOverwrite: () => void;
}) {
  const how = source && source !== 'editor' ? SOURCE_LABEL[source as DraftSource] : null;
  const who = changedBy ? `Changed by ${changedBy}` : how ? `${how}` : 'Changed elsewhere';
  return (
    <div
      role="alert"
      data-testid="stale-draft-band"
      className="flex min-h-11 flex-wrap items-center gap-x-3 gap-y-1 border-b border-line bg-warn-soft px-3 py-1.5 text-sm text-warn-ink"
    >
      <TriangleAlert size={16} aria-hidden className="shrink-0" />
      <span className="min-w-0 flex-1">
        <span className="font-semibold">
          {who}
          {changedAt && <> <Timestamp iso={changedAt} /></>}
        </span>
        {changedBy && how && <span> · {how}</span>}
        <span> — your changes aren’t saved yet.</span>
      </span>
      <Button size="sm" variant="ghost" onClick={onReview}>
        Review changes
      </Button>
      <Button size="sm" variant="ghost" onClick={onLoadLatest}>
        Load latest
      </Button>
      <Button size="sm" variant="secondary" disabled={overwriting} onClick={onOverwrite}>
        {overwriting ? 'Overwriting…' : 'Overwrite'}
      </Button>
    </div>
  );
}

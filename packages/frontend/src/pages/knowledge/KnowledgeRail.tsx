/**
 * The "Indexed with" rail widget, and the empty state `/knowledge/new` shows in
 * its place.
 *
 * Both live here rather than inline in `KnowledgeDetailPage` so the create page
 * and the page it becomes cannot drift: a line added to one is a visibly
 * missing line in the other.
 *
 * `embed_model` stays empty until the first successful ingest, so an
 * un-indexed base reports *nothing indexed*, never a zero. What the
 * create form has already been told — which model, which store — is shown for
 * real, because the rail is only empty where the record is.
 */

import { Boxes } from 'lucide-react';

import { RailEmpty, RailStat, RailWidget } from '../../components/ui';
import type { KnowledgeBase } from '../../lib/api/knowledge';

export function KnowledgeIndexedWith({ kb }: { kb: KnowledgeBase }) {
  return (
    <RailWidget icon={Boxes} label="Indexed with">
      {kb.embed_model ? (
        <>
          <RailStat label="Model" value={kb.embed_model} />
          {kb.embed_dim > 0 && (
            <RailStat
              label="Dimensions"
              value={<span className="tabular-nums">{kb.embed_dim}</span>}
            />
          )}
          <RailStat
            label="Pieces"
            value={<span className="tabular-nums">{kb.chunk_count}</span>}
          />
        </>
      ) : (
        <RailEmpty>Nothing indexed yet</RailEmpty>
      )}
    </RailWidget>
  );
}

export function KnowledgeIndexedWithEmpty({
  modelLabel,
  storeLabel,
}: {
  /** The embedding profile the form has selected, or the workspace's own. */
  modelLabel: string;
  /** Where the vectors will live, named the way the picker names it. */
  storeLabel: string;
}) {
  return (
    <RailWidget icon={Boxes} label="Indexed with">
      <RailStat label="Model" value={modelLabel} />
      <RailStat label="Vectors in" value={storeLabel} />
      <RailEmpty>Nothing indexed until the first document lands</RailEmpty>
    </RailWidget>
  );
}

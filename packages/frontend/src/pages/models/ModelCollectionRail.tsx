/**
 * The rail beside the model-collection form, in both of its states.
 *
 * `ModelCollectionRailEmpty` sits next to `ModelCollectionRail` in this file
 * deliberately: a widget added to one is then a visibly missing widget in the
 * other. A copy living in `ModelCollectionNewPage` drifts by the second change.
 *
 * The "used by" figure counts **agents whose active version names this
 * collection**, and says so. Workflow steps can name it too — a flow definition
 * is opaque JSON the database cannot see into — so the widget states what it
 * measured rather than presenting a partial count as a total. A number that
 * quietly excludes half its subject is worse than an honest caveat.
 */

import { Bot, Layers, Route } from 'lucide-react';

import { RailEmpty, RailStat, RailWidget, Timestamp } from '../../components/ui';
import { collectionDefaultName } from '../../lib/models/collection-card';
import { cascades, type ModelCollection } from '../../lib/api/model-collections';
import { modalityLabel } from '../../lib/api/models';

export function ModelCollectionRail({ collection }: { collection: ModelCollection }) {
  const head = collectionDefaultName(collection);
  const spares = Math.max(collection.members.length - 1, 0);

  return (
    <div className="flex flex-col gap-4">
      <RailWidget icon={Route} label="Resolves to">
        {head === null ? (
          <RailEmpty>Nothing — this falls back to the workspace default</RailEmpty>
        ) : (
          <>
            <RailStat label="Runs first" value={<span className="truncate">{head}</span>} />
            <RailStat
              label={cascades(collection) ? 'Failover' : 'Spares'}
              value={
                cascades(collection) ? (
                  <span className="tabular-nums">
                    {spares === 0 ? 'none' : `${spares} more`}
                  </span>
                ) : (
                  <span className="text-ink-3">not used</span>
                )
              }
            />
          </>
        )}
      </RailWidget>

      <RailWidget icon={Bot} label="Used by" right="Active versions">
        {collection.used_by_agents === 0 ? (
          <RailEmpty>No agent routes through this yet</RailEmpty>
        ) : (
          <RailStat
            label="Agents"
            value={<span className="tabular-nums">{collection.used_by_agents}</span>}
          />
        )}
        {/* Stated in every state, including the zero one: "no agents" is not
            "nothing uses this", and the difference is invisible without saying
            so. */}
        <RailStat
          label="Workflow steps"
          value={<span className="text-ink-3">not counted</span>}
        />
      </RailWidget>

      <RailWidget icon={Layers} label="Collection">
        <RailStat label="Purpose" value={modalityLabel(collection.modality)} />
        <RailStat label="Created" value={<Timestamp iso={collection.created_at} />} />
        <RailStat label="Updated" value={<Timestamp iso={collection.updated_at} />} />
      </RailWidget>
    </div>
  );
}

export function ModelCollectionRailEmpty({ modality }: { modality: string }) {
  return (
    <div className="flex flex-col gap-4">
      <RailWidget icon={Route} label="Resolves to">
        <RailEmpty>Add a model and the first one becomes the default</RailEmpty>
      </RailWidget>

      <RailWidget icon={Bot} label="Used by" right="Active versions">
        <RailEmpty>Point an agent or a step at it once it exists</RailEmpty>
      </RailWidget>

      <RailWidget icon={Layers} label="Collection">
        {/* Already knowable, so shown for real — the rail is only empty where
            the *record* is. */}
        <RailStat label="Purpose" value={modalityLabel(modality)} />
        <RailEmpty>Creating this stamps its permanent name</RailEmpty>
      </RailWidget>
    </div>
  );
}

/**
 * The catalog's `EntityCard` (templates-page changes) — a generated
 * cover (the page's headline differentiator) above the usual
 * identity/description/chips/footer stack.
 */

import { Download, Settings2 } from 'lucide-react';

import { Button, EntityCard, Identifier, TagList } from '../ui';
import {
  categoryLabel,
  publisherLine,
  readinessLine,
  setupMinutesLabel,
  statsAgeLabel,
  tierBadgeLabel,
} from '../../lib/templates/template-card';
import type { CatalogEntry } from '../../lib/api/templates';
import { TemplateCover } from '../TemplateCover';

export function TemplateCard({
  entry,
  onInstall,
  onManage,
}: {
  entry: CatalogEntry;
  onInstall: () => void;
  /** Passed only for a workspace-tier entry this person may unpublish —
   *  its publisher, or an admin. Absent everywhere else, which is what keeps
   *  `Manage` off the bundled tier entirely. */
  onManage?: () => void;
}) {
  const publisher = publisherLine(entry);
  const statsAge = statsAgeLabel(entry);
  return (
    <EntityCard
      to={`/templates/${entry.id}`}
      cover={
        /* Floats the tier badge top-right of the wash; it sits
           top-*left* here because already gave the top-right corner to
           `EntityCard`'s `pin` slot, where the always-on `Install` button
           lives. Two things cannot have the same corner, and moving the
           primary action would be the worse trade. */
        <div className="relative">
          <TemplateCover
            entry={{
              id: entry.id,
              name: entry.name,
              title: entry.title,
              category: entry.category,
              integrations: entry.integrations,
              shape: entry.shape,
            }}
          />
          <span
            className="absolute left-2.5 top-2.5 rounded-full bg-surface/85 px-2 py-0.5 text-xs font-medium text-ink-2 backdrop-blur-sm"
            data-testid="tier-badge"
          >
            {tierBadgeLabel(entry)}
          </span>
        </div>
      }
      title={entry.title}
      badge={<Identifier>v{entry.version}</Identifier>}
      description={entry.description || <span className="italic">No description yet</span>}
      chips={
        <>
          <span className="rounded-full border border-line bg-nested px-2 py-0.5 text-xs text-ink-2">
            {categoryLabel(entry.category)}
          </span>
          <TagList tags={entry.integrations} max={3} />
        </>
      }
      footer={
        <>
          <span>{readinessLine(entry)}</span>
          <span className="shrink-0">{setupMinutesLabel(entry.setup_minutes)}</span>
          {/* The second footer row: publisher + stat on a registry tier,
              "Published by Priya · 3 weeks ago" on the workspace tier, and
              nothing at all on the bundled one. `basis-full` puts it on its
              own line inside the footer's existing wrap. All three strings
              come out of `publisherLine`, which is where the label and
              suppression rules are enforced — do not assemble them here. */}
          {publisher && (
            <span className="flex basis-full items-center gap-1 border-t border-line pt-1.5">
              <span className="truncate">{publisher}</span>
              {statsAge && <span className="shrink-0 text-ink-3">({statsAge})</span>}
            </span>
          )}
        </>
      }
      /* `Manage` is unpublish-only in v1 — there is no
       * version-bump control and no "Coming soon" hover for one, because a
       * versioning endpoint does not exist and a v1 advertising a feature it
       * does not have is worse than a v1 without it. Hover/focus-revealed
       * rather than pinned: installing is the wall's action, managing is the
       * publisher's, and `Install` above stays the card's always-on one. */
      actions={
        onManage ? (
          <Button
            size="sm"
            variant="ghost"
            icon={<Settings2 className="h-4 w-4" aria-hidden />}
            onClick={(event) => {
              event.preventDefault();
              event.stopPropagation();
              onManage();
            }}
          >
            Manage
          </Button>
        ) : undefined
      }
      /* Always visible, not hover-revealed (unlike `actions`): installing is
       * this page's one primary action, so it gets the `pin` slot's
       * always-on treatment rather than `EntityCard`'s hover/focus-only one.
       * `to` still points at the future detail route (owed) — the
       * button stops its own click from following it. */
      pin={
        <Button
          size="sm"
          variant="secondary"
          icon={<Download className="h-4 w-4" aria-hidden />}
          onClick={(event) => {
            event.preventDefault();
            event.stopPropagation();
            onInstall();
          }}
        >
          Install
        </Button>
      }
    />
  );
}

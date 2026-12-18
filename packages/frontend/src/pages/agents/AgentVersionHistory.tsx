/**
 * The "Version history" rail card plus its two drawers: the full
 * paginated list ("Show all") and one version's read-only detail with
 * Restore. History is append-only (`agent_versions` never rewrites a row —
 * see `agents_api.py`'s module docstring), so this surface only ever grows;
 * there is no edit/delete affordance on a row.
 *
 * Restore reuses the single PATCH write path via `useAgentEditor`'s
 * `restore` mutation — this component never talks to the server directly for
 * the write itself, only for the two read-only GETs.
 */

import { useQuery } from '@tanstack/react-query';
import { useState } from 'react';

import { versionToUpdate } from '../../components/attachments/agent-form';
import type { AgentEditor } from '../../components/attachments/useAgentEditor';
import { ConfirmDialog, Pager, RailEmpty, RailWidget, Skeleton, SlidePanel, Timestamp, useToast } from '../../components/ui';
import { deriveChangeSummary } from '../../lib/agents/agent-version-summary';
import { type AgentVersionSummary, getAgentVersion, getAgentVersions } from '../../lib/api/agents';

const RAIL_ROW_COUNT = 5;
const PAGE_SIZE = 20;

function VersionRow({
  item,
  changeSummary,
  onClick,
}: {
  item: AgentVersionSummary;
  changeSummary: string;
  onClick: () => void;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      className="flex w-full items-center justify-between gap-2 border-t border-line py-1.5 text-left text-sm text-ink first:border-0 hover:text-brand-ink"
    >
      <span className="min-w-0 truncate">
        v{item.version} · <Timestamp iso={item.created_at} format="relative" /> · {changeSummary}
      </span>
    </button>
  );
}

/**
 * Fetches one row past `limit` purely so the *last displayed* row has a real
 * "previous" to diff against (`deriveChangeSummary` reads "no previous" as
 * "this is the oldest version", which is only true when it actually is —
 * without the lookback row, a page boundary would misreport "Initial
 * version" for a row that just happens to be the last one fetched).
 */
function useVersionsWithLookback(agentId: string, limit: number, offset: number, enabled = true) {
  const query = useQuery({
    queryKey: ['agent', agentId, 'versions', { limit: limit + 1, offset }],
    queryFn: () => getAgentVersions(agentId, limit + 1, offset),
    enabled,
  });
  const shown = query.data?.items.slice(0, limit) ?? [];
  const previousFor = (i: number): AgentVersionSummary | undefined => query.data?.items[i + 1];
  return { ...query, items: shown, total: query.data?.total ?? 0, previousFor };
}

export interface AgentVersionHistoryProps {
  agentId: string;
  /** The agent's current active version — restore's confirm copy names the
   *  version *it will create* (`currentVersion + 1`), so this needs to be
   *  the live number, not whatever the history list last fetched. */
  currentVersion: number;
  editor: Pick<AgentEditor, 'restore'>;
}

export function AgentVersionHistoryWidget({
  agentId,
  currentVersion,
  editor,
}: AgentVersionHistoryProps) {
  const [showAll, setShowAll] = useState(false);
  const [detailVersion, setDetailVersion] = useState<number | null>(null);

  const rail = useVersionsWithLookback(agentId, RAIL_ROW_COUNT, 0, Boolean(agentId));

  if (rail.isError) {
    return (
      <RailWidget label="Version history">
        <p className="text-sm text-ink-3">Couldn’t load version history.</p>
      </RailWidget>
    );
  }
  if (rail.isLoading) {
    return (
      <RailWidget label="Version history">
        <Skeleton className="h-4 w-full" />
      </RailWidget>
    );
  }

  const { items, total } = rail;

  return (
    <>
      <RailWidget
        label="Version history"
        right={
          total > RAIL_ROW_COUNT && (
            <button type="button" onClick={() => setShowAll(true)} className="text-brand-ink hover:underline">
              Show all
            </button>
          )
        }
      >
        {items.length === 0 ? (
          <RailEmpty>No versions yet</RailEmpty>
        ) : (
          <div className="flex flex-col">
            {items.map((item, i) => (
              <VersionRow
                key={item.version}
                item={item}
                changeSummary={deriveChangeSummary(item, rail.previousFor(i))}
                onClick={() => setDetailVersion(item.version)}
              />
            ))}
          </div>
        )}
      </RailWidget>

      <AgentVersionHistoryDrawer
        agentId={agentId}
        isOpen={showAll}
        onClose={() => setShowAll(false)}
        onSelectVersion={setDetailVersion}
      />
      {detailVersion != null && (
        <AgentVersionDetailDrawer
          agentId={agentId}
          version={detailVersion}
          nextVersion={currentVersion + 1}
          onClose={() => setDetailVersion(null)}
          restore={editor.restore}
        />
      )}
    </>
  );
}

function AgentVersionHistoryDrawer({
  agentId,
  isOpen,
  onClose,
  onSelectVersion,
}: {
  agentId: string;
  isOpen: boolean;
  onClose: () => void;
  onSelectVersion: (version: number) => void;
}) {
  const [offset, setOffset] = useState(0);
  const page = useVersionsWithLookback(agentId, PAGE_SIZE, offset, isOpen);

  return (
    <SlidePanel isOpen={isOpen} onClose={onClose} title="Version history">
      {page.isLoading ? (
        <div className="flex flex-col gap-2">
          <Skeleton className="h-5 w-full" />
          <Skeleton className="h-5 w-full" />
          <Skeleton className="h-5 w-full" />
        </div>
      ) : (
        <>
          <div className="flex flex-col">
            {page.items.map((item, i) => (
              <VersionRow
                key={item.version}
                item={item}
                changeSummary={deriveChangeSummary(item, page.previousFor(i))}
                onClick={() => onSelectVersion(item.version)}
              />
            ))}
          </div>
          <Pager
            onPrev={() => setOffset((o) => Math.max(0, o - PAGE_SIZE))}
            onNext={() => setOffset((o) => o + PAGE_SIZE)}
            hasPrev={offset > 0}
            hasNext={offset + PAGE_SIZE < page.total}
            loading={page.isFetching}
          />
        </>
      )}
    </SlidePanel>
  );
}

function AgentVersionDetailDrawer({
  agentId,
  version,
  nextVersion,
  onClose,
  restore,
}: {
  agentId: string;
  version: number;
  nextVersion: number;
  onClose: () => void;
  restore: AgentEditor['restore'];
}) {
  const { toast } = useToast();
  const [confirming, setConfirming] = useState(false);
  const detailQuery = useQuery({
    queryKey: ['agent', agentId, 'versions', version],
    queryFn: () => getAgentVersion(agentId, version),
  });

  const doRestore = () => {
    if (!detailQuery.data) return;
    restore.mutate(versionToUpdate(detailQuery.data), {
      onSuccess: () => {
        toast(`Restored v${version} as a new version.`, 'success');
        setConfirming(false);
        onClose();
      },
      onError: () => {
        // Dialog stays open with the inline error below — nothing to do here.
      },
    });
  };

  return (
    <SlidePanel
      isOpen
      onClose={onClose}
      title={`Version ${version}`}
      footer={
        <button
          type="button"
          onClick={() => setConfirming(true)}
          disabled={!detailQuery.data}
          className="text-base font-bold text-brand-ink hover:underline disabled:opacity-50"
        >
          Restore this version
        </button>
      }
    >
      {detailQuery.isLoading || !detailQuery.data ? (
        <div className="flex flex-col gap-2">
          <Skeleton className="h-4 w-full" />
          <Skeleton className="h-4 w-full" />
          <Skeleton className="h-24 w-full" />
        </div>
      ) : (
        <div className="flex flex-col gap-5 text-sm">
          <div className="flex flex-col gap-1">
            <span className="text-xs font-semibold tracking-[0.06em] text-ink-3 uppercase">
              Instructions
            </span>
            <p className="whitespace-pre-wrap text-ink">{detailQuery.data.instructions}</p>
          </div>
          <div className="grid grid-cols-2 gap-3">
            <div>
              <span className="text-xs font-semibold tracking-[0.06em] text-ink-3 uppercase">
                Model
              </span>
              <p className="text-ink">{detailQuery.data.model_profile_name ?? 'Workspace default'}</p>
            </div>
            <div>
              <span className="text-xs font-semibold tracking-[0.06em] text-ink-3 uppercase">
                Persona
              </span>
              <p className="text-ink">{detailQuery.data.persona_name ?? '—'}</p>
            </div>
          </div>
          <div className="flex flex-col gap-1">
            <span className="text-xs font-semibold tracking-[0.06em] text-ink-3 uppercase">
              Tools ({detailQuery.data.tools.length})
            </span>
            {detailQuery.data.tools.length === 0 ? (
              <p className="text-ink-3">None attached</p>
            ) : (
              <p className="text-ink">{detailQuery.data.tools.map((t) => t.name).join(', ')}</p>
            )}
          </div>
          <div className="flex flex-col gap-1">
            <span className="text-xs font-semibold tracking-[0.06em] text-ink-3 uppercase">
              Skills ({detailQuery.data.skills.length})
            </span>
            {detailQuery.data.skills.length === 0 ? (
              <p className="text-ink-3">None attached</p>
            ) : (
              <p className="text-ink">{detailQuery.data.skills.map((s) => s.name).join(', ')}</p>
            )}
          </div>
          <div className="flex flex-col gap-1">
            <span className="text-xs font-semibold tracking-[0.06em] text-ink-3 uppercase">
              Knowledge ({detailQuery.data.knowledge.length})
            </span>
            {detailQuery.data.knowledge.length === 0 ? (
              <p className="text-ink-3">None attached</p>
            ) : (
              <p className="text-ink">{detailQuery.data.knowledge.map((k) => k.name).join(', ')}</p>
            )}
          </div>
        </div>
      )}

      <ConfirmDialog
        isOpen={confirming}
        onClose={() => setConfirming(false)}
        onConfirm={doRestore}
        title={`Restore version ${version}?`}
        description={`Publishes a new version v${nextVersion} with these settings — nothing is deleted.`}
        confirmLabel="Restore"
        isConfirming={restore.isPending}
        error={restore.isError ? 'Could not restore this version. Try again.' : null}
      />
    </SlidePanel>
  );
}

/**
 * "Version history" for a skill — the rail card, the full list panel, and one
 * version's read-only preview with Restore. Mirrors `AgentVersionHistory`
 * deliberately: history is append-only either side (a restore *creates* a new
 * version copying an old one), so neither surface has an edit or delete
 * affordance on a row.
 *
 * Restore goes through `useSkillEditor`'s mutation rather than talking to the
 * server here, so the one write path (`POST …/restore`, which re-enters the
 * scan funnel) stays the only one. The new version lands `pending` and
 * can re-quarantine if the old content is still bad; that is the funnel
 * working, not a regression, and the confirm copy says so.
 */

import { useQuery } from '@tanstack/react-query';
import { useState } from 'react';

import { SkillStatusBadge } from './SkillStatusBadge';
import type { SkillEditor } from './useSkillEditor';
import { Badge, ConfirmDialog, RailEmpty, RailWidget, Skeleton, SlidePanel, Timestamp, useToast } from '../ui';
import { getSkillVersion, listSkillVersions, type SkillVersionSummary } from '../../lib/api/skills';

const RAIL_ROW_COUNT = 5;

function VersionRow({ item, onClick }: { item: SkillVersionSummary; onClick: () => void }) {
  return (
    <button
      type="button"
      onClick={onClick}
      className="flex w-full items-center justify-between gap-2 border-t border-line py-1.5 text-left text-sm text-ink first:border-0 hover:text-brand-ink"
    >
      <span className="min-w-0 truncate">
        v{item.version} · <Timestamp iso={item.created_at} format="relative" />
      </span>
      <span className="flex shrink-0 items-center gap-1.5">
        {item.is_active && <Badge tone="brand">Active</Badge>}
        <SkillStatusBadge status={item.scan_status} />
      </span>
    </button>
  );
}

export function SkillVersionHistoryWidget({
  skillId,
  currentVersion,
  restore,
}: {
  skillId: string;
  currentVersion: number;
  restore: SkillEditor['restore'];
}) {
  const [showAll, setShowAll] = useState(false);
  const [detailVersion, setDetailVersion] = useState<number | null>(null);

  const versions = useQuery({
    queryKey: ['skills', skillId, 'versions'],
    queryFn: () => listSkillVersions(skillId),
    enabled: Boolean(skillId),
  });

  const items = versions.data?.items ?? [];

  return (
    <>
      <RailWidget
        label="Version history"
        right={
          items.length > RAIL_ROW_COUNT && (
            <button
              type="button"
              onClick={() => setShowAll(true)}
              className="text-brand-ink hover:underline"
            >
              Show all
            </button>
          )
        }
      >
        {versions.isLoading ? (
          <Skeleton className="h-4 w-full" />
        ) : versions.isError ? (
          <p className="text-sm text-ink-3">Couldn’t load version history.</p>
        ) : items.length === 0 ? (
          <RailEmpty>No versions yet</RailEmpty>
        ) : (
          <div className="flex flex-col">
            {items.slice(0, RAIL_ROW_COUNT).map((item) => (
              <VersionRow
                key={item.version}
                item={item}
                onClick={() => setDetailVersion(item.version)}
              />
            ))}
          </div>
        )}
      </RailWidget>

      <SlidePanel isOpen={showAll} onClose={() => setShowAll(false)} title="Version history">
        <div className="flex flex-col">
          {items.map((item) => (
            <VersionRow
              key={item.version}
              item={item}
              onClick={() => setDetailVersion(item.version)}
            />
          ))}
        </div>
      </SlidePanel>

      {detailVersion != null && (
        <SkillVersionDetailPanel
          skillId={skillId}
          version={detailVersion}
          nextVersion={currentVersion + 1}
          onClose={() => setDetailVersion(null)}
          restore={restore}
        />
      )}
    </>
  );
}

function SkillVersionDetailPanel({
  skillId,
  version,
  nextVersion,
  onClose,
  restore,
}: {
  skillId: string;
  version: number;
  nextVersion: number;
  onClose: () => void;
  restore: SkillEditor['restore'];
}) {
  const { toast } = useToast();
  const [confirming, setConfirming] = useState(false);
  const detail = useQuery({
    queryKey: ['skills', skillId, 'versions', version],
    queryFn: () => getSkillVersion(skillId, version),
  });

  return (
    <SlidePanel
      isOpen
      onClose={onClose}
      title={`Version ${version}`}
      subtitle={detail.data?.description || undefined}
      footer={
        <button
          type="button"
          onClick={() => setConfirming(true)}
          disabled={!detail.data}
          className="text-base font-bold text-brand-ink hover:underline disabled:opacity-50"
        >
          Restore this version
        </button>
      }
    >
      {detail.isLoading || !detail.data ? (
        <div className="flex flex-col gap-2">
          <Skeleton className="h-4 w-full" />
          <Skeleton className="h-4 w-full" />
          <Skeleton className="h-24 w-full" />
        </div>
      ) : (
        <div className="flex flex-col gap-4 text-sm">
          <div className="flex items-center gap-2">
            <SkillStatusBadge status={detail.data.scan_status} />
            {detail.data.is_active && (
              <Badge tone="brand">
                Active
              </Badge>
            )}
          </div>
          <div className="flex flex-col gap-1">
            <span className="text-xs font-semibold tracking-[0.06em] text-ink-3 uppercase">
              SKILL.md
            </span>
            <pre className="overflow-x-auto rounded border border-line bg-nested px-3 py-2.5 font-mono text-sm whitespace-pre-wrap text-ink-2">
              {detail.data.content_md}
            </pre>
          </div>
        </div>
      )}

      <ConfirmDialog
        isOpen={confirming}
        onClose={() => setConfirming(false)}
        onConfirm={() =>
          restore.mutate(version, {
            onSuccess: () => {
              toast(`Restored v${version} as v${nextVersion} — it's being checked now.`, 'success');
              setConfirming(false);
              onClose();
            },
          })
        }
        title={`Restore version ${version}?`}
        description={`Saves these contents as a new version v${nextVersion} and runs the safety check on it again — nothing is deleted, and agents keep the version they pinned.`}
        confirmLabel="Restore"
        isConfirming={restore.isPending}
        error={restore.isError ? 'Could not restore this version. Try again.' : null}
      />
    </SlidePanel>
  );
}

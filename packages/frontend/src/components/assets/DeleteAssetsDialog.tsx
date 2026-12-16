/**
 * Move assets to the trash, after showing what that touches.
 *
 * One dialog for every delete in the library — a single file, an output's
 * files, a selection. Before confirming it asks the server what else reaches
 * these files: other runs that saved the same bytes (dedupe shares one file
 * between runs), workflows whose `Load Asset` step names one, and whether
 * `Load Asset` by name would quietly switch to an older file. Nothing is
 * destroyed here — the trash keeps the files for `purge_after_days`.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';

import { ConfirmDialog, Notice, Skeleton, useToast } from '../ui';
import { bulkDeleteAssets, formatBytes, getDeleteImpact, type AssetImpact } from '../../lib/api/assets';

export interface DeleteAssetsDialogProps {
  isOpen: boolean;
  onClose: () => void;
  /** The assets to move to the trash. */
  ids: string[];
  /** What is being deleted, for the title ("“intro.mp4”", "this output", "3 files"). */
  subject: string;
  /** The run these files are being deleted from, if any — it is not "another" run. */
  runId?: string | null;
  onDeleted?: (trashed: string[]) => void;
}

export function DeleteAssetsDialog({
  isOpen,
  onClose,
  ids,
  subject,
  runId,
  onDeleted,
}: DeleteAssetsDialogProps) {
  const queryClient = useQueryClient();
  const { toast } = useToast();

  const impact = useQuery({
    queryKey: ['asset-delete-impact', ids],
    queryFn: () => getDeleteImpact(ids),
    enabled: isOpen && ids.length > 0,
    retry: false,
  });

  const remove = useMutation({
    mutationFn: () => bulkDeleteAssets(ids),
    onSuccess: ({ trashed }) => {
      for (const key of ['assets', 'asset-groups', 'asset-facets', 'asset-trash']) {
        void queryClient.invalidateQueries({ queryKey: [key] });
      }
      for (const id of trashed) void queryClient.invalidateQueries({ queryKey: ['asset', id] });
      toast(
        trashed.length === 1 ? 'Moved to the trash.' : `${trashed.length} files moved to the trash.`,
        'success',
      );
      onClose();
      onDeleted?.(trashed);
    },
    onError: () => toast('Could not delete. Nothing was moved to the trash.', 'error'),
  });

  const items = impact.data?.items ?? [];
  const totalBytes = items.reduce((sum, item) => sum + item.size_bytes, 0);

  return (
    <ConfirmDialog
      isOpen={isOpen}
      onClose={onClose}
      onConfirm={() => remove.mutate()}
      title={`Delete ${subject}?`}
      description="Deleted files go to the trash, where you can restore them for 30 days."
      confirmLabel="Move to trash"
      danger
      isConfirming={remove.isPending}
    >
      {impact.isPending ? (
        <Skeleton className="h-16 w-full" />
      ) : impact.isError ? (
        <Notice tone="warn" title="Couldn’t check what uses these files">
          You can still delete them; restore from the trash if something breaks.
        </Notice>
      ) : (
        <ImpactSummary items={items} totalBytes={totalBytes} runId={runId ?? null} />
      )}
    </ConfirmDialog>
  );
}

function ImpactSummary({
  items,
  totalBytes,
  runId,
}: {
  items: AssetImpact[];
  totalBytes: number;
  runId: string | null;
}) {
  const shared = items.filter((item) => otherRuns(item, runId) > 0);
  const sharedLine = (item: AssetImpact) =>
    runId
      ? `also saved by ${plural(otherRuns(item, runId), 'other run')}`
      : `used by ${plural(item.run_count, 'run')}`;
  const named = items.filter((item) => item.flows.length > 0);
  const repointed = items.filter((item) => item.load_by_name !== 'unchanged');
  const flowNames = [...new Set(named.flatMap((item) => item.flows.map((flow) => flow.name)))];

  return (
    <div className="flex flex-col gap-3 text-sm text-ink-2" data-testid="delete-impact">
      <p>
        {items.length === 1 ? '1 file' : `${items.length} files`}, {formatBytes(totalBytes)}.
      </p>
      {shared.length > 0 && (
        <Notice tone="warn" title="Other runs use these files">
          {shared.map((item) => (
            <span key={item.asset_id} className="block">
              {item.name} — {sharedLine(item)}
            </span>
          ))}
        </Notice>
      )}
      {flowNames.length > 0 && (
        <Notice tone="warn" title="Workflows load these files">
          {/* Only a literal name or id is found; an expression can name a file too. */}
          At least {plural(flowNames.length, 'workflow')} name{flowNames.length === 1 ? 's' : ''}{' '}
          one in a Load Asset step: {flowNames.join(', ')}.
        </Notice>
      )}
      {repointed.length > 0 && (
        <Notice tone="warn" title="Load Asset by name will change">
          {repointed.map((item) => (
            <span key={item.asset_id} className="block">
              “{item.name}”{' '}
              {item.load_by_name === 'repoints'
                ? 'will load an older file with the same name.'
                : 'will no longer find a file.'}
            </span>
          ))}
        </Notice>
      )}
    </div>
  );
}

/** Runs other than the one being deleted from that saved this file. With no
 *  run given (an upload, or a library selection) a file used by more than one
 *  run is worth saying; one run is just where it came from. */
function otherRuns(item: AssetImpact, runId: string | null): number {
  if (!runId) return item.run_count > 1 ? item.run_count : 0;
  return item.run_count - (item.run_ids.includes(runId) ? 1 : 0);
}

function plural(count: number, noun: string): string {
  return `${count} ${noun}${count === 1 ? '' : 's'}`;
}

/**
 * The Assets page's Trash tab. Deleting an asset moves it here; it can
 * be restored until the daily purge deletes it for good `purge_after_days`
 * after it was trashed. Trashed files still count toward the workspace's
 * storage — "Empty trash" is how to get the space back now.
 *
 * Retention sits here too, above the list: it is the setting that fills
 * the trash on a schedule, so it lives where its results land. Off by default;
 * only run outputs are ever moved, never uploads or `keep`-tagged files.
 * Changing it is an admin's call; everyone sees what it is set to.
 */

import { keepPreviousData, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { RotateCcw, Trash2 } from 'lucide-react';
import { useState } from 'react';

import {
  Button,
  ConfirmDialog,
  EmptyState,
  Label,
  Pagination,
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
  Table,
  TableFrame,
  TableSkeleton,
  Td,
  TdTitle,
  Th,
  Tr,
  useToast,
  TdDate,
} from '../../components/ui';
import {
  assetKindLabel,
  deleteAsset,
  emptyTrash,
  formatBytes,
  getRetention,
  listTrash,
  restoreAsset,
  setRetention,
  type Asset,
} from '../../lib/api/assets';
import { DeletesIn } from '../../components/assets/DeletesIn';
import { clampPage, pageCountOf } from '../../lib/ui/pagination';
import { useCan } from '../../lib/session';

const PAGE_SIZE = 50;

const RETENTION_CHOICES = [30, 60, 90, 180, 365];

/** Output retention: a choice, what it would move right now, and Save. */
function RetentionPanel() {
  const queryClient = useQueryClient();
  const { toast } = useToast();
  const canAdmin = useCan('write:settings'); // the retention route
  const current = useQuery({ queryKey: ['asset-retention'], queryFn: () => getRetention() });
  const [draft, setDraft] = useState<number | null | undefined>(undefined);
  const chosen = draft === undefined ? (current.data?.retention_days ?? null) : draft;
  const preview = useQuery({
    queryKey: ['asset-retention', chosen],
    queryFn: () => getRetention(chosen ?? undefined),
    enabled: chosen !== null,
    placeholderData: keepPreviousData,
  });
  const save = useMutation({
    mutationFn: () => setRetention(chosen),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ['asset-retention'] });
      setDraft(undefined);
      toast(chosen ? `Retention set to ${chosen} days.` : 'Retention turned off.', 'success');
    },
    onError: () => toast('Could not save retention.', 'error'),
  });

  if (!current.data) return null;
  const dirty = chosen !== (current.data.retention_days ?? null);
  const p = chosen !== null ? preview.data?.preview : null;
  return (
    <section
      aria-label="Retention"
      className="mt-6 flex flex-col gap-2 rounded border border-line bg-surface p-4"
    >
      <div className="flex flex-wrap items-center gap-3">
        <Label htmlFor="asset-retention">Move unused workflow outputs to the trash</Label>
        <Select
          value={chosen === null ? 'never' : String(chosen)}
          onValueChange={(value) => setDraft(value === 'never' ? null : Number(value))}
          disabled={!canAdmin}
        >
          <SelectTrigger id="asset-retention" className="w-52">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="never">Never</SelectItem>
            {[...new Set([...RETENTION_CHOICES, ...(chosen ? [chosen] : [])])]
              .sort((a, b) => a - b)
              .map((days) => (
                <SelectItem key={days} value={String(days)}>
                  After {days} days unused
                </SelectItem>
              ))}
          </SelectContent>
        </Select>
        {canAdmin && dirty && (
          <Button size="sm" onClick={() => save.mutate()} disabled={save.isPending}>
            Save
          </Button>
        )}
      </div>
      <p className="text-xs text-ink-3">
        Uploads and files tagged #{current.data.keep_tag} are never moved.
        {p &&
          ` Right now this would move ${p.outputs === 1 ? '1 output' : `${p.outputs} outputs`} (${p.files === 1 ? '1 file' : `${p.files} files`}, ${formatBytes(p.bytes)}) to the trash.`}
        {!canAdmin && ' Only an admin can change this.'}
      </p>
    </section>
  );
}

export function AssetTrash({ canWrite }: { canWrite: boolean }) {
  const queryClient = useQueryClient();
  const { toast } = useToast();
  const [offset, setOffset] = useState(0);
  const [emptying, setEmptying] = useState(false);
  const [purging, setPurging] = useState<Asset | null>(null);

  const trash = useQuery({
    queryKey: ['asset-trash', offset],
    queryFn: () => listTrash({ limit: PAGE_SIZE, offset }),
    placeholderData: keepPreviousData,
  });

  const refresh = () => {
    void queryClient.invalidateQueries({ queryKey: ['asset-trash'] });
    void queryClient.invalidateQueries({ queryKey: ['assets'] });
    void queryClient.invalidateQueries({ queryKey: ['asset-groups'] });
    void queryClient.invalidateQueries({ queryKey: ['asset-facets'] });
  };

  const restore = useMutation({
    mutationFn: (asset: Asset) => restoreAsset(asset.id),
    onSuccess: (asset) => {
      refresh();
      toast(`Restored “${asset.name}”.`, 'success');
    },
    onError: () => toast('Could not restore this file.', 'error'),
  });

  const purge = useMutation({
    mutationFn: (asset: Asset) => deleteAsset(asset.id, { permanent: true }),
    onSuccess: () => {
      refresh();
      setPurging(null);
      toast('Deleted for good.', 'success');
    },
    onError: () => toast('Could not delete this file.', 'error'),
  });

  const empty = useMutation({
    mutationFn: emptyTrash,
    onSuccess: ({ purged }) => {
      refresh();
      setEmptying(false);
      setOffset(0);
      toast(purged === 1 ? '1 file deleted for good.' : `${purged} files deleted for good.`, 'success');
    },
    onError: () => toast('Could not empty the trash.', 'error'),
  });

  if (trash.isLoading) return <TableSkeleton className="mt-6" rows={4} columns={4} />;
  if (trash.isError) {
    return (
      <p className="mt-6 text-sm text-danger-ink">Couldn’t load the trash — refresh to try again.</p>
    );
  }
  const data = trash.data;
  if (!data || data.total_files === 0) {
    return (
      <>
        <RetentionPanel />
        <EmptyState
          className="mt-6"
          title="The trash is empty."
          detail="Deleted files land here, and can be restored for 30 days."
        />
      </>
    );
  }

  const pageCount = pageCountOf(data.total_files, PAGE_SIZE);
  const page = clampPage(Math.floor(offset / PAGE_SIZE) + 1, pageCount);

  return (
    <>
      <RetentionPanel />
      <div className="mt-6 flex flex-wrap items-center gap-3">
        <p className="text-sm text-ink-2">
          {data.total_files === 1 ? '1 file' : `${data.total_files} files`},{' '}
          {formatBytes(data.total_bytes)} — still counted toward your storage. Files are deleted
          for good {data.purge_after_days} days after they were deleted.
        </p>
        {canWrite && (
          <Button
            className="ml-auto"
            variant="danger"
            size="sm"
            icon={<Trash2 className="h-4 w-4" aria-hidden />}
            onClick={() => setEmptying(true)}
          >
            Empty trash
          </Button>
        )}
      </div>

      <TableFrame className="mt-4" label="Trash">
        <Table>
          <thead>
            <Tr>
              <Th>Name</Th>
              <Th fit>Kind</Th>
              <Th fit numeric>Size</Th>
              <Th fit>Deleted</Th>
              <Th fit>Deleted for good</Th>
              {canWrite && <Th fit>
                <span className="sr-only">Actions</span>
              </Th>}
            </Tr>
          </thead>
          <tbody>
            {data.items.map((asset) => (
              <Tr key={asset.id}>
                <TdTitle className="max-w-[18rem] truncate" title={asset.name}>
                  {asset.name}
                </TdTitle>
                <Td fit className="text-ink-2">{assetKindLabel(asset.kind)}</Td>
                <Td fit numeric className="text-ink-2">
                  {formatBytes(asset.size_bytes)}
                </Td>
                <TdDate iso={asset.deleted_at} />
                <Td fit>
                  <DeletesIn at={asset.deletes_at} />
                </Td>
                {canWrite && (
                  <Td fit>
                    <div className="flex justify-end gap-2">
                      <Button
                        variant="secondary"
                        size="sm"
                        icon={<RotateCcw className="h-4 w-4" aria-hidden />}
                        onClick={() => restore.mutate(asset)}
                        disabled={restore.isPending}
                        aria-label={`Restore ${asset.name}`}
                      >
                        Restore
                      </Button>
                      <Button
                        variant="ghost"
                        size="sm"
                        onClick={() => setPurging(asset)}
                        aria-label={`Delete ${asset.name} permanently`}
                      >
                        Delete permanently
                      </Button>
                    </div>
                  </Td>
                )}
              </Tr>
            ))}
          </tbody>
        </Table>
      </TableFrame>
      {pageCount > 1 && (
        <div className="mt-4 overflow-hidden rounded border border-line bg-surface">
          <Pagination
            page={page}
            pageCount={pageCount}
            onPageChange={(next) => setOffset((next - 1) * PAGE_SIZE)}
            total={data.total_files}
            pageSize={PAGE_SIZE}
          />
        </div>
      )}

      <ConfirmDialog
        isOpen={emptying}
        onClose={() => setEmptying(false)}
        onConfirm={() => empty.mutate()}
        title="Empty the trash?"
        description={`${data.total_files === 1 ? '1 file' : `${data.total_files} files`} (${formatBytes(data.total_bytes)}) will be deleted for good. This cannot be undone.`}
        confirmLabel="Empty trash"
        danger
        isConfirming={empty.isPending}
      />
      <ConfirmDialog
        isOpen={purging !== null}
        onClose={() => setPurging(null)}
        onConfirm={() => purging && purge.mutate(purging)}
        title={purging ? `Delete “${purging.name}” permanently?` : 'Delete permanently?'}
        description="The file is deleted for good. This cannot be undone."
        confirmLabel="Delete permanently"
        danger
        isConfirming={purge.isPending}
      />
    </>
  );
}

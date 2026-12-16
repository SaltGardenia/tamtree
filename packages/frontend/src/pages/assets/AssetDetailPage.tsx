/**
 * /assets/:id — one asset, on its own page.
 *
 * It was a 22rem `<aside>` pinned beside the grid: the preview, the metadata,
 * the name and tags fields, the provenance link, Download, Copy reference and
 * Delete, all in a column narrower than the form it contained. A video played
 * at 350px wide beside a grid of thumbnails; the tags field wrapped after four
 * characters; and none of it had a URL, so "look at this asset" was not
 * something anyone could send.
 *
 * The panel's two jobs split the way the benchmark splits them: what you change
 * (name, tags) is the left column, and what you learn (kind, type, size, where
 * it came from, its reference) is the read-only rail. The preview gets the full
 * editor track, which is the point of moving it.
 *
 * Viewer role is read-only — the UI never offers an action the authz matrix
 * would reject, so a viewer gets the preview, the facts and Download,
 * and no fields, no Save and no Delete.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Download, Images, Link2, MoreHorizontal, Tags, Trash2 } from 'lucide-react';
import { useState } from 'react';
import { useNavigate, useParams } from 'react-router';

import {
  Button,
  DETAIL_COLUMN,
  DETAIL_GRID,
  DETAIL_PAGE_FRAME_STICKY,
  DETAIL_PAGE_WRAPPER,
  DETAIL_RAIL_SCROLLING,
  EmptyState,
  Field,
  IdentityTile,
  Input,
  Menu,
  MenuContent,
  MenuItem,
  MenuTrigger,
  MetaBar,
  PageHeader,
  Section,
  Skeleton,
  StickyActionBar,
  Tooltip,
  TagList,
  buttonClass,
  useToast,
} from '../../components/ui';
import { DeletesIn } from '../../components/assets/DeletesIn';
import { AssetPreview } from '../../components/assets/AssetPreview';
import { DeleteAssetsDialog } from '../../components/assets/DeleteAssetsDialog';
import { useLeaveGuard, usePageHeader } from '../../layouts/AppShell';
import {
  assetContentUrl,
  assetKindLabel,
  assetSourceLabel,
  assetTags,
  KNOWLEDGE_FOLDER,
  formatBytes,
  getAsset,
  updateAsset,
  type Asset,
} from '../../lib/api/assets';
import { useCan } from '../../lib/session';
import { AssetRail } from './AssetRail';

const tagsOf = (asset: Asset) => assetTags(asset).join(', ');

export function AssetDetailPage() {
  const { id = '' } = useParams();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const { toast } = useToast();
  const canWrite = useCan('write:assets');

  /* Its own request, not a find() over the listing: `/api/assets/{id}` exists,
     and the listing is paged and filtered — a deep link to page four's asset
     would have found nothing in a cache holding page one. */
  const asset = useQuery({ queryKey: ['asset', id], queryFn: () => getAsset(id), retry: false });

  const [name, setName] = useState('');
  const [tags, setTags] = useState('');
  const [folder, setFolder] = useState('');
  const [seededId, setSeededId] = useState<string | null>(null);
  /* Seeded during render rather than in an effect, which would leave one frame
     where the record has arrived and the form has not. */
  if (asset.data && seededId !== asset.data.id) {
    setSeededId(asset.data.id);
    setName(asset.data.name);
    setTags(tagsOf(asset.data));
    setFolder(asset.data.folder ?? '');
  }

  const [copied, setCopied] = useState(false);
  const [confirmingDelete, setConfirmingDelete] = useState(false);

  const invalidate = () => {
    void queryClient.invalidateQueries({ queryKey: ['assets'] });
    void queryClient.invalidateQueries({ queryKey: ['asset', id] });
  };

  const save = useMutation({
    mutationFn: () => {
      const current = asset.data;
      if (!current) throw new Error('Nothing to save.');
      const tagList = tags
        .split(',')
        .map((tag) => tag.trim())
        .filter(Boolean);
      const nextFolder = folder.trim() || null;
      return updateAsset(current.id, {
        name: name.trim() || current.name,
        metadata: { ...current.metadata, tags: tagList },
        // Sent only when it moved — moving out of `knowledge` keeps the file.
        ...(nextFolder !== (current.folder ?? null) ? { folder: nextFolder } : {}),
      });
    },
    onSuccess: () => {
      invalidate();
      void queryClient.invalidateQueries({ queryKey: ['asset-folders'] });
      toast('Saved.', 'success');
    },
    onError: (error) =>
      toast(
        error instanceof Error && /knowledge folder/.test(error.message)
          ? 'Files can’t be moved into the knowledge folder.'
          : 'Could not save this asset.',
        'error',
      ),
  });

  const copyReference = async () => {
    try {
      await navigator.clipboard?.writeText(id);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1500);
    } catch {
      // clipboard unavailable — no-op
    }
  };

  const record = asset.data ?? null;
  /* Trimmed on both sides: the rename trims on save, so a stored name carrying
     stray whitespace must not read as an unsaved edit on arrival. */
  const dirty =
    record !== null &&
    canWrite &&
    (name.trim() !== record.name.trim() ||
      tags !== tagsOf(record) ||
      folder.trim() !== (record.folder ?? ''));

  usePageHeader({ title: 'Asset', icon: Images, back: '/assets' });
  const guardLeave = dirty
    ? (event: React.MouseEvent) => {
        if (!window.confirm('Discard your changes?')) event.preventDefault();
      }
    : null;
  useLeaveGuard(guardLeave);

  if (asset.isLoading) return <AssetDetailSkeleton />;

  if (asset.isError || !record) {
    return (
      <div className={DETAIL_PAGE_FRAME_STICKY}>
        <div className={DETAIL_PAGE_WRAPPER}>
          <EmptyState
            title="This asset no longer exists."
            detail="It may have been deleted, or the link may be wrong."
            action={
              <Button className="mt-4" variant="secondary" onClick={() => navigate('/assets')}>
                Back to assets
              </Button>
            }
          />
        </div>
      </div>
    );
  }

  return (
    <div className={DETAIL_PAGE_FRAME_STICKY}>
      <div className={DETAIL_PAGE_WRAPPER}>
        <PageHeader
          sticky
          back={{ to: '/assets', label: 'Assets', onClick: guardLeave ?? undefined }}
          eyebrow={
            <MetaBar
              items={[
                assetKindLabel(record.kind),
                formatBytes(record.size_bytes),
                assetSourceLabel(record.source),
                // Where it is filed, and when it goes on its own.
                record.folder ? `In ${record.folder}` : null,
                record.deletes_at ? <DeletesIn key="deletes" at={record.deletes_at} /> : null,
              ]}
            />
          }
          title={
            <span className="flex items-center gap-3">
              <IdentityTile id={record.id} label={record.name} />
              {record.name}
            </span>
          }
          actions={
            <>
              {/* A real navigation, so the browser's own download machinery
                  handles it — `Content-Disposition` does the rest. */}
              <a href={assetContentUrl(record.id)} className={buttonClass({ variant: 'secondary' })}>
                <Download className="h-4 w-4" aria-hidden />
                Download
              </a>
              <Button
                variant="secondary"
                icon={<Link2 className="h-4 w-4" aria-hidden />}
                onClick={() => void copyReference()}
              >
                {copied ? 'Copied ✓' : 'Copy reference'}
              </Button>
              {canWrite && (
                <>
                  <Menu>
                    <Tooltip content={`More actions for ${record.name}`}>
                      <MenuTrigger asChild>
                        <Button
                          variant="icon"
                          aria-label={`More actions for ${record.name}`}
                          icon={<MoreHorizontal size={15} aria-hidden />}
                        />
                      </MenuTrigger>
                    </Tooltip>
                    <MenuContent align="end">
                      <MenuItem
                        danger
                        icon={<Trash2 className="h-4 w-4" aria-hidden />}
                        onSelect={() => setConfirmingDelete(true)}
                      >
                        Delete asset
                      </MenuItem>
                    </MenuContent>
                  </Menu>
                  <Button disabled={!dirty || save.isPending} onClick={() => save.mutate()}>
                    {save.isPending ? 'Saving…' : 'Save changes'}
                  </Button>
                </>
              )}
            </>
          }
        />

        <div className={DETAIL_GRID}>
          <div className={DETAIL_COLUMN}>
            <Section
              density="page"
              icon={Images}
              title="Preview"
              description="The file itself, served from the attachment endpoint — the same bytes a workflow gets when it references this asset."
            >
              <div className="flex min-h-[16rem] items-center justify-center overflow-hidden rounded-b bg-surface-2 p-4">
                <AssetPreview asset={record} />
              </div>
            </Section>

            {canWrite ? (
              <Section
                density="page"
                icon={Tags}
                title="Details"
                description="What this file is called in the library, the tags you filter it by, and the folder it sits in. None of these changes the file itself."
              >
                <div className="flex flex-col gap-4 p-5">
                  <Field
                    htmlFor="asset-name"
                    label="Name"
                    hint="Shown wherever this asset appears. The original filename is kept regardless."
                  >
                    {(field) => (
                      <Input
                        {...field}
                        value={name}
                        onChange={(event) => setName(event.target.value)}
                      />
                    )}
                  </Field>
                  <Field
                    htmlFor="asset-tags"
                    label="Tags"
                    hint="Comma-separated. The Assets filters match on all of them at once."
                  >
                    {(field) => (
                      <Input
                        {...field}
                        placeholder="e.g. brand, hero"
                        value={tags}
                        onChange={(event) => setTags(event.target.value)}
                      />
                    )}
                  </Field>
                  <Field
                    htmlFor="asset-folder"
                    label="Folder"
                    hint={
                      record.folder === KNOWLEDGE_FOLDER
                        ? 'Uploaded for a knowledge base, so it is deleted 24 hours after upload. Move it to another folder, or clear this to keep it at the top level.'
                        : 'Leave empty to keep it at the top of the library. A new name makes a new folder.'
                    }
                  >
                    {(field) => (
                      <Input
                        {...field}
                        placeholder="e.g. Brand kit"
                        maxLength={64}
                        value={folder}
                        onChange={(event) => setFolder(event.target.value)}
                      />
                    )}
                  </Field>
                </div>
              </Section>
            ) : (
              assetTags(record).length > 0 && (
                <Section density="page" icon={Tags} title="Tags">
                  <div className="p-5">
                    <TagList tags={assetTags(record)} />
                  </div>
                </Section>
              )
            )}
          </div>

          <div className={DETAIL_RAIL_SCROLLING}>
            <AssetRail asset={record} />
          </div>
        </div>
      </div>

      <StickyActionBar
        visible={dirty}
        left={<span>You have unsaved changes.</span>}
        actions={
          <Button
            variant="ghost"
            onClick={() => {
              setName(record.name);
              setTags(tagsOf(record));
            }}
          >
            Discard
          </Button>
        }
      />

      <DeleteAssetsDialog
        isOpen={confirmingDelete}
        onClose={() => setConfirmingDelete(false)}
        ids={[record.id]}
        subject={`“${record.name}”`}
        runId={record.created_by_run_id}
        onDeleted={() => navigate('/assets', { replace: true })}
      />
    </div>
  );
}

function AssetDetailSkeleton() {
  return (
    <div className={DETAIL_PAGE_FRAME_STICKY}>
      <div className={DETAIL_PAGE_WRAPPER}>
        <Skeleton className="h-9 w-64" />
        <div className={DETAIL_GRID}>
          <div className={DETAIL_COLUMN}>
            <Skeleton className="h-72 w-full" />
            <Skeleton className="h-40 w-full" />
          </div>
          <div className={DETAIL_RAIL_SCROLLING}>
            <Skeleton className="h-40 w-full" />
            <Skeleton className="h-24 w-full" />
            <Skeleton className="h-20 w-full" />
          </div>
        </div>
      </div>
    </div>
  );
}

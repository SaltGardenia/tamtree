/**
 * /assets/outputs/:runId — one output: every file a run saved, together.
 *
 * The library's card for a run opens here. The hero plays the file the output
 * is mainly about (its video, else audio, else an image); the files below are
 * the sidecars that came with it — subtitles, transcript, manifest, stills —
 * each opening its own `/assets/:id` record. Renaming stays on the single
 * asset; an editor can delete the whole output here — every file in
 * it goes to the trash together, after the impact check.
 */

import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Download, Files, Images, PlayCircle, Trash2 } from 'lucide-react';
import { Link, useNavigate, useParams } from 'react-router';

import {
  Badge,
  Button,
  buttonClass,
  DETAIL_COLUMN,
  DETAIL_GRID,
  DETAIL_PAGE_FRAME,
  DETAIL_PAGE_WRAPPER,
  DETAIL_RAIL_SCROLLING,
  EmptyState,
  IdentityTile,
  MetaBar,
  PageHeader,
  RailEmpty,
  RailStat,
  RailWidget,
  Row,
  RowList,
  Section,
  Skeleton,
  Timestamp,
} from '../../components/ui';
import { AssetPreview } from '../../components/assets/AssetPreview';
import { DeleteAssetsDialog } from '../../components/assets/DeleteAssetsDialog';
import { usePageHeader } from '../../layouts/AppShell';
import { contentsSummary, fileBadge, outputTitle, primaryAsset } from '../../lib/assets/asset-groups';
import { assetContentUrl, assetKindLabel, formatBytes, listAssets } from '../../lib/api/assets';
import { getRun } from '../../lib/api/flows';
import { useCan } from '../../lib/session';

export function AssetOutputPage() {
  const { runId = '' } = useParams();
  const navigate = useNavigate();
  usePageHeader({ title: 'Output', icon: Images, back: '/assets' });
  const canWrite = useCan('write:assets');
  const [deleting, setDeleting] = useState(false);

  const files = useQuery({
    queryKey: ['assets', { run_id: runId }],
    queryFn: () => listAssets({ run_id: runId, limit: 500 }),
    enabled: runId !== '',
  });
  // Enrichment only: the workflow's name. A run this viewer cannot read, or
  // one since deleted, leaves the files perfectly usable.
  const run = useQuery({
    queryKey: ['run', runId],
    queryFn: () => getRun(runId),
    enabled: runId !== '',
    retry: false,
  });

  if (files.isLoading) return <OutputSkeleton />;

  const items = [...(files.data?.items ?? [])].sort((a, b) => a.name.localeCompare(b.name));
  if (files.isError || items.length === 0) {
    return (
      <div className={DETAIL_PAGE_FRAME}>
        <div className={DETAIL_PAGE_WRAPPER}>
          <EmptyState
            title="This output has no files."
            detail="They may have been deleted, or the link may be wrong."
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

  const flowName = run.data?.flow_name ?? null;
  const title = outputTitle(items, flowName);
  const primary = primaryAsset(items) ?? items[0];
  const sidecars = items.filter((item) => item.id !== primary.id);
  const totalBytes = items.reduce((sum, item) => sum + item.size_bytes, 0);
  const newest = items.reduce(
    (latest, item) => (item.created_at > latest ? item.created_at : latest),
    items[0].created_at,
  );

  return (
    <div className={DETAIL_PAGE_FRAME}>
      <div className={DETAIL_PAGE_WRAPPER}>
        <PageHeader
          sticky
          back={{ to: '/assets', label: 'Assets' }}
          eyebrow={
            <MetaBar
              items={[
                ...(flowName ? [flowName] : []),
                `${items.length} files`,
                formatBytes(totalBytes),
                <Timestamp key="newest" iso={newest} format="relative" />,
              ]}
            />
          }
          title={
            <span className="flex items-center gap-3">
              <IdentityTile id={runId} label={title} />
              {title}
            </span>
          }
          actions={
            <>
              {canWrite && (
                <Button variant="secondary" onClick={() => setDeleting(true)}>
                  <Trash2 className="h-4 w-4" aria-hidden />
                  Delete output
                </Button>
              )}
              <Link to={`/runs/${runId}`} className={buttonClass({ variant: 'secondary' })}>
                <PlayCircle className="h-4 w-4" aria-hidden />
                Open the run
              </Link>
              {/* A real navigation, so `Content-Disposition` downloads it. */}
              <a href={assetContentUrl(primary.id)} className={buttonClass({ variant: 'primary' })}>
                <Download className="h-4 w-4" aria-hidden />
                Download {fileBadge(primary.name) ?? 'file'}
              </a>
            </>
          }
        />

        <div className={DETAIL_GRID}>
          <div className={DETAIL_COLUMN}>
            <Section
              density="page"
              icon={Images}
              title={primary.name}
              description="The file this output is mainly about. Open it to rename, tag or delete it."
            >
              <div className="flex min-h-[16rem] items-center justify-center overflow-hidden rounded-b bg-surface-2 p-4">
                <AssetPreview asset={primary} />
              </div>
            </Section>

            {sidecars.length > 0 && (
              <Section
                density="page"
                icon={Files}
                title="Saved with it"
                count={<>· {sidecars.length}</>}
                description="The other files this run saved. Each one is its own asset a workflow can load by id."
              >
                <RowList>
                  {sidecars.map((item) => (
                    <Row
                      key={item.id}
                      icon={
                        <span className="flex h-10 w-14 shrink-0 items-center justify-center overflow-hidden rounded-sm bg-surface-2">
                          <AssetPreview asset={item} variant="icon" />
                        </span>
                      }
                      title={
                        <Link to={`/assets/${item.id}`} className="hover:underline" title={item.name}>
                          {item.name}
                        </Link>
                      }
                      meta={`${assetKindLabel(item.kind)} · ${formatBytes(item.size_bytes)}`}
                      badge={
                        fileBadge(item.name) && (
                          <Badge tone="neutral">{fileBadge(item.name)}</Badge>
                        )
                      }
                      actions={
                        <a
                          href={assetContentUrl(item.id)}
                          className={buttonClass({ variant: 'icon' })}
                          aria-label={`Download ${item.name}`}
                        >
                          <Download className="h-4 w-4" aria-hidden />
                        </a>
                      }
                    />
                  ))}
                </RowList>
              </Section>
            )}
          </div>

          <div className={DETAIL_RAIL_SCROLLING}>
            <RailWidget icon={Files} label="Contents">
              {contentsSummary(items).map((entry) => (
                <RailStat
                  key={entry.role}
                  label={entry.label.charAt(0).toUpperCase() + entry.label.slice(1)}
                  value={<span className="tabular-nums">{entry.count}</span>}
                />
              ))}
              <RailStat
                label="Total size"
                value={<span className="tabular-nums">{formatBytes(totalBytes)}</span>}
              />
            </RailWidget>
            <RailWidget icon={PlayCircle} label="Where it came from">
              {flowName ? (
                <RailStat label="Workflow" value={flowName} />
              ) : (
                <RailEmpty>The workflow’s name isn’t available</RailEmpty>
              )}
              <RailStat label="Saved" value={<Timestamp iso={newest} />} />
              <RailStat
                label="Run"
                value={
                  <Link to={`/runs/${runId}`} className="text-brand-ink hover:underline">
                    Open the run →
                  </Link>
                }
              />
            </RailWidget>
          </div>
        </div>
      </div>
      {deleting && (
        <DeleteAssetsDialog
          isOpen
          onClose={() => setDeleting(false)}
          ids={items.map((item) => item.id)}
          subject="this output"
          runId={runId}
          onDeleted={() => navigate('/assets', { replace: true })}
        />
      )}
    </div>
  );
}

function OutputSkeleton() {
  return (
    <div className={DETAIL_PAGE_FRAME}>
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
          </div>
        </div>
      </div>
    </div>
  );
}

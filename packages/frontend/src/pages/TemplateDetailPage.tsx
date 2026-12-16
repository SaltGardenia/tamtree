/**
 * /templates/:source/:name — one catalog entry on its own page (catalog
 * spec). `TemplateCard`'s `to` has pointed here since; this is
 * the route landing it. Read-only by construction: nothing on a catalog entry
 * is owned by this workspace until it is installed, so there is no form, no
 * Save, no delete — the one action is Install, reusing the same `ImportWizard`
 * the card's pinned button opens.
 *
 * The readme renders through `ReadmeMarkdown`, which maps a closed
 * markdown AST onto React elements and builds no markup string — so this page
 * gained rendered structure without the app gaining a
 * `dangerouslySetInnerHTML` call. See `lib/ui/readme-markdown.ts` for why that is
 * the shape rather than a sanitiser.
 */

import { useQuery, useQueryClient } from '@tanstack/react-query';
import { Download, FileText, LayoutTemplate, ScrollText } from 'lucide-react';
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
  IdentityTile,
  MetaBar,
  PageHeader,
  Section,
  Skeleton,
  StatusDot,
  TagList,
} from '../components/ui';
import { ImportWizard } from '../components/templates/ImportWizard';
import { ReadmeMarkdown } from '../components/templates/ReadmeMarkdown';
import { TemplateCover } from '../components/TemplateCover';
import { usePageHeader } from '../layouts/AppShell';
import {
  categoryLabel,
  publisherLine,
  readinessLabel,
  readinessLine,
  readinessTone,
  tierBadgeLabel,
} from '../lib/templates/template-card';
import { getCatalogEntry, installSourceFor, comesWithTests, type TemplateSource } from '../lib/api/templates';
import { TemplateRail } from './TemplateRail';

/**
 * The community caution — **a single calm line**, directly under the
 * publisher line.
 *
 * Deliberately not a red banner: the spec says so in as many words, and the reason
 * is that a banner on every community entry teaches people to skip banners,
 * including the ones that matter. The line's job is to be read once, so it
 * states what is true (anyone can publish; we have not reviewed it), then what
 * already protects the reader (drafts, triggers off, skills scanned), then the
 * one thing only they can do (read *What you'll get*).
 */
function CommunityCaution({ trust }: { trust: string }) {
  if (trust !== 'community') return null;
  return (
    <p className="mt-3 rounded border border-line bg-nested px-3.5 py-2.5 text-sm text-ink-2">
      <span className="font-semibold text-ink">Community template.</span> Anyone can publish here.
      Tamtree hasn’t reviewed it. It installs as drafts with its triggers off, and any skills
      inside are scanned before they can be used — but read <em>What you’ll get</em> before you
      publish anything.
    </p>
  );
}

export function TemplateDetailPage() {
  const { source = '', name = '' } = useParams();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const [installSource, setInstallSource] = useState<TemplateSource | null>(null);

  const entry = useQuery({
    queryKey: ['template', source, name],
    queryFn: () => getCatalogEntry(source, name),
    retry: false,
  });

  usePageHeader({ title: 'Template', icon: LayoutTemplate, back: '/templates' });

  if (entry.isLoading) return <TemplateDetailSkeleton />;

  const record = entry.data ?? null;
  if (entry.isError || !record) {
    return (
      <div className={DETAIL_PAGE_FRAME_STICKY}>
        <div className={DETAIL_PAGE_WRAPPER}>
          <EmptyState
            title="This template no longer exists."
            detail="It may have been removed from the catalog, or the link may be wrong."
            action={
              <Button className="mt-4" variant="secondary" onClick={() => navigate('/templates')}>
                Back to templates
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
          back={{ to: '/templates', label: 'Templates' }}
          eyebrow={
            <MetaBar
              items={[
                <StatusDot
                  key="readiness"
                  tone={readinessTone(record.readiness)}
                  label={readinessLabel(record.readiness)}
                />,
                tierBadgeLabel(record),
                categoryLabel(record.category),
                `v${record.version}`,
                /* The hero line: publisher, then the stat with its age. Both
                   come out of `lib/templates/template-card`, where the label and
                   suppression rules are enforced once. `MetaBar` drops the
                   falsy entries, so a bundled template's line simply ends. */
                publisherLine(record),
                /* 7.3: the workflow arrives with its test cases, ready in the
                   editor's Test with. */
                comesWithTests(record.resources) && 'Comes with tests',
              ].filter(Boolean)}
            />
          }
          title={
            <span className="flex items-center gap-3">
              <IdentityTile id={record.id} label={record.title} />
              {record.title}
            </span>
          }
          lede={
            record.summary ||
            record.description || <span className="text-ink-3 italic">No description yet</span>
          }
          actions={
            /* On a `blocked` readiness the CTA is disabled with the reason
               directly beneath — never a dead button with no explanation. The
               reason is already rendered by the rail's Readiness widget, which
               sits beside this on every screen wide enough to have a rail. */
            <Button
              icon={<Download className="h-4 w-4" aria-hidden />}
              disabled={record.readiness === 'blocked'}
              title={record.readiness === 'blocked' ? readinessLine(record) : undefined}
              /* The source depends on the tier — the bundled gallery, this
                 workspace's store, or the signed registry index. This page sent
                 every tier through `gallery` until now, which 404s on anything
                 the release image does not ship. */
              onClick={() => setInstallSource(installSourceFor(record))}
            >
              Install
            </Button>
          }
        />

        <CommunityCaution trust={record.trust} />

        <div className={DETAIL_GRID}>
          <div className={DETAIL_COLUMN}>
            <Section
              density="page"
              icon={LayoutTemplate}
              title="Preview"
              description="A schematic of what this template builds — every step it wires together, generated from the package itself."
            >
              <div className="overflow-hidden rounded-b bg-surface-2" style={{ height: 220 }}>
                <TemplateCover
                  entry={{
                    id: record.id,
                    name: record.name,
                    title: record.title,
                    category: record.category,
                    integrations: record.integrations,
                    shape: record.shape,
                  }}
                  width={760}
                  height={220}
                />
              </div>
            </Section>

            <Section
              density="page"
              icon={FileText}
              title="About"
              description="What this package does and what it connects to."
            >
              <div className="flex flex-col gap-4 p-5">
                <p className="text-sm text-ink-2">
                  {record.description || <span className="text-ink-3 italic">No description yet.</span>}
                </p>
                {record.integrations.length > 0 && (
                  <div>
                    <div className="mb-1.5 text-xs font-semibold tracking-[0.06em] text-ink-3 uppercase">
                      Integrations
                    </div>
                    <TagList tags={record.integrations} />
                  </div>
                )}
                {record.tags.length > 0 && (
                  <div>
                    <div className="mb-1.5 text-xs font-semibold tracking-[0.06em] text-ink-3 uppercase">Tags</div>
                    <TagList tags={record.tags} />
                  </div>
                )}
              </div>
            </Section>

            {record.readme && (
              <Section
                density="page"
                icon={ScrollText}
                title="Readme"
                description="The package's own notes, as the author wrote them."
              >
                <div className="max-h-[480px] overflow-y-auto p-5">
                  <ReadmeMarkdown source={record.readme} />
                </div>
              </Section>
            )}
          </div>

          <div className={DETAIL_RAIL_SCROLLING}>
            <TemplateRail entry={record} />
          </div>
        </div>
      </div>

      {installSource && (
        <ImportWizard
          source={installSource}
          onClose={() => setInstallSource(null)}
          onViewPackage={() => {
            setInstallSource(null);
            void queryClient.invalidateQueries({ queryKey: ['template-catalog'] });
            navigate('/templates');
          }}
        />
      )}
    </div>
  );
}

function TemplateDetailSkeleton() {
  return (
    <div className={DETAIL_PAGE_FRAME_STICKY}>
      <div className={DETAIL_PAGE_WRAPPER}>
        <Skeleton className="h-9 w-64" />
        <div className={DETAIL_GRID}>
          <div className={DETAIL_COLUMN}>
            <Skeleton className="h-56 w-full" />
            <Skeleton className="h-40 w-full" />
          </div>
          <div className={DETAIL_RAIL_SCROLLING}>
            <Skeleton className="h-40 w-full" />
            <Skeleton className="h-32 w-full" />
            <Skeleton className="h-24 w-full" />
          </div>
        </div>
      </div>
    </div>
  );
}

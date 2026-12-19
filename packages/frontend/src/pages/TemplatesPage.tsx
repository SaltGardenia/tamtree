/**
 * /templates — the template catalog + import wizard. The
 * page shell converged onto `.claude/skills/listing-page`'s benchmark shape
 * — `StatStrip` → `ListToolbar` (search, category + readiness filters)
 * → `Tabs` (tier) → `CardGrid` → `Pagination`. Import-from-file/URL
 * takes any package and runs the same wizard as a catalog install:
 * inspect (validation + security summary) → mapping (bind credential/model
 * slots to your own) → install as drafts.
 */

import { useQuery, useQueryClient } from '@tanstack/react-query';
import { ChevronDown } from 'lucide-react';
import { useEffect, useMemo, useState } from 'react';
import { Link } from 'react-router';

import {
  Button,
  CardGrid,
  EmptyState,
  EntityCardSkeleton,
  FilterBar,
  FilterChip,
  SortChip,
  LIST_PAGE_FRAME,
  ListToolbar,
  PageHeader,
  Notice,
  Pagination,
  Skeleton,
  StatStrip,
  StatTile,
  TabCount,
  Tabs,
  TabsList,
  TabsTrigger,
  TableSkeleton,
  Timestamp,
} from '../components/ui';
import { ImportSourceDialog } from '../components/templates/ImportSourceDialog';
import { ImportWizard } from '../components/templates/ImportWizard';
import { TemplateCard } from '../components/templates/TemplateCard';
import { TemplateUpdatesPanel } from '../components/templates/TemplateUpdatesPanel';
import { UnpublishTemplateDialog } from '../components/templates/UnpublishTemplateDialog';
import { useSession, useCan } from '../lib/session';
import { byKey, type SortDirection, type SortValue } from '../lib/ui/compare';
import { type ListStateSchema, useListState } from '../lib/ui/list-state';
import { clampPage, pageCountOf, pageSlice } from '../lib/ui/pagination';
import { categoryLabel, coarseAge, TIER_LABEL } from '../lib/templates/template-card';
import {
  getInstall,
  installSourceFor,
  listCatalog,
  listInstalls,
  type CatalogEntry,
  type CatalogFederation,
  type CatalogReadiness,
  type TemplateInstallResource,
  type TemplateInstallSummary,
  type TemplateSource,
} from '../lib/api/templates';

/* ---------- module constants ------------------------------------------- */

/** The fixed tab order. `all` is a view over the other four rather than
 *  a fifth `trust` value — no entry is ever labelled "all".
 *
 *   corrected the set: Wave A guessed at `community` + `registry`, and the
 *  four tiers actually derives are official / workspace / vendor /
 *  community. `vendor` and `community` are one federated fetch apart, not two
 *  different registries. */
const TIERS = ['all', 'official', 'workspace', 'vendor', 'community'] as const;

type Tier = (typeof TIERS)[number];

/** The two federated tabs, which share every structural empty state. */
const FEDERATED_TIERS: Tier[] = ['vendor', 'community'];

const ANY_CATEGORY = '';
const ANY_READINESS = '';
const ANY_INTEGRATION = '';

const READINESS_OPTIONS: { value: CatalogReadiness | ''; label: string }[] = [
  { value: ANY_READINESS, label: 'Any readiness' },
  { value: 'ready', label: 'Ready to install' },
  { value: 'needs-setup', label: 'Needs setup' },
  { value: 'blocked', label: 'Blocked' },
];

type SortKey = 'recommended' | 'name' | 'setup-time';

const SORT_OPTIONS: { value: SortKey; label: string; natural: SortDirection }[] = [
  { value: 'recommended', label: 'Recommended', natural: 'asc' },
  { value: 'name', label: 'Name', natural: 'asc' },
  { value: 'setup-time', label: 'Setup time', natural: 'asc' },
];

/** Everything about the list that a link should carry. `tab` is a tier, or
 *  `installed` for what you have imported. */
const LIST_SCHEMA: ListStateSchema<SortKey, 'category' | 'readiness' | 'integration' | 'tab'> = {
  sort: {
    keys: Object.fromEntries(SORT_OPTIONS.map((o) => [o.value, o.natural])) as Record<SortKey, SortDirection>,
    default: { key: 'recommended', direction: 'asc' },
  },
  filters: {
    category: { default: ANY_CATEGORY },
    readiness: { default: ANY_READINESS, values: READINESS_OPTIONS.map((o) => o.value) },
    integration: { default: ANY_INTEGRATION },
    tab: { default: 'all', values: [...TIERS, 'installed'] },
  },
};

const PAGE_SIZE = 12;
const LOADING_CARD_COUNT = 6;

const nf = new Intl.NumberFormat('en-US');

/* ---------- filter predicates: pure, so they stay testable -------------- */

/** `title`, `description`, `summary`, `tags`, `integrations` and the
 *  publisher's name. The publisher matters most on the tiers added later — "acme"
 *  should find everything Acme published, and before it found nothing. */
function matchesSearch(entry: CatalogEntry, needle: string): boolean {
  if (!needle) return true;
  const haystack = [
    entry.title,
    entry.description,
    entry.summary,
    entry.author.name,
    ...entry.tags,
    ...entry.integrations,
  ]
    .join(' ')
    .toLowerCase();
  return haystack.includes(needle);
}

/* ---------- the degraded states -------------------------------- */

/**
 * The one-line reason a structurally-empty tab carries.
 *
 * "Structurally" is the load-bearing word: a tab emptied by the *filters* is
 * not this — it gets the "no templates match" state with a way back, because
 * telling someone to publish a template when they have simply typed a word
 * that matches nothing would be nonsense. Returns `null` when the tab has a
 * real reason to be enabled.
 */
export function emptyTierReason(
  tier: Tier,
  federation: CatalogFederation,
  isAdmin: boolean,
): string | null {
  if (tier === 'workspace') {
    return 'Nobody here has published a template yet. Open any workflow and choose Publish as template to share it with your team.';
  }
  if (FEDERATED_TIERS.includes(tier) && !federation.enabled) {
    return isAdmin
      ? 'Turn on the community catalog in Settings to browse templates published by vendors and the community.'
      : 'Ask an owner or admin to turn on the community catalog in Settings.';
  }
  return null;
}

/**
 * The three federated notices, as one component so the copy lives in a
 * single place. Each is *inline* and scoped to the federated tabs — never a
 * full-page error, because the official and workspace tiers are still working
 * and a page-level failure would hide them.
 */
function FederationNotice({ federation }: { federation: CatalogFederation }) {
  if (!federation.enabled) return null;
  if (federation.state === 'unreachable') {
    return (
      <Notice
        className="mt-4"
        tone="warn"
        title="Can’t reach the community catalog right now."
      >
        Showing the templates on this instance.
      </Notice>
    );
  }
  if (federation.state === 'unverified') {
    /* A failed signature shows nothing from that index and says why.
       The second sentence is the one that matters to a reader who has just
       been told something failed a security check — it answers "did anything
       reach my workspace?" before they have to ask. */
    return (
      <Notice
        className="mt-4"
        tone="error"
        title="The community catalog didn’t pass its signature check, so we’re not showing it."
      >
        Nothing was installed.
      </Notice>
    );
  }
  return null;
}

/** The stale row: "Community catalog as of 2 days ago", in the tab strip.
 *  Rendered beside the tabs rather than as a notice — stale content is still
 *  content, and interrupting the page for it would overstate the problem. */
function StaleStamp({ federation }: { federation: CatalogFederation }) {
  if (!federation.enabled || federation.state !== 'stale' || federation.age_seconds === null) {
    return null;
  }
  const asOf = coarseAge(new Date(Date.now() - federation.age_seconds * 1000).toISOString());
  return (
    <span className="ml-auto self-center whitespace-nowrap pr-1 text-xs text-ink-3">
      Community catalog {asOf === 'just now' ? 'just refreshed' : `as of ${asOf}`}
    </span>
  );
}

/* ---------- zone 4: stat strip ------------------------------------------ */

function TemplatesStatStrip({
  items,
  installedCount,
  installedPackages,
}: {
  items: CatalogEntry[] | undefined;
  /** Import events (`/templates/installs` rows). */
  installedCount: number | undefined;
  /** Distinct packages among them. */
  installedPackages: number | undefined;
}) {
  if (!items) {
    return (
      <>
        {Array.from({ length: 4 }, (_, i) => (
          <div key={i} className="flex flex-col rounded border border-line bg-surface px-4 py-3.5">
            <Skeleton className="h-3 w-24" />
            <Skeleton className="mt-2 h-6 w-12" />
          </div>
        ))}
      </>
    );
  }
  const ready = items.filter((e) => e.readiness === 'ready').length;
  const needsSetup = items.filter((e) => e.readiness === 'needs-setup').length;
  return (
    <>
      <StatTile label="Templates available" value={nf.format(items.length)} detail="In this instance's catalog" />
      <StatTile
        label="Ready to install"
        value={nf.format(ready)}
        detail="Every credential and model slot already satisfied"
      />
      <StatTile
        label="Needs setup"
        value={nf.format(needsSetup)}
        detail="A credential or model you can bind during install"
        tone={needsSetup > 0 ? 'alert' : undefined}
      />
      <StatTile
        label="Installed here"
        value={installedPackages === undefined ? '—' : nf.format(installedPackages)}
        detail={
          installedCount === undefined
            ? 'Not measured'
            : `Different packages, from ${nf.format(installedCount)} imports`
        }
      />
    </>
  );
}

/* ---------- installed packages (unchanged) ---------------------- */

/** The package a resource kind links to — `null` for a kind with no
 *  detail page of its own yet (a persona has only its list page; the two
 *  declarative-extension kinds get their home on the Extensions page, WS B,
 *  not built yet). */
const KIND_LINK: Record<string, ((resourceId: string) => string) | null> = {
  Flow: (id) => `/flows/${id}/edit`,
  Agent: (id) => `/agents/${id}`,
  Skill: (id) => `/skills/${id}`,
  Persona: null,
  KnowledgeBase: (id) => `/knowledge/${id}`,
  Policy: (id) => `/trust/policies/${id}`,
  KnowledgeSource: null,
  Node: null,
};

function sourceBadgeLabel(kind: TemplateInstallSummary['source_kind']): string {
  if (kind === 'gallery') return 'Gallery';
  if (kind === 'url') return 'URL';
  return 'File';
}

function InstallResourceRow({ resource }: { resource: TemplateInstallResource }) {
  const label = resource.exists ? (resource.display_name ?? resource.slug) : resource.slug;
  const linkTo = resource.exists ? KIND_LINK[resource.kind]?.(resource.resource_id) : undefined;
  return (
    <li className="flex items-center gap-2 py-1 text-xs">
      <span className="w-28 shrink-0 text-ink-3">{resource.kind}</span>
      {linkTo ? (
        <Link to={linkTo} className="text-brand-ink underline-offset-2 hover:underline">
          {label}
        </Link>
      ) : (
        <span className={resource.exists ? 'text-ink-2' : 'text-ink-3 line-through'}>{label}</span>
      )}
      {!resource.exists && (
        <span className="rounded-full bg-surface-2 px-1.5 py-0.5 text-xs text-ink-3">deleted</span>
      )}
    </li>
  );
}

function InstallRow({
  install,
  expanded,
  onToggle,
}: {
  install: TemplateInstallSummary;
  expanded: boolean;
  onToggle: () => void;
}) {
  const detail = useQuery({
    queryKey: ['template-install', install.id],
    queryFn: () => getInstall(install.id),
    enabled: expanded,
  });

  return (
    <li className="border-b border-line last:border-b-0">
      <button
        type="button"
        onClick={onToggle}
        aria-expanded={expanded}
        className="flex w-full items-center gap-3 px-4.5 py-3 text-left hover:bg-surface-2"
      >
        <span className="min-w-0 flex-1 truncate text-sm font-medium text-ink">
          {install.package_name} <span className="font-normal text-ink-3">v{install.package_version}</span>
        </span>
        <span className="shrink-0 rounded-full bg-surface-2 px-2 py-0.5 text-xs text-ink-2">
          {sourceBadgeLabel(install.source_kind)}
        </span>
        <span className="w-20 shrink-0 text-right text-xs text-ink-3">
          <Timestamp iso={install.created_at} format="relative" />
        </span>
        <span className="w-28 shrink-0 truncate text-right text-xs text-ink-3">
          {install.imported_by_name ?? 'Unknown'}
        </span>
        <span className="w-20 shrink-0 text-right text-xs tabular-nums text-ink-3">
          {install.resource_count} {install.resource_count === 1 ? 'resource' : 'resources'}
        </span>
        <ChevronDown
          aria-hidden
          className={`h-4 w-4 shrink-0 text-ink-3 transition-transform ${expanded ? 'rotate-180' : ''}`}
        />
      </button>
      {expanded && (
        <div className="border-t border-line bg-surface-2 px-4.5 py-3">
          {detail.isLoading && <TableSkeleton rows={2} columns={3} />}
          {detail.isError && <p className="text-xs text-danger-ink">Couldn’t load this package’s resources.</p>}
          {detail.data && (
            <ul>
              {detail.data.resources.map((resource) => (
                <InstallResourceRow key={`${resource.kind}/${resource.slug}`} resource={resource} />
              ))}
            </ul>
          )}
        </div>
      )}
    </li>
  );
}

/** What each import created: the Installed tab. One row per import event. */
function InstalledPackages({ highlightInstallId }: { highlightInstallId: string | null }) {
  const installs = useQuery({ queryKey: ['template-installs'], queryFn: listInstalls });
  const [expandedId, setExpandedId] = useState<string | null>(highlightInstallId);
  useEffect(() => {
    if (highlightInstallId) setExpandedId(highlightInstallId);
  }, [highlightInstallId]);

  if (installs.isError) {
    return <p className="mt-4 text-sm text-danger-ink">Couldn’t load your installed packages.</p>;
  }

  const items = installs.data?.items ?? [];
  if (items.length === 0) {
    return (
      <EmptyState
        className="mt-6"
        title="Nothing installed yet."
        detail="Install a template from the catalog and its history shows up here."
      />
    );
  }

  return (
    <div>
      <TemplateUpdatesPanel />
      <p className="mt-3 text-sm text-ink-3">
        Every import into this workspace, newest first. Installing the same template twice is two
        entries.
      </p>
      <div className="mt-3 overflow-hidden rounded border border-line bg-surface">
        <ul>
          {items.map((install) => (
            <InstallRow
              key={install.id}
              install={install}
              expanded={expandedId === install.id}
              onToggle={() => setExpandedId((current) => (current === install.id ? null : install.id))}
            />
          ))}
        </ul>
      </div>
    </div>
  );
}

/* ---------- the page ------------------------------------------------------ */

export function TemplatesPage() {
  const queryClient = useQueryClient();
  const catalog = useQuery({ queryKey: ['template-catalog'], queryFn: listCatalog });
  const installs = useQuery({ queryKey: ['template-installs'], queryFn: listInstalls });

  const session = useSession();
  /* `Manage` belongs to the entry's publisher and to admins — the same
     rule `delete_workspace_template` enforces, mirrored here so the button
     is absent rather than present-and-refused. An admin is who you escalate
     to when the publisher has left. */
  const isAdmin = useCan('manage:templates');
  const canManage = (entry: CatalogEntry) =>
    entry.trust === 'workspace' &&
    entry.template_id != null &&
    (isAdmin || (session.data != null && entry.published_by === session.data.id));

  const [picking, setPicking] = useState(false);
  const [source, setSource] = useState<TemplateSource | null>(null);
  const [highlightInstallId, setHighlightInstallId] = useState<string | null>(null);
  const [managing, setManaging] = useState<CatalogEntry | null>(null);

  // Search, sort, facets, tab and page live in the URL (`useListState`).
  const list = useListState('templates', LIST_SCHEMA);
  const { search, setSearch, sort, page, setPage, setFilter } = list;
  const { category, integration } = list.filters;
  const readiness = list.filters.readiness as CatalogReadiness | '';
  /* Leads with All, and the page now has four populated tiers to lead
     over. Landing on `official` made the other three feel like somewhere else
     to go rather than part of one catalog.
     What you have imported is a view of this page, not a block above it: the
     catalog is the point of the page, and a long install history in front of
     it buried the templates. It shares the tab strip, so it is one `tab`. */
  const view: 'catalog' | 'installed' = list.filters.tab === 'installed' ? 'installed' : 'catalog';
  const tier: Tier = view === 'installed' ? 'all' : (list.filters.tab as Tier);
  const showInstalled = () => setFilter('tab', 'installed');

  const allEntries = useMemo(() => catalog.data?.items ?? [], [catalog.data]);
  const federation: CatalogFederation = catalog.data?.federation ?? {
    enabled: false,
    state: 'disabled',
    age_seconds: null,
    generated_at: null,
  };

  // Options come from the data, not a hardcoded list — a filter offering a
  // value no template has is a dead end you can select.
  const categoryOptions = useMemo(
    () =>
      [...new Set(allEntries.map((e) => e.category))]
        .sort()
        .map((value) => ({ value, label: categoryLabel(value) })),
    [allEntries],
  );

  /* (2026-09-16): the integration facet renders **only populated
     values** — an integration appears when some entry carries it, and the 13
     slugs the spec lists but nothing declares simply do not appear. Same rule
     on every tier, so there is one behaviour to explain. */
  const integrationOptions = useMemo(
    () =>
      [...new Set(allEntries.flatMap((e) => e.integrations))]
        .sort()
        .map((value) => ({ value, label: value })),
    [allEntries],
  );

  const activeFilters =
    (category === ANY_CATEGORY ? 0 : 1) +
    (readiness === ANY_READINESS ? 0 : 1) +
    (integration === ANY_INTEGRATION ? 0 : 1);
  const needle = search.trim().toLowerCase();

  /* Everything the current search and facets admit, *across* tiers. The
     counts are live against this rather than against the raw catalog, so a
     zero on a tab means "nothing here matches what you typed" — which is the
     question the tab strip is being asked once a search is running. */
  const matching = useMemo(
    () =>
      allEntries.filter(
        (entry) =>
          matchesSearch(entry, needle) &&
          (category === ANY_CATEGORY || entry.category === category) &&
          (readiness === ANY_READINESS || entry.readiness === readiness) &&
          (integration === ANY_INTEGRATION || entry.integrations.includes(integration)),
      ),
    [allEntries, needle, category, readiness, integration],
  );

  const tierCounts = useMemo(
    () =>
      Object.fromEntries(
        TIERS.map((key) => [
          key,
          key === 'all' ? matching.length : matching.filter((e) => e.trust === key).length,
        ]),
      ) as Record<Tier, number>,
    [matching],
  );

  /** How many entries a tier holds ignoring the filters — what decides whether
   *  a tab is structurally empty (disabled, with a reason) or merely filtered
   *  to nothing (enabled, with a way back). */
  const tierTotals = useMemo(
    () =>
      Object.fromEntries(
        TIERS.map((key) => [
          key,
          key === 'all' ? allEntries.length : allEntries.filter((e) => e.trust === key).length,
        ]),
      ) as Record<Tier, number>,
    [allEntries],
  );

  const visible = useMemo(() => {
    const filtered = tier === 'all' ? matching : matching.filter((entry) => entry.trust === tier);
    // "Recommended" is the catalog's own order; reversed, it is that order
    // backwards. Ties fall back to the catalog's order too.
    const rank = new Map(allEntries.map((entry, index) => [entry, index] as const));
    const accessor = (entry: CatalogEntry): SortValue => {
      switch (sort.key) {
        case 'name':
          return entry.title;
        case 'setup-time':
          return entry.setup_minutes;
        case 'recommended':
          return rank.get(entry) ?? null;
      }
    };
    const tiebreak = (a: CatalogEntry, b: CatalogEntry) => (rank.get(a) ?? 0) - (rank.get(b) ?? 0);
    return [...filtered].sort(byKey(accessor, sort.direction, tiebreak));
  }, [allEntries, matching, tier, sort]);

  const pageCount = pageCountOf(visible.length, PAGE_SIZE);
  const current = clampPage(page, pageCount);
  const pageRows = pageSlice(visible, current, PAGE_SIZE);

  /** Leaves `sort` and `tier` alone — an ordering or tier choice never causes
   *  an empty result by itself the way search/category/readiness do. */
  function clearFilters() {
    list.clearFiltersExcept(['tab']);
  }

  /* One entry per *distinct* reason, carrying every tab it explains. */
  const tierReasons = useMemo(() => {
    const groups: { keys: Tier[]; reason: string }[] = [];
    for (const key of TIERS) {
      if (tierTotals[key] !== 0) continue;
      const reason = emptyTierReason(key, federation, isAdmin);
      if (!reason) continue;
      const existing = groups.find((group) => group.reason === reason);
      if (existing) existing.keys.push(key);
      else groups.push({ keys: [key], reason });
    }
    return groups;
  }, [tierTotals, federation, isAdmin]);

  /** The second escape hatch: switch to All and **keep the query**. The
   *  point is to answer "is it anywhere?" without retyping. */
  function searchAllTiers() {
    setFilter('tab', 'all');
  }

  return (
    <div className={LIST_PAGE_FRAME}>
      <PageHeader
        sticky
        back={{ to: '/flows', label: 'Workflows' }}
        title="Templates"
        lede="Ready-made setups you install as drafts, then make your own."
        docs="user-guide/workspace/install-a-template"
        actions={<Button onClick={() => setPicking(true)}>Import from file or URL</Button>}
      />

      {catalog.isLoading && (
        <>
          <StatStrip className="mt-6">
            <TemplatesStatStrip items={undefined} installedCount={undefined} installedPackages={undefined} />
          </StatStrip>
          <CardGrid className="mt-6">
            {Array.from({ length: LOADING_CARD_COUNT }, (_, i) => (
              <EntityCardSkeleton key={i} />
            ))}
          </CardGrid>
        </>
      )}

      {catalog.isError && (
        <p className="mt-6 text-sm text-danger-ink">Couldn’t load the template catalog — refresh to try again.</p>
      )}

      {catalog.data && allEntries.length === 0 && (
        <EmptyState
          className="mt-6"
          title="No templates on this instance yet."
          detail="A template is a ready-made pipeline, crew, or knowledge base you install as drafts and make your own. Import one from a file or URL to get started."
          action={
            <Button variant="secondary" onClick={() => setPicking(true)}>
              Import from file or URL
            </Button>
          }
        />
      )}

      {catalog.data && allEntries.length > 0 && (
        <>
          <StatStrip className="mt-6">
            <TemplatesStatStrip
              items={allEntries}
              installedCount={installs.data?.items.length}
              installedPackages={
                installs.data ? new Set(installs.data.items.map((i) => i.package_name)).size : undefined
              }
            />
          </StatStrip>

          {view === 'catalog' && (
          <ListToolbar
            className="mt-6"
            search={{
              value: search,
              onChange: setSearch,
              placeholder: 'Search templates…',
              label: 'Search templates',
            }}
            trailing={
              <>
                <SortChip
                  options={SORT_OPTIONS}
                  sort={sort}
                  isDefault={list.sortIsDefault}
                  onChange={list.setSort}
                />
              </>
            }
          >
            <FilterBar
              onClear={activeFilters > 0 ? clearFilters : undefined}
              more={
                /* Offered only when some entry actually carries an
                   integration, so the menu never offers a dead value. */
                integrationOptions.length > 0
                  ? [
                      {
                        id: 'integration',
                        label: 'Integration',
                        active: Boolean(integration),
                        onRemove: () => setFilter('integration', ANY_INTEGRATION),
                        chip: (
                          <FilterChip
                            label="Integration"
                            options={[
                              { value: ANY_INTEGRATION, label: 'Any integration' },
                              ...integrationOptions,
                            ]}
                            selected={integration || undefined}
                            onSelect={(value) => setFilter('integration', value)}
                          />
                        ),
                      },
                    ]
                  : []
              }
            >
              <FilterChip
                label="Category"
                options={[{ value: ANY_CATEGORY, label: 'Any category' }, ...categoryOptions]}
                selected={category || undefined}
                onSelect={(value) => setFilter('category', value)}
              />
              <FilterChip
                label="Readiness"
                options={READINESS_OPTIONS}
                selected={readiness || undefined}
                onSelect={(value) => setFilter('readiness', value)}
              />
            </FilterBar>
          </ListToolbar>
          )}

          <Tabs
            className="mt-3"
            value={view === 'installed' ? 'installed' : tier}
            onValueChange={(value) => setFilter('tab', value)}
          >
            <TabsList aria-label="Template source" variant="underline">
              {TIERS.map((key) => {
                /* A zero-count tab "stays visible and disabled with a
                   one-line reason" — but only where the emptiness is
                   structural. A tab the current search emptied stays live, or
                   the filters would lock people out of the tier they are
                   searching for. */
                const reason =
                  tierTotals[key] === 0 ? emptyTierReason(key, federation, isAdmin) : null;
                const describedBy = tierReasons.find((group) => group.keys.includes(key));
                return (
                  <TabsTrigger
                    key={key}
                    value={key}
                    disabled={reason !== null}
                    aria-describedby={
                      describedBy ? `tier-reason-${describedBy.keys[0]}` : undefined
                    }
                    className="disabled:cursor-not-allowed disabled:opacity-55"
                  >
                    {TIER_LABEL[key]} <TabCount count={tierCounts[key]} active={tier === key} />
                  </TabsTrigger>
                );
              })}
              <TabsTrigger value="installed" className="ml-auto">
                Installed{' '}
                <TabCount
                  count={installs.data?.items.length ?? 0}
                  active={view === 'installed'}
                />
              </TabsTrigger>
              <StaleStamp federation={federation} />
            </TabsList>
          </Tabs>

          {view === 'installed' ? (
            <InstalledPackages highlightInstallId={highlightInstallId} />
          ) : (
            <>
          {/* The disabled tabs' reasons. They live under the strip rather than
              in a tooltip because a disabled tab cannot be focused, and a
              reason nobody using a keyboard can reach is not a reason.

              The two federated tabs share one line when federation is off:
              the reason is identical and printing it twice reads as a stutter
              rather than as two facts. Each disabled tab still points at its
              own copy through `aria-describedby`. */}
          {tierReasons.map(({ keys, reason }) => (
            <p
              key={keys.join('-')}
              id={`tier-reason-${keys[0]}`}
              className="mt-2 text-xs text-ink-3"
            >
              <span className="font-medium text-ink-2">
                {keys.map((key) => TIER_LABEL[key]).join(' and ')}
              </span>{' '}
              — {reason}
              {keys.some((key) => FEDERATED_TIERS.includes(key)) && isAdmin && (
                <>
                  {' '}
                  <Link
                    to="/settings/catalog"
                    className="text-brand-ink underline-offset-2 hover:underline"
                  >
                    Open Settings
                  </Link>
                </>
              )}
            </p>
          ))}

          <FederationNotice federation={federation} />

          {visible.length === 0 && tier === 'workspace' && tierTotals.workspace === 0 ? (
            /* An empty workspace tab is not a failed filter. Nothing has
               been published here yet, and the way to change that is in a
               workflow's own editor rather than on this page — so this state
               says where to go instead of offering a Clear filters button
               that would change nothing. */
            <EmptyState
              className="mt-6"
              title="Nothing published from this workspace yet."
              detail="Open a workflow, then ⋯ → Publish as template. It joins this tab, and anyone here can install a copy of it."
            />
          ) : visible.length === 0 ? (
            /* Name the query and the tab it failed in, then offer the
               two highest-value ways out. "Search all tiers" keeps the query
               and switches the tab, which is the answer to the question the
               person is actually asking — is it anywhere? */
            <EmptyState
              className="mt-6"
              variant="results"
              title={
                needle
                  ? `No templates match “${search.trim()}” in ${TIER_LABEL[tier]}.`
                  : `No templates match these filters in ${TIER_LABEL[tier]}.`
              }
              detail="Try a different search, tab, or filter."
              action={
                <div className="mt-4 flex flex-wrap items-center justify-center gap-2">
                  <Button variant="secondary" onClick={clearFilters}>
                    Clear filters
                  </Button>
                  {tier !== 'all' && (
                    <Button variant="ghost" onClick={searchAllTiers}>
                      Search all tiers
                    </Button>
                  )}
                </div>
              }
            />
          ) : (
            <>
              <CardGrid className="mt-4">
                {pageRows.map((entry) => (
                  <TemplateCard
                    key={entry.id}
                    entry={entry}
                    /* A workspace entry's package lives in the object
                       store, not in `examples/templates/` — `gallery:` would
                       404 on it. `package_url` is the catalog spec's internal
                       reference, which for this tier is the published slug. */
                    onInstall={() => setSource(installSourceFor(entry))}
                    onManage={canManage(entry) ? () => setManaging(entry) : undefined}
                  />
                ))}
              </CardGrid>
              <div className="mt-4 overflow-hidden rounded border border-line bg-surface">
                <Pagination
                  page={current}
                  pageCount={pageCount}
                  onPageChange={setPage}
                  total={visible.length}
                  pageSize={PAGE_SIZE}
                />
              </div>
            </>
          )}
            </>
          )}
        </>
      )}

      {managing && managing.template_id && (
        <UnpublishTemplateDialog
          entry={managing}
          templateId={managing.template_id}
          onClose={() => setManaging(null)}
          onUnpublished={() => setManaging(null)}
        />
      )}
      {picking && (
        <ImportSourceDialog
          onClose={() => setPicking(false)}
          onPick={(picked) => {
            setPicking(false);
            setSource(picked);
          }}
        />
      )}
      {source && (
        <ImportWizard
          source={source}
          onClose={() => setSource(null)}
          onViewPackage={(installId) => {
            setHighlightInstallId(installId);
            showInstalled();
            setSource(null);
            void queryClient.invalidateQueries({ queryKey: ['template-catalog'] });
          }}
        />
      )}
    </div>
  );
}

/**
 * `/search?q=` — every match in the workspace, a page at a time.
 *
 * The palette shows the top few of each kind; this page is where its "See all"
 * lands. The listing-page shape, with three parts left out on purpose: there
 * is no stat strip (a search has no honest measurement to report), no create
 * form and no view toggle (a hit is one row; there is no second view of it).
 *
 * The URL holds the state (`q`, `kind`, `page`), so a search can be shared and
 * Back works. The All tab shows each kind's top five with a link to its tab;
 * a kind's tab pages through it twenty at a time with the API's `offset`.
 * Tab counts come from the All query's per-kind totals, so they do not move
 * as you page.
 */

import { useEffect, useMemo, useState } from 'react';
import { keepPreviousData, useQuery } from '@tanstack/react-query';
import { ArrowRight } from 'lucide-react';
import { Link, useSearchParams } from 'react-router';

import {
  Button,
  EmptyState,
  IconChip,
  LIST_PAGE_FRAME,
  ListToolbar,
  PageHeader,
  Pagination,
  Row,
  RowList,
  Skeleton,
  TabCount,
  Tabs,
  TabsList,
  TabsTrigger,
  Timestamp,
} from '../components/ui';
import { pageCountOf } from '../lib/ui/pagination';
import {
  SEARCH_KINDS,
  kindInfo,
  recordOpen,
  searchAll,
  type SearchGroup,
  type SearchHit,
  type SearchKind,
} from '../lib/api/search';
import { Sparkline, runs7d } from '../layouts/SearchPreview';
import { Snippet, metaPill } from '../layouts/search-hit';

export const SEARCH_PAGE_SIZE = 20;
const ALL_PER_KIND = 5;
const DEBOUNCE_MS = 250;

function isKind(value: string | null): value is SearchKind {
  return SEARCH_KINDS.some((k) => k.kind === value);
}

function HitRow({ hit }: { hit: SearchHit }) {
  const info = kindInfo(hit.kind);
  const pill = metaPill(hit);
  const subtitle = hit.subtitle === pill ? null : hit.subtitle;
  const spark = runs7d(hit);
  const lastRun = hit.meta.last_run as { at?: string } | undefined;
  return (
    <Row
      className="relative hover:bg-surface-2"
      icon={<IconChip icon={info.icon} size={28} />}
      title={
        <Link
          to={hit.url}
          onClick={() => recordOpen(hit.kind, hit.id)}
          className="after:absolute after:inset-0 focus-visible:outline-none"
        >
          {hit.title}
        </Link>
      }
      meta={hit.snippet_html ? <Snippet html={hit.snippet_html} /> : (subtitle ?? info.label)}
      badge={
        <span className="flex shrink-0 items-center gap-3 text-xs text-ink-3">
          {pill && <span className="rounded-full border border-line-2 px-2 py-[1px] text-ink-2">{pill}</span>}
          {spark && <Sparkline counts={spark} />}
          <span>{typeof lastRun?.at === 'string' ? (
              <Timestamp iso={lastRun.at} format="relative" />
            ) : (
              info.label
            )}</span>
        </span>
      }
    />
  );
}

function SkeletonRows({ count }: { count: number }) {
  return (
    <div aria-label="Searching" className="mt-4 overflow-hidden rounded border border-line bg-surface">
      {Array.from({ length: count }, (_, i) => (
        <div key={i} className="flex items-center gap-3 border-b border-line px-4 py-3 last:border-0">
          <Skeleton className="h-7 w-7" />
          <div className="flex-1 space-y-1.5">
            <Skeleton className="h-4 w-1/3" />
            <Skeleton className="h-3 w-2/3" />
          </div>
        </div>
      ))}
    </div>
  );
}

export function SearchPage() {
  const [params, setParams] = useSearchParams();
  const q = (params.get('q') ?? '').trim();
  const rawKind = params.get('kind');
  const kind = isKind(rawKind) ? rawKind : null;
  const page = Math.max(1, Number(params.get('page')) || 1);

  const [draft, setDraft] = useState(q);
  useEffect(() => setDraft(q), [q]);
  useEffect(() => {
    const next = draft.trim();
    if (next === q) return undefined;
    const timer = setTimeout(() => {
      // A new query starts over: All tab, first page.
      setParams(next ? { q: next } : {}, { replace: true });
    }, DEBOUNCE_MS);
    return () => clearTimeout(timer);
  }, [draft, q, setParams]);

  const all = useQuery({
    queryKey: ['search-page', q, 'all'],
    queryFn: () => searchAll(q, { limit: ALL_PER_KIND }),
    enabled: q.length > 0,
    placeholderData: keepPreviousData,
  });
  const one = useQuery({
    queryKey: ['search-page', q, kind, page],
    queryFn: () =>
      searchAll(q, { kinds: [kind!], limit: SEARCH_PAGE_SIZE, offset: (page - 1) * SEARCH_PAGE_SIZE }),
    enabled: q.length > 0 && kind !== null,
    placeholderData: keepPreviousData,
  });

  const groups: SearchGroup[] = useMemo(() => all.data?.groups ?? [], [all.data]);
  const totals = useMemo(() => new Map(groups.map((g) => [g.kind, g.total])), [groups]);
  const grandTotal = groups.reduce((sum, g) => sum + g.total, 0);
  // Tabs for the kinds that matched, plus the selected one even when it has none.
  const tabKinds = SEARCH_KINDS.filter((k) => totals.has(k.kind) || k.kind === kind).map((k) => k.kind);

  function selectKind(next: SearchKind | null) {
    const out: Record<string, string> = { q };
    if (next) out.kind = next;
    setParams(out);
  }
  function goToPage(next: number) {
    setParams({ q, kind: kind!, page: String(next) });
  }

  const active = kind ? one : all;
  const kindGroup = kind ? one.data?.groups.find((g) => g.kind === kind) : undefined;
  const kindTotal = kindGroup?.total ?? totals.get(kind as SearchKind) ?? 0;
  const pageCount = pageCountOf(kindTotal, SEARCH_PAGE_SIZE);

  return (
    <div className={LIST_PAGE_FRAME}>
      <PageHeader
        sticky
        title="Search"
        lede="Everything in this workspace that matches your words, by kind."
        docs="user-guide/workspace/search"
      />

      <ListToolbar
        className="mt-6"
        search={{
          value: draft,
          onChange: setDraft,
          placeholder: 'Search workflows, agents, runs, knowledge…',
          label: 'Search the workspace',
        }}
      />

      {q && (
        <Tabs className="mt-3" value={kind ?? 'all'} onValueChange={(v) => selectKind(v === 'all' ? null : (v as SearchKind))}>
          <TabsList aria-label="Result kinds" variant="underline">
            <TabsTrigger value="all">
              All <TabCount count={grandTotal} active={kind === null} />
            </TabsTrigger>
            {tabKinds.map((k) => (
              <TabsTrigger key={k} value={k}>
                {kindInfo(k).plural} <TabCount count={totals.get(k) ?? 0} active={kind === k} />
              </TabsTrigger>
            ))}
          </TabsList>
        </Tabs>
      )}

      {!q ? (
        <EmptyState
          className="mt-6"
          title="Search your workspace."
          detail="Type a name, a word from a description, or the first characters of a run id. Press ⌘K on any page to search without leaving it."
        />
      ) : active.isError ? (
        <p className="mt-6 text-sm text-danger-ink">Couldn’t search right now — refresh to try again.</p>
      ) : active.isPending ? (
        <SkeletonRows count={6} />
      ) : kind ? (
        kindGroup && kindGroup.items.length > 0 ? (
          <div className="mt-4 overflow-hidden rounded border border-line bg-surface">
            <RowList>
              {kindGroup.items.map((hit) => (
                <HitRow key={`${hit.kind}:${hit.id}`} hit={hit} />
              ))}
            </RowList>
            <Pagination
              page={page}
              pageCount={pageCount}
              onPageChange={goToPage}
              total={kindTotal}
              pageSize={SEARCH_PAGE_SIZE}
            />
          </div>
        ) : (
          <EmptyState
            className="mt-6"
            variant="results"
            title={`No ${kindInfo(kind).plural.toLowerCase()} match “${q}”.`}
            detail="Try the All tab, fewer words, or a different spelling."
            action={
              <Button variant="secondary" size="sm" onClick={() => selectKind(null)}>
                Show all kinds
              </Button>
            }
          />
        )
      ) : groups.length === 0 ? (
        <EmptyState
          className="mt-6"
          variant="results"
          title={`Nothing matches “${q}”.`}
          detail="Try fewer words or a different spelling. Search matches names, descriptions, step names, tags and the start of run ids."
          action={
            <Button variant="secondary" size="sm" onClick={() => setDraft('')}>
              Clear search
            </Button>
          }
        />
      ) : (
        groups.map((group) => (
          <section key={group.kind} className="mt-6" aria-labelledby={`search-${group.kind}`}>
            <div className="mb-2 flex items-baseline justify-between">
              <h2 id={`search-${group.kind}`} className="text-xs font-semibold uppercase tracking-[0.06em] text-ink-3">
                {group.label}
              </h2>
              {group.total > group.items.length && (
                <button
                  type="button"
                  onClick={() => selectKind(group.kind)}
                  className="flex items-center gap-1 text-sm text-brand-ink underline-offset-2 hover:underline"
                >
                  See all {group.total} {group.label.toLowerCase()}
                  <ArrowRight className="h-3.5 w-3.5" aria-hidden />
                </button>
              )}
            </div>
            <div className="overflow-hidden rounded border border-line bg-surface">
              <RowList>
                {group.items.map((hit) => (
                  <HitRow key={`${hit.kind}:${hit.id}`} hit={hit} />
                ))}
              </RowList>
            </div>
          </section>
        ))
      )}
    </div>
  );
}

export default SearchPage;

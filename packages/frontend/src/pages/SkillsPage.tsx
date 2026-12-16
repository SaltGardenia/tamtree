/**
 * /skills — reusable prompt modules (rebuilt for the skills v1.1
 * workstream). A skill is a SKILL.md document: frontmatter naming it and
 * saying when to use it, plus a markdown body of instructions. Everything
 * written or imported here is safety-checked before an agent can attach it.
 *
 * Composed onto the shared listing primitives (nothing here is
 * hand-rolled): shell header + lede, stat strip, toolbar, tabs, and one
 * `visibleSkills` array feeding both the card and table renderers, so the two
 * views can never disagree about which skills match the current filters.
 *
 * The list query polls while any skill is still being checked
 * (`anyScanPending`): the async rescan usually lands within seconds, and
 * "Checking…" should resolve without the user reaching for refresh. It stops
 * the moment nothing is pending — this is a settling list, not a live feed,
 * and a permanent 5s poll on a page nobody is watching is waste.
 *
 * Git-imported skills get one upstream check per page load (`useUpstreamSweep`)
 * — throttled server-side to a day, and never a background poller.
 *
 * Creating is `/skills/new` — the same form the detail page renders,
 * with the generator offered above the fields it writes to. It used to be a
 * four-step modal whose first step made you declare blank-vs-describe before
 * showing you anything. Either way it ends as an ordinary create, scanned like
 * anything else, with `origin` recording which was which.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Download, ExternalLink, MoreVertical, Pin, PinOff, Plus, ShieldCheck, Trash2 } from 'lucide-react';
import { useCallback, useEffect, useMemo, useState } from 'react';
import { useNavigate } from 'react-router';

import { SkillImportDialog } from '../components/skills/SkillImportDialog';
import { SkillStatusBadge, UpdateAvailableChip } from '../components/skills/SkillStatusBadge';
import { useUpstreamSweep } from '../components/skills/useUpstreamSweep';
import { Button, CARD_TABLE_VIEW_OPTIONS, CardGrid, ConfirmDialog, CountChip, EmptyState, EntityCard, EntityCardSkeleton, FilterBar, FilterChip, Identifier, IdentityTile, LIST_PAGE_FRAME, ListToolbar, Menu, MenuContent, MenuItem, MenuSeparator, MenuTrigger, Notice, PageHeader, Pagination, Skeleton, SortableTh, SortChip, StatStrip, StatTile, TabCount, Table, TableFrame, Tabs, TabsList, TabsTrigger, Timestamp, Tooltip, Td, Th, Tr, ViewToggle, useToast, TdDate } from '../components/ui';
import { byKey, byNameThenId, timeValue, type SortDirection, type SortState, type SortValue } from '../lib/ui/compare';
import { useListPipeline } from '../lib/ui/list-pipeline';
import { type ListStateSchema, useListState } from '../lib/ui/list-state';
import { useListView } from '../lib/ui/list-view';
import { ApiError } from '../lib/api/api';
import { usePinned } from '../lib/ui/pinned';
import {
  anyScanPending,
  skillStatus,
  hasUpdateAvailable,
  matchesSkillFilter,
  matchesSkillSearch,
  provenanceLabel,
  sourceKindLabel,
  SKILL_FILTER_OPTIONS,
  type SkillFilter,
} from '../lib/skills/skill-card';
import { deleteSkill, listSkills, type Skill } from '../lib/api/skills';
import { cn } from '../lib/ui/utils';

/** How often the list re-checks while a scan is outstanding. */
const SCAN_POLL_MS = 5000;

const nf = new Intl.NumberFormat('en-US');
const THIRTY_DAYS_MS = 30 * 24 * 60 * 60 * 1000;
const SEVEN_DAYS_MS = 7 * 24 * 60 * 60 * 1000;

type SourceFilter = 'all' | 'inline' | 'git' | 'generated' | 'imported';

const SOURCE_OPTIONS: { value: SourceFilter; label: string }[] = [
  { value: 'all', label: 'Any source' },
  { value: 'inline', label: 'Written here' },
  { value: 'git', label: 'From Git' },
  { value: 'generated', label: 'AI-generated' },
  { value: 'imported', label: 'Uploaded or pasted' },
];

function matchesSource(skill: Skill, source: SourceFilter): boolean {
  const kind = skill.source?.kind ?? 'inline';
  switch (source) {
    case 'all':
      return true;
    case 'inline':
      return kind === 'inline' || kind === 'template';
    case 'git':
      return kind === 'git';
    case 'generated':
      return kind === 'generated';
    case 'imported':
      return kind === 'upload' || kind === 'paste';
  }
}

type TabKey = 'all' | 'attention' | 'updated' | 'unattached';

const TABS: { key: TabKey; label: string }[] = [
  { key: 'all', label: 'All' },
  { key: 'attention', label: 'Needs attention' },
  { key: 'updated', label: 'Recently updated' },
  { key: 'unattached', label: 'Not attached' },
];

function matchesTab(skill: Skill, tab: TabKey): boolean {
  switch (tab) {
    case 'all':
      return true;
    case 'attention':
      return (
        skill.scan_status === 'quarantined' ||
        skill.scan_findings.some((finding) => finding.severity === 'warn') ||
        hasUpdateAvailable(skill)
      );
    case 'updated':
      return Date.now() - new Date(skill.updated_at).getTime() <= SEVEN_DAYS_MS;
    case 'unattached':
      return skill.attached_agents === 0;
  }
}

type SortKey = 'name' | 'updated' | 'attached';

const PAGE_SIZE = 24;

const SORT_OPTIONS: { value: SortKey; label: string; natural: SortDirection }[] = [
  { value: 'updated', label: 'Updated', natural: 'desc' },
  { value: 'name', label: 'Name', natural: 'asc' },
  { value: 'attached', label: 'Agents', natural: 'desc' },
];

/** Everything about the list that a link should carry. */
const LIST_SCHEMA: ListStateSchema<SortKey, 'status' | 'source' | 'tab'> = {
  sort: {
    keys: Object.fromEntries(SORT_OPTIONS.map((o) => [o.value, o.natural])) as Record<SortKey, SortDirection>,
    default: { key: 'updated', direction: 'desc' },
  },
  filters: {
    status: { default: 'all', values: SKILL_FILTER_OPTIONS.map((o) => o.value) },
    source: { default: 'all', values: SOURCE_OPTIONS.map((o) => o.value) },
    tab: { default: 'all', values: TABS.map((t) => t.key) },
  },
};

/** The one action-menu surface for both views, so they can't drift. */
function SkillActionsMenu({
  skill,
  pinned,
  onOpen,
  onTogglePin,
  onRemove,
  removing,
  triggerClassName,
}: {
  skill: Skill;
  pinned: boolean;
  onOpen: () => void;
  onTogglePin: () => void;
  onRemove: () => void;
  removing: boolean;
  triggerClassName?: string;
}) {
  return (
    <Menu>
      <Tooltip content={`Actions for ${skill.name}`}>
        <MenuTrigger asChild>
          <button
            type="button"
            aria-label={`Actions for ${skill.name}`}
            className={
              triggerClassName ??
              'rounded-btn bg-surface p-1.5 text-ink-3 hover:bg-hover hover:text-ink'
            }
          >
            <MoreVertical size={15} aria-hidden />
          </button>
        </MenuTrigger>
      </Tooltip>
      <MenuContent align="end">
        <MenuItem icon={<ExternalLink className="h-4 w-4" aria-hidden />} onSelect={onOpen}>
          Open
        </MenuItem>
        <MenuItem icon={pinned ? <PinOff className="h-4 w-4" aria-hidden /> : <Pin className="h-4 w-4" aria-hidden />} onSelect={onTogglePin}>
          {pinned ? 'Unpin' : 'Pin'}
        </MenuItem>
        <MenuSeparator />
        <MenuItem danger icon={<Trash2 className="h-4 w-4" aria-hidden />} disabled={removing} onSelect={onRemove}>
          Remove
        </MenuItem>
      </MenuContent>
    </Menu>
  );
}

function PinToggle({
  skill,
  pinned,
  onToggle,
}: {
  skill: Skill;
  pinned: boolean;
  onToggle: () => void;
}) {
  return (
    <Tooltip content={pinned ? `Unpin ${skill.name}` : `Pin ${skill.name}`}>
      <button
        type="button"
        aria-pressed={pinned}
        aria-label={pinned ? `Unpin ${skill.name}` : `Pin ${skill.name}`}
        onClick={(event) => {
          event.preventDefault();
          event.stopPropagation();
          onToggle();
        }}
        className={cn(
          'rounded-btn bg-surface p-1.5 transition-opacity hover:bg-hover',
          pinned
            ? 'text-brand opacity-100'
            : 'text-ink-3 opacity-0 hover:text-ink group-hover:opacity-100 group-focus-within:opacity-100',
        )}
      >
        <Pin size={15} aria-hidden fill={pinned ? 'currentColor' : 'none'} />
      </button>
    </Tooltip>
  );
}

function SkillCard({
  skill,
  pinned,
  onTogglePin,
  onRemove,
  removing,
}: {
  skill: Skill;
  pinned: boolean;
  onTogglePin: () => void;
  onRemove: () => void;
  removing: boolean;
}) {
  const navigate = useNavigate();
  const provenance = provenanceLabel(skill.source);
  const blocking = skill.scan_findings.filter((finding) => finding.severity === 'block').length;
  /* A warn finding tints the card border (`skillAttentionTone`), and a tint on
     its own is not a signal — so the count says so in words too. */
  const cautions = skill.scan_findings.filter((finding) => finding.severity === 'warn').length;

  /* Flows' card is the common card (round 3): a badge only where the card
     needs a look, a quiet status word in the footer otherwise. "Checked" on
     every card was a repeated mark, like Flows' "Draft". `pending` keeps its
     badge: an unchecked skill cannot be attached yet. */
  const resting = skill.scan_status === 'clean';
  const agents = skill.attached_agents;

  return (
    <EntityCard
      to={`/skills/${skill.id}`}
      /* Sized to its content, like the Flows card (round 3). */
      className="min-h-0"
      /* The hued monogram every list shares. The warning is the edge
         and the chip; the tile keeps the record's own colour. */
      leading={<IdentityTile id={skill.id} label={skill.name} size="sm" />}
      title={skill.name}
      /* A version is news only once there is a second one: `v1` on every
         card was a repeated mark (the Flows card's `v0` rule). */
      badge={skill.version > 1 ? <Identifier>v{skill.version}</Identifier> : undefined}
      // Omit the slot rather than fill it with "No
      // description yet" — `EntityCard` already renders nothing when
      // `description` is falsy.
      description={skill.description}
      chips={
        <>
          {!resting && <SkillStatusBadge status={skill.scan_status} />}
          {hasUpdateAvailable(skill) && <UpdateAvailableChip />}
          {blocking > 0 ? (
            <CountChip
              count={blocking}
              label={blocking === 1 ? 'problem found' : 'problems found'}
              tone="warn"
            />
          ) : (
            cautions > 0 && <CountChip count={cautions} label="to look at" tone="warn" />
          )}
        </>
      }
      footer={
        <>
          {/* The card says *when*, and where the skill came from only when it
              came from somewhere: "Written here" on most cards said nothing. */}
          <span className="flex min-w-0 items-center gap-1.5">
            {resting && <span className="shrink-0">{skillStatus(skill.scan_status).label} ·</span>}
            <span className="truncate" title={provenance ?? undefined}>
              {provenance ? `${provenance} · ` : ''}updated{' '}
              <Timestamp iso={skill.updated_at} format="age" />
            </span>
          </span>
          {/* Usage only when there is some: "not attached to a published agent
              yet" on every card was the footer's loudest, emptiest line. */}
          {agents > 0 && (
            <span className="shrink-0 tabular-nums">
              In {agents} agent{agents === 1 ? '' : 's'}
            </span>
          )}
        </>
      }
      pin={<PinToggle skill={skill} pinned={pinned} onToggle={onTogglePin} />}
      actions={
        <SkillActionsMenu
          skill={skill}
          pinned={pinned}
          onOpen={() => navigate(`/skills/${skill.id}`)}
          onTogglePin={onTogglePin}
          onRemove={onRemove}
          removing={removing}
        />
      }
    />
  );
}

function SkillsTable({
  skills,
  pinned,
  onTogglePin,
  onRemove,
  removingId,
  sort,
  onSort,
}: {
  skills: Skill[];
  sort: SortState<SortKey>;
  onSort: (key: SortKey) => void;
  pinned: Set<string>;
  onTogglePin: (id: string) => void;
  onRemove: (skill: Skill) => void;
  removingId: string | undefined;
}) {
  const navigate = useNavigate();
  return (
    <TableFrame className="mt-4">
      <Table>
        <thead>
          <Tr>
            <SortableTh label="Name" sortKey="name" sort={sort} onSort={onSort} />
            <Th fit>Source</Th>
            <Th fit>Safety</Th>
            <SortableTh fit numeric label="Agents" sortKey="attached" sort={sort} onSort={onSort} />
            <Th fit>Version</Th>
            <SortableTh fit label="Updated" sortKey="updated" sort={sort} onSort={onSort} />
            <Th fit aria-label="Actions" />
          </Tr>
        </thead>
        <tbody>
          {skills.map((skill) => (
            <Tr key={skill.id} interactive 
              onClick={() => navigate(`/skills/${skill.id}`)}
            >
              <Td className="font-medium text-ink">
                <div className="flex items-center gap-2.5">
                  <IdentityTile id={skill.id} label={skill.name} size="sm" />
                  <span className="truncate" title={skill.description || undefined}>
                    {skill.name}
                  </span>
                  {pinned.has(skill.id) && (
                    <>
                      <Pin
                        size={13}
                        aria-hidden
                        fill="currentColor"
                        className="shrink-0 text-brand"
                      />
                      <span className="sr-only">Pinned</span>
                    </>
                  )}
                </div>
              </Td>
              <Td fit className="text-ink-2" title={provenanceLabel(skill.source) ?? undefined}>
                {sourceKindLabel(skill.source)}
              </Td>
              <Td fit>
                <div className="flex items-center gap-1.5">
                  <SkillStatusBadge status={skill.scan_status} />
                  {hasUpdateAvailable(skill) && <UpdateAvailableChip />}
                </div>
              </Td>
              {/* Published agents that carry it — the card's "attached to N".
                  A dash, not a 0: zero reads as a measurement of nothing. */}
              <Td fit numeric className="text-ink-2">
                {skill.attached_agents > 0 ? skill.attached_agents : '—'}
              </Td>
              <Td fit className="text-ink-2">v{skill.version}</Td>
              <TdDate iso={skill.updated_at} />
              <Td fit numeric onClick={(event) => event.stopPropagation()}>
                <SkillActionsMenu
                  skill={skill}
                  pinned={pinned.has(skill.id)}
                  onOpen={() => navigate(`/skills/${skill.id}`)}
                  onTogglePin={() => onTogglePin(skill.id)}
                  onRemove={() => onRemove(skill)}
                  removing={removingId === skill.id}
                  triggerClassName="rounded-btn p-1.5 text-ink-3 hover:bg-hover hover:text-ink"
                />
              </Td>
            </Tr>
          ))}
        </tbody>
      </Table>
    </TableFrame>
  );
}

/** Inventory, not activity: skills have no runs of their own, so every tile
 *  here is a count of what exists right now and says so in its detail line
 *  rather than implying a measured window it doesn't have. */
function SkillsStatStrip({ skills, loading }: { skills: Skill[]; loading: boolean }) {
  const pending = <Skeleton className="h-[26px] w-10" />;
  const pendingDetail = <Skeleton className="h-3 w-24" />;

  const recentlyAdded = skills.filter(
    (skill) => Date.now() - new Date(skill.created_at).getTime() <= THIRTY_DAYS_MS,
  ).length;
  const inUse = skills.filter((skill) => skill.attached_agents > 0).length;
  const attachments = skills.reduce((total, skill) => total + skill.attached_agents, 0);
  const blocked = skills.filter((skill) => skill.scan_status === 'quarantined').length;
  const fromGit = skills.filter((skill) => skill.source?.kind === 'git').length;
  const updatable = skills.filter(hasUpdateAvailable).length;

  return (
    <StatStrip className="mt-6">
      <StatTile
        label="Skills"
        value={loading ? pending : nf.format(skills.length)}
        detail={loading ? pendingDetail : `${nf.format(recentlyAdded)} added in the last 30 days`}
      />
      <StatTile
        label="In use"
        value={loading ? pending : nf.format(inUse)}
        detail={
          loading
            ? pendingDetail
            : attachments === 0
              ? 'No published agent has attached a skill yet'
              : `${nf.format(attachments)} attachment${attachments === 1 ? '' : 's'} across your published agents`
        }
      />
      <StatTile
        label="Blocked"
        tone={!loading && blocked > 0 ? 'alert' : undefined}
        value={loading ? pending : nf.format(blocked)}
        detail={
          loading
            ? pendingDetail
            : blocked === 0
              ? 'Nothing blocked — every skill passed'
              : 'Blocked until the content is fixed and re-checked'
        }
      />
      <StatTile
        label="From Git"
        value={loading ? pending : nf.format(fromGit)}
        detail={
          loading
            ? pendingDetail
            : updatable === 0
              ? 'All imported copies match their repository'
              : `${nf.format(updatable)} with a newer version upstream`
        }
      />
    </StatStrip>
  );
}

const LOADING_CARD_COUNT = 6;

export function SkillsPage() {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const { toast } = useToast();

  const skills = useQuery({
    queryKey: ['skills'],
    queryFn: listSkills,
    // Stop as soon as nothing is being checked — see the module note.
    refetchInterval: (query) =>
      anyScanPending(query.state.data?.items ?? []) ? SCAN_POLL_MS : false,
  });

  const [importing, setImporting] = useState(false);
  // Search, sort, filters, tab and page live in the URL (`useListState`).
  const list = useListState('skills', LIST_SCHEMA);
  const { search, setSearch, sort, page, setPage, setFilter } = list;
  const status = list.filters.status as SkillFilter;
  const source = list.filters.source as SourceFilter;
  const tab = list.filters.tab as TabKey;
  const [view, setView] = useListView('skills', 'table');
  const [confirming, setConfirming] = useState<Skill | null>(null);
  const { pinned, toggle: togglePin, prune: prunePinned } = usePinned('skills');

  const invalidate = () => void queryClient.invalidateQueries({ queryKey: ['skills'] });

  const remove = useMutation({
    mutationFn: (id: string) => deleteSkill(id),
    onSuccess: () => {
      setConfirming(null);
      invalidate();
      toast('Skill deleted.', 'success');
    },
  });

  const allSkills = useMemo(() => skills.data?.items ?? [], [skills.data]);

  // One pass over the git-imported skills, on load only — see the hook.
  useUpstreamSweep(skills.data?.items);

  useEffect(() => {
    if (skills.data) prunePinned(allSkills.map((skill) => skill.id));
  }, [skills.data, allSkills, prunePinned]);

  const tabCounts = useMemo(
    () => ({
      all: allSkills.length,
      attention: allSkills.filter((skill) => matchesTab(skill, 'attention')).length,
      updated: allSkills.filter((skill) => matchesTab(skill, 'updated')).length,
      unattached: allSkills.filter((skill) => matchesTab(skill, 'unattached')).length,
    }),
    [allSkills],
  );

  const compareSkills = useMemo(() => {
    const accessor = (skill: Skill): SortValue => {
      switch (sort.key) {
        case 'name':
          return skill.name;
        case 'updated':
          return timeValue(skill.updated_at);
        case 'attached':
          return skill.attached_agents;
      }
    };
    return byKey(accessor, sort.direction, byNameThenId);
  }, [sort]);

  /** Leaves sort alone: an ordering choice never causes an empty result. */
  const clearFilters = list.clearFilters;

  const needle = search.trim().toLowerCase();
  const {
    visible: visibleSkills,
    pageRows,
    page: currentPage,
    pageCount,
    total,
  } = useListPipeline(allSkills, {
    id: (skill) => skill.id,
    match: useCallback(
      (skill: Skill) =>
        matchesSkillSearch(skill, needle) &&
        matchesSkillFilter(skill, status) &&
        matchesSource(skill, source) &&
        matchesTab(skill, tab),
      [needle, status, source, tab],
    ),
    compare: compareSkills,
    pinned,
    page,
    pageSize: PAGE_SIZE,
  });

  const activeFilters = list.activeFilterCount - (tab !== 'all' ? 1 : 0);

  const deleteError =
    remove.error instanceof ApiError && remove.error.code === 'skill_attached'
      ? `${remove.error.message}. Open each agent and remove this skill from its Skills section first.`
      : remove.isError
        ? 'Could not delete this skill. Try again.'
        : null;

  return (
    <div className={LIST_PAGE_FRAME}>
      <PageHeader
        sticky
        title="Skills"
        lede="Reusable instructions your agents can attach — what to do, and when."
        docs="user-guide/agents-and-ai/skills"
        actions={
          <>
            <Button
              variant="ghost"
              onClick={() => setImporting(true)}
              icon={<Download className="h-4 w-4" aria-hidden />}
            >
              Import
            </Button>
            <Button onClick={() => navigate('/skills/new')} icon={<Plus className="h-4 w-4" aria-hidden />}>
              New skill
            </Button>
          </>
        }
      />

      <Notice
        className="mt-6"
        tone="info"
        icon={ShieldCheck}
        title="Every new or edited skill is safety-checked first"
      >
        Tamtree scans for hidden instructions, leaked passwords and prompt tricks before a skill can
        be attached to an agent — usually under a minute.
      </Notice>

      {skills.isLoading && (
        <>
          <SkillsStatStrip skills={[]} loading />
          <CardGrid className="mt-6">
            {Array.from({ length: LOADING_CARD_COUNT }).map((_, index) => (
              <EntityCardSkeleton key={index} />
            ))}
          </CardGrid>
        </>
      )}
      {skills.isError && (
        <p className="mt-6 text-sm text-danger-ink">
          Couldn’t load your skills — refresh to try again.
        </p>
      )}

      {skills.data && allSkills.length === 0 && (
        <EmptyState
          className="mt-6"
          title="No skills yet."
          detail="A skill is a reusable procedure you write once — a refund policy, a house style, a checklist — and attach to any agent that needs it."
          action={
            <div className="mt-4 flex flex-col items-center gap-2">
              <Button variant="secondary" onClick={() => navigate('/skills/new')}>
                Create your first skill
              </Button>
            </div>
          }
        />
      )}

      {skills.data && allSkills.length > 0 && (
        <>
          <SkillsStatStrip skills={allSkills} loading={false} />

          <ListToolbar
            className="mt-6"
            search={{
              value: search,
              onChange: setSearch,
              placeholder: 'Search skills…',
              label: 'Search skills',
            }}
            trailing={
              <>
                <ViewToggle
                  value={view}
                  onChange={setView}
                  options={CARD_TABLE_VIEW_OPTIONS}
                  withLabels
                  aria-label="Skills view"
                />
                <SortChip
                  options={SORT_OPTIONS}
                  sort={sort}
                  isDefault={list.sortIsDefault}
                  onChange={list.setSort}
                />
              </>
            }
          >
            <FilterBar onClear={activeFilters > 0 ? clearFilters : undefined}>
              <FilterChip
                label="Status"
                options={SKILL_FILTER_OPTIONS}
                selected={status === 'all' ? undefined : status}
                onSelect={(value) => setFilter('status', value)}
              />
              <FilterChip
                label="Source"
                options={SOURCE_OPTIONS}
                selected={source === 'all' ? undefined : source}
                onSelect={(value) => setFilter('source', value)}
              />
            </FilterBar>
          </ListToolbar>

          <Tabs
            className="mt-3"
            value={tab}
            onValueChange={(value) => setFilter('tab', value)}
          >
            <TabsList aria-label="Skill status" variant="underline">
              {TABS.map((entry) => (
                <TabsTrigger key={entry.key} value={entry.key}>
                  {entry.label} <TabCount count={tabCounts[entry.key]} active={tab === entry.key} />
                </TabsTrigger>
              ))}
            </TabsList>
          </Tabs>

          {visibleSkills.length === 0 ? (
            <EmptyState
              className="mt-6"
              variant="results"
              title={needle ? `No skills match “${search.trim()}”.` : 'No skills match these filters.'}
              detail="Try a different search, tab, or filter."
              action={
                <Button className="mt-4" variant="secondary" onClick={clearFilters}>
                  Clear filters
                </Button>
              }
            />
          ) : view === 'cards' ? (
            <CardGrid className="mt-4">
              {pageRows.map((skill) => (
                <SkillCard
                  key={skill.id}
                  skill={skill}
                  pinned={pinned.has(skill.id)}
                  onTogglePin={() => togglePin(skill.id)}
                  onRemove={() => setConfirming(skill)}
                  removing={remove.isPending && remove.variables === skill.id}
                />
              ))}
            </CardGrid>
          ) : (
            <SkillsTable
              skills={pageRows}
              pinned={pinned}
              onTogglePin={togglePin}
              onRemove={setConfirming}
              removingId={remove.isPending ? remove.variables : undefined}
              sort={sort}
              onSort={list.toggleSort}
            />
          )}

          {visibleSkills.length > 0 && (
            <Pagination
              className="mt-6"
              page={currentPage}
              pageCount={pageCount}
              onPageChange={setPage}
              total={total}
              pageSize={PAGE_SIZE}
            />
          )}
        </>
      )}

      <SkillImportDialog isOpen={importing} onClose={() => setImporting(false)} />

      <ConfirmDialog
        isOpen={confirming !== null}
        onClose={() => {
          setConfirming(null);
          remove.reset();
        }}
        onConfirm={() => confirming && remove.mutate(confirming.id)}
        title={confirming ? `Delete “${confirming.name}”?` : 'Delete this skill?'}
        description="Its whole version history goes with it. This can’t be undone."
        confirmLabel="Delete"
        danger
        isConfirming={remove.isPending}
        error={deleteError}
      />
    </div>
  );
}

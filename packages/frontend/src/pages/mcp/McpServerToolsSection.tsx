/**
 * McpServerDetailPage's Tools section
 * — the page's main content. Tools group by risk, in a fixed
 * order (Read-only -> Asks a person -> Changed - paused), and the "Asks a
 * person" group header carries the feature's only explanation (rule 6)
 * so no row has to repeat it.
 *
 * Each row is its own `<details>`/`<summary>` — not the `Disclosure`
 * primitive, which has no slot for a trailing risk badge in its summary row
 * — but built the same way `Disclosure` is (native, not `useState`) for the
 * same reasons: free keyboard operation, a11y state and find-in-page.
 */

import { ChevronRight, Wrench } from 'lucide-react';
import { useEffect, useMemo, useState } from 'react';

import { Button, EmptyState, FilterChipGroup, ListToolbar, ParamTable, Section, Skeleton, Switch, ToolRiskIndicator } from '../../components/ui';
import { declaresReadOnly, markReadOnlyLabel, otherSubgroupLabel, readOnlySubgroupLabel } from '../../lib/mcp/tool-annotations';
import type { Tool } from '../../lib/api/tools';
import { cn } from '../../lib/ui/utils';

type RiskFilter = 'all' | 'readonly' | 'asks' | 'changed';

/** Scroll target for the pending-review Notice's "Review" action — with
 *  20+ tools the "Changed — paused" group can be well off-screen (or hidden
 *  behind an unrelated filter/search), so a bump on `focusChangedSignal`
 *  both isolates the group (risk filter -> 'changed', search cleared) and
 *  scrolls straight to it, rather than leaving the reader to hunt. */
const CHANGED_GROUP_ANCHOR = 'server-tools-changed';

const RISK_FILTERS: { key: RiskFilter; label: (n: number) => string }[] = [
  { key: 'all', label: (n) => `All · ${n}` },
  { key: 'readonly', label: (n) => `Read-only · ${n}` },
  { key: 'asks', label: (n) => `Asks a person · ${n}` },
  { key: 'changed', label: (n) => `Changed · ${n}` },
];

function toolGroup(tool: Tool): 'changed' | 'asks' | 'readonly' {
  if (tool.review_status !== 'approved') return 'changed';
  if (tool.side_effecting) return 'asks';
  return 'readonly';
}

function matchesSearch(tool: Tool, needle: string): boolean {
  if (!needle) return true;
  return `${tool.name} ${tool.description}`.toLowerCase().includes(needle);
}

function ToolRow({
  tool,
  canGovern,
  onTest,
  onToggleReadOnly,
  pending,
}: {
  tool: Tool;
  canGovern: boolean;
  onTest: (tool: Tool) => void;
  onToggleReadOnly: (tool: Tool, readOnly: boolean) => void;
  pending: boolean;
}) {
  return (
    <details className="group border-b border-line last:border-0">
      <summary className="flex cursor-pointer list-none items-center gap-3 px-4 py-3 hover:bg-hover [&::-webkit-details-marker]:hidden">
        <ChevronRight
          aria-hidden
          className="size-4 shrink-0 text-ink-3 transition-transform group-open:rotate-90"
        />
        <div className="min-w-0 flex-1">
          <div className="truncate font-mono text-sm text-ink">{tool.name}</div>
          <div className="truncate text-sm text-ink-3">{tool.description || 'No description'}</div>
        </div>
        <ToolRiskIndicator tool={tool} />
      </summary>
      <div className="border-t border-line px-4 py-4">
        <ParamTable schema={tool.input_schema} />
        <div className="mt-4 flex items-center justify-between gap-3">
          <Button variant="ghost" size="sm" onClick={() => onTest(tool)}>
            Test
          </Button>
          {canGovern && (
            <label className="flex shrink-0 items-center gap-2 text-sm text-ink-2">
              Mark read-only
              <Switch
                checked={!tool.side_effecting}
                disabled={pending}
                onCheckedChange={(next) => onToggleReadOnly(tool, next)}
              />
            </label>
          )}
        </div>
      </div>
    </details>
  );
}

function GroupHeader({
  label,
  count,
  description,
  tone,
}: {
  label: string;
  count: number;
  description?: string;
  tone?: 'warn';
}) {
  return (
    <div
      className={cn(
        'flex flex-col gap-1 border-b border-line px-4 py-2.5',
        tone === 'warn' ? 'bg-warn-soft/40' : 'bg-surface-2',
      )}
    >
      <span
        className={cn(
          'text-xs font-semibold tracking-wide uppercase',
          tone === 'warn' ? 'text-warn-ink' : 'text-ink-3',
        )}
      >
        {label} · {count}
      </span>
      {description && <p className="max-w-[560px] text-sm text-ink-2 normal-case">{description}</p>}
    </div>
  );
}

function ToolGroup({
  id,
  label,
  count,
  description,
  tone,
  tools,
  canGovern,
  onTest,
  onToggleReadOnly,
  pendingToolId,
}: {
  id?: string;
  label: string;
  count: number;
  description?: string;
  tone?: 'warn';
  tools: Tool[];
  canGovern: boolean;
  onTest: (tool: Tool) => void;
  onToggleReadOnly: (tool: Tool, readOnly: boolean) => void;
  pendingToolId: string | undefined;
}) {
  if (tools.length === 0) return null;
  return (
    <div id={id} className={id ? 'scroll-mt-20' : undefined}>
      <GroupHeader label={label} count={count} description={description} tone={tone} />
      {tools.map((tool) => (
        <ToolRow
          key={tool.id}
          tool={tool}
          canGovern={canGovern}
          onTest={onTest}
          onToggleReadOnly={onToggleReadOnly}
          pending={pendingToolId === tool.id}
        />
      ))}
    </div>
  );
}

/**
 * "Asks a person" is the group worth sub-grouping (this phase's whole
 * point): every MCP tool starts here, and most servers ship far more of
 * them than the other two groups combined. Splitting on `declaresReadOnly`
 * — a server's own, unverified hint — orders the review and pre-selects a
 * bulk action; it never decides anything by itself (`lib/mcp/tool-annotations.ts`).
 * Sub-headers are visually lighter than `GroupHeader` on purpose, so the
 * three-group structure (Read-only / Asks a person / Changed) still reads
 * as the top level. **Neither sub-header renders unless at least one tool
 * declares read-only**: with nothing to split, "Doesn't say, or says it
 * makes changes · 41" over the whole group tells the reader nothing they
 * can act on. That is the common case today — annotations only arrive on a
 * server's next sync — so an unannotated server must look exactly as it did
 * before this phase.
 */
function AsksPersonGroup({
  tools,
  canGovern,
  onTest,
  onToggleReadOnly,
  onBulkMarkReadOnly,
  pendingToolId,
}: {
  tools: Tool[];
  canGovern: boolean;
  onTest: (tool: Tool) => void;
  onToggleReadOnly: (tool: Tool, readOnly: boolean) => void;
  onBulkMarkReadOnly?: (tools: Tool[]) => void;
  pendingToolId: string | undefined;
}) {
  if (tools.length === 0) return null;

  const readOnlyDeclared = tools.filter(declaresReadOnly);
  const rest = tools.filter((tool) => !declaresReadOnly(tool));

  return (
    <div>
      <GroupHeader
        label="Asks a person"
        count={tools.length}
        description="Before running one of these, the agent stops and asks — on chat and webhook runs only. Editor and API runs aren't gated. Every MCP tool starts here; mark one read-only once you've checked what it does."
      />
      {readOnlyDeclared.length > 0 && (
        <>
          <div className="flex items-center justify-between gap-3 border-b border-line px-4 py-1.5">
            <span className="text-xs font-medium text-ink-3">{readOnlySubgroupLabel(readOnlyDeclared.length)}</span>
            {canGovern && onBulkMarkReadOnly && (
              <Button variant="ghost" size="sm" onClick={() => onBulkMarkReadOnly(readOnlyDeclared)}>
                {markReadOnlyLabel(readOnlyDeclared.length)}
              </Button>
            )}
          </div>
          {readOnlyDeclared.map((tool) => (
            <ToolRow
              key={tool.id}
              tool={tool}
              canGovern={canGovern}
              onTest={onTest}
              onToggleReadOnly={onToggleReadOnly}
              pending={pendingToolId === tool.id}
            />
          ))}
        </>
      )}
      {rest.length > 0 && (
        <>
          {readOnlyDeclared.length > 0 && (
            <div className="border-b border-line px-4 py-1.5">
              <span className="text-xs font-medium text-ink-3">{otherSubgroupLabel(rest.length)}</span>
            </div>
          )}
          {rest.map((tool) => (
            <ToolRow
              key={tool.id}
              tool={tool}
              canGovern={canGovern}
              onTest={onTest}
              onToggleReadOnly={onToggleReadOnly}
              pending={pendingToolId === tool.id}
            />
          ))}
        </>
      )}
    </div>
  );
}

export interface McpServerToolsSectionProps {
  tools: Tool[];
  loading: boolean;
  error: boolean;
  onRetry: () => void;
  canGovern: boolean;
  onTest: (tool: Tool) => void;
  onToggleReadOnly: (tool: Tool, readOnly: boolean) => void;
  pendingToolId: string | undefined;
  /** Bumped by the hero's pending-review Notice ("Review") to isolate and
   *  scroll to the "Changed — paused" group — see `CHANGED_GROUP_ANCHOR`. */
  focusChangedSignal?: number;
  /** The "Asks a person" group's "Says it only reads data" sub-header's
   *  bulk action — called with that sub-group's own (already
   *  search/filter-scoped) tools. The section only ever reports the
   *  candidates; the page owns the dialog and the writes. */
  onBulkMarkReadOnly?: (tools: Tool[]) => void;
}

export function McpServerToolsSection({
  tools,
  loading,
  error,
  onRetry,
  canGovern,
  onTest,
  onToggleReadOnly,
  pendingToolId,
  focusChangedSignal,
  onBulkMarkReadOnly,
}: McpServerToolsSectionProps) {
  const [search, setSearch] = useState('');
  const [risk, setRisk] = useState<RiskFilter>('all');

  useEffect(() => {
    if (!focusChangedSignal) return;
    setRisk('changed');
    setSearch('');
    const frame = requestAnimationFrame(() => {
      document.getElementById(CHANGED_GROUP_ANCHOR)?.scrollIntoView({ behavior: 'smooth', block: 'start' });
    });
    return () => cancelAnimationFrame(frame);
  }, [focusChangedSignal]);

  const changedCount = useMemo(() => tools.filter((t) => toolGroup(t) === 'changed').length, [tools]);
  const asksCount = useMemo(() => tools.filter((t) => toolGroup(t) === 'asks').length, [tools]);
  const readonlyCount = tools.length - changedCount - asksCount;
  const facetCounts: Record<RiskFilter, number> = {
    all: tools.length,
    readonly: readonlyCount,
    asks: asksCount,
    changed: changedCount,
  };

  const needle = search.trim().toLowerCase();
  const visible = useMemo(
    () =>
      tools.filter((tool) => {
        if (!matchesSearch(tool, needle)) return false;
        if (risk === 'all') return true;
        return toolGroup(tool) === risk;
      }),
    [tools, needle, risk],
  );

  const readonlyTools = visible.filter((t) => toolGroup(t) === 'readonly');
  const asksTools = visible.filter((t) => toolGroup(t) === 'asks');
  const changedTools = visible.filter((t) => toolGroup(t) === 'changed');

  return (
    <Section
      density="page"
      icon={Wrench}
      title="Tools"
      count={
        <>
          · {tools.length} tool{tools.length === 1 ? '' : 's'}
          {changedCount > 0 && ` · ${changedCount} need review`}
        </>
      }
      description="Every MCP tool starts here — search or filter by risk to find one."
      anchorId="server-tools"
    >
      <div className="p-5 pb-0">
        <ListToolbar
          search={{ value: search, onChange: setSearch, placeholder: 'Search tools…', label: 'Search tools' }}
        >
          <FilterChipGroup
            aria-label="Risk level"
            items={RISK_FILTERS.map((entry) => ({ value: entry.key, label: entry.label(facetCounts[entry.key]) }))}
            value={risk}
            onChange={setRisk}
          />
        </ListToolbar>
      </div>

      <div className="mt-4">
        {loading ? (
          <div className="flex flex-col gap-2 p-5 pt-0">
            <Skeleton className="h-12 rounded" />
            <Skeleton className="h-12 rounded" />
            <Skeleton className="h-12 rounded" />
          </div>
        ) : error ? (
          <div className="p-5 pt-0">
            <p className="text-sm text-danger-ink">Couldn’t load this server’s tools.</p>
            <Button variant="ghost" className="mt-3" onClick={onRetry}>
              Retry
            </Button>
          </div>
        ) : tools.length === 0 ? (
          <EmptyState
            className="mx-5 mb-5"
            title="No tools yet."
            detail="Sync this server to pull in its tools."
          />
        ) : visible.length === 0 ? (
          <EmptyState
            className="mx-5 mb-5"
            title="No tools match these filters."
            detail="Try a different search or risk filter."
            action={
              <Button
                className="mt-4"
                variant="secondary"
                onClick={() => {
                  setSearch('');
                  setRisk('all');
                }}
              >
                Clear filters
              </Button>
            }
          />
        ) : (
          <div className="border-t border-line">
            <ToolGroup
              label="Read-only"
              count={readonlyTools.length}
              tools={readonlyTools}
              canGovern={canGovern}
              onTest={onTest}
              onToggleReadOnly={onToggleReadOnly}
              pendingToolId={pendingToolId}
            />
            <AsksPersonGroup
              tools={asksTools}
              canGovern={canGovern}
              onTest={onTest}
              onToggleReadOnly={onToggleReadOnly}
              onBulkMarkReadOnly={onBulkMarkReadOnly}
              pendingToolId={pendingToolId}
            />
            <ToolGroup
              id={CHANGED_GROUP_ANCHOR}
              label="Changed — paused"
              count={changedTools.length}
              tone="warn"
              tools={changedTools}
              canGovern={canGovern}
              onTest={onTest}
              onToggleReadOnly={onToggleReadOnly}
              pendingToolId={pendingToolId}
            />
          </div>
        )}
      </div>
    </Section>
  );
}

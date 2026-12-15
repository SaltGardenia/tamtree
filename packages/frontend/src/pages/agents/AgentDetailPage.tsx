/**
 * /agents/:id — configure a reusable agent (P-AGENTS): instructions, model,
 * persona, policies, and skill/tool/knowledge attachments. Every save publishes
 * a new agent version; crews referencing this agent pick up the change.
 *
 *  re-laid the page onto the shared primitives: a `PageHeader`
 * hero with a click-to-edit description, a two-column grid of the
 * config sections and a read-only insights rail, and a plain
 * `StickyActionBar` `[Discard] [Save]` with **no version chrome** —
 * History (phase 3) is now the only surface that says a save publishes an
 * immutable version.
 *
 * Unsaved-work guard unchanged: `beforeunload` covers reload and
 * tab close, and the back link confirms first — it moved into the shell
 * header bar (follow-up) but keeps the guard via `useLeaveGuard`,
 * read by `AppShell`'s click handler at click time so an unstable guard
 * reference (it closes over `dirty`) can't loop the shell into re-rendering.
 * In-app navigation *elsewhere* (the sidebar) is still not blocked —
 * `useBlocker` needs a data router.
 */

import { useQuery } from '@tanstack/react-query';
import { Bot } from 'lucide-react';
import { useEffect, useState } from 'react';
import { useParams } from 'react-router';

import { AgentInitialTile } from '../../components/agents/AgentInitialTile';
import { AgentConfigSections } from '../../components/attachments/AgentConfigSections';
import { useAgentEditor } from '../../components/attachments/useAgentEditor';
import { useAttachmentCatalogs } from '../../components/attachments/useAttachmentCatalogs';
import { TemplateOriginChip } from '../../components/TemplateOriginChip';
import { Button, DETAIL_COLUMN, DETAIL_GRID, DETAIL_PAGE_FRAME_STICKY, DETAIL_PAGE_WRAPPER, DETAIL_RAIL_SCROLLING, MetaBar, PageHeader, Skeleton, StickyActionBar, useToast } from '../../components/ui';
import { useLeaveGuard, usePageHeader } from '../../layouts/AppShell';
import { getAgentInsights } from '../../lib/api/agents';
import { useRecordOpen } from '../../lib/api/search';
import { AgentHeaderActions } from './AgentHeaderActions';
import { AgentInsightsRail } from './AgentInsightsRail';
import { AgentUsagePopover } from './AgentUsagePopover';
import { AgentVersionHistoryWidget } from './AgentVersionHistory';

/**
 * The hero's description, click-to-edit inline — never a modal. Local
 * `draft` so keystrokes don't dirty the form until the field commits (blur or
 * Enter); Escape reverts without touching form state at all.
 */
function DescriptionLede({
  value,
  onChange,
}: {
  value: string;
  onChange: (value: string) => void;
}) {
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(value);

  useEffect(() => {
    if (!editing) setDraft(value);
  }, [value, editing]);

  const commit = () => {
    onChange(draft.trim());
    setEditing(false);
  };

  if (editing) {
    return (
      <input
        autoFocus
        value={draft}
        onChange={(e) => setDraft(e.target.value)}
        onBlur={commit}
        onKeyDown={(e) => {
          if (e.key === 'Enter') {
            e.preventDefault();
            commit();
          }
          if (e.key === 'Escape') {
            setDraft(value);
            setEditing(false);
          }
        }}
        placeholder="What this agent is for"
        aria-label="Description"
        className="w-full max-w-[640px] rounded border border-line bg-surface px-2 py-1 text-lg text-ink-2 focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-brand"
      />
    );
  }

  return (
    <button
      type="button"
      onClick={() => setEditing(true)}
      className="-mx-2 -my-1 rounded px-2 py-1 text-left hover:bg-hover focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-brand"
    >
      {value || <span className="text-ink-3 italic">Add a description…</span>}
    </button>
  );
}

/* The wrapper and grid were private constants here, shadowing the
   exported ones by the same names — same measurements, separately maintained,
   which is how two detail pages end up 40px apart and nobody can say which is
   right. The exports carry the same reasoning (the 1280px cap, the extra width
   going to the rail rather than the editor, and the mandatory `minmax(0, …)`
   that keeps an attachment row's `nowrap` description from blowing the layout
   to ~7700px), plus the one thing the fork could not: the grid is a class, so
   it stacks under a container query below 880px of wrapper. */

/**
 * A loading placeholder shaped like the real two-column layout
 * (config sections | rail), not a bare "Loading…" line — the page's
 * proportions are then stable the moment real content swaps in, instead of
 * the whole viewport reflowing.
 */
function AgentDetailPageSkeleton() {
  return (
    <div className={DETAIL_PAGE_FRAME_STICKY}>
      <div className={DETAIL_PAGE_WRAPPER}>
        <div className="flex flex-col gap-3">
          <Skeleton className="h-4 w-16" />
          <Skeleton className="h-8 w-64" />
        </div>
        <div className={DETAIL_GRID}>
          <div className={DETAIL_COLUMN}>
            <Skeleton className="h-48 rounded" />
            <Skeleton className="h-32 rounded" />
            <Skeleton className="h-32 rounded" />
            <Skeleton className="h-32 rounded" />
            <Skeleton className="h-40 rounded" />
          </div>
          <div className={DETAIL_RAIL_SCROLLING}>
            <Skeleton className="h-32 rounded" />
            <Skeleton className="h-24 rounded" />
            <Skeleton className="h-32 rounded" />
            <Skeleton className="h-24 rounded" />
            <Skeleton className="h-24 rounded" />
          </div>
        </div>
      </div>
    </div>
  );
}

export function AgentDetailPage() {
  const { id = '' } = useParams<{ id: string }>();
  useRecordOpen('agent', id || undefined);
  const { toast } = useToast();
  const { form, set, toggle, attach, picked, discard, save, restore, agentQuery, dirty } =
    useAgentEditor(id);
  const catalogs = useAttachmentCatalogs();
  const insightsQuery = useQuery({
    queryKey: ['agent', id, 'insights'],
    queryFn: () => getAgentInsights(id),
    enabled: Boolean(id),
  });

  useEffect(() => {
    if (!dirty) return;
    const warn = (event: BeforeUnloadEvent) => event.preventDefault();
    window.addEventListener('beforeunload', warn);
    return () => window.removeEventListener('beforeunload', warn);
  }, [dirty]);

  // Follow-up: the shell bar is this page's breadcrumb, `back`
  // naming the listing it hangs under. The last crumb is the record itself —
  // "Agents › Support Lead", not "Agents › Agent Details", because a crumb
  // that says only what *kind* of page this is repeats the crumb before it.
  // The saved name, not the draft: retitling the trail on every keystroke in
  // the name field is motion, not information. `Agent Details` stands in for
  // the one render before the query lands.
  usePageHeader({
    title: agentQuery.data?.name || 'Agent Details',
    icon: Bot,
    back: '/agents',
  });
  // Named rather than inline: the hero's own back control is a plain
  // `<Link>`, which the leave-guard context never sees, so it takes the
  // same function through `PageHeader`'s `back.onClick`.
  const guardLeave = dirty
    ? (event: React.MouseEvent) => {
        if (!window.confirm('Discard unsaved changes?')) event.preventDefault();
      }
    : null;

  useLeaveGuard(guardLeave);

  if (agentQuery.isError) {
    return (
      <div className="p-8">
        <p className="text-sm text-danger-ink">Couldn’t load this agent.</p>
        <Button variant="ghost" className="mt-3" onClick={() => void agentQuery.refetch()}>
          Retry
        </Button>
      </div>
    );
  }
  if (agentQuery.isLoading || !form || !agentQuery.data) {
    return <AgentDetailPageSkeleton />;
  }
  const agent = agentQuery.data;

  return (
    <div className={DETAIL_PAGE_FRAME_STICKY}>
      <div className={DETAIL_PAGE_WRAPPER}>
        <PageHeader
          back={{ to: '/agents', label: 'Agents', onClick: guardLeave ?? undefined }}
          sticky
          eyebrow={
            <div className="flex flex-wrap items-center gap-2">
              <MetaBar
                items={[`v${agent.version}`, <AgentUsagePopover key="usage" agentId={id} />]}
              />
              <TemplateOriginChip kind="Agent" resourceId={id} />
            </div>
          }
          title={
            <span className="flex items-center gap-3">
              <AgentInitialTile agent={agent} />
              {agent.name}
            </span>
          }
          lede={
            <DescriptionLede
              value={form.description}
              onChange={(value) => set('description', value)}
            />
          }
          actions={
            /* Cluster order: `AgentHeaderActions` is Duplicate plus the overflow
               menu, then the one primary last. Save is `disabled` while the form
               is clean rather than absent — a button that appears when you touch
               a field is a button you cannot find before you touch one. */
            <>
              <AgentHeaderActions agentId={id} form={form} />
              <Button
                disabled={!dirty || save.isPending || form.name.trim() === ''}
                onClick={() =>
                  save.mutate(undefined, {
                    onSuccess: () => toast('Saved.', 'success'),
                    onError: () => toast('Could not save. Try again.', 'error'),
                  })
                }
              >
                {save.isPending ? 'Saving…' : 'Save'}
              </Button>
            </>
          }
        />

        <div className={DETAIL_GRID}>
          <AgentConfigSections
            form={form}
            set={set}
            toggle={toggle}
            attach={attach}
            picked={picked}
            agent={agent}
            catalogs={catalogs}
            variant="page"
          />
          <div className={DETAIL_RAIL_SCROLLING}>
            <AgentInsightsRail
              agent={agent}
              insights={insightsQuery.data}
              isLoading={insightsQuery.isLoading}
              isError={insightsQuery.isError}
              modelProfiles={catalogs.models.data?.items}
            />
            <AgentVersionHistoryWidget
              agentId={id}
              currentVersion={agent.version}
              editor={{ restore }}
            />
          </div>
        </div>
      </div>

      <StickyActionBar
        visible={dirty}
        left={
          save.isError ? (
            <span className="text-danger-ink">
              {save.error instanceof Error ? save.error.message : 'Save failed.'}
            </span>
          ) : (
            <span>You have unsaved changes.</span>
          )
        }
        actions={
          /* No Save here — it lives in the sticky hero. This bar is what its
             name says: notice that you have unsaved work, and the way out. */
          <Button variant="ghost" onClick={discard} disabled={save.isPending}>
            Discard
          </Button>
        }
      />
    </div>
  );
}

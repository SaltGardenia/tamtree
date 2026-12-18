/**
 * /tools/servers/:id — an MCP server's detail page.
 * MCP servers are the record on this route
 * family (the `ToolsPage` rebuild); this page is where a server's
 * tools actually get reviewed, tested and marked read-only.
 *
 * Only the description is editable here (inline lede, never a modal)
 * — everything else (auth, credential, tool risk) has its own dedicated
 * action rather than living behind the sticky save bar, so "Save" never
 * means "and also whatever else you touched."
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Info, KeyRound, Settings2, Wrench } from 'lucide-react';
import { useEffect, useState } from 'react';
import { Link, useParams } from 'react-router';

import { Button, ConfirmDialog, DETAIL_COLUMN, DETAIL_GRID, DETAIL_PAGE_FRAME_STICKY, DETAIL_PAGE_WRAPPER, DETAIL_RAIL_SCROLLING, Disclosure, Identifier, IdentityTile, MetaBar, Notice, PageHeader, Section, Skeleton, StatusDot, StickyActionBar, type StatusTone, Timestamp, useToast } from '../../components/ui';
import { CredentialControl } from '../../components/fields/param-fields';
import { useLeaveGuard, usePageHeader } from '../../layouts/AppShell';
import { oauthAuthorizeUrl } from '../../lib/api/credentials';
import { getMcpServersRollup } from '../../lib/mcp/mcp-rollup';
import { authTypeLabel, serverStatusLabel } from '../../lib/mcp/mcp-server-card';
import { useCan } from '../../lib/session';
import { cn } from '../../lib/ui/utils';
import {
  getMcpServer,
  getMcpServerUsage,
  listTools,
  setToolRisk,
  syncMcpServer,
  updateMcpServerCredential,
  updateMcpServerDescription,
  type Tool,
} from '../../lib/api/tools';
import { McpServerHeaderActions } from './McpServerHeaderActions';
import { McpServerRail } from './McpServerRail';
import { McpServerToolsSection } from './McpServerToolsSection';
import { ToolDetailDrawer } from '../ToolDetailDrawer';

const WINDOW_DAYS = 7;

/** The hero's description, click-to-edit inline — same shape as
 *  `AgentDetailPage`'s. Local `draft` so keystrokes don't dirty the page
 *  until the field commits (blur or Enter); Escape reverts clean. */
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
        placeholder="What this server is for"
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

function Fact({ label, value }: { label: React.ReactNode; value: React.ReactNode }) {
  return (
    <div className="flex flex-col gap-1">
      <span className="text-sm text-ink-3">{label}</span>
      <span className="text-sm text-ink">{value}</span>
    </div>
  );
}

function statusTone(status: string): StatusTone {
  if (status === 'healthy') return 'good';
  if (status === 'error') return 'danger';
  if (status === 'pending_review') return 'warn';
  return 'neutral';
}

function McpServerDetailPageSkeleton() {
  return (
    <div className={DETAIL_PAGE_FRAME_STICKY}>
      <div className={DETAIL_PAGE_WRAPPER}>
        <div className="flex flex-col gap-3">
          <Skeleton className="h-4 w-16" />
          <Skeleton className="h-8 w-64" />
        </div>
        <div className={DETAIL_GRID}>
          <div className={DETAIL_COLUMN}>
            <Skeleton className="h-32 rounded" />
            <Skeleton className="h-32 rounded" />
            <Skeleton className="h-64 rounded" />
          </div>
          <div className="flex flex-col gap-4">
            <Skeleton className="h-28 rounded" />
            <Skeleton className="h-28 rounded" />
            <Skeleton className="h-28 rounded" />
          </div>
        </div>
      </div>
    </div>
  );
}

export function McpServerDetailPage() {
  const { id = '' } = useParams<{ id: string }>();
  const { toast } = useToast();
  const queryClient = useQueryClient();
  const canGovern = useCan('write:tools');

  const serverQuery = useQuery({ queryKey: ['mcp-server', id], queryFn: () => getMcpServer(id), enabled: Boolean(id) });
  const toolsQuery = useQuery({
    queryKey: ['tools', 'server', id, 'all'],
    queryFn: () => listTools('all', { mcpServerId: id }),
    enabled: Boolean(id),
  });
  const usageQuery = useQuery({
    queryKey: ['mcp-server', id, 'usage'],
    queryFn: () => getMcpServerUsage(id),
    enabled: Boolean(id),
  });
  const rollupQuery = useQuery({
    queryKey: ['mcp-servers-rollup', WINDOW_DAYS],
    queryFn: () => getMcpServersRollup(WINDOW_DAYS),
    enabled: Boolean(id),
  });

  const [selectedTool, setSelectedTool] = useState<Tool | null>(null);
  const [draft, setDraft] = useState<string | null>(null);
  /* Bumped by the pending-review Notice's "Review" action — the Tools
   * section owns the scroll (it's the one that knows where the "Changed —
   * paused" group actually is, and has to clear its own filter/search first
   * to make sure the group is even in the DOM to scroll to). */
  const [focusChangedSignal, setFocusChangedSignal] = useState(0);

  /* The bulk "mark these read-only" dialog. `bulkCandidates` is
   * the full, original set the dialog was opened for — it never shrinks, so
   * the title/body always name the whole action even mid-retry.
   * `bulkFailed` is whatever failed on the *last* attempt: empty before any
   * attempt, and what the next Confirm click retries (never the full set
   * again — a success must never re-run). `bulkProgress` only covers the
   * run in flight, so the dialog can say "Marking 2 of 3…" during a retry,
   * not "2 of 41". */
  const [bulkCandidates, setBulkCandidates] = useState<Tool[] | null>(null);
  const [bulkFailed, setBulkFailed] = useState<Tool[]>([]);
  const [bulkRunning, setBulkRunning] = useState(false);
  const [bulkProgress, setBulkProgress] = useState({ done: 0, total: 0 });

  const baseline = serverQuery.data?.description ?? '';
  const dirty = draft !== null && draft !== baseline;
  const descriptionValue = draft ?? baseline;

  const save = useMutation({
    mutationFn: (description: string) => updateMcpServerDescription(id, description),
    onSuccess: (updated) => {
      queryClient.setQueryData(['mcp-server', id], updated);
      setDraft(null);
    },
  });

  const toolRisk = useMutation({
    mutationFn: ({ tool, readOnly }: { tool: Tool; readOnly: boolean }) =>
      setToolRisk(tool.id, !readOnly),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: ['tools', 'server', id] }),
    onError: () => toast('Couldn’t change that tool’s risk level.', 'error'),
  });

  const closeBulkDialog = () => {
    setBulkCandidates(null);
    setBulkFailed([]);
    setBulkProgress({ done: 0, total: 0 });
  };

  /* Sequential, not `Promise.all` — 61 parallel PATCHes hammer the server
   * and make "12 of 41" meaningless. A single tool's failure never aborts
   * the run; it's collected and offered back as a retry over only the
   * tools that didn't land, never the whole set again. */
  const runBulkMarkReadOnly = async () => {
    if (!bulkCandidates) return;
    const toRun = bulkFailed.length > 0 ? bulkFailed : bulkCandidates;
    setBulkRunning(true);
    setBulkProgress({ done: 0, total: toRun.length });
    const failed: Tool[] = [];
    for (const tool of toRun) {
      try {
        await setToolRisk(tool.id, false);
      } catch {
        failed.push(tool);
      }
      setBulkProgress((progress) => ({ ...progress, done: progress.done + 1 }));
    }
    setBulkRunning(false);
    setBulkFailed(failed);
    // The successes are real even on a partial failure — show them now
    // rather than waiting for the dialog to close.
    void queryClient.invalidateQueries({ queryKey: ['tools', 'server', id] });
    if (failed.length === 0) {
      toast(`Marked ${toRun.length} tool${toRun.length === 1 ? '' : 's'} read-only.`, 'success');
      closeBulkDialog();
    }
  };

  /* Linking triggers an immediate sync so the server proves the new
   * credential actually works, rather than leaving `status: healthy` sitting
   * stale over an untested link the way it did for Fal.AI. */
  const linkCredential = useMutation({
    mutationFn: (credentialId: string) => updateMcpServerCredential(id, credentialId),
    onSuccess: async (updated) => {
      queryClient.setQueryData(['mcp-server', id], updated);
      try {
        await syncMcpServer(id);
        toast('Credential linked and synced.', 'success');
      } catch {
        toast('Credential linked, but the sync failed — try Sync from the header.', 'error');
      }
      void queryClient.invalidateQueries({ queryKey: ['tools', 'server', id] });
      void queryClient.invalidateQueries({ queryKey: ['mcp-servers-rollup'] });
    },
    onError: () => toast('Couldn’t link that credential. Try again.', 'error'),
  });

  useEffect(() => {
    if (!dirty) return;
    const warn = (event: BeforeUnloadEvent) => event.preventDefault();
    window.addEventListener('beforeunload', warn);
    return () => window.removeEventListener('beforeunload', warn);
  }, [dirty]);

  usePageHeader({
    title: serverQuery.data?.name || 'MCP Server Details',
    icon: Wrench,
    back: '/tools',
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

  if (serverQuery.isError) {
    return (
      <div className="p-8">
        <p className="text-sm text-danger-ink">Couldn’t load this server.</p>
        <Button variant="ghost" className="mt-3" onClick={() => void serverQuery.refetch()}>
          Retry
        </Button>
      </div>
    );
  }
  if (serverQuery.isLoading || !serverQuery.data) return <McpServerDetailPageSkeleton />;
  const server = serverQuery.data;

  const tools = toolsQuery.data?.items ?? [];
  const usage = usageQuery.data?.items ?? [];
  const rollupItem = rollupQuery.data?.items.find((item) => item.server_id === server.id);
  const changedCount = tools.filter((t) => t.review_status !== 'approved').length;

  return (
    <div className={DETAIL_PAGE_FRAME_STICKY}>
      <div className={DETAIL_PAGE_WRAPPER}>
        <PageHeader
          back={{ to: '/tools', label: 'Tools', onClick: guardLeave ?? undefined }}
          sticky
          eyebrow={
            <MetaBar
              items={[
                <StatusDot key="status" tone={statusTone(server.status)} label={serverStatusLabel(server.status)} />,
                authTypeLabel(server.auth_type),
                `${server.tool_count} tool${server.tool_count === 1 ? '' : 's'}`,
                server.last_sync_at ? (
                  <span key="synced">
                    synced <Timestamp iso={server.last_sync_at} format="relative" />
                  </span>
                ) : (
                  'never synced'
                ),
              ]}
            />
          }
          title={
            <span className="flex items-center gap-3">
              <IdentityTile id={server.id} label={server.name} />
              {server.name}
            </span>
          }
          lede={<DescriptionLede value={descriptionValue} onChange={setDraft} />}
          actions={
            /* Cluster order: the header actions (Sync, Disconnect, the overflow
               menu), then the one primary last. Save is `disabled` while the
               form is clean rather than absent. */
            <>
              <McpServerHeaderActions
                server={server}
                usage={usage}
                usageLoading={usageQuery.isLoading}
                needsReviewCount={changedCount}
              />
              <Button
                disabled={!dirty || save.isPending}
                onClick={() =>
                  save.mutate(descriptionValue, {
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

        {(server.status === 'pending_review' || changedCount > 0) && (
          <Notice
            tone="warn"
            title={
              toolsQuery.data
                ? `${changedCount} tool${changedCount === 1 ? '' : 's'} changed and need your review.`
                : 'Tools changed and need your review.'
            }
            actions={
              changedCount > 0 && (
                <Button
                  variant="ghost"
                  size="sm"
                  onClick={() => setFocusChangedSignal((signal) => signal + 1)}
                >
                  Review
                </Button>
              )
            }
          >
            Agents can’t use them until an admin re-approves the server.
          </Notice>
        )}

        {server.auth_status === 'unlinked' && (
          <Notice
            tone="warn"
            title="This server lost its credential and is making unauthenticated calls."
            actions={
              <Button
                variant="ghost"
                size="sm"
                onClick={() =>
                  document.getElementById('server-auth')?.scrollIntoView({ behavior: 'smooth', block: 'start' })
                }
              >
                Link a credential
              </Button>
            }
          >
            Its tools may be failing silently until it’s relinked.
          </Notice>
        )}

        <div className={DETAIL_GRID}>
          <div className={DETAIL_COLUMN}>
            <Section
              density="page"
              icon={Info}
              title="About"
              description="What this server is and where it connects to."
              anchorId="server-about"
            >
              <div className="grid grid-cols-2 gap-4 p-5">
                <Fact label="Endpoint" value={<Identifier className="break-all">{server.url}</Identifier>} />
                <Fact label="Auth type" value={authTypeLabel(server.auth_type)} />
                <Fact
                  label="Credential"
                  value={
                    server.auth_status === 'linked' ? (
                      <Link to={`/credentials?id=${server.credential_id}`} className="text-brand-ink hover:underline">
                        Manage in Credentials
                      </Link>
                    ) : server.auth_status === 'unlinked' ? (
                      <span className="text-danger-ink">Lost its credential — see Authentication.</span>
                    ) : (
                      'No credential — this server is public.'
                    )
                  }
                />
                <Fact
                  label="Last synced"
                  value={
                    server.last_sync_at ? (
                      <Timestamp iso={server.last_sync_at} format="relative" />
                    ) : (
                      'Never synced'
                    )
                  }
                />
                {server.last_error && (
                  <Fact label="Last error" value={<span className="text-danger-ink">{server.last_error}</span>} />
                )}
              </div>
            </Section>

            <Section
              density="page"
              icon={KeyRound}
              title="Authentication"
              description="How this server proves who it is."
              anchorId="server-auth"
            >
              <div className="flex flex-col gap-4 p-5">
                <div className="grid grid-cols-2 gap-4">
                  <Fact label="Auth type" value={authTypeLabel(server.auth_type)} />
                  <Fact
                    label="Credential"
                    value={
                      server.auth_status === 'linked' ? (
                        <Link to={`/credentials?id=${server.credential_id}`} className="text-brand-ink hover:underline">
                          View credential
                        </Link>
                      ) : server.auth_status === 'unlinked' ? (
                        <span className="text-danger-ink">Lost its credential</span>
                      ) : (
                        "This server doesn't use a credential."
                      )
                    }
                  />
                </div>
                {server.auth_type === 'oauth2' && server.credential_id && (
                  <Button
                    variant="ghost"
                    className="self-start"
                    onClick={() => window.location.assign(oauthAuthorizeUrl(server.credential_id!))}
                  >
                    Reconnect
                  </Button>
                )}
                {canGovern && (
                  <div className="flex flex-col gap-1.5 border-t border-line pt-4">
                    <span className="text-sm text-ink-3">
                      {server.credential_id ? 'Relink' : 'Link'} a credential
                    </span>
                    <CredentialControl
                      value={server.credential_id}
                      onChange={(value) => linkCredential.mutate(String(value))}
                      label="Credential"
                    />
                  </div>
                )}
              </div>
            </Section>

            <McpServerToolsSection
              tools={tools}
              loading={toolsQuery.isLoading}
              error={toolsQuery.isError}
              onRetry={() => void toolsQuery.refetch()}
              canGovern={canGovern}
              onTest={setSelectedTool}
              onToggleReadOnly={(tool, readOnly) => toolRisk.mutate({ tool, readOnly })}
              pendingToolId={toolRisk.isPending ? toolRisk.variables?.tool.id : undefined}
              focusChangedSignal={focusChangedSignal}
              onBulkMarkReadOnly={(candidates) => {
                setBulkCandidates(candidates);
                setBulkFailed([]);
                setBulkProgress({ done: 0, total: 0 });
              }}
            />

            <Disclosure
              icon={Settings2}
              title="Advanced"
              description="You usually don't need to touch these."
            >
              <div className="grid grid-cols-2 gap-4">
                <Fact label="Server ID" value={<Identifier>{server.id}</Identifier>} />
                <Fact label="Tool kind" value={<Identifier>mcp_external</Identifier>} />
              </div>
            </Disclosure>
          </div>

          <div className={DETAIL_RAIL_SCROLLING}>
            <McpServerRail
              server={server}
              tools={tools}
              toolsLoading={toolsQuery.isLoading}
              usage={usage}
              usageLoading={usageQuery.isLoading}
              usageError={usageQuery.isError}
              rollupItem={rollupItem}
              rollupLoading={rollupQuery.isLoading}
              rollupError={rollupQuery.isError}
              windowDays={WINDOW_DAYS}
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
          /* No Save here — it lives in the sticky hero. */
          <Button variant="ghost" onClick={() => setDraft(null)} disabled={save.isPending}>
            Discard
          </Button>
        }
      />

      <ToolDetailDrawer
        tool={selectedTool}
        open={selectedTool !== null}
        onClose={() => setSelectedTool(null)}
        canGovern={canGovern}
      />

      <ConfirmDialog
        isOpen={bulkCandidates !== null}
        onClose={closeBulkDialog}
        onConfirm={() => void runBulkMarkReadOnly()}
        title={
          bulkCandidates
            ? `Mark ${bulkCandidates.length} tool${bulkCandidates.length === 1 ? '' : 's'} read-only?`
            : ''
        }
        description={
          bulkCandidates
            ? `These ${bulkCandidates.length} tool${bulkCandidates.length === 1 ? '' : 's'} say they only read data. Tamtree hasn’t verified that — check anything you don’t recognise.`
            : undefined
        }
        confirmLabel={
          bulkFailed.length === 0
            ? 'Mark them read-only'
            : bulkFailed.length === 1
              ? 'Retry the one that failed'
              : `Retry the ${bulkFailed.length} that failed`
        }
        isConfirming={bulkRunning}
      >
        {bulkCandidates && (
          <div className="flex flex-col gap-2">
            {bulkRunning && (
              <p className="text-sm text-ink-3">
                Marking {bulkProgress.done} of {bulkProgress.total}…
              </p>
            )}
            {!bulkRunning && bulkFailed.length > 0 && (
              <p className="text-sm text-danger-ink">
                {bulkFailed.length} tool{bulkFailed.length === 1 ? '' : 's'} didn’t apply — check below, then retry.
              </p>
            )}
            <ul className="max-h-64 overflow-y-auto rounded border border-line">
              {bulkCandidates.map((tool) => {
                const failedNow = bulkFailed.some((f) => f.id === tool.id);
                return (
                  <li
                    key={tool.id}
                    className={cn(
                      'flex flex-col gap-0.5 border-b border-line px-3 py-2 last:border-0',
                      failedNow && 'bg-danger-soft/40',
                    )}
                  >
                    <span className="font-mono text-sm text-ink">{tool.name}</span>
                    {tool.description && <span className="text-xs text-ink-3">{tool.description}</span>}
                    {failedNow && <span className="text-xs text-danger-ink">Didn’t apply.</span>}
                  </li>
                );
              })}
            </ul>
          </div>
        )}
      </ConfirmDialog>
    </div>
  );
}

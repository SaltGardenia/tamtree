/**
 * McpServerDetailPage's rail: four
 * read-only widgets — Connection, Tools, Used by, Activity, plus
 * `McpServerRailEmpty` at the bottom of this file — the same four for
 * `/tools/servers/new`, before there is a server to measure. Every number is
 * measured, never estimated; the Activity widget is omitted entirely
 * when the caller has no rollup item to show (the rollup contract
 * is green, so this only happens while
 * the rollup fetch is still in flight or has failed).
 */

import { Activity, Cable, Users, Wrench } from 'lucide-react';
import { Link } from 'react-router';

import { RailEmpty, RailStat, RailWidget, Skeleton, Sparkline, Timestamp } from '../../components/ui';
import type { McpServerRollupItem } from '../../lib/mcp/mcp-rollup';
import { authTypeLabel } from '../../lib/mcp/mcp-server-card';
import type { McpServer, McpServerUsageAgent, Tool } from '../../lib/api/tools';

const nf = new Intl.NumberFormat('en-US');

export interface McpServerRailProps {
  server: McpServer;
  tools: Tool[];
  toolsLoading: boolean;
  usage: McpServerUsageAgent[];
  usageLoading: boolean;
  usageError: boolean;
  rollupItem: McpServerRollupItem | undefined;
  rollupLoading: boolean;
  rollupError: boolean;
  windowDays: number;
}

export function McpServerRail({
  server,
  tools,
  toolsLoading,
  usage,
  usageLoading,
  usageError,
  rollupItem,
  rollupLoading,
  rollupError,
  windowDays,
}: McpServerRailProps) {
  const changed = tools.filter((t) => t.review_status !== 'approved').length;
  const asks = tools.filter((t) => t.review_status === 'approved' && t.side_effecting).length;
  const readonly = tools.length - changed - asks;
  const hasCalls = (rollupItem?.calls_by_day ?? []).some((v) => v > 0);

  return (
    <div className="flex flex-col gap-4">
      <RailWidget icon={Cable} label="Connection">
        <RailStat label="Status" value={server.status === 'healthy' ? 'Healthy' : server.status} />
        <RailStat label="Auth" value={authTypeLabel(server.auth_type)} />
        <RailStat
          label="Last synced"
          value={
            server.last_sync_at ? <Timestamp iso={server.last_sync_at} format="relative" /> : 'Never'
          }
        />
        {server.last_error && (
          <RailStat label="Last error" value={<span className="text-danger-ink">{server.last_error}</span>} />
        )}
      </RailWidget>

      <RailWidget icon={Wrench} label="Tools">
        {toolsLoading ? (
          <Skeleton className="h-16 rounded" />
        ) : (
          <>
            <RailStat label="Total" value={nf.format(tools.length)} />
            <RailStat label="Read-only" value={nf.format(readonly)} />
            <RailStat label="Asks a person" value={nf.format(asks)} />
            <RailStat label="Changed" value={nf.format(changed)} />
          </>
        )}
      </RailWidget>

      <RailWidget icon={Users} label="Used by" right={`${usage.length} agent${usage.length === 1 ? '' : 's'}`}>
        {usageLoading ? (
          <Skeleton className="h-12 rounded" />
        ) : usageError ? (
          <p className="text-sm text-danger-ink">Couldn’t load usage.</p>
        ) : usage.length === 0 ? (
          <RailEmpty>Not used by any agent yet</RailEmpty>
        ) : (
          <div className="flex flex-col">
            {usage.map((agent) => (
              <Link
                key={agent.agent_id}
                to={`/agents/${agent.agent_id}`}
                className="flex items-center gap-2 border-t border-line py-1.5 text-sm text-ink first:border-0 hover:text-brand-ink"
              >
                <span className="min-w-0 truncate">{agent.name}</span>
              </Link>
            ))}
          </div>
        )}
      </RailWidget>

      <RailWidget icon={Activity} label="Activity" right={`${windowDays} days`}>
        {rollupLoading && !rollupItem ? (
          <Skeleton className="h-16 rounded" />
        ) : rollupError && !rollupItem ? (
          <p className="text-sm text-danger-ink">Couldn’t load activity.</p>
        ) : !rollupItem || rollupItem.calls === 0 ? (
          <RailEmpty>No calls in the last {windowDays} days</RailEmpty>
        ) : (
          <>
            <RailStat label="Calls" value={nf.format(rollupItem.calls)} />
            {hasCalls && (
              <div className="mt-2">
                <Sparkline
                  className="w-full"
                  values={rollupItem.calls_by_day}
                  ariaLabel={`${rollupItem.calls} call${rollupItem.calls === 1 ? '' : 's'} over the last ${windowDays} days`}
                  formatValue={(v) => `${v} call${v === 1 ? '' : 's'}`}
                />
              </div>
            )}
            {rollupItem.last_call_at && (
              <RailStat label="Last call" value={<Timestamp iso={rollupItem.last_call_at} format="relative" />} />
            )}
          </>
        )}
      </RailWidget>
    </div>
  );
}

/**
 * The same four widgets, for `/tools/servers/new` — the server does not exist
 * yet, so every body is that widget's empty state (an empty state, never
 * a zero). It lives beside the real rail so a widget added to one is a visibly
 * missing widget in the other.
 *
 * Auth is the one line already knowable: it is the method the form has
 * selected, rendered through the same `authTypeLabel` the detail page uses.
 */
export function McpServerRailEmpty({ authType }: { authType: string }) {
  return (
    <div className="flex flex-col gap-4">
      <RailWidget icon={Cable} label="Connection">
        <RailStat label="Auth" value={authTypeLabel(authType)} />
        <RailEmpty>Not connected yet</RailEmpty>
      </RailWidget>

      <RailWidget icon={Wrench} label="Tools">
        <RailEmpty>Nothing synced yet</RailEmpty>
      </RailWidget>

      <RailWidget icon={Users} label="Used by">
        <RailEmpty>Not used by any agent yet</RailEmpty>
      </RailWidget>

      <RailWidget icon={Activity} label="Activity">
        <RailEmpty>Nothing has run yet</RailEmpty>
      </RailWidget>
    </div>
  );
}

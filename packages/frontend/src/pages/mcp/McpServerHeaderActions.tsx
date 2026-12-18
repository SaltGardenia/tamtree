/**
 * McpServerDetailPage's hero actions:
 * Sync (ghost) + Approve changes (soft, shown whenever there's
 * something to approve — see `needsReviewCount` below) + an overflow Menu
 * holding the one destructive action, Disconnect — mirroring
 * `AgentHeaderActions`' usage-aware confirm (`AgentHeaderActions.tsx`): a
 * used server requires typing its name, and confirm stays disabled until the
 * usage query settles so a used server can't slip through the simple-confirm
 * path on a slow connection.
 */

import { useMutation, useQueryClient } from '@tanstack/react-query';
import { MoreHorizontal, RefreshCw, ShieldCheck, Unplug } from 'lucide-react';
import { useState } from 'react';
import { useNavigate } from 'react-router';

import { Button, ConfirmDialog, Menu, MenuContent, MenuItem, MenuTrigger, Tooltip, useToast } from '../../components/ui';
import {
  approveMcpServer,
  deleteMcpServer,
  syncMcpServer,
  type McpServer,
  type McpServerUsageAgent,
} from '../../lib/api/tools';

export interface McpServerHeaderActionsProps {
  server: McpServer;
  usage: McpServerUsageAgent[];
  usageLoading: boolean;
  /** Count of tools with `review_status !== 'approved'`, from the page's own
   *  tools fetch — the authoritative signal. `server.status` normally tracks
   *  it (`mcp_sync.py` flips both together), but nothing enforces that
   *  coupling at the data layer, so the action stays reachable even if a
   *  server ends up with pending-review tools while its own status reads
   *  something else (seed data can already produce this). */
  needsReviewCount: number;
}

export function McpServerHeaderActions({
  server,
  usage,
  usageLoading,
  needsReviewCount,
}: McpServerHeaderActionsProps) {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const { toast } = useToast();
  const [disconnecting, setDisconnecting] = useState(false);

  const invalidate = () => {
    void queryClient.invalidateQueries({ queryKey: ['mcp-server', server.id] });
    void queryClient.invalidateQueries({ queryKey: ['mcp-servers-rollup'] });
    void queryClient.invalidateQueries({ queryKey: ['tools', 'server', server.id] });
  };

  const sync = useMutation({
    mutationFn: () => syncMcpServer(server.id),
    onSuccess: (result) => {
      toast(
        `Synced — ${result.created} new · ${result.updated} updated · ${result.pending_review} need review`,
        'success',
      );
      invalidate();
    },
    onError: () => toast('Couldn’t sync that server — check it’s reachable and try again.', 'error'),
  });

  const approve = useMutation({
    mutationFn: () => approveMcpServer(server.id),
    onSuccess: () => {
      toast('Changes approved — those tools are live again.', 'success');
      invalidate();
    },
    onError: () => toast('Couldn’t approve the changes — refresh and try again.', 'error'),
  });

  const remove = useMutation({
    mutationFn: () => deleteMcpServer(server.id),
    onSuccess: () => {
      toast(`Disconnected “${server.name}”.`, 'success');
      void navigate('/tools');
    },
    onError: () => toast('Couldn’t disconnect that server — refresh and try again.', 'error'),
  });

  return (
    <>
      <Button
        variant="ghost"
        onClick={() => sync.mutate()}
        disabled={sync.isPending}
        icon={<RefreshCw className="h-4 w-4" aria-hidden />}
      >
        {sync.isPending ? 'Syncing…' : 'Sync'}
      </Button>
      {(server.status === 'pending_review' || needsReviewCount > 0) && (
        <Button
          variant="secondary"
          onClick={() => approve.mutate()}
          disabled={approve.isPending}
          icon={<ShieldCheck className="h-4 w-4" aria-hidden />}
        >
          {approve.isPending ? 'Approving…' : 'Approve changes'}
        </Button>
      )}
      <Menu>
        <Tooltip content={`More actions for ${server.name}`}>
          <MenuTrigger asChild>
            <button
              type="button"
              aria-label={`More actions for ${server.name}`}
              className="rounded-btn bg-surface p-1.5 text-ink-3 hover:bg-hover hover:text-ink"
            >
              <MoreHorizontal size={15} aria-hidden />
            </button>
          </MenuTrigger>
        </Tooltip>
        <MenuContent align="end">
          <MenuItem danger icon={<Unplug className="h-4 w-4" aria-hidden />} onSelect={() => setDisconnecting(true)}>
            Disconnect
          </MenuItem>
        </MenuContent>
      </Menu>

      <ConfirmDialog
        isOpen={disconnecting}
        onClose={() => setDisconnecting(false)}
        onConfirm={() => remove.mutate()}
        title={`Disconnect “${server.name}”?`}
        description={
          usage.length > 0
            ? `${usage.length} agent${usage.length === 1 ? '' : 's'} currently use tools from this server — they'll lose access immediately.`
            : "This can’t be undone — its tools stop working for every agent that uses them."
        }
        confirmLabel="Disconnect"
        danger
        isConfirming={remove.isPending || usageLoading}
        error={remove.isError ? 'Couldn’t disconnect that server — refresh and try again.' : null}
        requireTypedConfirmation={usage.length > 0 ? server.name : undefined}
      >
        {usage.length > 0 && (
          <ul className="list-disc pl-5 text-sm text-ink-2">
            {usage.map((agent) => (
              <li key={agent.agent_id}>{agent.name}</li>
            ))}
          </ul>
        )}
      </ConfirmDialog>
    </>
  );
}

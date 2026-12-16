/**
 * Create-in-place drawer for connecting an MCP server —
 * opens over the agent page's Tools `PickerDialog` via its "Connect an MCP
 * server" footer link, replacing the old deep-link to `/tools`.
 *
 * Three stages, tracked directly (not a formal state machine - three flags
 * read more plainly than a union type here):
 *  1. **form** - name/url/auth fields, `createMcpServer`.
 *  2. **oauth-pending** - only when the created server returns an
 *     `authorize_url`. Opens it in a **new tab** (`window.open`, not
 *     `ToolsPage`'s today's `window.location.href`, which would navigate the
 *     whole app away and lose the open picker) and shows a Sync retry button
 *     - there is no webhook telling the drawer the user finished signing in.
 *  3. **result** - `syncMcpServer`'s `{created, updated, pending_review}`
 *     summary + a "Review tools" deep link, same copy `ToolsPage` already
 *     shows after a manual sync.
 *
 * Non-OAuth servers auto-sync immediately on create (skipping the separate
 * manual "Sync" click `ToolsPage` still requires today) straight to stage 3.
 *
 * `onConnected` fires once sync succeeds (either path) so the caller can
 * auto-expand the new server's group in the still-open tools picker -
 * deliberately never auto-stages a tool: connecting a server offers no
 * single obvious tool to pre-check (unlike a single new persona/model/KB).
 */

import { useEffect, useState } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { Link } from 'react-router';

import { createMcpServer, syncMcpServer, type McpServer } from '../../lib/api/tools';
import { Button, SlidePanel } from '../ui';
import {
  EMPTY_MCP_CONNECT_FORM,
  McpConnectFields,
  mcpConnectFormCanConnect,
} from './McpConnectFields';

const FORM_ID = 'connect-mcp-drawer-form';

export function ConnectMcpServerDrawer({
  isOpen,
  onClose,
  onConnected,
}: {
  isOpen: boolean;
  onClose: () => void;
  onConnected: (serverId: string) => void;
}) {
  const queryClient = useQueryClient();
  const [form, setForm] = useState(EMPTY_MCP_CONNECT_FORM);
  const [connectedServer, setConnectedServer] = useState<McpServer | null>(null);
  const [awaitingOAuth, setAwaitingOAuth] = useState(false);
  const [syncSummary, setSyncSummary] = useState<string | null>(null);

  // Every open starts clean - a cancelled visit's state must not leak into
  // the next one (PickerDialog's own reset-on-open precedent).
  useEffect(() => {
    if (isOpen) {
      setForm(EMPTY_MCP_CONNECT_FORM);
      setConnectedServer(null);
      setAwaitingOAuth(false);
      setSyncSummary(null);
    }
  }, [isOpen]);

  const invalidate = () => {
    void queryClient.invalidateQueries({ queryKey: ['tools'] });
    void queryClient.invalidateQueries({ queryKey: ['mcp-servers'] });
  };

  const sync = useMutation({
    mutationFn: (id: string) => syncMcpServer(id),
    onSuccess: (result, id) => {
      setAwaitingOAuth(false);
      setSyncSummary(
        `Synced — ${result.created} new · ${result.updated} updated · ${result.pending_review} need review`,
      );
      invalidate();
      onConnected(id);
    },
  });

  const connect = useMutation({
    mutationFn: () =>
      createMcpServer({
        name: form.name.trim(),
        url: form.url.trim(),
        auth_type: form.auth_type,
        auth: form.auth_type === 'none' ? undefined : form.auth,
      }),
    onSuccess: (server) => {
      setConnectedServer(server);
      if (server.authorize_url) {
        window.open(server.authorize_url, '_blank', 'noopener,noreferrer');
        setAwaitingOAuth(true);
        return;
      }
      sync.mutate(server.id);
    },
  });

  const done = () => {
    setForm(EMPTY_MCP_CONNECT_FORM);
    setConnectedServer(null);
    setAwaitingOAuth(false);
    setSyncSummary(null);
    onClose();
  };

  const canConnect = mcpConnectFormCanConnect(form);

  return (
    <SlidePanel
      isOpen={isOpen}
      onClose={connectedServer ? done : onClose}
      title="Connect an MCP server"
      subtitle="Bring in tools from any MCP-compatible service."
      footer={
        !connectedServer ? (
          <>
            <Button variant="ghost" onClick={onClose}>
              Cancel
            </Button>
            <Button type="submit" form={FORM_ID} disabled={!canConnect || connect.isPending}>
              {form.auth_type === 'oauth2' ? 'Save & sign in' : 'Connect & sync'}
            </Button>
          </>
        ) : syncSummary ? (
          <Button onClick={done}>Done</Button>
        ) : awaitingOAuth ? (
          <>
            <Button variant="ghost" onClick={done}>
              Close
            </Button>
            <Button onClick={() => sync.mutate(connectedServer.id)} disabled={sync.isPending}>
              Sync
            </Button>
          </>
        ) : null
      }
    >
      {!connectedServer && (
        <>
          <p className="mb-4 text-sm text-ink-3">
            Secure (https) addresses only — tools sync when you connect, and changed tools pause
            until you approve them.
          </p>
          <McpConnectFields
            formId={FORM_ID}
            form={form}
            onChange={setForm}
            onSubmit={() => connect.mutate()}
            error={
              connect.isError
                ? `Couldn’t connect — ${connect.error instanceof Error ? connect.error.message : 'please try again.'}`
                : null
            }
            oauthHint="You'll be sent to sign in, in a new tab, then brought back here to sync."
          />
        </>
      )}

      {connectedServer && syncSummary && (
        <div className="flex flex-col gap-2 text-sm text-ink">
          <p>{syncSummary}</p>
          <p className="text-ink-3">
            <Link to="/tools" className="text-brand-ink hover:underline">
              Review tools
            </Link>{' '}
            that need approval before agents can use them.
          </p>
        </div>
      )}

      {connectedServer && awaitingOAuth && (
        <div className="flex flex-col gap-2 text-sm text-ink">
          <p>
            Finish signing in to <span className="font-medium">{connectedServer.name}</span> in the
            tab that just opened, then click <span className="font-medium">Sync</span>.
          </p>
          {sync.isError && (
            <p className="text-danger-ink">Couldn’t sync yet — finish signing in and try again.</p>
          )}
        </div>
      )}

      {connectedServer && !syncSummary && !awaitingOAuth && (
        <p className="text-sm text-ink-3">Syncing…</p>
      )}
    </SlidePanel>
  );
}

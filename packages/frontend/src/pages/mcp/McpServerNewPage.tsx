/**
 * /tools/servers/new — connecting a server, before the server exists.
 *
 * This replaces `ToolsPage`'s `ConnectMcpServerDrawer`, which was the one
 * documented deviation in that page's header comment: a slide-over, kept
 * because the OAuth round-trip could not happen in an inline three-field
 * create. A page does not need the exemption — it is the same shape
 * `/agents/new` and `/skills/new` already are, it survives a reload, and the
 * URL is something you can hand to the person who actually holds the API key.
 *
 * **The drawer is not deleted.** It still opens over the agent page's tools
 * `PickerDialog` (`AgentConfigSections`), where navigating away would
 * throw away the picker and the unsaved agent behind it. Both render the same
 * `AUTH_FIELDS` table from `McpConnectFields`, so the fields cannot drift; only
 * the container differs.
 *
 * Three stages, tracked the way the drawer tracks them — flags, not a union,
 * because three of them read more plainly here too:
 *  1. **form** — name/url/auth, `createMcpServer`.
 *  2. **oauth-pending** — only when the created server returns an
 *     `authorize_url`. Opened in a **new tab** rather than as a full-page
 *     redirect: the callback lands on `/credentials?oauth=connected`
 *     (`oauth_api.py:_connected_redirect`), so redirecting the whole window
 *     would strand a created-but-never-synced server and leave the person who
 *     made it somewhere else entirely. The hero primary becomes Sync, which is
 *     the only thing left to do.
 *  3. **done** — sync's `{created, updated, pending_review}` summary rides a
 *     toast onto `/tools/servers/:id`, where reviewing those tools happens.
 *
 * Non-OAuth servers sync on create and go straight to stage 3.
 */

import { useMutation, useQueryClient } from '@tanstack/react-query';
import { KeyRound, Server, Wrench } from 'lucide-react';
import { useEffect, useState } from 'react';
import { useNavigate } from 'react-router';

import {
  AUTH_FIELDS,
  EMPTY_MCP_CONNECT_FORM,
  mcpConnectFormCanConnect,
  type McpConnectFormState,
} from '../../components/create/McpConnectFields';
import {
  Button,
  DETAIL_COLUMN,
  DETAIL_GRID,
  DETAIL_PAGE_FRAME,
  DETAIL_PAGE_WRAPPER,
  DETAIL_RAIL_SCROLLING,
  Field,
  Input,
  Notice,
  PageHeader,
  Section,
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
  useToast,
} from '../../components/ui';
import { useLeaveGuard, usePageHeader } from '../../layouts/AppShell';
import { createMcpServer, syncMcpServer, type McpAuthType, type McpServer } from '../../lib/api/tools';
import { McpServerRailEmpty } from './McpServerRail';

const AUTH_OPTIONS: { value: McpAuthType; label: string }[] = [
  { value: 'none', label: 'None — public server' },
  { value: 'api_key', label: 'API key' },
  { value: 'bearer', label: 'Bearer token' },
  { value: 'oauth2', label: 'OAuth 2.0 — sign in' },
];

export function McpServerNewPage() {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const { toast } = useToast();

  const [form, setForm] = useState<McpConnectFormState>(EMPTY_MCP_CONNECT_FORM);
  const [connected, setConnected] = useState<McpServer | null>(null);
  const [awaitingOAuth, setAwaitingOAuth] = useState(false);

  const set = <K extends keyof McpConnectFormState>(key: K, value: McpConnectFormState[K]) =>
    setForm((current) => ({ ...current, [key]: value }));

  const invalidate = () => {
    void queryClient.invalidateQueries({ queryKey: ['mcp-servers'] });
    void queryClient.invalidateQueries({ queryKey: ['mcp-servers-rollup'] });
    void queryClient.invalidateQueries({ queryKey: ['tools'] });
  };

  const sync = useMutation({
    mutationFn: (id: string) => syncMcpServer(id),
    onSuccess: (result, id) => {
      setAwaitingOAuth(false);
      invalidate();
      toast(
        `Synced — ${result.created} new · ${result.updated} updated · ${result.pending_review} need review`,
        'success',
      );
      // `replace`, so Back from the server goes to the listing rather than to a
      // connect form for a server that now exists.
      navigate(`/tools/servers/${id}`, { replace: true });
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
      setConnected(server);
      invalidate();
      if (server.authorize_url) {
        window.open(server.authorize_url, '_blank', 'noopener,noreferrer');
        setAwaitingOAuth(true);
        return;
      }
      sync.mutate(server.id);
    },
  });

  const canConnect = mcpConnectFormCanConnect(form);
  const syncing = sync.isPending || (connected !== null && !awaitingOAuth && !sync.isError);

  /* Typed-but-unconnected work is still work. `connected` gates the guards off
     once the POST lands — the server exists from that point, so leaving the
     page loses nothing that was not already saved. */
  const dirty =
    connected === null && (form.name.trim() !== '' || form.url.trim() !== '');
  useEffect(() => {
    if (!dirty) return;
    const warn = (event: BeforeUnloadEvent) => event.preventDefault();
    window.addEventListener('beforeunload', warn);
    return () => window.removeEventListener('beforeunload', warn);
  }, [dirty]);

  usePageHeader({ title: 'Connect MCP Server', icon: Wrench, back: '/tools' });
  // Named rather than inline: the hero's own back control is a plain `<Link>`,
  // which the leave-guard context never sees, so it takes the same function
  // through `PageHeader`'s `back.onClick`.
  const guardLeave = dirty
    ? (event: React.MouseEvent) => {
        if (!window.confirm('Discard this connection?')) event.preventDefault();
      }
    : null;

  useLeaveGuard(guardLeave);

  const primary = awaitingOAuth ? (
    <Button onClick={() => connected && sync.mutate(connected.id)} disabled={sync.isPending}>
      {sync.isPending ? 'Syncing…' : 'Sync tools'}
    </Button>
  ) : (
    <Button
      disabled={!canConnect || connect.isPending || syncing}
      onClick={() => (sync.isError && connected ? sync.mutate(connected.id) : connect.mutate())}
    >
      {sync.isError && connected
        ? 'Retry sync'
        : connect.isPending
          ? 'Connecting…'
          : syncing
            ? 'Syncing…'
            : form.auth_type === 'oauth2'
              ? 'Save & sign in'
              : 'Connect & sync'}
    </Button>
  );

  return (
    <div className={DETAIL_PAGE_FRAME}>
      <div className={DETAIL_PAGE_WRAPPER}>
        <PageHeader
          back={{ to: '/tools', label: 'Tools', onClick: guardLeave ?? undefined }}
          sticky
          title="Connect an MCP server"
          lede="Bring in tools from any MCP-compatible service — they sync when you connect."
          docs="user-guide/agents-and-ai/tools-and-mcp"
          actions={primary}
        />

        <div className={DETAIL_GRID}>
          <div className={DETAIL_COLUMN}>
            {connect.isError && (
              <Notice tone="error" title="Couldn’t connect to that server">
                {connect.error instanceof Error ? connect.error.message : 'Please try again.'}
              </Notice>
            )}

            {connected && awaitingOAuth && (
              <Notice tone="warn" title={`Finish signing in to ${connected.name}`}>
                A new tab opened for the sign-in. Come back here when it’s done and press{' '}
                <span className="font-medium">Sync tools</span> — nothing is available to your
                agents until it has synced.
                {sync.isError && (
                  <span className="mt-1 block text-danger-ink">
                    Couldn’t sync yet — finish signing in and try again.
                  </span>
                )}
              </Notice>
            )}

            {connected && !awaitingOAuth && sync.isError && (
              <Notice
                tone="warn"
                title={`Connected “${connected.name}”, but its tools didn’t sync`}
                actions={
                  <Button
                    variant="ghost"
                    size="sm"
                    onClick={() => navigate(`/tools/servers/${connected.id}`, { replace: true })}
                  >
                    Open the server
                  </Button>
                }
              >
                The server is saved. Retry the sync, or open it and sync from there.
              </Notice>
            )}

            <Section
              density="page"
              icon={Server}
              title="The server"
              description="A name you'll recognise in a tool list, and the address its tools live at. Secure (https) addresses only."
            >
              <div className="flex flex-col gap-4 p-5">
                <div className="grid gap-4 sm:grid-cols-2">
                  <Field htmlFor="mcp-name" label="Name">
                    {(field) => (
                      <Input
                        {...field}
                        autoFocus
                        placeholder="e.g. CRM tools"
                        value={form.name}
                        onChange={(event) => set('name', event.target.value)}
                      />
                    )}
                  </Field>
                  <Field htmlFor="mcp-url" label="Server URL">
                    {(field) => (
                      <Input
                        {...field}
                        className="font-mono"
                        placeholder="https://mcp.example.com/mcp"
                        value={form.url}
                        onChange={(event) => set('url', event.target.value)}
                      />
                    )}
                  </Field>
                </div>
              </div>
            </Section>

            <Section
              density="page"
              icon={KeyRound}
              title="Authentication"
              description="How this workspace signs in to the server. Secrets are stored encrypted and never shown again."
              footnote="Connecting syncs the server's tools straight away — changed tools stay paused until an admin approves them."
            >
              <div className="flex flex-col gap-4 p-5">
                <Field htmlFor="mcp-auth" label="Method">
                  <Select
                    value={form.auth_type}
                    onValueChange={(value) =>
                      setForm((current) => ({
                        ...current,
                        auth_type: value as McpAuthType,
                        auth: {},
                      }))
                    }
                  >
                    <SelectTrigger id="mcp-auth">
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      {AUTH_OPTIONS.map((option) => (
                        <SelectItem key={option.value} value={option.value}>
                          {option.label}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                </Field>

                {form.auth_type !== 'none' && (
                  <div className="grid gap-4 sm:grid-cols-2">
                    {AUTH_FIELDS[form.auth_type].map((authField) => (
                      <Field
                        key={authField.name}
                        htmlFor={`mcp-auth-${authField.name}`}
                        label={authField.label}
                      >
                        {(field) => (
                          <Input
                            {...field}
                            type={authField.secret ? 'password' : 'text'}
                            autoComplete="off"
                            placeholder={authField.placeholder}
                            value={form.auth[authField.name] ?? ''}
                            onChange={(event) =>
                              setForm((current) => ({
                                ...current,
                                auth: { ...current.auth, [authField.name]: event.target.value },
                              }))
                            }
                          />
                        )}
                      </Field>
                    ))}
                  </div>
                )}

                {form.auth_type === 'oauth2' && (
                  <p className="text-sm text-ink-3">
                    You’ll be sent to sign in, in a new tab, then brought back here to sync.
                  </p>
                )}
              </div>
            </Section>
          </div>

          <div className={DETAIL_RAIL_SCROLLING}>
            <McpServerRailEmpty authType={form.auth_type} />
          </div>
        </div>
      </div>
    </div>
  );
}

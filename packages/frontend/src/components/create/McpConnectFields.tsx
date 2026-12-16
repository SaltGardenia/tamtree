/**
 * The "connect an MCP server" form's fields — lifted out of
 * `ToolsPage` so the page and `ConnectMcpServerDrawer` render identical
 * inputs and share the same per-auth-type field table.
 */

import type { ReactNode } from 'react';

import { Input, Label } from '../ui';
import type { McpAuthType } from '../../lib/api/tools';

export interface AuthField {
  name: string;
  label: string;
  secret?: boolean;
  required?: boolean;
  placeholder?: string;
}

// Minimal per-auth-type field sets (mirrors the backend credential types).
export const AUTH_FIELDS: Record<Exclude<McpAuthType, 'none'>, AuthField[]> = {
  api_key: [
    { name: 'api_key', label: 'API key', secret: true, required: true },
    { name: 'header_name', label: 'Header name (optional)', placeholder: 'Authorization' },
  ],
  bearer: [{ name: 'token', label: 'Token', secret: true, required: true }],
  oauth2: [
    { name: 'client_id', label: 'Client ID', required: true },
    { name: 'client_secret', label: 'Client secret', secret: true, required: true },
    { name: 'authorize_url', label: 'Authorize URL', required: true, placeholder: 'https://…/authorize' },
    { name: 'token_url', label: 'Token URL', required: true, placeholder: 'https://…/token' },
    { name: 'scopes', label: 'Scopes (optional)', placeholder: 'read write' },
  ],
};

export interface McpConnectFormState {
  name: string;
  url: string;
  auth_type: McpAuthType;
  auth: Record<string, string>;
}

export const EMPTY_MCP_CONNECT_FORM: McpConnectFormState = {
  name: '',
  url: '',
  auth_type: 'none',
  auth: {},
};

export function mcpConnectFormCanConnect(form: McpConnectFormState): boolean {
  const authOk =
    form.auth_type === 'none' ||
    AUTH_FIELDS[form.auth_type].every(
      (field) => !field.required || (form.auth[field.name] ?? '').trim() !== '',
    );
  return form.name.trim() !== '' && form.url.trim() !== '' && authOk;
}

export function McpConnectFields({
  formId,
  form,
  onChange,
  onSubmit,
  error,
  oauthHint,
}: {
  formId: string;
  form: McpConnectFormState;
  onChange: (form: McpConnectFormState) => void;
  onSubmit: () => void;
  error?: string | null;
  /** Shown only when `auth_type === 'oauth2'` — the redirect behavior differs
   *  by caller (full-page redirect on `ToolsPage` vs. a new tab in
   *  `ConnectMcpServerDrawer`), so the copy is the caller's to supply. */
  oauthHint?: ReactNode;
}) {
  return (
    <form
      id={formId}
      onSubmit={(event) => {
        event.preventDefault();
        onSubmit();
      }}
    >
      <div className="grid gap-4 sm:grid-cols-2">
        <div className="flex flex-col gap-1.5">
          <Label htmlFor={`${formId}-name`}>Name</Label>
          <Input
            id={`${formId}-name`}
            placeholder="e.g. CRM tools"
            value={form.name}
            onChange={(event) => onChange({ ...form, name: event.target.value })}
          />
        </div>
        <div className="flex flex-col gap-1.5">
          <Label htmlFor={`${formId}-url`}>Server URL</Label>
          <Input
            id={`${formId}-url`}
            placeholder="https://mcp.example.com/mcp"
            value={form.url}
            onChange={(event) => onChange({ ...form, url: event.target.value })}
          />
        </div>
      </div>
      <div className="mt-4 flex flex-col gap-1.5">
        <Label htmlFor={`${formId}-auth`}>Authentication</Label>
        <select
          id={`${formId}-auth`}
          className="rounded-btn border border-line-2 bg-surface px-[11px] py-[7px] text-sm text-ink focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-brand"
          value={form.auth_type}
          onChange={(event) =>
            onChange({ ...form, auth_type: event.target.value as McpAuthType, auth: {} })
          }
        >
          <option value="none">None — public server</option>
          <option value="api_key">API key</option>
          <option value="bearer">Bearer token</option>
          <option value="oauth2">OAuth 2.0 — sign in</option>
        </select>
      </div>

      {form.auth_type !== 'none' && (
        <div className="mt-4 grid gap-4 sm:grid-cols-2">
          {AUTH_FIELDS[form.auth_type].map((field) => (
            <div key={field.name} className="flex flex-col gap-1.5">
              <Label htmlFor={`${formId}-auth-${field.name}`}>{field.label}</Label>
              <Input
                id={`${formId}-auth-${field.name}`}
                type={field.secret ? 'password' : 'text'}
                placeholder={field.placeholder}
                autoComplete="off"
                value={form.auth[field.name] ?? ''}
                onChange={(event) =>
                  onChange({
                    ...form,
                    auth: { ...form.auth, [field.name]: event.target.value },
                  })
                }
              />
            </div>
          ))}
        </div>
      )}

      {form.auth_type === 'oauth2' && oauthHint && (
        <p className="mt-3 text-sm text-ink-3">{oauthHint}</p>
      )}

      {error && <p className="mt-3 text-sm text-danger-ink">{error}</p>}
    </form>
  );
}

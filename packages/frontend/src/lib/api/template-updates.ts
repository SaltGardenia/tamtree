/**
 * Managed templates: newer gallery versions of a flow installed from the
 * gallery (`/api/flows/{id}/template-update`, `/api/templates/updates`).
 * Taking an update writes a new draft; nothing is published unless the
 * install has automatic updates on and someone applies them.
 */

import { api } from './api';

export interface StepChanges {
  added: string[];
  removed: string[];
  changed: string[];
}

export interface TemplateUpdate {
  managed: boolean;
  status: 'unmanaged' | 'current' | 'available' | 'dismissed' | 'gone';
  flow_id: string;
  install_id: string | null;
  package: string | null;
  installed_version: string | null;
  available_version: string | null;
  /** The draft differs from what the install wrote. */
  edited: boolean;
  auto_update: boolean;
  /** What the new version changes. */
  theirs: StepChanges | null;
  /** What was changed here since the install. */
  yours: StepChanges | null;
}

export type TemplateUpdateAction = 'take' | 'keep' | 'copy';

export interface ApplyUpdatesResult {
  applied: {
    package: string;
    version: string;
    flow_ids: string[];
    published: string[];
    publish_errors: Record<string, string>;
  }[];
  skipped: {
    package: string;
    reason: 'edited' | 'needs_consent' | 'failed';
    flow_ids: string[];
    message: string | null;
  }[];
}

export const getTemplateUpdate = (flowId: string) =>
  api<TemplateUpdate>(`/api/flows/${flowId}/template-update`);

export const actOnTemplateUpdate = (
  flowId: string,
  body: { action: TemplateUpdateAction; version: string; acknowledged_grants?: boolean },
) =>
  api<{ action: string; flow_id: string; install_id: string | null }>(
    `/api/flows/${flowId}/template-update`,
    { method: 'POST', body },
  );

export const listTemplateUpdates = () => api<{ items: TemplateUpdate[] }>('/api/templates/updates');

export const applyTemplateUpdates = () =>
  api<ApplyUpdatesResult>('/api/templates/updates/apply', { method: 'POST' });

export const setTemplateAutoUpdate = (installId: string, enabled: boolean) =>
  api<{ enabled: boolean }>(`/api/templates/installs/${installId}/auto-update`, {
    method: 'PUT',
    body: { enabled },
  });

/** "seed, label changed; notify added" — empty when nothing changed. */
export function describeChanges(changes: StepChanges | null): string {
  if (!changes) return '';
  const parts: string[] = [];
  if (changes.changed.length) parts.push(`${changes.changed.join(', ')} changed`);
  if (changes.added.length) parts.push(`${changes.added.join(', ')} added`);
  if (changes.removed.length) parts.push(`${changes.removed.join(', ')} removed`);
  return parts.join('; ');
}

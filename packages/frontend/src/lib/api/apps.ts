/**
 * Apps — the deployable units this workspace has published (`/api/apps`).
 *
 * Read-only here: an App is created and published from the CLI, the git-sync
 * webhook or the publish action, and this is what the App node's picker reads
 * so a step names an App by identity rather than by a typed-in id. `id` is what
 * a node stores, never `slug`: a slug can be renamed and a pin must not break
 * when it is.
 */

import { api } from './api';

export interface App {
  id: string;
  slug: string;
  name: string;
  description: string | null;
  language: string;
  source_kind: string;
  /** `max(version)` — for a person reading a list. Deliberately not a dispatch
   *  target: a node pins a version it was configured with, never "latest". */
  latest_version: number | null;
}

export const listApps = () => api<App[]>('/api/apps');

export interface AppVersion {
  id: string;
  version: number;
  label: string | null;
  /** What an App node's `entrypoint` may name — lifted out of the manifest at
   *  publish, so the picker checks a column rather than parsing a manifest. */
  entrypoints: string[];
  /** Pipeline B's state machine. Only `ready` is dispatchable; a pin may be
   *  saved against `pending`/`building` because publish-then-wire is the
   *  ordinary order of work and the build takes a minute. */
  status: string;
  status_reason: string | null;
  created_at: string | null;
  built_at: string | null;
}

export const listAppVersions = (appId: string) =>
  api<AppVersion[]>(`/api/apps/${appId}/versions`);

/**
 * Where this workspace's Code steps actually run — `/api/app-runtime`.
 *
 * Read-only here, and read by the editor rather than by an admin screen: the
 * App Runtime's egress is a proxy with an allowlist, and the differences that
 * follow from that are invisible from the step panel unless something says so.
 * The sentences are the server's (`egress_note`), not this module's — one tier
 * boundary described in one place, so a change to what the runtime permits
 * cannot leave a reassuring string behind in the frontend.
 */

import { api } from './api';

export interface AppRuntimeStatus {
  /** Where this workspace's App steps run: `app_runtime` (its pod can take
   *  them) or `unavailable`. Says nothing about Code steps, which always run
   *  in the app's own sandbox. `subprocess` is what older servers sent. */
  tier: 'app_runtime' | 'subprocess' | 'unavailable' | string;
  entitled: boolean;
  available: boolean;
  reason: string | null;
  status: string | null;
  /** This workspace's listener port on the shared egress gateway. */
  egress_port: number | null;
  /** The hosts reachable from the App Runtime — the workspace's admin-set
   *  bound, which the control plane renders into the gateway. */
  egress_allowlist: string[];
  /** What an author needs to know about the two above, in the server's words.
   *  Null on a server predating the field. */
  egress_note: string | null;
}

export const getAppRuntime = () => api<AppRuntimeStatus>('/api/app-runtime');

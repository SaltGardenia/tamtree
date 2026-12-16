/**
 * The status/config surface, as the Settings → Observability page reads it.
 *
 * Note what `endpoint_host` is and is not: a host and port, never the full
 * URL and never the headers. Both routinely carry a credential, and this value
 * is rendered — the server strips it for that reason, and the UI must not go
 * looking for the rest.
 */

import { extensionRunTraceLinks, type ExtensionRunTraceLink } from '../../ext/registry';
import { api } from './api';

export interface TraceExportStatus {
  /** `""` when nothing is configured — the default, not a fault. */
  exporter: string;
  endpoint_host: string;
  last_export_at: number | null;
  last_ok: boolean | null;
  last_error: string | null;
  spans_exported: number;
  /** Whether prompt text may ride an exported span (`TAMTREE_OTEL_CONTENT`). */
  content_enabled: boolean;
}

export interface ObservabilityStatus {
  traces: TraceExportStatus;
  metrics: Record<string, boolean>;
  capture: { prompts_enabled: boolean; retention_days: number };
}

export interface ObservabilityConfig {
  capture_prompts: boolean;
  retention_days: number;
}

export interface TestTraceResult {
  sent: boolean;
  ok: boolean | null;
  error: string | null;
  /** `"not_configured"` when no exporter is set — a 200, not an error. */
  reason: string | null;
}

export const getObservabilityStatus = () =>
  api<ObservabilityStatus>('/api/observability/status');

export const getObservabilityConfig = () =>
  api<ObservabilityConfig>('/api/observability/config');

export const putObservabilityConfig = (body: ObservabilityConfig) =>
  api<ObservabilityConfig>('/api/observability/config', { method: 'PUT', body });

export const sendTestTrace = () =>
  api<TestTraceResult>('/api/observability/test-trace', { method: 'POST' });

/**
 * The trace links the run pages show (M2-a). Per-workspace connectors, and so
 * a vendor's page for a run's trace, belong to the enterprise edition, which
 * supplies them through the editor registry; on the community edition this is
 * always empty.
 */
export const runTraceLinks = (runId: string): Promise<ExtensionRunTraceLink[]> =>
  extensionRunTraceLinks(runId);

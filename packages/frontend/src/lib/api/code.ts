/** In-editor Run Code: execute one Code node against sample
 *  input through the studio `test-code` endpoint — the same runtime a real run
 *  uses. Editor tooling only: it creates no run and fires no side effects. */

import { api } from './api';

export interface CodeInputRow {
  key: string;
  value: unknown;
}

export interface CodeTestRequest {
  code: string;
  language: string;
  input_data: CodeInputRow[];
  /** Omitted → the server falls back to the node's pinned upstream output. */
  sample_items?: Record<string, unknown>[];
  /** The run the editor has open. Its stored step outputs become the `$node()`
   *  scope, so a test resolves against the run on screen rather than against
   *  pinned data the author may not have refreshed. Omitted → pins only, the
   *  behaviour before this existed. */
  run_id?: string;
  /** Egress level; `network_hosts` applies only to `allowlist`. */
  network?: 'off' | 'allowlist' | 'full';
  network_hosts?: unknown[];
  timeout_s?: number;
}

export interface CodeTestResult {
  ok: boolean;
  items?: Record<string, unknown>[] | null;
  logs?: string[] | null;
  error?: string | null;
  detail?: string | null;
  /** On a failure, the line of the code it broke on — 1-based, the editor's own
   *  gutter number. Absent when the line isn't known for certain (a timeout, a
   *  sandbox refusal, a JavaScript syntax error) or from an older server; the
   *  pane then simply doesn't point anywhere. */
  error_line?: number | null;
  duration_ms: number;
  /** `$vars` as this test resolved them — the flow's *declared starting
   *  values*, since Run Code has no run to read live state from. Reported on
   *  every outcome, failures included. Absent on a response from a server
   *  predating; `{}` when the flow declares no variables, and the pane
   *  reads both as "say nothing". */
  variables?: Record<string, unknown>;
  /** The Inputs rows as this run resolved them — the `inputs` dict the
   *  sandbox was handed. The card prints each row's value between its `{{ }}`
   *  and the `inputs['name']` the code reads, which is the one thing that
   *  makes the two spellings legible as one wire. Reported on failures too.
   *  Absent on a server predating; `{}` when there are no rows, and the
   *  card reads both as "say nothing" — same contract as `variables`. */
  inputs?: Record<string, unknown>;
}

export const runCode = (flowId: string, nodeId: string, body: CodeTestRequest) =>
  api<CodeTestResult>(`/api/flows/${flowId}/nodes/${nodeId}/test-code`, {
    method: 'POST',
    body,
  });

/**
 * The fingerprint a failed flow-run step records of the code it ran —
 * FNV-1a over UTF-8, as 8 hex digits. The editor marks a flow run's failing line
 * only when its own buffer still hashes to this; after an edit, "line 12" may be
 * a different line, and a marker on it would be the wrong-line failure again.
 *
 * Mirrors `code_digest` in `tamtree_nodes/code.py` byte for byte (the Python
 * test pins one known value, and `code.test.ts` pins the same one here). Not SHA
 * because `crypto.subtle` is missing on a self-hosted install served over plain
 * HTTP, and this is a staleness check, not a security boundary.
 */
export function codeDigest(code: string): string {
  let value = 0x811c9dc5;
  for (const byte of new TextEncoder().encode(code)) {
    value ^= byte;
    value = Math.imul(value, 0x01000193) >>> 0;
  }
  return value.toString(16).padStart(8, '0');
}

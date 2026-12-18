/** AI code generation: ask the server for code for one Code
 *  node. The call is server-side — no model key ever reaches the browser — and
 *  it returns text, never an execution. Applying the result is an ordinary
 *  param edit the user makes after previewing a diff. */

import { api } from './api';

export type CodeGenMode = 'write' | 'modify' | 'fix';

export interface CodeGenRequest {
  prompt: string;
  language: string;
  mode: CodeGenMode;
  /** Sent in `modify` and `fix` so the model changes code rather than replacing it. */
  current_code?: string;
  /** `fix` only — the sanitized error and logs from the last Run Code. */
  error?: string;
  logs?: string[];
}

export interface CodeGenResult {
  code: string;
  summary: string;
  model_profile_id?: string | null;
  usage?: Record<string, number>;
}

export const generateCode = (flowId: string, nodeId: string, body: CodeGenRequest) =>
  api<CodeGenResult>(`/api/flows/${flowId}/nodes/${nodeId}/generate-code`, {
    method: 'POST',
    body,
  });

export interface SchemaInferRequest {
  /** The editor's buffer, not the saved param — the step being written right
   *  now is the case this exists for. */
  code: string;
  language: string;
}

export interface SchemaInferResult {
  /** `null` when the model produced nothing usable. Not an error: the contract
   *  is allowed to stay empty, and a guess that failed is not a broken step. */
  json_schema: Record<string, unknown> | null;
  summary: string;
  model_profile_id?: string | null;
  usage?: Record<string, number>;
}

/** The fallback half: work out what the step produces by reading its code,
 *  for a step that has no run to adopt a shape from. Running it is still the
 *  better answer wherever running it is possible. */
export const inferOutputSchema = (flowId: string, nodeId: string, body: SchemaInferRequest) =>
  api<SchemaInferResult>(`/api/flows/${flowId}/nodes/${nodeId}/infer-output-schema`, {
    method: 'POST',
    body,
  });

export type DiffLine = { kind: 'same' | 'add' | 'remove'; text: string };

/**
 * A unified line diff for the preview.
 *
 * Deliberately hand-rolled rather than CodeMirror's merge view (which the phase
 * plan named): the param panel is a narrow side rail, and a two-pane merge
 * editor is unreadable at that width. A unified +/- list reads fine in a column
 * and costs no new dependency. Plain LCS — these are step bodies, tens of lines,
 * so the quadratic table is not worth avoiding.
 */
export function diffLines(before: string, after: string): DiffLine[] {
  const a = before.length ? before.split('\n') : [];
  const b = after.length ? after.split('\n') : [];
  const lcs: number[][] = Array.from({ length: a.length + 1 }, () =>
    new Array<number>(b.length + 1).fill(0),
  );
  for (let i = a.length - 1; i >= 0; i -= 1) {
    for (let j = b.length - 1; j >= 0; j -= 1) {
      lcs[i][j] = a[i] === b[j] ? lcs[i + 1][j + 1] + 1 : Math.max(lcs[i + 1][j], lcs[i][j + 1]);
    }
  }
  const out: DiffLine[] = [];
  let i = 0;
  let j = 0;
  while (i < a.length && j < b.length) {
    if (a[i] === b[j]) {
      out.push({ kind: 'same', text: a[i] });
      i += 1;
      j += 1;
    } else if (lcs[i + 1][j] >= lcs[i][j + 1]) {
      out.push({ kind: 'remove', text: a[i] });
      i += 1;
    } else {
      out.push({ kind: 'add', text: b[j] });
      j += 1;
    }
  }
  for (; i < a.length; i += 1) out.push({ kind: 'remove', text: a[i] });
  for (; j < b.length; j += 1) out.push({ kind: 'add', text: b[j] });
  return out;
}

/**
 * What a *refused* flow definition says to the person looking at it.
 *
 * The server rejects a definition in the same vocabulary the worker rejects a
 * run: the error body carries `issues`, one RFC 9457 Problem Details
 * object per defect, each with a taxonomy code and the node/field it sits
 * on. This module is the reading half — `run-errors.ts` is the run's, and both
 * derive blame with the same `categoryOf` rule, which is why an author sees one
 * error language whether the problem was caught at publish or at 3am.
 *
 * The whole point of the shift-left is that catching a defect earlier does not
 * mean describing it differently.
 *
 * Pure and UI-free: an error in, `FlowIssue[]` out.
 */

import { ApiError } from '../api/api';
import { categoryOf, type ErrorCategory } from '../run-errors';

/** One refused-definition defect, addressed to the node it concerns. */
export interface FlowIssue {
  code: string;
  category: ErrorCategory;
  /** The server's sentence — always domain-level for a rejected definition. */
  message: string;
  /** The node to select on the canvas, when the defect has coordinates. */
  nodeId: string | null;
  /** The param to open the inspector on, when the defect names one. */
  field: string | null;
}

const str = (value: unknown): string | null =>
  typeof value === 'string' && value.length > 0 ? value : null;

/**
 * Read the `issues` member of a refused save/publish.
 *
 * Returns `[]` for every other kind of failure — a network blip, a 403, a
 * earlier server — so a caller can render the list unconditionally and fall
 * back to the plain message when it is empty. An issue missing its `title`
 * (the taxonomy code) is skipped rather than guessed at: a chip pointing at a
 * node for no stated reason is worse than no chip.
 */
export function parseFlowIssues(error: unknown): FlowIssue[] {
  if (!(error instanceof ApiError) || !Array.isArray(error.issues)) return [];
  const issues: FlowIssue[] = [];
  for (const raw of error.issues) {
    if (!raw || typeof raw !== 'object') continue;
    const entry = raw as Record<string, unknown>;
    const code = str(entry.title);
    const message = str(entry.detail);
    if (!code || !message) continue;
    issues.push({
      code,
      // Derived from the code, not read off `category`, for the reason
      // `run-errors.ts` derives it: one rule in one place, and a code this
      // build has never heard of still classifies correctly.
      category: categoryOf(code),
      message,
      nodeId: str(entry.node_id),
      field: str(entry.field),
    });
  }
  return issues;
}

/**
 * The sentence above the list.
 *
 * Keyed on whether anything in the batch is `resource` — the one category whose
 * remedy lives outside this editor. A structural defect is fixed on the canvas
 * in front of you; a dangling reference is fixed by publishing something else,
 * and saying "fix the workflow" would send the author looking in the wrong
 * place.
 */
export function flowIssuesLead(issues: readonly FlowIssue[]): string {
  if (issues.length === 0) return '';
  const external = issues.some((issue) => issue.category === 'resource');
  const what = issues.length === 1 ? 'a problem' : `${issues.length} problems`;
  return external
    ? `This workflow points at something that is not available — ${what} to resolve before it can be published.`
    : `This workflow could not be saved — ${what} to fix on the canvas.`;
}

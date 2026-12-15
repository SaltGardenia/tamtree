/**
 * Derived facts for an eval suite's card, row and detail page — pure, so the
 * plain-language clauses, the tone rule and the score wording are testable
 * without mounting anything (the listing benchmark's `lib/{kind}-card.ts` rule).
 *
 * The judgement encoded here is **an empty suite is a warning, not an error**:
 * a suite with no checks passes every gate it is attached to, silently, which
 * is the one state that looks like protection and is not. Everything else
 * about a suite is neutral.
 */

import type { EvalAssertion, EvalRun, EvalSuite } from '../api/evals';

/** A value as a short literal: text quoted, anything else as JSON, clipped. */
function shortValue(value: unknown): string {
  const text = JSON.stringify(value) ?? String(value);
  return text.length > 60 ? `${text.slice(0, 59)}…` : text;
}

/** Where a check looks: a step (or what it sent), then a field path. Empty
 *  for the flow's final output as a whole. */
function checkTarget(assertion: EvalAssertion): string {
  const step = typeof assertion.step === 'string' ? assertion.step : null;
  const path = typeof assertion.path === 'string' && assertion.path ? assertion.path : null;
  const sent = assertion.source === 'sent';
  const where = step ? (sent ? `${step} sent` : step) : null;
  if (where && path) return `${where} → ${path}`;
  return where ?? path ?? '';
}

/** One assertion as a plain-language clause (evals.html "What must be true"),
 *  naming where it looks and what it expects, so two checks of one type read
 *  as two different things. */
export function assertionClause(assertion: EvalAssertion): string {
  const target = checkTarget(assertion);
  const on = target ? `${target} ` : '';
  const step = typeof assertion.step === 'string' ? assertion.step : '';
  switch (assertion.type) {
    case 'equals':
      return `${target || 'output'} = ${shortValue(assertion.value)}`;
    case 'contains':
      return `${on}must say “${assertion.value ?? ''}”`;
    case 'not_contains':
      return `${on}must not say “${assertion.value ?? ''}”`;
    case 'regex':
      return `${target || 'output'} matches /${String(assertion.value ?? assertion.pattern ?? '')}/`;
    case 'json_schema':
      return `${target || 'output'} fits a schema`;
    case 'judge':
      return `judged: ${(assertion.rubric ?? '').split('\n')[0]}`;
    case 'step_status':
      return `${step || 'step'} ${String(assertion.status ?? 'succeeded')}`;
    case 'item_count':
      return `${step || 'step'} gives ${String(assertion.eq ?? '?')} item${assertion.eq === 1 ? '' : 's'}`;
    case 'branch_taken':
      return `${step || 'step'} takes ${String(assertion.port ?? '?')}`;
    // What retrieval must find, and how well.
    case 'retrieval_recall_at_k':
      return `finds ${expectedPassages(assertion)} in the top ${String(assertion.k ?? 5)}`;
    case 'retrieval_mrr':
      return `ranks ${expectedPassages(assertion)} near the top`;
    case 'retrieval_ndcg':
      return `ranks ${expectedPassages(assertion)} high in the top ${String(assertion.k ?? 5)}`;
    case 'context_precision':
      return 'retrieves passages relevant to the question';
    case 'faithfulness':
      return 'answers only from what it retrieved';
    default:
      return assertion.type.replaceAll('_', ' ');
  }
}

/** "3 expected passages", "the expected document": what a retrieval check names. */
function expectedPassages(assertion: EvalAssertion): string {
  const chunks = Array.isArray(assertion.expected_chunks) ? assertion.expected_chunks.length : 0;
  const docs = Array.isArray(assertion.expected_documents) ? assertion.expected_documents.length : 0;
  const total = chunks + docs;
  if (total === 1) return docs ? 'the expected document' : 'the expected passage';
  return `${total} expected ${docs && !chunks ? 'documents' : 'passages'}`;
}

/** Where a check came from. Provenance matters here: a check written from a
 *  real complaint carries more weight than one somebody imagined. */
export function sourceLabel(source: string): string {
  if (source === 'run') return 'from a real run';
  if (source === 'feedback') return 'from a thumbs-down';
  return 'written by hand';
}

export type SuiteTone = 'neutral' | 'warn';

/**
 * An empty suite earns a warning: attached as a publish gate it passes
 * everything, so it reads as protection while providing none. A suite with
 * checks is neutral whatever its last score — that is the run's news, not the
 * suite's.
 */
export function suiteTone(suite: Pick<EvalSuite, 'case_count'>): SuiteTone {
  return suite.case_count === 0 ? 'warn' : 'neutral';
}

export interface CountChipSpec {
  count: number | string;
  label: string;
  tone?: 'neutral' | 'warn';
}

/** The card's chips. The empty case carries the *reason* as a word, because
 *  tone never travels alone. */
export function suiteChips(suite: Pick<EvalSuite, 'case_count'>): CountChipSpec[] {
  if (suite.case_count === 0) {
    return [{ count: '!', label: 'no checks — gates nothing', tone: 'warn' }];
  }
  return [{ count: suite.case_count, label: suite.case_count === 1 ? 'check' : 'checks' }];
}

/** Name + description, case-folded substring. Never a network round-trip. */
export function suiteMatchesSearch(
  suite: Pick<EvalSuite, 'name' | 'description'>,
  search: string,
): boolean {
  const needle = search.trim().toLowerCase();
  if (!needle) return true;
  return (
    suite.name.toLowerCase().includes(needle) ||
    (suite.description ?? '').toLowerCase().includes(needle)
  );
}

/**
 * A run's score as a word or a percentage.
 *
 * A run that has not finished has no score, and a run that failed has no score
 * either — both render what they are rather than `0%`, which would read as a
 * measurement of a perfectly bad answer.
 */
export function scoreLabel(run: Pick<EvalRun, 'status' | 'score' | 'error'>): string {
  if (run.status === 'running' || run.status === 'queued') return 'running…';
  if (run.score == null) return run.error ? 'failed' : '—';
  return `${Math.round(run.score * 100)}%`;
}

/** Whether a finished run's score should read as bad news. `null` where there
 *  is no score to judge, so a caller renders it neutral rather than green. */
export function scoreIsPoor(
  run: Pick<EvalRun, 'status' | 'score'>,
  threshold = 0.9,
): boolean | null {
  if (run.status === 'failed') return true;
  if (run.score == null) return null;
  return run.score < threshold;
}

export const TERMINAL_EVAL_RUN = new Set(['succeeded', 'failed']);

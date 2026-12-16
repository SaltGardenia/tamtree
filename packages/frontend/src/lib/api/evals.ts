/**
 * Eval suites client: suites/cases CRUD, seeding a case from a
 * run (optionally from one step's output via `node_id`), triggering suite
 * runs and reading their per-case results, and the online-quality
 * sampling settings. Field names mirror the server's Pydantic models.
 */

import { api, ApiError, type ApiErrorBody } from './api';

export interface EvalSuite {
  id: string;
  name: string;
  description: string;
  judge_profile_name: string | null;
  case_count: number;
  /** 'standard' | 'policy_compliance' — a policy suite is what the publish
   *  gate auto-attaches once the workspace has a mandatory policy.
   *  An empty suite is skipped by the gate, so `case_count` matters too. */
  kind: string;
  /** Set on a flow's own `flow_tests` suite. */
  flow_id?: string | null;
}

export interface EvalCase {
  id: string;
  suite_id: string;
  name: string;
  input: Record<string, unknown>;
  assertions: EvalAssertion[];
  weight: number;
  source: string;
  source_run_id: string | null;
  /** A workflow case's data (null for a conversation case). */
  fixture?: FlowFixture | null;
  /** Step ids the fixture names that the flow no longer has. */
  stale?: string[];
  /** Variables the fixture sets that the draft no longer declares. */
  stale_variables?: string[];
  /** Whether the draft changed since the flow the case was written against
   *  (`fixture.basis`); null when the case has no basis or the draft doesn't validate. */
  basis_changed?: boolean | null;
  /** Every way the case doesn't fit the draft,
   *  each with its fix. Any issue keeps the case from running. */
  issues?: CaseIssue[];
}

/** One way a test case no longer fits its workflow (server `CaseIssue`). */
export interface CaseIssue {
  kind:
    | 'step_removed'
    | 'step_type_changed'
    | 'setting_unknown'
    | 'setting_invalid'
    | 'stub_port_unknown'
    | 'variable_undeclared';
  step?: string | null;
  setting?: string | null;
  variable?: string | null;
  message: string;
  fix?:
    | 'forget_step'
    | 'drop_setting'
    | 'use_workflow_value'
    | 'stub_main_port'
    | 'remove_stub'
    | 'remove_variable'
    | null;
}

/** Which of a run's step settings a saved case keeps. */
export type KeepConfig = 'all' | 'differences' | 'none' | Record<string, 'all' | string[]>;

/** A step's pinned output in a case (server `FixtureMock`). */
export interface FixtureMock {
  port: string;
  items: Array<Record<string, unknown>>;
  /** The settings that made the output, saved from a run. A
   *  record, never run; the editor compares it with the draft. */
  recorded?: {
    params: Record<string, unknown>;
    at_run?: string | null;
    definition_hash?: string | null;
  } | null;
  /** False = unpinned. The output and record stay; the step runs. */
  replay?: boolean;
  /** Keep in Evals. An Evals run replays a recorded pin only on a step
   *  that sends something, or when this is true. */
  in_evals?: boolean;
}

/** `FlowFixture` v1 (server `tamtree_evals.fixture`). */
export interface FlowFixture {
  v: 1;
  scope: { kind: 'flow' | 'step' | 'from'; node?: string | null };
  trigger?: { node?: string | null; items: Array<Record<string, unknown>> } | null;
  mocks?: Record<string, FixtureMock>;
  variables?: Record<string, unknown>;
  /** Step settings this case runs with instead of the flow's: `{step: {param: value}}`. */
  overrides?: Record<string, Record<string, unknown>>;
  live?: string[];
  /** The flow the case was written against (null `flow_version`: a draft). */
  basis?: {
    flow_version: number | null;
    definition_hash: string;
    /** The kind of step (node type) each named step was. */
    steps?: Record<string, string>;
  } | null;
}

/** The catalog is wider (12 types); the UI builder writes these three
 *  and renders any other type read-only by its `type` tag. */
export interface EvalAssertion {
  type: string;
  value?: unknown;
  rubric?: string;
  threshold?: number;
  [key: string]: unknown;
}

export interface EvalRun {
  id: string;
  suite_id: string;
  flow_id: string;
  flow_version: number;
  status: string;
  score: number | null;
  error: string | null;
  created_at: string;
  completed_at: string | null;
}

/** One case's verdict inside `EvalRunDetail.results` (engine `EvalCaseOutcome`). */
export interface EvalCaseOutcome {
  case_id: string;
  run_id: string | null;
  name: string;
  passed: boolean;
  weight: number;
  detail: string | null;
  results: Record<string, unknown>[];
}

export interface EvalRunDetail extends EvalRun {
  results: EvalCaseOutcome[];
}

export const listEvalSuites = () => api<{ items: EvalSuite[] }>('/api/eval-suites');

export const createEvalSuite = (body: { name: string; description?: string }) =>
  api<EvalSuite>('/api/eval-suites', { method: 'POST', body });

export const updateEvalSuite = (
  id: string,
  body: { name?: string; description?: string; judge_profile_name?: string | null },
) => api<EvalSuite>(`/api/eval-suites/${id}`, { method: 'PATCH', body });

export const deleteEvalSuite = (id: string) =>
  api<undefined>(`/api/eval-suites/${id}`, { method: 'DELETE' });

export const listEvalCases = (suiteId: string) =>
  api<{ items: EvalCase[] }>(`/api/eval-suites/${suiteId}/cases`);

export const createEvalCase = (
  suiteId: string,
  body: { name: string; input: Record<string, unknown>; assertions: EvalAssertion[] },
) => api<EvalCase>(`/api/eval-suites/${suiteId}/cases`, { method: 'POST', body });

export const deleteEvalCase = (suiteId: string, caseId: string) =>
  api<undefined>(`/api/eval-suites/${suiteId}/cases/${caseId}`, { method: 'DELETE' });

/** Seed an eval case from a run. With `nodeId`, the judge's reference answer
 *  comes from that step's recorded output instead of the run's final output. */
export const seedCaseFromRun = (suiteId: string, runId: string, options: { nodeId?: string } = {}) =>
  api<EvalCase>(`/api/eval-suites/${suiteId}/cases/from-run/${runId}`, {
    method: 'POST',
    body: options.nodeId ? { node_id: options.nodeId } : {},
  });

/** Fan the suite's cases out as simulate-mode child runs of the flow (202). */
export const triggerEvalRun = (suiteId: string, flowId: string) =>
  api<EvalRun>(`/api/eval-suites/${suiteId}/run`, { method: 'POST', body: { flow_id: flowId } });

export const listEvalRuns = (suiteId: string) =>
  api<{ items: EvalRun[] }>(`/api/eval-suites/${suiteId}/runs`);

export const getEvalRun = (suiteId: string, evalRunId: string) =>
  api<EvalRunDetail>(`/api/eval-suites/${suiteId}/runs/${evalRunId}`);

/** Online quality: what share of real runs to grade, and how far the
 *  7-day rolling score may drop below the gate score before an alert. */
export interface OnlineEvalConfig {
  sample_pct: number;
  drift_delta: number;
}

export const getOnlineConfig = () => api<OnlineEvalConfig>('/api/eval-suites/online-config');

export const putOnlineConfig = (body: OnlineEvalConfig) =>
  api<OnlineEvalConfig>('/api/eval-suites/online-config', { method: 'PUT', body });

// -- Step Workbench: a flow's own tests (2.4-2.6) --------------------------------

export interface CaseLastResult {
  eval_run_id: string;
  passed: boolean;
  detail: string | null;
  first_failure: string | null;
  /** What the verdict ran on — a published version, or 0 for the draft. */
  flow_version: number;
}

export interface FlowCase extends EvalCase {
  last: CaseLastResult | null;
}

export interface FlowSuite {
  suite: EvalSuite & { flow_id?: string | null };
  cases: FlowCase[];
  run_only: boolean;
  threshold: number | null;
}

export interface FlowSuites {
  own: FlowSuite | null;
  gates: FlowSuite[];
}

export const getFlowSuites = (flowId: string) =>
  api<FlowSuites>(`/api/flows/${flowId}/eval-suites`);

/** Save a case to the flow's own suite (created on the first save). */
export const createFlowCase = (
  flowId: string,
  body: {
    name: string;
    /** A workflow's case; a crew's has none (its `input` is the turn). */
    fixture?: FlowFixture;
    input?: Record<string, unknown>;
    assertions?: EvalAssertion[];
    source?: 'manual' | 'attempt' | 'synthetic';
  },
) => api<EvalCase>(`/api/flows/${flowId}/test-cases`, { method: 'POST', body });

export const updateEvalCase = (
  suiteId: string,
  caseId: string,
  body: Partial<Pick<EvalCase, 'name' | 'input' | 'assertions' | 'weight'>> & {
    /** `null` drops it — only a crew's case may have none. */
    fixture?: FlowFixture | null;
  },
) => api<EvalCase>(`/api/eval-suites/${suiteId}/cases/${caseId}`, { method: 'PATCH', body });

export interface SeededCase extends EvalCase {
  suggested_checks: EvalAssertion[];
  /** The step that produced the run's final output, and the step the
   *  suggested checks read. They differ when the first is stubbed in the case;
   *  `checked_step` is null when every step before it is stubbed. */
  output_step?: string | null;
  checked_step?: string | null;
  /** Each step's settings where the run differs from the workflow now
   *  (kept or not), and the steps whose settings couldn't be kept. */
  config_differences?: Record<string, string[]>;
  config_not_kept?: string[];
  /** Every step's settings as the run ran them, which the
   *  save dialog offers to keep as overrides (none are kept by default). */
  config_ran?: Record<string, Record<string, unknown>>;
}

export const seedFlowCaseFromRun = (
  suiteId: string,
  runId: string,
  body: {
    /** Always the whole flow; the flow-tests route defaults it. */
    scope?: FlowFixture['scope'];
    mock?: 'all' | 'side_effecting' | 'none' | string[];
    suggest_checks?: boolean;
    keep_config?: KeepConfig;
    case_id?: string;
    name?: string;
    assertions?: EvalAssertion[];
  },
) =>
  api<SeededCase>(`/api/eval-suites/${suiteId}/cases/from-run/${runId}`, {
    method: 'POST',
    body,
  });

/** 2.4: run a suite against the flow's draft, optionally on some cases. */
export const triggerDraftEvalRun = (
  suiteId: string,
  flowId: string,
  caseIds?: string[],
  /** The editor's definition now, so an edit not yet autosaved is what runs. */
  definition?: unknown,
) =>
  api<EvalRun>(`/api/eval-suites/${suiteId}/run`, {
    method: 'POST',
    body: {
      flow_id: flowId,
      draft: true,
      ...(caseIds ? { case_ids: caseIds } : {}),
      ...(definition ? { definition } : {}),
    },
  });

/** What an eval run runs — the draft, whatever is live,
 *  or a chosen published version (by number). */
export type EvalTarget = 'draft' | 'live' | number;

/** Run a suite (optionally some of its cases) against `target`. Only a draft
 *  run takes `definition` — the editor's, so an edit not yet autosaved runs. */
export const triggerEvalRunOn = (
  suiteId: string,
  flowId: string,
  target: EvalTarget,
  options: { caseIds?: string[]; definition?: unknown } = {},
) =>
  target === 'draft'
    ? triggerDraftEvalRun(suiteId, flowId, options.caseIds, options.definition)
    : api<EvalRun>(`/api/eval-suites/${suiteId}/run`, {
        method: 'POST',
        body: {
          flow_id: flowId,
          ...(typeof target === 'number' ? { flow_version: target } : {}),
          ...(options.caseIds ? { case_ids: options.caseIds } : {}),
        },
      });

/** 5.2: Save as test case from a run, into the flow's own suite. */
export const saveFlowCaseFromRun = (
  flowId: string,
  runId: string,
  body: Parameters<typeof seedFlowCaseFromRun>[2],
) =>
  api<SeededCase>(`/api/flows/${flowId}/test-cases/from-run/${runId}`, { method: 'POST', body });

/** 6.2: move draft pins into the flow's Default case (created or merged). */
export const pinsToDefaultCase = (
  flowId: string,
  body: {
    pins: Record<string, Array<Record<string, unknown>>>;
    triggers?: string[];
    ports?: Record<string, string>;
  },
) => api<EvalCase>(`/api/flows/${flowId}/test-cases/default-from-pins`, { method: 'POST', body });

/** The query key every flow-tests surface shares. */
export const flowSuitesKey = (flowId: string) => ['flow-suites', flowId] as const;

/** Save a file the server names (Content-Disposition), or throw its ApiError. */
async function downloadFrom(path: string, fallbackName: string): Promise<void> {
  const response = await fetch(path, { credentials: 'same-origin' });
  if (!response.ok) {
    let body: ApiErrorBody = { code: 'internal', message: response.statusText };
    try {
      const parsed = (await response.json()) as { error?: ApiErrorBody };
      if (parsed.error?.code) body = parsed.error;
    } catch {
      // non-JSON error body: keep the status-text fallback
    }
    throw new ApiError(response.status, body);
  }
  const disposition = response.headers.get('Content-Disposition') ?? '';
  const filename = /filename="([^"]+)"/.exec(disposition)?.[1] ?? fallbackName;
  if (typeof URL?.createObjectURL !== 'function') return;
  const url = URL.createObjectURL(await response.blob());
  try {
    const anchor = document.createElement('a');
    anchor.href = url;
    anchor.download = filename;
    anchor.click();
  } finally {
    URL.revokeObjectURL(url);
  }
}

/** The flow's test-case template, a commented YAML file to write cases in. */
export const downloadFlowCaseTemplate = (flowId: string) =>
  downloadFrom(`/api/flows/${flowId}/test-cases/template`, 'tests.yaml');

/** A suite's cases — or one — as an `EvalSuite` YAML file. */
export const downloadSuiteExport = (suiteId: string, caseId?: string) =>
  downloadFrom(
    `/api/eval-suites/${suiteId}/export${caseId ? `?case_id=${encodeURIComponent(caseId)}` : ''}`,
    'tests.yaml',
  );

export interface SuiteImportResult {
  created: string[];
  updated: string[];
  warnings: string[];
  dry_run: boolean;
  /** By case name, the ways an imported case doesn't fit the workflow. */
  issues?: Record<string, CaseIssue[]>;
}

/** Import a YAML file into a suite, matching cases by name. `dryRun`
 *  checks it and says what would change, writing nothing. */
export const importSuiteCases = (suiteId: string, content: string, dryRun: boolean) =>
  api<SuiteImportResult>(`/api/eval-suites/${suiteId}/import`, {
    method: 'POST',
    body: { content, dry_run: dryRun },
  });

/**
 * Studio flow/run API mirrors (P2.6/P2.7): `/api/flows` draft persistence,
 * the draft test-run, run progress reads, and the executions list. Field
 * names match the server's Pydantic models — the JSON is the contract.
 */

import type { FlowDefinition } from '../editor/types';
import { api } from './api';
import { EDIT_SESSION_ID, editSessionHeaders } from './edit-session';
import type { CostSource } from './format';

/** A flow as a list shows it (server `StudioFlowSummary`): everything but the
 *  draft definition, which lists never render and which can be large (R13).
 *  `GET /api/flows/{id}` returns the full `StudioFlow`. */
export interface StudioFlowSummary {
  id: string;
  name: string;
  flow_type: 'pipeline' | 'crew';
  /** R13: the number of steps in the draft (0 before the first save). */
  step_count: number;
  published_version: number;
  is_active: boolean;
  /** P7.5 promotion gate: `idle` (published/none), `pending_gate` (a publish
   *  is running its gate), or `blocked` (the last publish failed its gate). */
  publish_status: 'idle' | 'pending_gate' | 'blocked';
  /** P9.2/§WS2: the flow carries a Sub-workflow Trigger, so a parent can run
   *  it as a Run Sub-workflow target or a Loop body. Server-computed from the
   *  published definition (the one a parent actually loads), or the draft
   *  while the flow is unpublished. */
  has_subworkflow_trigger: boolean;
  /** Workflow-v3 phase 2: the ids of the flows this one runs as children — Loop
   *  bodies, Run Sub-workflow targets, Crews. Server-derived from the *draft*
   *  definition (deliberately unlike the flag above, which reads the published
   *  one) so `/flows` nests a Loop added minutes ago and not yet published.
   *  May contain the id of a deleted flow; consumers tolerate it. */
  sub_workflow_ids: string[];
  /** The template install that created this flow, when it came from a package.
   *  Sibling flows that share this id nest together on `/flows`. Absent on
   *  hand-built drafts and on installs that predate provenance. */
  template_install_id?: string | null;
  /** Display name of that package, for the "from ‹package›" chip. */
  template_package_name?: string | null;
  /** P9.3 organization: the flow's folder, or `null` when unfiled. */
  folder_id: string | null;
  /** `EntityCard`'s description slot; `null`/empty omits the slot entirely
   *  rather than filling it with placeholder copy (R2-F-012/R3-F-008). */
  description: string | null;
  /** P9.3 organization: the tags attached to this flow. */
  tags: { id: string; name: string }[];
  /** DP-B/B4: `'code'` ⇒ compiled from a code project (repo is source of truth);
   *  the editor warns and requires an explicit override before saving hand-edits.
   *  `null` = studio-managed. */
  managed_by: 'code' | null;
  created_at: string;
  updated_at: string;
  /** C2a: the edit lock, on `GET /api/flows/{id}` only. */
  edit_lock?: EditLock | null;
  /** C3: the newest draft revision — what this editor's next save names as
   *  the revision it started from (`base_revision_id`). */
  draft_revision_id?: string | null;
}

/** A flow as the editor sees it (server `StudioFlowOut`): the summary plus the
 *  mutable draft definition. */
export interface StudioFlow extends StudioFlowSummary {
  definition: FlowDefinition | null;
}

/** One suite's contribution to a publish gate (server `GateResultOut`). */
export interface GateResult {
  suite_id: string;
  suite_name: string;
  threshold: number;
  score: number | null;
  run_status: string;
  passed: boolean | null;
}

/** Detailed gate status of a flow's latest version (server `PublishStatusOut`). */
export interface PublishStatus {
  version: number;
  status: 'none' | 'pending_gate' | 'published' | 'blocked' | 'archived';
  eval_score: number | null;
  gates: GateResult[];
}

/** A suite attached to a flow as a publish gate (server `PromotionGateOut`). */
export interface PromotionGate {
  suite_id: string;
  suite_name: string;
  threshold: number;
}

/** One registered trigger's health (server `TriggerHealthOut`, P12.2 TR10e).
 *  Only *registered* triggers have one — a trigger node exists from the moment
 *  it is drawn, but gets health when activation registers it. */
export interface TriggerHealth {
  trigger_id: string;
  kind: string;
  /** The node this registration came from — how the canvas matches it up. */
  node_id: string | null;
  enabled: boolean;
  last_fire_at: string | null;
  /** `ok` | `skipped` | `filtered` | `error`, or null before the first fire. */
  last_status: string | null;
  last_error: string | null;
  fired_count: number;
  filtered_count: number;
  /** Null for kinds with no schedule (webhook) and when Temporal can't answer. */
  next_fire_at: string | null;
  /** First item of the last successful fire; also feeds the P10.19 pills. */
  last_sample: unknown;
}

export interface RunOut {
  id: string;
  flow_id: string;
  flow_version: number;
  status: string;
  error: Record<string, unknown> | null;
  created_at: string;
  started_at: string | null;
  completed_at: string | null;
}

export interface StepOut {
  step_index: number;
  node_id: string | null;
  node_type: string;
  status: string;
  output_ref: string | null;
  duration_ms: number | null;
  error: Record<string, unknown> | null;
  /** OB-T5 usage chips. Zero for a step that spent nothing. */
  tokens_in: number;
  tokens_out: number;
  /**
   * T9: `null` is *not priced* — the step spent tokens and nothing could put a
   * number on them. `0` is a genuinely free call. Render with `formatUsd`,
   * which knows the difference; never `?? 0`.
   */
  cost_usd: number | null;
  /** Which rung of the pricing ladder produced `cost_usd`. */
  cost_source: CostSource;
  /**
   * `pinned`: the step replayed pinned data and never ran, so a zero cost is
   * "not re-run", not "free". Absent on a server that predates the field.
   */
  origin?: 'executed' | 'pinned';
  /** resume-plan R6: a reused row's stand-in, the run it came from, and
   *  whether it was reused although it or its input had changed. */
  source?: 'recorded' | 'case' | 'pinned' | null;
  source_run_id?: string | null;
  stale?: boolean;
  /** From `usage_ledger` — null for steps that never called a model. */
  model: string | null;
  provider: string | null;
  /**
   * The timeline's window. `run_steps` stores neither, so the server derives
   * them from the step's finish and its duration — `started_at` is null when
   * the duration is, and a step with no window gets no bar.
   */
  started_at: string | null;
  finished_at: string | null;
  /**
   * S1: which pass of an enclosing loop this row belongs to. Also recoverable
   * from `node_id` (see below), but grouping iterations should not need a
   * parser.
   */
  iteration: number | null;
  /**
   * S2: what the step received and emitted, and the per-port split of the
   * latter (`{ true: 2, false: 3 }`). Reading `items_in → items_out` down a run
   * finds where items stopped flowing without opening a single step.
   *
   * `null` means *never measured* — a run recorded before S2 shipped, or a step
   * nothing was in a position to count the input of. It is not `0`, and the two
   * must render differently: `—` versus a real, measured nothing.
   */
  items_in: number | null;
  items_out: number | null;
  ports: Record<string, number> | null;
  /**
   * P4a: the run's §6.7 `$vars` as of the end of this step — a **snapshot**,
   * not a delta, so a reader that joined mid-run or replayed from a cursor can
   * answer "what was true when this step ran" without folding every row before
   * it.
   *
   * `null` is *never captured* — a run recorded before P4a, or a row still in
   * its opening `running` upsert — and `{}` is a measured "this flow declares
   * no variables". The Values view renders those two differently, so nothing
   * between here and it may flatten them into each other.
   *
   * A value the engine judged too large to keep is the string `…truncated`
   * (`MAX_VARIABLE_VALUE_BYTES`), never a shortened copy of itself: JSON cut at
   * a byte boundary is not a smaller object, it is a broken one.
   */
  variables: Record<string, unknown> | null;
  /**
   * D16 (F): what this step's code printed, in order — the sandbox's captured
   * stdout for a Code or App step. Until this landed it reached the platform's
   * worker log and stopped there, so the person who wrote the code could not
   * read their own `print()` back.
   *
   * Three states, and the Logs view says each of them differently, so nothing
   * between here and it may flatten them:
   *
   * - `null` — *never captured*. A run recorded before D16, a row still in its
   *   opening `running` upsert, or a node that runs no authored code at all: a
   *   Set step has no stdout to have had.
   * - `[]` — a measured nothing. The code ran and printed nothing.
   * - a non-empty array — the **tail**, within 200 lines / 64 KB. When anything
   *   was dropped the first element is the truncation marker
   *   (`LOGS_TRUNCATED_MARKER`), so a short log and a trimmed one are always
   *   distinguishable.
   *
   * Kept on a failed step too: what it printed before it broke is the half of a
   * failure worth reading.
   */
  logs: string[] | null;
  /**
   * SDK 2.8.0 (function-error-reporting B2): what the step found about its
   * input, as data, errors first. A Cloud Function's reply carries them, on a
   * success as well as a failure. `null` is never reported, `[]` a measured
   * nothing, as for `logs`. Absent on a server that predates the field.
   */
  findings?: StepFinding[] | null;
  /**
   * run-detail-usefulness W2: a few fields of the first item the step produced
   * (at most 8, long strings clipped server-side), so a row can say what came
   * out without fetching the output. `null` for a step that produced nothing,
   * a row still running, or a run recorded before the field shipped; absent on
   * a server that predates it.
   */
  output_preview?: Record<string, unknown> | null;
}

/** One finding on a step (SDK `EnvelopeFinding`). */
export interface StepFinding {
  level: 'error' | 'warning' | 'info';
  message: string;
  /** The function's own rule id, such as `faces-safe`. */
  check?: string;
  /** Where in the request, in the data picker's path syntax. */
  path?: string;
  /** Domain locators, such as `{ frame: 940 }`. */
  at?: Record<string, unknown>;
}

/**
 * The nesting a run tree is built from is already in `StepOut.node_id`.
 *
 * A sub-flow, a crew-as-node and every loop pass share their parent's run and
 * namespace their step rows with a dot-terminated prefix (`step_prefix`,
 * P4.10), so a row's `node_id` is the qualified path through the run:
 *
 * - `format` — a step of this flow.
 * - `enrich.format` — the `format` step inside the `enrich` sub-flow.
 * - `batch:3.send` — the `send` step of the fourth pass of the `batch` loop.
 *
 * So `GET /api/runs/{id}/steps` returns the whole tree, nesting and all, in one
 * response: there is no child-run id to follow and no second fetch to make. The
 * bare canvas node id — what a canvas selection keys on — is the last segment;
 * the segments before it name the ancestors that invoked it.
 */
export const RUN_STEP_PATH_SEP = '.';
/** Separates a loop node from its pass index inside one path segment. */
export const RUN_STEP_PASS_SEP = ':';

/** A run as the executions list sees it (server `StudioRunOut`). */
export interface StudioRun extends RunOut {
  flow_name: string;
  trigger_type: string;
  step_count: number;
  /** Rolled up onto the run row when it ends — zero until then (OB-T5). */
  tokens_in: number;
  tokens_out: number;
  total_cost_usd: number;
  /**
   * Why `total_cost_usd` is what it is. A zero with `pinned_steps` replayed
   * work paid for elsewhere; a zero with no `metered_steps` ran nothing that
   * reports usage; `unpriced_steps` made calls nobody could price, so the total
   * is a floor. Optional: absent on a server that predates them.
   */
  pinned_steps?: number;
  metered_steps?: number;
  unpriced_steps?: number;
  /**
   * OB2-T8: the worst thing the guardrails did to this run —
   * `clean | flagged | redacted | regenerated | escalated | blocked`, worst
   * wins. Independent of `status`: a blocked run can still have succeeded
   * (the platform substituted a refusal and the flow finished). Raised as
   * verdicts land, including after the run ends.
   */
  trust_status: string;
  /**
   * OB2-T14: this run's OpenTelemetry trace id, computed by the server from
   * the run id. Present so a vendor deep link can be built without the browser
   * re-deriving the hash — two implementations of an id scheme drift, and a
   * drifted trace id links to a page that does not exist.
   */
  trace_id: string;
  /**
   * D-E8: the operator's capture behind a failed run. Present only on the
   * run-detail read, and only where the deployment set
   * `TAMTREE_SHOW_ERROR_DETAILS` — on any other install the API holds no
   * connection that can read the table, so the field is absent rather than
   * withheld.
   */
  error_details?: RunErrorDetails | null;
  /**
   * The run's own assembled output — the explicit `respond_to_webhook` step
   * if the flow has one, else the last step that wrote a doc. Populated on a
   * `succeeded` terminal transition; `null` otherwise, including on a run
   * whose flow produced nothing to point at.
   */
  output_ref: string | null;
  /**
   * Chat run grouping A1: the conversation a chat run is one turn of, and its
   * 1-based place among **all** that conversation's runs — never among the
   * rows a filter left. Null on a pipeline run; optional for a server that
   * predates them.
   */
  conversation_id?: string | null;
  turn?: number | null;
}

/** A conversation folded into one row of the grouped list (server
 *  `StudioConversationGroupOut`, A2). `matching_turns` is how many turns the
 *  filters matched (equal to `turns` unfiltered); `latest` is the latest turn
 *  overall, not the latest match. */
export interface StudioConversationGroup {
  conversation_id: string;
  flow_id: string;
  flow_name: string;
  turns: number;
  matching_turns: number;
  failed_turns: number;
  first_at: string;
  last_active_at: string;
  latest: StudioRun;
  /** The chat's first message, cut short: its name in the history picker. */
  title?: string | null;
  /** The widget visitor the chat belongs to; null for an editor (or API) chat. */
  end_user_id?: string | null;
  total_cost_usd: number;
  tokens_in: number;
  tokens_out: number;
  /** F5: turns the guardrails acted on (trust status above `clean`). */
  flagged_turns?: number;
  /** F5: what the lead last said in the latest turn, cut short; null while
   *  it runs, when it ended without a reply, or for a run from before B1. */
  last_reply?: string | null;
  /** L3: turns whose newest rating (either source) is a thumb up / down. */
  rated_up?: number;
  rated_down?: number;
  /**
   * run-detail-usefulness C3: the step counts behind `total_cost_usd`, summed
   * over every turn (what `StudioRun` carries for one run). Absent on a server
   * that predates them.
   */
  pinned_steps?: number;
  metered_steps?: number;
  unpriced_steps?: number;
  /** N4: the turns' steps and their finished wall clock, summed. Absent on a
   *  server that predates them. */
  step_count?: number;
  duration_ms?: number;
}

export type StudioRunGroupItem =
  | { kind: 'run'; run: StudioRun; conversation?: null }
  | { kind: 'conversation'; conversation: StudioConversationGroup; run?: null };

export interface StudioRunGroupPage {
  items: StudioRunGroupItem[];
  next_cursor: string | null;
}

/** One line of a chat's transcript (server `StudioTranscriptEntry`, A7). */
export interface TranscriptEntry {
  run_id: string;
  turn: number;
  /** `user` a person's message (an approval verdict sets `decision`);
   *  `question` the crew asking mid-turn; `answer` the turn's output;
   *  `error` how a failed turn broke; `notice` any other ending. */
  kind: 'user' | 'question' | 'answer' | 'error' | 'notice';
  text: string;
  seq?: number | null;
  created_at?: string | null;
  decision?: string | null;
  question_kind?: string | null;
  /** 5.7: on an `answer`, the passages its `[n]` markers cite (no passage text). */
  citations?: Array<{ n: number } & Record<string, unknown>> | null;
}

/** `GET /api/conversations/{id}` (A7): one page of turns, oldest first, with
 *  totals over the whole chat. */
export interface StudioConversation {
  conversation_id: string;
  flow_id: string;
  flow_name: string;
  created_at: string;
  last_active_at: string;
  end_user_id: string | null;
  end_user_name: string | null;
  /** The editor's "Chat as a customer" preview, fixed when the chat began.
   *  Optional as the generated client has it (the server defaults it). */
  preview_untrusted?: boolean;
  turn_count: number;
  failed_turns: number;
  total_cost_usd: number;
  tokens_in: number;
  tokens_out: number;
  /**
   * run-detail-usefulness C3: the step counts behind `total_cost_usd`, summed
   * over every turn (what `StudioRun` carries for one run). Absent on a server
   * that predates them.
   */
  pinned_steps?: number;
  metered_steps?: number;
  unpriced_steps?: number;
  /** N4: the turns' steps and their finished wall clock, summed. Absent on a
   *  server that predates them. */
  step_count?: number;
  duration_ms?: number;
  turns: StudioRun[];
  transcript: TranscriptEntry[];
  /** Turns whose events have passed trace retention or were erased. */
  trimmed_run_ids: string[];
  /** Pass back as `beforeTurn` for the page before this one. */
  next_before_turn: number | null;
}

/**
 * The `error_reports` row behind a failure (server `ErrorDetailsOut`) —
 * operator-only. Nothing in here is safe to put in front of a tenant.
 */
export interface RunErrorDetails {
  ref: string;
  captured_at: string;
  activity: string | null;
  attempt: number;
  exception_class: string;
  /** The raw exception text — not the sentence on the banner. */
  message: string;
  traceback: string;
  context: Record<string, unknown>;
}

export interface StudioRunPage {
  items: StudioRun[];
  next_cursor: string | null;
}

export interface NodeOutput {
  node_id: string;
  output_ref: string | null;
  ports: Record<string, Array<{ json: Record<string, unknown> }>>;
  /** Step Workbench 1.4: what the step sent, or in a dry run would have sent
   *  (redacted by the engine). Absent for a step that reports nothing. */
  sent?: Record<string, unknown> | null;
}

export interface RunOutput {
  output_ref: string | null;
  ports: Record<string, Array<{ json: Record<string, unknown> }>>;
}

/** Where a step's output contract came from (server `SchemaProvenance`, T3.3),
 *  strongest first: the flow's author typed it, the node declared it, it was
 *  worked out from the step's own configuration, or it is simply what came out
 *  of the last run. */
export type SchemaProvenance = 'authored' | 'declared' | 'inferred' | 'observed';

/** One insertable field of a step's contract (server `ContractField`).
 *  `expression` is the subscript path to append to a `$json` /
 *  `$node(...).json` reference — §6.7 has no dot access, so it reads
 *  `["customer"]["name"]`, never `.customer.name`. */
export interface ContractField {
  name: string;
  /** The same path for a human: `customer.name`, `items[0].sku`. */
  path: string;
  expression: string;
  /** `string` / `number` / …, `a | b` for a widened union, `any` for unknown. */
  type: string;
  required: boolean;
  /** A value off observed data, truncated; `null` for a pure declaration. */
  sample: string | null;
  /** T3.21b: what the schema's author said this field is (JSON Schema
   *  `description`), `null` when they said nothing. */
  description?: string | null;
  children: ContractField[];
}

/** One way the last run disagreed with what the step promised (server
 *  `SchemaDrift`). Nothing fails on it — it is a badge, which is the point:
 *  everywhere else a stale schema stays quietly wrong until a run breaks. */
export interface SchemaDrift {
  path: string;
  kind: 'missing' | 'extra' | 'type_changed';
  expected: string | null;
  observed: string | null;
  detail: string;
}

/** A step's resolved output contract (server `StepContractOut`) — the one
 *  thing the pill menu, the form seeder and the validator all read. */
export interface StepContract {
  node_id: string;
  port: string;
  /** `null` when nothing is known about this step yet. */
  provenance: SchemaProvenance | null;
  json_schema: Record<string, unknown>;
  fields: ContractField[];
  drift: SchemaDrift[];
  /** Every provenance that had something to say, strongest first. */
  sources: SchemaProvenance[];
  sample_source: 'pinned' | 'run' | null;
  run_id: string | null;
}

/** One published (or gating) version in a flow's history (server `FlowVersionOut`). */
export interface FlowVersion {
  version: number;
  status: 'pending_gate' | 'published' | 'blocked' | 'archived';
  eval_score: number | null;
  published_by: string | null;
  /** The publisher's display name, when the server could resolve it. */
  published_by_name?: string | null;
  published_at: string;
  created_at: string;
  /** The row `flows.active_version_id` points at — the live published version. */
  active: boolean;
  /** Version clarity C1: what the publisher said changed, when they said. */
  note?: string | null;
}

/** A version with its stored definition, for the history diff view (P9.1). */
export interface FlowVersionDetail extends FlowVersion {
  definition: FlowDefinition;
}

/** One page of the flows list (server `StudioFlowPage`). */
export interface StudioFlowPage {
  items: StudioFlowSummary[];
  /** R13: set when `limit` cut the page short; pass it back as `cursor`. */
  next_cursor: string | null;
}

/** List flows, newest-edited first, optionally filtered by organization (P9.3):
 *  folder, project, or tag. Summaries only (R13); without `limit` the whole
 *  catalog comes back, which the pickers and the `/flows` hierarchy rely on. */
export const listFlows = (
  filters: {
    folderId?: string;
    projectId?: string;
    tagId?: string;
    limit?: number;
    cursor?: string;
  } = {},
) => {
  const params = new URLSearchParams();
  if (filters.folderId) params.set('folder_id', filters.folderId);
  if (filters.projectId) params.set('project_id', filters.projectId);
  if (filters.tagId) params.set('tag_id', filters.tagId);
  if (filters.limit) params.set('limit', String(filters.limit));
  if (filters.cursor) params.set('cursor', filters.cursor);
  const query = params.toString();
  return api<StudioFlowPage>(`/api/flows${query ? `?${query}` : ''}`);
};

/** One flow's window figures (server `FlowRollupEntry`) — runs, sparkline,
 *  spend and failures over `window_days`, zero-filled per day. */
export interface FlowRollupEntry {
  flow_id: string;
  runs: number;
  runs_by_day: number[];
  last_run_at: string | null;
  spend_usd: number;
  failed_runs: number;
}

/** Workspace-wide window totals (server `FlowRollupTotals`) for the stat strip. */
export interface FlowRollupTotals {
  flows_total: number;
  added_this_month: number;
  runs: number;
  runs_prev: number;
  avg_run_ms: number | null;
  spend_usd: number;
  spend_prev: number;
}

/** `GET /api/flows/rollup` (server `FlowRollup`) — one batched query set for
 *  the whole `/flows` listing: stat strip, sparklines, "most run"/"highest
 *  spend" sorts, and the "recently run"/"not run in N days" tabs. */
export interface FlowRollup {
  window_days: number;
  totals: FlowRollupTotals;
  items: FlowRollupEntry[];
}

export const getFlowsRollup = (days = 7) =>
  api<FlowRollup>(`/api/flows/rollup?days=${days}`);

export const getFlow = (id: string) =>
  api<StudioFlow>(`/api/flows/${id}`, { headers: editSessionHeaders() });

/** D1a: when a schedule trigger's cron would fire — Temporal's own answer,
 *  for the cron and timezone on screen. Nothing fires, nothing is saved. */
export const previewSchedule = (id: string, cron: string, timezone: string | null) =>
  api<{ next_runs: string[]; timezone: string }>(`/api/flows/${id}/schedule-preview`, {
    method: 'POST',
    body: { cron, timezone },
  });

/** C2a/C2b: who holds a flow's edit lock; `held` is whether this tab does. */
export interface EditLock {
  held: boolean;
  holder: { user_id: string; name: string | null } | null;
  acquired_at: string | null;
  renewed_at: string | null;
  /** The holder stopped renewing: anyone may take over. */
  stale: boolean;
}

/** Acquire, or renew, this tab's edit lock. Held elsewhere: `held: false`. */
export const acquireEditLock = (id: string) =>
  api<EditLock>(`/api/flows/${id}/edit-lock`, { method: 'POST', headers: editSessionHeaders() });

export const takeOverEditLock = (id: string) =>
  api<EditLock>(`/api/flows/${id}/edit-lock/take-over`, {
    method: 'POST',
    headers: editSessionHeaders(),
  });

/** Let go. `keepalive` so it survives the page unloading (`pagehide`) — a
 *  beacon can't carry the CSRF or session header. Best effort: a release that
 *  never lands goes stale in 45 s. */
export const releaseEditLock = (id: string) =>
  fetch(`/api/flows/${id}/edit-lock`, {
    method: 'DELETE',
    keepalive: true,
    credentials: 'same-origin',
    headers: { 'X-Tamtree-Client': 'studio', 'X-Tamtree-Edit-Session': EDIT_SESSION_ID },
  }).catch(() => undefined);

export const createFlow = (
  name: string,
  definition: FlowDefinition,
  flowType: FlowDefinition['flow_type'] = definition.flow_type,
  /** Files the new workflow (authz A6, Q3). Sent only when chosen. */
  folderId: string | null = null,
) =>
  api<StudioFlow>('/api/flows', {
    method: 'POST',
    body: {
      name,
      flow_type: flowType,
      definition,
      ...(folderId ? { folder_id: folderId } : {}),
    },
  });

export const updateFlow = (
  id: string,
  body: {
    name?: string;
    definition?: FlowDefinition;
    description?: string;
    override_managed?: boolean;
    /** C3: the draft revision this edit started from. Sent: a definition
     *  save is refused 409 `stale_draft` when the draft changed since. */
    base_revision_id?: string | null;
  },
) =>
  /* C2b: the editor tab's session rides on every draft write, so a tab that
     doesn't hold the edit lock is refused (423) rather than racing the one
     that does. */
  api<StudioFlow>(`/api/flows/${id}`, { method: 'PUT', body, headers: editSessionHeaders() });

/** P10.21 (G2): clone a flow's draft into a fresh, independent draft flow.
 *  Returns the new flow (`"<name> (copy)"`, no published version, no triggers). */
export const duplicateFlow = (id: string) =>
  api<StudioFlow>(`/api/flows/${id}/duplicate`, { method: 'POST' });

/** Listing conformance: the `FlowActionsMenu` danger item — confirm-gated,
 *  menu-last. The FK cascade removes trigger rows server-side; Temporal
 *  Schedules are deregistered before the row is deleted. */
export const deleteFlow = (id: string) => api<void>(`/api/flows/${id}`, { method: 'DELETE' });

/** P3.1 lifecycle: draft → publish (immutable version) → activate (triggers on). */
export const publishFlow = (id: string, note?: string) =>
  api<StudioFlow>(`/api/flows/${id}/publish`, {
    method: 'POST',
    // C1: the publisher's "What changed?", kept on the version (optional).
    ...(note?.trim() ? { body: { note: note.trim() } } : {}),
  });

/** P7.5: the latest version's gate status + per-suite breakdown. The editor
 *  polls this after a gated publish until `status` leaves `pending_gate`. */
export const getPublishStatus = (id: string) =>
  api<PublishStatus>(`/api/flows/${id}/publish-status`);

/** P9.1 version history: every published/gating version, newest first. */
export const listFlowVersions = (id: string) =>
  api<{ items: FlowVersion[] }>(`/api/flows/${id}/versions`);

/** Version clarity D2: the history's filter. "Published" includes archived
 *  versions (they passed their gate once). */
export type VersionFilter = 'published' | 'gate_failed' | 'all';

/** One page of version history. `pinned` (the live and the newest version,
 *  whatever the filter) comes with every page and is never repeated in
 *  `items`; `next_before` fetches the next, older page. */
export interface FlowVersionPage {
  items: FlowVersion[];
  pinned: FlowVersion[];
  next_before: number | null;
}

export const VERSION_PAGE_SIZE = 20;

export const listFlowVersionPage = (
  id: string,
  { status, before }: { status: VersionFilter; before?: number | null },
) => {
  const query = new URLSearchParams({ status, limit: String(VERSION_PAGE_SIZE) });
  if (before != null) query.set('before', String(before));
  return api<FlowVersionPage>(`/api/flows/${id}/versions?${query.toString()}`);
};

/** Version clarity D3a: what deleting versions does (server `VersionDeleteOut`).
 *  `deleted` is what went — or, on a preview, what would. */
export interface VersionDeleteResult {
  deleted: number[];
  /** Kept, each with why: "it is live". */
  refused: { version: number; reason: string }[];
  /** The runs those versions made, which go with them. */
  runs: number;
  first_run_at: string | null;
  last_run_at: string | null;
  /** Finished eval and gate runs on those versions, which go too. */
  eval_runs: number;
  preview: boolean;
}

/** Delete versions together with their runs. `preview` deletes nothing and
 *  says what would happen — the confirm's numbers. */
export const deleteFlowVersions = (id: string, versions: number[], preview = false) =>
  api<VersionDeleteResult>(`/api/flows/${id}/versions/delete`, {
    method: 'POST',
    body: { versions, preview },
  });

/** One version's stored definition (by version number), for the diff view. */
export const getFlowVersion = (id: string, version: number) =>
  api<FlowVersionDetail>(`/api/flows/${id}/versions/${version}`);

/** CE20: an agent the live version pinned that has moved on since. */
export interface AgentDrift {
  /** A node id, or `node#members[i]` for a member. */
  place: string;
  node_id: string;
  member_index: number | null;
  agent_id: string;
  agent_name: string;
  /** What the live flow runs. */
  pinned_version: number;
  /** What the next Publish pins. */
  current_version: number;
}

/** CE20: the live version's agents that have a newer version. */
export const getAgentDrift = (id: string) =>
  api<{ items: AgentDrift[] }>(`/api/flows/${id}/agent-drift`);

/**
 * **The workflow a run actually executed**, whichever way it was recorded.
 *
 * A run either came from an immutable published version, or was a draft
 * test-run whose definition was snapshotted at launch. Both are exact records;
 * only the first used to have a route, so every draft run fell back to the
 * *live* draft and `/runs/:id` refused to draw its map rather than draw a
 * workflow that may have been edited since.
 *
 * `source` says which was served, so a caller can be honest about what it is
 * showing. A 404 means there is genuinely no record — a draft run from before
 * snapshots, or a pruned version — and the caller may approximate with the live
 * draft *knowing* that is what it is doing.
 */
export interface RunDefinition {
  source: 'version' | 'snapshot';
  flow_version: number;
  definition: FlowDefinition;
}

export const getRunDefinition = (runId: string) =>
  api<RunDefinition>(`/api/runs/${runId}/definition`);

/** Republish an older version through the promotion gate (P9.1): copies its
 *  definition into the draft and stages a new candidate. Responds like publish,
 *  so the caller refetches the flow and resumes `publish-status` polling. */
export const rollbackFlowVersion = (id: string, version: number) =>
  api<StudioFlow>(`/api/flows/${id}/versions/${version}/rollback`, {
    method: 'POST',
    headers: editSessionHeaders(),
  });

/** Version clarity B1: copy version N into the draft and publish nothing — the
 *  live version and the triggers stay as they are. Any version is a valid
 *  source, gate-failed ones included. A draft edit, so the replaced draft stays
 *  in Draft history and a code-managed flow needs the override. */
export const restoreFlowVersion = (id: string, version: number, overrideManaged = false) =>
  api<StudioFlow>(`/api/flows/${id}/versions/${version}/restore`, {
    method: 'POST',
    body: { override_managed: overrideManaged },
    headers: editSessionHeaders(),
  });

/** Draft history: what wrote a revision. `baseline` is the draft a flow had
 *  before its first recorded write. */
export type DraftSource =
  | 'editor'
  | 'restore'
  | 'rollback'
  | 'proposal'
  | 'push'
  | 'import'
  | 'baseline'
  /** C3: a `/v1` PUT — an API key saved the draft. */
  | 'api';

/** `draft_history.summarize` against the revision before. Steps are node ids.
 *  Only the keys with something to say are present. */
export interface DraftSummary {
  initial?: boolean;
  nodes?: number;
  nodes_added?: string[];
  nodes_removed?: string[];
  nodes_changed?: string[];
  connections_added?: number;
  connections_removed?: number;
  params_removed?: Record<string, number>;
}

/** One draft checkpoint (server `DraftRevisionOut`). `updated_at` moves while
 *  an editor checkpoint is still open. */
export interface DraftRevision {
  id: string;
  source: DraftSource;
  author_id: string | null;
  author_name: string | null;
  summary: DraftSummary;
  restored_from: string | null;
  created_at: string;
  updated_at: string;
}

export interface DraftRevisionDetail extends DraftRevision {
  definition: FlowDefinition;
}

/** A publish inside the listed revisions' span ("Published as v7"). */
export interface DraftPublishMarker {
  version: number;
  status: FlowVersion['status'];
  published_at: string;
}

export interface DraftRevisionPage {
  items: DraftRevision[];
  published: DraftPublishMarker[];
  next_cursor: string | null;
}

/** Draft history: the draft's checkpoints, newest first, paged by cursor. */
export const listDraftRevisions = (id: string, cursor?: string) =>
  api<DraftRevisionPage>(
    `/api/flows/${id}/drafts${cursor ? `?cursor=${encodeURIComponent(cursor)}` : ''}`,
  );

export const getDraftRevision = (id: string, revisionId: string) =>
  api<DraftRevisionDetail>(`/api/flows/${id}/drafts/${revisionId}`);

/** Put a revision's whole draft back. Recorded as its own `restore` revision,
 *  so the draft it replaces stays in history. */
export const restoreDraftRevision = (id: string, revisionId: string, overrideManaged = false) =>
  api<StudioFlow>(`/api/flows/${id}/drafts/${revisionId}/restore`, {
    method: 'POST',
    body: { override_managed: overrideManaged },
    headers: editSessionHeaders(),
  });

/** Put one step back as it was in a revision (params, settings, credentials,
 *  note). A step deleted since is re-added with the connections that still fit. */
export const restoreDraftStep = (
  id: string,
  revisionId: string,
  nodeId: string,
  overrideManaged = false,
) =>
  api<StudioFlow>(`/api/flows/${id}/drafts/${revisionId}/restore-step`, {
    method: 'POST',
    body: { node_id: nodeId, override_managed: overrideManaged },
    headers: editSessionHeaders(),
  });

/** P12.2 TR10e: this flow's registered triggers and their health. Empty until
 *  the flow is activated — drawing a trigger node does not register one. */
export const listTriggerHealth = (id: string) =>
  api<{ items: TriggerHealth[] }>(`/api/flows/${id}/triggers`);

/** One key waiting in a digest (server `DigestKeyOut`). `key` is shown as
 *  given; `key_hash` is what Release now names. */
export interface DigestKey {
  key: string;
  key_hash: string;
  count: number;
  first_at: string;
  last_at: string;
  release_at: string;
}

/** A Digest Trigger's waiting items (server `DigestWaitingOut`). */
export interface DigestWaiting {
  trigger_id: string;
  digest_name: string;
  waiting_items: number;
  keys: DigestKey[];
}

/** An active digest the Add to Digest step can choose (server `DigestOptionOut`). */
export interface DigestOption {
  digest_name: string;
  flow_id: string;
  flow_name: string;
}

/** What is waiting in one registered Digest Trigger, oldest key first. */
export const getDigestWaiting = (triggerId: string) =>
  api<DigestWaiting>(`/api/triggers/${triggerId}/digest`);

/** Release now: one key, or every waiting key when `keyHash` is omitted. The
 *  release itself happens in the engine, so the next poll shows the counts drop. */
export const releaseDigest = (triggerId: string, keyHash?: string) =>
  api<{ keys: number }>(`/api/triggers/${triggerId}/digest/release`, {
    method: 'POST',
    body: { key_hash: keyHash ?? null },
  });

/** Items waiting in this flow's registered digests, summed — what the
 *  deactivate dialog warns about (D7: they are kept, not dropped or sent). */
export async function waitingDigestItems(
  flowId: string,
): Promise<{ items: number; digests: string[] }> {
  const { items } = await listTriggerHealth(flowId);
  const digests = await Promise.all(
    items.filter((trigger) => trigger.kind === 'digest').map((t) => getDigestWaiting(t.trigger_id)),
  );
  const waiting = digests.filter((digest) => digest.waiting_items > 0);
  return {
    items: waiting.reduce((sum, digest) => sum + digest.waiting_items, 0),
    digests: waiting.map((digest) => digest.digest_name),
  };
}

/** The workspace's active digests, for the Add to Digest picker. */
export const listDigests = () => api<{ items: DigestOption[] }>('/api/digests');

/** One enabled trigger currently in error, named by its flow (server
 *  `TriggerAttentionOut`) — for the workspace-level "needs attention" banner.
 *  A failing trigger creates no run, so this is how the owner learns a workflow
 *  stopped triggering. `last_error` is server-sanitized. */
export interface TriggerAttention {
  trigger_id: string;
  flow_id: string;
  flow_name: string;
  kind: string;
  node_id: string | null;
  last_fire_at: string | null;
  last_status: string | null;
  last_error: string | null;
}

/** Every enabled trigger across the workspace whose last fire errored, newest
 *  first — powers the Runs page "needs attention" strip. */
export const listTriggerAttention = () =>
  api<{ items: TriggerAttention[] }>('/api/triggers/attention');

export const listGates = (id: string) =>
  api<{ items: PromotionGate[] }>(`/api/flows/${id}/gates`);

export const upsertGate = (id: string, suiteId: string, threshold: number) =>
  api<PromotionGate>(`/api/flows/${id}/gates/${suiteId}`, {
    method: 'PUT',
    body: { threshold },
  });

export const removeGate = (id: string, suiteId: string) =>
  api<void>(`/api/flows/${id}/gates/${suiteId}`, { method: 'DELETE' });

export const activateFlow = (id: string) =>
  api<StudioFlow>(`/api/flows/${id}/activate`, { method: 'POST' });

export const deactivateFlow = (id: string) =>
  api<StudioFlow>(`/api/flows/${id}/deactivate`, { method: 'POST' });

/** Run the draft; with `startNodeId` (P3.4) only that step and its
 *  downstream execute — upstream data comes from pinned outputs. `input` is the
 *  trigger payload for this run (same shape as `/v1 …/run`), staged per run and
 *  never saved into the draft. */
export const startTestRun = (
  flowId: string,
  startNodeId?: string,
  input?: Record<string, unknown>,
  options: TestRunOptions = {},
) => {
  const body = {
    ...(startNodeId ? { start_node_id: startNodeId } : {}),
    ...(input ? { input } : {}),
    ...(options.scope ? { scope: options.scope } : {}),
    ...(options.sourceRunId ? { source_run_id: options.sourceRunId } : {}),
    ...(options.caseId ? { case_id: options.caseId } : {}),
    ...(options.dryRun ? { dry_run: true } : {}),
    ...(options.live && options.live.length > 0 ? { live: options.live } : {}),
    ...(options.rerun && options.rerun.length > 0 ? { rerun: options.rerun } : {}),
    ...(options.stopBefore && options.stopBefore.length > 0 ? { stop_before: options.stopBefore } : {}),
  };
  return api<StudioRun>(`/api/flows/${flowId}/test-run`, {
    method: 'POST',
    ...(Object.keys(body).length > 0 ? { body } : {}),
  });
};

export interface RunListFilters {
  flowId?: string;
  /** Comma list of run statuses; omitted means every status (OB-T7). */
  status?: string;
  /** Comma list of trust rungs; omitted means every rung (OB2-T8). */
  trustStatus?: string;
  /** Window bounds in *days ago* — `since: 7` is "the last week". */
  since?: number;
  until?: number;
}

/** The server's sort (LS5): `started`, `duration` or `cost`, `-` for largest
 *  first. Absent is `-started`. A cursor is only valid with the order that
 *  made it. */
export type RunOrder = 'started' | '-started' | 'duration' | '-duration' | 'cost' | '-cost';

function runListQuery(
  options: RunListFilters & {
    conversationId?: string;
    cursor?: string;
    limit?: number;
    order?: RunOrder;
  },
): string {
  const params = new URLSearchParams();
  if (options.flowId) params.set('flow_id', options.flowId);
  if (options.status) params.set('status', options.status);
  if (options.trustStatus) params.set('trust_status', options.trustStatus);
  if (options.since != null) params.set('since', String(options.since));
  if (options.until != null) params.set('until', String(options.until));
  if (options.conversationId) params.set('conversation_id', options.conversationId);
  if (options.cursor) params.set('cursor', options.cursor);
  if (options.limit) params.set('limit', String(options.limit));
  if (options.order && options.order !== '-started') params.set('order', options.order);
  const query = params.toString();
  return query ? `?${query}` : '';
}

/** `conversationId` (A1) narrows to one chat's turns — still newest first. */
export const listRuns = (
  options: RunListFilters & {
    conversationId?: string;
    cursor?: string;
    limit?: number;
    order?: RunOrder;
  } = {},
) => api<StudioRunPage>(`/api/runs${runListQuery(options)}`);

export const getConversation = (id: string, beforeTurn?: number) =>
  api<StudioConversation>(
    `/api/conversations/${id}${beforeTurn ? `?before_turn=${beforeTurn}` : ''}`,
  );

/** A2: the same list with each conversation folded into one row. The same
 *  filters; a conversation is listed when any of its turns matches. `q` (F5)
 *  searches what was said — a person's message or a reply — and leaves runs
 *  outside a chat out. */
export const listRunsGrouped = ({
  q,
  ...options
}: RunListFilters & { cursor?: string; limit?: number; q?: string; order?: RunOrder } = {}) => {
  const query = runListQuery(options);
  const search = q?.trim() ? `${query ? '&' : '?'}q=${encodeURIComponent(q.trim())}` : '';
  return api<StudioRunGroupPage>(`/api/runs/grouped${query}${search}`);
};

export const getRun = (id: string) => api<StudioRun>(`/api/runs/${id}`);

export const getRunSteps = (id: string) => api<{ items: StepOut[] }>(`/api/runs/${id}/steps`);

export const getNodeOutput = (runId: string, nodeId: string) =>
  api<NodeOutput>(`/api/runs/${runId}/nodes/${nodeId}/output`);

export const getRunOutput = (runId: string) => api<RunOutput>(`/api/runs/${runId}/output`);

/** T3.3: what this step emits, merged from every provenance there is. Read
 *  against the *draft*, so it describes the flow being edited rather than the
 *  one last published. `runId` pins the samples to a particular run; without
 *  one the server takes the most recent run that produced output. */
/** T3.7: the state of one step's "listen for a test event" window (server
 *  `WebhookCaptureOut`). `armed: false` is the resting state, not an error. */
export interface WebhookCapture {
  armed: boolean;
  /** Where a sender should post, while something is armed. */
  url: string | null;
  expires_at: string | null;
  /** The window closed with nothing caught — a different state from not armed. */
  expired: boolean;
  captured_at: string | null;
  /** The delivery, as JSON. `null` until one arrives. */
  payload: unknown;
}

const capturePath = (flowId: string, nodeId: string) =>
  `/api/flows/${flowId}/steps/${encodeURIComponent(nodeId)}/webhook-capture`;

export const armWebhookCapture = (flowId: string, nodeId: string) =>
  api<WebhookCapture>(capturePath(flowId, nodeId), { method: 'POST' });

export const getWebhookCapture = (flowId: string, nodeId: string) =>
  api<WebhookCapture>(capturePath(flowId, nodeId));

export const stopWebhookCapture = (flowId: string, nodeId: string) =>
  api<void>(capturePath(flowId, nodeId), { method: 'DELETE' });

/** Version clarity D1b: what "Fetch sample now" found at a polling trigger's
 *  source (server `PollSampleOut`). Fetched on the worker from the saved draft;
 *  the trigger's dedupe state is never touched. `error` is an answer, not a
 *  failure: the endpoint was unreachable, said the way the trigger's health
 *  row would say it. */
export interface PollSample {
  /** The items that passed the trigger's filter, at most 20. */
  items: Record<string, unknown>[];
  /** What one run would start with — all of `items` in batch mode, the first
   *  in per-item mode. "Use as test data" keeps these. */
  run_items: Record<string, unknown>[];
  /** How many items the response held, before the filter and the cap. */
  total: number;
  filtered_count: number;
  filter_error: string | null;
  error: string | null;
}

export const samplePollTrigger = (flowId: string, nodeId: string) =>
  api<PollSample>(`/api/flows/${flowId}/steps/${encodeURIComponent(nodeId)}/poll-sample`, {
    method: 'POST',
  });

export const getStepContract = (
  flowId: string,
  nodeId: string,
  options: { port?: string; runId?: string } = {},
) => {
  const params = new URLSearchParams();
  if (options.port) params.set('port', options.port);
  if (options.runId) params.set('run_id', options.runId);
  const query = params.toString();
  return api<StepContract>(
    `/api/flows/${flowId}/steps/${encodeURIComponent(nodeId)}/contract${query ? `?${query}` : ''}`,
  );
};

/**
 * Answer a run parked on an approval gate. A 409 means someone else — or the
 * gate's own deadline — already answered: the caller refetches rather than
 * retrying, because the decision it was about to send no longer applies.
 */
export const postRunDecision = (
  runId: string,
  body: { node_id: string; decision: 'approve' | 'reject'; message?: string },
) => api<{ run_id: string }>(`/api/runs/${runId}/human`, { method: 'POST', body });

/**
 * Ask a running (or parked) run to stop. Requests Temporal's own workflow
 * cancellation and returns before the run actually finishes — the caller
 * reads the eventual `cancelled` status off the stream/poll, same async
 * contract as `postRunDecision`. A 409 means the run already finished.
 */
export const cancelRun = (runId: string) =>
  api<{ run_id: string }>(`/api/runs/${runId}/cancel`, { method: 'POST' });

/**
 * One persisted §17.4 trace event (OB-T1). Note the shape: this is an
 * *envelope* — the promoted columns the read API filters on, plus the whole
 * stored event under `payload`. A model call's tokens and cost live in there,
 * not at the top level.
 */
export interface RunEventOut {
  seq: number;
  event: string;
  member: string | null;
  iteration: number | null;
  step_id: string | null;
  created_at: string;
  payload: Record<string, unknown>;
}

/** OB-T2: the captured prompt and response behind one `llm_call`. */
export interface RunEventPayload {
  seq: number;
  model: string;
  provider: string;
  truncated: boolean;
  messages: Array<{ role?: string; content?: unknown }>;
  completion: Record<string, unknown>;
}

/** The event types the agent-trace panel renders (OB-T6). */
export const TRACE_EVENT_TYPES =
  'think,act,observe,guardrail,awaiting_human,human_message,llm_call';

export const getRunEvents = (runId: string, types = TRACE_EVENT_TYPES) =>
  api<{ items: RunEventOut[]; next_after_seq: number | null }>(
    `/api/runs/${runId}/events?types=${encodeURIComponent(types)}&limit=500`,
  );

/** One page of a run's persisted trace after `afterSeq` (OB-T1). */
export const getRunEventsAfter = (runId: string, types: string, afterSeq = 0) =>
  api<{ items: RunEventOut[]; next_after_seq: number | null }>(
    `/api/runs/${runId}/events?types=${encodeURIComponent(types)}&after_seq=${afterSeq}&limit=500`,
  );

export const getRunEventPayload = (runId: string, seq: number) =>
  api<RunEventPayload>(`/api/runs/${runId}/events/${seq}/payload`);

/** The SSE endpoint the editor tails during a test run. */
export const runStreamUrl = (runId: string, after?: string) => {
  const base = `/api/runs/${runId}/stream`;
  return after ? `${base}?after=${encodeURIComponent(after)}` : base;
};

/** Step Workbench 3.1: what one field resolves to against one input item,
 *  by the engine's evaluator (server `FieldPreview`). `static` is a value with
 *  no expression; `warning` resolved but looks wrong (a field the item does
 *  not have, with `suggestion`, or a type the param does not take). */
export interface FieldPreview {
  status: 'ok' | 'warning' | 'error' | 'static';
  value?: unknown;
  type?: string | null;
  message?: string | null;
  suggestion?: string | null;
}

export interface PreviewResult {
  fields: Record<string, FieldPreview>;
  item: number;
  items: number;
}

export const previewExpressions = (
  flowId: string,
  nodeId: string,
  body: {
    fields: Record<string, unknown>;
    run_id?: string;
    item?: number;
    sample_items?: Array<Record<string, unknown>>;
  },
) =>
  api<PreviewResult>(`/api/flows/${flowId}/nodes/${nodeId}/preview`, {
    method: 'POST',
    body,
  });

/** Step Workbench 1.2-1.6: what a scoped run or a Test step covers. */
export interface TestRunOptions {
  scope?: 'flow' | 'step' | 'from';
  sourceRunId?: string;
  caseId?: string;
  dryRun?: boolean;
  live?: string[];
  /** resume-plan R5: steps to run although the source run recorded them. */
  rerun?: string[];
  /** resume-plan R5: the run ends cleanly before these steps. */
  stopBefore?: string[];
}

/** resume-plan R5 (D7): the one source a run-plan row picks. */
export type PlanSource = 'reuse' | 'case' | 'run' | 'send' | 'preview' | 'stop';

/** One step of a run plan (server `PlanStepOut`). */
export interface PlanStep {
  node_id: string;
  node_type: string;
  name: string;
  how: 'run' | 'pinned' | 'mocked' | 'recorded' | 'skipped' | 'stopped';
  from_run_id: string | null;
  side_effecting: boolean;
  mode: 'live' | 'dry_run' | 'blocked' | null;
  /** Send plan S3: what a live send of the step reaches (`POST host`, `s3://bucket`). */
  target?: string | null;
  /** Send plan S3: the running dry-run steps feeding this one — its input is their placeholder. */
  fed_by_dry_run?: string[];
  /** resume-plan R5: what the run panel's row can pick, and why not. */
  options?: Array<{ source: PlanSource; available: boolean; reason: string | null }>;
  changed?: Array<{ path: string; before: unknown; after: unknown }>;
  input_changed?: string[];
  recorded_cost?: { duration_ms: number; tokens_in: number; tokens_out: number; cost_usd: number } | null;
  recorded_dry_run?: boolean | null;
  default?: PlanSource | null;
  /** Always false since continue-gating D3: nothing before the start is a choice. */
  needs_choice?: boolean;
}

/** continue-gating D1/D7 (server `PlanGateOut`): a start that can't run
 *  without running a step before it, and the step the reason names. */
export interface PlanGate {
  node_id: string;
  reason: 'no_saved_output' | 'sent_nothing' | 'no_data';
  step: string;
}

/** The run plan, and continue-gating's answer for it (D8): whether the asked-
 *  for start is blocked, and every start Start at grays out. */
export interface RunPlan {
  plan: PlanStep[];
  blocked?: PlanGate | null;
  starts?: PlanGate[];
}

export const getRunPlan = (
  flowId: string,
  startNodeId: string | undefined,
  options: TestRunOptions = {},
) =>
  api<RunPlan>(`/api/flows/${flowId}/run-plan`, {
    method: 'POST',
    body: {
      ...(startNodeId ? { start_node_id: startNodeId } : {}),
      ...(options.scope ? { scope: options.scope } : {}),
      ...(options.sourceRunId ? { source_run_id: options.sourceRunId } : {}),
      ...(options.caseId ? { case_id: options.caseId } : {}),
      ...(options.dryRun ? { dry_run: true } : {}),
      ...(options.live && options.live.length > 0 ? { live: options.live } : {}),
      ...(options.rerun && options.rerun.length > 0 ? { rerun: options.rerun } : {}),
      ...(options.stopBefore && options.stopBefore.length > 0 ? { stop_before: options.stopBefore } : {}),
    },
  });

export type TestStepMode = 'dry_run' | 'live' | 'pinned';

/** The ephemeral Test step's answer (server `StepTestOut`): not a run. */
export interface StepTestResult {
  node_id: string;
  status: 'succeeded' | 'failed' | 'needs_run';
  ports: Record<string, Array<{ json: Record<string, unknown> }>>;
  logs: string[] | null;
  sent: Record<string, unknown> | null;
  dry_run: boolean;
  duration_ms: number;
  tokens_in: number;
  tokens_out: number;
  cost_usd: number | null;
  error: string | null;
  error_field: string | null;
  pinned: boolean;
  upstream: Array<{ node_id: string; status: string; duration_ms: number; error: string | null; dry_run: boolean }>;
  /** Every earlier step's output this test used or produced, by node id then port. */
  upstream_outputs?: Record<string, Record<string, Array<{ json: Record<string, unknown> }>>>;
  plan: PlanStep[];
}

export const testStep = (
  flowId: string,
  nodeId: string,
  body: {
    definition?: unknown;
    source?: { run_id?: string; case_id?: string };
    inputs?: Record<string, Array<Record<string, unknown>>>;
    mode?: TestStepMode;
    item?: number;
    live?: string[];
  },
) =>
  api<StepTestResult>(`/api/flows/${flowId}/nodes/${nodeId}/test-step`, {
    method: 'POST',
    body,
  });

/** Step Workbench 9.1: new params for the step so its output looks like `target_output`. */
export const proposeStepChange = (
  flowId: string,
  nodeId: string,
  body: {
    target_output: unknown;
    instruction?: string;
    params: Record<string, unknown>;
    input_sample?: Array<Record<string, unknown>>;
    current_output?: unknown;
  },
) =>
  api<{ params: Record<string, unknown>; summary: string }>(
    `/api/flows/${flowId}/nodes/${nodeId}/propose`,
    { method: 'POST', body },
  );

/** Step Workbench 9.3: what the step did, or why it failed. */
export const explainStep = (
  flowId: string,
  nodeId: string,
  body: {
    params: Record<string, unknown>;
    input_sample?: Array<Record<string, unknown>>;
    sent?: Record<string, unknown> | null;
    output?: unknown;
    error?: string | null;
  },
) =>
  api<{ explanation: string }>(`/api/flows/${flowId}/nodes/${nodeId}/explain`, {
    method: 'POST',
    body,
  });

/** conversation-debugging L1: one crew turn tried on the draft. */
export interface TurnTry {
  id: string;
  status: string;
  created_at: string;
  completed_at: string | null;
}

/** L1: re-run a finished crew turn on the draft (its message, the turns before
 *  it replayed), simulated. The new run is scratch work no list shows. */
export const tryTurnOnDraft = (runId: string) =>
  api<{ run_id: string; replay_of_run_id: string }>(`/api/runs/${runId}/try-on-draft`, {
    method: 'POST',
  });

/** L1: the turn's tries on the draft, newest first. */
export const listTurnTries = (runId: string) =>
  api<{ items: TurnTry[] }>(`/api/runs/${runId}/tries`);

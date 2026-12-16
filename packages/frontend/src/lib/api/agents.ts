/**
 * Agents API mirrors (P-AGENTS): `/api/agents` CRUD. A reusable agent
 * definition — instructions, model, persona, policies, and skill/tool/knowledge
 * attachments — that a crew's lead references by id. Field names match the
 * server's Pydantic models; the JSON is the contract.
 */

import { api } from './api';
import type { MemoryMode } from './memories';

/**
 * The model collection this agent routes through, by **slug**.
 *
 * It used to be a three-value union (`fast | balanced | deep`). Collections are
 * workspace data now, so the type is a slug the server validates rather than a
 * closed set the client can check — an alias rather than a bare `string`,
 * because "which string is this" is the whole question at every call site.
 *
 * The wire field keeps the name `model_tier`: it is a normative key of the
 * persisted crew definition and the flow format is frozen, so only the values
 * widened.
 */
export type ModelCollectionSlug = string;

/**
 * The resolved attachment summaries the server sends alongside the id
 * arrays: enough to render the agent's whole capability surface — names,
 * sources, and any status that decayed after attach — from one payload, with no
 * catalog download. Ordered by `attach_order`.
 */
export interface AgentToolSummary {
  id: string;
  name: string;
  description: string;
  side_effecting: boolean;
  review_status: string;
  mcp_server_id: string | null;
  mcp_server_name: string | null;
  kind: string;
  /** Per-attachment opt-out resolved for this agent's active version: lets a
   *  side-effecting tool run without pausing for approval (HIL gate triage). */
  allow_autonomous: boolean;
}

/** One entry of `AgentCreate`/`AgentUpdate`'s `tool_options`, keyed by tool id.
 *  Mirrors the server's `ToolAttachOptions`. */
export interface ToolAttachOption {
  allow_autonomous: boolean;
}

/** A switched-on built-in tool — `web_fetch`, … — and
 *  its approval opt-out, which only `http_request` (side-effecting) uses.
 *  Mirrors the server's `BuiltinToolEntry`. */
export interface BuiltinToolEntry {
  id: BuiltinToolId;
  allow_autonomous: boolean;
  /** `code_run` only: when it asks first. Absent reads as the default,
   *  `after_untrusted_content`. */
  approval?: CodeRunApproval;
}

export type BuiltinToolId =
  | 'web_fetch'
  | 'web_search'
  | 'http_request'
  | 'current_datetime'
  | 'code_run';

/** `code_run`'s approval modes. */
export type CodeRunApproval = 'always' | 'after_untrusted_content' | 'never';

/** `GET /api/agents/builtin-tools`: whether each built-in can be switched on in
 *  this workspace, and if not, the sentence saying how to set it up. */
export interface BuiltinToolStatus {
  id: BuiltinToolId;
  available: boolean;
  hint: string | null;
}

export interface AgentSkillSummary {
  skill_version_id: string;
  skill_id: string;
  name: string;
  version: number;
  scan_status: string;
}

export interface AgentKnowledgeSummary {
  id: string;
  name: string;
}

export interface Agent {
  id: string;
  name: string;
  /** One plain-language line: what this agent is for. Unversioned identity,
   *  like `name` -- editing it does not publish a version. */
  description: string | null;
  version: number;
  instructions: string;
  model_profile_id: string | null;
  model_profile_name: string | null;
  persona_id: string | null;
  persona_name: string | null;
  policy_ids: string[];
  allow_general_subagents: boolean;
  memory_mode: MemoryMode;
  model_tier: ModelCollectionSlug | null;
  skill_version_ids: string[];
  tool_ids: string[];
  knowledge_base_ids: string[];
  /** The server always sends it; optional so payloads and fixtures from
   *  before built-ins still type, read as `?? []`. */
  builtin_tools?: BuiltinToolEntry[];
  tools: AgentToolSummary[];
  skills: AgentSkillSummary[];
  knowledge: AgentKnowledgeSummary[];
  created_at: string;
  updated_at: string;
}

export interface AgentCreate {
  name: string;
  description?: string | null;
  instructions?: string;
  model_profile_id?: string | null;
  persona_id?: string | null;
  policy_ids?: string[];
  allow_general_subagents?: boolean;
  memory_mode?: MemoryMode;
  model_tier?: ModelCollectionSlug | null;
  skill_version_ids?: string[];
  tool_ids?: string[];
  /** Keyed by tool id, parallel to `tool_ids` (not nested inside it). Load-bearing
   *  PATCH semantics: sent — even `{}` or `null` — replaces the flags outright for
   *  the tool set in this request; a tool id in `tool_ids` but absent here defaults
   *  to `false`. Omitted entirely instead copies each continuing tool's flag
   *  forward from the active version — see `versionToUpdate` in `agent-form.ts`
   *  for the one case (restoring an old version) that relies on this distinction. */
  tool_options?: Record<string, ToolAttachOption>;
  knowledge_base_ids?: string[];
  /** Sent = full replace; omitted copies forward (`AgentUpdate`) or takes the
   *  server's creation default (`AgentCreate`). */
  builtin_tools?: BuiltinToolEntry[];
}

export interface AgentUpdate {
  name?: string;
  description?: string | null;
  instructions?: string;
  model_profile_id?: string | null;
  persona_id?: string | null;
  policy_ids?: string[];
  allow_general_subagents?: boolean;
  memory_mode?: MemoryMode;
  model_tier?: ModelCollectionSlug | null;
  skill_version_ids?: string[];
  tool_ids?: string[];
  /** Keyed by tool id, parallel to `tool_ids` (not nested inside it). Load-bearing
   *  PATCH semantics: sent — even `{}` or `null` — replaces the flags outright for
   *  the tool set in this request; a tool id in `tool_ids` but absent here defaults
   *  to `false`. Omitted entirely instead copies each continuing tool's flag
   *  forward from the active version — see `versionToUpdate` in `agent-form.ts`
   *  for the one case (restoring an old version) that relies on this distinction. */
  tool_options?: Record<string, ToolAttachOption>;
  knowledge_base_ids?: string[];
  /** Sent = full replace; omitted copies forward (`AgentUpdate`) or takes the
   *  server's creation default (`AgentCreate`). */
  builtin_tools?: BuiltinToolEntry[];
  /** The version the form was loaded from. When it is no longer current the
   *  save fails with 409 rather than reverting a change made meanwhile. */
  expected_version?: number;
}

export const listAgents = () => api<{ items: Agent[] }>('/api/agents');

export const listBuiltinToolStatus = () =>
  api<BuiltinToolStatus[]>('/api/agents/builtin-tools');

export const getAgent = (id: string) => api<Agent>(`/api/agents/${id}`);

export const createAgent = (body: AgentCreate) =>
  api<Agent>('/api/agents', { method: 'POST', body });

export const updateAgent = (id: string, body: AgentUpdate) =>
  api<Agent>(`/api/agents/${id}`, { method: 'PATCH', body });

export const deleteAgent = (id: string) => api<void>(`/api/agents/${id}`, { method: 'DELETE' });

/**
 * The rail's data: what the agent cost and who used it, by
 * per-run attribution against the exact `flow_versions` row each run executed.
 * `avg_cost_per_run_usd`, `total_cost_usd` and `spend_today_usd` are `Decimal`
 * on the server, so they arrive as JSON strings — never coerce and re-round
 * them as floats before display.
 */
export interface AgentUsedByFlow {
  flow_id: string;
  name: string;
  runs: number;
  last_run_at: string | null;
}

export interface AgentModelUsage {
  provider: string;
  model: string;
  calls: number;
}

export interface AgentInsights {
  window_days: number;
  used_by: AgentUsedByFlow[];
  runs: number;
  /** `null` when no completed run in the window — never a fabricated 0. */
  avg_run_ms: number | null;
  avg_cost_per_run_usd: string | null;
  /** Per `usage_ledger` row, i.e. per execution segment — not per model call.
   *  Check the ledger's grain before labelling this "per turn". */
  avg_tokens_in_per_turn: number | null;
  avg_tokens_out_per_turn: number | null;
  total_tokens_in: number;
  total_tokens_out: number;
  total_cost_usd: string;
  /**
   * The band behind `total_cost_usd`. `cost_exact` is what the provider (or this
   * workspace's own price list) says; `cost_estimated` is a public rate card;
   * `unpriced_calls` is spend that no rung could price and that is therefore in
   * neither figure. A total presented alone hides that last one.
   */
  cost_exact: string;
  cost_estimated: string;
  unpriced_calls: number;
  /**
   * The spend tied to *this* agent by ledger key — its own crew-member
   * rows, its lead rows where it is the crew root, and its `agent_step` rows.
   * Unlike `total_cost_usd` this one **is** summable across agents.
   */
  own_cost_usd: string;
  /**
   * Runs in the window that spent money none of which could be tied to
   * this agent — almost always runs recorded before per-member metering. It is
   * what stops a low `own_cost_usd` reading as a confident zero, and it decays
   * on its own as those runs age out of the window.
   */
  unattributed_runs: number;
  spend_today_usd: string;
  models: AgentModelUsage[];
}

export const getAgentInsights = (id: string, days = 7) =>
  api<AgentInsights>(`/api/agents/${id}/insights?days=${days}`);

/**
 * The version history feed. `instructions_preview` is already
 * markdown-stripped server-side; the client never re-parses raw instructions
 * just to summarize them.
 */
export interface AgentVersionSummary {
  version: number;
  created_at: string;
  instructions_preview: string;
  model_profile_name: string | null;
  persona_name: string | null;
  memory_mode: MemoryMode;
  model_tier: ModelCollectionSlug | null;
  tool_count: number;
  skill_count: number;
  knowledge_count: number;
}

export interface AgentVersionPage {
  items: AgentVersionSummary[];
  total: number;
}

/** One historical version, fully resolved — the same `_VERSION_FIELDS` shape
 *  `Agent` carries, minus the unversioned `id`/`name`/`description`.
 *  What "Restore this version" reads before building its PATCH body. */
export interface AgentVersionDetail {
  agent_id: string;
  version: number;
  created_at: string;
  instructions: string;
  model_profile_id: string | null;
  model_profile_name: string | null;
  persona_id: string | null;
  persona_name: string | null;
  policy_ids: string[];
  allow_general_subagents: boolean;
  memory_mode: MemoryMode;
  model_tier: ModelCollectionSlug | null;
  skill_version_ids: string[];
  tool_ids: string[];
  knowledge_base_ids: string[];
  /** The server always sends it; optional so payloads and fixtures from
   *  before built-ins still type, read as `?? []`. */
  builtin_tools?: BuiltinToolEntry[];
  tools: AgentToolSummary[];
  skills: AgentSkillSummary[];
  knowledge: AgentKnowledgeSummary[];
}

export const getAgentVersions = (id: string, limit = 20, offset = 0) =>
  api<AgentVersionPage>(`/api/agents/${id}/versions?limit=${limit}&offset=${offset}`);

export const getAgentVersion = (id: string, version: number) =>
  api<AgentVersionDetail>(`/api/agents/${id}/versions/${version}`);

/**
 * The active-graph reference scan behind the header subtitle and
 * the delete-confirm copy. Active flow version only; a flow whose *draft*
 * references this agent does not count (stated in the endpoint docstring).
 */
/**
 * One place a workflow names the agent — as a crew's lead, one of its
 * members, or another step (a pipeline's Agent step) — and the sections it
 * changes there (`override-sections.json` ids).
 */
export interface AgentUsageReference {
  role: 'lead' | 'member' | 'step';
  member_name?: string | null;
  overridden?: string[];
}

export interface AgentUsageFlow {
  flow_id: string;
  name: string;
  flow_type: string;
  updated_at: string;
  references?: AgentUsageReference[];
}

export interface AgentUsagePage {
  items: AgentUsageFlow[];
}

export const getAgentUsage = (id: string) => api<AgentUsagePage>(`/api/agents/${id}/usage`);

/** Save as new agent: `overrides` is the crew's record (the lead's
 *  `overrides` param, or a member entry). */
export interface AgentDerive {
  name: string;
  overrides?: Record<string, unknown>;
}

export const deriveAgent = (baseId: string, body: AgentDerive) =>
  api<Agent>(`/api/agents/${baseId}/derive`, { method: 'POST', body });

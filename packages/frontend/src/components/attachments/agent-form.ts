/**
 * The agent edit form's shape and its two conversions — `Agent` in, `AgentUpdate`
 * out. Lifted verbatim from `AgentDetailPage` so the page and the
 * canvas config drawer edit through one implementation; pure and React-free
 * so the round-trip and the dirty check are unit-testable without mounting.
 */

import type {
  Agent,
  AgentCreate,
  AgentUpdate,
  AgentVersionDetail,
  CodeRunApproval,
  ToolAttachOption,
} from '../../lib/api/agents';
import {
  builtinEntries,
  codeRunApprovalOf,
  DEFAULT_BUILTIN_TOOLS,
  DEFAULT_CODE_RUN_APPROVAL,
} from '../../lib/builtin-tools';
import type { MemoryMode } from '../../lib/api/memories';

/** Radix Select has no empty-string value, so the UI needs an "unset" sentinel. */
export const NONE = '__none__';

export interface AgentFormState {
  name: string;
  /** '' when unset -- the API's null and the form's empty string mean the same
   *  thing here, and `toUpdate` maps '' back to null so a cleared box clears
   *  the column rather than storing a blank. */
  description: string;
  instructions: string;
  model_profile_id: string;
  persona_id: string;
  policy_ids: string[];
  skill_version_ids: string[];
  tool_ids: string[];
  knowledge_base_ids: string[];
  allow_general_subagents: boolean;
  memory_mode: MemoryMode;
  /** A model-collection slug, or `NONE` for "don't route". Any slug the
   *  workspace has, not a fixed set — the picker reads the live list. */
  model_tier: string;
  /**
   * Per-tool HIL-gate opt-out (hil-gate-triage phase 3). Holds **only the
   * `true` entries**, keyed by tool id — a tool absent from this map is
   * treated as `false` (gated, the default). This sparse-truthy shape is what
   * `isAgentFormDirty` and `toggleFormId` below assume: comparing it like an
   * ordinary object would always read as "changed" since `toForm` builds a
   * fresh one on every call.
   */
  tool_allow_autonomous: Record<string, boolean>;
  /** The switched-on built-in tools (`web_fetch`, …), by id. A list so
   *  `toggle` and the set-wise dirty check treat it like the other lists. */
  builtin_tools: string[];
  /** The built-ins' approval opt-out, sparse-truthy like
   *  `tool_allow_autonomous` (only `http_request` can need one). */
  builtin_allow_autonomous: Record<string, boolean>;
  /** When `code_run` asks first. Kept while it is switched off, so
   *  switching it back on restores the choice; only sent with it on. */
  code_run_approval: CodeRunApproval;
}

/**
 * A blank form, for a record that does not exist yet (`/agents/new`).
 *
 * The values are the **server's own creation defaults** (`AgentCreate` in
 * `agents_api.py`), not zero values: `memory_mode` starts at `long_term` and
 * every attachment list empty. An untouched form must describe the agent that
 * `POST /api/agents` would actually make — a form showing "No memory" while the
 * server writes `long_term` is a form that lies before you have touched it.
 *
 * `instructions` is the one deliberate mismatch. The server fills in its own
 * default only for an **absent** field, so the create page omits the key when
 * the box is blank rather than posting `''` — see `AgentNewPage`.
 */
export function emptyAgentForm(): AgentFormState {
  return {
    name: '',
    description: '',
    instructions: '',
    model_profile_id: NONE,
    persona_id: NONE,
    policy_ids: [],
    skill_version_ids: [],
    tool_ids: [],
    knowledge_base_ids: [],
    allow_general_subagents: false,
    memory_mode: 'long_term',
    model_tier: NONE,
    tool_allow_autonomous: {},
    // The server starts a new agent with the read-only pair switched on.
    builtin_tools: [...DEFAULT_BUILTIN_TOOLS],
    builtin_allow_autonomous: {},
    code_run_approval: DEFAULT_CODE_RUN_APPROVAL,
  };
}

/** The form keys that hold an id list — the ones `toggle` can flip. */
export type AgentFormListKey =
  | 'policy_ids'
  | 'skill_version_ids'
  | 'tool_ids'
  | 'knowledge_base_ids'
  | 'builtin_tools';

export function toForm(agent: Agent): AgentFormState {
  return {
    name: agent.name,
    description: agent.description ?? '',
    instructions: agent.instructions,
    model_profile_id: agent.model_profile_id ?? NONE,
    persona_id: agent.persona_id ?? NONE,
    policy_ids: agent.policy_ids,
    skill_version_ids: agent.skill_version_ids,
    tool_ids: agent.tool_ids,
    knowledge_base_ids: agent.knowledge_base_ids,
    allow_general_subagents: agent.allow_general_subagents,
    memory_mode: agent.memory_mode,
    model_tier: agent.model_tier ?? NONE,
    tool_allow_autonomous: toolAllowAutonomousMap(agent.tools),
    builtin_tools: (agent.builtin_tools ?? []).map((entry) => entry.id),
    builtin_allow_autonomous: toolAllowAutonomousMap(agent.builtin_tools ?? []),
    code_run_approval: codeRunApprovalOf(agent.builtin_tools ?? []),
  };
}

/** Build the sparse-truthy `tool_allow_autonomous` map off a set of tool
 *  summaries — shared by `toForm` (the active agent's tools) and
 *  `versionToUpdate` (a historical version's own tools). */
function toolAllowAutonomousMap(
  tools: { id: string; allow_autonomous: boolean }[],
): Record<string, boolean> {
  return Object.fromEntries(
    tools.filter((t) => t.allow_autonomous).map((t) => [t.id, true]),
  );
}

export function toUpdate(form: AgentFormState): AgentUpdate {
  return {
    name: form.name.trim(),
    description: form.description.trim() || null,
    instructions: form.instructions,
    // '' detaches on the server; NONE is the UI's empty sentinel.
    model_profile_id: form.model_profile_id === NONE ? '' : form.model_profile_id,
    persona_id: form.persona_id === NONE ? '' : form.persona_id,
    policy_ids: form.policy_ids,
    skill_version_ids: form.skill_version_ids,
    tool_ids: form.tool_ids,
    // Always sent, never omitted: the form always knows its full current
    // state, so this is exactly the "sent = full replace" case `tool_options`
    // documents on `AgentUpdate` — a continuing tool's flag only survives
    // because `toForm` seeded it from the agent in the first place.
    tool_options: toolOptionsFromForm(form),
    knowledge_base_ids: form.knowledge_base_ids,
    // Always sent: a full replace, like `tool_ids`.
    builtin_tools: builtinEntries(
      form.builtin_tools,
      form.builtin_allow_autonomous,
      form.code_run_approval,
    ),
    allow_general_subagents: form.allow_general_subagents,
    memory_mode: form.memory_mode,
    // null turns routing off on the server; NONE is the UI's empty sentinel.
    model_tier: form.model_tier === NONE ? null : form.model_tier,
  };
}

/** Every attached tool's `tool_options` entry, off the form's sparse-truthy
 *  `tool_allow_autonomous` map — shared by `toUpdate` and `formToCreate`. */
function toolOptionsFromForm(form: AgentFormState): Record<string, ToolAttachOption> {
  return Object.fromEntries(
    form.tool_ids.map((id) => [id, { allow_autonomous: form.tool_allow_autonomous[id] ?? false }]),
  );
}

/**
 * Duplicate — the current form as a fresh `AgentCreate`, under a
 * caller-given `name` (the "Copy of {name}"/409-retry suffixing lives in the
 * caller, not here — this just does the field mapping, same `''`→unset,
 * `NONE`→unset conventions `toUpdate` uses). `createAgent`'s own handler maps
 * `''`/`None` identically to `update_agent`'s (`body.field or None`), so the
 * same sentinel mapping is correct for both.
 */
export function formToCreate(form: AgentFormState, name: string): AgentCreate {
  return {
    name,
    description: form.description.trim() || null,
    instructions: form.instructions,
    model_profile_id: form.model_profile_id === NONE ? '' : form.model_profile_id,
    persona_id: form.persona_id === NONE ? '' : form.persona_id,
    policy_ids: form.policy_ids,
    allow_general_subagents: form.allow_general_subagents,
    memory_mode: form.memory_mode,
    model_tier: form.model_tier === NONE ? null : form.model_tier,
    skill_version_ids: form.skill_version_ids,
    tool_ids: form.tool_ids,
    // A duplicate keeps the grants, same reasoning as `toUpdate` above.
    tool_options: toolOptionsFromForm(form),
    knowledge_base_ids: form.knowledge_base_ids,
    builtin_tools: builtinEntries(
      form.builtin_tools,
      form.builtin_allow_autonomous,
      form.code_run_approval,
    ),
  };
}

/**
 * Restore — a historical version's `_VERSION_FIELDS` as an
 * `AgentUpdate`, same wire conventions `toUpdate` uses (`''` detaches a
 * profile/persona id, `null` turns model-tier routing off). Deliberately
 * omits `name`/`description`: those are not version-bearing, so
 * restoring an old version must not touch the agent's current identity.
 *
 * `tool_options` is built from **this version's own** `tools` summaries, not
 * the form's current `tool_allow_autonomous` — omitting it here would fall
 * into the server's "omitted = copy forward from the active version" branch,
 * which would silently keep the *active* version's flags instead of restoring
 * the ones this version actually had.
 */
export function versionToUpdate(version: AgentVersionDetail): AgentUpdate {
  return {
    instructions: version.instructions,
    model_profile_id: version.model_profile_id ?? '',
    persona_id: version.persona_id ?? '',
    policy_ids: version.policy_ids,
    allow_general_subagents: version.allow_general_subagents,
    memory_mode: version.memory_mode,
    model_tier: version.model_tier,
    skill_version_ids: version.skill_version_ids,
    tool_ids: version.tool_ids,
    tool_options: toolOptionsFromTools(version.tools),
    knowledge_base_ids: version.knowledge_base_ids,
    // This version's own built-ins: omitting them would copy the active ones.
    builtin_tools: version.builtin_tools ?? [],
  };
}

/** `tool_options` off a set of resolved tool summaries directly (rather than
 *  form state) — every tool id gets an explicit entry, matching `tool_ids`
 *  one-for-one, so the PATCH is a full, unambiguous replace. */
function toolOptionsFromTools(
  tools: { id: string; allow_autonomous: boolean }[],
): Record<string, ToolAttachOption> {
  return Object.fromEntries(tools.map((t) => [t.id, { allow_autonomous: t.allow_autonomous }]));
}

/** Flip one id in one of the list fields (the picker toggle). Detaching a
 *  tool also drops its `tool_allow_autonomous` entry: a detached tool must
 *  not carry a stale grant back if it is re-attached later, and a stale key
 *  would also make `isAgentFormDirty` lie about a form that otherwise
 *  matches the loaded agent. */
export function toggleFormId(
  form: AgentFormState,
  key: AgentFormListKey,
  value: string,
): AgentFormState {
  const current = form[key];
  const removing = current.includes(value);
  const next: AgentFormState = {
    ...form,
    [key]: removing ? current.filter((v) => v !== value) : [...current, value],
  };
  if (key === 'tool_ids' && removing && value in form.tool_allow_autonomous) {
    next.tool_allow_autonomous = Object.fromEntries(
      Object.entries(form.tool_allow_autonomous).filter(([id]) => id !== value),
    );
  }
  if (key === 'builtin_tools' && removing && value in form.builtin_allow_autonomous) {
    next.builtin_allow_autonomous = Object.fromEntries(
      Object.entries(form.builtin_allow_autonomous).filter(([id]) => id !== value),
    );
  }
  return next;
}

/** The sorted list of keys `map` holds `true` for — what `isAgentFormDirty`
 *  compares `tool_allow_autonomous` by, since the map itself is a fresh
 *  object on every `toForm` call and would otherwise always read "changed". */
function trueKeys(map: Record<string, boolean>): string[] {
  return Object.keys(map)
    .filter((id) => map[id])
    .sort();
}

/**
 * Does the form differ from the agent it was loaded from? Drives the drawer's
 * unsaved-changes guard, so it compares id lists **as sets**: an attachment
 * toggled off and back on is not a change, and re-ordering (which the server
 * does not preserve meaningfully) must not raise a false "unsaved" prompt.
 */
export function isAgentFormDirty(form: AgentFormState, agent: Agent): boolean {
  const baseline = toForm(agent);
  const keys = Object.keys(baseline) as (keyof AgentFormState)[];
  return keys.some((key) => {
    if (key === 'tool_allow_autonomous' || key === 'builtin_allow_autonomous') {
      return trueKeys(form[key]).join(' ') !== trueKeys(baseline[key]).join(' ');
    }
    const a = form[key];
    const b = baseline[key];
    if (Array.isArray(a) && Array.isArray(b)) {
      return a.length !== b.length || [...a].sort().join(' ') !== [...b].sort().join(' ');
    }
    return a !== b;
  });
}

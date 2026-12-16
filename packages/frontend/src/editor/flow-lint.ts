/**
 * flow-lint — the editor's mirror of the server crew rules
 * (`graph.py._check_crew`). Same rules, same copy, so the canvas can chip a
 * problem before the 422 comes back. The messages live in one table
 * (`CREW_LINT_COPY`) to keep the two implementations from drifting; parity with
 * the pytest matrix is asserted in `flow-lint.test.ts`.
 *
 * Pure and UI-free: topology in, `{nodeId, message}[]` out.
 */

import {
  memberAgentId,
  memberPersonaId,
  memberPolicyIds,
  memberSkillIds,
  memberToolIds,
} from './members/member-capabilities';
import { memberNodeId, type MemberRecord } from './members/members-projection';
import { inputArgs } from './steppanel/code-input-rows';
import type { FlowDefinition, NodeManifest, VariableSpec } from './types';
import { isValidTimeZone } from '../lib/ui/format';

export interface FlowLintIssue {
  /** The node the issue anchors to, or null for a flow-level issue. */
  nodeId: string | null;
  message: string;
  /**
   * Absent means `'error'` — every crew topology rule is one, and leaving the
   * field off keeps those issues (and their tests) exactly as they were.
   * `'warning'` marks an issue the author should see but that must NOT block
   * Publish: a deleted tool cannot be allowed to brick an existing draft
   * (the repair-path principle).
   */
  severity?: 'error' | 'warning';
}

/** Issues that block Publish — everything except explicit warnings. */
export function blockingLint(issues: readonly FlowLintIssue[]): FlowLintIssue[] {
  return issues.filter((issue) => issue.severity !== 'warning');
}

/** Plain-language copy, byte-for-byte the strings in `graph.py`. */
export const CREW_LINT_COPY = {
  noLead: 'add an Agent to this crew — a crew runs its lead agent',
  secondLead: 'a crew has one lead — remove or merge this second Agent',
  trigger: 'crews start from conversations (chat, API), not triggers — remove this step',
  deadStep: 'this step will never run — a crew runs its lead agent, not steps',
} as const;

/** The two flags that decide whether a tool needs the approval gate. */
export interface ToolApprovalFlags {
  side_effecting: boolean;
  allow_autonomous: boolean;
}

/** Plain-language copy for the pipeline-side rules. */
export const PIPELINE_LINT_COPY = {
  leadInPipeline: 'a crew lead Agent only runs inside a crew — use Agent step or Crew step here',
  agentUnpublished: 'this step points at an agent that is no longer published',
  agentSideEffectingTools:
    "this agent has tools that need approval — those tools won't run in a pipeline" +
    ' step; switch on "Runs without asking" for them on the agent, or use a Crew',
  crewUnset: 'pick a crew for this step — it has nothing to run without one',
  crewMissing: 'this step points at a crew that no longer exists',
  crewUnpublished: 'publish this crew before running — the step runs the published version',
  subflowMissing: 'this step points at a flow that no longer exists',
  subflowUnpublished:
    'publish this flow before running — the step runs the published version',
  loopBodyMissing: 'this loop points at a flow that no longer exists',
  loopBodyUnpublished:
    'publish this flow before running — the loop runs the published version',
} as const;

/** The node types that count as a crew lead. The editor only ever handles the
 *  real registry, so this is `tamtree.agent` — identical to graph.py's
 *  `crew_lead_types` default (the server injects the same). */
export const CREW_LEAD_TYPES: ReadonlySet<string> = new Set(['tamtree.agent']);

/** One manifest param the required-param lint should check, already narrowed
 *  to the fields that are both `required` and *visible* under the node's
 *  current `display_options.show` state. The filtering happens at the caller,
 *  where `isFieldVisible` and the manifest are both at hand — the same split
 *  `param-groups.ts` uses, and what keeps this module free of a second copy of
 *  the visibility rule to drift against. */
export interface RequiredParam {
  name: string;
  label: string;
}

export interface LintNode {
  id: string;
  type: string;
  kind: NodeManifest['kind'] | undefined;
  /** The node's params, for the rules that read one (`agentReferenceLint`).
   *  Optional: the topology rules only look at type and kind. */
  params?: Record<string, unknown>;
  /** Required + currently-visible manifest params (`requiredParamLint`).
   *  Absent means "nothing to check" — every existing caller and fixture keeps
   *  its behaviour without naming the field. */
  requiredParams?: readonly RequiredParam[];
  /** The names of the outputs this node's manifest declares — `['main']` for
   *  an ordinary step, `['true','false']` for an If, `"0".."N"` for a Switch.
   *  Absent means the manifest is not in hand, and `portReferenceLint` says
   *  nothing at all rather than guessing: "we don't know this step's ports" and
   *  "this step has no such port" must not produce the same chip. */
  outputs?: readonly string[];
}

/**
 * Crew topology lint: exactly one lead Agent, no triggers, no
 * dead steps; `ai_sub` cluster attachments stay legal. A pipeline has no crew
 * rules, so a non-crew flow returns []. A node with an unknown manifest (kind
 * undefined) is left to the server's unknown-type issue, not double-reported.
 */
export function crewLint(
  flowType: FlowDefinition['flow_type'],
  nodes: LintNode[],
  leadTypes: ReadonlySet<string> = CREW_LEAD_TYPES,
): FlowLintIssue[] {
  if (flowType !== 'crew') return [];
  const issues: FlowLintIssue[] = [];
  const leads: string[] = [];
  for (const node of nodes) {
    if (node.kind === undefined) continue;
    if (node.kind === 'ai_root' && leadTypes.has(node.type)) {
      leads.push(node.id);
    } else if (node.kind === 'trigger') {
      issues.push({ nodeId: node.id, message: CREW_LINT_COPY.trigger });
    } else if (node.kind === 'ai_sub') {
      continue; // a cluster attachment on the lead — legal
    } else {
      issues.push({ nodeId: node.id, message: CREW_LINT_COPY.deadStep });
    }
  }
  if (leads.length === 0) {
    issues.push({ nodeId: null, message: CREW_LINT_COPY.noLead });
  } else {
    for (const extra of leads.slice(1)) {
      issues.push({ nodeId: extra, message: CREW_LINT_COPY.secondLead });
    }
  }
  return issues;
}

/**
 * Pipeline topology lint: the mirror image of `crewLint`'s lead rules. A crew
 * lead Agent placed in a pipeline can never run — the workflow refuses it at
 * plan time (`_plan_node`) — so a draft that still holds one (placed before the
 * palette stopped offering it, or arrived by import) shows the problem on the
 * canvas rather than at run time. Error severity, not warning: this is a
 * structural impossibility like the crew rules, not a dangling reference the
 * run can skip. A crew flow returns [] — `crewLint` owns those.
 */
export function pipelineLint(
  flowType: FlowDefinition['flow_type'],
  nodes: LintNode[],
  leadTypes: ReadonlySet<string> = CREW_LEAD_TYPES,
): FlowLintIssue[] {
  if (flowType !== 'pipeline') return [];
  return nodes
    .filter((node) => node.kind === 'ai_root' && leadTypes.has(node.type))
    .map((node) => ({ nodeId: node.id, message: PIPELINE_LINT_COPY.leadInPipeline }));
}

/**
 * A pipeline step whose `agent_id` names an agent the workspace no longer
 * publishes (deleted, or its published version withdrawn). The Agent step
 * resolves that id at run time and refuses to run without it, so the author
 * should see it on the canvas rather than in a failed run.
 *
 * **Warning severity**, unlike the member rule above, which is the same
 * reference in a crew and an error. The difference is what a block would cost:
 * a crew *is* its agents — one dangling member and the crew has no coherent
 * thing to run — whereas a pipeline is many steps that happen to include this
 * one, and blocking Publish would strand every unrelated fix in the draft
 * behind an agent the author may not own (the repair path). The run still
 * fails loudly; this is the early warning, not the gate.
 *
 * Node-type agnostic within a pipeline — it keys on the `agent_id` param, the
 * same way the server's `_AGENT_ID_REFS` reference count does, so a future
 * agent-carrying step is covered without a type list to keep in sync. A crew
 * returns [] (the lead's own `agent_id` is out of scope here — `AgentReference
 * Control` shows the picker's own empty state, and members are covered above).
 * `agentIds === null` means "catalog not loaded" and lints nothing.
 */
export function agentReferenceLint(
  flowType: FlowDefinition['flow_type'],
  nodes: LintNode[],
  agentIds: readonly string[] | null | undefined,
): FlowLintIssue[] {
  if (flowType !== 'pipeline' || agentIds === null || agentIds === undefined) return [];
  const published = lowered(agentIds);
  const issues: FlowLintIssue[] = [];
  for (const node of nodes) {
    if (node.kind === undefined) continue; // unknown manifest — server's issue
    const agentId = node.params?.agent_id;
    if (typeof agentId !== 'string' || !agentId.trim()) continue; // unset — required-param lint owns it
    if (!published.has(agentId.toLowerCase())) {
      issues.push({
        nodeId: node.id,
        message: PIPELINE_LINT_COPY.agentUnpublished,
        severity: 'warning',
      });
    }
  }
  return issues;
}

/**
 * A pipeline step pointing at an agent that carries a side-effecting tool
 * *without* `allow_autonomous`. Such a tool would have to
 * reach the approval gate, and a pipeline step has no seam to park on, so
 * the node refuses the whole step at run time rather than running the agent
 * with a capability quietly missing. Better to say so on the canvas. A tool
 * carrying the opt-out runs, so it is not flagged — the caller filters on both
 * flags, matching `_step_tools` on the node side.
 *
 * **Warning severity, deliberately** — even though the run is fatal, which is
 * the opposite of how `memberCapabilityLint` weighs its own fatal reference.
 * The reason is drift: `side_effecting` lives on the tool catalog, not on the
 * flow, so a tool that starts needing approval tomorrow would retroactively
 * block Publish on a draft that was legal when it was written. The runtime
 * refusal is authoritative and unavoidable; this is the early warning.
 *
 * Keyed on the `agent_id` param rather than the node type, like
 * `agentReferenceLint` and the server's `_AGENT_ID_REFS` — a future
 * agent-carrying step is covered with no list to maintain. `agentIds === null`
 * (catalog not loaded) lints nothing, so a first render never false-flags.
 */
/**
 * The other half of `agentToolLint`: which agents actually carry a tool a
 * pipeline step will refuse. Exported so the rule lives in one file rather than
 * half here and half in a `useMemo` on the canvas.
 *
 * `allow_autonomous` is the per-tool, audit-logged opt-out from the
 * approval gate. The node's `_step_tools` and the engine's
 * `ctx.run_tool` both honor it, so an agent whose side-effecting tools all
 * carry it runs fine in a step and must not be warned about.
 */
export function agentsNeedingApproval(
  agents: readonly { id: string; tools: readonly ToolApprovalFlags[] }[] | null | undefined,
): string[] | null {
  if (agents === null || agents === undefined) return null;
  return agents
    .filter((agent) => agent.tools.some((tool) => tool.side_effecting && !tool.allow_autonomous))
    .map((agent) => agent.id);
}

export function agentToolLint(
  flowType: FlowDefinition['flow_type'],
  nodes: LintNode[],
  agentsWithSideEffectingTools: readonly string[] | null | undefined,
): FlowLintIssue[] {
  if (
    flowType !== 'pipeline' ||
    agentsWithSideEffectingTools === null ||
    agentsWithSideEffectingTools === undefined
  ) {
    return [];
  }
  const flagged = lowered(agentsWithSideEffectingTools);
  const issues: FlowLintIssue[] = [];
  for (const node of nodes) {
    if (node.kind === undefined) continue; // unknown manifest — server's issue
    const agentId = node.params?.agent_id;
    if (typeof agentId !== 'string' || !agentId.trim()) continue;
    if (flagged.has(agentId.toLowerCase())) {
      issues.push({
        nodeId: node.id,
        message: PIPELINE_LINT_COPY.agentSideEffectingTools,
        severity: 'warning',
      });
    }
  }
  return issues;
}

/** Plain-language copy for the blank-required-param warning. */
export const REQUIRED_PARAM_LINT_COPY = {
  empty: (label: string) => `${label} is empty — this step needs it`,
} as const;

/**
 * A manifest param declared `required` that the node has left blank.
 *
 * **Warning severity, and deliberately not an error.** A half-built step is a
 * normal thing to have in a draft: you drop a Code step, wire it up, run the
 * flow to see the shape of what reaches it, and *then* write the code. Blocking
 * save on that would make the editor unusable, and blocking Publish is a
 * separate call the server has to make anyway — the browser is not a gate
 * (`validate_flow` owns the unambiguous defects).
 *
 * This exists because a blank required box used to have no early surface at
 * all. The Code node in particular now passes its items straight through when
 * the box is empty rather than failing the run, which is the friendlier
 * behaviour but also a silent one — so the chip on the canvas *is* the signal.
 *
 * Blank means unset, an empty or whitespace-only string, or an empty list. `0`
 * and `false` are values, not blanks. A node with no `requiredParams` is
 * skipped, as is one whose manifest never loaded (`kind === undefined`) — the
 * server reports the unknown type and two chips for one mistake help nobody.
 */
export function requiredParamLint(nodes: LintNode[]): FlowLintIssue[] {
  const issues: FlowLintIssue[] = [];
  for (const node of nodes) {
    if (node.kind === undefined) continue; // unknown manifest — server's issue
    for (const field of node.requiredParams ?? []) {
      const value = node.params?.[field.name];
      const blank =
        value === undefined ||
        value === null ||
        (typeof value === 'string' && value.trim() === '') ||
        (Array.isArray(value) && value.length === 0);
      if (blank) {
        issues.push({
          nodeId: node.id,
          message: REQUIRED_PARAM_LINT_COPY.empty(field.label),
          severity: 'warning',
        });
      }
    }
  }
  return issues;
}

/** What the reference lints need to know about one of the workspace's flows.
 *  The crew lint filters the catalog to crews before passing it; the
 *  sub-workflow lint does not, because a Sub-workflow step or a Loop body may
 *  legitimately point at any pipeline. */
export interface FlowCatalogEntry {
  id: string;
  /** `published_version > 0` — what `resolve_published` will find at run time. */
  published: boolean;
}

/** The crew lint's name for {@link FlowCatalogEntry}, kept for its callers. */
export type CrewCatalogEntry = FlowCatalogEntry;

/**
 * A pipeline's Crew step and its `crew_flow_id`. `_plan_node`
 * refuses all three of these at run time with good copy — unset, unknown, and
 * known-but-unpublished are separate non-retryable errors there — so this is the
 * same three answers moved to where the author can act on them.
 *
 * All three are **warnings**. The run-time refusal is the authoritative gate,
 * and blocking Publish would strand every unrelated fix in a draft behind a crew
 * the author may still be writing (the repair path) — publishing the
 * pipeline first and the crew second is a perfectly reasonable order to work in.
 *
 * Keyed on the `crew_flow_id` param rather than the node type, like the agent
 * rules above. A crew flow gets [] — a Crew step inside a crew is already a dead
 * step, which `crewLint` reports, and two chips for one mistake help nobody.
 * `crews === null` (catalog not loaded) lints nothing.
 */
export function crewReferenceLint(
  flowType: FlowDefinition['flow_type'],
  nodes: LintNode[],
  crews: readonly CrewCatalogEntry[] | null | undefined,
): FlowLintIssue[] {
  if (flowType !== 'pipeline' || crews === null || crews === undefined) return [];
  const byId = new Map(crews.map((crew) => [crew.id.toLowerCase(), crew]));
  const issues: FlowLintIssue[] = [];
  for (const node of nodes) {
    if (node.kind === undefined) continue; // unknown manifest — server's issue
    if (!('crew_flow_id' in (node.params ?? {}))) continue;
    const warn = (message: string) =>
      issues.push({ nodeId: node.id, message, severity: 'warning' });
    const ref = node.params?.crew_flow_id;
    if (typeof ref !== 'string' || !ref.trim()) {
      warn(PIPELINE_LINT_COPY.crewUnset);
      continue;
    }
    const crew = byId.get(ref.toLowerCase());
    if (crew === undefined) warn(PIPELINE_LINT_COPY.crewMissing);
    else if (!crew.published) warn(PIPELINE_LINT_COPY.crewUnpublished);
  }
  return issues;
}

/** The node types that run another flow by `flow_id` — `tamtree.subworkflow`
 *  and `tamtree.loop`, matching `pipeline.py`'s `SUBFLOW_NODE_TYPES` and
 *  `LOOP_NODE_TYPES`. Both resolve the child the same way, so both get the
 *  same warning. */
export const FLOW_REFERENCE_TYPES: ReadonlySet<string> = new Set([
  'tamtree.subworkflow',
  'tamtree.loop',
]);

/**
 * A Sub-workflow step or a Loop body pointing at a flow that no longer exists,
 * or at one with no published version.
 *
 * `_plan_node` refuses a crew, a sub-workflow *and* a loop body with no
 * published version, in three near-identical non-retryable errors — but only
 * the crew case had a lint, so the other two reached the author as a run that
 * died naming a bare UUID. That is what installing a template looked like: the
 * package's sub-flows install as drafts (resources install as drafts
 * only), the main flow runs, and the first thing the author learns is an id
 * they have never seen. This is the same answer moved to where they can act on
 * it, exactly as `crewReferenceLint` above does for crews.
 *
 * Warnings, for `crewReferenceLint`'s reasons: the run-time refusal is the
 * authoritative gate, and publishing the parent before the child is a
 * reasonable order to work in.
 *
 * Unset `flow_id` is deliberately **not** warned here. `requiredParamLint`
 * already chips an empty required param and `loopLint` already owns the Loop's
 * own rules — two chips for one mistake help nobody. `flows === null` (catalog
 * not loaded) lints nothing.
 */
export function subflowReferenceLint(
  nodes: LintNode[],
  flows: readonly FlowCatalogEntry[] | null | undefined,
  types: ReadonlySet<string> = FLOW_REFERENCE_TYPES,
): FlowLintIssue[] {
  if (flows === null || flows === undefined) return [];
  const byId = new Map(flows.map((flow) => [flow.id.toLowerCase(), flow]));
  const issues: FlowLintIssue[] = [];
  for (const node of nodes) {
    if (node.kind === undefined) continue; // unknown manifest — server's issue
    if (!types.has(node.type)) continue;
    const ref = node.params?.flow_id;
    if (typeof ref !== 'string' || !ref.trim()) continue; // requiredParamLint's
    const isLoop = node.type === 'tamtree.loop';
    const warn = (message: string) =>
      issues.push({ nodeId: node.id, message, severity: 'warning' });
    const target = byId.get(ref.toLowerCase());
    if (target === undefined) {
      warn(isLoop ? PIPELINE_LINT_COPY.loopBodyMissing : PIPELINE_LINT_COPY.subflowMissing);
    } else if (!target.published) {
      warn(
        isLoop ? PIPELINE_LINT_COPY.loopBodyUnpublished : PIPELINE_LINT_COPY.subflowUnpublished,
      );
    }
  }
  return issues;
}

/** Plain-language copy for the dangling-reference warnings. */
export const MEMBER_LINT_COPY = {
  tool: (member: string) => `${member} points at a tool that no longer exists`,
  skill: (member: string) => `${member} points at a skill that no longer exists`,
  persona: (member: string) => `${member} points at a persona that no longer exists`,
  policy: (member: string) => `${member} points at a policy that no longer exists`,
  /* Not a warning like its siblings — see `memberCapabilityLint`. */
  agent: (member: string) => `${member} is based on an agent that is no longer published`,
  /* The lead's own version of the rule above — see `crewLeadAgentLint`. */
  lead: 'this crew is led by an agent that is no longer published',
} as const;

/** Copy, held byte-for-byte to `graph.py`'s `check_crew_agents`, which
 *  says the same thing when Publish refuses the crew. */
export const CREW_AGENT_LINT_COPY = {
  lead: 'pick the agent that leads this crew — or create one with ＋ New agent',
  member: (member: string) => `${member} needs an agent — pick one or create one`,
} as const;

/**
 * Every agent in a crew is a workspace agent, so a lead with no
 * `agent_id` and a member with no `agent_id` are both errors — Publish refuses
 * them (`check_crew_agents`). Save and test-run do not, which is why this is a
 * rule of its own and not part of `crewLint`: that one mirrors `_check_crew`,
 * which gates every save.
 *
 * A member's issue anchors to its own tile (`memberNodeId`), not to the lead
 * the way `memberCapabilityLint`'s do: the fix is on that member, and the
 * canvas passes the message to the member tile itself.
 */
export function crewAgentLint(
  flowType: FlowDefinition['flow_type'],
  nodes: LintNode[],
  leadTypes: ReadonlySet<string> = CREW_LEAD_TYPES,
): FlowLintIssue[] {
  if (flowType !== 'crew') return [];
  const blank = (value: unknown) => typeof value !== 'string' || value.trim() === '';
  const issues: FlowLintIssue[] = [];
  for (const node of nodes) {
    if (!leadTypes.has(node.type)) continue;
    if (blank(node.params?.agent_id)) {
      issues.push({ nodeId: node.id, message: CREW_AGENT_LINT_COPY.lead });
    }
    const members = node.params?.members;
    if (!Array.isArray(members)) continue;
    members.forEach((member: unknown, index) => {
      if (member === null || typeof member !== 'object') return;
      const record = member as MemberRecord;
      if (!blank(record.agent_id)) return;
      const label =
        typeof record.name === 'string' && record.name.trim()
          ? record.name.trim()
          : `Member ${index + 1}`;
      issues.push({
        nodeId: memberNodeId(node.id, index),
        message: CREW_AGENT_LINT_COPY.member(label),
      });
    });
  }
  return issues;
}

/** The workspace catalogs the member lint checks against. `null` means "not
 *  loaded yet" — and that distinction is the whole point: an empty catalog and
 *  an unfetched one look identical from an id list, so linting during the first
 *  render would flag every member on every page load. */
export interface MemberLintCatalogs {
  toolIds: readonly string[] | null;
  skillIds: readonly string[] | null;
  personaIds?: readonly string[] | null;
  policyIds?: readonly string[] | null;
  /** Ids of the workspace's PUBLISHED agents — a member may only be based on
   *  one, and `resolve_agent` returns nothing for an agent with no active
   *  version, which is a hard error at build. */
  agentIds?: readonly string[] | null;
}

function lowered(ids: readonly string[]): Set<string> {
  return new Set(ids.map((id) => id.toLowerCase()));
}

/**
 * CW-MC 1.4 — warn when a member's `tool_ids` / `skills` name something the
 * workspace catalog no longer has. **Warning severity, never fatal**: the run
 * skips an unknown id rather than crashing (`harness.py::_resolve_member_tool_ids`),
 * so this is an authoring-time heads-up, not a gate.
 *
 * ⛔ A dangling member `agent_id` is the ONE exception, and it is an **error**
 * that blocks Publish (CW-MC 3.4 review). Every other dangling id degrades:
 * the resolver skips it and the run proceeds with less. `_resolve_member_agents`
 * instead RAISES — "there is no partial behavior to fall back to" — so the flow
 * cannot run at all. The lint's severity mirrors the runtime's: a reference the
 * engine treats as fatal must not be a heads-up here. Without this rule the
 * author's first sign of trouble was a failed run.
 *
 * Anchored to the lead Agent node — members are an editor-side projection of the
 * lead's `params.members`, so the lead is the only real node to chip.
 * One issue per member per facet, not per id: the fix is the same either way and
 * a member with six dead ids should not paper over the canvas.
 *
 * Ids are compared case-insensitively, matching the resolver, so an upper-cased
 * uuid in hand-edited JSON is not falsely reported (the bug found at the
 * seam — the same trap, one layer up).
 *
 * This rule has **no `graph.py` counterpart**, unlike every other rule in this
 * module: it is catalog-dependent, and the kernel neither reaches the workspace
 * catalogs nor has a non-fatal severity (`validate_flow` raises on any issue).
 */
export function memberCapabilityLint(
  leadNodeId: string | null,
  members: readonly MemberRecord[],
  catalogs: MemberLintCatalogs,
): FlowLintIssue[] {
  if (leadNodeId === null) return [];
  const issues: FlowLintIssue[] = [];
  const known = (ids: readonly string[] | null | undefined) =>
    ids === null || ids === undefined ? null : lowered(ids);
  const tools = known(catalogs.toolIds);
  const skills = known(catalogs.skillIds);
  const personas = known(catalogs.personaIds);
  const policies = known(catalogs.policyIds);
  const agents = known(catalogs.agentIds);

  members.forEach((member, index) => {
    if (member === null || typeof member !== 'object') return;
    const label =
      typeof member.name === 'string' && member.name.trim() ? member.name : `Member ${index + 1}`;
    const warn = (message: string) =>
      issues.push({ nodeId: leadNodeId, message, severity: 'warning' });
    const dangling = (catalog: Set<string> | null, ids: string[]) =>
      catalog !== null && ids.some((id) => !catalog.has(id.toLowerCase()));

    const basedOn = memberAgentId(member);
    if (basedOn && dangling(agents, [basedOn])) {
      // Error severity, no `severity` key — absent means error (CW-MC 1.4).
      issues.push({ nodeId: leadNodeId, message: MEMBER_LINT_COPY.agent(label) });
    }
    if (dangling(tools, memberToolIds(member))) warn(MEMBER_LINT_COPY.tool(label));
    if (dangling(skills, memberSkillIds(member))) warn(MEMBER_LINT_COPY.skill(label));
    const persona = memberPersonaId(member);
    if (persona && dangling(personas, [persona])) warn(MEMBER_LINT_COPY.persona(label));
    if (dangling(policies, memberPolicyIds(member))) warn(MEMBER_LINT_COPY.policy(label));
  });
  return issues;
}

/**
 * A crew **lead** whose `agent_id` names an agent the workspace no longer
 * publishes. Closes the gap `memberCapabilityLint` left: members were covered
 * from CW-MC 1.4, the lead never was, so the most central reference in the whole
 * flow was the one nobody checked.
 *
 * **Error severity, matching the member rule**, because the runtime makes no
 * distinction: `build_crew_config` resolves the lead's agent with the same
 * `resolve_agent` call and raises the same "not found (or has no published
 * version)" as `_resolve_member_agents` does for a member. The member rule's own
 * justification — "the lint's severity mirrors the runtime's; a reference the
 * engine treats as fatal must not be a heads-up here" — applies unchanged, and
 * a crew whose lead cannot resolve has nothing at all to run.
 *
 * Scoped to crews and to lead node types; a pipeline's `agent_id` references are
 * `agentReferenceLint`'s (and warn, because a pipeline is many steps that merely
 * include this one). `agentIds === null` lints nothing.
 */
export function crewLeadAgentLint(
  flowType: FlowDefinition['flow_type'],
  nodes: LintNode[],
  agentIds: readonly string[] | null | undefined,
  leadTypes: ReadonlySet<string> = CREW_LEAD_TYPES,
): FlowLintIssue[] {
  if (flowType !== 'crew' || agentIds === null || agentIds === undefined) return [];
  const published = lowered(agentIds);
  const issues: FlowLintIssue[] = [];
  for (const node of nodes) {
    if (node.kind !== 'ai_root' || !leadTypes.has(node.type)) continue;
    const agentId = node.params?.agent_id;
    // Unset is `crewAgentLint`'s; this rule is about a dangling one.
    if (typeof agentId !== 'string' || !agentId.trim()) continue;
    if (!published.has(agentId.toLowerCase())) {
      issues.push({ nodeId: node.id, message: MEMBER_LINT_COPY.lead });
    }
  }
  return issues;
}

/** What a crew lead's limits must hold — the same bounds `CrewSpec` refuses
 *  at load (`ge=1` turns, `gt=0` wait, a positive cost cap), said here so the
 *  author sees them at the field instead of in a failed run. */
export const CREW_LEAD_LIMIT_COPY = {
  max_iterations: "Use a whole number of turns, at least 1 — with fewer the crew can't answer.",
  max_cost_usd: 'Enter an amount above $0, or clear it for no limit.',
  human_input_timeout_s: 'Wait longer than 0, or the crew gives up the moment it asks.',
} as const;

export type CrewLeadLimitField = keyof typeof CREW_LEAD_LIMIT_COPY;

/** The lead's limits that cannot work, by param. Empty is the usual answer;
 *  an empty box is never a problem (each falls back to its default, or — for
 *  the cost cap — to no limit). */
export function crewLeadLimitProblems(
  params: Record<string, unknown> | undefined,
): Partial<Record<CrewLeadLimitField, string>> {
  const problems: Partial<Record<CrewLeadLimitField, string>> = {};
  const read = (name: CrewLeadLimitField): number | null => {
    const raw = params?.[name];
    if (raw === null || raw === undefined || raw === '') return null;
    return typeof raw === 'number' ? raw : Number(raw);
  };
  const turns = read('max_iterations');
  if (turns !== null && !(Number.isInteger(turns) && turns >= 1)) {
    problems.max_iterations = CREW_LEAD_LIMIT_COPY.max_iterations;
  }
  const cost = read('max_cost_usd');
  if (cost !== null && !(cost > 0)) problems.max_cost_usd = CREW_LEAD_LIMIT_COPY.max_cost_usd;
  const wait = read('human_input_timeout_s');
  if (wait !== null && !(wait > 0)) {
    problems.human_input_timeout_s = CREW_LEAD_LIMIT_COPY.human_input_timeout_s;
  }
  return problems;
}

/** One blocking issue per bad limit on a crew lead, for the tile chip and
 *  Publish — the engine would refuse the run anyway. */
export function crewLeadLimitLint(
  nodes: LintNode[],
  leadTypes: ReadonlySet<string> = CREW_LEAD_TYPES,
): FlowLintIssue[] {
  const issues: FlowLintIssue[] = [];
  for (const node of nodes) {
    if (node.kind !== 'ai_root' || !leadTypes.has(node.type)) continue;
    for (const message of Object.values(crewLeadLimitProblems(node.params))) {
      issues.push({ nodeId: node.id, message });
    }
  }
  return issues;
}

export const SCHEDULE_TRIGGER_TYPE = 'tamtree.schedule_trigger';

/** What a schedule trigger's cron and time zone must hold — the shapes
 *  Temporal refuses at activation, said at the field instead of on Publish. */
export const SCHEDULE_TRIGGER_COPY = {
  cronFields: (count: number) =>
    `A cron has five fields — minute hour day-of-month month day-of-week — this one has ${count}. ` +
    'For example, 0 9 * * 1-5 is 9:00 on weekdays.',
  cronCharacters: (token: string) =>
    `“${token}” can’t go in a cron field — use numbers, * , - / or names like MON and JAN.`,
  cronRange: (label: string, token: string, min: number, max: number) =>
    `The ${label} field takes ${min}–${max}, so “${token}” never matches.`,
  timezone: (zone: string) => `“${zone}” isn’t a time zone — use an IANA name, e.g. Europe/Berlin.`,
} as const;

export type ScheduleTriggerField = 'cron' | 'timezone';

/** The five standard cron fields, in order, with their bounds. */
const CRON_FIELDS = [
  { label: 'minute', min: 0, max: 59 },
  { label: 'hour', min: 0, max: 23 },
  { label: 'day-of-month', min: 1, max: 31 },
  { label: 'month', min: 1, max: 12 },
  { label: 'day-of-week', min: 0, max: 7 },
] as const;

/** Deliberately conservative: a problem here blocks Publish, so it only names
 *  what Temporal is certain to refuse — the field count, characters no field
 *  can hold, and plain numbers outside a five-field cron's bounds. Anything
 *  subtler is Temporal's to judge, and Next runs shows its answer. */
function cronProblem(raw: string): string | null {
  // `CRON_TZ=Europe/Berlin 0 9 * * *` — the zone prefix is not a field.
  const tokens = raw.trim().split(/\s+/).filter((token) => !/^(CRON_)?TZ=/.test(token));
  // `@daily`, `@every 1h` — Temporal's macros; it validates them itself.
  if (tokens[0]?.startsWith('@')) return null;
  if (tokens.length < 5 || tokens.length > 7) {
    return SCHEDULE_TRIGGER_COPY.cronFields(tokens.length);
  }
  const bad = tokens.find((token) => !/^[0-9A-Za-z*?/,#-]+$/.test(token));
  if (bad) return SCHEDULE_TRIGGER_COPY.cronCharacters(bad);
  // A six- or seven-field cron shifts the columns; only bounds-check five.
  if (tokens.length !== 5) return null;
  for (const [index, token] of tokens.entries()) {
    const { label, min, max } = CRON_FIELDS[index];
    for (const part of token.split(',')) {
      for (const piece of part.split('/')[0].split('-')) {
        if (!/^\d+$/.test(piece)) continue;
        const n = Number(piece);
        if (n < min || n > max) return SCHEDULE_TRIGGER_COPY.cronRange(label, token, min, max);
      }
    }
  }
  return null;
}

/** A schedule trigger's cron and time zone that cannot work, by param. A blank
 *  cron is not one of them — `requiredParamLint` already warns about that, and
 *  a just-dropped trigger should not open in red. A blank zone means UTC. */
export function scheduleTriggerProblems(
  params: Record<string, unknown> | undefined,
): Partial<Record<ScheduleTriggerField, string>> {
  const problems: Partial<Record<ScheduleTriggerField, string>> = {};
  const cron = typeof params?.cron === 'string' ? params.cron : '';
  if (cron.trim()) {
    const problem = cronProblem(cron);
    if (problem) problems.cron = problem;
  }
  const zone = typeof params?.timezone === 'string' ? params.timezone.trim() : '';
  if (zone && !isValidTimeZone(zone)) problems.timezone = SCHEDULE_TRIGGER_COPY.timezone(zone);
  return problems;
}

/** One blocking issue per bad schedule param, for the tile chip and Publish —
 *  activation would refuse the schedule anyway. */
export function scheduleTriggerLint(nodes: LintNode[]): FlowLintIssue[] {
  const issues: FlowLintIssue[] = [];
  for (const node of nodes) {
    if (node.type !== SCHEDULE_TRIGGER_TYPE) continue;
    for (const message of Object.values(scheduleTriggerProblems(node.params))) {
      issues.push({ nodeId: node.id, message });
    }
  }
  return issues;
}

/** Convenience over a full definition + manifest map (parity tests, and any
 *  caller holding a FlowDefinition rather than live canvas nodes). */
export function crewLintDefinition(
  definition: FlowDefinition,
  manifests: Map<string, NodeManifest>,
  leadTypes: ReadonlySet<string> = CREW_LEAD_TYPES,
): FlowLintIssue[] {
  return crewLint(
    definition.flow_type,
    definition.nodes.map((node) => ({
      id: node.id,
      type: node.type,
      kind: manifests.get(node.type)?.kind,
    })),
    leadTypes,
  );
}

/** The node types that write variables — the editor's mirror of graph.py's
 *  `DEFAULT_VARIABLE_WRITER_TYPES`. */
export const VARIABLE_WRITER_TYPES: ReadonlySet<string> = new Set(['tamtree.set_variable']);

/** The param a writer stores its name→value map in — graph.py's
 *  `_VARIABLE_ASSIGNMENTS_PARAM`. */
export const VARIABLE_ASSIGNMENTS_PARAM = 'assignments';

/** A variable name is identifier-shaped, because the expression language
 *  addresses it by that name. `VariableSpec`'s own pattern, server-side; the
 *  settings dialog and the step panel's declare action both check it here so
 *  there is one copy of the rule in the editor rather than three. */
export const VARIABLE_NAME = /^[A-Za-z_][A-Za-z0-9_]*$/;

/** The four types a `VariableSpec` may declare, in the order they are offered.
 *  Here rather than in the settings dialog because the dialog is no longer the
 *  only surface that asks the question. */
export const VARIABLE_TYPES: readonly VariableSpec['type'][] = [
  'string',
  'number',
  'boolean',
  'json',
];

/** Plain-language copy for the workflow-variable rules. */
export const VARIABLE_LINT_COPY = {
  unknownRead: (name: string) =>
    `this reads $vars['${name}'], which this flow does not declare — it will be empty at run time`,
  neverWritten: (name: string) =>
    `nothing sets '${name}' and it has no starting value — it will be empty for the whole run`,
  /** The one entry in this table held byte-for-byte to `graph.py`, the way
   *  `CREW_LINT_COPY` is: unlike its two neighbours this rule *has* a server
   *  counterpart (`_check_variables`), and the author will meet the
   *  server's wording the moment they save anyway. `{name!r}` on the Python
   *  side is normally a parity hazard — a repr picks its own quotes and
   *  escapes — but it cannot diverge here: `VariableSpec` constrains a name to
   *  `^[A-Za-z_][A-Za-z0-9_]*$`, so the repr is only ever `'name'`. The sort
   *  and the `none yet` fallback are part of the sentence, not decoration. */
  undeclaredWrite: (name: string, declared: readonly string[]) =>
    `variable '${name}' is not declared on this flow ` +
    `(declared: ${[...declared].sort().join(', ') || 'none yet'}) ` +
    `— add it in the flow's variables`,
} as const;

/** Every `$vars['name']` / `$vars["name"]` a value mentions, at any depth.
 *  Deliberately a scan, not a parse: the editor is chipping a hint, and a
 *  regex that misses an exotic spelling under-warns rather than lying. */
export function variableReads(value: unknown): string[] {
  if (typeof value === 'string') {
    return [...value.matchAll(/\$vars\[\s*['"]([A-Za-z_][A-Za-z0-9_]*)['"]\s*\]/g)].map(
      (match) => match[1],
    );
  }
  if (Array.isArray(value)) return value.flatMap(variableReads);
  if (value && typeof value === 'object') return Object.values(value).flatMap(variableReads);
  return [];
}

/**
 * Variables — three rules, and the read/write asymmetry is the whole of
 * why two of them warn and one does not.
 *
 * A *read* has a defined runtime meaning (missing resolves to nothing)
 * and blocking on it would make a flow unsaveable mid-edit — halfway through
 * renaming a variable, every step that mentions it would be an error. So the
 * read side warns and the run still works, which is the repair-path
 * principle again; a declared variable nothing ever sets warns for the same
 * reason.
 *
 * An undeclared *write* is the case that does not bend: it has no runtime
 * meaning at all, and the engine already refuses the save over it. That
 * makes error severity cost the author nothing — the draft was being refused
 * either way — while moving the sentence off a save-time toast and onto the
 * node that owns it, before the 422. Which is this file's whole job.
 */
export function variableLint(
  declared: readonly VariableSpec[] | undefined,
  nodes: LintNode[],
  writerTypes: ReadonlySet<string> = VARIABLE_WRITER_TYPES,
): FlowLintIssue[] {
  const specs = declared ?? [];
  if (specs.length === 0 && nodes.every((node) => !writerTypes.has(node.type))) {
    return []; // a flow that never asked for variables hears nothing about them
  }
  const names = new Set(specs.map((spec) => spec.name));
  const declaredNames = [...names];
  const issues: FlowLintIssue[] = [];

  const written = new Set<string>();
  for (const node of nodes) {
    /* Writes before reads, and deliberately: `lintByNode` keeps the first
       issue per node, so a Set Variable step that both writes an undeclared
       name and reads one chips the error rather than the warning. */
    if (writerTypes.has(node.type)) {
      const assignments = node.params?.[VARIABLE_ASSIGNMENTS_PARAM];
      if (assignments && typeof assignments === 'object' && !Array.isArray(assignments)) {
        for (const name of Object.keys(assignments)) {
          written.add(name);
          if (!names.has(name)) {
            issues.push({
              nodeId: node.id,
              message: VARIABLE_LINT_COPY.undeclaredWrite(name, declaredNames),
            });
          }
        }
      }
    }
    for (const name of new Set(variableReads(node.params))) {
      if (!names.has(name)) {
        issues.push({
          nodeId: node.id,
          message: VARIABLE_LINT_COPY.unknownRead(name),
          severity: 'warning',
        });
      }
    }
  }

  for (const spec of specs) {
    if (!written.has(spec.name) && (spec.default === null || spec.default === undefined)) {
      issues.push({
        nodeId: null,
        message: VARIABLE_LINT_COPY.neverWritten(spec.name),
        severity: 'warning',
      });
    }
  }
  return issues;
}

/** One `$node(...)` a param mentions: which step, and which of its outputs.
 *  `port` absent is the bare `$node("id")` — the `main` read. */
export interface NodeRead {
  nodeId: string;
  port?: string;
}

/** `$node("id")` / `$node("id", "port")`, both quote styles, whitespace
 *  tolerant. Names cannot contain a quote — `nodeIdProblem` refuses one in a
 *  step name so the reference stays parseable — so `[^'"]*` is exact here
 *  rather than approximate. */
const NODE_READ_SCAN = /\$node\(\s*(['"])([^'"]*)\1\s*(?:,\s*(['"])([^'"]*)\3\s*)?\)/g;

/** Every `$node(...)` a value mentions, at any depth — `variableReads`'s
 *  sibling, and a scan rather than a parse for the same reason: the editor is
 *  chipping a hint, and a pattern that misses an exotic spelling under-warns
 *  instead of lying. */
export function nodeReads(value: unknown): NodeRead[] {
  if (typeof value === 'string') {
    if (!value.includes('$node(')) return [];
    return [...value.matchAll(NODE_READ_SCAN)].map((match) => ({
      nodeId: match[2],
      port: match[4],
    }));
  }
  if (Array.isArray(value)) return value.flatMap(nodeReads);
  if (value && typeof value === 'object') return Object.values(value).flatMap(nodeReads);
  return [];
}

/** Plain-language copy for the multi-output reference rules.
 *
 *  Editor-only, like `VARIABLE_LINT_COPY`'s two entries and unlike
 *  `CREW_LINT_COPY`: there is no server rule to hold these byte-for-byte
 *  against. The engine's own errors are raised by `NodeAccessor` at *run*
 *  time, in a sentence written for a log, and saying that sentence early is
 *  not the same job as saying it well in a chip. */
export const PORT_LINT_COPY = {
  unknownPort: (nodeId: string, port: string, declared: readonly string[]) =>
    `this reads $node('${nodeId}', '${port}'), and that step has no '${port}' output` +
    ` — it has ${[...declared].join(', ')}`,
  missingMain: (nodeId: string, declared: readonly string[]) =>
    `this reads $node('${nodeId}') without naming a branch, and that step has no 'main'` +
    ` output — name one: ${[...declared].map((name) => `$node('${nodeId}', '${name}')`).join(' or ')}`,
} as const;

/**
 * A reference to an output a step does not have — **warning**, not error.
 *
 * The read/write asymmetry sets is the governing rule: a *write* to a
 * variable that does not exist is refused at save because it can mean nothing,
 * while a *read* must stay saveable mid-edit. Rewiring a flow goes through
 * states where a reference points at a branch that has not been added back
 * yet, and an error would make the draft unsaveable in the middle of the edit
 * that fixes it.
 *
 * Silent about what it cannot know. A reference to a step that is not in this
 * flow is the server's unknown-node issue, not a second chip here; a step
 * whose manifest has not arrived has `outputs` absent and is skipped entirely,
 * because "we don't know" must not render as "it doesn't have one".
 */
export function portReferenceLint(nodes: LintNode[]): FlowLintIssue[] {
  const declaredBy = new Map<string, readonly string[]>();
  for (const node of nodes) {
    if (node.outputs) declaredBy.set(node.id, node.outputs);
  }
  const issues: FlowLintIssue[] = [];
  for (const node of nodes) {
    const seen = new Set<string>();
    for (const read of nodeReads(node.params)) {
      const declared = declaredBy.get(read.nodeId);
      if (!declared || declared.length === 0) continue;
      // Same separator `pill-types.ts`'s `refKey` uses, for the same reason:
      // neither a step name nor a port name can contain a quote.
      const key = `${read.nodeId}"${read.port ?? ''}`;
      if (seen.has(key)) continue; // one chip per distinct reference, not per mention
      seen.add(key);
      if (read.port === undefined) {
        // The reported failure, chipped rather than discovered at 3am:
        // `$node("if_1")` used to resolve to nothing in silence, and now the
        // engine raises on it. Either way the author should see it here first.
        if (!declared.includes('main')) {
          issues.push({
            nodeId: node.id,
            message: PORT_LINT_COPY.missingMain(read.nodeId, declared),
            severity: 'warning',
          });
        }
      } else if (!declared.includes(read.port)) {
        issues.push({
          nodeId: node.id,
          message: PORT_LINT_COPY.unknownPort(read.nodeId, read.port, declared),
          severity: 'warning',
        });
      }
    }
  }
  return issues;
}

/** The node types that carry Input Data rows — the Code node, and whatever
 *  else adopts the `input_data` collection later. */
export const CODE_INPUT_TYPES: ReadonlySet<string> = new Set(['tamtree.code']);

/** The collection param, named once (`key-value-params.ts` keys its row copy
 *  off the same `tamtree.code:input_data`). */
export const CODE_INPUT_PARAM = 'input_data';

/** Plain-language copy for the duplicate Input Data name lint. */
export const CODE_INPUT_LINT_COPY = {
  duplicateName: (name: string) =>
    `two Input Data rows are both called '${name}' — a run refuses this, so` +
    ` rename one or delete the row you no longer read`,
} as const;

/**
 * Two Input Data rows sharing a name — **error**, not warning.
 *
 * `build_inputs` (`tamtree_nodes/code.py`) has refused a duplicate name since
 *  and the editor never said so, so the failure surfaced one run later as
 * "Code node failed", attached to a node whose code never executed and whose
 * `print()` therefore logged nothing. An author reads that as being about their
 * code. It is about two rows.
 *
 * **Why error, where `portReferenceLint` two rules up is a warning.** The
 * read/write asymmetry keeps a *read* saveable mid-edit because rewiring passes
 * through states where a reference is briefly dangling, and an error would make
 * the draft unsaveable in the middle of the edit that fixes it. A duplicate row
 * name is not a transient state of a valid edit: there is no rewiring that
 * passes through it, and the flow cannot run in any form while it holds. The
 * severity matches the failure it predicts.
 *
 * One issue per duplicated name, not per extra row — three rows called `text`
 * is one thing to fix, not two. Rows with a blank key are dropped by
 * `inputArgs` and so never collide: the author is mid-edit and has not named
 * anything yet.
 */
export function codeInputLint(nodes: LintNode[]): FlowLintIssue[] {
  const issues: FlowLintIssue[] = [];
  for (const node of nodes) {
    if (!CODE_INPUT_TYPES.has(node.type)) continue;
    const seen = new Set<string>();
    const reported = new Set<string>();
    for (const row of inputArgs(node.params?.[CODE_INPUT_PARAM])) {
      if (!seen.has(row.name)) {
        seen.add(row.name);
        continue;
      }
      if (reported.has(row.name)) continue;
      reported.add(row.name);
      issues.push({
        nodeId: node.id,
        message: CODE_INPUT_LINT_COPY.duplicateName(row.name),
      });
    }
  }
  return issues;
}

/** The node types that route items across a `true`/`false` fork — the
 *  editor's mirror of `tamtree_nodes.utility.IfNode`'s two named outputs. */
export const IF_TYPES: ReadonlySet<string> = new Set(['tamtree.if']);

/** Plain-language copy for the If-branch lint. */
export const IF_LINT_COPY = {
  unusedBranch: (branch: 'true' | 'false') =>
    `this If's ${branch} branch goes nowhere — items routed there stop`,
} as const;

/** The minimal shape of a canvas edge the branch lint needs: which node it
 *  leaves, and which named output. `sourceHandle` carries the `out-` prefix
 *  React Flow stores it with (`handleName` in FlowCanvas.tsx strips the same
 *  prefix for the live canvas); a bare `'true'`/`'false'` is accepted too, so
 *  a caller building edges from a `FlowDefinition`'s `Connection[]` (already
 *  unprefixed) needs no adapter. */
export interface LintEdge {
  source: string;
  sourceHandle?: string | null;
}

/**
 * An If node with one of its two branches wired to
 * nothing. Not a topology defect — the engine drops items on an unwired
 * branch rather than refusing the flow (`IfNode.execute` only emits ports
 * that received items) — so this is a **warning**, the same "early heads-up,
 * not a gate" severity as every other dangling-reference rule in this file.
 *
 * This is also what makes `appendAfter`'s "unconnected and lint-flagged"
 * promise (FlowCanvas.tsx) true for the case it names: click-add after an If
 * only ever wires `main`→`main`, so a step added on the still-empty branch
 * lands with no edge — this rule is what puts a chip on that state, where
 * previously nothing did.
 *
 * Anchored to the If node itself, not the downstream step (if any): the
 * missing wire is the If's problem to fix, and an If with nothing on either
 * branch reports once per unwired side rather than once per absent step.
 *
 * **A wire is not the only way to consume a branch.** Since `$node("if_1",
 * "false")` became sayable, a branch with no outgoing edge but a live
 * reference to it in some step's params is not unused — and a warning saying
 * it "goes nowhere" would be plainly false, pointing at the one thing the
 * author had just done deliberately. So params are scanned alongside edges,
 * and the rule reports a branch nothing reaches **either way**. This coupling
 * is the easiest thing in the whole feature to miss, which is why it is
 * stated here rather than left to the reader of `nodeReads`.
 */
export function ifBranchLint(
  nodes: LintNode[],
  edges: readonly LintEdge[],
  ifTypes: ReadonlySet<string> = IF_TYPES,
): FlowLintIssue[] {
  const used = new Map<string, Set<string>>();
  const use = (source: string, branch: string) => {
    const branches = used.get(source) ?? new Set<string>();
    branches.add(branch);
    used.set(source, branches);
  };
  for (const edge of edges) {
    const branch = handleBranch(edge.sourceHandle);
    if (branch === null) continue;
    use(edge.source, branch);
  }
  for (const node of nodes) {
    for (const read of nodeReads(node.params)) {
      if (read.port !== undefined) use(read.nodeId, read.port);
    }
  }
  const issues: FlowLintIssue[] = [];
  for (const node of nodes) {
    if (!ifTypes.has(node.type)) continue;
    const branches = used.get(node.id);
    for (const branch of ['true', 'false'] as const) {
      if (!branches?.has(branch)) {
        issues.push({
          nodeId: node.id,
          message: IF_LINT_COPY.unusedBranch(branch),
          severity: 'warning',
        });
      }
    }
  }
  return issues;
}

function handleBranch(handle: string | null | undefined): 'true' | 'false' | null {
  if (!handle) return null;
  const name = handle.startsWith('out-') ? handle.slice(4) : handle;
  return name === 'true' || name === 'false' ? name : null;
}

/** The respond node, and the trigger whose caller it answers. */
export const RESPOND_TYPES: ReadonlySet<string> = new Set(['tamtree.respond_to_webhook']);
export const WEBHOOK_TRIGGER_TYPES: ReadonlySet<string> = new Set(['tamtree.webhook_trigger']);

/** Plain-language copy for the Respond to Webhook rules. */
export const RESPOND_LINT_COPY = {
  noWebhook: "nothing reads this step — a response is only sent to a Webhook Trigger's caller",
  respondsRightAway:
    'this response is never sent — the Webhook Trigger answers right away; set its' +
    " Respond to 'When the flow finishes'",
} as const;

/**
 * Respond to Webhook, the two ways a perfectly valid step reaches nobody.
 *
 * Both are **warnings**, and neither has a `graph.py` counterpart. The node is
 * legal anywhere — it runs, it shapes an item, it passes items through — so
 * `validate_flow` has nothing to object to, and the ingress simply never looks
 * for its output. That silence is the problem: an author sees a step that ran
 * green in the run detail and a caller that got Tamtree's envelope anyway.
 *
 * Blocking Publish would be wrong for the usual repair-path reason and
 * for a sharper one: switching the trigger to *when finished* changes the
 * contract every existing caller of that URL is coded against, so "add the
 * Respond step first, flip the trigger when the new response is ready" is a
 * reasonable order to work in — and the second rule would block the whole draft
 * in the middle of it.
 *
 * A trigger with no `respond` param answers right away: that is the manifest
 * default and the ingress reads it the same way (`config.get("respond") or
 * "immediately"`).
 */
export function respondLint(
  nodes: LintNode[],
  respondTypes: ReadonlySet<string> = RESPOND_TYPES,
  webhookTriggerTypes: ReadonlySet<string> = WEBHOOK_TRIGGER_TYPES,
): FlowLintIssue[] {
  const responders = nodes.filter((node) => respondTypes.has(node.type));
  if (responders.length === 0) return [];
  const triggers = nodes.filter((node) => webhookTriggerTypes.has(node.type));
  const message =
    triggers.length === 0
      ? RESPOND_LINT_COPY.noWebhook
      : triggers.some((trigger) => trigger.params?.respond === 'when_finished')
        ? null
        : RESPOND_LINT_COPY.respondsRightAway;
  if (message === null) return [];
  return responders.map((node) => ({ nodeId: node.id, message, severity: 'warning' as const }));
}

/** The node types that run a body flow repeatedly — the editor's mirror of
 *  graph.py's `DEFAULT_LOOP_TYPES`. */
export const LOOP_TYPES: ReadonlySet<string> = new Set(['tamtree.loop']);

/** Plain-language copy for the Loop rules. */
export const LOOP_LINT_COPY = {
  constantCondition:
    "this loop's condition reads nothing from the pass — it will either stop after one" +
    ' pass or run until the maximum',
  selfReference:
    'this loop runs the flow it is in — nesting stops at three levels, so it will fail part way',
  unwatchedFailures:
    "this loop skips items that fail but nothing reads its 'failed' or 'status' output —" +
    ' connect one, or a skipped item leaves no trace',
} as const;

/**
 * Loop, the two things the engine cannot tell an author in time.
 *
 * Both are **warnings**. `validate_flow` already blocks the unambiguous
 * defects — no body flow, a `while` with no condition, a batch of nothing — and
 * these two are judgement calls a run would survive: a constant condition still
 * terminates at the cap, and a self-referencing loop still runs its first two
 * levels. Blocking Publish on either would strand unrelated fixes in the draft
 * (the repair path), and a loop pointed at a body the author is still
 * writing is a perfectly reasonable half-finished state.
 *
 * The self-reference rule needs the id of the flow being edited; pass `null`
 * for an unsaved draft, which references nothing yet.
 */
export function loopLint(
  nodes: LintNode[],
  currentFlowId: string | null | undefined,
  loopTypes: ReadonlySet<string> = LOOP_TYPES,
  /** Ids of loop nodes with a `failed` or `status` edge already wired out of
   *  them. Empty by default, so a caller that has not been updated simply does
   *  not raise the `unwatchedFailures` warning rather than raising it wrongly
   *  on every loop. */
  watchedPorts: ReadonlySet<string> = new Set(),
): FlowLintIssue[] {
  const issues: FlowLintIssue[] = [];
  for (const node of nodes) {
    if (!loopTypes.has(node.type)) continue;
    const warn = (message: string) =>
      issues.push({ nodeId: node.id, message, severity: 'warning' });
    const params = node.params ?? {};
    if (params.mode === 'while') {
      const condition = typeof params.condition === 'string' ? params.condition : '';
      // A condition that mentions neither the pass's output nor the run's
      // variables cannot change between passes, so the loop's length was
      // decided before it started. Scanned, not parsed — the same forgiving
      // approach `variableReads` takes, for the same reason.
      if (condition.trim() && !/\$json|\$vars/.test(condition)) {
        warn(LOOP_LINT_COPY.constantCondition);
      }
    }
    const bodyId = params.flow_id;
    if (
      currentFlowId &&
      typeof bodyId === 'string' &&
      bodyId.toLowerCase() === currentFlowId.toLowerCase()
    ) {
      // Self-recursion dies at the depth guard on pass 1 of nesting level 3.
      // Telling the author now beats telling them at 3am.
      warn(LOOP_LINT_COPY.selfReference);
    }
    // `skip` routes a failed pass to `failed`/`status`. With neither wired, the
    // run goes green and the only record of the loss is the step list — exactly
    // the trap the MinIO verification hit, where five upserts failed underneath
    // a succeeded run. Deliberately NOT paired with a warning about the default
    // 25-pass cap: that would chip every freshly dropped Loop, and the engine
    // already refuses an over-long list before pass 0 with a message naming the
    // real numbers, which a static guess cannot match.
    if (params.mode !== 'while' && params.on_item_error === 'skip' && !watchedPorts.has(node.id)) {
      warn(LOOP_LINT_COPY.unwatchedFailures);
    }
  }
  return issues;
}

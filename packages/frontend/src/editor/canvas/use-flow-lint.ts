import { useEffect, useMemo, useRef, type Dispatch, type SetStateAction } from 'react';
import type { Edge } from '@xyflow/react';
import { useQuery } from '@tanstack/react-query';

import { useAttachedTools } from '../../components/attachments/useAttachedTools';
import { useAttachmentCatalogs } from '../../components/attachments/useAttachmentCatalogs';
import { isFieldVisible } from '../../components/fields/param-fields';
import { listAgents } from '../../lib/api/agents';
import { listFlows } from '../../lib/api/flows';
import type { CanvasNode } from '../convert';
import {
  agentReferenceLint,
  agentToolLint,
  agentsNeedingApproval,
  crewLeadAgentLint,
  crewReferenceLint,
  subflowReferenceLint,
  crewAgentLint,
  crewLint,
  ifBranchLint,
  loopLint,
  memberCapabilityLint,
  pipelineLint,
  requiredParamLint,
  codeInputLint,
  portReferenceLint,
  respondLint,
  variableLint,
  CREW_LEAD_TYPES,
  crewLeadLimitLint,
  scheduleTriggerLint,
  type FlowLintIssue,
} from '../flow-lint';
import { memberToolIds } from '../members/member-capabilities';
import type { MemberRecord } from '../members/members-projection';
import type { FlowDefinition } from '../types';

/** What the canvas hands its lint: the live graph and where the verdict goes. */
export interface FlowLintInput {
  definition: FlowDefinition;
  nodes: CanvasNode[];
  edges: Edge[];
  flowId: string;
  setNodes: Dispatch<SetStateAction<CanvasNode[]>>;
  onLintChange?: (issues: FlowLintIssue[]) => void;
}

/** The node shape every lint rule reads: type, kind, params, and what the
 *  manifest says the inspector shows and the step outputs. */
function lintNodesOf(nodes: CanvasNode[]) {
  return nodes.map((node) => ({
    id: node.id,
    type: node.data.instance.type,
    kind: node.data.manifest?.kind,
    params: node.data.instance.params,
    /* Required params the inspector is actually showing. Filtered here
       rather than inside `requiredParamLint` because `isFieldVisible` and
       the manifest both live on this side — the same split `param-groups`
       uses. Without the visibility filter a field gated behind a
       `display_options.show` clause (Allowed websites, only shown for
       "Only these websites") would be chipped as blank while invisible. */
    requiredParams: (node.data.manifest?.params ?? [])
      .filter(
        (field) =>
          field.required &&
          isFieldVisible(field, node.data.instance.params, node.data.manifest?.params ?? []),
      )
      .map((field) => ({ name: field.name, label: field.label })),
    /* Which outputs this step declares, for `portReferenceLint`. Names
       only — the rule asks "does this step have a port called that", and
       nothing about the port's type. Absent when the manifest is not in
       hand, which is what lets that rule stay silent rather than guess. */
    outputs: node.data.manifest?.outputs?.map((port) => port.name),
  }));
}

/** The canvas's lint, mirrored from the server rules: derives every issue from
 *  the live graph, stamps each node's chip, and bubbles the issue set up when
 *  its content changes. Returns the first issue per node, which member rows
 *  read too (they are not in `nodes`, so the stamping cannot reach them). */
export function useFlowLint({
  definition,
  nodes,
  edges,
  flowId,
  setNodes,
  onLintChange,
}: FlowLintInput): Map<string, string> {
  /* Crew lint mirrored from the server rules. Derived from
     the live nodes so a dead step / second lead / trigger flags the moment it
     lands, before the 422. Positions don't affect it; only the node set does. */
  /* Shared react-query keys — the member inspector's pickers and the read-through
     strip read the very same cache entries, so this adds no fetch. */
  const {
    personas: personaCatalog,
    policies: policyCatalog,
    skills: skillCatalog,
  } = useAttachmentCatalogs();
  /* The published-agent list, on the same `['agents']` key `AgentReferenceControl`
     already uses — so the lint below adds no fetch either. */
  const agentCatalog = useQuery({ queryKey: ['agents'], queryFn: listAgents });
  /* The workspace's flows, on the same `['flows']` key `CrewReferenceControl`
     already uses — the crew-reference lint below adds no fetch either. */
  const flowCatalog = useQuery({ queryKey: ['flows'], queryFn: () => listFlows() });

  /* The tool lint asks one question — "does this id still resolve?" — so it
     bulk-gets exactly the ids the members reference (`?ids=`) instead of
     the workspace's whole tool catalog. A crew referencing three tools costs
     three rows, not the 600 a 40-server workspace holds. */
  const memberToolRefs = useMemo(() => {
    if (definition.flow_type !== 'crew') return [];
    const lead = nodes.find((node) => CREW_LEAD_TYPES.has(node.data.instance.type));
    const members = lead?.data.instance.params.members;
    if (!Array.isArray(members)) return [];
    return [...new Set((members as MemberRecord[]).flatMap(memberToolIds))];
  }, [definition.flow_type, nodes]);
  const { tools: referencedTools, resolved: toolRefsResolved } = useAttachedTools(memberToolRefs);

  const lintNodes = useMemo(() => lintNodesOf(nodes), [nodes]);

  const topologyIssues = useMemo(() => {
    // Each returns [] for the other's flow type, so this is one rule set per
    // flow: crew topology in a crew, the crew-lead-in-a-pipeline rule otherwise.
    return [
      ...crewLint(definition.flow_type, lintNodes),
      ...pipelineLint(definition.flow_type, lintNodes),
      /* After topology, so a missing lead agent chips the lead ahead of
         the generic required-param warning on the same field. */
      ...crewAgentLint(definition.flow_type, lintNodes),
    ];
  }, [definition.flow_type, lintNodes]);

  /* Variables, three rules on the read/write asymmetry: a read of
     something undeclared and a declared variable nothing ever sets are
     warnings (a read resolves to nothing, and blocking would make a flow
     unsaveable half way through renaming a variable); an undeclared *write* is
     an error, because `validate_flow` refuses that save outright and
     the canvas is only saying so before the 422. */
  const variableIssues = useMemo(
    () => variableLint(definition.variables, lintNodes),
    [definition.variables, lintNodes],
  );

  /* A pipeline step whose `agent_id` is no longer published.
     Warning severity — the run fails on it, but blocking Publish would strand
     the rest of the draft behind an agent the author may not own. Same
     `['agents']` cache entry as the member lint and the picker, so no fetch. */
  const agentRefIssues = useMemo(
    () =>
      agentReferenceLint(
        definition.flow_type,
        lintNodes,
        agentCatalog.data?.items.map((agent) => agent.id) ?? null,
      ),
    [definition.flow_type, lintNodes, agentCatalog.data],
  );

  /* A pipeline step whose agent carries an approval-gated tool.
     A side-effecting tool cannot run here — a pipeline step has no approval
     seam — *unless* its attachment carries `allow_autonomous`, the per-tool
     opt-out the node and the crew harness both honor; those are excluded here so
     the canvas does not warn about a step that will run fine. Warning, not error:
     the `side_effecting` flag lives on the tool catalog, so a tool that starts
     needing approval tomorrow must not retroactively block Publish on a draft
     that was legal when it was written. Same `['agents']` entry again — the
     resolved tool summaries ride along with the agent list. */
  const agentToolIssues = useMemo(
    () =>
      agentToolLint(
        definition.flow_type,
        lintNodes,
        agentsNeedingApproval(agentCatalog.data?.items),
      ),
    [definition.flow_type, lintNodes, agentCatalog.data],
  );

  /* A pipeline's Crew step whose `crew_flow_id` is unset,
     unknown, or names a crew with no published version — the same three answers
     `_plan_node` refuses at run time, moved to where the author can act on them.
     Warnings: publishing the pipeline before the crew is a reasonable order to
     work in, and the run-time refusal is the authoritative gate. Same `['flows']`
     cache entry the picker reads, so no extra fetch. */
  const crewRefIssues = useMemo(
    () =>
      crewReferenceLint(
        definition.flow_type,
        lintNodes,
        flowCatalog.data?.items
          .filter((flow) => flow.flow_type === 'crew')
          .map((flow) => ({ id: flow.id, published: flow.published_version > 0 })) ?? null,
      ),
    [definition.flow_type, lintNodes, flowCatalog.data],
  );

  /* A Sub-workflow step or a Loop body pointing at a flow that no longer
     exists, or at one with no published version — the other two thirds of the
     refusal `_plan_node` makes, which until now only the Crew case warned about.
     A template installs its sub-flows as drafts, so this is the first
     thing an author sees instead of a run that dies naming a bare UUID. The
     whole catalog, not the crew slice: a Sub-workflow step may point at any
     pipeline. Same `['flows']` cache entry, so no extra fetch. */
  const subflowRefIssues = useMemo(
    () =>
      subflowReferenceLint(
        lintNodes,
        flowCatalog.data?.items.map((flow) => ({
          id: flow.id,
          published: flow.published_version > 0,
        })) ?? null,
      ),
    [lintNodes, flowCatalog.data],
  );

  /* A Loop step whose while-condition reads nothing from the
     pass (so its length was decided before it started), or whose body is the
     flow being edited (self-recursion dies at the depth guard on level 3).
     Warnings both — `validate_flow` owns the unambiguous defects, and a loop
     pointed at a body still being written is a reasonable half-finished state. */
  const loopWatchedPorts = useMemo(
    () =>
      new Set(
        definition.connections
          .filter((c) => c.from_port === 'failed' || c.from_port === 'status')
          .map((c) => c.from_node),
      ),
    [definition.connections],
  );
  const loopIssues = useMemo(
    () => loopLint(lintNodes, flowId, undefined, loopWatchedPorts),
    [lintNodes, flowId, loopWatchedPorts],
  );

  /* A Respond to Webhook step nothing will ever read — no
     Webhook Trigger in the flow, or one that answers its caller right away.
     Warnings: the step is legal and runs green, so the only sign of trouble is
     a caller quietly getting Tamtree's envelope instead of the flow's answer. */
  const respondIssues = useMemo(() => respondLint(lintNodes), [lintNodes]);

  /* An If whose true or false branch has no outgoing edge —
     including the state click-add's `appendAfter` deliberately leaves behind
     when the anchor is an If, since it only ever wires main→main.
     Warning: the engine drops items on an unwired branch rather than
     refusing the run. */
  const ifBranchIssues = useMemo(() => ifBranchLint(lintNodes, edges), [lintNodes, edges]);

  /* A reference to an output a step does not have — `$node("if_1", "maybe")`,
     or a bare `$node("if_1")` on a step that has no `main` at all. Warning:
     the read/write asymmetry says a *read* must stay saveable mid-edit, and
     rewiring passes through states where a branch is briefly gone. */
  const portRefIssues = useMemo(() => portReferenceLint(lintNodes), [lintNodes]);

  /* Two Input Data rows sharing a name. Error, not warning, and deliberately
     the opposite call from `portRefIssues` directly above: `build_inputs`
     refuses a duplicate outright, so there is no rewiring that passes through
     this state and no form in which the flow runs. Chipped here because the
     insert picker used to create them — the failure otherwise surfaced a run
     later, on a node whose code never executed. */
  const codeInputIssues = useMemo(() => codeInputLint(lintNodes), [lintNodes]);

  /* The lead's own dangling-agent rule, the counterpart to the member one
     below. Error, not warning: the harness resolves the lead's agent with the
     same call and the same raise as a member's, and a crew whose lead cannot
     resolve has nothing to run at all. */
  const crewLeadIssues = useMemo(
    () =>
      crewLeadAgentLint(
        definition.flow_type,
        lintNodes,
        agentCatalog.data?.items.map((agent) => agent.id) ?? null,
      ),
    [definition.flow_type, lintNodes, agentCatalog.data],
  );

  /* CW-MC 1.4: warning-severity lint for member `tool_ids`/`skills` that name a
     deleted catalog row. Anchored to the lead (members are its params) and
     never blocking — the run skips an unknown id rather than failing, so a
     deleted tool must not brick an existing draft. Catalogs are passed as `null`
     until they load: an unfetched catalog and an empty one look the same from an
     id list, and linting on the first render would flag every member. */
  const memberIssues = useMemo(() => {
    if (definition.flow_type !== 'crew') return [];
    const lead = nodes.find((node) => CREW_LEAD_TYPES.has(node.data.instance.type));
    const members = lead?.data.instance.params.members;
    if (!lead || !Array.isArray(members)) return [];
    return memberCapabilityLint(lead.id, members as MemberRecord[], {
      toolIds: toolRefsResolved ? referencedTools.map((tool) => tool.id) : null,
      skillIds: skillCatalog.data?.items.map((skill) => skill.skill_version_id) ?? null,
      personaIds: personaCatalog.data?.items.map((persona) => persona.id) ?? null,
      policyIds: policyCatalog.data?.items.map((policy) => policy.id) ?? null,
      agentIds: agentCatalog.data?.items.map((agent) => agent.id) ?? null,
    });
  }, [
    definition.flow_type,
    nodes,
    referencedTools,
    toolRefsResolved,
    skillCatalog.data,
    personaCatalog.data,
    policyCatalog.data,
    agentCatalog.data,
  ]);

  /* A required param left blank. Warning: a half-built step is a normal thing
     to save and test through, so this must never block. Last in the list on
     purpose — `lintByNode` takes the first issue per node, so a rule with copy
     written for the specific param (a Crew step's unset `crew_flow_id`) keeps
     the chip and this generic one does not displace it. */
  const requiredParamIssues = useMemo(() => requiredParamLint(lintNodes), [lintNodes]);
  const crewLeadLimitIssues = useMemo(() => crewLeadLimitLint(lintNodes), [lintNodes]);
  /* First in the list: a trigger's own broken cron is what its chip should
     name, ahead of a "not connected" that is true but not what you are fixing. */
  const scheduleIssues = useMemo(() => scheduleTriggerLint(lintNodes), [lintNodes]);

  const lintIssues = useMemo(
    () => [
      ...scheduleIssues,
      ...topologyIssues,
      ...agentRefIssues,
      ...agentToolIssues,
      ...crewRefIssues,
      ...subflowRefIssues,
      ...crewLeadIssues,
      ...memberIssues,
      ...variableIssues,
      ...loopIssues,
      ...respondIssues,
      ...ifBranchIssues,
      ...portRefIssues,
      ...codeInputIssues,
      ...requiredParamIssues,
      ...crewLeadLimitIssues,
    ],
    [
      scheduleIssues,
      topologyIssues,
      agentRefIssues,
      agentToolIssues,
      crewRefIssues,
      subflowRefIssues,
      crewLeadIssues,
      memberIssues,
      variableIssues,
      loopIssues,
      respondIssues,
      ifBranchIssues,
      portRefIssues,
      codeInputIssues,
      requiredParamIssues,
      crewLeadLimitIssues,
    ],
  );

  /* First issue wins per node: topology errors are prepended, so a lead with a
     real defect chips that rather than a member's dangling-reference warning. */
  const lintByNode = useMemo(() => {
    const map = new Map<string, string>();
    for (const issue of lintIssues) {
      if (issue.nodeId && !map.has(issue.nodeId)) map.set(issue.nodeId, issue.message);
    }
    return map;
  }, [lintIssues]);

  /* Stamp the per-node chip. Return `current` unchanged when nothing moved so
     the new-array identity never feeds back into `lintIssues` (no render loop). */
  useEffect(() => {
    setNodes((current) => {
      let changed = false;
      const next = current.map((node) => {
        const message = lintByNode.get(node.id);
        if (node.data.lintMessage === message) return node;
        changed = true;
        return { ...node, data: { ...node.data, lintMessage: message } };
      });
      return changed ? next : current;
    });
  }, [lintByNode, setNodes]);

  /* Bubble the issue set up — but only when it actually changes (content, not
     the per-drag array identity), so the page doesn't re-render on every drag. */
  const lastLintSig = useRef<string>('');
  useEffect(() => {
    const signature = lintIssues
      .map((issue) => `${issue.nodeId ?? ''}\u0000${issue.message}`)
      .join('\u0001');
    if (signature === lastLintSig.current) return;
    lastLintSig.current = signature;
    onLintChange?.(lintIssues);
  }, [lintIssues, onLintChange]);

  return lintByNode;
}

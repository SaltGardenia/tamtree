import { describe, expect, it } from 'vitest';

import {
  crewLeadLimitLint,
  crewLeadLimitProblems,
  scheduleTriggerLint,
  scheduleTriggerProblems,
  CODE_INPUT_LINT_COPY,
  codeInputLint,
  agentReferenceLint,
  agentToolLint,
  agentsNeedingApproval,
  blockingLint,
  CREW_LINT_COPY,
  crewLeadAgentLint,
  crewLint,
  crewReferenceLint,
  ifBranchLint,
  IF_LINT_COPY,
  loopLint,
  LOOP_LINT_COPY,
  memberCapabilityLint,
  MEMBER_LINT_COPY,
  pipelineLint,
  PIPELINE_LINT_COPY,
  portReferenceLint,
  PORT_LINT_COPY,
  respondLint,
  requiredParamLint,
  subflowReferenceLint,
  REQUIRED_PARAM_LINT_COPY,
  RESPOND_LINT_COPY,
  variableLint,
  VARIABLE_LINT_COPY,
  type LintNode,
} from './flow-lint';
import { CREW_AGENT_LINT_COPY, crewAgentLint } from './flow-lint';
import type { MemberRecord } from './members/members-projection';

/* Ported from the pytest crew matrix (test_graph.py) — the two must agree, so
 * these cases mirror those fixtures one-for-one. `test.llm` stands for a
 * single-call ai_root (LLM Chat/Classify/Extract/Embed): ai_root kind, not a
 * lead. Leads here are the real `tamtree.agent`. */
function n(id: string, type: string, kind: LintNode['kind']): LintNode {
  return { id, type, kind };
}

const AGENT = (id = 'lead') => n(id, 'tamtree.agent', 'ai_root');
const LLM = (id = 'chat') => n(id, 'tamtree.llm_chat', 'ai_root');
const TRIGGER = (id = 't') => n(id, 'tamtree.manual_trigger', 'trigger');
const ACTION = (id = 's') => n(id, 'tamtree.set', 'action');
const SUBTILE = (id = 'model') => n(id, 'tamtree.model', 'ai_sub');

describe('crewLint (mirror of graph.py _check_crew)', () => {
  it('a crew with one Agent lead is clean', () => {
    expect(crewLint('crew', [AGENT()])).toEqual([]);
  });

  it('a crew with no Agent flags the flow', () => {
    expect(crewLint('crew', [SUBTILE()])).toEqual([
      { nodeId: null, message: CREW_LINT_COPY.noLead },
    ]);
  });

  it('an LLM Chat as the only AI node is rejected as a dead step + no lead', () => {
    const issues = crewLint('crew', [LLM('chat')]);
    expect(issues).toContainEqual({ nodeId: 'chat', message: CREW_LINT_COPY.deadStep });
    expect(issues).toContainEqual({ nodeId: null, message: CREW_LINT_COPY.noLead });
  });

  it('a second Agent is flagged, only the extra', () => {
    const issues = crewLint('crew', [AGENT('a'), AGENT('b')]);
    expect(issues).toEqual([{ nodeId: 'b', message: CREW_LINT_COPY.secondLead }]);
  });

  it('a trigger is rejected', () => {
    const issues = crewLint('crew', [AGENT(), TRIGGER('t')]);
    expect(issues).toContainEqual({ nodeId: 't', message: CREW_LINT_COPY.trigger });
  });

  it('a dead action step is rejected', () => {
    const issues = crewLint('crew', [AGENT(), ACTION('s')]);
    expect(issues).toContainEqual({ nodeId: 's', message: CREW_LINT_COPY.deadStep });
  });

  it('an ai_sub cluster attachment on the lead is legal', () => {
    expect(crewLint('crew', [AGENT(), SUBTILE()])).toEqual([]);
  });

  it('a node with an unknown manifest is not double-reported', () => {
    // kind undefined → left to the server unknown-type issue; still needs a lead.
    const issues = crewLint('crew', [AGENT(), n('mystery', 'x.y', undefined)]);
    expect(issues).toEqual([]);
  });

  it('a pipeline gets no crew rules', () => {
    expect(crewLint('pipeline', [AGENT(), ACTION('s'), TRIGGER('t')])).toEqual([]);
  });
});

/* The pipeline-side mirror: the run refuses a crew lead at plan time, so a
   draft that still holds one must say so on the canvas, not at run time. */
describe('pipelineLint (crew lead in a pipeline)', () => {
  it('flags a crew lead as an error, anchored to the node', () => {
    const issues = pipelineLint('pipeline', [ACTION('s'), AGENT('lead')]);
    expect(issues).toEqual([{ nodeId: 'lead', message: PIPELINE_LINT_COPY.leadInPipeline }]);
    expect(blockingLint(issues)).toEqual(issues); // error severity: blocks publish
  });

  it('leaves a pipeline without a lead clean — including other ai_root steps', () => {
    expect(pipelineLint('pipeline', [TRIGGER('t'), LLM('chat'), ACTION('s')])).toEqual([]);
  });

  it('flags every lead when a draft somehow holds two', () => {
    const issues = pipelineLint('pipeline', [AGENT('a'), AGENT('b')]);
    expect(issues.map((issue) => issue.nodeId)).toEqual(['a', 'b']);
  });

  it('a node with an unknown manifest is left to the server', () => {
    expect(pipelineLint('pipeline', [n('mystery', 'tamtree.agent', undefined)])).toEqual([]);
  });

  it('a crew gets no pipeline rules — crewLint owns those', () => {
    expect(pipelineLint('crew', [AGENT()])).toEqual([]);
  });
});

/* The Agent step's `agent_id` resolved against the published-agent
   catalog. Catalog-dependent like the member rule, so it has no `graph.py`
   twin either — but a warning, not an error (see the doc comment). */
describe('agentReferenceLint (a pipeline step pointing at an unpublished agent)', () => {
  const step = (id: string, agentId?: unknown): LintNode => ({
    id,
    type: 'tamtree.agent_step',
    kind: 'ai_root',
    ...(agentId === undefined ? {} : { params: { agent_id: agentId } }),
  });

  it('is clean when the agent is published', () => {
    expect(agentReferenceLint('pipeline', [step('a', 'ag-1')], ['ag-1', 'ag-2'])).toEqual([]);
  });

  it('warns — never blocks Publish — on an agent the catalog no longer has', () => {
    const issues = agentReferenceLint('pipeline', [ACTION('s'), step('a', 'gone')], ['ag-1']);
    expect(issues).toEqual([
      { nodeId: 'a', message: PIPELINE_LINT_COPY.agentUnpublished, severity: 'warning' },
    ]);
    expect(blockingLint(issues)).toEqual([]);
  });

  it('compares ids case-insensitively, like the resolver', () => {
    expect(agentReferenceLint('pipeline', [step('a', 'AG-1')], ['ag-1'])).toEqual([]);
  });

  it('says nothing until the catalog has loaded', () => {
    // An unfetched catalog and an empty one look identical from an id list;
    // linting on the first render would flag every step on every page load.
    expect(agentReferenceLint('pipeline', [step('a', 'ag-1')], null)).toEqual([]);
    expect(agentReferenceLint('pipeline', [step('a', 'ag-1')], undefined)).toEqual([]);
    expect(agentReferenceLint('pipeline', [step('a', 'ag-1')], [])).toHaveLength(1);
  });

  it('leaves an unset agent to the required-param lint', () => {
    expect(agentReferenceLint('pipeline', [step('a'), step('b', ''), step('c', null)], [])).toEqual(
      [],
    );
  });

  it('a node with an unknown manifest is left to the server', () => {
    const mystery: LintNode = {
      id: 'mystery',
      type: 'x.y',
      kind: undefined,
      params: { agent_id: 'gone' },
    };
    expect(agentReferenceLint('pipeline', [mystery], [])).toEqual([]);
  });

  it('a crew gets no pipeline rules — the member lint owns dangling agents there', () => {
    expect(agentReferenceLint('crew', [step('a', 'gone')], [])).toEqual([]);
  });
});

describe('agentsNeedingApproval (which agents the rule flags)', () => {
  const tool = (side_effecting: boolean, allow_autonomous = false) => ({
    side_effecting,
    allow_autonomous,
  });

  it('flags an agent carrying a gated side-effecting tool', () => {
    expect(agentsNeedingApproval([{ id: 'ag-write', tools: [tool(true)] }])).toEqual(['ag-write']);
  });

  it('does not flag one whose side-effecting tools all run without asking', () => {
    // The per-tool opt-out the node and the crew harness both
    // honor, so this step runs fine and the canvas must stay quiet.
    expect(agentsNeedingApproval([{ id: 'ag-auto', tools: [tool(true, true)] }])).toEqual([]);
  });

  it('still flags when only some of the side-effecting tools are opted out', () => {
    // The partition is per tool: one opted-out tool does not excuse its
    // gated neighbour, matching `_step_tools` on the node side.
    expect(
      agentsNeedingApproval([{ id: 'ag-mixed', tools: [tool(true, true), tool(true)] }]),
    ).toEqual(['ag-mixed']);
  });

  it('ignores the opt-out on a read-only tool, which was never gated', () => {
    expect(agentsNeedingApproval([{ id: 'ag-read', tools: [tool(false, true)] }])).toEqual([]);
  });

  it('passes the not-loaded signal straight through', () => {
    expect(agentsNeedingApproval(null)).toBeNull();
    expect(agentsNeedingApproval(undefined)).toBeNull();
  });
});

describe('agentToolLint (a pipeline step whose agent needs approval)', () => {
  const step = (id: string, agentId?: unknown): LintNode => ({
    id,
    type: 'tamtree.agent_step',
    kind: 'ai_root',
    ...(agentId === undefined ? {} : { params: { agent_id: agentId } }),
  });

  it('is clean when the agent only carries read-only tools', () => {
    expect(agentToolLint('pipeline', [step('a', 'ag-read')], ['ag-write'])).toEqual([]);
  });

  it('warns — never blocks Publish — when the agent carries a side-effecting tool', () => {
    // Warning even though the run is fatal: `side_effecting` lives on the tool
    // catalog, so a tool that starts needing approval tomorrow must not
    // retroactively block a draft that was legal when it was written.
    const issues = agentToolLint('pipeline', [ACTION('s'), step('a', 'ag-write')], ['ag-write']);
    expect(issues).toEqual([
      { nodeId: 'a', message: PIPELINE_LINT_COPY.agentSideEffectingTools, severity: 'warning' },
    ]);
    expect(blockingLint(issues)).toEqual([]);
  });

  it('compares ids case-insensitively, like the resolver', () => {
    expect(agentToolLint('pipeline', [step('a', 'AG-WRITE')], ['ag-write'])).toHaveLength(1);
  });

  it('says nothing until the catalog has loaded', () => {
    expect(agentToolLint('pipeline', [step('a', 'ag-write')], null)).toEqual([]);
    expect(agentToolLint('pipeline', [step('a', 'ag-write')], undefined)).toEqual([]);
    // A loaded catalog with nothing flagged is silent for a different reason.
    expect(agentToolLint('pipeline', [step('a', 'ag-write')], [])).toEqual([]);
  });

  it('leaves an unset agent alone', () => {
    expect(agentToolLint('pipeline', [step('a'), step('b', ''), step('c', null)], [])).toEqual([]);
  });

  it('a node with an unknown manifest is left to the server', () => {
    const mystery: LintNode = {
      id: 'mystery',
      type: 'x.y',
      kind: undefined,
      params: { agent_id: 'ag-write' },
    };
    expect(agentToolLint('pipeline', [mystery], ['ag-write'])).toEqual([]);
  });

  it('a crew is out of scope — its tools park on approval rather than refuse', () => {
    expect(agentToolLint('crew', [step('a', 'ag-write')], ['ag-write'])).toEqual([]);
  });
});

describe('subflowReferenceLint (a Sub-workflow step or a Loop body)', () => {
  const step = (id: string, type: string, flowId: unknown = undefined): LintNode => ({
    id,
    type,
    kind: 'action',
    params: { flow_id: flowId },
  });
  const sub = (id: string, flowId?: unknown) => step(id, 'tamtree.subworkflow', flowId);
  const loop = (id: string, flowId?: unknown) => step(id, 'tamtree.loop', flowId);
  const FLOWS = [
    { id: 'flow-live', published: true },
    { id: 'flow-draft', published: false },
  ];

  it('is clean when the step points at a published flow', () => {
    expect(subflowReferenceLint([sub('a', 'flow-live')], FLOWS)).toEqual([]);
    expect(subflowReferenceLint([loop('a', 'flow-live')], FLOWS)).toEqual([]);
  });

  it('warns on a sub-workflow whose child has never been published', () => {
    // The case: a template installs its sub-flows as drafts, so this is
    // what a freshly installed template looks like before the author runs it.
    expect(subflowReferenceLint([sub('a', 'flow-draft')], FLOWS)).toEqual([
      { nodeId: 'a', message: PIPELINE_LINT_COPY.subflowUnpublished, severity: 'warning' },
    ]);
  });

  it('warns on a loop body that has never been published, in the loop\'s own words', () => {
    expect(subflowReferenceLint([loop('a', 'flow-draft')], FLOWS)).toEqual([
      { nodeId: 'a', message: PIPELINE_LINT_COPY.loopBodyUnpublished, severity: 'warning' },
    ]);
  });

  it('warns on a flow the workspace no longer has', () => {
    expect(subflowReferenceLint([sub('a', 'flow-gone')], FLOWS)).toEqual([
      { nodeId: 'a', message: PIPELINE_LINT_COPY.subflowMissing, severity: 'warning' },
    ]);
    expect(subflowReferenceLint([loop('a', 'flow-gone')], FLOWS)).toEqual([
      { nodeId: 'a', message: PIPELINE_LINT_COPY.loopBodyMissing, severity: 'warning' },
    ]);
  });

  it('leaves an unset flow_id to requiredParamLint — one chip per mistake', () => {
    for (const unset of [undefined, '', '   ', null]) {
      expect(subflowReferenceLint([sub('a', unset)], FLOWS)).toEqual([]);
      expect(subflowReferenceLint([loop('a', unset)], FLOWS)).toEqual([]);
    }
  });

  it('lints nothing until the catalog has loaded', () => {
    expect(subflowReferenceLint([sub('a', 'flow-draft')], null)).toEqual([]);
    expect(subflowReferenceLint([sub('a', 'flow-draft')], undefined)).toEqual([]);
  });

  it('ignores nodes whose manifest the editor does not know', () => {
    expect(
      subflowReferenceLint([{ id: 'a', type: 'tamtree.subworkflow', kind: undefined }], FLOWS),
    ).toEqual([]);
  });

  it('never blocks Publish — the parent may legitimately ship before the child', () => {
    const issues = subflowReferenceLint(
      [sub('a', 'flow-draft'), loop('b', 'flow-gone')],
      FLOWS,
    );
    expect(issues).toHaveLength(2);
    expect(blockingLint(issues)).toEqual([]);
  });

  it('compares ids case-insensitively', () => {
    expect(subflowReferenceLint([sub('a', 'FLOW-LIVE')], FLOWS)).toEqual([]);
  });

  it('ignores node types that do not run another flow', () => {
    expect(subflowReferenceLint([step('a', 'tamtree.set', 'flow-draft')], FLOWS)).toEqual([]);
  });
});

describe('crewReferenceLint (a pipeline Crew step and its crew_flow_id)', () => {
  const crewStep = (id: string, crewFlowId: unknown = undefined): LintNode => ({
    id,
    type: 'tamtree.crew',
    kind: 'action',
    params: { crew_flow_id: crewFlowId },
  });
  const CREWS = [
    { id: 'crew-live', published: true },
    { id: 'crew-draft', published: false },
  ];

  it('is clean when the step points at a published crew', () => {
    expect(crewReferenceLint('pipeline', [crewStep('a', 'crew-live')], CREWS)).toEqual([]);
  });

  it('warns on an unset crew', () => {
    for (const unset of [undefined, '', '   ', null]) {
      expect(crewReferenceLint('pipeline', [crewStep('a', unset)], CREWS)).toEqual([
        { nodeId: 'a', message: PIPELINE_LINT_COPY.crewUnset, severity: 'warning' },
      ]);
    }
  });

  it('warns on a crew the workspace no longer has', () => {
    expect(crewReferenceLint('pipeline', [crewStep('a', 'crew-gone')], CREWS)).toEqual([
      { nodeId: 'a', message: PIPELINE_LINT_COPY.crewMissing, severity: 'warning' },
    ]);
  });

  it('warns on a crew that exists but has never been published', () => {
    // Distinct copy from "no longer exists": the fix is publish, not re-point.
    expect(crewReferenceLint('pipeline', [crewStep('a', 'crew-draft')], CREWS)).toEqual([
      { nodeId: 'a', message: PIPELINE_LINT_COPY.crewUnpublished, severity: 'warning' },
    ]);
  });

  it('never blocks Publish — the pipeline may legitimately ship before the crew', () => {
    const issues = crewReferenceLint(
      'pipeline',
      [crewStep('a', 'crew-draft'), crewStep('b', 'crew-gone'), crewStep('c')],
      CREWS,
    );
    expect(issues).toHaveLength(3);
    expect(blockingLint(issues)).toEqual([]);
  });

  it('compares ids case-insensitively', () => {
    expect(crewReferenceLint('pipeline', [crewStep('a', 'CREW-LIVE')], CREWS)).toEqual([]);
  });

  it('ignores nodes that carry no crew_flow_id at all', () => {
    expect(crewReferenceLint('pipeline', [ACTION('s'), LLM('chat')], CREWS)).toEqual([]);
  });

  it('says nothing until the catalog has loaded', () => {
    expect(crewReferenceLint('pipeline', [crewStep('a', 'crew-gone')], null)).toEqual([]);
    expect(crewReferenceLint('pipeline', [crewStep('a', 'crew-gone')], undefined)).toEqual([]);
    expect(crewReferenceLint('pipeline', [crewStep('a', 'crew-gone')], [])).toHaveLength(1);
  });

  it('a node with an unknown manifest is left to the server', () => {
    const mystery: LintNode = {
      id: 'mystery',
      type: 'x.y',
      kind: undefined,
      params: { crew_flow_id: 'crew-gone' },
    };
    expect(crewReferenceLint('pipeline', [mystery], CREWS)).toEqual([]);
  });

  it('a crew flow gets nothing — crewLint already calls a Crew step a dead step', () => {
    expect(crewReferenceLint('crew', [crewStep('a', 'crew-gone')], CREWS)).toEqual([]);
  });
});

describe('crewLeadAgentLint (the lead half of the dangling-agent rule)', () => {
  const lead = (id: string, agentId?: unknown): LintNode => ({
    id,
    type: 'tamtree.agent',
    kind: 'ai_root',
    ...(agentId === undefined ? {} : { params: { agent_id: agentId } }),
  });

  it('is clean when the lead is based on a published agent', () => {
    expect(crewLeadAgentLint('crew', [lead('l', 'ag-1')], ['ag-1'])).toEqual([]);
  });

  it('is an ERROR that blocks Publish, matching the member rule', () => {
    // The runtime makes no distinction: build_crew_config resolves the lead's
    // agent with the same call and raises the same "not found (or has no
    // published version)" as a member's. A lint softer than the runtime would
    // let an author publish a crew that cannot start.
    const issues = crewLeadAgentLint('crew', [lead('l', 'gone')], ['ag-1']);
    expect(issues).toEqual([{ nodeId: 'l', message: MEMBER_LINT_COPY.lead }]);
    expect(blockingLint(issues)).toEqual(issues);
  });

  it('leaves an inline-configured lead alone', () => {
    // Unlike the Agent step, a crew lead need not reference a reusable agent —
    // it may carry its config inline, and that is not an error.
    expect(crewLeadAgentLint('crew', [lead('l'), lead('m', ''), lead('n', null)], [])).toEqual([]);
  });

  it('ignores non-lead nodes in the crew', () => {
    const member = {
      id: 'x',
      type: 'tamtree.llm_chat',
      kind: 'ai_root' as const,
      params: { agent_id: 'gone' },
    };
    expect(crewLeadAgentLint('crew', [member, SUBTILE()], ['ag-1'])).toEqual([]);
  });

  it('compares ids case-insensitively', () => {
    expect(crewLeadAgentLint('crew', [lead('l', 'AG-1')], ['ag-1'])).toEqual([]);
  });

  it('says nothing until the catalog has loaded', () => {
    expect(crewLeadAgentLint('crew', [lead('l', 'gone')], null)).toEqual([]);
    expect(crewLeadAgentLint('crew', [lead('l', 'gone')], undefined)).toEqual([]);
    expect(crewLeadAgentLint('crew', [lead('l', 'gone')], [])).toHaveLength(1);
  });

  it('a pipeline is out of scope — agentReferenceLint owns it, and warns', () => {
    expect(crewLeadAgentLint('pipeline', [lead('l', 'gone')], [])).toEqual([]);
  });
});

/* CW-MC 1.4. Unlike every other rule here this one has no `graph.py` twin: it
   needs the workspace catalogs, which the kernel cannot reach, and it must not
   be fatal, which `validate_flow` cannot express (it raises on any issue). */
describe('memberCapabilityLint (dangling member references)', () => {
  const CATALOGS = {
    toolIds: ['t-alpha', 't-beta'],
    skillIds: ['sv-1'],
    personaIds: ['pe-1'],
    policyIds: ['po-1'],
    agentIds: ['ag-1'],
  };

  it('is clean when every reference resolves', () => {
    const members = [{ name: 'Researcher', tool_ids: ['t-alpha'], skills: ['sv-1'] }];
    expect(memberCapabilityLint('lead', members, CATALOGS)).toEqual([]);
  });

  it('warns — never errors — on a tool id the catalog no longer has', () => {
    const members = [{ name: 'Researcher', tool_ids: ['gone'] }];
    const issues = memberCapabilityLint('lead', members, CATALOGS);
    expect(issues).toEqual([
      { nodeId: 'lead', message: MEMBER_LINT_COPY.tool('Researcher'), severity: 'warning' },
    ]);
    expect(blockingLint(issues)).toEqual([]);
  });

  it('ERRORS on a member based on an agent that is no longer published', () => {
    // The one dangling reference the runtime cannot degrade past:
    // `_resolve_member_agents` raises rather than running with less, so the
    // flow cannot run at all and this must gate Publish, unlike its siblings.
    const members = [{ name: 'Billing', agent_id: 'ag-gone' }];
    const issues = memberCapabilityLint('lead', members, CATALOGS);
    expect(issues).toEqual([{ nodeId: 'lead', message: MEMBER_LINT_COPY.agent('Billing') }]);
    expect(blockingLint(issues)).toEqual(issues);
  });

  it('is clean when the based-on agent is published', () => {
    expect(memberCapabilityLint('lead', [{ name: 'B', agent_id: 'ag-1' }], CATALOGS)).toEqual([]);
  });

  it('does not check the based-on agent until the catalog has loaded', () => {
    const members = [{ name: 'B', agent_id: 'ag-gone' }];
    expect(memberCapabilityLint('lead', members, { ...CATALOGS, agentIds: null })).toEqual([]);
    // ...and an omitted catalog means the same as an unloaded one.
    expect(memberCapabilityLint('lead', members, { ...CATALOGS, agentIds: undefined })).toEqual([]);
  });

  it('warns on a dangling skill id', () => {
    const issues = memberCapabilityLint('lead', [{ name: 'Writer', skills: ['gone'] }], CATALOGS);
    expect(issues).toEqual([
      { nodeId: 'lead', message: MEMBER_LINT_COPY.skill('Writer'), severity: 'warning' },
    ]);
  });

  it('anchors to the lead node, since members are its params', () => {
    const issues = memberCapabilityLint('agent_7', [{ name: 'X', tool_ids: ['gone'] }], CATALOGS);
    expect(issues[0].nodeId).toBe('agent_7');
  });

  it('reports one issue per member per facet, not one per dead id', () => {
    const members = [{ name: 'Researcher', tool_ids: ['gone', 'also-gone', 't-alpha'] }];
    expect(memberCapabilityLint('lead', members, CATALOGS)).toHaveLength(1);
  });

  it('names an unnamed member by position', () => {
    const issues = memberCapabilityLint('lead', [{ name: '  ' }, { tool_ids: ['gone'] }], CATALOGS);
    expect(issues[0].message).toBe(MEMBER_LINT_COPY.tool('Member 2'));
  });

  /* An unfetched catalog is indistinguishable from an empty one once it is just
     an id list, so linting before it loads would flag every member on every
     page load. */
  it('says nothing while a catalog is still loading', () => {
    const members = [{ name: 'Researcher', tool_ids: ['gone'], skills: ['gone'] }];
    expect(memberCapabilityLint('lead', members, { toolIds: null, skillIds: null })).toEqual([]);
    const toolsOnly = memberCapabilityLint('lead', members, {
      toolIds: CATALOGS.toolIds,
      skillIds: null,
    });
    expect(toolsOnly).toHaveLength(1);
    expect(toolsOnly[0].message).toBe(MEMBER_LINT_COPY.tool('Researcher'));
  });

  it('matches ids case-insensitively, like the resolver', () => {
    expect(memberCapabilityLint('lead', [{ name: 'R', tool_ids: ['T-ALPHA'] }], CATALOGS)).toEqual(
      [],
    );
  });

  it('ignores legacy tools dicts — they carry their own spec, not a reference', () => {
    const members = [{ name: 'Legacy', tools: [{ id: 'gone', type: 'http' }] }];
    expect(memberCapabilityLint('lead', members, CATALOGS)).toEqual([]);
  });

  it('warns on a dangling persona reference', () => {
    const issues = memberCapabilityLint('lead', [{ name: 'Writer', persona_id: 'gone' }], CATALOGS);
    expect(issues).toEqual([
      { nodeId: 'lead', message: MEMBER_LINT_COPY.persona('Writer'), severity: 'warning' },
    ]);
  });

  it('warns on a dangling policy reference', () => {
    const issues = memberCapabilityLint(
      'lead',
      [{ name: 'Writer', policy_ids: ['gone'] }],
      CATALOGS,
    );
    expect(issues).toEqual([
      { nodeId: 'lead', message: MEMBER_LINT_COPY.policy('Writer'), severity: 'warning' },
    ]);
  });

  it('is clean when persona and policies resolve', () => {
    const members = [{ name: 'Writer', persona_id: 'pe-1', policy_ids: ['po-1'] }];
    expect(memberCapabilityLint('lead', members, CATALOGS)).toEqual([]);
  });

  it('says nothing about a member with no persona at all', () => {
    expect(memberCapabilityLint('lead', [{ name: 'W', persona_id: '' }], CATALOGS)).toEqual([]);
  });

  /* An older caller that predates the persona/policy facets omits those keys
     entirely; omitted must mean "do not check", exactly like `null`. */
  it('skips facets the caller did not supply a catalog for', () => {
    const members = [{ name: 'W', persona_id: 'gone', policy_ids: ['gone'] }];
    const issues = memberCapabilityLint('lead', members, {
      toolIds: ['t-alpha'],
      skillIds: ['sv-1'],
    });
    expect(issues).toEqual([]);
  });

  it('says nothing without a lead, or for a malformed member', () => {
    expect(memberCapabilityLint(null, [{ tool_ids: ['gone'] }], CATALOGS)).toEqual([]);
    const junk = ['junk', null] as unknown as MemberRecord[];
    expect(memberCapabilityLint('lead', junk, CATALOGS)).toEqual([]);
  });
});

describe('blockingLint', () => {
  it('keeps issues with no severity (every crew topology rule) and drops warnings', () => {
    const issues = [
      { nodeId: null, message: CREW_LINT_COPY.noLead },
      { nodeId: 'lead', message: 'x', severity: 'warning' as const },
      { nodeId: 'lead', message: 'y', severity: 'error' as const },
    ];
    expect(blockingLint(issues).map((issue) => issue.message)).toEqual([
      CREW_LINT_COPY.noLead,
      'y',
    ]);
  });
});

describe('variableLint', () => {
  const setVar = (id: string, assignments: Record<string, unknown>): LintNode => ({
    id,
    type: 'tamtree.set_variable',
    kind: 'action',
    params: { assignments },
  });
  const reader = (id: string, text: string): LintNode => ({
    id,
    type: 'tamtree.set',
    kind: 'action',
    params: { fields: { note: text } },
  });

  it('says nothing about a flow that never asked for variables', () => {
    expect(variableLint(undefined, [reader('a', 'plain text')])).toEqual([]);
    expect(variableLint([], [reader('a', 'plain text')])).toEqual([]);
  });

  it('warns on a read of something undeclared, naming the step', () => {
    const issues = variableLint(
      [{ name: 'draft_ready', type: 'string', default: 'NO' }],
      [reader('note', "{{ $vars['draft_redy'] }}")],
    );
    expect(issues).toEqual([
      {
        nodeId: 'note',
        message: VARIABLE_LINT_COPY.unknownRead('draft_redy'),
        severity: 'warning',
      },
    ]);
  });

  it('is a warning, never a blocker — renaming a variable must stay saveable', () => {
    const issues = variableLint(
      [{ name: 'renamed', type: 'string', default: 'x' }],
      [reader('note', "{{ $vars['old_name'] }}")],
    );
    expect(blockingLint(issues)).toEqual([]);
  });

  it('accepts a declared read, in either quote style, at any depth', () => {
    const issues = variableLint(
      [{ name: 'flag', type: 'string', default: 'NO' }],
      [
        {
          id: 'deep',
          type: 'tamtree.set',
          kind: 'action',
          params: { fields: { a: "{{ $vars['flag'] }}", b: ['{{ $vars["flag"] }}'] } },
        },
      ],
    );
    expect(issues).toEqual([]);
  });

  it('warns once per step for a name read twice', () => {
    const issues = variableLint(
      [],
      [
        setVar('w', { flag: 'x' }), // makes the flow variable-aware
        reader('note', "{{ $vars['ghost'] }} and again {{ $vars['ghost'] }}"),
      ],
    );
    const reads = issues.filter((issue) => issue.nodeId === 'note');
    expect(reads).toHaveLength(1);
  });

  it('warns about a declared variable nothing sets and nothing seeds', () => {
    const issues = variableLint([{ name: 'orphan', type: 'string', default: null }], []);
    expect(issues).toEqual([
      { nodeId: null, message: VARIABLE_LINT_COPY.neverWritten('orphan'), severity: 'warning' },
    ]);
  });

  it('says nothing when the variable has a starting value, or something writes it', () => {
    expect(variableLint([{ name: 'seeded', type: 'string', default: 'NO' }], [])).toEqual([]);
    expect(
      variableLint(
        [{ name: 'written', type: 'string', default: null }],
        [setVar('w', { written: 'YES' })],
      ),
    ).toEqual([]);
  });

  it('errors on a write to something undeclared, chipping the writer', () => {
    const issues = variableLint([], [setVar('w', { test_var: 'YES' })]);
    expect(issues).toEqual([
      { nodeId: 'w', message: VARIABLE_LINT_COPY.undeclaredWrite('test_var', []) },
    ]);
    // No `severity` means error (the field's own doc), and an error blocks.
    expect(issues[0].severity).toBeUndefined();
    expect(blockingLint(issues)).toEqual(issues);
  });

  it('reaches a flow that declares nothing at all — the reported case', () => {
    // The early return asks whether the flow ever *asked* for variables, and a
    // writer counts even with an empty declared list. Without that, the flow
    // this rule exists for (no variables, one Set Variable step) would be the
    // one flow it never looked at.
    expect(variableLint(undefined, [setVar('w', { test_var: 'YES' })])).toHaveLength(1);
  });

  it('names the declared set in the sentence, sorted, and says so when empty', () => {
    expect(VARIABLE_LINT_COPY.undeclaredWrite('x', [])).toContain('(declared: none yet)');
    expect(VARIABLE_LINT_COPY.undeclaredWrite('x', ['beta', 'alpha'])).toContain(
      '(declared: alpha, beta)',
    );
  });

  it('says exactly what graph.py says — parity is by convention, so pin it', () => {
    /* `_check_variables` (graph.py), with `{name!r}` rendered: `VariableSpec`
       constrains a name to an identifier, so the Python repr is only ever
       single-quoted and there is no input on which the two can diverge. */
    expect(VARIABLE_LINT_COPY.undeclaredWrite('test_var', [])).toBe(
      "variable 'test_var' is not declared on this flow (declared: none yet)" +
        " — add it in the flow's variables",
    );
    expect(VARIABLE_LINT_COPY.undeclaredWrite('b', ['a'])).toBe(
      "variable 'b' is not declared on this flow (declared: a) — add it in the flow's variables",
    );
  });

  it('chips the write, not the read, when one step does both', () => {
    // `lintByNode` keeps the first issue per node, and the error is the one
    // that blocks the save — so it has to come first.
    const issues = variableLint(
      [],
      [
        {
          id: 'w',
          type: 'tamtree.set_variable',
          kind: 'action',
          params: { assignments: { out: "{{ $vars['ghost'] }}" } },
        },
      ],
    );
    expect(issues.map((issue) => issue.severity)).toEqual([undefined, 'warning']);
  });

  it('says nothing about a declared write', () => {
    expect(
      variableLint([{ name: 'test_var', type: 'string', default: 'x' }], [setVar('w', { test_var: 'YES' })]),
    ).toEqual([]);
  });
});

describe('loopLint (Loop)', () => {
  function loop(id: string, params: Record<string, unknown>): LintNode {
    return { id, type: 'tamtree.loop', kind: 'action', params: { flow_id: 'flow-body', ...params } };
  }

  it('says nothing about a flow with no loop in it', () => {
    expect(loopLint([n('a', 'tamtree.set', 'action')], 'flow-1')).toEqual([]);
  });

  it('warns when skipped failures have nowhere to be reported', () => {
    const issues = loopLint(
      [loop('lp', { mode: 'for_each', on_item_error: 'skip' })],
      'flow-1',
    );
    expect(issues.map((i) => i.message)).toEqual([LOOP_LINT_COPY.unwatchedFailures]);
  });

  it('stays quiet when either failed or status is wired somewhere', () => {
    const node = loop('lp', { mode: 'for_each', on_item_error: 'skip' });
    expect(loopLint([node], 'flow-1', undefined, new Set(['lp']))).toEqual([]);
  });

  it('says nothing about skipping when the loop stops on a failure instead', () => {
    expect(loopLint([loop('lp', { mode: 'for_each' })], 'flow-1')).toEqual([]);
  });

  it('accepts a while-condition that reads the pass or the run', () => {
    expect(
      loopLint([loop('lp', { mode: 'while', condition: "{{ $json['done'] != 'YES' }}" })], 'flow-1'),
    ).toEqual([]);
    expect(
      loopLint([loop('lp', { mode: 'while', condition: "{{ $vars['rounds'] > 0 }}" })], 'flow-1'),
    ).toEqual([]);
  });

  it('warns when a while-condition can never change between passes', () => {
    const issues = loopLint([loop('lp', { mode: 'while', condition: '{{ 1 == 1 }}' })], 'flow-1');
    expect(issues).toEqual([
      { nodeId: 'lp', message: LOOP_LINT_COPY.constantCondition, severity: 'warning' },
    ]);
    expect(blockingLint(issues)).toEqual([]);
  });

  it('leaves an empty condition to the server — one chip per mistake', () => {
    // `validate_flow` rejects a while with no condition outright, so warning
    // here too would double-report a defect the author already cannot save.
    expect(loopLint([loop('lp', { mode: 'while', condition: '  ' })], 'flow-1')).toEqual([]);
  });

  it('ignores the condition of a for_each loop, which never reads one', () => {
    expect(loopLint([loop('lp', { mode: 'for_each', condition: '{{ 1 }}' })], 'flow-1')).toEqual([]);
  });

  it('warns when a loop runs the flow it lives in', () => {
    const issues = loopLint([loop('lp', { flow_id: 'flow-1' })], 'flow-1');
    expect(issues).toEqual([
      { nodeId: 'lp', message: LOOP_LINT_COPY.selfReference, severity: 'warning' },
    ]);
    // Case-insensitively, the way every other reference rule compares ids.
    expect(loopLint([loop('lp', { flow_id: 'FLOW-1' })], 'flow-1')).toHaveLength(1);
  });

  it('says nothing about self-reference on an unsaved draft', () => {
    expect(loopLint([loop('lp', { flow_id: 'flow-1' })], null)).toEqual([]);
  });
});

describe('ifBranchLint', () => {
  const IF = (id = 'if') => n(id, 'tamtree.if', 'action');
  const edge = (source: string, sourceHandle: string) => ({ source, sourceHandle });

  it('says nothing about a flow with no If in it', () => {
    expect(ifBranchLint([n('a', 'tamtree.set', 'action')], [])).toEqual([]);
  });

  it('warns on both branches when neither is wired', () => {
    const issues = ifBranchLint([IF()], []);
    expect(issues).toEqual([
      { nodeId: 'if', message: IF_LINT_COPY.unusedBranch('true'), severity: 'warning' },
      { nodeId: 'if', message: IF_LINT_COPY.unusedBranch('false'), severity: 'warning' },
    ]);
  });

  it('warns only on the branch click-add left orphaned', () => {
    const issues = ifBranchLint([IF()], [edge('if', 'out-true')]);
    expect(issues).toEqual([
      { nodeId: 'if', message: IF_LINT_COPY.unusedBranch('false'), severity: 'warning' },
    ]);
  });

  it('says nothing once both branches are wired', () => {
    expect(
      ifBranchLint([IF()], [edge('if', 'out-true'), edge('if', 'out-false')]),
    ).toEqual([]);
  });

  it('accepts an unprefixed handle, for callers off a FlowDefinition', () => {
    expect(ifBranchLint([IF()], [edge('if', 'true'), edge('if', 'false')])).toEqual([]);
  });

  it('ignores edges leaving other nodes and other handles', () => {
    const issues = ifBranchLint(
      [IF()],
      [edge('other', 'out-true'), edge('if', 'out-main'), edge('if', 'out-false')],
    );
    expect(issues).toEqual([
      { nodeId: 'if', message: IF_LINT_COPY.unusedBranch('true'), severity: 'warning' },
    ]);
  });

  /* Multi-output step references: a wire stopped being the only way to consume
     a branch, so "goes nowhere" had to stop being decided on edges alone. */
  describe('a branch consumed by expression is not unused', () => {
    const reader = (value: string): LintNode => ({
      id: 'set',
      type: 'tamtree.set',
      kind: 'action',
      params: { fields: { note: value } },
    });

    it('says nothing about a branch a reference reads, even with no wire at all', () => {
      const issues = ifBranchLint(
        [IF(), reader('{{ $node("if", "false").json["x"] }}')],
        [edge('if', 'out-true')],
      );
      expect(issues).toEqual([]);
    });

    it('still warns about the branch nothing reaches either way', () => {
      const issues = ifBranchLint([IF(), reader('{{ $node("if", "true").json["x"] }}')], []);
      expect(issues).toEqual([
        { nodeId: 'if', message: IF_LINT_COPY.unusedBranch('false'), severity: 'warning' },
      ]);
    });

    it('reads a reference nested inside a param, and a single-quoted one', () => {
      const issues = ifBranchLint(
        [
          IF(),
          {
            id: 'code',
            type: 'tamtree.code',
            kind: 'action',
            params: {
              input_data: [
                { key: 'a', value: '{{ $node("if", "true").json["x"] }}' },
                { key: 'b', value: "{{ $node('if', 'false').json['y'] }}" },
              ],
            },
          },
        ],
        [],
      );
      expect(issues).toEqual([]);
    });

    it('is not fooled by a reference to another step, or a portless one', () => {
      const issues = ifBranchLint(
        [IF(), reader('{{ $node("other", "true").json["x"] }} {{ $node("if").json["y"] }}')],
        [],
      );
      expect(issues).toEqual([
        { nodeId: 'if', message: IF_LINT_COPY.unusedBranch('true'), severity: 'warning' },
        { nodeId: 'if', message: IF_LINT_COPY.unusedBranch('false'), severity: 'warning' },
      ]);
    });
  });
});

describe('codeInputLint (duplicate Input Data names)', () => {
  const code = (id: string, rows: { key: string; value: string }[]): LintNode => ({
    id,
    type: 'tamtree.code',
    kind: 'action',
    params: { input_data: rows },
  });

  it('says nothing when every row has its own name', () => {
    expect(
      codeInputLint([
        code('code_3', [
          { key: 'full_data', value: '{{ $node("if_1", "true").json }}' },
          { key: 'text', value: '{{ $node("if_1", "true").json["text"] }}' },
        ]),
      ]),
    ).toEqual([]);
  });

  it('errors on two rows sharing a name — the reported flow', () => {
    expect(
      codeInputLint([
        code('code_3', [
          { key: 'text', value: '{{ $node("if_1", "true").json["text"] }}' },
          { key: 'text', value: '{{ $node("code_2").json["text"] }}' },
        ]),
      ]),
    ).toEqual([{ nodeId: 'code_3', message: CODE_INPUT_LINT_COPY.duplicateName('text') }]);
  });

  it('is an error, not a warning — the run refuses this outright', () => {
    const issues = codeInputLint([
      code('code_3', [
        { key: 'text', value: 'a' },
        { key: 'text', value: 'b' },
      ]),
    ]);
    expect(issues[0].severity).toBeUndefined(); // absent means error (see FlowLintIssue)
    expect(blockingLint(issues)).toHaveLength(1);
  });

  it('says one thing per duplicated name, not one per extra row', () => {
    expect(
      codeInputLint([
        code('code_3', [
          { key: 'text', value: 'a' },
          { key: 'text', value: 'b' },
          { key: 'text', value: 'c' },
        ]),
      ]),
    ).toHaveLength(1);
  });

  it('reports each duplicated name separately', () => {
    expect(
      codeInputLint([
        code('code_3', [
          { key: 'text', value: 'a' },
          { key: 'rating', value: 'b' },
          { key: 'text', value: 'c' },
          { key: 'rating', value: 'd' },
        ]),
      ]).map((issue) => issue.message),
    ).toEqual([
      CODE_INPUT_LINT_COPY.duplicateName('text'),
      CODE_INPUT_LINT_COPY.duplicateName('rating'),
    ]);
  });

  it('does not collide two half-typed rows with no name yet', () => {
    expect(
      codeInputLint([
        code('code_3', [
          { key: '', value: 'a' },
          { key: '  ', value: 'b' },
        ]),
      ]),
    ).toEqual([]);
  });

  it('ignores a node that carries no Input Data, and every other node type', () => {
    expect(codeInputLint([code('code_1', [])])).toEqual([]);
    expect(
      codeInputLint([
        {
          id: 'set_1',
          type: 'tamtree.set',
          kind: 'action',
          params: { input_data: [{ key: 'x', value: 'a' }, { key: 'x', value: 'b' }] },
        },
      ]),
    ).toEqual([]);
  });
});

describe('portReferenceLint (multi-output step references)', () => {
  const withPorts = (id: string, outputs: string[] | undefined, params = {}): LintNode => ({
    id,
    type: 'tamtree.if',
    kind: 'action',
    params,
    outputs,
  });
  const reads = (value: string): LintNode => ({
    id: 'set',
    type: 'tamtree.set',
    kind: 'action',
    params: { fields: { note: value } },
    outputs: ['main'],
  });

  it('says nothing about a flow with no references in it', () => {
    expect(portReferenceLint([withPorts('if_1', ['true', 'false'])])).toEqual([]);
  });

  it('says nothing about a reference to a port the step declares', () => {
    expect(
      portReferenceLint([
        withPorts('if_1', ['true', 'false']),
        reads('{{ $node("if_1", "true").json["x"] }}'),
      ]),
    ).toEqual([]);
  });

  it('warns on a port the step does not have, naming the ones it does', () => {
    expect(
      portReferenceLint([
        withPorts('if_1', ['true', 'false']),
        reads('{{ $node("if_1", "maybe").json["x"] }}'),
      ]),
    ).toEqual([
      {
        nodeId: 'set',
        message: PORT_LINT_COPY.unknownPort('if_1', 'maybe', ['true', 'false']),
        severity: 'warning',
      },
    ]);
  });

  it('warns on a bare reference to a step that has no main output', () => {
    // The reported failure, said early: `$node("if_1")` used to resolve to
    // nothing in silence, and the engine now raises on it at run time.
    expect(
      portReferenceLint([
        withPorts('if_1', ['true', 'false']),
        reads('{{ $node("if_1").json["x"] }}'),
      ]),
    ).toEqual([
      {
        nodeId: 'set',
        message: PORT_LINT_COPY.missingMain('if_1', ['true', 'false']),
        severity: 'warning',
      },
    ]);
  });

  it('says nothing about a bare reference to an ordinary step', () => {
    expect(
      portReferenceLint([withPorts('http', ['main']), reads('{{ $node("http").json["x"] }}')]),
    ).toEqual([]);
  });

  it('stays silent when the target step is not in this flow', () => {
    // A reference to a step that is not here is the server's unknown-node
    // issue; a second chip saying something different would be noise.
    expect(portReferenceLint([reads('{{ $node("ghost", "true").json["x"] }}')])).toEqual([]);
  });

  it('stays silent when the manifest has not arrived', () => {
    // "We don't know this step's ports" must not render as "it has no such
    // port" — the chip would be wrong for as long as the fetch is in flight.
    expect(
      portReferenceLint([
        withPorts('if_1', undefined),
        reads('{{ $node("if_1", "maybe").json["x"] }}'),
      ]),
    ).toEqual([]);
  });

  it('chips a repeated reference once, not once per mention', () => {
    const twice = reads(
      '{{ $node("if_1", "maybe").json["x"] }} and {{ $node("if_1", "maybe").json["y"] }}',
    );
    expect(portReferenceLint([withPorts('if_1', ['true', 'false']), twice])).toHaveLength(1);
  });

  it('is a warning, so it never blocks a save mid-rewire', () => {
    // The read/write asymmetry: a write that means nothing is refused, a
    // read must stay saveable while the flow is half-rewired.
    const issues = portReferenceLint([
      withPorts('if_1', ['true', 'false']),
      reads('{{ $node("if_1", "maybe").json["x"] }}'),
    ]);
    expect(blockingLint(issues)).toEqual([]);
  });
});

describe('respondLint (Respond to Webhook)', () => {
  function respond(id: string): LintNode {
    return { id, type: 'tamtree.respond_to_webhook', kind: 'action', params: {} };
  }
  function hook(respond?: string): LintNode {
    return {
      id: 'hook',
      type: 'tamtree.webhook_trigger',
      kind: 'trigger',
      params: { path: 'abc', ...(respond === undefined ? {} : { respond }) },
    };
  }

  it('says nothing about a flow with no respond step in it', () => {
    expect(respondLint([hook('immediately'), n('a', 'tamtree.set', 'action')])).toEqual([]);
  });

  it('accepts a respond step behind a trigger that waits for the flow', () => {
    expect(respondLint([hook('when_finished'), respond('r')])).toEqual([]);
  });

  it('warns when there is no webhook trigger to answer', () => {
    const issues = respondLint([TRIGGER(), respond('r')]);
    expect(issues).toEqual([
      { nodeId: 'r', message: RESPOND_LINT_COPY.noWebhook, severity: 'warning' },
    ]);
    expect(blockingLint(issues)).toEqual([]);
  });

  it('warns when the trigger has already answered its caller', () => {
    const issues = respondLint([hook('immediately'), respond('r')]);
    expect(issues).toEqual([
      { nodeId: 'r', message: RESPOND_LINT_COPY.respondsRightAway, severity: 'warning' },
    ]);
    expect(blockingLint(issues)).toEqual([]);
  });

  it('treats an unset Respond as answering right away, like the ingress does', () => {
    // `config.get("respond") or "immediately"` — a definition saved before the
    // param existed carries no value, and the caller still gets its 202.
    expect(respondLint([hook(), respond('r')])).toEqual([
      { nodeId: 'r', message: RESPOND_LINT_COPY.respondsRightAway, severity: 'warning' },
    ]);
  });

  it('chips every respond step, since each one is separately dead', () => {
    expect(respondLint([hook('immediately'), respond('r1'), respond('r2')])).toHaveLength(2);
  });
});

describe('requiredParamLint (a required param left blank)', () => {
  /* A Code step: `code` is required, `language` is not. */
  const CODE = (params: Record<string, unknown>): LintNode => ({
    id: 'code_1',
    type: 'tamtree.code',
    kind: 'action',
    params,
    requiredParams: [{ name: 'code', label: 'Code' }],
  });

  it('chips a blank required param as a warning, never an error', () => {
    const issues = requiredParamLint([CODE({ code: '' })]);
    expect(issues).toEqual([
      {
        nodeId: 'code_1',
        message: REQUIRED_PARAM_LINT_COPY.empty('Code'),
        severity: 'warning',
      },
    ]);
    /* The whole point: a half-built step must stay publishable. */
    expect(blockingLint(issues)).toEqual([]);
  });

  it('treats unset, whitespace and an empty list as blank', () => {
    expect(requiredParamLint([CODE({})])).toHaveLength(1);
    expect(requiredParamLint([CODE({ code: null })])).toHaveLength(1);
    expect(requiredParamLint([CODE({ code: '   \n\t' })])).toHaveLength(1);
    expect(requiredParamLint([CODE({ code: [] })])).toHaveLength(1);
  });

  it('treats 0 and false as values, not blanks', () => {
    expect(requiredParamLint([CODE({ code: 0 })])).toEqual([]);
    expect(requiredParamLint([CODE({ code: false })])).toEqual([]);
  });

  it('says nothing about a param that is filled in', () => {
    expect(requiredParamLint([CODE({ code: 'items = []' })])).toEqual([]);
  });

  it('says nothing about params the manifest does not require', () => {
    /* `requiredParams` is the already-filtered list, so a node that declares
       none is silent however empty its params are. */
    expect(
      requiredParamLint([{ id: 'a', type: 'tamtree.set', kind: 'action', params: { value: '' } }]),
    ).toEqual([]);
  });

  it('leaves a node whose manifest never loaded to the server', () => {
    expect(
      requiredParamLint([
        { id: 'a', type: 'acme.unknown', kind: undefined, params: {}, requiredParams: [{ name: 'x', label: 'X' }] },
      ]),
    ).toEqual([]);
  });

  it('reports each blank required param on a node with several', () => {
    const issues = requiredParamLint([
      {
        id: 'http_1',
        type: 'tamtree.http',
        kind: 'action',
        params: { url: '', method: 'GET' },
        requiredParams: [
          { name: 'url', label: 'URL' },
          { name: 'method', label: 'Method' },
        ],
      },
    ]);
    expect(issues.map((issue) => issue.message)).toEqual([REQUIRED_PARAM_LINT_COPY.empty('URL')]);
  });
});

describe('crew lead limits', () => {
  const lead = (params: Record<string, unknown>) => ({
    id: 'lead',
    type: 'tamtree.agent',
    kind: 'ai_root' as const,
    params,
  });

  it('accepts the defaults and empty boxes', () => {
    expect(crewLeadLimitProblems({})).toEqual({});
    expect(crewLeadLimitProblems({ max_iterations: 40, max_cost_usd: '', human_input_timeout_s: 60 })).toEqual({});
  });

  it('refuses what the engine refuses at load', () => {
    expect(Object.keys(crewLeadLimitProblems({ max_iterations: -1 }))).toEqual(['max_iterations']);
    expect(Object.keys(crewLeadLimitProblems({ max_iterations: 2.5 }))).toEqual(['max_iterations']);
    expect(Object.keys(crewLeadLimitProblems({ max_cost_usd: 0 }))).toEqual(['max_cost_usd']);
    expect(Object.keys(crewLeadLimitProblems({ human_input_timeout_s: 0 }))).toEqual([
      'human_input_timeout_s',
    ]);
  });

  it('raises a blocking issue per bad limit on the lead only', () => {
    const issues = crewLeadLimitLint([
      lead({ max_iterations: 0, max_cost_usd: -2 }),
      { id: 'step', type: 'tamtree.set', kind: 'action', params: { max_iterations: 0 } },
    ]);
    expect(issues.map((issue) => issue.nodeId)).toEqual(['lead', 'lead']);
    expect(issues.every((issue) => issue.severity === undefined)).toBe(true);
  });
});

describe('crewAgentLint', () => {
  const lead = (params: Record<string, unknown>) => ({
    id: 'lead',
    type: 'tamtree.agent',
    kind: 'ai_root' as const,
    params,
  });

  it('passes a crew whose lead and members all name an agent', () => {
    expect(
      crewAgentLint('crew', [lead({ agent_id: 'a-1', members: [{ name: 'R', agent_id: 'a-2' }] })]),
    ).toEqual([]);
  });

  it('chips a lead with no agent as an error', () => {
    expect(crewAgentLint('crew', [lead({ agent_id: ' ' })])).toEqual([
      { nodeId: 'lead', message: CREW_AGENT_LINT_COPY.lead },
    ]);
  });

  it("anchors each agent-less member to its own tile, in graph.py's words", () => {
    const members = [
      { name: 'Researcher', agent_id: 'a-2' },
      { name: 'Writer', instructions: 'Write.' },
      { instructions: 'No name.' },
    ];
    expect(crewAgentLint('crew', [lead({ agent_id: 'a-1', members })])).toEqual([
      { nodeId: 'member:lead:1', message: 'Writer needs an agent — pick one or create one' },
      { nodeId: 'member:lead:2', message: 'Member 3 needs an agent — pick one or create one' },
    ]);
  });

  it('says nothing about a pipeline', () => {
    expect(crewAgentLint('pipeline', [lead({})])).toEqual([]);
  });
});

describe('scheduleTriggerProblems', () => {
  it('accepts a blank cron, real crons, macros and a blank zone', () => {
    expect(scheduleTriggerProblems({})).toEqual({});
    expect(scheduleTriggerProblems({ cron: '', timezone: '' })).toEqual({});
    expect(scheduleTriggerProblems({ cron: '0 9 * * 1-5', timezone: 'Europe/Berlin' })).toEqual({});
    expect(scheduleTriggerProblems({ cron: '*/15 0-23 1,15 JAN-DEC MON-FRI' })).toEqual({});
    expect(scheduleTriggerProblems({ cron: 'CRON_TZ=Asia/Colombo 30 8 * * 0' })).toEqual({});
    expect(scheduleTriggerProblems({ cron: '@every 1h' })).toEqual({});
  });

  it('names what Temporal would refuse', () => {
    expect(scheduleTriggerProblems({ cron: 'ddddd' }).cron).toMatch(/five fields .* has 1/);
    expect(scheduleTriggerProblems({ cron: '0 9 * * 1-5 extra stuff here' }).cron).toMatch(/has 8/);
    expect(scheduleTriggerProblems({ cron: '0 9 * * $' }).cron).toMatch(/“\$” can’t go/);
    expect(scheduleTriggerProblems({ cron: '61 * * * *' }).cron).toMatch(/minute field takes 0–59/);
    expect(scheduleTriggerProblems({ cron: '0 9 0 * *' }).cron).toMatch(/day-of-month/);
    expect(scheduleTriggerProblems({ timezone: 'Mars/Olympus' }).timezone).toMatch(/isn’t a time zone/);
  });

  it('raises a blocking issue on schedule triggers only', () => {
    const issues = scheduleTriggerLint([
      { id: 'sched', type: 'tamtree.schedule_trigger', kind: 'trigger', params: { cron: 'ddddd' } },
      { id: 'step', type: 'tamtree.set', kind: 'action', params: { cron: 'ddddd' } },
    ]);
    expect(issues.map((issue) => issue.nodeId)).toEqual(['sched']);
    expect(issues[0].severity).toBeUndefined();
  });
});

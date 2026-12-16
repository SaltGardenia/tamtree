import { describe, expect, it } from 'vitest';

import {
  savedAsAgentPatch,
  agentFacetValue,
  clearBaseVersionPatch,
  stampBaseVersionPatch,
  builtinsOrigin,
  facetOrigin,
  patchRecord,
  withoutSkillPatch,
  withoutToolPatch,
  withSkillsPatch,
  withToolsPatch,
  attachPoliciesPatch,
  attachSkillsPatch,
  attachToolsPatch,
  clearPersonaPatch,
  memberFacetOrigin,
  noSkillsPatch,
  noToolsPatch,
  resetFacetPatch,
  hasLegacyTools,
  memberAgentId,
  memberPersonaId,
  memberPolicyIds,
  setAgentPatch,
  setPersonaPatch,
  togglePolicyPatch,
  hasUnreadableSkills,
  legacyToolIdsInCatalog,
  legacyToolsLostOnSwitch,
  memberSkillCount,
  memberSkillIds,
  memberToolCount,
  memberToolIds,
  switchToPickerTools,
  toggleSkillPatch,
  toggleToolPatch,
} from './member-capabilities';
import { applyMemberEdit, memberNodeId, type MemberRecord } from './members-projection';
import { DEFAULT_NODE_SETTINGS, type NodeInstance } from '../types';

const CATALOG = ['t-alpha', 't-beta', 't-gamma'];

function agentNode(members: unknown): NodeInstance {
  return {
    id: 'agent_1',
    type: 'tamtree.agent',
    type_version: 1,
    params: { agent_id: 'ag_42', members },
    position: [0, 0],
    settings: { ...DEFAULT_NODE_SETTINGS },
    credentials: {},
  };
}

/* The precedence rule is not a UI choice — it mirrors
   `harness.py::_resolve_member_tool_ids`, where a NON-EMPTY `tool_ids` wins and
   an empty one falls back to the legacy dicts. If these two ever disagree the
   canvas lies about what a run will bind. */
describe('precedence: tool_ids wins only when non-empty (mirrors the resolver)', () => {
  it('counts tool_ids when present', () => {
    expect(memberToolCount({ tool_ids: ['a', 'b'], tools: [{ id: 'x' }] })).toBe(2);
  });

  it('falls back to legacy dicts when tool_ids is empty', () => {
    expect(memberToolCount({ tool_ids: [], tools: [{ id: 'x' }, { id: 'y' }] })).toBe(2);
  });

  it('falls back to legacy dicts when tool_ids is absent', () => {
    expect(memberToolCount({ tools: [{ id: 'x' }] })).toBe(1);
  });

  it('is zero for a bare member', () => {
    expect(memberToolCount({ name: 'bare' })).toBe(0);
    expect(memberSkillCount({ name: 'bare' })).toBe(0);
  });

  it('counts skills directly', () => {
    expect(memberSkillCount({ skills: ['sv-1', 'sv-2'] })).toBe(2);
  });
});

describe('id readers ignore non-string junk', () => {
  it('drops non-strings rather than rendering them as picker rows', () => {
    expect(memberToolIds({ tool_ids: ['a', 7, null, 'b'] as unknown[] })).toEqual(['a', 'b']);
    expect(memberSkillIds({ skills: ['s', { x: 1 }] as unknown[] })).toEqual(['s']);
  });

  it('returns [] for a non-array', () => {
    expect(memberToolIds({ tool_ids: 'not-an-array' })).toEqual([]);
    expect(memberSkillIds({})).toEqual([]);
  });
});

describe('legacy detection', () => {
  it('flags a member whose tools are dicts with no tool_ids override', () => {
    expect(hasLegacyTools({ tools: [{ id: 't-alpha' }] })).toBe(true);
  });

  it('does not flag a member whose tool_ids override the dicts', () => {
    expect(hasLegacyTools({ tool_ids: ['t-alpha'], tools: [{ id: 't-beta' }] })).toBe(false);
  });

  it('does not flag a member with no tools at all', () => {
    expect(hasLegacyTools({ name: 'new' })).toBe(false);
    expect(hasLegacyTools({ tools: [] })).toBe(false);
  });

  it('flags skills that are not plain version-id strings', () => {
    expect(hasUnreadableSkills({ skills: ['sv-1', { name: 'inline' }] })).toBe(true);
    expect(hasUnreadableSkills({ skills: ['sv-1'] })).toBe(false);
    expect(hasUnreadableSkills({})).toBe(false);
  });
});

describe('toggle patches', () => {
  it('adds an unchecked tool, appending in authoring order', () => {
    expect(toggleToolPatch({ tool_ids: ['t-alpha'] }, 't-beta')).toEqual({
      tool_ids: ['t-alpha', 't-beta'],
    });
  });

  it('removes a checked tool', () => {
    expect(toggleToolPatch({ tool_ids: ['t-alpha', 't-beta'] }, 't-alpha')).toEqual({
      tool_ids: ['t-beta'],
    });
  });

  it('appends a whole picker commit in one patch, in the order picked', () => {
    // The picker stages several and commits them together; folding
    // `toggleToolPatch` over them would compute every patch from the same
    // pre-commit member and keep only the last.
    expect(attachToolsPatch({ tool_ids: ['t-alpha'] }, ['t-beta', 't-gamma'])).toEqual({
      tool_ids: ['t-alpha', 't-beta', 't-gamma'],
    });
  });

  it('never duplicates a tool the member already has', () => {
    expect(attachToolsPatch({ tool_ids: ['t-alpha'] }, ['t-alpha', 't-beta'])).toEqual({
      tool_ids: ['t-alpha', 't-beta'],
    });
  });

  it('starts the list for a member that has none', () => {
    expect(toggleToolPatch({ name: 'new' }, 't-alpha')).toEqual({ tool_ids: ['t-alpha'] });
  });

  it('toggles skills the same way', () => {
    expect(toggleSkillPatch({ skills: ['sv-1'] }, 'sv-2')).toEqual({ skills: ['sv-1', 'sv-2'] });
    expect(toggleSkillPatch({ skills: ['sv-1'] }, 'sv-1')).toEqual({ skills: [] });
  });

  it('never mutates the member it reads', () => {
    const member: MemberRecord = { tool_ids: ['t-alpha'] };
    toggleToolPatch(member, 't-beta');
    expect(member.tool_ids).toEqual(['t-alpha']);
  });
});

describe('switching a legacy member to picker-managed tools', () => {
  it('carries over the dict ids the catalog still has', () => {
    const member = { tools: [{ id: 't-alpha' }, { id: 't-gamma' }] };
    expect(switchToPickerTools(member, CATALOG)).toEqual({
      tool_ids: ['t-alpha', 't-gamma'],
      tools: [],
    });
  });

  /* Without clearing `tools`, unchecking the last picker tool would land on
     `tool_ids: []` — which the resolver reads as "use the legacy dicts", so the
     tools the user just removed would come back at run time. */
  it('clears the dicts so an empty picker means no tools', () => {
    const patch = switchToPickerTools({ tools: [{ id: 't-alpha' }] }, CATALOG);
    expect(patch.tools).toEqual([]);
    const emptied = { ...patch, ...toggleToolPatch(patch as MemberRecord, 't-alpha') };
    expect(memberToolCount(emptied)).toBe(0);
  });

  it('drops a dict whose tool is gone from the catalog, and counts the loss', () => {
    const member = { tools: [{ id: 't-alpha' }, { id: 't-deleted' }] };
    expect(switchToPickerTools(member, CATALOG).tool_ids).toEqual(['t-alpha']);
    expect(legacyToolsLostOnSwitch(member, CATALOG)).toBe(1);
  });

  it('drops a dict with no id at all', () => {
    const member = { tools: [{ type: 'http', url: 'https://x' }, { id: 't-beta' }] };
    expect(switchToPickerTools(member, CATALOG).tool_ids).toEqual(['t-beta']);
    expect(legacyToolsLostOnSwitch(member, CATALOG)).toBe(1);
  });

  /* The lesson, one layer up: the resolver canonicalizes ids, so an
     upper-cased id in hand-edited JSON must match rather than be "lost". */
  it('matches catalog ids case-insensitively and stores the canonical form', () => {
    const member = { tools: [{ id: 'T-ALPHA' }] };
    expect(legacyToolIdsInCatalog(member, CATALOG)).toEqual(['t-alpha']);
    expect(legacyToolsLostOnSwitch(member, CATALOG)).toBe(0);
  });

  it('collapses a duplicated id', () => {
    const member = { tools: [{ id: 't-alpha' }, { id: 't-alpha' }] };
    expect(legacyToolIdsInCatalog(member, CATALOG)).toEqual(['t-alpha']);
  });
});

/* A capability edit is committed through `applyMemberEdit` like every
   other member edit, so "exactly one member changed" holds by construction
   rather than by a second array-splicing implementation. */
describe('patches commit through applyMemberEdit and touch exactly one member', () => {
  it('changes only the edited member, by reference', () => {
    const others = [{ name: 'a' }, { name: 'c' }];
    const target: MemberRecord = { name: 'b', tool_ids: ['t-alpha'] };
    const agent = agentNode([others[0], target, others[1]]);

    const next = applyMemberEdit(
      agent,
      memberNodeId('agent_1', 1),
      toggleToolPatch(target, 't-beta'),
    );
    const members = next.params.members as MemberRecord[];

    expect(members[0]).toBe(others[0]);
    expect(members[2]).toBe(others[1]);
    expect(members[1]).not.toBe(target);
    expect(members[1].tool_ids).toEqual(['t-alpha', 't-beta']);
    expect(target.tool_ids).toEqual(['t-alpha']);
  });

  it('preserves unknown keys and their order through a toggle', () => {
    const member = { zeta: 1, name: 'keeps', tool_ids: ['t-alpha'], future_key: { x: 5 } };
    const next = applyMemberEdit(
      agentNode([member]),
      memberNodeId('agent_1', 0),
      toggleToolPatch(member, 't-beta'),
    );
    const out = (next.params.members as MemberRecord[])[0];
    expect(Object.keys(out)).toEqual(['zeta', 'name', 'tool_ids', 'future_key']);
    expect(out.future_key).toEqual({ x: 5 });
  });

  it('adds tool_ids at the end for a member that had none', () => {
    const member = { name: 'bare', description: 'd' };
    const next = applyMemberEdit(
      agentNode([member]),
      memberNodeId('agent_1', 0),
      toggleToolPatch(member, 't-alpha'),
    );
    const out = (next.params.members as MemberRecord[])[0];
    expect(Object.keys(out)).toEqual(['name', 'description', 'tool_ids']);
  });
});

// -- CW-MC 2.2/2.3: agent reference + prompt-slot facets ---------------------

describe('agent reference', () => {
  it('reads a set agent_id', () => {
    expect(memberAgentId({ agent_id: 'ag-1' })).toBe('ag-1');
  });

  it('treats absent, blank and non-string as no reference', () => {
    expect(memberAgentId({})).toBeNull();
    expect(memberAgentId({ agent_id: '   ' })).toBeNull();
    expect(memberAgentId({ agent_id: 42 })).toBeNull();
  });

  /* `applyMemberEdit` overlays keys, it cannot delete them, so clearing writes
     a blank the runtime reads as "no reference". */
  it('clears by writing a blank rather than dropping the key', () => {
    expect(setAgentPatch(null)).toEqual({ agent_id: '' });
    expect(setAgentPatch('ag-1')).toEqual({ agent_id: 'ag-1' });
    // Another agent's versions are another sequence: the stamps go.
    expect('override_base_versions' in setAgentPatch('ag-2')).toBe(true);
    const member: MemberRecord = { agent_id: 'ag-1', instructions: 'x', override_base_versions: { instructions: 3 } };
    expect({ ...member, ...setAgentPatch('ag-2') }.override_base_versions).toBeUndefined();
  });
});

describe('persona and policy slots', () => {
  it('reads the persona id, ignoring blanks', () => {
    expect(memberPersonaId({ persona_id: 'p-1' })).toBe('p-1');
    expect(memberPersonaId({ persona_id: '' })).toBeNull();
    expect(memberPersonaId({})).toBeNull();
  });

  /* Picking a persona clears the resolved `persona` content in the same
     patch. Leaving it behind would keep blocking inheritance and would be the
     value the runtime falls back on whenever the id stops resolving. */
  it('sets a persona and drops the inherited content with it', () => {
    expect(setPersonaPatch('p-1')).toEqual({ persona_id: 'p-1', persona: undefined });
  });

  /* "Its own voice" needs BOTH keys: a blank id alone leaves `persona` holding
     whatever `_resolve_member_agents` copied from the base agent, so the member
     would go on speaking in the agent's voice while the panel showed none. */
  it('refusing a persona writes the deliberate blank that stops inheritance', () => {
    expect(clearPersonaPatch()).toEqual({ persona_id: '', persona: '' });
  });

  it('toggles policies, preserving authored order', () => {
    expect(togglePolicyPatch({ policy_ids: ['a'] }, 'b')).toEqual({ policy_ids: ['a', 'b'] });
    expect(togglePolicyPatch({ policy_ids: ['a', 'b'] }, 'a')).toEqual({ policy_ids: ['b'] });
    expect(togglePolicyPatch({}, 'a')).toEqual({ policy_ids: ['a'] });
  });

  it('ignores non-string policy ids', () => {
    expect(memberPolicyIds({ policy_ids: ['a', 7, null] as unknown[] })).toEqual(['a']);
  });
});

/* Every expectation below is `harness.py::_resolve_member_agents` read
   back: it copies a field from the referenced agent only when the key is
   ABSENT from the member (`model_fields_set`, not truthiness). If these
   disagree, the panel's chips describe a run that does not happen. */
describe('inheritance from the base agent', () => {
  it('has no opinion about a member that references no agent', () => {
    expect(memberFacetOrigin({ name: 'solo' }, 'instructions')).toBe('standalone');
    expect(memberFacetOrigin({ instructions: 'hi' }, 'instructions')).toBe('standalone');
    expect(memberFacetOrigin({ agent_id: '' }, 'model')).toBe('standalone');
  });

  it('reads presence, not truthiness — a deliberate blank is an override', () => {
    expect(memberFacetOrigin({ agent_id: 'ag-1' }, 'instructions')).toBe('base');
    expect(memberFacetOrigin({ agent_id: 'ag-1', instructions: '' }, 'instructions')).toBe('own');
    expect(memberFacetOrigin({ agent_id: 'ag-1', instructions: 'go' }, 'instructions')).toBe('own');
  });

  it('treats either half of the model pair as the member owning its model', () => {
    expect(memberFacetOrigin({ agent_id: 'ag-1' }, 'model')).toBe('base');
    expect(memberFacetOrigin({ agent_id: 'ag-1', model_profile: '' }, 'model')).toBe('own');
    expect(memberFacetOrigin({ agent_id: 'ag-1', model_tier: 'fast' }, 'model')).toBe('own');
  });

  /* The asymmetry the panel used to lie about. `_resolve_member_tool_ids`
     skips a member whose `tool_ids` is empty, so the inherited `tools` survive
     — an empty picker under a base agent is NOT "no tools". */
  it('hands tools back to the agent when the picker list is emptied', () => {
    expect(memberFacetOrigin({ agent_id: 'ag-1' }, 'tools')).toBe('base');
    expect(memberFacetOrigin({ agent_id: 'ag-1', tool_ids: [] }, 'tools')).toBe('base');
    expect(memberFacetOrigin({ agent_id: 'ag-1', tool_ids: ['t-alpha'] }, 'tools')).toBe('own');
    // A legacy member spells `tools` out, which is an override by key presence.
    expect(memberFacetOrigin({ agent_id: 'ag-1', tools: [] }, 'tools')).toBe('own');
  });

  /* Skills are NOT symmetrical with tools, and that is the runtime's doing:
     `skills` is the authored key itself, so an empty array is already the
     explicit refusal. */
  it('treats an emptied skills list as the member owning it', () => {
    expect(memberFacetOrigin({ agent_id: 'ag-1' }, 'skills')).toBe('base');
    expect(memberFacetOrigin({ agent_id: 'ag-1', skills: [] }, 'skills')).toBe('own');
  });

  it('counts either persona key as the member owning its voice', () => {
    expect(memberFacetOrigin({ agent_id: 'ag-1' }, 'persona')).toBe('base');
    expect(memberFacetOrigin({ agent_id: 'ag-1', persona_id: 'p-1' }, 'persona')).toBe('own');
    expect(memberFacetOrigin({ agent_id: 'ag-1', persona_id: '' }, 'persona')).toBe('base');
    // The deliberate blank `clearPersonaPatch` writes.
    expect(memberFacetOrigin({ agent_id: 'ag-1', persona_id: '', persona: '' }, 'persona')).toBe('own');
  });

  it('resets a facet by removing every key that blocks inheritance', () => {
    expect(resetFacetPatch('instructions')).toEqual({ instructions: undefined });
    expect(resetFacetPatch('model')).toEqual({ model_profile: undefined, model_tier: undefined });
    expect(resetFacetPatch('tools')).toEqual({ tool_ids: undefined, tools: undefined });
    expect(resetFacetPatch('skills')).toEqual({ skills: undefined });
    expect(resetFacetPatch('persona')).toEqual({ persona_id: undefined, persona: undefined });
  });

  /* The round trip the chip promises: override, reset, and the member is back
     to inheriting — which only holds because `applyMemberEdit` deletes on
     `undefined` rather than writing it. */
  it('reset really returns the member to the base agent, through the real edit path', () => {
    const node = agentNode([{ name: 'A', agent_id: 'ag-1', instructions: 'mine' }]);
    const id = memberNodeId('agent_1', 0);
    expect(memberFacetOrigin(
      (applyMemberEdit(node, id, resetFacetPatch('instructions')).params.members as MemberRecord[])[0],
      'instructions',
    )).toBe('base');
  });

  it('refusing the inherited tools takes both keys, refusing skills takes one', () => {
    const refused = { agent_id: 'ag-1', ...noToolsPatch() };
    expect(memberFacetOrigin(refused, 'tools')).toBe('own');
    expect(noToolsPatch()).toEqual({ tool_ids: [], tools: [] });
    expect(memberFacetOrigin({ agent_id: 'ag-1', ...noSkillsPatch() }, 'skills')).toBe('own');
  });
});

/* The picker stages several and commits once (one undo step), so the batch
   builders have to fold every pick into a single patch — the per-id toggles
   would each compute from the same pre-commit member and only the last would
   land. */
describe('batch attach patches', () => {
  it('appends skills without duplicating what is already attached', () => {
    expect(attachSkillsPatch({ skills: ['sv-1'] }, ['sv-2', 'sv-1', 'sv-3'])).toEqual({
      skills: ['sv-1', 'sv-2', 'sv-3'],
    });
    expect(attachSkillsPatch({}, ['sv-1'])).toEqual({ skills: ['sv-1'] });
  });

  it('appends policies the same way', () => {
    expect(attachPoliciesPatch({ policy_ids: ['po-1'] }, ['po-1', 'po-2'])).toEqual({
      policy_ids: ['po-1', 'po-2'],
    });
  });
});

// -- Editing from the list in use, and the lead's `overrides` ----------

describe('editing the list a record is using', () => {
  it('adds to the inherited tools instead of replacing them', () => {
    expect(withToolsPatch(['t-1'], ['t-2', 't-1'])).toEqual({
      tool_ids: ['t-1', 't-2'],
      tools: undefined,
    });
  });

  it('removing the last tool says none in both keys', () => {
    expect(withoutToolPatch(['t-1', 't-2'], 't-1')).toEqual({ tool_ids: ['t-2'], tools: undefined });
    expect(withoutToolPatch(['t-1'], 't-1')).toEqual({ tool_ids: [], tools: [] });
  });

  it('does the same for skills, where an empty list is already none', () => {
    expect(withSkillsPatch(['sv-1'], ['sv-2'])).toEqual({ skills: ['sv-1', 'sv-2'] });
    expect(withoutSkillPatch(['sv-1'], 'sv-1')).toEqual({ skills: [] });
  });
});

describe("the lead's overrides record", () => {
  it('reads origins against a base named elsewhere', () => {
    expect(facetOrigin({}, 'instructions', true)).toBe('base');
    expect(facetOrigin({ instructions: '' }, 'instructions', true)).toBe('own');
    expect(facetOrigin({ instructions: 'x' }, 'instructions', false)).toBe('standalone');
    expect(builtinsOrigin({}, true)).toBe('base');
    expect(builtinsOrigin({ builtin_tools: [] }, true)).toBe('own');
  });

  it('applies a patch, deleting the keys it sets to undefined', () => {
    expect(patchRecord({ instructions: 'x', skills: [] }, { skills: undefined, model_tier: 'deep' })).toEqual({
      instructions: 'x',
      model_tier: 'deep',
    });
  });
});

describe('override starting versions', () => {
  it('stamps, clears, and drops the key once empty', () => {
    const stamped = stampBaseVersionPatch({}, 'tools', 4);
    expect(stamped).toEqual({ override_base_versions: { tools: 4 } });
    const record = { override_base_versions: { tools: 4, skills: 2 } };
    expect(clearBaseVersionPatch(record, 'tools')).toEqual({
      override_base_versions: { skills: 2 },
    });
    expect(clearBaseVersionPatch({ override_base_versions: { tools: 4 } }, 'tools')).toEqual({
      override_base_versions: undefined,
    });
    // No version loaded yet: record nothing rather than a wrong number.
    expect(stampBaseVersionPatch({}, 'tools', undefined)).toEqual({});
  });

  it('compares one section, ignoring list order', () => {
    const agent = {
      instructions: 'x',
      model_profile_name: 'p',
      model_tier: null,
      persona_id: null,
      skill_version_ids: [],
      tool_ids: ['b', 'a'],
    };
    expect(agentFacetValue(agent, 'tools')).toBe(
      agentFacetValue({ ...agent, tool_ids: ['a', 'b'] }, 'tools'),
    );
    expect(agentFacetValue(agent, 'instructions')).not.toBe(
      agentFacetValue({ ...agent, instructions: 'y' }, 'instructions'),
    );
  });
});

describe('Save as new agent', () => {
  it('points the member at the new agent and deletes every override key in one patch', () => {
    const member: MemberRecord = {
      name: 'Researcher',
      description: 'Finds sources',
      agent_id: 'ag-base',
      instructions: 'Only launches.',
      model_profile: 'fast',
      tool_ids: ['t1'],
      tools: [],
      skills: ['sv-1'],
      persona_id: 'pe-1',
      policy_ids: ['po-1'],
      builtin_tools: [],
      override_base_versions: { instructions: 2 },
    };
    const next = { ...member, ...savedAsAgentPatch('ag-new') };
    const kept = Object.fromEntries(Object.entries(next).filter(([, value]) => value !== undefined));
    expect(kept).toEqual({ name: 'Researcher', description: 'Finds sources', agent_id: 'ag-new' });
  });
});

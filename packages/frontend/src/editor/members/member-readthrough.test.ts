import { Wrench } from 'lucide-react';
import { describe, expect, it } from 'vitest';

import {
  MEMBER_READTHROUGH_ORDER,
  memberIsBare,
  memberReadthrough,
  type MemberBaseAgent,
  type MemberFacet,
} from './member-readthrough';
import type { MemberRecord } from './members-projection';

const CATALOGS = {
  tools: [
    { id: 'orders', side_effecting: false },
    { id: 'refunds', side_effecting: true },
  ],
  personas: [{ id: 'p1', name: 'Support voice' }],
};

const AGENT: MemberBaseAgent = {
  id: 'agent_1',
  name: 'Billing Specialist',
  model_profile_name: 'Claude Sonnet',
  model_tier: null,
  persona_name: 'Formal',
  tool_ids: ['orders', 'refunds'],
  skill_version_ids: ['s1'],
  policy_ids: ['pol1', 'pol2'],
};

/** The tile for one facet — every assertion below is about one of these. */
function tile(member: MemberRecord, facet: MemberFacet, agent: MemberBaseAgent | null = null) {
  const found = memberReadthrough(member, CATALOGS, agent).find((item) => item.kind === facet);
  if (!found) throw new Error(`no ${facet} tile`);
  return found;
}

describe('memberReadthrough — shape', () => {
  it('renders five facets in canvas order, and neither memory nor knowledge', () => {
    const tiles = memberReadthrough({ name: 'Researcher' });
    expect(tiles.map((item) => item.kind)).toEqual([...MEMBER_READTHROUGH_ORDER]);
    // A member owns no memory identity and nothing delivers knowledge to
    // any runtime yet — a tile for either would promise a capability that does
    // not exist. See the module note.
    expect(tiles.map((item) => item.kind)).not.toContain('memory');
    expect(tiles.map((item) => item.kind)).not.toContain('knowledge');
  });

  it('labels and glyphs come from the same table the lead strip uses', () => {
    expect(tile({}, 'tools').label).toBe('Tools');
    expect(tile({}, 'tools').glyph).toBe(Wrench);
  });
});

describe('memberReadthrough — a self-contained member', () => {
  it('counts picker-managed tools and their approval count, like the lead', () => {
    const found = tile({ tool_ids: ['orders', 'refunds'] }, 'tools');
    expect(found.detail).toBe('2 · approval');
    expect(found.source).toBe('inline');
    expect(found.empty).toBe(false);
  });

  it('has no href on an inline facet — it is edited in the inspector, not on any page', () => {
    expect(tile({ tool_ids: ['orders'] }, 'tools').href).toBeNull();
  });

  it('mutes the facets it has nothing in', () => {
    const tiles = memberReadthrough({ name: 'Bare' }, CATALOGS);
    expect(tiles.find((item) => item.kind === 'tools')).toMatchObject({
      detail: 'No tools yet',
      empty: true,
    });
    expect(tiles.find((item) => item.kind === 'persona')).toMatchObject({
      detail: 'No persona',
      empty: true,
    });
    // The model always resolves (workspace default), so it is never muted.
    expect(tiles.find((item) => item.kind === 'model')).toMatchObject({
      detail: 'Default model',
      empty: false,
    });
  });

  it('counts legacy tools dicts without claiming an approval count from them', () => {
    // Their stored `side_effecting` is the stale copy CW-MC 1.2 retired; the
    // count is honest, an approval claim from it would not be.
    const found = tile({ tools: [{ id: 'refunds', side_effecting: true }] }, 'tools');
    expect(found.detail).toBe('1 tool');
  });

  it('names the persona from the catalog, and copes while it is still loading', () => {
    expect(tile({ persona_id: 'p1' }, 'persona').detail).toBe('Support voice');
    expect(memberReadthrough({ persona_id: 'p1' }, {})[3].detail).toBe('A persona');
  });

  it('says the crew still guards a member that adds no policies of its own', () => {
    expect(tile({}, 'guardrails')).toMatchObject({
      detail: "The crew's guardrails",
      empty: true,
    });
    expect(tile({ policy_ids: ['a'] }, 'guardrails').detail).toBe("1 guardrail · plus the crew's");
  });

  it('reads the model the member pinned, or the collection it routes through', () => {
    expect(tile({ model_profile: 'Haiku' }, 'model').detail).toBe('Haiku');
    // Any slug the workspace has is a real collection now, so there is no
    // fixed table to check against — an unrecognised one shows as itself
    // rather than falling through to "Default model", which it is not.
    expect(tile({ model_tier: 'fast' }, 'model').detail).toBe('fast');
  });
});

describe('memberReadthrough — a member based on a published agent', () => {
  it('shows the agent’s values, marked inherited and linking to that agent', () => {
    const found = tile({ agent_id: 'agent_1' }, 'tools', AGENT);
    expect(found.detail).toBe('2 · approval');
    expect(found.source).toBe('inherited');
    expect(found.href).toBe('/agents/agent_1#agent-tools');
  });

  it('inherits every facet the member does not set itself', () => {
    const tiles = memberReadthrough({ agent_id: 'agent_1' }, CATALOGS, AGENT);
    expect(tiles.filter((item) => item.source === 'inherited').map((item) => item.kind)).toEqual([
      'model',
      'tools',
      'skills',
      'persona',
      'guardrails',
    ]);
    expect(tiles[0].detail).toBe('Claude Sonnet');
    expect(tiles[3].detail).toBe('Formal');
    expect(tiles[4].detail).toBe('2 guardrails · from Billing Specialist');
  });

  it('lets the member’s own tool_ids win outright, as the runtime does', () => {
    // `_resolve_member_tool_ids` runs after the agent baseline and REPLACES it.
    const found = tile({ agent_id: 'agent_1', tool_ids: ['orders'] }, 'tools', AGENT);
    expect(found).toMatchObject({ detail: '1 tool', source: 'inline', href: null });
  });

  it('badges the facets the crew overrode, so they don’t look inherited', () => {
    const tiles = memberReadthrough(
      { agent_id: 'agent_1', tool_ids: ['orders'] },
      CATALOGS,
      AGENT,
    );
    expect(tiles.find((item) => item.kind === 'tools')?.badge).toBe('only here');
    expect(tiles.find((item) => item.kind === 'skills')?.badge).toBeUndefined();
  });

  it('badges nothing on a self-contained member — every tile would carry it', () => {
    for (const found of memberReadthrough({ tool_ids: ['orders'] }, CATALOGS)) {
      expect(found.badge).toBeUndefined();
    }
  });

  it('never badges guardrails, which add rather than replace', () => {
    const found = tile({ agent_id: 'agent_1', policy_ids: ['own'] }, 'guardrails', AGENT);
    expect(found.badge).toBeUndefined();
  });

  it('falls back to the agent’s tools when the member unchecks its last one', () => {
    // `tool_ids: []` does NOT block inheritance: `_resolve_member_tool_ids`
    // skips members with an empty list, so the agent's specs stand. Verified
    // against the runtime — the tile must not claim "No tools yet" while the
    // run binds two. (Contrast `skills: []`, which IS the inherited field name
    // and so does block it — the test below.)
    const found = tile({ agent_id: 'agent_1', tool_ids: [] }, 'tools', AGENT);
    expect(found).toMatchObject({
      detail: '2 · approval',
      source: 'inherited',
    });
  });

  it('lets an explicit tools key block inheritance, since that IS the agent’s field', () => {
    const found = tile({ agent_id: 'agent_1', tools: [] }, 'tools', AGENT);
    expect(found).toMatchObject({ detail: 'No tools yet', source: 'inline', empty: true });
  });

  it('treats a deliberately blanked field as the member’s own, not as absent', () => {
    // The runtime decides inheritance on `model_fields_set`, not truthiness: a
    // member that blanked its model must not silently re-inherit the agent's.
    const found = tile({ agent_id: 'agent_1', model_profile: '', model_tier: '' }, 'model', AGENT);
    expect(found).toMatchObject({ detail: 'Default model', source: 'inline' });
  });

  it('treats an emptied skill list as an override, not as "inherit the agent’s"', () => {
    const found = tile({ agent_id: 'agent_1', skills: [] }, 'skills', AGENT);
    expect(found).toMatchObject({ detail: 'No skills yet', source: 'inline', empty: true });
  });

  it('falls back to the agent’s persona when the member’s own is cleared', () => {
    // Clearing the picker writes `persona_id: ''`, and `persona` content is
    // still inherited — so the agent's persona is what actually applies.
    const found = tile({ agent_id: 'agent_1', persona_id: '' }, 'persona', AGENT);
    expect(found).toMatchObject({ detail: 'Formal', source: 'inherited' });
  });

  it('adds the member’s guardrails to the agent’s rather than replacing them', () => {
    const found = tile({ agent_id: 'agent_1', policy_ids: ['own'] }, 'guardrails', AGENT);
    expect(found.detail).toBe("1 guardrail · plus Billing Specialist's");
    expect(found.source).toBe('inline');
  });
});

describe('memberIsBare', () => {
  it('is true for a member that was just added', () => {
    expect(memberIsBare({ name: 'Member 1' })).toBe(true);
  });

  it('ignores the model — every member resolves to one, configured or not', () => {
    expect(memberIsBare({ name: 'Member 1', model_profile: 'Haiku' })).toBe(true);
  });

  it('is false once the member has any capability of its own', () => {
    expect(memberIsBare({ tool_ids: ['orders'] })).toBe(false);
    expect(memberIsBare({ tools: [{ id: 'legacy' }] })).toBe(false);
    expect(memberIsBare({ skills: ['s1'] })).toBe(false);
    expect(memberIsBare({ persona_id: 'p1' })).toBe(false);
    expect(memberIsBare({ policy_ids: ['pol1'] })).toBe(false);
  });

  it('is false for a member based on an agent — the agent is the configuration', () => {
    expect(memberIsBare({ agent_id: 'agent_1' }, AGENT)).toBe(false);
  });
});

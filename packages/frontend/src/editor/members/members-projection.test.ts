import { describe, expect, it } from 'vitest';

import {
  addMember,
  applyMemberEdit,
  DELEGATE_EDGE_LABEL,
  delegateEdgeId,
  membersFromNodes,
  memberNodeId,
  projectMembers,
  removeMember,
  type MemberRecord,
} from './members-projection';
import { DEFAULT_NODE_SETTINGS, type NodeInstance } from '../types';

/** A minimal Agent (crew lead) node whose `members` param holds `members`. */
function agentNode(members: unknown, position: [number, number] = [100, 200]): NodeInstance {
  return {
    id: 'agent_1',
    type: 'tamtree.agent',
    type_version: 1,
    params: { agent_id: 'ag_42', members },
    position,
    settings: { ...DEFAULT_NODE_SETTINGS },
    credentials: {},
  };
}

// -- projection --------------------------------------------------------------

describe('projectMembers', () => {
  it('projects each member to a node + a "delegates to" edge', () => {
    const agent = agentNode([{ name: 'Researcher' }, { name: 'Writer' }]);
    const { memberNodes, delegateEdges } = projectMembers(agent);

    expect(memberNodes).toHaveLength(2);
    expect(delegateEdges).toHaveLength(2);
    expect(memberNodes.map((n) => n.id)).toEqual([
      memberNodeId('agent_1', 0),
      memberNodeId('agent_1', 1),
    ]);
    expect(memberNodes.map((n) => n.name)).toEqual(['Researcher', 'Writer']);
    for (const edge of delegateEdges) {
      expect(edge.source).toBe('agent_1');
      expect(edge.label).toBe(DELEGATE_EDGE_LABEL);
    }
    expect(delegateEdges.map((e) => e.target)).toEqual(memberNodes.map((n) => n.id));
    expect(delegateEdges.map((e) => e.id)).toEqual([
      delegateEdgeId('agent_1', 0),
      delegateEdgeId('agent_1', 1),
    ]);
  });

  it('derives display fields defensively (missing/odd values → empty/zero)', () => {
    const agent = agentNode([
      { name: 'Full', description: 'does things', tools: [{}, {}], skills: ['a'] },
      { name: 42, tools: 'not-an-array' }, // non-string name, non-array tools
      {}, // nothing at all
    ]);
    const { memberNodes } = projectMembers(agent);
    expect(memberNodes[0]).toMatchObject({
      name: 'Full',
      description: 'does things',
      toolCount: 2,
      skillCount: 1,
    });
    expect(memberNodes[1]).toMatchObject({ name: '', toolCount: 0, skillCount: 0 });
    expect(memberNodes[2]).toMatchObject({ name: '', description: '', toolCount: 0 });
  });

  /* CW-MC 1.3: the chip counts what the RUN will bind, so it follows the
     resolver's precedence (a non-empty `tool_ids` wins over legacy dicts) rather
     than counting whichever key happens to be present. */
  it('counts tools by the resolver precedence rule', () => {
    const { memberNodes } = projectMembers(
      agentNode([
        { name: 'picker', tool_ids: ['t-1', 't-2'], tools: [{}] },
        { name: 'legacy', tools: [{}, {}, {}] },
        { name: 'empty-ids', tool_ids: [], tools: [{}, {}] },
      ]),
    );
    expect(memberNodes.map((node) => node.toolCount)).toEqual([2, 3, 2]);
  });

  it('positions fan out right of the lead, centered on it, deterministically', () => {
    const agent = agentNode([{ name: 'a' }, { name: 'b' }, { name: 'c' }], [100, 200]);
    const xs = projectMembers(agent).memberNodes.map((n) => n.position.x);
    const ys = projectMembers(agent).memberNodes.map((n) => n.position.y);
    // The pitch: 220 across, 120 down — see `memberSlot` for the two
    // measurements those come from.
    expect(new Set(xs)).toEqual(new Set([320])); // all to the right, same column
    expect(ys).toEqual([80, 200, 320]); // centered on the lead's y=200
    // deterministic: same input → identical positions
    expect(projectMembers(agent).memberNodes.map((n) => n.position)).toEqual(
      projectMembers(agent).memberNodes.map((n) => n.position),
    );
  });

  /* The pitch has to hold at the sizes a crew actually reaches. A
     member's drawn height is the tile plus its label stack (~100px), so the
     test is that consecutive slots never come closer than that. */
  it('never overlaps, at one member or at twelve', () => {
    for (const total of [1, 3, 6, 12]) {
      const members = Array.from({ length: total }, (_, i) => ({ name: `m${i}` }));
      const ys = projectMembers(agentNode(members, [0, 0])).memberNodes.map((n) => n.position.y);
      expect(ys).toHaveLength(total);
      for (let i = 1; i < ys.length; i++) expect(ys[i] - ys[i - 1]).toBeGreaterThanOrEqual(110);
      // Centred on the lead however many there are: the column's midpoint is
      // the lead's own y, which is what makes `fitView` frame the crew evenly.
      expect((ys[0] + ys[ys.length - 1]) / 2).toBe(0);
    }
  });

  it('a non-array members param yields no member nodes', () => {
    expect(projectMembers(agentNode(undefined)).memberNodes).toEqual([]);
    expect(projectMembers(agentNode('mid-edit string')).memberNodes).toEqual([]);
    expect(projectMembers(agentNode({ not: 'an array' })).memberNodes).toEqual([]);
    expect(projectMembers(agentNode([])).memberNodes).toEqual([]);
  });

  it('carries each member object BY REFERENCE (no clone)', () => {
    const m0 = { name: 'ref-check', extra: { deep: 1 } };
    const agent = agentNode([m0]);
    expect(projectMembers(agent).memberNodes[0].member).toBe(m0);
  });
});

// -- Round-trip law ------------------------------------------------------

describe('round-trip law: membersFromNodes(projectMembers(agent)) is identity', () => {
  const fixtures: MemberRecord[][] = [
    [],
    [{ name: 'solo' }],
    [{ name: 'a' }, { name: 'b' }, { name: 'c' }],
    // full MemberConfig shape
    [
      {
        name: 'Researcher',
        description: 'finds sources',
        instructions: 'be thorough',
        model_profile: 'gpt-4o',
        model_tier: 'balanced',
        tools: [{ type: 'http' }],
        skills: ['search', 'cite'],
      },
    ],
    // unicode + emoji names
    [{ name: 'Ünïcödé 🎉' }, { name: '日本語エージェント' }, { name: '' }],
    // missing optional keys / minimal members
    [{ name: 'min' }, { name: 'also-min', description: 'only these two keys' }],
    // UNKNOWN extra keys must survive (forward-compat)
    [{ name: 'future', tools: [], skills: [], memory: 'long_term', ui_hint: { x: 5 } }],
    // CW-MC 1.3: picker-managed, legacy-dict, and both-keys members side by side
    [
      { name: 'picker', tool_ids: ['t-1', 't-2'], skills: ['sv-1'] },
      { name: 'legacy', tools: [{ id: 't-9', type: 'http' }] },
      { name: 'both', tool_ids: ['t-1'], tools: [{ id: 't-9', type: 'http' }] },
      { name: 'empty-ids', tool_ids: [], tools: [{ id: 't-9', type: 'http' }] },
    ],
    // deliberately quirky key ORDER — must be preserved, not normalized
    [{ zeta: 1, alpha: 2, name: 'order', middle: 3 }],
    // nested structures + non-string values
    [{ name: 'nested', config: { a: [1, 2, { b: true }], c: null }, count: 7 }],
    // entries that are not even objects (opaque)
    [{ name: 'ok' }, 'stray string' as unknown as MemberRecord, 99 as unknown as MemberRecord],
    [null as unknown as MemberRecord, { name: 'after-null' }, [1, 2] as unknown as MemberRecord],
    // whitespace / special chars in keys and values
    [{ name: 'weird', 'key with spaces': 'v', 'quote"key': "with '}}' inside" }],
  ];

  for (const members of fixtures) {
    it(`round-trips ${JSON.stringify(members)}`, () => {
      const agent = agentNode(members);
      const { memberNodes } = projectMembers(agent);
      const out = membersFromNodes(memberNodes);
      // structural identity
      expect(out).toEqual(members);
      // byte-identical JSON (key order preserved, nothing normalized)
      expect(JSON.stringify(out)).toBe(JSON.stringify(members));
      // per-element reference identity (untouched members are never cloned)
      out.forEach((m, i) => expect(m).toBe(members[i]));
    });
  }

  it('preserves object key insertion order exactly', () => {
    const member = { zeta: 1, alpha: 2, name: 'order', middle: 3 };
    const agent = agentNode([member]);
    const out = membersFromNodes(projectMembers(agent).memberNodes)[0];
    expect(Object.keys(out)).toEqual(['zeta', 'alpha', 'name', 'middle']);
  });

  // Pseudo-random member lists (property-style, like expression-pills' bank).
  it('round-trips 200 generated member lists', () => {
    let seed = 0xc0ffee;
    const rand = () => ((seed = (seed * 1103515245 + 12345) & 0x7fffffff) / 0x7fffffff);
    const pick = <T,>(xs: T[]) => xs[Math.floor(rand() * xs.length)];
    const keyBank = [
      'name',
      'description',
      'instructions',
      'tools',
      'tool_ids',
      'skills',
      'weird_future_key',
    ];
    const valBank = [
      'plain',
      'Ünïcödé 🎉',
      '',
      42,
      true,
      null,
      ['x', 'y'],
      { nested: 1 },
      '{{ $node("n").json["x"] }}',
    ];
    for (let t = 0; t < 200; t++) {
      const members: MemberRecord[] = [];
      const count = Math.floor(rand() * 5);
      for (let i = 0; i < count; i++) {
        const m: MemberRecord = {};
        const nkeys = 1 + Math.floor(rand() * keyBank.length);
        for (let k = 0; k < nkeys; k++) m[pick(keyBank)] = pick(valBank);
        members.push(m);
      }
      const before = JSON.stringify(members);
      const out = membersFromNodes(projectMembers(agentNode(members)).memberNodes);
      expect(JSON.stringify(out)).toBe(before);
    }
  });
});

// -- mutations: only the touched entry changes -------------------------------

describe('applyMemberEdit', () => {
  it('changes only the edited member; every other keeps its reference', () => {
    const m0 = { name: 'a', description: 'keep me' };
    const m2 = { name: 'c', tools: [{ type: 'http' }] };
    const agent = agentNode([m0, { name: 'b' }, m2]);

    const next = applyMemberEdit(agent, memberNodeId('agent_1', 1), { name: 'b-edited' });
    const nextMembers = next.params.members as MemberRecord[];

    expect(nextMembers[1]).toEqual({ name: 'b-edited' });
    // untouched entries are the SAME objects
    expect(nextMembers[0]).toBe(m0);
    expect(nextMembers[2]).toBe(m2);
    // JSON of untouched entries is byte-identical
    expect(JSON.stringify(nextMembers[0])).toBe(JSON.stringify(m0));
    expect(JSON.stringify(nextMembers[2])).toBe(JSON.stringify(m2));
  });

  it('updates an existing key IN PLACE and appends a NEW key at the end', () => {
    const agent = agentNode([{ name: 'x', description: 'old' }]);
    const next = applyMemberEdit(agent, memberNodeId('agent_1', 0), {
      description: 'new',
      instructions: 'added',
    });
    const edited = (next.params.members as MemberRecord[])[0];
    expect(edited).toEqual({ name: 'x', description: 'new', instructions: 'added' });
    expect(Object.keys(edited)).toEqual(['name', 'description', 'instructions']);
  });

  /* `undefined` unsets. The runtime decides a member's inheritance on key
     PRESENCE, so "put this field back under the base agent's control" is a
     deletion — writing `undefined` in place would leave the key there for
     `'instructions' in member` to find, and `JSON.stringify` would drop it
     later anyway, so the in-memory record and the saved one would disagree. */
  it('removes a key whose patch value is undefined, and only that key', () => {
    const agent = agentNode([{ name: 'x', instructions: 'mine', model_profile: 'gpt' }]);
    const next = applyMemberEdit(agent, memberNodeId('agent_1', 0), {
      instructions: undefined,
      description: 'kept',
    });
    const edited = (next.params.members as MemberRecord[])[0];
    expect(edited).toEqual({ name: 'x', model_profile: 'gpt', description: 'kept' });
    expect('instructions' in edited).toBe(false);
  });

  it('unsetting a key the member never had is a no-op, not an undefined value', () => {
    const agent = agentNode([{ name: 'x' }]);
    const next = applyMemberEdit(agent, memberNodeId('agent_1', 0), { skills: undefined });
    const edited = (next.params.members as MemberRecord[])[0];
    expect(Object.keys(edited)).toEqual(['name']);
  });

  it('does not mutate the input agent node', () => {
    const members = [{ name: 'a' }, { name: 'b' }];
    const agent = agentNode(members);
    const snapshot = JSON.stringify(agent);
    applyMemberEdit(agent, memberNodeId('agent_1', 0), { name: 'changed' });
    expect(JSON.stringify(agent)).toBe(snapshot);
    expect(agent.params.members).toBe(members);
  });

  it('REPLACES a non-object entry with the patch alone (no index-key corruption)', () => {
    // {...'stray'} would spread string indices into keys — the guard repairs
    // the malformed entry instead of corrupting params.members.
    const agent = agentNode([
      'stray' as unknown as MemberRecord,
      [1, 2] as unknown as MemberRecord,
      null as unknown as MemberRecord,
      { name: 'fine' },
    ]);
    for (const [index, expected] of [
      [0, { name: 'fixed' }],
      [1, { name: 'fixed' }],
      [2, { name: 'fixed' }],
      [3, { name: 'fixed' }], // plain object still merges
    ] as const) {
      const next = applyMemberEdit(agent, memberNodeId('agent_1', index), { name: 'fixed' });
      const edited = (next.params.members as MemberRecord[])[index];
      expect(edited).toEqual(expected);
      expect(Object.keys(edited)).toEqual(['name']);
    }
  });

  it('throws on a foreign or malformed member id', () => {
    const agent = agentNode([{ name: 'a' }]);
    expect(() => applyMemberEdit(agent, 'member:other:0', {})).toThrow(/does not belong/);
    expect(() => applyMemberEdit(agent, 'not-a-member-id', {})).toThrow(/does not belong/);
    expect(() => applyMemberEdit(agent, 'member:agent_1:01', {})).toThrow(/no valid index/);
    expect(() => applyMemberEdit(agent, 'member:agent_1:5', {})).toThrow(/out of range/);
  });
});

describe('addMember', () => {
  it('appends a member based on an agent; existing members keep their references', () => {
    const m0 = { name: 'a', extra: 1 };
    const agent = agentNode([m0]);
    const next = addMember(agent, 'Newcomer', { agentId: 'ag-1' });
    const members = next.params.members as MemberRecord[];
    expect(members).toHaveLength(2);
    expect(members[0]).toBe(m0);
    // No `instructions` key: seeding one would read as a deliberate blank and
    // suppress a referenced agent's instructions (see addMember's note).
    expect(members[1]).toEqual({ name: 'Newcomer', description: '', agent_id: 'ag-1' });
  });

  it('creates a fresh array when members was absent or not an array', () => {
    const seed = { agentId: 'ag-1', description: 'Finds things' };
    expect((addMember(agentNode(undefined), 'First', seed).params.members as MemberRecord[])[0]).toEqual({
      name: 'First',
      description: 'Finds things',
      agent_id: 'ag-1',
    });
    expect(addMember(agentNode('mid-edit'), 'First', seed).params.members).toEqual([
      { name: 'First', description: 'Finds things', agent_id: 'ag-1' },
    ]);
  });
});

describe('removeMember', () => {
  it('drops the entry; the survivors keep their references', () => {
    const m0 = { name: 'a' };
    const m2 = { name: 'c' };
    const agent = agentNode([m0, { name: 'b' }, m2]);
    const next = removeMember(agent, memberNodeId('agent_1', 1));
    const members = next.params.members as MemberRecord[];
    expect(members).toEqual([{ name: 'a' }, { name: 'c' }]);
    expect(members[0]).toBe(m0);
    expect(members[1]).toBe(m2);
  });

  it('re-projection after removal reassigns synthetic ids by new index', () => {
    const agent = agentNode([{ name: 'a' }, { name: 'b' }, { name: 'c' }]);
    const next = removeMember(agent, memberNodeId('agent_1', 0));
    const nodes = projectMembers(next).memberNodes;
    expect(nodes.map((n) => n.id)).toEqual([memberNodeId('agent_1', 0), memberNodeId('agent_1', 1)]);
    expect(nodes.map((n) => n.name)).toEqual(['b', 'c']);
  });

  it('throws on a bad id and never mutates the input', () => {
    const members = [{ name: 'a' }];
    const agent = agentNode(members);
    expect(() => removeMember(agent, memberNodeId('agent_1', 9))).toThrow(/out of range/);
    expect(agent.params.members).toBe(members);
  });
});

describe('addMember and agent-reference inheritance', () => {
  it('seeds no instructions key — a blank it never chose would suppress inheritance', () => {
    // `_resolve_member_agents` inherits by key PRESENCE, not truthiness. A
    // seeded `instructions: ''` therefore reads as a deliberate blank and costs
    // a based-on member the agent's instructions while everything else
    // inherits. Confirmed against the runtime before this was fixed.
    const member = (addMember(agentNode([]), 'New', { agentId: 'ag-1' }).params.members as MemberRecord[])[0];
    expect('instructions' in member).toBe(false);

    // A deliberate blank still works: editing the textarea writes the key.
    const edited = applyMemberEdit(
      addMember(agentNode([]), 'New', { agentId: 'ag-1' }),
      memberNodeId('agent_1', 0),
      { instructions: '' },
    );
    expect('instructions' in (edited.params.members as MemberRecord[])[0]).toBe(true);
  });
});

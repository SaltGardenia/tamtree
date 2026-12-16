import { describe, expect, it } from 'vitest';

import type { Agent, AgentToolSummary, AgentVersionDetail } from '../../lib/api/agents';
import {
  NONE,
  emptyAgentForm,
  formToCreate,
  isAgentFormDirty,
  toForm,
  toUpdate,
  toggleFormId,
  versionToUpdate,
} from './agent-form';

const tool = (over: Partial<AgentToolSummary> = {}): AgentToolSummary => ({
  id: 't1',
  name: 'Look up orders',
  description: '',
  side_effecting: true,
  review_status: 'approved',
  mcp_server_id: null,
  mcp_server_name: null,
  kind: 'native',
  allow_autonomous: false,
  ...over,
});

const AGENT: Agent = {
  id: 'a1',
  name: 'Support Lead',
  description: null,
  version: 2,
  instructions: 'Help customers.',
  model_profile_id: 'mp1',
  model_profile_name: 'Claude Sonnet',
  persona_id: null,
  persona_name: null,
  policy_ids: ['p1'],
  allow_general_subagents: false,
  memory_mode: 'long_term',
  model_tier: null,
  skill_version_ids: [],
  tool_ids: ['t1', 't2'],
  knowledge_base_ids: [],
  tools: [
    tool({ id: 't1', allow_autonomous: true }),
    tool({ id: 't2', name: 'Issue refunds', allow_autonomous: false }),
  ],
  skills: [],
  knowledge: [],
  created_at: '',
  updated_at: '',
};

describe('agent form conversions', () => {
  it('round-trips an agent through the form back to an update', () => {
    const update = toUpdate(toForm(AGENT));
    expect(update.instructions).toBe('Help customers.');
    expect(update.model_profile_id).toBe('mp1');
    expect(update.tool_ids).toEqual(['t1', 't2']);
    // Unset fields carry the server's detach sentinels, not the UI's.
    expect(update.persona_id).toBe('');
    expect(update.model_tier).toBeNull();
  });

  it('maps unset select values to the NONE sentinel', () => {
    const form = toForm(AGENT);
    expect(form.persona_id).toBe(NONE);
    expect(form.model_tier).toBe(NONE);
  });

  it('trims the name on the way out', () => {
    expect(toUpdate({ ...toForm(AGENT), name: '  Lead  ' }).name).toBe('Lead');
  });

  it('toggles an id on and off a list field', () => {
    const form = toForm(AGENT);
    expect(toggleFormId(form, 'tool_ids', 't3').tool_ids).toEqual(['t1', 't2', 't3']);
    expect(toggleFormId(form, 'tool_ids', 't1').tool_ids).toEqual(['t2']);
    // Untouched fields keep their identity — the patch is shallow by design.
    expect(toggleFormId(form, 'tool_ids', 't3').policy_ids).toBe(form.policy_ids);
  });
});

describe('tool_allow_autonomous (hil-gate-triage phase 3)', () => {
  it('toForm reads the flags off the tool summaries, holding only the true entries', () => {
    const form = toForm(AGENT);
    expect(form.tool_allow_autonomous).toEqual({ t1: true });
    expect(form.tool_allow_autonomous.t2).toBeUndefined();
  });

  it('toUpdate emits tool_options for every attached tool, defaulting an ungranted one to false', () => {
    const update = toUpdate(toForm(AGENT));
    expect(update.tool_options).toEqual({
      t1: { allow_autonomous: true },
      t2: { allow_autonomous: false },
    });
  });

  it('detaching a tool drops its allow_autonomous entry', () => {
    const form = toForm(AGENT);
    const detached = toggleFormId(form, 'tool_ids', 't1');
    expect(detached.tool_allow_autonomous).toEqual({});
    expect(toUpdate(detached).tool_options).toEqual({ t2: { allow_autonomous: false } });
  });

  it('leaves other tools\' flags untouched when one tool is detached', () => {
    const form = toForm(AGENT);
    expect(toggleFormId(form, 'tool_ids', 't2').tool_allow_autonomous).toEqual({ t1: true });
  });

  it('versionToUpdate carries the restored version\'s own flags, not the active form\'s', () => {
    // The active agent grants t1 and not t2; the historical version being
    // restored has it the other way around. A restore must reproduce the
    // *version's* grants.
    const version: AgentVersionDetail = {
      agent_id: 'a1',
      version: 1,
      created_at: '',
      instructions: 'Older instructions.',
      model_profile_id: null,
      model_profile_name: null,
      persona_id: null,
      persona_name: null,
      policy_ids: [],
      allow_general_subagents: false,
      memory_mode: 'long_term',
      model_tier: null,
      skill_version_ids: [],
      tool_ids: ['t1', 't2'],
      knowledge_base_ids: [],
      tools: [
        tool({ id: 't1', allow_autonomous: false }),
        tool({ id: 't2', name: 'Issue refunds', allow_autonomous: true }),
      ],
      skills: [],
      knowledge: [],
    };
    expect(versionToUpdate(version).tool_options).toEqual({
      t1: { allow_autonomous: false },
      t2: { allow_autonomous: true },
    });
  });
});

describe('isAgentFormDirty', () => {
  it('is clean for an untouched form', () => {
    // AGENT grants t1 and not t2, so this also covers `tool_allow_autonomous`:
    // `toForm` builds a fresh object every call, and comparing it by identity
    // would leave the form permanently dirty.
    expect(isAgentFormDirty(toForm(AGENT), AGENT)).toBe(false);
  });

  it('sees a scalar edit', () => {
    expect(isAgentFormDirty({ ...toForm(AGENT), instructions: 'Be brief.' }, AGENT)).toBe(true);
  });

  it('sees an attachment added or removed', () => {
    const form = toForm(AGENT);
    expect(isAgentFormDirty(toggleFormId(form, 'tool_ids', 't3'), AGENT)).toBe(true);
    expect(isAgentFormDirty(toggleFormId(form, 'tool_ids', 't1'), AGENT)).toBe(true);
  });

  it('is clean when a toggle is undone, whatever the resulting order', () => {
    // Off-then-on reverses the list; that must not prompt "unsaved changes".
    // Uses t2, which carries no grant — undoing a toggle on a *granted* tool
    // is covered separately below, since re-attaching deliberately does not
    // restore the grant it had before detaching.
    const form = toForm(AGENT);
    const undone = toggleFormId(toggleFormId(form, 'tool_ids', 't2'), 'tool_ids', 't2');
    expect(undone.tool_ids).toEqual(['t1', 't2']);
    expect(isAgentFormDirty(undone, AGENT)).toBe(false);
  });

  it('is dirty when a toggle undoes a *granted* tool — re-attaching does not restore its grant', () => {
    const form = toForm(AGENT);
    const undone = toggleFormId(toggleFormId(form, 'tool_ids', 't1'), 'tool_ids', 't1');
    expect(undone.tool_ids).toEqual(['t2', 't1']);
    expect(undone.tool_allow_autonomous.t1).toBeUndefined();
    expect(isAgentFormDirty(undone, AGENT)).toBe(true);
  });

  it('sees a single flipped allow_autonomous flag', () => {
    const form = toForm(AGENT);
    const flipped = { ...form, tool_allow_autonomous: { ...form.tool_allow_autonomous, t2: true } };
    expect(isAgentFormDirty(flipped, AGENT)).toBe(true);

    const revoked = { ...form, tool_allow_autonomous: {} };
    expect(isAgentFormDirty(revoked, AGENT)).toBe(true);
  });
});

describe('built-in tools', () => {
  const WITH_BUILTINS: Agent = {
    ...AGENT,
    builtin_tools: [
      { id: 'web_fetch', allow_autonomous: false },
      { id: 'http_request', allow_autonomous: true },
    ],
  };

  it('a new agent starts with the read-only pair and code_run, like the server', () => {
    const form = emptyAgentForm();
    expect(form.builtin_tools).toEqual(['web_fetch', 'current_datetime', 'code_run']);
    expect(formToCreate(form, 'New').builtin_tools).toEqual([
      { id: 'web_fetch', allow_autonomous: false },
      { id: 'current_datetime', allow_autonomous: false },
      { id: 'code_run', allow_autonomous: false, approval: 'after_untrusted_content' },
    ]);
  });

  it('round-trips the switched-on tools and the opt-out', () => {
    const form = toForm(WITH_BUILTINS);
    expect(form.builtin_tools).toEqual(['web_fetch', 'http_request']);
    expect(form.builtin_allow_autonomous).toEqual({ http_request: true });
    expect(toUpdate(form).builtin_tools).toEqual(WITH_BUILTINS.builtin_tools);
  });

  it('round-trips code_run’s approval mode, and a mode change is a change', () => {
    const agent: Agent = {
      ...AGENT,
      builtin_tools: [{ id: 'code_run', allow_autonomous: false, approval: 'always' }],
    };
    const form = toForm(agent);
    expect(form.code_run_approval).toBe('always');
    expect(toUpdate(form).builtin_tools).toEqual(agent.builtin_tools);
    expect(isAgentFormDirty(form, agent)).toBe(false);
    expect(isAgentFormDirty({ ...form, code_run_approval: 'never' }, agent)).toBe(true);
  });

  it('reads an agent saved before built-ins as having none', () => {
    expect(toForm(AGENT).builtin_tools).toEqual([]);
    expect(toUpdate(toForm(AGENT)).builtin_tools).toEqual([]);
  });

  it('switching http_request off drops its opt-out, and the form sees the change', () => {
    const off = toggleFormId(toForm(WITH_BUILTINS), 'builtin_tools', 'http_request');
    expect(off.builtin_tools).toEqual(['web_fetch']);
    expect(off.builtin_allow_autonomous).toEqual({});
    expect(isAgentFormDirty(off, WITH_BUILTINS)).toBe(true);
    const back = toggleFormId(off, 'builtin_tools', 'http_request');
    // Back on, but gated again: still a change from the saved agent.
    expect(isAgentFormDirty(back, WITH_BUILTINS)).toBe(true);
  });

  it('restoring a version sends that version\'s own built-ins', () => {
    const version = {
      ...AGENT,
      agent_id: 'a1',
      builtin_tools: [{ id: 'current_datetime', allow_autonomous: false }],
    } as unknown as AgentVersionDetail;
    expect(versionToUpdate(version).builtin_tools).toEqual([
      { id: 'current_datetime', allow_autonomous: false },
    ]);
  });
});

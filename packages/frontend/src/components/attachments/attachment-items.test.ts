import { describe, expect, it } from 'vitest';

import type { AgentSkillSummary, AgentToolSummary } from '../../lib/api/agents';
import {
  buildAttachmentItems,
  itemLookup,
  knowledgeItem,
  skillBadge,
  skillItem,
  toolBadge,
  toolItem,
  toolSource,
  withAutonomy,
} from './attachment-items';

const tool = (over: Partial<AgentToolSummary> = {}): AgentToolSummary => ({
  id: 't1',
  name: 'Look up orders',
  description: 'Find an order by number.',
  side_effecting: false,
  review_status: 'approved',
  mcp_server_id: null,
  mcp_server_name: null,
  kind: 'native',
  allow_autonomous: false,
  ...over,
});

const skill = (over: Partial<AgentSkillSummary> = {}): AgentSkillSummary => ({
  skill_version_id: 'sv1',
  skill_id: 's1',
  name: 'Support tone of voice',
  version: 3,
  scan_status: 'clean',
  ...over,
});

describe('toolBadge', () => {
  it('says read-only when the tool cannot act', () => {
    expect(toolBadge(tool())).toEqual({ label: 'Read-only', tone: 'neutral' });
  });

  it('warns that a side-effecting tool pauses for approval', () => {
    expect(toolBadge(tool({ side_effecting: true }))).toEqual({
      label: '✋ Approval required',
      tone: 'warn',
    });
  });

  it('lets status decay outrank risk — a suspended tool will not run at all', () => {
    expect(toolBadge(tool({ side_effecting: true, review_status: 'suspended' }))).toEqual({
      label: 'Suspended — won’t run',
      tone: 'danger',
    });
    expect(toolBadge(tool({ review_status: 'pending_review' }))).toEqual({
      label: 'Changed — needs review',
      tone: 'danger',
    });
  });

  it('says a granted side-effecting tool runs without asking (hil-gate-triage phase 3)', () => {
    expect(
      toolBadge(tool({ side_effecting: true, allow_autonomous: true })),
    ).toEqual({ label: 'Runs without asking', tone: 'warn' });
  });

  it('still lets status decay outrank a grant — a suspended or needs-review tool still won\'t run', () => {
    expect(
      toolBadge(tool({ side_effecting: true, allow_autonomous: true, review_status: 'suspended' })),
    ).toEqual({ label: 'Suspended — won’t run', tone: 'danger' });
    expect(
      toolBadge(
        tool({ side_effecting: true, allow_autonomous: true, review_status: 'pending_review' }),
      ),
    ).toEqual({ label: 'Changed — needs review', tone: 'danger' });
  });

  it('ignores a grant on a read-only tool', () => {
    expect(toolBadge(tool({ side_effecting: false, allow_autonomous: true }))).toEqual({
      label: 'Read-only',
      tone: 'neutral',
    });
  });
});

describe('toolSource', () => {
  it('names the MCP server a tool came from', () => {
    expect(toolSource(tool({ kind: 'mcp_external', mcp_server_name: 'GitHub' }))).toBe('via GitHub');
  });

  it('falls back to the kind in plain language', () => {
    expect(toolSource(tool())).toBe('Built-in');
    expect(toolSource(tool({ kind: 'workflow' }))).toBe('Workflow');
  });

  it('shows an unmapped kind rather than nothing', () => {
    expect(toolSource(tool({ kind: 'something_new' }))).toBe('something_new');
  });
});

describe('skillBadge', () => {
  it('stays silent for a clean skill', () => {
    expect(skillBadge(skill())).toBeUndefined();
  });

  it('flags a skill that is still scanning or quarantined', () => {
    expect(skillBadge(skill({ scan_status: 'pending' }))?.tone).toBe('warn');
    expect(skillBadge(skill({ scan_status: 'quarantined' }))).toEqual({
      label: 'Quarantined',
      tone: 'danger',
    });
  });
});

describe('item builders', () => {
  it('keys a tool row by tool id and describes its risk in the popover facts', () => {
    const item = toolItem(tool({ side_effecting: true }));
    expect(item.id).toBe('t1');
    expect(item.detail).toBe('Find an order by number.');
    expect(item.facts).toContainEqual({
      label: 'Risk',
      value: 'Performs a real action — pauses for your approval',
    });
  });

  it('falls back to a risk sentence when a tool has no description', () => {
    expect(toolItem(tool({ description: '' })).detail).toBe('Reads only');
    expect(toolItem(tool({ description: '', side_effecting: true })).detail).toBe(
      'Acts on your systems',
    );
  });

  it('is gated only for a side-effecting tool (hil-gate-triage phase 3)', () => {
    expect(toolItem(tool({ side_effecting: true })).gated).toBe(true);
    expect(toolItem(tool({ side_effecting: false })).gated).toBe(false);
  });

  it('keys a skill row by its pinned version id, not the skill id', () => {
    const item = skillItem(skill());
    expect(item.id).toBe('sv1');
    expect(item.detail).toBe('v3 · ✓ safety-checked');
  });

  it('counts documents when the catalog knows them', () => {
    expect(knowledgeItem({ id: 'k1', name: 'Help Center' }).detail).toBe(
      'Consulted when the agent needs facts',
    );
  });
});

describe('withAutonomy (hil-gate-triage phase 3)', () => {
  it('shows the granted badge and rewords the Risk fact for a gated tool', () => {
    const item = withAutonomy(toolItem(tool({ side_effecting: true })), true);
    expect(item.badge).toEqual({ label: 'Runs without asking', tone: 'warn' });
    expect(item.facts).toContainEqual({
      label: 'Risk',
      value: 'Performs a real action — you have allowed this agent to run it without asking',
    });
  });

  it('leaves the badge alone when not granted', () => {
    const item = withAutonomy(toolItem(tool({ side_effecting: true })), false);
    expect(item.badge).toEqual({ label: '✋ Approval required', tone: 'warn' });
  });

  it('leaves a suspended/needs-review badge alone even when granted — status decay still outranks it', () => {
    const suspended = withAutonomy(
      toolItem(tool({ side_effecting: true, review_status: 'suspended' })),
      true,
    );
    expect(suspended.badge).toEqual({ label: 'Suspended — won’t run', tone: 'danger' });

    const pending = withAutonomy(
      toolItem(tool({ side_effecting: true, review_status: 'pending_review' })),
      true,
    );
    expect(pending.badge).toEqual({ label: 'Changed — needs review', tone: 'danger' });
  });

  it('leaves a read-only (ungated) row untouched even if passed true', () => {
    const item = withAutonomy(toolItem(tool({ side_effecting: false })), true);
    expect(item.badge).toEqual({ label: 'Read-only', tone: 'neutral' });
  });
});

describe('buildAttachmentItems', () => {
  it('follows form order, not lookup order', () => {
    const lookup = itemLookup([toolItem(tool()), toolItem(tool({ id: 't2', name: 'Refund' }))]);
    expect(buildAttachmentItems(['t2', 't1'], lookup).map((item) => item.name)).toEqual([
      'Refund',
      'Look up orders',
    ]);
  });

  it('renders an unavailable row for an id nothing can name, instead of dropping it', () => {
    const rows = buildAttachmentItems(['t1', 'gone'], itemLookup([toolItem(tool())]));
    expect(rows).toHaveLength(2);
    expect(rows[1]).toMatchObject({
      id: 'gone',
      name: 'Unavailable',
      badge: { label: 'Unavailable', tone: 'danger' },
    });
  });
});

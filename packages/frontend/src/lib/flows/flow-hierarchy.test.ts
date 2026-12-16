import { describe, expect, it } from 'vitest';

import { buildFlowHierarchy } from './flow-hierarchy';
import type { StudioFlowSummary } from '../api/flows';

function makeFlow(overrides: Partial<StudioFlowSummary> = {}): StudioFlowSummary {
  return {
    id: 'f1',
    name: 'Support triage',
    flow_type: 'pipeline',
    step_count: 0,
    published_version: 0,
    is_active: false,
    publish_status: 'idle',
    has_subworkflow_trigger: false,
    sub_workflow_ids: [],
    folder_id: null,
    description: null,
    tags: [],
    managed_by: null,
    template_install_id: null,
    template_package_name: null,
    created_at: '2026-07-01T00:00:00Z',
    updated_at: '2026-07-01T00:00:00Z',
    ...overrides,
  };
}

const names = (flows: readonly { name: string }[]) => flows.map((flow) => flow.name);

describe('buildFlowHierarchy', () => {
  it('lifts children out of the top level and files them under their parent', () => {
    // The whole point: a loop body used to sit as an indistinguishable sibling
    // of the flow that owns it.
    const parent = makeFlow({ id: 'p', name: 'Support triage', sub_workflow_ids: ['c'] });
    const child = makeFlow({ id: 'c', name: 'Enrich leads', has_subworkflow_trigger: true });
    const other = makeFlow({ id: 'o', name: 'Weekly digest' });

    const tree = buildFlowHierarchy([parent, child, other]);

    expect(names(tree.topLevel)).toEqual(['Support triage', 'Weekly digest']);
    expect(names(tree.childrenOf.get('p')!.map((entry) => entry.flow))).toEqual(['Enrich leads']);
    expect(names(tree.parentsOf.get('c')!)).toEqual(['Support triage']);
  });

  it('shows a shared child under every parent that runs it', () => {
    // Both parents really do run it; picking a winner would hide that from
    // whichever parent lost.
    const a = makeFlow({ id: 'a', name: 'Parent A', sub_workflow_ids: ['c'] });
    const b = makeFlow({ id: 'b', name: 'Parent B', sub_workflow_ids: ['c'] });
    const child = makeFlow({ id: 'c', name: 'Notify owner' });

    const tree = buildFlowHierarchy([a, b, child]);

    expect(tree.childrenOf.get('a')![0].parentCount).toBe(2);
    expect(tree.childrenOf.get('b')![0].parentCount).toBe(2);
    expect(names(tree.parentsOf.get('c')!)).toEqual(['Parent A', 'Parent B']);
    expect(names(tree.topLevel)).toEqual(['Parent A', 'Parent B']);
  });

  it('ignores an id that no longer resolves to a listed flow', () => {
    // `sub_workflow_ids` is derived from the definition and keeps the id of a
    // deleted flow. A parent whose only reference dangles gets no chevron.
    const parent = makeFlow({ id: 'p', name: 'Parent', sub_workflow_ids: ['gone'] });

    const tree = buildFlowHierarchy([parent]);

    expect(names(tree.topLevel)).toEqual(['Parent']);
    expect(tree.childrenOf.get('p')).toBeUndefined();
  });

  it('keeps a sub-workflow nobody runs at the top level, flagged', () => {
    // Hiding it would strand a real flow with no way to reach it.
    const orphan = makeFlow({ id: 'o', name: 'Stray body', has_subworkflow_trigger: true });
    const plain = makeFlow({ id: 'n', name: 'Ordinary' });

    const tree = buildFlowHierarchy([orphan, plain]);

    expect(names(tree.topLevel)).toEqual(['Stray body', 'Ordinary']);
    expect(tree.orphanIds.has('o')).toBe(true);
    expect(tree.orphanIds.has('n')).toBe(false);
  });

  it('refuses to nest a flow under itself', () => {
    // A self-reference is a broken definition, not a hierarchy — nesting it
    // would make the flow disappear from the page entirely.
    const loop = makeFlow({ id: 's', name: 'Self', sub_workflow_ids: ['s'] });

    const tree = buildFlowHierarchy([loop]);

    expect(names(tree.topLevel)).toEqual(['Self']);
    expect(tree.childrenOf.get('s')).toBeUndefined();
  });

  it('renders a child once when several steps run it', () => {
    const parent = makeFlow({ id: 'p', name: 'Parent', sub_workflow_ids: ['c', 'c'] });
    const child = makeFlow({ id: 'c', name: 'Once' });

    const tree = buildFlowHierarchy([parent, child]);

    expect(tree.childrenOf.get('p')!).toHaveLength(1);
    expect(tree.childrenOf.get('p')![0].parentCount).toBe(1);
  });

  it('nests a grandchild under its own parent, not the root', () => {
    // Three levels is the engine's bound; each parent owns only what it runs.
    const root = makeFlow({ id: 'r', name: 'Root', sub_workflow_ids: ['m'] });
    const mid = makeFlow({ id: 'm', name: 'Middle', sub_workflow_ids: ['leaf'] });
    const leaf = makeFlow({ id: 'leaf', name: 'Leaf' });

    const tree = buildFlowHierarchy([root, mid, leaf]);

    expect(names(tree.topLevel)).toEqual(['Root']);
    expect(names(tree.childrenOf.get('r')!.map((entry) => entry.flow))).toEqual(['Middle']);
    expect(names(tree.childrenOf.get('m')!.map((entry) => entry.flow))).toEqual(['Leaf']);
  });

  it('nests sibling flows from the same template install under one head', () => {
    const a = makeFlow({
      id: 'a',
      name: 'Daily triage',
      template_install_id: 'inst-1',
      template_package_name: 'support-crew',
    });
    const b = makeFlow({
      id: 'b',
      name: 'Escalation crew',
      template_install_id: 'inst-1',
      template_package_name: 'support-crew',
    });
    const other = makeFlow({ id: 'o', name: 'Hand built' });

    const tree = buildFlowHierarchy([a, b, other]);

    expect(names(tree.topLevel)).toEqual(['Daily triage', 'Hand built']);
    expect(tree.childrenOf.get('a')!.map((entry) => entry.flow.name)).toEqual(['Escalation crew']);
    expect(tree.childrenOf.get('a')![0].fromTemplate).toBe('support-crew');
  });

  it('does not group a lone template flow, and still nests a loop body first', () => {
    const parent = makeFlow({
      id: 'p',
      name: 'Daily triage',
      sub_workflow_ids: ['c'],
      template_install_id: 'inst-1',
      template_package_name: 'support-crew',
    });
    const child = makeFlow({ id: 'c', name: 'Loop body', has_subworkflow_trigger: true });
    const sibling = makeFlow({
      id: 's',
      name: 'Escalation crew',
      template_install_id: 'inst-1',
      template_package_name: 'support-crew',
    });

    const tree = buildFlowHierarchy([parent, child, sibling]);

    expect(names(tree.topLevel)).toEqual(['Daily triage']);
    expect(tree.childrenOf.get('p')!.map((entry) => entry.flow.name)).toEqual([
      'Loop body',
      'Escalation crew',
    ]);
    expect(tree.childrenOf.get('p')![0].fromTemplate).toBeUndefined();
    expect(tree.childrenOf.get('p')![1].fromTemplate).toBe('support-crew');
  });

  it('keeps the same head whichever of the package flows were published first', () => {
    /* Issues batch 2 #2, the shape of the short-form-video package: the main
       flow and a helper both loop over one body. `/flows` lists by
       `updated_at`, and publishing bumps it — so publishing the helper but not
       the main flow listed the helper first, and it became the head with the
       real parent tucked underneath it. */
    const shared = { template_install_id: 'inst-v', template_package_name: 'short-video' };
    const main = makeFlow({
      ...shared,
      id: 'main',
      name: 'Short-form video',
      sub_workflow_ids: ['beat'],
      step_count: 6,
      published_version: 0,
      updated_at: '2026-09-24T10:13:55Z',
    });
    const helper = makeFlow({
      ...shared,
      id: 'helper',
      name: 'Beats to clips',
      sub_workflow_ids: ['beat'],
      step_count: 3,
      published_version: 1,
      updated_at: '2026-09-24T10:55:13Z',
    });
    const beat = makeFlow({
      ...shared,
      id: 'beat',
      name: 'Generate one beat',
      has_subworkflow_trigger: true,
      published_version: 1,
      updated_at: '2026-09-24T10:55:00Z',
    });

    // Listing order as the server sends it: newest `updated_at` first.
    const unpublishedParent = buildFlowHierarchy([helper, beat, main]);
    const allPublished = buildFlowHierarchy([main, helper, beat]);

    for (const tree of [unpublishedParent, allPublished]) {
      expect(names(tree.topLevel)).toEqual(['Short-form video']);
      expect(names(tree.childrenOf.get('main')!.map((entry) => entry.flow))).toEqual([
        'Generate one beat',
        'Beats to clips',
      ]);
      expect(tree.childrenOf.has('helper')).toBe(true); // still runs the body
      expect(tree.childrenOf.get('main')![1].fromTemplate).toBe('short-video');
    }
  });
});

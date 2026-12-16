import { describe, expect, it } from 'vitest';

import {
  canRedo,
  canUndo,
  docSnapshot,
  HISTORY_CAP,
  historyReducer,
  initHistory,
  type HistoryState,
} from './history';
import { applyMemberEdit, memberNodeId } from '../members/members-projection';
import { DEFAULT_NODE_SETTINGS, type FlowDefinition, type NodeInstance } from '../types';

/** A minimal but distinct draft, tagged by a marker on the first node's params
 *  so snapshots compare unequal. */
function draft(marker: string): FlowDefinition {
  return {
    api_version: 'tamtree.dev/v1',
    flow_type: 'pipeline',
    nodes: [
      { id: 'a', type: 'tamtree.set', position: [0, 0], params: { marker } },
    ],
    connections: [],
    nodes_in_order: ['a'],
  } as unknown as FlowDefinition;
}

/* Widened a snapshot from one definition to a *map* of open documents. The
   contract below did not change with it, so these tests did not either: they
   wrap the parent in a one-document snapshot and read it back out. What they
   encode — push granularity, idempotent commit, the cap, reset-on-replace — is
   about the stack, not about the container. The multi-document behaviour gets
   its own describe at the bottom. */
const FLOW = 'flow-1';
const snap = (definition: FlowDefinition) => docSnapshot(FLOW, definition);
const present = (state: HistoryState): FlowDefinition => state.present[FLOW]!;

function commit(state: HistoryState, marker: string): HistoryState {
  return historyReducer(state, { type: 'commit', snapshot: snap(draft(marker)) });
}

describe('history reducer', () => {
  it('starts empty with the initial draft as the present', () => {
    const state = initHistory(snap(draft('start')));
    expect(canUndo(state)).toBe(false);
    expect(canRedo(state)).toBe(false);
    expect(present(state)).toEqual(draft('start'));
  });

  it('pushes the previous present on commit and clears redo', () => {
    let state = initHistory(snap(draft('v0')));
    state = commit(state, 'v1');
    expect(canUndo(state)).toBe(true);
    expect(state.past.at(-1)).toEqual(snap(draft('v0')));
    expect(present(state)).toEqual(draft('v1'));
    expect(state.future).toEqual([]);
  });

  it('is a no-op when a commit matches the current present (coalesce/dedup)', () => {
    let state = initHistory(snap(draft('same')));
    state = commit(state, 'same');
    expect(state.past).toEqual([]);
    expect(canUndo(state)).toBe(false);
  });

  it('undo restores the previous present and enables redo', () => {
    let state = initHistory(snap(draft('v0')));
    state = commit(state, 'v1');
    state = historyReducer(state, { type: 'undo' });
    expect(present(state)).toEqual(draft('v0'));
    expect(canUndo(state)).toBe(false);
    expect(canRedo(state)).toBe(true);
    expect(state.future.at(0)).toEqual(snap(draft('v1')));
  });

  it('redo re-applies the undone present', () => {
    let state = initHistory(snap(draft('v0')));
    state = commit(state, 'v1');
    state = historyReducer(state, { type: 'undo' });
    state = historyReducer(state, { type: 'redo' });
    expect(present(state)).toEqual(draft('v1'));
    expect(canRedo(state)).toBe(false);
    expect(canUndo(state)).toBe(true);
  });

  it('a fresh commit after an undo discards the redo branch', () => {
    let state = initHistory(snap(draft('v0')));
    state = commit(state, 'v1');
    state = historyReducer(state, { type: 'undo' });
    expect(canRedo(state)).toBe(true);
    state = commit(state, 'v2');
    expect(state.future).toEqual([]);
    expect(present(state)).toEqual(draft('v2'));
  });

  it('undo/redo on an empty stack is a no-op', () => {
    const state = initHistory(snap(draft('only')));
    expect(historyReducer(state, { type: 'undo' })).toBe(state);
    expect(historyReducer(state, { type: 'redo' })).toBe(state);
  });

  it('caps the past at HISTORY_CAP, dropping the oldest entries', () => {
    let state = initHistory(snap(draft('v0')));
    for (let i = 1; i <= HISTORY_CAP + 20; i += 1) state = commit(state, `v${i}`);
    expect(state.past).toHaveLength(HISTORY_CAP);
    // The oldest surviving entry is v20 (v0…v19 were dropped).
    expect(state.past.at(0)).toEqual(snap(draft('v20')));
    expect(present(state)).toEqual(draft(`v${HISTORY_CAP + 20}`));
  });

  it('reset clears both stacks and installs the new draft (invalidation)', () => {
    let state = initHistory(snap(draft('v0')));
    state = commit(state, 'v1');
    state = commit(state, 'v2');
    state = historyReducer(state, { type: 'reset', snapshot: snap(draft('loaded')) });
    expect(canUndo(state)).toBe(false);
    expect(canRedo(state)).toBe(false);
    expect(present(state)).toEqual(draft('loaded'));
  });
});

/** A crew member edit reaches history as one Agent-node param change
 *  (the canvas commits the reserialized draft once per edit). This exercises
 *  the same composition the FlowCanvas commit path uses — `applyMemberEdit`
 *  produces the new Agent node, the draft carries its `params.members`, and the
 *  reducer treats it as a single undoable entry. */
describe('member edit through the history commit cycle', () => {
  const agentInstance = (members: unknown): NodeInstance => ({
    id: 'agent_1',
    type: 'tamtree.agent',
    type_version: 1,
    params: { agent_id: 'ag_1', members },
    position: [0, 0],
    settings: { ...DEFAULT_NODE_SETTINGS },
    credentials: {},
  });
  const crewDraft = (agent: NodeInstance): FlowDefinition => ({
    api_version: 'tamtree.dev/v1',
    flow_type: 'crew',
    nodes: [agent],
    connections: [],
    nodes_in_order: ['agent_1'],
  });

  it('is one history entry, and undo restores the previous members JSON', () => {
    const original = [{ name: 'Researcher' }, { name: 'Writer' }];
    const before = agentInstance(original);
    let state = initHistory(snap(crewDraft(before)));

    // Rename the second member (what the inspector commits on blur).
    const after = applyMemberEdit(before, memberNodeId('agent_1', 1), { name: 'Editor' });
    state = historyReducer(state, { type: 'commit', snapshot: snap(crewDraft(after)) });

    // Exactly one undoable entry — not one per keystroke.
    expect(state.past).toHaveLength(1);
    expect((present(state).nodes[0].params.members as { name: string }[])[1].name).toBe('Editor');

    state = historyReducer(state, { type: 'undo' });
    expect(present(state).nodes[0].params.members).toEqual(original);
    // Byte-identical restore (untouched member preserved).
    expect(JSON.stringify(present(state).nodes[0].params.members)).toBe(JSON.stringify(original));
  });

  it('only the edited member changes; the sibling entry is untouched', () => {
    const sibling = { name: 'Researcher', description: 'keep me', extra: 1 };
    const before = agentInstance([sibling, { name: 'Writer' }]);
    const after = applyMemberEdit(before, memberNodeId('agent_1', 1), { name: 'Editor' });
    expect((after.params.members as unknown[])[0]).toBe(sibling);
  });
});

/**
 * One stack across every open document.
 *
 * The property that matters is that ⌘Z walks backwards in the order edits were
 * *made*, regardless of which document each one landed in. That is what a
 * whole-canvas snapshot buys, and it is why there is no focus to track and no
 * "which document does undo apply to" rule to explain.
 */
describe('the shared stack across documents', () => {
  const PARENT = 'flow-1';
  const CHILD = 'child-1';

  it('walks back through parent and child edits in the order they were made', () => {
    let state = initHistory({ [PARENT]: draft('p0'), [CHILD]: draft('c0') });

    // parent → child → parent, which is the interleaving the plan calls out.
    state = historyReducer(state, {
      type: 'commit',
      snapshot: { [PARENT]: draft('p1'), [CHILD]: draft('c0') },
    });
    state = historyReducer(state, {
      type: 'commit',
      snapshot: { [PARENT]: draft('p1'), [CHILD]: draft('c1') },
    });
    state = historyReducer(state, {
      type: 'commit',
      snapshot: { [PARENT]: draft('p2'), [CHILD]: draft('c1') },
    });

    state = historyReducer(state, { type: 'undo' });
    expect(state.present[PARENT]).toEqual(draft('p1')); // the third edit, undone
    expect(state.present[CHILD]).toEqual(draft('c1'));

    state = historyReducer(state, { type: 'undo' });
    expect(state.present[CHILD]).toEqual(draft('c0')); // the second, in the child
    expect(state.present[PARENT]).toEqual(draft('p1'));

    state = historyReducer(state, { type: 'undo' });
    expect(state.present[PARENT]).toEqual(draft('p0')); // and the first
    expect(canUndo(state)).toBe(false);
  });

  it('keeps an untouched document by reference, so a snapshot is shallow', () => {
    /* The whole reason whole-canvas snapshots are affordable. If an untouched
       document were copied, every entry would deep-copy the entire canvas. */
    const childDraft = draft('c0');
    let state = initHistory({ [PARENT]: draft('p0'), [CHILD]: childDraft });
    state = historyReducer(state, {
      type: 'commit',
      snapshot: { [PARENT]: draft('p1'), [CHILD]: childDraft },
    });
    expect(state.present[CHILD]).toBe(childDraft);
    expect(state.past[0]![CHILD]).toBe(childDraft);
  });

  it('is still idempotent for a snapshot nothing changed in', () => {
    const snapshot = { [PARENT]: draft('p0'), [CHILD]: draft('c0') };
    const state = initHistory(snapshot);
    // Same references — settled by the per-key reference check, no stringify.
    expect(historyReducer(state, { type: 'commit', snapshot })).toBe(state);
    // Equal by value but freshly built — still a no-op, which is what keeps an
    // echo of the current draft from filling the stack.
    const rebuilt = { [PARENT]: draft('p0'), [CHILD]: draft('c0') };
    expect(historyReducer(state, { type: 'commit', snapshot: rebuilt })).toBe(state);
  });

  it('treats opening or closing a document as a change', () => {
    /* A frame opening adds a key. It is not an *edit*, but the snapshot is
       genuinely different, and treating it as equal would let the next real
       edit undo into a canvas with the wrong documents in it. */
    const parentOnly = { [PARENT]: draft('p0') };
    const state = initHistory(parentOnly);
    const opened = historyReducer(state, {
      type: 'commit',
      snapshot: { [PARENT]: draft('p0'), [CHILD]: draft('c0') },
    });
    expect(opened).not.toBe(state);
    expect(canUndo(opened)).toBe(true);
  });

  it('resets to whatever the canvas is replaced with, dropping every document', () => {
    let state = initHistory({ [PARENT]: draft('p0'), [CHILD]: draft('c0') });
    state = historyReducer(state, {
      type: 'commit',
      snapshot: { [PARENT]: draft('p1'), [CHILD]: draft('c1') },
    });
    state = historyReducer(state, { type: 'reset', snapshot: { [PARENT]: draft('loaded') } });
    expect(state.past).toEqual([]);
    expect(state.future).toEqual([]);
    expect(state.present).toEqual({ [PARENT]: draft('loaded') });
  });
});

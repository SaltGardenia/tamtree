import { describe, expect, it } from 'vitest';

import {
  buildRegistry,
  dirtyDocs,
  docsSnapshot,
  markSaved,
  selectedChildContext,
  withDocEdit,
  EMPTY_REGISTRY,
  type DocRegistry,
} from './canvas-docs';
import type { FlowDefinition } from '../types';

function definition(marker: string): FlowDefinition {
  return {
    api_version: 'tamtree.dev/v1',
    flow_type: 'pipeline',
    nodes: [{ id: 'a', type: 'tamtree.set', position: [0, 0], params: { marker } }],
    connections: [],
    nodes_in_order: ['a'],
  } as unknown as FlowDefinition;
}

const parent = definition('parent');
const child = definition('child');

const seed = (): DocRegistry =>
  buildRegistry(
    [
      { flowId: 'flow-1', definition: parent, open: true },
      { flowId: 'child-1', definition: child, open: true },
    ],
    EMPTY_REGISTRY,
  );

describe('buildRegistry', () => {
  it('seeds a document per source, clean', () => {
    const registry = seed();
    expect([...registry.keys()].sort()).toEqual(['child-1', 'flow-1']);
    expect(registry.get('child-1')).toEqual({
      flowId: 'child-1',
      definition: child,
      dirty: false,
    });
  });

  it('skips a source whose definition is still loading', () => {
    const registry = buildRegistry(
      [{ flowId: 'child-1', definition: undefined, open: true }],
      EMPTY_REGISTRY,
    );
    // Not an empty draft — no entry at all, so nothing can be edited into a
    // document the canvas has not actually got yet.
    expect(registry.size).toBe(0);
  });

  it('keeps the same objects — and the same registry — when nothing changed', () => {
    /* Load-bearing. The `useQueries` `combine` in FlowCanvas exists so a raw
       result array cannot make every dependent memo rebuild forever; a registry
       that minted fresh objects would throw that away one layer up. */
    const first = seed();
    const second = buildRegistry(
      [
        { flowId: 'flow-1', definition: parent, open: true },
        { flowId: 'child-1', definition: child, open: true },
      ],
      first,
    );
    expect(second).toBe(first);
  });

  it('does not let a refetch overwrite edits the canvas has made', () => {
    const edited = withDocEdit(seed(), 'child-1', definition('child-edited'));
    const rebuilt = buildRegistry(
      [
        { flowId: 'flow-1', definition: parent, open: true },
        // The server's copy comes back around; the canvas's draft must stand.
        { flowId: 'child-1', definition: child, open: true },
      ],
      edited,
    );
    expect(rebuilt.get('child-1')!.definition).toEqual(definition('child-edited'));
    expect(rebuilt.get('child-1')!.dirty).toBe(true);
  });

  it('evicts a clean document once its frame closes', () => {
    const rebuilt = buildRegistry([{ flowId: 'flow-1', definition: parent, open: true }], seed());
    expect(rebuilt.has('child-1')).toBe(false);
  });

  it('keeps a dirty document through its frame closing', () => {
    /* Collapsing is a *view* action — `subflow-expansion.ts` is explicit that
       expansion is a view preference, not a property of the workflow — so it
       must never throw away edits. */
    const edited = withDocEdit(seed(), 'child-1', definition('child-edited'));
    const collapsed = buildRegistry(
      [{ flowId: 'flow-1', definition: parent, open: true }],
      edited,
    );
    expect(collapsed.get('child-1')!.definition).toEqual(definition('child-edited'));
    expect(collapsed.get('child-1')!.dirty).toBe(true);
  });
});

describe('editing and saving', () => {
  it('marks only the edited document dirty, and leaves the others by reference', () => {
    const registry = seed();
    const edited = withDocEdit(registry, 'child-1', definition('child-edited'));
    expect(edited.get('child-1')!.dirty).toBe(true);
    // The untouched document keeps its object, which is what makes the history
    // snapshot a shallow map of references rather than a copy of the canvas.
    expect(edited.get('flow-1')).toBe(registry.get('flow-1'));
  });

  it('is a no-op when the definition is the one already held', () => {
    const registry = seed();
    expect(withDocEdit(registry, 'child-1', child)).toBe(registry);
  });

  it('lists what one Save press has to persist', () => {
    const edited = withDocEdit(
      withDocEdit(seed(), 'child-1', definition('child-edited')),
      'flow-1',
      definition('parent-edited'),
    );
    expect(dirtyDocs(edited).map((doc) => doc.flowId).sort()).toEqual(['child-1', 'flow-1']);
  });

  it('clears dirty only on the documents that actually saved', () => {
    /* A partial failure has to leave exactly the unsaved ones marked, rather
       than declaring the whole canvas clean. */
    const edited = withDocEdit(
      withDocEdit(seed(), 'child-1', definition('child-edited')),
      'flow-1',
      definition('parent-edited'),
    );
    const after = markSaved(edited, ['flow-1']);
    expect(after.get('flow-1')!.dirty).toBe(false);
    expect(after.get('child-1')!.dirty).toBe(true);
    expect(dirtyDocs(after).map((doc) => doc.flowId)).toEqual(['child-1']);
  });

  it('returns the same registry when there was nothing to mark saved', () => {
    const registry = seed();
    expect(markSaved(registry, ['flow-1'])).toBe(registry);
  });

  it('hands the undo stack the definitions, keyed by flow', () => {
    expect(docsSnapshot(seed())).toEqual({ 'flow-1': parent, 'child-1': child });
    // By reference, so the snapshot stays shallow.
    expect(docsSnapshot(seed())['flow-1']).toBe(parent);
  });
});

/**
 * The silent failure, pinned.
 *
 * The design named this the one that fails without a symptom: a
 * step panel fed the parent's variables while a child's step is selected looks
 * completely correct. These assert the *source* of the panel's context, which
 * is the only place the mistake can be caught before it reaches an expression.
 */
describe('selectedChildContext', () => {
  const childIdForStep = new Map([['each_ticket', 'child-1']]);

  /** A child that declares a variable the parent does not — the exact case the
   *  architecture says to test with. */
  const childWithVariable = {
    ...definition('child'),
    variables: [{ name: 'ticket_id', type: 'string' }],
  } as unknown as FlowDefinition;

  const registry = buildRegistry(
    [
      { flowId: 'flow-1', definition: parent, open: true },
      { flowId: 'child-1', definition: childWithVariable, open: true },
    ],
    EMPTY_REGISTRY,
  );

  it('returns null for the parent’s own steps', () => {
    expect(selectedChildContext('greet', childIdForStep, registry)).toBeNull();
    expect(selectedChildContext(null, childIdForStep, registry)).toBeNull();
  });

  it('resolves a projected id to the child’s document and its own node id', () => {
    const context = selectedChildContext('sub:each_ticket:fetch', childIdForStep, registry)!;
    expect(context).toMatchObject({
      stepId: 'each_ticket',
      childNodeId: 'fetch',
      childId: 'child-1',
    });
    // The variables the panel will offer come from *here*, and this is the
    // assertion that the wrong list cannot reach it.
    expect(context.definition.variables).toEqual([{ name: 'ticket_id', type: 'string' }]);
    expect(parent.variables).toBeUndefined();
  });

  it('returns null when the frame is not open, rather than guessing a document', () => {
    // No step→child mapping means no frame: better nothing than the parent's
    // context wearing a child step's name.
    expect(selectedChildContext('sub:other_step:fetch', childIdForStep, registry)).toBeNull();
  });

  it('returns null while the child is still loading', () => {
    const loading = buildRegistry(
      [{ flowId: 'flow-1', definition: parent, open: true }],
      EMPTY_REGISTRY,
    );
    expect(selectedChildContext('sub:each_ticket:fetch', childIdForStep, loading)).toBeNull();
  });

  it('follows the child’s live draft, not the copy it was fetched with', () => {
    const edited = withDocEdit(registry, 'child-1', {
      ...childWithVariable,
      variables: [{ name: 'renamed', type: 'string' }],
    } as unknown as FlowDefinition);
    const context = selectedChildContext('sub:each_ticket:fetch', childIdForStep, edited)!;
    expect(context.definition.variables).toEqual([{ name: 'renamed', type: 'string' }]);
  });
});

/* A child someone else is editing is read-only in this
   canvas — every edit path into a document goes through `withDocEdit`. */
describe('a document someone else is editing', () => {
  const locked = () =>
    buildRegistry(
      [
        { flowId: 'flow-1', definition: parent, open: true },
        { flowId: 'child-1', definition: child, open: true, lockedBy: 'Alice' },
      ],
      EMPTY_REGISTRY,
    );

  it('refuses edits into it, and leaves the others editable', () => {
    const registry = locked();
    expect(registry.get('child-1')?.lockedBy).toBe('Alice');
    expect(withDocEdit(registry, 'child-1', definition('edited'))).toBe(registry);
    expect(withDocEdit(registry, 'flow-1', definition('edited')).get('flow-1')?.dirty).toBe(true);
  });

  it('follows the lock as it changes hands, keeping the canvas draft', () => {
    const before = seed();
    const edited = withDocEdit(before, 'child-1', definition('mine'));
    const lockedNow = buildRegistry(
      [
        { flowId: 'flow-1', definition: parent, open: true },
        { flowId: 'child-1', definition: child, open: true, lockedBy: 'Alice' },
      ],
      edited,
    );
    expect(lockedNow.get('child-1')?.lockedBy).toBe('Alice');
    expect(lockedNow.get('child-1')?.definition).toBe(edited.get('child-1')?.definition);
    const freed = buildRegistry(
      [
        { flowId: 'flow-1', definition: parent, open: true },
        { flowId: 'child-1', definition: child, open: true, lockedBy: null },
      ],
      lockedNow,
    );
    expect(freed.get('child-1')?.lockedBy).toBeNull();
    // Unchanged lock: the same registry, so nothing downstream re-renders.
    expect(buildRegistry([{ flowId: 'flow-1', definition: parent, open: true }, { flowId: 'child-1', definition: child, open: true, lockedBy: null }], freed)).toBe(freed);
  });
});


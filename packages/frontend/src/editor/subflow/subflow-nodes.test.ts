import { describe, expect, it } from 'vitest';

import { CHILD_FLOW_TYPES } from './extract-loop';
import { childFlowId, isChildFlowStep, subflowSubtitle, type SubflowSummary } from './subflow-nodes';

const FLOWS = new Map<string, SubflowSummary>([
  ['flow-1', { name: 'Enrich leads', steps: 7 }],
  ['flow-2', { name: 'Notify owner', steps: 1 }],
]);

describe('isChildFlowStep', () => {
  it('is exactly the set extraction refuses, not a second copy of it', () => {
    // One list, so a fourth child-flow type cannot become visible to the canvas
    // card while staying invisible to the extraction rule.
    for (const type of CHILD_FLOW_TYPES) expect(isChildFlowStep(type)).toBe(true);
    expect(isChildFlowStep('tamtree.set')).toBe(false);
    expect(isChildFlowStep('tamtree.manual_trigger')).toBe(false);
  });
});

describe('childFlowId', () => {
  it('reads the param each step type actually keeps the reference in', () => {
    // Crew is the odd one out and would silently read as "nothing chosen" if
    // the card assumed `flow_id` everywhere.
    expect(childFlowId('tamtree.loop', { flow_id: 'flow-1' })).toBe('flow-1');
    expect(childFlowId('tamtree.subworkflow', { flow_id: 'flow-1' })).toBe('flow-1');
    expect(childFlowId('tamtree.crew', { crew_flow_id: 'flow-2' })).toBe('flow-2');
    expect(childFlowId('tamtree.crew', { flow_id: 'flow-1' })).toBeNull();
  });

  it('tolerates whatever stored JSON puts in the param', () => {
    // The value arrives straight from the definition, so it is not typed at
    // the boundary and a non-string must read as "nothing chosen".
    expect(childFlowId('tamtree.loop', {})).toBeNull();
    expect(childFlowId('tamtree.loop', { flow_id: '' })).toBeNull();
    expect(childFlowId('tamtree.loop', { flow_id: '  ' })).toBeNull();
    expect(childFlowId('tamtree.loop', { flow_id: 42 })).toBeNull();
    expect(childFlowId('tamtree.loop', { flow_id: null })).toBeNull();
  });
});

describe('subflowSubtitle', () => {
  it('names the child and how big it is', () => {
    expect(subflowSubtitle('tamtree.loop', { flow_id: 'flow-1' }, FLOWS)).toEqual({
      text: 'Enrich leads · 7 steps',
      tone: 'normal',
    });
    expect(subflowSubtitle('tamtree.crew', { crew_flow_id: 'flow-2' }, FLOWS)).toEqual({
      text: 'Notify owner · 1 step',
      tone: 'normal',
    });
  });

  it('stays quiet through both unresolved states', () => {
    // `null` rather than a placeholder while the listing is in flight, and
    // when nothing is chosen yet: a canvas is read at a glance, so a line that
    // flickers through "no flow" on every open costs more than the category it
    // replaced. `flows: null` is what separates "not loaded" from "not there".
    expect(subflowSubtitle('tamtree.loop', { flow_id: 'flow-1' }, null)).toBeNull();
    expect(subflowSubtitle('tamtree.loop', {}, FLOWS)).toBeNull();
    expect(subflowSubtitle('tamtree.set', { flow_id: 'flow-1' }, FLOWS)).toBeNull();
  });

  it('speaks up in danger tone for a dangling reference', () => {
    // Not a loading state that resolves itself — the flow is gone and the step
    // will fail when it runs. The canvas is where somebody notices first.
    expect(subflowSubtitle('tamtree.loop', { flow_id: 'deleted' }, FLOWS)).toEqual({
      text: 'missing flow',
      tone: 'danger',
    });
  });
});

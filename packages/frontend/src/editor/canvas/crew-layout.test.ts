import { beforeEach, describe, expect, it } from 'vitest';

import {
  memberPosition,
  withMemberPlaced,
  withMemberRemoved,
  type CrewLayout,
} from './crew-layout';
import { readCrewLayout, writeCrewLayout } from '../editor-prefs';

describe('memberPosition', () => {
  it('leaves an untouched member at its auto-layout slot', () => {
    expect(memberPosition({ x: 220, y: 60 }, [0, 60], undefined)).toEqual({ x: 220, y: 60 });
  });

  it('places a dragged member at its offset from the lead', () => {
    expect(memberPosition({ x: 220, y: 60 }, [0, 60], { dx: 300, dy: -40 })).toEqual({
      x: 300,
      y: 20,
    });
  });

  /* The whole reason the store holds offsets: a member that was dragged must
     still travel with the lead, or moving the crew leaves it behind in the
     field the lead used to occupy. */
  it('carries a placed member along when the lead moves', () => {
    const offset = { dx: 300, dy: -40 };
    expect(memberPosition({ x: 720, y: 560 }, [500, 500], offset)).toEqual({ x: 800, y: 460 });
  });
});

describe('withMemberPlaced', () => {
  it('records the drop as an offset from the lead', () => {
    const layout = withMemberPlaced({}, 'member:agent_1:0', [100, 100], { x: 340, y: 60 });
    expect(layout).toEqual({ 'member:agent_1:0': { dx: 240, dy: -40 } });
  });

  /* This feeds the display graph on every frame of a drag; a fresh object for
     an unchanged position would re-project the whole crew for nothing. */
  it('returns the same reference when the offset has not changed', () => {
    const layout: CrewLayout = { 'member:agent_1:0': { dx: 240, dy: -40 } };
    expect(withMemberPlaced(layout, 'member:agent_1:0', [100, 100], { x: 340, y: 60 })).toBe(
      layout,
    );
  });

  it('leaves every other member’s place alone', () => {
    const layout: CrewLayout = { 'member:agent_1:1': { dx: 10, dy: 10 } };
    const next = withMemberPlaced(layout, 'member:agent_1:0', [0, 0], { x: 5, y: 5 });
    expect(next['member:agent_1:1']).toBe(layout['member:agent_1:1']);
  });
});

describe('withMemberRemoved', () => {
  /* Member ids carry the index, so removing one renumbers its siblings — and a
     layout keyed on the old numbering would hand member 2's place to what used
     to be member 3. */
  it('drops the removed member and shifts its higher siblings down one', () => {
    const layout: CrewLayout = {
      'member:agent_1:0': { dx: 1, dy: 1 },
      'member:agent_1:1': { dx: 2, dy: 2 },
      'member:agent_1:2': { dx: 3, dy: 3 },
    };
    expect(withMemberRemoved(layout, 'member:agent_1:1')).toEqual({
      'member:agent_1:0': { dx: 1, dy: 1 },
      'member:agent_1:1': { dx: 3, dy: 3 },
    });
  });

  it('never touches another lead’s members', () => {
    const layout: CrewLayout = {
      'member:agent_1:0': { dx: 1, dy: 1 },
      'member:agent_2:0': { dx: 9, dy: 9 },
    };
    expect(withMemberRemoved(layout, 'member:agent_1:0')).toEqual({
      'member:agent_2:0': { dx: 9, dy: 9 },
    });
  });

  it('returns the same reference when the removed member had no place', () => {
    const layout: CrewLayout = { 'member:agent_1:0': { dx: 1, dy: 1 } };
    expect(withMemberRemoved(layout, 'member:agent_1:5')).toBe(layout);
    expect(withMemberRemoved(layout, 'not-a-member')).toBe(layout);
  });
});

describe('crew layout storage', () => {
  beforeEach(() => localStorage.clear());

  it('round-trips an arrangement for one flow', () => {
    writeCrewLayout('flow-1', { 'member:agent_1:0': { dx: 240, dy: -40 } });
    expect(readCrewLayout('flow-1')).toEqual({ 'member:agent_1:0': { dx: 240, dy: -40 } });
    // Per flow: another crew's canvas is not arranged by this one.
    expect(readCrewLayout('flow-2')).toEqual({});
  });

  it('forgets the key entirely once nothing is placed', () => {
    writeCrewLayout('flow-1', { 'member:agent_1:0': { dx: 1, dy: 1 } });
    writeCrewLayout('flow-1', {});
    expect(localStorage.getItem('tamtree.editor.crew-layout.flow-1')).toBeNull();
  });

  /* The one preference read straight into geometry: a non-finite value would
     put a member at `translate(NaN, NaN)` and take it off the canvas with no
     way back, so every entry is checked and a bad one costs only itself. */
  it('drops entries that are not a finite {dx, dy} pair', () => {
    localStorage.setItem(
      'tamtree.editor.crew-layout.flow-1',
      JSON.stringify({
        'member:agent_1:0': { dx: 10, dy: 20 },
        'member:agent_1:1': { dx: 'x', dy: 20 },
        'member:agent_1:2': { dx: null, dy: null },
        'member:agent_1:3': 'nonsense',
      }),
    );
    expect(readCrewLayout('flow-1')).toEqual({ 'member:agent_1:0': { dx: 10, dy: 20 } });
  });

  it('survives a value that is not JSON at all', () => {
    localStorage.setItem('tamtree.editor.crew-layout.flow-1', '{oh no');
    expect(readCrewLayout('flow-1')).toEqual({});
  });
});

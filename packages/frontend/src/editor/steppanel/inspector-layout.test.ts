import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, expect, it } from 'vitest';

import {
  CANVAS_MIN_PX,
  FLOAT_BOTTOM_CLASS,
  FLOAT_INSET_CLASS,
  FLOAT_INSET_PX,
  FLOAT_TOP_CLASS,
  INSPECTOR_DRAG_MAX_PX,
  INSPECTOR_DRAWER_CLASS,
  INSPECTOR_FORM_DRAG_MAX_PX,
  INSPECTOR_FORM_MAX_PX,
  INSPECTOR_FORM_MIN_PX,
  INSPECTOR_MAX_PX,
  INSPECTOR_MIN_PX,
  INSPECTOR_VW,
  INSPECTOR_WIDTH_CLASS,
  CHAT_DOCK_CREW_PX,
  CHAT_DOCK_PX,
  CHAT_RAIL_PX,
  DOCK_WIDTH_PX,
  RIGHT_DOCK_TRACK,
  canvasFitWidthPx,
  clampInspectorWidth,
  editorGridColumns,
  insertPickerDockInsetPx,
  inspectorDragMaxPx,
  inspectorWidthFromDrag,
  inspectorWidthPx,
  isStepInspector,
  sidePanelOccupant,
  type SidePanelState,
} from './inspector-layout';

const tokens = readFileSync(resolve(process.cwd(), 'src/editor/tokens.css'), 'utf8');

const base: SidePanelState = {
  selectedMember: false,
  selectedNode: false,
};

describe('sidePanelOccupant', () => {
  it('gives a selected member the cell ahead of a selected node', () => {
    expect(sidePanelOccupant({ ...base, selectedMember: true, selectedNode: true })).toBe('member');
  });

  it('is the node inspector while a step is selected', () => {
    expect(sidePanelOccupant({ ...base, selectedNode: true })).toBe('node');
  });

  it('is nobody when nothing is selected — the chat and the placeholder are gone', () => {
    // The Composer used to fall into this cell, and the "select a step"
    // placeholder used to fill it when there was no Composer. Neither is here
    // now: the right edge is canvas.
    expect(sidePanelOccupant(base)).toBe('none');
  });
});

describe('isStepInspector', () => {
  it('is true only for a selected step', () => {
    expect(isStepInspector('node')).toBe(true);
    expect(isStepInspector('none')).toBe(false);
    expect(isStepInspector('member')).toBe(false);
  });
});

describe('editorGridColumns', () => {
  it('reserves no dock track when no dock is mounted (a viewed run on a pipeline)', () => {
    expect(editorGridColumns({ chatDockOpen: true, crew: false, rightDock: false, noDock: true })).toBe(
      'minmax(0,1fr)',
    );
  });

  const open = { chatDockOpen: true, crew: false, rightDock: false };

  it('puts the Composer first on a pipeline, canvas taking the rest', () => {
    expect(editorGridColumns(open)).toBe(`${CHAT_DOCK_PX}px minmax(0,1fr)`);
  });

  it('gives a crew a wider Composer and nothing else', () => {
    // Deleted the palette column, which is the only track `crew` ever
    // added. What survives is the dock's own width: on a crew it carries the
    // Build | Test tab strip and full agent turns.
    expect(editorGridColumns({ ...open, crew: true })).toBe(
      `${CHAT_DOCK_CREW_PX}px minmax(0,1fr)`,
    );
  });

  it('leaves a crew canvas exactly three tracks, dock state aside', () => {
    // The regression this guards: a 240px band reserved down the left of every
    // crew canvas for a column that no longer exists.
    for (const chatDockOpen of [true, false]) {
      for (const rightDock of [true, false]) {
        const crew = editorGridColumns({ chatDockOpen, crew: true, rightDock });
        expect(crew.split(' ')).toHaveLength(rightDock ? 3 : 2);
        expect(crew).not.toContain('240px');
      }
    }
  });

  it('collapses to the rail without giving the width to the canvas twice', () => {
    // A track, not zero: opening the dock moves the canvas by the dock's width
    // and not by a hair more.
    expect(editorGridColumns({ ...open, chatDockOpen: false })).toBe(
      `${CHAT_RAIL_PX}px minmax(0,1fr)`,
    );
  });

  it('adds the right track only for the occupants that take one', () => {
    expect(editorGridColumns({ chatDockOpen: true, crew: true, rightDock: true })).toBe(
      `${CHAT_DOCK_CREW_PX}px minmax(0,1fr) ${RIGHT_DOCK_TRACK}`,
    );
  });

  it('sizes the right track from the inspector, never from the Composer dock', () => {
    // The bug this pins: a collapsed Composer used to squeeze the agent-config
    // drawer and the member inspector, because the track they land in was
    // picked from `dockOpen`. They are inspectors, not the dock.
    const open = editorGridColumns({ chatDockOpen: true, crew: true, rightDock: true });
    const shut = editorGridColumns({ chatDockOpen: false, crew: true, rightDock: true });
    expect(open.endsWith(RIGHT_DOCK_TRACK)).toBe(true);
    expect(shut.endsWith(RIGHT_DOCK_TRACK)).toBe(true);
  });

  it('never gives the canvas a bare 1fr', () => {
    // `min-width:auto` on a grid item is how a wide graph used to push the
    // docks off the edge instead of scrolling itself.
    for (const chatDockOpen of [true, false]) {
      for (const crew of [true, false]) {
        for (const rightDock of [true, false]) {
          expect(editorGridColumns({ chatDockOpen, crew, rightDock })).toContain('minmax(0,1fr)');
        }
      }
    }
  });
});

describe('the inspector width', () => {
  /* Three consumers, one number, and none of them can read another: the class,
     the CSS keyframe that opens from zero *to* it, and the JS the canvas uses
     to slide itself by it. This is what holds them together. */
  it('is one custom property, declared as the clamp the constants describe', () => {
    expect(INSPECTOR_WIDTH_CLASS).toBe('w-[var(--inspector-w)]');
    expect(tokens).toContain(
      `--inspector-w: clamp(${INSPECTOR_MIN_PX}px, ${INSPECTOR_VW}vw, ${INSPECTOR_MAX_PX}px);`,
    );
  });

  it('opens from nothing to that same property, in one short beat', () => {
    expect(INSPECTOR_DRAWER_CLASS).toContain('inspectorDrawerIn');
    expect(INSPECTOR_DRAWER_CLASS).toContain('var(--motion-duration-short)');
    const keyframe = tokens.slice(tokens.indexOf('@keyframes inspectorDrawerIn'));
    expect(keyframe).toContain('width: 0;');
    expect(keyframe).toContain('width: var(--inspector-w);');
  });

  it('is about three tenths of the screen, floored and capped at readable widths', () => {
    expect(INSPECTOR_VW).toBe(30);
    expect(INSPECTOR_MIN_PX).toBeLessThan(INSPECTOR_MAX_PX);
  });

  /* The column carries a card, not a form: floor it at the form's own minimum
     and the inset eats into that minimum from both sides. */
  /* One gutter for everything that floats — the card, the focus-mode pills,
     the identity pill, the banners, the minimap and zoom bar. One of them
     sitting further in than the rest reads as a mistake, not as emphasis. */
  it('draws every gutter from one number', () => {
    const step = FLOAT_INSET_PX / 4; // Tailwind's 4px scale
    expect(FLOAT_INSET_CLASS).toBe(`p-${step}`);
    expect(FLOAT_TOP_CLASS).toBe(`top-${step}`);
    expect(FLOAT_BOTTOM_CLASS).toBe(`bottom-${step}`);
  });

  it('bounds the panel box wide enough for the form *and* its gutter', () => {
    expect(INSPECTOR_MIN_PX).toBe(INSPECTOR_FORM_MIN_PX + 2 * FLOAT_INSET_PX);
    expect(INSPECTOR_MAX_PX).toBe(INSPECTOR_FORM_MAX_PX + 2 * FLOAT_INSET_PX);
  });

  /* The canvas asks for this width *before* the drawer has finished arriving,
     so it can frame the step against the column it is about to have and move at
     the same time. The JS therefore has to agree with the CSS across the whole
     range, not just in the middle of it. */
  it('computes the same width the clamp would, at and past both ends', () => {
    expect(inspectorWidthPx(1440)).toBe(432); // 30vw, between the bounds
    expect(inspectorWidthPx(600)).toBe(INSPECTOR_MIN_PX); // 40vw is under the floor
    expect(inspectorWidthPx(4000)).toBe(INSPECTOR_MAX_PX); // and over the cap
  });
});

describe('dragging the inspector wider', () => {
  /* The gap between the two ceilings is the decision, not an oversight: the
     layout will not *choose* a width past 560px of form, and the reader may
     still ask for one — which now is a Code step's editor asking. */
  it('lets a drag go wider than the width the layout would pick on its own', () => {
    expect(INSPECTOR_FORM_DRAG_MAX_PX).toBeGreaterThan(INSPECTOR_FORM_MAX_PX);
    expect(INSPECTOR_DRAG_MAX_PX).toBe(INSPECTOR_FORM_DRAG_MAX_PX + 2 * FLOAT_INSET_PX);
  });

  it('never drags away the canvas the panel is laid on', () => {
    // Wide enough for both: the drag ceiling is the whole ask.
    expect(inspectorDragMaxPx(1920)).toBe(INSPECTOR_DRAG_MAX_PX);
    // Not wide enough: the canvas keeps its minimum and the panel takes what
    // is left, so a width remembered on a 27" still opens a workflow here.
    expect(inspectorDragMaxPx(1024)).toBe(1024 - CANVAS_MIN_PX);
  });

  /* A window narrower than floor + canvas minimum would otherwise hand back a
     ceiling *below* the floor, and `Math.min(ceiling, …)` would then pin the
     panel under the width its form reads at — a clamp that inverts is worse
     than one that gives up. */
  it('keeps the floor when the window is too narrow for the floor and the canvas', () => {
    expect(inspectorDragMaxPx(700)).toBe(INSPECTOR_MIN_PX);
    expect(clampInspectorWidth(600, 700)).toBe(INSPECTOR_MIN_PX);
  });

  it('holds a dragged width inside this viewport’s bounds', () => {
    expect(clampInspectorWidth(500, 1920)).toBe(500);
    expect(clampInspectorWidth(120, 1920)).toBe(INSPECTOR_MIN_PX);
    expect(clampInspectorWidth(2000, 1920)).toBe(INSPECTOR_DRAG_MAX_PX);
  });

  /* "Nothing usable was remembered" is answered with the layout nobody
     dragged, not with the narrowest one — the floor is a bound, never a
     default. */
  it('falls back to the settled width rather than the floor for a non-number', () => {
    expect(clampInspectorWidth(Number.NaN, 1440)).toBe(inspectorWidthPx(1440));
  });

  /* The panel is anchored right, so the grip going left makes it wider. This
     sign is the whole reason it is not `codeHeightFromDrag`. */
  it('widens as the grip is dragged left, and narrows to the right', () => {
    expect(inspectorWidthFromDrag(500, 900, 800, 1920)).toBe(600);
    expect(inspectorWidthFromDrag(500, 900, 1000, 1920)).toBe(400);
  });

  it('stops at the bounds however far the pointer runs past them', () => {
    expect(inspectorWidthFromDrag(500, 900, 0, 1920)).toBe(INSPECTOR_DRAG_MAX_PX);
    expect(inspectorWidthFromDrag(500, 900, 1900, 1920)).toBe(INSPECTOR_MIN_PX);
  });

  /* The canvas frames a step against the width the panel is *about* to have.
     A dragged width has to be the width it answers with, or every fit after a
     drag frames the step against a column that is no longer there. */
  it('is the width the canvas frames against, once one has been dragged', () => {
    expect(inspectorWidthPx(1440, 640)).toBe(640);
    expect(inspectorWidthPx(1440, null)).toBe(inspectorWidthPx(1440));
    expect(inspectorWidthPx(1440, undefined)).toBe(inspectorWidthPx(1440));
    // …and it is clamped on the way through, so a width restored from a wider
    // monitor cannot frame the step against a canvas that does not exist.
    expect(inspectorWidthPx(1024, 720)).toBe(1024 - CANVAS_MIN_PX);
  });
});

describe('the insert-data dock (design spec)', () => {
  it('costs the canvas nothing when closed — off by default', () => {
    expect(insertPickerDockInsetPx(false)).toBe(0);
  });

  it('costs its own width plus one gutter when open', () => {
    expect(insertPickerDockInsetPx(true)).toBe(DOCK_WIDTH_PX + FLOAT_INSET_PX);
  });

  /* "Done when… the canvas offset is correct with dock + inspector + Composer
     dock all open". `gridRight`/`boxLeft` stand in for what a
     real `getBoundingClientRect()` pair would read with the Composer dock
     open — `canvasFitWidthPx` never measures the Composer itself, so any
     numbers exercise the same arithmetic a live measurement would. */
  it('subtracts the inspector and the dock once each — never double-shifted', () => {
    const gridRight = 1920;
    // Stands in for the Composer dock's own track (`CHAT_DOCK_PX`) having
    // pushed the canvas wrapper's left edge over.
    const boxLeft = CHAT_DOCK_PX;
    const viewportWidth = 1920;
    const inspectorW = inspectorWidthPx(viewportWidth); // never dragged

    const neitherOpen = canvasFitWidthPx(gridRight, boxLeft, viewportWidth, null, false);
    const dockOpen = canvasFitWidthPx(gridRight, boxLeft, viewportWidth, null, true);

    expect(neitherOpen).toBe(gridRight - inspectorW - boxLeft);
    // The dock costs exactly its own inset on top of the inspector-only
    // width — not the inspector's width counted twice, and not the dock
    // folded into `inspectorWidthPx` (which stays a pure function of the
    // viewport and a drag, with no dock term at all — see its own signature).
    expect(dockOpen).toBe(neitherOpen - insertPickerDockInsetPx(true));
    expect(dockOpen).toBe(gridRight - inspectorW - (DOCK_WIDTH_PX + FLOAT_INSET_PX) - boxLeft);
  });

  it('still honours a dragged inspector width alongside the dock', () => {
    const dragged = 520;
    const width = canvasFitWidthPx(1920, 320, 1920, dragged, true);
    expect(width).toBe(1920 - dragged - (DOCK_WIDTH_PX + FLOAT_INSET_PX) - 320);
  });
});

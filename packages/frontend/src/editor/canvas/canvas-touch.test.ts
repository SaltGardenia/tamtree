import { describe, expect, it } from 'vitest';

import {
  FRAME_HEADER_COUNTER_CAP,
  MAX_COUNTER_SCALE,
  TAP_FLOOR_PX,
  counterScale,
  counterScaleStyle,
} from './canvas-touch';
import { FRAME_HEADER } from '../subflow/subflow-projection';
import { LABEL_COLLAPSE_ZOOM } from './tiles';

describe('counterScale', () => {
  it('leaves a control alone at or above zoom 1 — it already clears the floor', () => {
    expect(counterScale(1)).toBe(1);
    expect(counterScale(1.8)).toBe(1);
  });

  it('undoes the zoom below 1, so a 44px control paints at 44px', () => {
    // The measured case: `fitView` lands on ~0.65 in iPad portrait, where the
    // expand pill came out at 28.9px before this existed.
    const scale = counterScale(0.65);
    expect(TAP_FLOOR_PX * 0.65 * scale).toBeCloseTo(TAP_FLOOR_PX, 5);
  });

  it('clamps rather than growing without bound as the canvas zooms out', () => {
    expect(counterScale(0.1)).toBe(MAX_COUNTER_SCALE);
    expect(counterScale(0)).toBe(MAX_COUNTER_SCALE);
    expect(counterScale(Number.NaN)).toBe(1);
  });

  it('honours a caller’s cap for a control inside a fixed-height box', () => {
    expect(counterScale(0.2, FRAME_HEADER_COUNTER_CAP)).toBe(FRAME_HEADER_COUNTER_CAP);
  });

  /* The frame header's cap is what keeps its two buttons inside the bar they
     sit in. Asserted against the constant, not a copy of 56: raising
     `FRAME_HEADER` has to raise the cap with it. */
  it('never lets a frame-header control outgrow the header', () => {
    for (const zoom of [1, 0.8, LABEL_COLLAPSE_ZOOM, 0.3]) {
      const painted = TAP_FLOOR_PX * counterScale(zoom, FRAME_HEADER_COUNTER_CAP);
      expect(painted).toBeLessThanOrEqual(FRAME_HEADER);
    }
  });

  it('carries the scale and its origin as custom properties', () => {
    const style = counterScaleStyle(1.54, 'left center') as Record<string, string>;
    expect(style['--canvas-counter']).toBe('1.54');
    expect(style['--canvas-counter-origin']).toBe('left center');
  });
});

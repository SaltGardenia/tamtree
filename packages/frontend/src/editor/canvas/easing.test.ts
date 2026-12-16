import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, expect, it } from 'vitest';

import { EASE_STANDARD, cubicBezier } from './easing';

const tokens = readFileSync(resolve(process.cwd(), 'src/editor/tokens.css'), 'utf8');

describe('cubicBezier', () => {
  it('is pinned at both ends, and clamps outside them', () => {
    const ease = cubicBezier(0.2, 0.6, 0.3, 1);
    expect(ease(0)).toBe(0);
    expect(ease(1)).toBe(1);
    expect(ease(-0.5)).toBe(0);
    expect(ease(1.5)).toBe(1);
  });

  it('is the identity for the linear curve, without solving for it', () => {
    const linear = cubicBezier(0.25, 0.25, 0.75, 0.75);
    for (const t of [0.1, 0.33, 0.5, 0.9]) expect(linear(t)).toBeCloseTo(t, 12);
  });

  it('solves x(t) to the precision an animation could ever show', () => {
    // `ease-in-out` — symmetric, so its own midpoint is the check that the
    // Newton solve landed rather than merely got close.
    const easeInOut = cubicBezier(0.42, 0, 0.58, 1);
    expect(easeInOut(0.5)).toBeCloseTo(0.5, 9);
    // …and monotonic across the range, which is what "no stutter" means here.
    let last = 0;
    for (let t = 0.02; t <= 1; t += 0.02) {
      const value = easeInOut(t);
      expect(value).toBeGreaterThan(last);
      last = value;
    }
  });

  it('front-loads the standard curve, as an ease-out should', () => {
    // Past halfway by the time a third of the duration has gone: the panel and
    // the canvas both arrive early and settle, rather than coasting in.
    expect(EASE_STANDARD(1 / 3)).toBeGreaterThan(0.5);
    expect(EASE_STANDARD(0.9)).toBeGreaterThan(0.97);
  });

  /* The whole point of the module: one curve, written twice because CSS and
     React Flow cannot share a value. */
  it('is the curve `--motion-easing-standard` declares', () => {
    expect(tokens).toContain('--motion-easing-standard: cubic-bezier(0.2, 0.6, 0.3, 1);');
  });
});

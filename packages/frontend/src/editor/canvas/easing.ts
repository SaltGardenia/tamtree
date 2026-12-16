/**
 * `cubic-bezier()` as a JS function, so a CSS transition and a JS-driven
 * animation can be given the *same* curve rather than two curves that are
 * nearly the same.
 *
 * The step panel is the reason this exists. Its drawer is a CSS width
 * transition on `--motion-easing-standard`; the canvas pans alongside it
 * through React Flow, which takes an `ease` callback and otherwise applies
 * d3's cubic-in-out. Two eased motions of the same length, starting together
 * and ending together on different curves, read as one of them lagging — the
 * eye catches the disagreement in the middle even though both ends line up.
 *
 * The solve is Newton-Raphson on x(t), which is what browsers do. Eight
 * iterations is far past what an animation can show: the residual after four is
 * already below a thousandth of the curve's range, and this is called once per
 * frame on a 200ms move.
 */

/** One axis of the curve, in Bernstein form with=0 and=1. */
const axis = (t: number, a: number, b: number) =>
  ((1 - 3 * b + 3 * a) * t + (3 * b - 6 * a)) * t * t + 3 * a * t;

/** d/dt of `axis`, for the Newton step. */
const slope = (t: number, a: number, b: number) =>
  3 * (1 - 3 * b + 3 * a) * t * t + 2 * (3 * b - 6 * a) * t + 3 * a;

/**
 * The easing named by `cubic-bezier(x1, y1, x2, y2)`, as `progress → eased`.
 *
 * Control points are the CSS ones: = (x1, y1), = (x2, y2), with the
 * endpoints fixed at (0,0) and (1,1). `x1`/`x2` must be within [0, 1] for the
 * curve to be a function of time — CSS requires the same.
 */
export function cubicBezier(
  x1: number,
  y1: number,
  x2: number,
  y2: number,
): (progress: number) => number {
  // A straight line needs no solving, and `slope` is zero along it — which is
  // the one input that would divide by zero below.
  if (x1 === y1 && x2 === y2) return (progress) => progress;
  return (progress) => {
    if (progress <= 0) return 0;
    if (progress >= 1) return 1;
    let t = progress; // x ≈ t is a good enough first guess for any usable curve
    for (let i = 0; i < 8; i++) {
      const dx = axis(t, x1, x2) - progress;
      const d = slope(t, x1, x2);
      if (d === 0) break;
      t -= dx / d;
    }
    return axis(t, y1, y2);
  };
}

/** `--motion-easing-standard` from `editor/tokens.css` — the curve the canvas
 *  moves on, in both CSS and JS. `easing.test.ts` holds the two together. */
export const EASE_STANDARD = cubicBezier(0.2, 0.6, 0.3, 1);

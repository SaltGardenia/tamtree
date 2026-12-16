/**
 * Several connections arriving at one input.
 *
 * Two edges that end at the same handle must meet — that is geometry, not a
 * bug. What is a bug is *where* they meet. `getSmoothStepPath` bends every edge
 * at the midpoint of its run, so an Approval's `approved` and `rejected` ports
 * feeding one step both turn halfway across and then travel the remaining few
 * hundred pixels as one line: a workflow with two branches that draws as a
 * workflow with one, and no way for the reader to tell which is which.
 *
 * The label made it worse. `getSmoothStepPath` returns the label anchor at the
 * *average* of the two ends' y — which, for two edges that share a target, is
 * the same y within half a port's spacing. The two chips landed on top of each
 * other, and the one underneath was unreadable.
 *
 * So for edges that converge, and only for those:
 *
 * - **the bend moves to the end of the run**, staggered so no two edges turn at
 *   the same x. Each one travels at its own port's height for nearly the whole
 *   distance and shares only the last few dozen pixels with its neighbours;
 * - **the chip sits on that run** rather than at the averaged midpoint, which
 *   puts it at the source port's own height — and ports are, by construction,
 *   spaced apart.
 *
 * Everything here is pure, and nothing applies to an edge that converges with
 * nothing: a canvas without this shape draws exactly as it did.
 */

/** How far before the target the first converging edge turns. Enough that the
 *  bend clears the arrowhead (7×9) and its own corner radius (12). */
const TAIL_PX = 28;
/** The gap between one converging edge's turn and the next one's. A little more
 *  than the corner radius, so two bends read as two rather than as a stair. */
const TAIL_STEP_PX = 26;
/** Below this the run is too short to stagger inside: the bends would crowd the
 *  ports at both ends and read worse than the midpoint they replaced. */
const MIN_RUN_PX = 120;

/** Which of the edges landing on one handle this is. */
export interface ConvergeLane {
  index: number;
  count: number;
}

interface LaneEdge {
  id: string;
  target: string;
  targetHandle?: string | null;
}

/**
 * The edges that share an input handle with at least one other, indexed within
 * their group.
 *
 * Keyed by handle rather than by node: two edges into a Merge's `a` and `b`
 * arrive at different points and never needed this. Order is the order the
 * edges are given, which is the definition's own connection order — stable
 * across renders, and stable across a reload, which is what stops the lanes
 * swapping under a reader who did nothing.
 */
export function convergeLanes(edges: readonly LaneEdge[]): Map<string, ConvergeLane> {
  const byHandle = new Map<string, string[]>();
  for (const edge of edges) {
    const key = `${edge.target} ${edge.targetHandle ?? 'in-main'}`;
    const group = byHandle.get(key);
    if (group) group.push(edge.id);
    else byHandle.set(key, [edge.id]);
  }
  const lanes = new Map<string, ConvergeLane>();
  for (const group of byHandle.values()) {
    if (group.length < 2) continue;
    group.forEach((id, index) => lanes.set(id, { index, count: group.length }));
  }
  return lanes;
}

/**
 * Where along the run this lane turns, as `getSmoothStepPath`'s `stepPosition`
 * (0 = at the source, 1 = at the target).
 *
 * `undefined` where the default midpoint should stand: no lane, a run too short
 * to stagger inside, or an edge that goes backwards — a target to the *left* of
 * its source takes a different path shape entirely, and a step position tuned
 * for the forward case would put its bend behind the reader's back.
 */
export function laneStepPosition(
  lane: ConvergeLane | undefined,
  sourceX: number,
  targetX: number,
): number | undefined {
  if (!lane) return undefined;
  const run = targetX - sourceX;
  if (run < MIN_RUN_PX) return undefined;
  const inset = TAIL_PX + lane.index * TAIL_STEP_PX;
  // Never before the halfway point: past that the stagger stops being a stagger
  // and starts being the midpoint it replaced, approached from the other side.
  return Math.max(0.5, 1 - inset / run);
}

/** Kept clear between a chip and its own lane's turn, so the chip never sits on
 *  the corner or past it, out on the stretch every lane shares. */
const CHIP_BEND_MARGIN_PX = 10;

/**
 * Where this lane's chips go: a slot of its own along the run, at its own
 * port's height.
 *
 * **Height alone is not enough**, which is the thing worth writing down. Ports
 * on a 60px tile sit about 20px apart, and a chip is about 22px tall — so two
 * chips at two adjacent ports touch wherever along the line you put them. The
 * separation that actually works is horizontal, so the lanes take slots evenly
 * spread across the run: lane 0 rightmost, because lane 0 also turns last, and
 * a chip should never end up beyond its own bend on the stretch the lanes
 * share.
 *
 * `null` where `getSmoothStepPath`'s own anchor should stand — the same three
 * cases as `laneStepPosition`, since the run this measures is the one the step
 * position created.
 */
export function laneLabelAnchor(
  lane: ConvergeLane | undefined,
  sourceX: number,
  sourceY: number,
  targetX: number,
): { x: number; y: number } | null {
  const step = laneStepPosition(lane, sourceX, targetX);
  if (step === undefined || !lane) return null;
  const run = targetX - sourceX;
  const slot = (lane.count - lane.index - 0.5) / lane.count;
  const bendX = sourceX + run * step;
  return {
    x: Math.min(sourceX + run * slot, bendX - CHIP_BEND_MARGIN_PX),
    y: sourceY,
  };
}

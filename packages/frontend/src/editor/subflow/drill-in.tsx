/**
 * drill-in — following a sub-workflow reference into the child flow, and
 * finding the way back (workflow-v3 phase 2).
 *
 * Before this, the only way into a child flow was an anchor with
 * `target="_blank"`: a new browser tab, no trail, and nothing linking the child
 * back to the parent that runs it. n8n's equivalent has led both ways for
 * years — parent execution to child, child back to parent — so this is the
 * half of phase 2 that is catching up rather than leapfrogging.
 *
 * The trail rides in `location.state` while the *route* stays real
 * (`/flows/<id>/edit`), so browser back, refresh and a pasted URL all still
 * mean what they mean. A refresh loses the trail and lands on a plain editor,
 * which is the honest outcome: the crumbs describe how *this tab* got here,
 * not a property of the flow.
 *
 * Depth is naturally bounded at three by the engine's own nesting limit.
 *
 * The viewport travels with each step so returning to a parent restores the
 * canvas you left rather than re-fitting it — coming back to a different view
 * of your own workflow reads as having lost your place. It is collected
 * through a context rather than prop-drilled through `ParamPanel` into each
 * control, and the context has a working default, so a control still renders
 * outside the canvas (its own tests do exactly that).
 */

import { createContext, useContext, useMemo, type ReactNode } from 'react';
import { Link } from 'react-router';

/** One flow on the way down: which flow, what it is called, which step was
 *  followed out of it, and where its canvas was sitting. */
export interface TrailStep {
  readonly flowId: string;
  readonly flowName: string;
  /** The step whose reference was followed — reselected on the way back, so
   *  returning lands on the node you left rather than on nothing. */
  readonly stepId?: string;
  readonly viewport?: { x: number; y: number; zoom: number };
}

/** What `location.state` carries between editors. */
export interface DrillInState {
  readonly trail?: readonly TrailStep[];
  /** Set by a breadcrumb going back, and consumed once on arrival. */
  readonly viewport?: { x: number; y: number; zoom: number };
}

interface DrillInValue {
  readonly flowId: string;
  readonly flowName: string;
  readonly trail: readonly TrailStep[];
  /** The step the inspector is open on — the one whose reference is about to
   *  be followed, and the one to reselect on the way back. The canvas knows
   *  it; the control being rendered inside the panel does not. */
  readonly stepId?: string;
  readonly getViewport: () => TrailStep['viewport'];
}

/** The default is deliberately inert rather than absent: a param control
 *  rendered outside the editor still links to the child, it just carries no
 *  trail. Throwing here would make every control's unit test mount a canvas. */
const DrillInContext = createContext<DrillInValue | null>(null);

export function DrillInProvider({
  flowId,
  flowName,
  trail,
  stepId,
  getViewport,
  children,
}: DrillInValue & { children: ReactNode }) {
  const value = useMemo(
    () => ({ flowId, flowName, trail, stepId, getViewport }),
    [flowId, flowName, trail, stepId, getViewport],
  );
  return <DrillInContext.Provider value={value}>{children}</DrillInContext.Provider>;
}

/**
 * `to`/`state` for a link that opens `childFlowId`, pushing the flow we are
 * leaving onto the trail — including the step being followed, so the crumb
 * back can reselect it.
 *
 * Returns `state: undefined` outside the editor, which makes the link an
 * ordinary in-app navigation rather than a broken one.
 */
export function useDrillInLink(
  childFlowId: string,
  childNodeId?: string,
): { to: string; state?: DrillInState } {
  const context = useContext(DrillInContext);
  if (!context) return { to: drillInPath(childFlowId, childNodeId) };
  return drillInTarget({ from: context, childFlowId, childNodeId });
}

function drillInPath(childFlowId: string, childNodeId?: string): string {
  return childNodeId
    ? `/flows/${childFlowId}/edit?node=${encodeURIComponent(childNodeId)}`
    : `/flows/${childFlowId}/edit`;
}

/**
 * The same target, built without a hook.
 *
 * `FlowCanvas` needs this for a *tapped projected node* — it holds the trail
 * pieces itself (it is what provides them), and it cannot call a hook once per
 * node in a click handler.
 */
export function drillInTarget({
  from,
  childFlowId,
  childNodeId,
}: {
  from: {
    flowId: string;
    flowName: string;
    trail: readonly TrailStep[];
    stepId?: string;
    getViewport: () => TrailStep['viewport'];
  };
  childFlowId: string;
  childNodeId?: string;
}): { to: string; state: DrillInState } {
  const step: TrailStep = {
    flowId: from.flowId,
    flowName: from.flowName,
    stepId: from.stepId,
    viewport: from.getViewport(),
  };
  return { to: drillInPath(childFlowId, childNodeId), state: { trail: [...from.trail, step] } };
}

/**
 * The trail as breadcrumb segments, each one a real link back.
 *
 * The step's id goes in the URL (`?node=`) rather than in state so the crumb
 * survives being copied, while the viewport — which is about *this* tab's
 * scroll position and means nothing to anyone else — goes in state. Each crumb
 * carries the trail truncated to its own depth, so going back two levels and
 * then forward again does not resurrect the branch you left.
 */
export function trailCrumbs(
  trail: readonly TrailStep[],
): { to: string; label: string; state: DrillInState }[] {
  return trail.map((step, index) => ({
    to: step.stepId
      ? `/flows/${step.flowId}/edit?node=${encodeURIComponent(step.stepId)}`
      : `/flows/${step.flowId}/edit`,
    label: step.flowName,
    state: { trail: trail.slice(0, index), viewport: step.viewport },
  }));
}

/**
 * The inspector's "open the child" link, shared by the Loop-body and Crew
 * reference controls.
 *
 * It used to be an `<a target="_blank">` in both: a new tab, no trail, and no
 * way back short of the browser's own. In-app now, carrying the trail — and
 * still an anchor underneath, so ⌘-click and middle-click open a new tab for
 * anyone who wants one.
 */
export function OpenChildLink({
  childFlowId,
  label,
  className,
}: {
  childFlowId: string;
  label: string;
  className?: string;
}) {
  const { to, state } = useDrillInLink(childFlowId);
  return (
    <Link to={to} state={state} className={className}>
      {label}
    </Link>
  );
}

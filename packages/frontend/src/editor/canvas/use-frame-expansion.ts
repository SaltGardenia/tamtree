import { useCallback, useEffect, useRef, useState, type MutableRefObject } from 'react';

import { readExpandedSteps, writeExpandedSteps } from '../subflow/subflow-expansion';
import type { FrameOrigin } from '../subflow/subflow-projection';


/** How long the canvas animates an expand or a collapse for. A shade past the
 *  `moderate` token the transition itself runs on, so the class outlives the
 *  motion rather than cutting it off at the last frame. */
const REFLOW_SETTLE_MS = 420;

/** How long a frame stays mounted while it shrinks. A shade under the settle
 *  window, so the swap to a tile lands while the transition is still in force
 *  rather than a frame after it has been switched off. */
const COLLAPSE_HOLD_MS = 340;

/** The resting value of `collapsing` — a shared empty rather than a fresh
 *  `new Set()` per render, which would make every memo that depends on it
 *  re-run forever. */
const EMPTY_IDS: ReadonlySet<string> = new Set<string>();

/** What the canvas hands the frame expansion. */
export interface FrameExpansionInput {
  flowId: string;
  /** Each open frame's pinned origin; a finished collapse forgets it. */
  frameOrigins: MutableRefObject<Map<string, { childId: string; origin: FrameOrigin }>>;
}

/** Which child-flow steps are open as frames (remembered per flow), and the
 *  motion of opening and closing one: the settle window the canvas animates
 *  in, the frames still shrinking before they unmount, and the frame still
 *  owed a `fitView`. */
export function useFrameExpansion({ flowId, frameOrigins }: FrameExpansionInput) {
  /* Which child-flow steps are expanded into a frame. Component state,
     deliberately outside the history reducer — expanding is a way of looking at
     a flow, not a change to it, so it never enters the undo stack, never sets
     `pendingCommit`, and survives an undo that would otherwise close it. */
  const [expandedSteps, setExpandedSteps] = useState<ReadonlySet<string>>(() =>
    readExpandedSteps(flowId),
  );
  useEffect(() => {
    writeExpandedSteps(flowId, expandedSteps);
  }, [flowId, expandedSteps]);
  /* Read by `toggleExpanded`, which must not take `expandedSteps` as a
     dependency: it is handed to every tile through `canvasActions`, and
     re-creating it on each expand would re-render the whole canvas mid-motion. */
  const expandedStepsRef = useRef(expandedSteps);
  expandedStepsRef.current = expandedSteps;

  /* The step whose frame we still owe a `fitView`. A frame is often much wider
     than the tile it replaces, so without this its header — the collapse and
     edit controls, the only way back out — can open past the edge of the
     viewport. Set on expand, cleared once the frame exists and has been
     framed. */
  const pendingFit = useRef<string | null>(null);

  /* A frame opening or closing moves a lot of canvas at once: the step becomes
     a box several hundred pixels across, and every neighbour after it steps
     aside (`subflow-reflow.ts`). Done as a jump cut it is genuinely hard to
     read — the eye has nothing to follow, and the step you pressed is not
     obviously the one that grew.

     So the nodes get a transition, but only for as long as the change takes to
     settle. Standing on it would put a 350ms lag on every drag, which is the
     exact complaint `transition-[width]` is suppressed for while the inspector
     grip is held. The window is opened here and shut by the timer below; the
     CSS hangs off `data-settling` on the wrapper. */
  const [settling, setSettling] = useState(false);
  const settleTimer = useRef<number | null>(null);
  useEffect(
    () => () => {
      if (settleTimer.current !== null) clearTimeout(settleTimer.current);
    },
    [],
  );
  const settleReflow = useCallback(() => {
    if (settleTimer.current !== null) clearTimeout(settleTimer.current);
    setSettling(true);
    settleTimer.current = window.setTimeout(() => {
      settleTimer.current = null;
      setSettling(false);
    }, REFLOW_SETTLE_MS);
  }, []);

  /* Frames that are shutting but not yet shut.
     Expanding and collapsing were not the same movement, and collapsing was the
     harsher one for a reason no amount of easing would fix: the step left
     `expandedSteps` in a single frame, so React Flow re-typed it to a tile,
     dropped its explicit width and height, and unmounted every projected child
     at once. **An unmount cannot be transitioned.** Only the neighbours sliding
     back was animated, which is exactly the half that made it read as a snap.
     So a collapse now shrinks first and unmounts after: for the length of the
     motion the frame is still a frame, sized down to a tile, with its contents
     fading; the swap happens at the end, between two boxes of the same size. */
  const [collapsing, setCollapsing] = useState<ReadonlySet<string>>(EMPTY_IDS);
  const closeTimers = useRef(new Map<string, number>());
  useEffect(
    () => () => {
      for (const timer of closeTimers.current.values()) clearTimeout(timer);
      closeTimers.current.clear();
    },
    [],
  );

  const toggleExpanded = useCallback(
    (stepId: string) => {
      settleReflow();
      const pending = closeTimers.current.get(stepId);
      if (pending !== undefined) {
        // Re-expanded mid-collapse: call the shutter off and stay open.
        clearTimeout(pending);
        closeTimers.current.delete(stepId);
        setCollapsing((current) => {
          const next = new Set(current);
          next.delete(stepId);
          return next;
        });
        return;
      }

      if (!expandedStepsRef.current.has(stepId)) {
        pendingFit.current = stepId;
        setExpandedSteps((current) => new Set(current).add(stepId));
        return;
      }

      pendingFit.current = null;
      setCollapsing((current) => new Set(current).add(stepId));
      closeTimers.current.set(
        stepId,
        window.setTimeout(() => {
          closeTimers.current.delete(stepId);
          setCollapsing((current) => {
            const next = new Set(current);
            next.delete(stepId);
            return next;
          });
          setExpandedSteps((current) => {
            const next = new Set(current);
            next.delete(stepId);
            return next;
          });
          /* Collapsing forgets the origin, so re-expanding frames the child
             against where it sits *now*. Without this a child laid out somewhere
             new would keep framing loosely against a position it left. */
          frameOrigins.current.delete(stepId);
        }, COLLAPSE_HOLD_MS),
      );
    },
    [settleReflow],
  );

  return { expandedSteps, pendingFit, settling, collapsing, toggleExpanded };
}

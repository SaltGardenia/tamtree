import type { ComponentProps, ReactNode } from 'react';

import { FlowIssuesBanner } from '../../editor/FlowIssuesBanner';
import { GateStatusBanner } from '../../editor/run/GateStatusBanner';
import { FLOAT_TOP_CLASS } from '../../editor/steppanel/inspector-layout';
import { cn } from '../../lib/ui/utils';

/* The pill the two floating clusters share. Translucent over the canvas so it
   reads as chrome laid on the workflow rather than a bar the workflow was cut
   to fit, which is the whole point of the mode. */
/* `top-6`, not `top-3`: the same inset the step panel's card floats at, so
   every floating section in the editor shares one top edge (see
   `FLOAT_TOP_CLASS`). */
const PILL =
  'pointer-events-auto flex items-center gap-2 rounded-full ' +
  'border border-line-2 bg-surface/95 px-2 py-1 shadow-pop backdrop-blur';

/** What the editor page hands the chrome over its canvas. */
export interface EditorCanvasOverlayProps {
  focusMode: boolean;
  issuesBanner: ComponentProps<typeof FlowIssuesBanner>;
  gateBanner: ComponentProps<typeof GateStatusBanner>;
  /** The toolbar's clusters, floated as two pills in focus mode. */
  identity: ReactNode;
  actions: ReactNode;
}

/** Chrome that floats over the canvas. Handed to `FlowCanvas` rather than
 *  rendered by the page, because it belongs to the canvas *column* and not to
 *  the editor: the step panel is a column beside it, and a layer spanning the
 *  whole editor would centre these banners across the panel too and land the
 *  right-hand pill cluster on the panel's own header. */
export function EditorCanvasOverlay({ focusMode, issuesBanner, gateBanner, identity, actions }: EditorCanvasOverlayProps) {
  return (
    <>
      {/* The second half: the refusal and gate banners float over the canvas
          top edge instead of pushing it down. In focus mode they clear the
          floating pills rather than landing on them — the pills own `top-3`,
          so the banners start below the row they occupy. `z-30` puts them
          under those pills, which is the right loser for an overlap: Publish
          and the run state must stay reachable while a banner is up. */}
      <div
        className={cn(
          'pointer-events-none absolute inset-x-3 z-30 flex flex-col items-center gap-2',
          // In focus mode the banners clear the pill row, which now starts a
          // gutter lower than it did; otherwise they float at the shared edge.
          focusMode ? 'top-16' : FLOAT_TOP_CLASS,
        )}
      >
        <FlowIssuesBanner {...issuesBanner} />
        <GateStatusBanner {...gateBanner} />
      </div>
      {focusMode && (
        /* `pointer-events-none` on the layer, `auto` on each pill: the canvas
            underneath must stay pannable everywhere the pills are not. */
        <div className={`pointer-events-none absolute inset-x-3 ${FLOAT_TOP_CLASS} z-40 flex items-start justify-between gap-3`}>
          {/* One row, not two pills each placed on its own: the actions keep
              their width and the identity gives way (its name truncates),
              where a fixed 48 % cap let the right pill land on the left one
              and cut "Step-by-step" to "Ste". */}
          <div className={`${PILL} min-w-0 overflow-hidden`}>{identity}</div>
          <div className={`${PILL} shrink-0`}>{actions}</div>
        </div>
      )}
    </>
  );
}

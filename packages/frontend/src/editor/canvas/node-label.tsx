/**
 * The label stack under a canvas tile — the one place its type is decided.
 *
 * "Workflow Canvas 03"'s node treatment is a 60px tile with the name as **plain
 * text** beneath it (no pill, no background, no border) and at most a couple of
 * quiet meta lines under that. `TamtreeNode` has drawn it since
 * gave the crew member the same drawing, and two label stacks agreeing by
 * coincidence is exactly how the three-colours bug happened — three surfaces
 * each picked their own value for one thing and drifted.
 *
 * So the *type* lives here and both nodes spell it from these. Deliberately
 * constants and two small components rather than one `<NodeLabel>` that takes
 * everything: a step's stack is a precedence ladder (running elapsed → last-run
 * telemetry → subtitle → error card) that only `TamtreeNode` has the inputs
 * for, and a member's is a name and one line. Sharing the *shape* is right;
 * sharing a component with eleven optional props would be a second, worse
 * `TamtreeNode`.
 */

import { cn } from '../../lib/ui/utils';
import { TILE_SIZE } from './tiles';

/** How wide a name or meta line may run before it truncates. Wider than the
 *  60px tile on purpose — the label is what makes a canvas readable, and
 *  clipping it to the tile would cost more than the ragged edge does — but
 *  capped, because two names running together is what actually makes a canvas
 *  unreadable. */
export const NODE_LABEL_MAX_CLASS = 'max-w-[150px]';

/** The gap between the tile's bottom edge and the first line under it. */
export const NODE_LABEL_TOP_PX = TILE_SIZE + 10;

/** The name itself. Plain text: no pill, no background, no border. */
export const NODE_NAME_CLASS = 'text-sm font-bold leading-none tracking-[-0.01em] text-ink';

/** A quiet line under the name — a step's subtitle, a member's role. */
export const NODE_META_CLASS = cn(NODE_LABEL_MAX_CLASS, 'truncate text-xs font-medium text-ink-3');

/**
 * The positioned column the name and its meta lines sit in.
 *
 * `pointer-events-none` because a label is a caption, not a target: the tile
 * above it is what you click, and a name wide enough to overlap its neighbour
 * must not be able to steal that neighbour's click. Children that *are*
 * interactive (a rename field, an error card's link) re-enable it themselves.
 */
export function NodeLabelStack({
  children,
  className,
}: {
  children: React.ReactNode;
  className?: string;
}) {
  return (
    <div
      className={cn(
        'pointer-events-none absolute left-1/2 z-[3] flex -translate-x-1/2 flex-col items-center gap-[2px]',
        className,
      )}
      style={{ top: NODE_LABEL_TOP_PX }}
    >
      {children}
    </div>
  );
}

/** One meta line, truncated with its full text in the tooltip. */
export function NodeMetaLine({
  children,
  title,
  className,
}: {
  children: React.ReactNode;
  title?: string;
  className?: string;
}) {
  return (
    <span title={title} className={cn(NODE_META_CLASS, className)}>
      {children}
    </span>
  );
}

/**
 * The run drawer's frame: a header bar, a drag handle, and the room the tree
 * and its detail pane will occupy.
 *
 * This is — the frame only. It replaces `OutputDrawer`, the strip that
 * floated over the canvas foot and printed one node's ports as raw JSON. Two
 * things change beyond the styling, and both are the point:
 *
 * 1. **It is a row, not an overlay.** The canvas column is a flex column and
 *    this is its last child, so the graph shrinks to make room instead of
 *    hiding underneath. Same decision the inspector made, same reason: a run
 *    view laid over the workflow makes inspecting a run feel like leaving it.
 * 2. **It is about the run, not the selected node.** The old drawer appeared
 *    only when a node with output happened to be selected. This one is the
 *    run's own surface, and the selection moves *within* it.
 *
 * Where it mounts, how tall it is, and how much of its right edge the step
 * panel has taken are `drawer-layout.ts`'s answers, and its state is
 * `useRunDrawer`'s — see that file for why the state is not in here.
 */

import { ChevronDown, ChevronUp, Maximize2, Minimize2 } from 'lucide-react';

import { cn } from '../../lib/ui/utils';
import {
  DRAWER_COLLAPSED_PX,
  drawerRowHeight,
  isOverlayMode,
  type RunDrawerMode,
} from './drawer-layout';

/** The shortcut that expands this drawer, as the tooltip prints it. A bare
 *  `F` stood aside for text input — correctly — which killed it in the one
 *  state it was for: selecting a step autofocuses the inspector's textarea, so
 *  the keyboard route to expand was dead the moment you clicked the step you
 *  wanted to look at. The listener is in `FlowCanvas`; the reasoning is there
 *  too, and this constant is what stops the tooltip drifting from it.
 *
 *  Printed with `⌘` on every platform, as `CommandPalette` already does — the
 *  app has no platform sniffing and one invented here would be the only one. */
const EXPAND_HINT = '⌘⇧F';

export interface RunDrawerProps {
  mode: RunDrawerMode;
  height: number;
  resizing: boolean;
  onModeChange: (mode: RunDrawerMode) => void;
  onToggleExpand: () => void;
  onStartResize: (event: React.PointerEvent) => void;
  /** Double-clicking the grip puts this dock back to its default height. */
  onResetLayout: () => void;
  /** The width the open step panel has taken off this drawer's right edge —
   *  `drawerRightInset`'s answer, and the reason the panel can run to the
   *  floor. A CSS length, so it tracks a dragged `--inspector-w` without this
   *  component re-rendering. */
  rightInset?: string;
  /** What the header says this drawer is showing — a run's name or status. */
  title: string;
  /** The drawer has two views now, and a region called "Run" while it is
   *  showing a list of them is the wrong landmark to land on. Defaults to the
   *  name it has always had. */
  ariaLabel?: string;
  /** The run's one-line summary, beside the title rather than inside it —
   *  "Run" names the surface and stays one short, stable word, while these five
   *  facts change on every run. They share the header's left half and truncate
   *  there rather than pushing the centred collapse control off centre. */
  subtitle?: React.ReactNode;
  /** Right-hand header slot: the run's own chips and controls. */
  headerAccessory?: React.ReactNode;
  /** The tree and detail pane. Not rendered while collapsed — a
   *  collapsed drawer that still mounted its body would keep fetching and
   *  re-rendering a surface nobody can see. */
  children?: React.ReactNode;
}

export function RunDrawer({
  mode,
  height,
  resizing,
  onModeChange,
  onToggleExpand,
  onStartResize,
  onResetLayout,
  rightInset = '0px',
  title,
  ariaLabel = 'Run',
  subtitle,
  headerAccessory,
  children,
}: RunDrawerProps) {
  const overlay = isOverlayMode(mode);
  const collapsed = mode === 'collapsed';

  return (
    <section
      aria-label={ariaLabel}
      className={cn(
        'flex min-h-0 shrink-0 flex-col border-t border-line bg-surface',
        // Expanded leaves the column and covers the editor — side panel
        // included, which is the whole reason it is positioned against the
        // editor grid rather than against the canvas.
        //
        // `z-40`, above the inspector's `z-30`. The inspector is rendered after
        // this in the tree, so at an equal z-index it would paint on top and
        // "expanded" would mean "expanded, with the step panel still over it".
        overlay && 'absolute inset-0 z-40 border-t-0',
        // The drawer settles into a new height like the inspector does, but
        // *not* while a drag is in flight: a transition during a pointer-move
        // makes the edge lag the cursor, which reads as a broken grab.
        //
        // `margin-right` rides the same transition so the drawer's edge and the
        // panel's arrive together — the panel animates its width over the same
        // token, and two surfaces sharing one corner have to move as one thing
        // or the corner flashes empty on the way.
        !resizing && !overlay && 'transition-[height,margin-right] duration-short ease-standard',
      )}
      style={
        overlay ? undefined : { height: drawerRowHeight(mode, height), marginRight: rightInset }
      }
    >
      {/* The grab edge. Its own element rather than a border on the section so
          it can be 5px of hit area over a 1px line — a 1px drag target is a
          target you miss. Docked only: there is nothing to resize when the
          drawer is a header bar, and nothing above it when it is the window. */}
      {mode === 'docked' && (
        <div
          role="separator"
          aria-orientation="horizontal"
          aria-label="Resize run drawer"
          /* Double-click resets *this* dock, not every dock — the near
             universal splitter gesture, and the one place a dragged-to-nothing
             drawer is easiest to fix is the edge you dragged. "Every dock" is
             the toolbar's Reset layout, which is a deliberate, named action
             rather than something you can trip over with a stray double-click.
             The `title` is the only place the gesture is discoverable; a 5px
             strip has nowhere to write on. */
          title="Drag to resize · double-click to reset"
          onPointerDown={onStartResize}
          onDoubleClick={onResetLayout}
          className={cn(
            '-mt-[3px] h-[5px] shrink-0 cursor-row-resize',
            'hover:bg-brand-soft-2',
            resizing && 'bg-brand-soft-2',
          )}
        />
      )}

      <header
        className="flex shrink-0 items-center gap-2 px-3"
        style={{ height: DRAWER_COLLAPSED_PX }}
      >
        {/* Two equal halves around a centred control. `flex-1` on both sides
            rather than an absolutely-placed handle: geometry does the centring,
            so the grabber cannot drift onto the headline as the bar narrows —
            the headline truncates inside its own half instead. */}
        <div className="flex min-w-0 flex-1 items-center gap-2">
          <span className="text-sm font-semibold text-ink">{title}</span>
          {subtitle && <div className="flex min-w-0 items-center">{subtitle}</div>}
        </div>

        {/* The collapse control, centred on the bar rather than tucked into its
            left corner. A drawer folds along its whole edge, so the affordance
            belongs where the edge's midpoint is — the same place a sheet, a
            splitter or a bottom panel puts its grabber, and the first thing the
            eye lands on when the bar is all that is left of the drawer. It was
            a chevron beside the title, which read as a disclosure triangle for
            the word "Run" rather than for the row. */}
        <button
          type="button"
          onClick={() => onModeChange(collapsed ? 'docked' : 'collapsed')}
          aria-expanded={!collapsed}
          /* Named, not left to its icon. The title reads "Run", and so does the
             editor toolbar's primary action — two buttons with one accessible
             name, one of which starts a workflow and one of which folds a
             panel. A screen-reader user picking from a list of buttons would
             have no way to tell them apart, and the e2e run found the same
             ambiguity from the other side. */
          aria-label={collapsed ? 'Show run drawer' : 'Collapse run drawer'}
          /* The gesture in words, because a bare chevron is only obvious once
             you have already clicked it. */
          title={collapsed ? 'Show the run' : 'Collapse to the header bar'}
          className={cn(
            'flex h-5 w-11 shrink-0 items-center justify-center rounded-full border text-ink-3',
            'border-line-2 hover:border-brand hover:bg-surface-2 hover:text-ink-2',
          )}
        >
          {/* Points the way the drawer is about to move: down to fold away,
              up to come back. A rotating single chevron says the same thing,
              but only to someone watching it turn. */}
          {collapsed ? (
            <ChevronUp className="h-3.5 w-3.5" aria-hidden />
          ) : (
            <ChevronDown className="h-3.5 w-3.5" aria-hidden />
          )}
        </button>

        <div className="flex flex-1 items-center justify-end gap-1">
          {headerAccessory}
          <button
            type="button"
            onClick={onToggleExpand}
            // The keyboard shortcut is named in the tooltip rather than shown
            // as a chip: it is a power move, and a visible chip on every
            // control is how a toolbar turns into a cheat sheet.
            title={overlay ? 'Restore (Esc)' : `Expand to the whole window (${EXPAND_HINT})`}
            aria-label={overlay ? 'Restore run drawer' : 'Expand run drawer'}
            className="rounded p-1 text-ink-3 hover:bg-surface-2 hover:text-ink-2"
          >
            {overlay ? (
              <Minimize2 className="h-3.5 w-3.5" aria-hidden />
            ) : (
              <Maximize2 className="h-3.5 w-3.5" aria-hidden />
            )}
          </button>
        </div>
      </header>

      {!collapsed && <div className="min-h-0 flex-1 overflow-hidden">{children}</div>}
    </section>
  );
}

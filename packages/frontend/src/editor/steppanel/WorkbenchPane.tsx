import {
  PanelLeftClose,
  PanelLeftOpen,
  PanelRightClose,
  PanelRightOpen,
} from 'lucide-react';
import type { ReactNode } from 'react';
import { cn } from '../../lib/ui/utils';
import { type PaneId, PANE_SPINE_PX } from './workbench-layout';

const PANE_LABEL: Record<PaneId, string> = { input: 'Input', settings: 'Settings', output: 'Output' };

/** One of the workbench's three panes, or its 40 px spine while collapsed.
 *  Moved out of `StepWorkbench`. */
export function Pane({
  id,
  open,
  summary,
  badge,
  onToggle,
  grow,
  headerState,
  source,
  children,
}: {
  id: PaneId;
  open: boolean;
  summary: string;
  /** A side pane's count, beside its title. */
  badge?: string;
  onToggle: () => void;
  grow: number;
  /** A state the pane's header takes on — Input's "Inserting into …". */
  headerState?: ReactNode;
  /** Where the pane's data comes from, beside its title ("from topic"). */
  source?: string;
  children: ReactNode;
}) {
  const shortcut = id === 'input' ? '⌘1' : id === 'settings' ? '⌘2' : '⌘3';
  // Each side pane folds toward its own edge, and its spine opens away from
  // it: one icon pair per side, so the arrow always points where the pane goes.
  const OpenIcon = id === 'output' ? PanelRightOpen : PanelLeftOpen;
  const CloseIcon = id === 'output' ? PanelRightClose : PanelLeftClose;
  if (!open) {
    return (
      <button
        type="button"
        onClick={onToggle}
        data-testid={`workbench-spine-${id}`}
        title={`Show ${PANE_LABEL[id]} (${shortcut})`}
        style={{ width: PANE_SPINE_PX }}
        className="pointer-events-auto flex h-full shrink-0 flex-col items-center gap-3 rounded-lg border border-line-2 bg-nested py-3 text-xs font-[650] text-ink-2 transition-colors hover:border-line-strong hover:bg-surface hover:text-ink"
      >
        <OpenIcon className="size-4" aria-hidden />
        <span className="[writing-mode:vertical-rl]">{PANE_LABEL[id]}</span>
        {summary && <span className="font-[500] text-ink-3 [writing-mode:vertical-rl]">{summary}</span>}
      </button>
    );
  }
  const side = id !== 'settings';
  return (
    <section
      aria-label={PANE_LABEL[id]}
      data-testid={`workbench-pane-${id}`}
      style={{ flexGrow: grow, flexBasis: 0 }}
      className={cn(
        'pointer-events-auto flex h-full min-h-0 min-w-0 flex-col overflow-hidden rounded-lg',
        // The side panes are read from: recessed, flat, a step back from the
        // tray. Settings is worked in: the one raised, white surface, so the
        // eye lands there first.
        // Floors that fit the 1100 px editor: 2 × 200 + 300, gaps and gutter.
        side ? 'min-w-[200px] border border-line-2 bg-nested' : 'min-w-[300px] shadow-pop',
      )}
    >
      {side && (
        // A pane title reads as a title (16px/600), not as one more 13px
        // label in a drawer full of them.
        <header className="flex h-12 shrink-0 items-center justify-between gap-2 border-b border-line-2 pl-4 pr-2">
          <h3 className="flex min-w-0 items-center gap-2 text-lg font-semibold text-ink">
            {PANE_LABEL[id]}
            {badge && (
              <span
                className="truncate rounded-full bg-surface-2 px-2 py-px text-xs font-[600] text-ink-3"
                data-testid={`pane-badge-${id}`}
                title={/^\d+$/.test(badge) ? `${badge} item${badge === '1' ? '' : 's'}` : undefined}
              >
                {badge}
              </span>
            )}
            {source && (
              <span className="min-w-0 truncate text-sm font-normal text-ink-3" data-testid={`pane-source-${id}`}>
                from <span className="font-[650] text-ink-2">{source}</span>
              </span>
            )}
          </h3>
          {headerState && <div className="ml-auto min-w-0">{headerState}</div>}
          <button
            type="button"
            onClick={onToggle}
            title={`Collapse ${PANE_LABEL[id]} (${shortcut})`}
            aria-label={`Collapse ${PANE_LABEL[id]}`}
            className="touch-target flex size-[30px] items-center justify-center rounded-btn text-ink-2 hover:bg-surface-2 hover:text-ink"
          >
            <CloseIcon className="size-4" aria-hidden />
          </button>
        </header>
      )}
      <div className={cn('@container/pane min-h-0 flex-1', side && 'overflow-auto p-4')}>{children}</div>
    </section>
  );
}

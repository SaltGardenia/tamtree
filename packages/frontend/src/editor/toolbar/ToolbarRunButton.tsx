import { MessageSquare, Play, RotateCw } from 'lucide-react';

import { Button, Tooltip } from '../../components/ui';
import type { RunAffordance } from '../run/run-affordance';

/** What the editor toolbar hands its run button. */
export interface ToolbarRunButtonProps {
  affordance: RunAffordance;
  /** The flow's live version, which a draft run is not. */
  publishedVersion: number;
  lockedOut: boolean;
  /** The run panel is open, on any entry. */
  panelOpen: boolean;
  /** The run panel is open on Run… (the entry this button toggles). */
  panelOnRun: boolean;
  /** A crew's test chat is showing. */
  testChatShown: boolean;
  onOpenPanel: () => void;
  onClosePanel: () => void;
  onFocusChat: () => void;
  onHideChat: () => void;
}

/** The toolbar's primary run control. A pipeline's opens the run panel (Plan
 *  run / Plan re-run), whose own button runs; a crew's shows or hides its test
 *  chat, since a crew has no test run. */
export function ToolbarRunButton({
  affordance,
  publishedVersion,
  lockedOut,
  panelOpen,
  panelOnRun,
  testChatShown,
  onOpenPanel,
  onClosePanel,
  onFocusChat,
  onHideChat,
}: ToolbarRunButtonProps) {
  return (
    <div className="flex shrink-0 items-center gap-1">
      <Tooltip
        content={
          affordance.kind !== 'test_run'
            ? affordance.label
            : publishedVersion > 0
              ? `Plan a run of the draft, not the live v${publishedVersion}`
              : 'Plan a run of the draft'
        }
      >
      {/* Run… opens the run panel, and closes it while it is
          open; the panel's own button is the one that runs.: while
          the panel is open it steps back to an outline, so the panel's
          run button is the only filled one on screen. */}
      <Button
        size="sm"
        data-testid="toolbar-run"
        variant={affordance.kind === 'test_run' && panelOpen ? 'run' : undefined}
        onClick={() =>
          affordance.kind === 'test_chat'
            ? testChatShown
              ? onHideChat()
              : onFocusChat()
            : panelOnRun
              ? onClosePanel()
              : onOpenPanel()
        }
        disabled={!affordance.enabled || lockedOut}
        aria-pressed={affordance.kind === 'test_run' ? panelOnRun : testChatShown}
        /* An outlined play, because this only plans the run — the
           filled play is the panel's own button, which runs it. */
        icon={
          affordance.kind !== 'test_run' ? (
            <MessageSquare className="h-4 w-4" aria-hidden />
          ) : affordance.label === 'Plan re-run' ? (
            <RotateCw className="h-4 w-4" aria-hidden />
          ) : (
            <Play className="h-4 w-4" aria-hidden />
          )
        }
      >
        {affordance.label}
      </Button>
      </Tooltip>
    </div>
  );
}

/**
 * The editor's chat dock: the composer and a crew's chat beside the canvas.
 */

import { useEffect, useRef, useState, type ReactNode } from 'react';
import { SegmentedTabs } from '../../components/ui';
import type { ContextStep } from '../composer/context';
import { ComposerChatPanel } from '../ComposerChatPanel';
import { CrewChatPanel, type CrewChatLive } from '../members/CrewChatPanel';
import type { FlowDefinition } from '../types';
import { cn } from '../../lib/ui/utils';
import { DockHandle, CollapsedDockButton, CREW_PANEL_TABS } from './editor-dock';

/**
 * The Composer's own dock, down the **left** edge of the editor.
 *
 * Split out of `EditorSidePanel` rather than left in it with a different class
 * name: the two are now on opposite edges of the grid and are simultaneously
 * visible, so they are two components, and the DOM has to say so. A grid `order`
 * would have moved the pixels while leaving the Composer *after* the canvas for
 * tab order and for a screen reader — the left-hand panel read last.
 */
export interface EditorChatDockProps {
  /** A viewed crew run's conversation, which holds the dock in place of both
   *  chats: beside a past run there is no draft to configure or talk to, and
   *  the turns it belongs to are what the column is for. */
  conversation?: ReactNode;
  /** Crew editor: the dock carries a **Configure | Try it** strip, Try it being
   *  the crew chat. A pipeline has only the Composer and no strip. */
  showCrewChat: boolean;
  /** What the Try it chat is running, for the run list's marker. */
  onCrewChatLive?: (live: CrewChatLive) => void;
  /** The Composer holds the dock. Off by default so non-canvas callers
   *  (and the crew-chat-only tests) get the Try it panel alone. */
  showComposer?: boolean;
  flowType?: FlowDefinition['flow_type'];
  /** Persisted flow id — crew chat threads are keyed on this. */
  flowId: string;
  /** Bumped by the header's "Try your crew" control to focus the chat input. */
  chatFocusSignal?: number;
  /** Bumped by the header's "Try your crew" control when the Test panel is
   *  already showing: the control is a toggle, so a second press collapses. */
  chatHideSignal?: number;
  /** Whether the crew Test panel is on screen (dock open, Test tab active), so
   *  the header control can show itself pressed. */
  onTestChatShownChange?: (shown: boolean) => void;
  /** The member the panel's **Test this member** was last pressed for,
   *  named in the composer's placeholder. Not a scope: see `CrewChatPanel`. */
  testMember?: string | null;
  /** The crew Test panel's badge reads this rather than hardcoding
   *  "Draft" — 0 or undefined means never published. */
  publishedVersion?: number;
  /** The selected node's id — the Composer's default context chip. */
  selectedId: string | null;
  /** Every step, named — the Composer's context chips and its picker. */
  contextSteps?: ContextStep[];
  /** The live canvas draft, read at send time — see `ComposerChatPanelProps`. */
  getDraft?: () => FlowDefinition | null;
  /** Apply a composed definition as one undo step. */
  onComposerApply?: (definition: FlowDefinition) => void;
  /** Hold a turn's product as a proposal, decide on it, drop it. The
   *  canvas owns the pending definition (it is what draws the ghosts); the
   *  panel owns the record of what was decided. */
  onComposerPropose?: (definition: FlowDefinition) => void;
  onComposerApplyProposal?: (definition: FlowDefinition) => void;
  onComposerDiscardProposal?: () => void;
  /** A change row hovered, and a change row clicked. */
  onComposerHighlight?: (nodeIds: readonly string[] | null) => void;
  onComposerGoToChange?: (nodeIds: readonly string[], ghost: boolean) => void;
  /** A node type's display name, so a change row can say "HTTP Request" rather
   *  than `tamtree.http_request`. */
  typeName?: (type: string) => string | undefined;
  /** Raised while a composer turn is in flight; carries the turn's stop handle
   *  so the canvas overlay can offer ⏹ Stop as well as the panel footer. */
  onComposerTurnActive?: (active: boolean, stop?: () => void) => void;
  /** A turn is in flight — the rail's pulsing dot reads this. */
  composerBusy?: boolean;
  /** Select a step from an open item the composer raised about it. */
  onComposerSelectNode?: (nodeId: string) => void;
  /** The canvas's own history stack — offered on the Composer's build card so
   *  "one undo away" is a button, not just ⌘Z. Same guard as the toolbar's
   *  Undo: a no-op while a turn is in flight or the stack is empty. */
  onComposerUndo?: () => void;
  composerCanUndo?: boolean;
  /** Whether the dock holds its full column or the 52px rail. The panels
   *  inside stay **mounted either way** — an in-flight composer turn or a crew
   *  chat SSE stream must survive a collapse. Undefined means always open, for
   *  the tests and non-canvas callers that have no collapse control. */
  dockOpen?: boolean;
  onToggleDock?: () => void;
}

/**
 * The editor's **first** column: the Composer, and on a crew the
 * **Configure | Try it** strip that puts the crew chat behind it.
 *
 * It used to be the third column, taking turns with the node inspector for one
 * cell on the right. Turn-taking was the defect: the Composer's whole job is to
 * describe a change to the flow you are looking at, and selecting the step you
 * wanted to describe was what closed it. On the left it simply stays, the
 * inspector floats on the right, and the canvas keeps what is between them.
 *
 * Both panels stay mounted (hidden via CSS) across a tab switch *and* across a
 * collapse to the rail: an in-flight composer turn or a crew-chat SSE stream
 * must not be dropped by someone asking for room. Extracted from
 * `EditorSidePanel` so the two edges are two components — see
 * `EditorChatDockProps` for why `order` was not enough.
 */
export function EditorChatDock({
  conversation,
  showCrewChat,
  onCrewChatLive,
  showComposer,
  flowType = 'pipeline',
  flowId,
  chatFocusSignal,
  chatHideSignal,
  onTestChatShownChange,
  testMember,
  publishedVersion,
  selectedId,
  contextSteps,
  getDraft,
  onComposerApply,
  onComposerPropose,
  onComposerApplyProposal,
  onComposerDiscardProposal,
  onComposerHighlight,
  onComposerGoToChange,
  typeName,
  onComposerTurnActive,
  composerBusy,
  onComposerSelectNode,
  onComposerUndo,
  composerCanUndo,
  dockOpen = true,
  onToggleDock,
}: EditorChatDockProps) {
  const tabbed = showCrewChat && showComposer;
  const [panelTab, setPanelTab] = useState<'build' | 'test'>('build');
  /** The badge on the collapsed strip — Composer when that is what hides
   *  behind the dock, generic panel chrome otherwise (crew Try your crew). */
  const collapsedBrand = conversation
    ? ('thread' as const)
    : showComposer && (!tabbed || panelTab === 'build')
      ? ('composer' as const)
      : undefined;

  // The header's "Try your crew" control names the Test panel, so it has to reach
  // it: focusing an input inside a CSS-hidden tab — or a collapsed dock —
  // would otherwise do nothing visible and look like a dead button. The panel
  // gets its own focus bump, a render later than the page's: child effects run
  // before this one, so passing the page's straight through focused the input
  // while it was still `display:none`.
  const [crewFocusSignal, setCrewFocusSignal] = useState(0);
  const lastFocusSignal = useRef(chatFocusSignal);
  useEffect(() => {
    if (chatFocusSignal === lastFocusSignal.current) return;
    lastFocusSignal.current = chatFocusSignal;
    setPanelTab('test');
    if (!dockOpen) onToggleDock?.();
    setCrewFocusSignal((signal) => signal + 1);
  }, [chatFocusSignal, dockOpen, onToggleDock]);
  const lastHideSignal = useRef(chatHideSignal);
  useEffect(() => {
    if (chatHideSignal === lastHideSignal.current) return;
    lastHideSignal.current = chatHideSignal;
    if (dockOpen) onToggleDock?.();
  }, [chatHideSignal, dockOpen, onToggleDock]);
  const testChatShown = Boolean(showCrewChat) && dockOpen && (!tabbed || panelTab === 'test');
  useEffect(() => {
    onTestChatShownChange?.(testChatShown);
  }, [testChatShown, onTestChatShownChange]);

  const composer = showComposer && (
    <ComposerChatPanel
      flowId={flowId}
      flowType={flowType}
      getDraft={getDraft ?? (() => null)}
      selectedId={selectedId}
      steps={contextSteps}
      onApplyEdit={onComposerApply ?? (() => {})}
      onPropose={onComposerPropose}
      onApplyProposal={onComposerApplyProposal}
      onDiscardProposal={onComposerDiscardProposal}
      onHighlightNodes={onComposerHighlight}
      onGoToNodes={onComposerGoToChange}
      typeName={typeName}
      onTurnActive={onComposerTurnActive}
      onSelectNode={onComposerSelectNode}
      onUndo={onComposerUndo}
      canUndo={composerCanUndo}
    />
  );
  const crewChat = showCrewChat && (
    <CrewChatPanel
      flowId={flowId}
      focusSignal={crewFocusSignal}
      testMember={testMember}
      publishedVersion={publishedVersion}
      onLiveChange={onCrewChatLive}
    />
  );

  /* The three chat arrangements are mutually exclusive by construction
     (`tabbed` is exactly "both"), so they are one cell with one occupant — and
     one place for the collapse affordance rather than three. */
  const chatCell = conversation ? (
    conversation
  ) : tabbed ? (
    /* `grid-cols-[minmax(0,1fr)]`: the implicit column is `auto`, which
       refuses to shrink below its content's min-content width — and the
       Composer's footer (a `<select>` as wide as its longest model name, plus
       the usage figures) is wider than the dock, so the column outgrew its
       track and the canvas painted over its right edge. */
    <div className="grid h-full grid-cols-[minmax(0,1fr)] grid-rows-[auto_minmax(0,1fr)]">
      {/* Configure / Try it rather than Build / Test: the first tab is where
          the crew is set up, the second is a conversation — "Test" read as CI. */}
      <div className="border-b border-r border-line bg-surface px-3 py-2.5">
        <SegmentedTabs
          aria-label="Crew editor"
          className="grid w-full grid-cols-2"
          value={panelTab}
          onChange={setPanelTab}
          options={CREW_PANEL_TABS}
        />
      </div>
      {/* Both panels keep their row; only `display` moves, so neither
          unmounts on a tab switch. */}
      <div className={cn('row-start-2 min-h-0', panelTab !== 'build' && 'hidden')}>{composer}</div>
      <div className={cn('row-start-2 min-h-0', panelTab !== 'test' && 'hidden')}>{crewChat}</div>
    </div>
  ) : showCrewChat ? (
    crewChat
  ) : showComposer ? (
    composer
  ) : null;

  if (!chatCell) return null;

  return (
    <>
      {/* Mounted-hidden while the dock is collapsed, so an
          in-flight turn's EventSource and transcript survive the user reaching
          for more room.

           dropped the other half of that condition. This used to hide
          whenever a step, a member or a config facet was selected, because the
          panel behind it was about to take this same cell. Nothing takes this
          cell any more — it is the Composer's own column on the far side of the
          editor — and the hide was the mechanism behind the "select the step
          you were describing and the Composer closes" defect. */}
      <div
        data-testid="editor-dock"
        data-open={dockOpen || undefined}
        className={cn('relative min-h-0', !dockOpen && 'hidden')}
      >
        {chatCell}
        {onToggleDock && <DockHandle open onClick={onToggleDock} />}
      </div>
      {/* The collapsed dock: a 52px rail that is still a grid track, so the
          canvas does not jump by a hair when it opens. A `display:none` panel is
          not a grid item, so exactly one of these two ever holds the column.

           folds the Composer's rail into this strip rather than adding a
          second collapse — two mechanisms for one column is how a panel ends up
          hidden by one of them and reopened by the other. What it adds is a
          vertical label (the badge alone was anonymous chrome at 40px) and the
          in-flight dot: a turn started, then collapsed, is exactly when the
          panel most needs to say it is still working. */}
      {!dockOpen && onToggleDock && (
        <div
          data-testid="editor-dock-rail"
          className="relative flex min-h-0 flex-col border-r border-line bg-surface"
        >
          {/* The rail *is* the control, not a strip with a control on it. At
              52px wide there is nothing else on this column to hit, and a 34px
              badge inside a full-height closed door is a target you have to aim
              at to get your panel back. The badge stays the visual affordance —
              it just no longer has a monopoly on the click. */}
          <CollapsedDockButton onClick={onToggleDock} collapsedBrand={collapsedBrand}>
          {collapsedBrand === 'composer' && (
            /* `my-auto` centres the label in whatever the rail has left below
               the handle, rather than stacking it under one. On a rail this
               narrow the name is the only thing to read, and at the top it read
               as a caption on the badge above it. */
            <div className="my-auto flex flex-col items-center gap-3">
              {/* Pulsing only while a turn is in flight, and absent otherwise:
                  a dot that is always there says nothing when it matters. */}
              <span
                data-testid="rail-turn-dot"
                aria-hidden
                className={cn(
                  'h-[6px] w-[6px] rounded-full bg-compose',
                  composerBusy ? 'animate-pulse' : 'invisible',
                )}
              />
              {/* Rotated to read bottom-to-top: `vertical-rl` alone turns the
                  word the other way, which on a left-hand rail means tipping
                  your head toward the canvas to read the panel beside it. */}
              <span
                aria-hidden
                className="rotate-180 text-sm font-extrabold uppercase tracking-widest text-ink-3 [writing-mode:vertical-rl]"
              >
                {composerBusy ? 'Working…' : 'Composer'}
              </span>
            </div>
          )}
          {collapsedBrand === 'thread' && (
            /* The Composer's own arrangement: the name, read bottom-to-top,
               centred in what the rail has left below the badge. The badge is
               the mark; a second one beside the name only repeated it. */
            <div className="my-auto flex flex-col items-center">
              <span
                aria-hidden
                className="rotate-180 text-sm font-extrabold uppercase tracking-widest text-ink-3 [writing-mode:vertical-rl]"
              >
                Thread
              </span>
            </div>
          )}
          </CollapsedDockButton>
        </div>
      )}
    </>
  );
}

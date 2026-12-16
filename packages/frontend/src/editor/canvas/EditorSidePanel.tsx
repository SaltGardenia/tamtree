/**
 * The editor's side panel: the step inspector, member workbench and run plan dock.
 */

import { SlidersHorizontal } from 'lucide-react';
import { useEffect, useRef, useState, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import type { UpstreamRef } from '../params/upstream-ref';
import { type RunPlanPanelProps } from '../run/RunPlanPanel';
import { type SendPlanSteps } from '../run/send-plan';
import { type CanvasNode, type MemberCanvasNode } from '../convert';
import { type NodeEdit } from '../composer/proposal';
import { CREW_LEAD_TYPES } from '../flow-lint';
import { isCrewMemberNodeId } from '../projection-ids';
import type { StepHistoryControls } from '../steppanel/StepPanelHeader';
import { type MemberRecord } from '../members/members-projection';
import { CrewChatPanel, type CrewChatLive } from '../members/CrewChatPanel';
import {
  FLOAT_INSET_CLASS,
  INSPECTOR_DRAWER_CLASS,
  INSPECTOR_WIDTH_CLASS,
  RUN_PLAN_WIDTH_CLASS,
  isStepInspector,
  sidePanelOccupant,
} from '../steppanel/inspector-layout';
import { MemberInspector } from '../members/MemberInspector';
import { MemberWorkbench } from '../members/MemberWorkbench';
import { ParamPanel } from '../params/ParamPanel';
import { StepWorkbench } from '../steppanel/StepWorkbench';
import { type RunChange } from '../publish/staleness';
import { type Rail } from '../steppanel/step-rail';
import type { InboundSource } from '../steppanel/MergeInputsCard';
import type { NodeRunState } from '../run/run';
import { stepNeighbours } from '../steppanel/step-order';
import type { CaseScope } from '../test-data/TestWithMenu';
import type { FlowDefinition, NodeSettings, PinnedData, PinnedItem, VariableSpec } from '../types';
import { cn } from '../../lib/ui/utils';
import { effectiveParams } from '../test-data/case-pins';
import { WORKBENCH_WIDTH_CLASS, WORKBENCH_TRAY_CLASS, useInspectorWidth } from './editor-dock';

export interface EditorSidePanelProps {
  /** What the member workbench's test chat is running, for the run list's
   *  marker. */
  onMemberChatLive?: (live: CrewChatLive) => void;
  /** The draft as edited, for Test step. */
  getDefinition?: () => unknown;
  /** Continue from here — a real `scope=from` run. */
  onContinueFrom?: (nodeId: string) => void;
  /** A step that failed in the pinned run — the run panel
   *  again, started on that step, with the run as its data. */
  onResumeFrom?: (nodeId: string) => void;
  /** The selected step's neighbours, for the rail. */
  rail?: Rail;
  /** Put a whole config back, as one undo entry. */
  onRestoreConfig?: (params: Record<string, unknown>) => void;
  /** The selected step changed since the open run, or a
   *  step feeding it did; and how to refresh its input. */
  changedSinceRun?: boolean;
  inputStale?: boolean;
  /** What changed since the run, for the Output pane. */
  runChange?: RunChange | null;
  /** The run panel, floated at the narrow inspector
   *  width so the canvas stays in view. While it is open the step drawer is
   *  shut; the panel's Back reopens it. */
  runPlan?: ReactNode;
  /** Bumped each time the run panel is opened, also onto a panel already
   *  open (Continue from here in a drawer opened over it), so the drawer
   *  shuts every time rather than only on the panel's first open. */
  runPlanSignal?: number;
  onRefreshInput?: (sourceNodeId: string) => void;
  /** Where a full-editor overlay owned by the inspector mounts. The code
   *  workspace is the first of these — it belongs to `ParamPanel`, which holds
   *  the code and the run, but what it covers is the whole editor, and an
   *  `absolute` box rendered inside the floating panel would be positioned
   *  against the panel. So the editor grid publishes a mount point and the
   *  panel portals into it — the same arrangement the expanded run drawer
   *  arrives at by being rendered as a grid child. */
  overlayHost?: HTMLElement | null;
  /** Decision 7: the canvas pane (the box above the run drawer) that the
   *  Configure step / Configure member pills portal into. Absent, they fall
   *  back to the editor grid. */
  canvasPane?: HTMLElement | null;
  /** The selected step's inbound edges, by input port — what a Merge's
   *  Inputs card names. Derived on the canvas because the panel has no edges. */
  inboundSources?: InboundSource[];
  /** Crew editor. Not a cell occupant any more (the chat dock moved to the
   *  left edge) — it is still what suppresses the inspector's **Run from here**,
   *  which a crew has no per-step run for. */
  showCrewChat: boolean;
  /** A crew's member drawer carries the crew chat. Off while a past run is
   *  viewed: the chat talks to the draft, not to the run on the canvas. */
  memberChat?: boolean;
  /** The pending proposal's before/after for the selected step, when it
   *  has one — the inspector prints it above the fields it is about. */
  proposedEdit?: NodeEdit;
  /** Soft freeze: hold the user's param edits while a turn is in flight. */
  composerBusy?: boolean;
  /** What the inert step panel says about why. Defaults to the Composer's
   *  soft-freeze line; a viewed run says it is a past run instead. */
  readOnlyNote?: string;
  /** The loaded test case's band on the step panel. */
  caseBand?: ReactNode;
  /** The draft on a past run's data: the step panel's "not this run" band. */
  runDataBand?: ReactNode;
  /** Workbench redesign: the same choice as `caseBand`, as data, for the
   *  workbench's case chip. */
  caseScope?: CaseScope;
  /** The picked case replays this step's pinned output. The
   *  panel shows the settings that made it, read-only, with `note` in its
   *  band; the workbench's test controls stay (unlike `composerBusy`). */
  casePin?: { params: Record<string, unknown>; note: ReactNode };
  /** Persisted flow id. */
  flowId: string;
  /** The selected node, or null when nothing is selected. */
  selected: CanvasNode | null;
  selectedId: string | null;
  /** A selected synthetic crew-member node — takes the panel cell,
   *  ahead of chat/inspector, and renders the member editor. */
  selectedMember?: MemberCanvasNode | null;
  upstreamNames: string[];
  upstreamSteps: UpstreamRef[];
  runId?: string;
  pinnedData: PinnedData;
  /** Write a trigger's typed values (its pin). */
  onTriggerDataChange?: (nodeId: string, items: PinnedItem[] | null) => void;
  /** Open the step catalogue on triggers. */
  onAddTrigger?: () => void;
  onParamChange: (name: string, value: unknown) => void;
  /** Live (per-keystroke) update for text/expression params — no history entry.
   *  Defaults to `onParamChange` when omitted (tests / non-canvas callers). */
  onParamInput?: (name: string, value: unknown) => void;
  /** Blur-time history commit for text/expression params (one entry per edit).
   *  Reused for member text edits (same batching boundary). */
  onParamCommit?: () => void;
  onCredentialChange: (type: string, credentialId: string | null) => void;
  /** Live member text edit / discrete member model pick / member removal. */
  onMemberInput?: (patch: Partial<MemberRecord>) => void;
  onMemberModelChange?: (name: 'model_profile' | 'model_tier', value: string) => void;
  /** Discrete member patch commit — a tools/skills picker toggle (CW-MC 1.3). */
  onMemberCommitPatch?: (patch: Partial<MemberRecord>) => void;
  onMemberRemove?: () => void;
  /** The member panel's **Test this member**: focus the crew's docked
   *  test chat with this member named in it. Omitted on a canvas with no crew
   *  chat, where the footer then carries no test verb rather than a dead one. */
  onMemberTest?: () => void;
  /** Shut the member inspector while keeping the member selected on the
   *  canvas, mirroring the step panel's close. */
  onMemberClose?: () => void;
  /** The crew's published version, for the member drawer's test chat badge. */
  publishedVersion?: number;
  onRunFrom?: (nodeId: string) => void;
  /** Why "Run from here" is unavailable, when it is. A child's step is run by
   *  its parent, and saying so beats a control that is simply missing. */
  runFromDisabledReason?: string;
  /** Earlier steps with no data that "Run from here" will run first. */
  /** The flow's sending / can't-dry-run steps and this step's Live up to here. */
  sendPlanSteps?: SendPlanSteps;
  /** The flow this step belongs to, when that is *not* the flow on the canvas —
   *  i.e. a step inside an expanded sub-workflow frame. A step panel that looks
   *  identical whichever document you are editing is how somebody edits the
   *  wrong workflow. */
  belongsToFlow?: string;
  runPending?: boolean;
  /** The draft's variables, for the step panel's "This run" group,
   *  and the way to Flow settings from its empty state. */
  variables?: readonly VariableSpec[];
  onEditVariables?: () => void;
  /** Declare a variable from the step that writes it — passed straight through
   *  to the step panel's undeclared-write notice. */
  onDeclareVariable?: (spec: VariableSpec) => void;
  /** Every id in execution order, for the inspector's `◂` / `▸` nav. */
  stepOrderIds?: string[];
  /** The flow's name, for the workbench bar's breadcrumb. */
  flowName?: string;
  /** The flow toolbar is hidden (focus mode hides its pills while a
   *  panel is open), so the workbench bar carries Tests ▾ itself. */
  flowBarHidden?: boolean;
  /** Select another step from the inspector's nav. */
  onSelectStep?: (id: string) => void;
  /** The crew lead panel's "Add member" — opens the canvas's member catalogue. */
  onAddMember?: () => void;
  /** The step a run is executing, when it is not the selected one. */
  otherRunningStep?: string | null;
  /** Stop the run in flight and run from the selected step instead. */
  onStopAndRun?: () => void;
  /** How many steps a run from the selected step would re-run after it. */
  downstreamCount?: number;
  /** Hovering Run from here dims the canvas outside that run's scope. */
  onRunScopeHover?: (active: boolean) => void;
  /** Per-node settings (retries / on_error / timeout). */
  onSettingsChange?: (patch: Partial<NodeSettings>) => void;
  /** Live (per-keystroke) update / blur commit for the note field, same
   *  batching boundary as `onParamInput`/`onParamCommit`. */
  onNoteInput?: (note: string | null) => void;
  onNoteCommit?: () => void;
  /** The selected step's state in the current run, for the inspector header. */
  selectedRunState?: NodeRunState;
  /** Whether the run `selectedRunState` came from has finished. Undefined
   *  when no run is in view, which is what the chip reads as "not run yet". */
  selectedRunFinished?: boolean;
  onDuplicateNode?: () => void;
  onReplaceNode?: () => void;
  onDeleteNode?: () => void;
  /** Draft history: open the selected step's Settings history. */
  onSettingsHistory?: () => void;
  /** The canvas's undo / redo, repeated in the step panel header. */
  stepHistory?: StepHistoryControls;
  /** Rename the selected step. Undefined when there is nothing selected
   *  or the Composer holds the flow. */
  onRenameNode?: (nextId: string) => void;
  /** Every id currently in the graph — what a rename is checked against. */
  nodeIds?: string[];
  /** Bumped when a step is clicked on the canvas, including one that is
   *  already selected. Re-opens the step panel after it has been closed
   *  — clicking the lit tile is the way back in, and re-clicking the same step
   *  changes no other prop this panel could notice. */
  reopenSignal?: number;
  /** Bumped when the canvas wants this panel shut: a click that lands on some
   *  other step, or on bare canvas. The counterpart to `reopenSignal`, and a
   *  counter for the same reason — the canvas cannot see whether the panel is
   *  open, so it says "shut" rather than "toggle". */
  closeSignal?: number;
  /** Told whenever the step panel opens or closes, including the open that
   *  comes with the panel's own arrival. The canvas moves with the drawer, and
   *  only this component knows when that happens — the panel's open state is
   *  its own (a close is a look at the workflow, not a deselection, so it
   *  cannot be derived from `selected`). */
  onPanelOpenChange?: (open: boolean) => void;
  /** Told when the member inspector opens or closes. The right dock track is
   *  reserved from this, not from canvas selection alone — same split as the
   *  step panel's `onPanelOpenChange`. */
  onMemberPanelOpenChange?: (open: boolean) => void;
  /** Told the width the panel has been dragged to, and `null` when it has
   *  been reset to "never dragged". Reported *up* rather than applied here
   *  because `--inspector-w` is read by the canvas furniture, the read-through
   *  strip, the run drawer's right inset and the drawer keyframe as well as by
   *  this panel, and the one element that is an ancestor of all of them is the
   *  editor grid — which this component is inside.
   *  Everything visual comes back through that property, so the panel's own box
   *  still measures itself in `INSPECTOR_WIDTH_CLASS` and never in state. */
  onInspectorWidthChange?: (width: number | null) => void;
  /** Design spec: told when the Code field's insert picker (in the panel
   *  or in the ⌘E workspace) docks or undocks, so the canvas can reserve the
   *  width the dock costs when framing a selected step
   *  (`canvasFitWidthPx`/`insertPickerDockInsetPx`, `inspector-layout.ts`).
   *
   *  **Nothing on the canvas reads this today.** Its only consumer was the
   *  panel-open framing, which used to fit a step into the column left beside
   *  the drawer and now makes the Focus control's own `fitView` call instead —
   *  a full-canvas fit, which has no column to keep clear of. The prop stays
   *  because the panel still reports it truthfully and the next thing that
   *  needs to know will not have to re-derive it. */
  onInsertDockOpenChange?: (open: boolean) => void;
}

/**
 * The editor's right-hand cell: the crew's member inspector and agent config
 * facet, which take a real grid track, and the node inspector, which floats
 * over the canvas at `INSPECTOR_WIDTH_CLASS`. Exactly one of them occupies it
 * at a time — `sidePanelOccupant` decides, and it is extracted so that gating
 * is unit testable without mounting React Flow.
 *
 * The chat panels moved out of this cell entirely; they are `EditorChatDock`
 * on the opposite edge now. What went with them is the "select a step"
 * placeholder: the cell is no longer reserved, so with nothing selected there
 * is nothing here and the canvas runs to the right edge of the editor.
 *
 * Closing the step panel collapses it to zero width instead of unmounting it,
 * so a half-typed field, an open ƒx toggle and the scroll position all survive
 * a look at the canvas — and the canvas takes the width back on the way out.
 */
/**
 * The way back into a closed step or member panel. Decision 7: centred on the
 * canvas pane — the box above the run drawer — rather than on the editor grid,
 * whose height includes the drawer: with a crew's tall drawer, `top-1/2` of the
 * grid put the pill over the drawer's inspector. Portalled there because the
 * side panel itself renders against the grid.
 */
function ConfigurePill({
  host,
  onClick,
  children,
}: {
  host?: HTMLElement | null;
  onClick: () => void;
  children: ReactNode;
}) {
  const pill = (
    <button
      type="button"
      onClick={onClick}
      className="absolute right-5 top-1/2 z-30 flex min-h-[40px] -translate-y-1/2 items-center gap-2 rounded-full border border-line-2 bg-surface px-3.5 text-sm font-[650] text-ink-2 shadow-pop hover:border-brand hover:text-brand-ink"
    >
      <SlidersHorizontal className="h-4 w-4" aria-hidden />
      {children}
    </button>
  );
  return host ? createPortal(pill, host) : pill;
}

export function EditorSidePanel({
  onMemberChatLive,
  overlayHost,
  canvasPane,
  inboundSources,
  showCrewChat,
  memberChat = showCrewChat,
  proposedEdit,
  composerBusy,
  readOnlyNote,
  caseBand,
  runDataBand,
  caseScope,
  casePin,
  flowId,
  selected,
  selectedId,
  selectedMember,
  upstreamNames,
  upstreamSteps,
  runId,
  pinnedData,
  onTriggerDataChange,
  onAddTrigger,
  onParamChange,
  onParamInput,
  onParamCommit,
  onCredentialChange,
  onMemberInput,
  onMemberModelChange,
  onMemberCommitPatch,
  onMemberRemove,
  onMemberTest,
  onMemberClose,
  publishedVersion,
  onRunFrom,
  runFromDisabledReason,
  sendPlanSteps,
  belongsToFlow,
  runPending,
  variables,
  onEditVariables,
  onDeclareVariable,
  stepOrderIds,
  flowName,
  flowBarHidden,
  onSelectStep,
  onAddMember,
  otherRunningStep,
  onStopAndRun,
  downstreamCount,
  onRunScopeHover,
  onSettingsChange,
  onNoteInput,
  onNoteCommit,
  selectedRunState,
  selectedRunFinished,
  onDuplicateNode,
  onReplaceNode,
  onDeleteNode,
  onSettingsHistory,
  stepHistory,
  onRenameNode,
  nodeIds,
  reopenSignal,
  closeSignal,
  onPanelOpenChange,
  onMemberPanelOpenChange,
  onInspectorWidthChange,
  onInsertDockOpenChange,
  getDefinition,
  onContinueFrom,
  onResumeFrom,
  rail,
  onRestoreConfig,
  changedSinceRun: selectedChanged,
  inputStale,
  runChange,
  runPlan,
  runPlanSignal,
  onRefreshInput,
}: EditorSidePanelProps) {
  const occupant = sidePanelOccupant({
    selectedMember: Boolean(selectedMember),
    selectedNode: Boolean(selected),
  });
  const stepPanel = isStepInspector(occupant);
  const inspectorResize = useInspectorWidth(onInspectorWidthChange);
  // Closing the panel is not deselecting. The step stays lit on the
  // canvas — you closed the panel to *look at* the workflow around the step you
  // are configuring, and losing the selection would take the readthrough strip
  // and "Move into a loop" with it.
  /* **Shut until something asks for it.** It used to mount open, which is why
     removing the open-on-selection effect was not on its own enough to stop a
     click opening the panel: the drawer was already open, so selecting a step
     only swapped that step's params into a panel nobody had closed. Caught in a
     browser — the jsdom tests passed because they render this component with a
     step already selected and so never saw the mount-open state.

     Mounting *with* a selection is the one exception, and it is not the case
     above: the editor mounts with nothing selected, so arriving already on a
     step means something put you there — a `?node=` deep link, a run's failure
     banner — and landing on a step with its panel shut would hide the thing you
     followed the link to read.

     After mount, a step's panel is opened by exactly one thing: `reopenSignal`,
     which the canvas bumps from `openNodePanel` — double-click, the tile's
     pencil, ⌘K's "go to step", the failed-run banner. A counter rather than a
     boolean because re-asking on the step already selected changes no other
     prop, and that has to still work. */
  const [inspectorOpen, setInspectorOpen] = useState(() => Boolean(selected));
  /* Shut until `reopenSignal` asks — the same contract as the step panel. A
     member used to open on selection alone, which made every pass over the crew
     canvas throw the dock open under every click. */
  const [memberPanelOpen, setMemberPanelOpen] = useState(false);
  /* Test this member, in the drawer: focus the chat pane beside the form. */
  const [memberChatFocus, setMemberChatFocus] = useState(0);
  /* The run panel takes the right edge; the step drawer
     shuts under it rather than covering the canvas the plan points at. */
  const planOpen = Boolean(runPlan);
  useEffect(() => {
    if (planOpen) setInspectorOpen(false);
  }, [planOpen, runPlanSignal]);
  /* Whether the drawer existed-open from its very first render, which is the
     only case the arrival keyframe is for. Captured once: a later open is a
     transition, not an arrival. */
  const arrivedOpen = useRef(inspectorOpen);
  const lastReopenSignal = useRef(reopenSignal);
  useEffect(() => {
    if (reopenSignal === lastReopenSignal.current) return;
    lastReopenSignal.current = reopenSignal;
    if (selectedMember) setMemberPanelOpen(true);
    else if (selected) setInspectorOpen(true);
  }, [reopenSignal, selectedMember, selected]);

  /* And shut again when the canvas says so. Without this the panel was sticky:
     open it on one step and every later single click *showed that step's
     panel*, because the drawer was already open and the selection only swapped
     what was inside it. Reported as "the canvas switches to edit mode" — which
     is exactly what it looked like, the behaviour the removed mode used to
     have. */
  const lastCloseSignal = useRef(closeSignal);
  useEffect(() => {
    if (closeSignal === lastCloseSignal.current) return;
    lastCloseSignal.current = closeSignal;
    setInspectorOpen(false);
    setMemberPanelOpen(false);
  }, [closeSignal]);

  useEffect(() => {
    if (!selectedMember) setMemberPanelOpen(false);
  }, [selectedMember]);

  useEffect(() => {
    onMemberPanelOpenChange?.(Boolean(selectedMember) && memberPanelOpen);
  }, [selectedMember, memberPanelOpen, onMemberPanelOpenChange]);

  // The canvas moves with the drawer, so it has to be told. Reported from an
  // effect rather than from the close handler because the panel also opens
  // without anyone pressing anything on it — ⌘K's "go to step" and the
  // failed-run banner both arrive that way — and a canvas that only moved for a
  // press on the panel's own chrome would be worse than one that never moved.
  useEffect(() => {
    onPanelOpenChange?.(stepPanel && inspectorOpen);
  }, [stepPanel, inspectorOpen, onPanelOpenChange]);

  /* A pinned step's panel shows the case's record, not the
     draft. The guard stops typing, not a field that writes on mount (a code
     editor settling its value), and any such write would put the record over
     the draft. So the record's panel writes nothing at all. */
  const ignoreEdit = () => {};
  const inspector = (
    <ParamPanel
      flowName={flowName}
      readOnly={composerBusy || Boolean(casePin)}
      readOnlyNote={(!composerBusy && casePin?.note) || readOnlyNote}
      /* In the workbench the case chip in its bar says when the case
         keeps its own settings, so the band is left out there, unless the flow
         bar is hidden: the bar then carries the Tests menu, which doesn't. */
      caseBand={stepPanel && !flowBarHidden ? undefined : caseBand}
      /* Unlike the case band, kept in the workbench too: nothing in its bar
         says the run is not what these settings edit. */
      runDataBand={runDataBand}
      instance={
        casePin && selected?.data.instance
          ? { ...selected.data.instance, params: casePin.params }
          : (selected?.data.instance ?? null)
      }
      manifest={selected?.data.manifest ?? null}
      health={selected?.data.health}
      flowId={flowId}
      upstreamNames={upstreamNames}
      upstreamSteps={upstreamSteps}
      runId={runId}
      pinnedData={pinnedData}
      onTriggerDataChange={
        onTriggerDataChange && selectedId
          ? (items) => onTriggerDataChange(selectedId, items)
          : undefined
      }
      onAddTrigger={
        onAddTrigger
          ? () => {
              /* The catalogue opens on the canvas; the drawer would cover it. */
              setInspectorOpen(false);
              onAddTrigger();
            }
          : undefined
      }
      onChange={casePin ? ignoreEdit : onParamChange}
      onInput={casePin ? ignoreEdit : onParamInput}
      onCommit={onParamCommit}
      onCredentialChange={casePin ? ignoreEdit : onCredentialChange}
      /* Crew-specific, and here is why, so the next reader does not
         file it as drift: "Run from here" is a partial *test run*, and a crew
         has no test run at all. Its executions are conversations (the header
         gives a crew "Try your crew" where a pipeline gets "Run", `run-affordance`),
         and the run API 409s a crew. Suppressed rather than disabled because
         there is no state in which it becomes available. */
      onRunFrom={
        onRunFrom && selectedId && !showCrewChat ? () => onRunFrom(selectedId) : undefined
      }
      /* Two reasons it can be unavailable, and the more specific one wins: a
         run already in flight is temporary, while a step inside a sub-workflow
         frame is never runnable from here at all. */
      belongsToFlow={belongsToFlow}
      membersOnCanvas={showCrewChat}
      onAddMember={
        onAddMember
          ? () => {
              /* The catalogue opens on the canvas; the step workbench covers
                 it (both sit at z-50), as with Add trigger above. */
              setInspectorOpen(false);
              onAddMember();
            }
          : undefined
      }
      runFromDisabled={runPending || Boolean(runFromDisabledReason)}
      runFromDisabledReason={
        runFromDisabledReason ?? (runPending ? 'A run is already in flight' : undefined)
      }
      onSettingsChange={casePin ? ignoreEdit : onSettingsChange}
      onNoteInput={onNoteInput}
      onNoteCommit={onNoteCommit}
      variables={variables}
      onEditVariables={onEditVariables}
      onDeclareVariable={onDeclareVariable}
      runState={selectedRunState}
      runFinished={selectedRunFinished}
      onDuplicate={onDuplicateNode}
      onReplace={onReplaceNode}
      onDelete={onDeleteNode}
      onSettingsHistory={onSettingsHistory}
      stepHistory={stepHistory}
      onRename={onRenameNode}
      nodeIds={nodeIds}
      stepOrderIds={stepOrderIds}
      onSelectStep={onSelectStep}
      otherRunningStep={otherRunningStep}
      onStopAndRun={onStopAndRun}
      downstreamCount={downstreamCount}
      onRunScopeHover={onRunScopeHover}
      proposedEdit={proposedEdit}
      inboundSources={inboundSources}
      overlayHost={overlayHost}
      onInsertDockOpenChange={onInsertDockOpenChange}
      inWorkbench={stepPanel}
    />
  );

  // A selected member owns this cell: its inspector edits the lead's
  // `params.members`, pre-empting the node inspector. It does not touch the
  // Composer: that is a dock on the far edge of the grid, and it stays put.
  return (
    <>
      {selectedMember && memberPanelOpen && (
        /* A member opens the way its lead does: in a workbench drawer that
           slides over the canvas at the step workbench's width, not in a grid
           track beside it. Above the focus-mode pills, as the
           step drawer is. */
        <div
          data-testid="member-drawer"
          className={cn(
            'pointer-events-none absolute inset-y-0 right-0 z-50 flex min-h-0 overflow-hidden',
            'animate-[slideInRight_var(--motion-duration-short)_var(--motion-easing-standard)]',
            WORKBENCH_WIDTH_CLASS,
            WORKBENCH_TRAY_CLASS,
          )}
        >
          <div className={cn('pointer-events-auto h-full w-full shrink-0', FLOAT_INSET_CLASS)}>
            <MemberWorkbench
              memberName={selectedMember.data.member.name || 'Unnamed member'}
              flowName={belongsToFlow ?? flowName}
              onClose={onMemberClose}
              chat={
                memberChat &&
                flowId && (
                  <CrewChatPanel
                    flowId={flowId}
                    focusSignal={memberChatFocus}
                    testMember={selectedMember.data.member.name || 'this member'}
                    publishedVersion={publishedVersion}
                    onLiveChange={onMemberChatLive}
                  />
                )
              }
            >
              <MemberInspector
                member={selectedMember.data.member}
                onInput={onMemberInput ?? (() => {})}
                onChange={onMemberModelChange ?? (() => {})}
                onCommit={onParamCommit ?? (() => {})}
                onCommitPatch={onMemberCommitPatch}
                onRemove={onMemberRemove ?? (() => {})}
                onTest={onMemberTest ? () => setMemberChatFocus((n) => n + 1) : undefined}
                readOnly={composerBusy}
                history={stepHistory}
                inWorkbench
                crewName={flowName}
              />
            </MemberWorkbench>
          </div>
        </div>
      )}
      {selectedMember && !memberPanelOpen && (
        <ConfigurePill host={canvasPane} onClick={() => setMemberPanelOpen(true)}>
          Configure member
        </ConfigurePill>
      )}
      {runPlan && (
        /* Below the focus-mode pills, not over them: the panel floats at its own
           width (RUN_PLAN_WIDTH_CLASS), and laid over the run pill it hid the
           pressed Plan run that closes it. The workbench drawer covers the
           pills on purpose; this card is meant to leave the editor in view. */
        <div
          className={cn(
            'pointer-events-none absolute right-0 z-[45] flex min-h-0',
            flowBarHidden ? 'bottom-0 top-[60px]' : 'inset-y-0',
          )}
          data-testid="run-plan-dock"
        >
          <div className={cn('pointer-events-auto h-full shrink-0', FLOAT_INSET_CLASS, RUN_PLAN_WIDTH_CLASS)}>
            {runPlan}
          </div>
        </div>
      )}
      {stepPanel && (
        <>
          {/* Floating, not docked. The canvas runs the full width of the editor
              and its dot grid runs on underneath this — the card is an object
              laid on the workflow, which is what a panel over a canvas should
              look like. It used to hold a grid track of its own, and a reserved
              band down the right of the page reads as a *section* of the app
              however the card inside it is styled.

              Nothing is hidden by it: `FOCUS_VIEW_OPTIONS` frames the selected
              step against the width that is left beside the card, so the step
              being configured is never the part underneath. That measurement is
              the same one either way — it always asked what the canvas has
              *usable*, never what it has allocated.

              `pointer-events-none` here, `auto` on the card: the inset around
              the card is canvas, and canvas you can see through is canvas you
              should be able to pan.

              The drawer takes two mechanisms for one motion: a keyframe for the
              arrival (the element mounts already at its width, so a transition
              has nothing to animate from) and the `transition-[width]` for
              every later open and close. Anchored right, so a width going to
              zero is a slide off the edge. The canvas pans over the same
              duration and the same curve, so the two read as one movement. */}
          <div
            inert={!inspectorOpen || undefined}
            data-testid="inspector-panel"
            data-open={inspectorOpen || undefined}
            className={cn(
              /* Top to floor. It used to stop where the run drawer started —
                 the drawer held the corner and the panel was cut off at it,
                 which cost the form the room it needs while giving the run
                 list width it had no use for. The drawer yields the width
                 now (`drawerRightInset`), so a plain `bottom-0` is safe: the
                 drawer's controls end at this box's left edge rather than
                 under it, which was the browser-found bug that put
                 `--run-drawer-h` here in the first place. */
              'pointer-events-none absolute inset-y-0 right-0 z-30 flex min-h-0 overflow-hidden',
              /* Not while the grip is held. A 200ms ease on the width is
                 right for an open and a close, which are one movement to a
                 known end; under a drag it is 200ms of the panel arriving
                 where the pointer was, which reads as lag rather than as
                 motion. Same suppression `CodePane` makes on its own grip. */
              !inspectorResize.resizing && 'transition-[width] duration-short ease-standard',
              /* Only when this panel *arrived* open. The keyframe animates
                 `width: 0 → --inspector-w`, and it used to be applied
                 unconditionally — so a panel mounting **closed** still played
                 the opening animation, widening to full and snapping back to
                 nothing. From the outside that is the panel flashing open for a
                 fifth of a second on every first click, which is exactly what
                 it was reported as. `data-open` was false the whole time; the
                 animation was overriding `w-0` while it ran.
                 Every open after mount is the `transition-[width]` above — the
                 two mechanisms this class's own comment describes. */
              arrivedOpen.current && !stepPanel && INSPECTOR_DRAWER_CLASS,
              /* A step opens in the workbench drawer,
                 88 % of the editor (at least 960 px, all of it below 1100 px),
                 not a 360-560 px form. */
              inspectorOpen ? (stepPanel ? WORKBENCH_WIDTH_CLASS : INSPECTOR_WIDTH_CLASS) : 'w-0',
              /* Step Workbench: the drawer covers the canvas, so it sits above
                 the focus-mode pills (`z-40`) too. Under them, the run pill
                 landed on the drawer's header and hid the step's name; the
                 drawer's header carries Test with and the run controls. */
              inspectorOpen && stepPanel && cn('z-50', WORKBENCH_TRAY_CLASS),
            )}
          >
            {/* The grip, over the card's own left edge rather than at the
                box's — the card is the object being resized, and a handle
                floating 12px out in the canvas belongs to nothing. 7px of hit
                area over a 3px rule, which is `CodePane`'s argument unchanged:
                a 1px drag target is a target you miss.

                Only while the panel is open. Closed, the box is `w-0` and this
                would be a handle for resizing something that is not on screen
                — and `overflow-hidden` would clip it to nothing anyway, which
                is a dead 7px column rather than an honest absence. */}
            {inspectorOpen && !stepPanel && (
              <div
                role="separator"
                aria-orientation="vertical"
                aria-label="Resize the step panel"
                title="Drag to resize · double-click to reset"
                data-testid="inspector-grip"
                onPointerDown={inspectorResize.startResize}
                onDoubleClick={inspectorResize.reset}
                className={cn(
                  'pointer-events-auto absolute inset-y-3 left-[9px] z-10 flex w-[7px] cursor-col-resize items-center justify-center',
                  'before:block before:h-8 before:w-[3px] before:rounded-full before:bg-line-2',
                  'hover:before:bg-ink-3',
                  inspectorResize.resizing && 'before:bg-brand',
                )}
              />
            )}
            {/* The card floats in that box rather than filling it: the inset is
                what lets the panel read as a thing laid on the canvas instead
                of a wall built at its edge. */}
            <div
              className={cn(
                'pointer-events-auto h-full shrink-0',
                FLOAT_INSET_CLASS,
                stepPanel ? 'w-full' : INSPECTOR_WIDTH_CLASS,
              )}
            >
              {stepPanel && selectedId ? (
                <StepWorkbench
                  key={selectedId}
                  nodeId={selectedId}
                  runId={runId}
                  upstreamSteps={upstreamSteps}
                  pinnedData={pinnedData}
                  isFirstStep={upstreamSteps.length === 0}
                  flowId={flowId && !showCrewChat && !composerBusy ? flowId : undefined}
                  stepName={selectedId}
                  params={selected?.data.instance?.params}
                  paramDefaults={effectiveParams(selected?.data.manifest, {})}
                  hasDownstream={(downstreamCount ?? 0) > 0}
                  getDefinition={getDefinition}
                  sendPlanSteps={sendPlanSteps}
                  onContinue={
                    onContinueFrom && !belongsToFlow
                      ? () => onContinueFrom(selectedId)
                      : undefined
                  }
                  onResume={onResumeFrom && !belongsToFlow ? () => onResumeFrom(selectedId) : undefined}
                  rail={rail}
                  onMoveTo={onSelectStep}
                  onRestoreConfig={composerBusy ? undefined : onRestoreConfig}
                  changedSinceRun={selectedChanged}
                  runChange={runChange}
                  inboundSources={inboundSources}
                  inputStale={inputStale}
                  onRefreshInput={onRefreshInput}
                  variables={variables}
                  onEditVariables={onEditVariables}
                  isTrigger={selected?.data.manifest?.kind === 'trigger'}
                  onClose={() => setInspectorOpen(false)}
                  flowName={belongsToFlow ?? flowName}
                  caseScope={caseScope}
                  nodeType={selected?.data.manifest?.name}
                  crewStep={
                    showCrewChat &&
                    (isCrewMemberNodeId(selectedId) ||
                      CREW_LEAD_TYPES.has(selected?.data.instance?.type ?? ''))
                  }
                  showTestsMenu={flowBarHidden}
                  position={stepNeighbours(selectedId, stepOrderIds ?? [])}
                >
                  {inspector}
                </StepWorkbench>
              ) : (
                inspector
              )}
            </div>
          </div>
          {/* The way back in, for anyone who closed the panel and has since
              scrolled the step off screen. The lit tile is the other way, and
              the more likely one — this is the belt to its braces, so it is a
              quiet pill rather than a second primary. */}
          {!inspectorOpen && !runPlan && (
            <ConfigurePill host={canvasPane} onClick={() => setInspectorOpen(true)}>
              Configure step
            </ConfigurePill>
          )}
        </>
      )}
    </>
  );
}

/** A child flow's unsaved draft, on its way out to the page that can save it. */
export interface ChildDraft {
  readonly flowId: string;
  /** What to call this flow when a save of it is refused. "Couldn't save Enrich
   *  leads" is actionable; "save failed" with three documents in flight is not. */
  readonly name: string;
  readonly definition: FlowDefinition;
}

/** The run panel as the page hands it to the canvas, which
 *  adds what only it can do — select and frame a row's step, and reopen the
 *  step drawer for Back. */
export type RunPlanDock = Omit<RunPlanPanelProps, 'onSelectRow' | 'selectedNodeId' | 'onBack' | 'backLabel'> & {
  /** Continue from here: the step whose panel Back returns to. */
  backTo?: string;
  /** Bumped on every open, so an open over the step drawer shuts it. */
  openSignal?: number;
};

/**
 * The editor surface: node palette (P2.4) beside the React Flow canvas,
 * mirroring the demo's `.canvas-wrap` (240px left panel + canvas). Owns the
 * nodes/edges state for an in-memory draft (persistence lands with P2.6),
 * rejects port-incompatible connections via `arePortsCompatible` before an
 * edge can be drawn, and keeps the demo canvas look (dot grid on `--page`,
 * hairline edges, brand accent when selected). Steps land by dragging from
 * the palette to the pointer position, or by click (staggered placement).
 */

import {
  addEdge,
  Background,
  BackgroundVariant,
  ConnectionLineType,
  getNodesBounds,
  getViewportForBounds,
  ReactFlow,
  ReactFlowProvider,
  useEdgesState,
  useNodesState,
  useReactFlow,
  useStore,
  type Connection as RFConnection,
  type Edge,
  type IsValidConnection,
  type OnMoveStart,
} from '@xyflow/react';
import '@xyflow/react/dist/style.css';
import {
  ChevronLeft,
  MessageSquare,
  PanelLeftClose,
  PanelLeftOpen,
  Plus,
  Redo2,
  Repeat2,
  SlidersHorizontal,
  Sparkles,
  Undo2,
  Spool,
} from 'lucide-react';
import {
  useCallback,
  useEffect,
  useMemo,
  useReducer,
  useRef,
  useState,
  type MouseEvent as ReactMouseEvent,
  type ReactNode,
} from 'react';
import { createPortal } from 'react-dom';

import { useQueries, useQuery, useQueryClient } from '@tanstack/react-query';

import { useAttachedTools } from '../components/attachments/useAttachedTools';
import { useAttachmentCatalogs } from '../components/attachments/useAttachmentCatalogs';
import { isFieldVisible } from '../components/fields/paramFields';
import { ApprovalBanner } from '../components/runs/ApprovalBanner';
import { ConversationPanel } from '../components/runs/CrewTranscript';
import { RunFailureBanner } from '../components/runs/RunFailureBanner';
import { runUsage } from '../components/runs/run-usage';
import { hasAgentTrace } from '../components/runs/AgentTracePanel';
import { RunDetailsFold } from '../components/runs/RunDetailsFold';
import { RunSwitcher } from '../components/runs/RunSwitcher';
import { runProgress } from '../components/runs/run-hero';
import { runTraceLinks } from '../lib/observability';
import type { RunOverallStatus } from '../components/runs/runtree/run-detail';
import { Button, SegmentedTabs, useToast } from '../components/ui';
import { ApiError } from '../lib/api';
import {
  createFlow,
  getFlow,
  getRun,
  getRunDefinition,
  getRunEvents,
  getRunSteps,
  listFlows,
  listRuns,
  listTriggerHealth,
  publishFlow,
  type StudioFlow,
  type TriggerHealth,
} from '../lib/flows';
import { pendingApproval } from '../lib/run-approval';
import { parseRunFailure } from '../lib/run-errors';
import { convergeLanes } from './edge-lanes';
import { reconnectEdges } from './edge-reconnect';
import type { UpstreamRef } from './upstream-ref';
import { CanvasFurniture, FOCUS_VIEW_OPTIONS } from './CanvasFurniture';
import { RunPlanPanel, type RunPlanPanelProps } from './RunPlanPanel';
import { DEFAULT_CANVAS_TOOL, gesturesFor, toolForKeyCode } from './canvas-tool';
import type { CanvasTool } from './canvas-tool';
import { openGlobalSearch } from '../lib/search';
import { CommandPalette, type Command } from './CommandPalette';
import { EmptyCanvasState } from './EmptyCanvasState';
import { AddStepDialog } from './AddStepDialog';
import { AddMemberDialog, type CrewPick, type MemberSeed } from './AddMemberDialog';
import { NewMemberAgentDialog } from './NewMemberAgentDialog';
import { CanvasActionsProvider } from './canvas-actions';
import { DrillInProvider, drillInTarget, type TrailStep } from './drill-in';
import { SubflowGroupNode, SUBFLOW_HEADER_CLASS } from './SubflowGroupNode';
import { childFlowId, isChildFlowStep } from './subflow-nodes';
import {
  childPositionFor,
  frameOriginFor,
  parseSubflowEdgeId,
  parseSubflowNodeId,
  projectSubflow,
  subflowNodeId,
  type FrameOrigin,
  type SubflowRefusal,
} from './subflow-projection';
import { readExpandedSteps, writeExpandedSteps } from './subflow-expansion';
import type { SubflowGroupNodeType } from './subflow-types';
import { useNavigate } from 'react-router';

import { EDGE_TYPES } from './DataEdge';
import {
  EdgeInsertContext,
  downstreamOf,
  insertEligibility,
  insertLayout,
  insertPorts,
  isInsertableEdge,
  spliceEdges,
  type EdgeInsertTarget,
} from './edge-insert';
import { bridgeEdges } from './delete-heal';
import { dropEdge, dropEligibility, portDrop, type ConnectEndState, type PortDrop } from './drop-connect';
import { replaceEligibility, replaceNode } from './replace-node';
import { edgePortLabel } from './edge-run-state';
import {
  clearInspectorWidth,
  readInspectorWidth,
  useDockOpen,
  useLayoutReset,
  writeInspectorWidth,
} from './editor-prefs';
import { isEditableTarget, useEscapeChain } from './keyboard';
import { ReadOnlyCanvasPill, type ReadOnlyPillContent } from './ReadOnlyCanvasPill';
import { lastRunTelemetry } from './last-run';
import { runSummary } from './run-progress';
import { downstreamReaders, stepsRunFirst } from './run-from-preflight';
import { cannotDryRun, sendingSteps, type SendPlanSteps } from './send-plan';
import { runModeBanner } from './run-mode';
import { RunModeBanner } from './RunModeBanner';
import { isRunInFlight, shortRunId, useEditorRun } from './use-editor-run';
import {
  frameMembership,
  inheritMembership,
  offsetOf,
  reflowOffsets as computeReflowOffsets,
  toDisplay,
  toStored,
  type Point as ReflowPoint,
  type ReflowMembership,
} from './subflow-reflow';
import { NODE_SLOT_W, TILE_SIZE } from './tiles';
import {
  crewLeadCanvasNode,
  crewMemberGraph,
  edgeId,
  flowToGraph,
  graphToConnections,
  graphToFlow,
  newNodeInstance,
  type CanvasNode,
  MEMBER_NODE_TYPE,
  type MemberCanvasNode,
  type MemberGhostCanvasNode,
} from './convert';
import type { ContextStep } from './composer/context';
import {
  isEmptyOverlay,
  overlayChangeCount,
  proposalOverlay,
  type NodeEdit,
} from './composer/proposal';
import {
  agentReferenceLint,
  agentToolLint,
  agentsNeedingApproval,
  crewLeadAgentLint,
  crewReferenceLint,
  subflowReferenceLint,
  crewAgentLint,
  crewLint,
  ifBranchLint,
  loopLint,
  memberCapabilityLint,
  pipelineLint,
  requiredParamLint,
  codeInputLint,
  portReferenceLint,
  respondLint,
  variableLint,
  CREW_LEAD_TYPES,
  crewLeadLimitLint,
  scheduleTriggerLint,
  type FlowLintIssue,
} from './flow-lint';
import {
  extractionEligibility,
  loopBodyDefinition,
  loopStepInstance,
  replaceChainWithLoop,
  LOOP_TYPE,
} from './extract-loop';
import {
  buildRegistry,
  dirtyDocs,
  docsSnapshot,
  markSaved,
  selectedChildContext,
  withDocEdit,
  EMPTY_REGISTRY,
  type DocRegistry,
} from './canvas-docs';
import { isCrewMemberNodeId, isProjectedId } from './projection-ids';
import {
  addStepToChild,
  applyChildChanges,
  connectInChild,
  deleteEdgesInChild,
  reconnectInChild,
} from './subflow-edit';
import { canRedo, canUndo, docSnapshot, historyReducer, initHistory } from './history';
import { removalNotice } from './draft-summary';
import { StepSettingsHistory } from './StepSettingsHistory';
import type { StepHistoryControls } from './StepPanelHeader';
import { useCrewLayout } from './crew-layout';
import { memberToolIds } from './member-capabilities';
import { mergeMemberDims, partitionCanvasChanges, type MemberDims } from './member-dims';
import {
  addMember,
  applyMemberEdit,
  isSyntheticMemberId,
  removeMember,
  type MemberRecord,
} from './members-projection';
import { nodeIdProblem, renameRefsInParams } from './node-rename';
import { AgentDriftContext } from './AgentReferenceControl';
import type { AgentDrift } from '../lib/flows';

const NO_DRIFT: readonly AgentDrift[] = [];
import { ComposerChatPanel } from './ComposerChatPanel';
import { CrewChatPanel, type CrewChatLive } from './CrewChatPanel';
import { EASE_STANDARD } from './easing';
import {
  FLOAT_INSET_CLASS,
  FLOAT_INSET_PX,
  FLOAT_TOP_CLASS,
  INSPECTOR_DRAWER_CLASS,
  INSPECTOR_WIDTH_CLASS,
  RUN_PLAN_WIDTH_CLASS,
  clampInspectorWidth,
  editorGridColumns,
  editorLeftTrackPx,
  inspectorWidthFromDrag,
  inspectorWidthPx,
  isStepInspector,
  sidePanelOccupant,
} from './inspector-layout';
import { MemberInspector } from './MemberInspector';
import { MemberWorkbench } from './MemberWorkbench';
import { MemberGhostNode, MemberNode } from './MemberNode';
import { ParamPanel } from './ParamPanel';
import { StepWorkbench } from './steppanel/StepWorkbench';
import { stripViewport } from './steppanel/workbench-layout';
import { type RunChange, changedSince, runChangeFor, staleDownstream } from './staleness';
import { type BuildProgress, buildProgress } from './build-progress';
import { attemptsFor, useAttemptsRevision } from './steppanel/attempts';
import { useTestWith } from './use-test-with';
import { flowSuitesKey, getFlowSuites } from '../lib/evals';
import { type Rail, railFor } from './steppanel/step-rail';
import type { InboundSource } from './steppanel/MergeInputsCard';
import { arePortsCompatible } from './ports';
import type { NodeRunState, RunProgress } from './run';
import { SaveRunAsCase } from './SaveRunAsCase';
import { RunBody } from './rundrawer/RunBody';
import { RunDrawer } from './rundrawer/RunDrawer';
import { RunHeadline } from './rundrawer/RunHeadline';
import { RunsSummary } from './rundrawer/RunsSummary';
import { RunListView } from './rundrawer/RunListView';
import { crewDefinitionStates, crewTileId } from '../components/runs/crew-node-state';
import type { CrewFocus } from '../components/runs/CrewRunBody';
import { type RunDrawerMode, drawerRightInset, isOverlayMode } from './rundrawer/drawer-layout';
import { RUN_HISTORY_ENABLED, runListPageSize } from './rundrawer/run-list';
import { useRunDrawer } from './rundrawer/useRunDrawer';
import { useRunList } from './rundrawer/useRunList';
import { useRunTree } from './rundrawer/useRunTree';
import { TamtreeNode } from './TamtreeNode';
import { stepNeighbours, stepOrder } from './steppanel/step-order';
import type { CaseScope } from './TestWithMenu';
import { upstreamIds } from './upstream-steps';
import { isSideEffecting } from './types';
import type {
  FlowDefinition,
  NodeManifest,
  NodeSettings,
  PinnedData,
  PinnedItem,
  TestDataSource,
  PortType,
  VariableSpec,
} from './types';
import { listAgents } from '../lib/agents';
import { cn } from '../lib/utils';
import { CaseScopeBand } from './CaseScopeBand';
import { RunDataBand } from './RunDataBand';
import { caseEditHref } from './CaseUnfitDialog';
import { useCaseStepConfig } from './use-case-step-config';
import { isModelStep, searchParamsFeedingModel } from './knowledge-shape';
import { effectiveParams, pinDrift, pinNote } from './case-pins';
import { CasePinNote } from './steppanel/CasePinEdit';

/** The crew canvas renders two node variants: real flow nodes and the synthetic
 *  member projection (IC1 — the latter never enters the serialized graph). */
type DisplayNode = CanvasNode | MemberCanvasNode | MemberGhostCanvasNode | SubflowGroupNodeType;

/** How long the canvas animates an expand or a collapse for. A shade past the
 *  `moderate` token the transition itself runs on, so the class outlives the
 *  motion rather than cutting it off at the last frame. */
const REFLOW_SETTLE_MS = 420;

/** How long a frame stays mounted while it shrinks. A shade under the settle
 *  window, so the swap to a tile lands while the transition is still in force
 *  rather than a frame after it has been switched off. */
const COLLAPSE_HOLD_MS = 340;

const NODE_TYPES = {
  tamtree: TamtreeNode,
  member: MemberNode,
  memberGhost: MemberGhostNode,
  subflowGroup: SubflowGroupNode,
};

/** A stable identity for "no trail", so the drill-in context's memo does not
 *  see a new array on every render. */
const EMPTY_TRAIL: readonly TrailStep[] = [];

/** The step panel's line while a past run is viewed (run view modes, V2). */
const VIEWING_RUN_NOTE = 'A past run, shown as it ran. Edit the flow with this run’s data to change anything.';

/** B1: the resting value of the two node-id sets this file keeps — a shared
 *  empty rather than a fresh `new Set()` per render, which would make every
 *  memo that depends on one re-run forever. */
const EMPTY_IDS: ReadonlySet<string> = new Set<string>();

/** Why a frame refused to open, in the words the canvas uses. Short, because
 *  it sits on a 72px tile; the reason is the useful half, not the apology. */
const REFUSAL_TEXT: Record<SubflowRefusal, string> = {
  cycle: 'runs this flow',
  'too-large': 'too big to open here',
  empty: 'no steps yet',
};

/** How many nodes the display graph has to hold before React Flow starts
 *  culling off-screen ones. Above a parent's own tiles plus one full-size
 *  expanded frame (100), so the ordinary case — and the single-frame case the
 *  auto-fit has to measure — never pays for it. */
const CULL_THRESHOLD = 150;

/** How a newly expanded sub-workflow frame is framed. `maxZoom: 1` so a small
 *  child does not come at you — 100% is as close as this canvas ever gets by
 *  itself — and a generous padding because the frame's neighbours are what say
 *  where in the parent you are. */
const FRAME_FIT = { maxZoom: 1, padding: 0.3 } as const;

/** Half a tile, so a click or drop lands the step *centred* on the pointer.
 *  Was `{95, 24}` — half the old 190px card. */
const DROP_OFFSET = { x: TILE_SIZE / 2, y: TILE_SIZE / 2 };

/** How often a pinned run's record is re-read while the run is still going.
 *  Same 1 s `RunDetailPage` uses on the same `['run', id]` key — the two
 *  surfaces read one run, so they should notice it finishing at one speed. */
const PINNED_RUN_POLL_MS = 1000;

function handleName(handle: string | null | undefined, prefix: 'in-' | 'out-'): string {
  if (!handle) return 'main';
  return handle.startsWith(prefix) ? handle.slice(prefix.length) : handle;
}

/**
 * A hairline across the top of the canvas while a run is in flight.
 *
 * It advances by **completed steps**, never by elapsed time — a run's total
 * duration is unknowable, so a time-based bar is a number the UI invented (see
 * `run-progress.ts`). On failure it stops exactly where the run stopped and
 * turns critical: the position is itself the information, so animating it to
 * full or resetting it to zero would destroy the one thing it has to say.
 *
 * Deliberately a bare 2px line and nothing else. The step count and elapsed
 * time live in the header chip, which is where a number belongs; a second
 * numeric readout on the canvas would compete with the tiles.
 *
 * **W6: the model is the run's, not the stream's.** This read `runSummary` off
 * the SSE stream, which exists only for a run *this browser session started* —
 * the same hole W8 found under the step panel. So a run opened with `?run=` and
 * still going drew every tile in its true state under a canvas with no progress
 * on it at all. It takes the numbers now, and `FlowCanvas` derives them from
 * whichever source is authoritative: the stream while it is open (it is ahead of
 * any fetch), the fetched tree otherwise. The 2px hairline presentation is
 * unchanged and deliberate — only the model is shared.
 */

export interface CanvasRunProgress {
  /** 0–1, clamped by whoever computed it. */
  fraction: number;
  completed: number;
  total: number;
  /** `4 of 6 steps`, for `aria-valuetext`. */
  label: string;
  failed: boolean;
  /** The run's own state, for the two non-failure paints. */
  status: string;
}

function RunProgressBar({ progress }: { progress: CanvasRunProgress | null }) {
  // Elapsed is not shown here, so this only needs to re-render when the run
  // does — no timer.
  if (!progress) return null;
  const done = progress.status === 'succeeded';
  const stopped = progress.status === 'cancelled';
  return (
    <div
      role="progressbar"
      aria-label="Run progress"
      aria-valuemin={0}
      aria-valuemax={progress.total}
      aria-valuenow={progress.completed}
      aria-valuetext={progress.label}
      className="pointer-events-none absolute inset-x-0 top-0 z-20 h-[2px] bg-line-2"
    >
      <div
        className={cn(
          'h-full transition-[width] duration-moderate ease-standard',
          progress.failed ? 'bg-danger' : done ? 'bg-good' : stopped ? 'bg-ink-3' : 'bg-brand',
        )}
        style={{ width: `${progress.fraction * 100}%` }}
      />
    </div>
  );
}

/* E6 moved `isEditableTarget` to `keyboard.ts`, beside the Escape chain that
   needs it: "did this keystroke land in a text field" is a rule about the
   editor's keyboard, not about the canvas, and the canvas is simply its
   loudest caller. Re-exported so the four call sites below and everything that
   already imported it from here keep one name for it. */
export { isEditableTarget };

/**
 * E7 — the Composer's own dock, down the **left** edge of the editor.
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
  /** §20.3: the Composer holds the dock. Off by default so non-canvas callers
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
  /** CF3.2 — the member the panel's **Test this member** was last pressed for,
   *  named in the composer's placeholder. Not a scope: see `CrewChatPanel`. */
  testMember?: string | null;
  /** R2-F-004: the crew Test panel's badge reads this rather than hardcoding
   *  "Draft" — 0 or undefined means never published. */
  publishedVersion?: number;
  /** The selected node's id — the Composer's default context chip (B3). */
  selectedId: string | null;
  /** B3: every step, named — the Composer's context chips and its picker. */
  contextSteps?: ContextStep[];
  /** The live canvas draft, read at send time — see `ComposerChatPanelProps`. */
  getDraft?: () => FlowDefinition | null;
  /** Apply a composed definition as one undo step. */
  onComposerApply?: (definition: FlowDefinition) => void;
  /** B1: hold a turn's product as a proposal, decide on it, drop it. The
   *  canvas owns the pending definition (it is what draws the ghosts); the
   *  panel owns the record of what was decided. */
  onComposerPropose?: (definition: FlowDefinition) => void;
  onComposerApplyProposal?: (definition: FlowDefinition) => void;
  onComposerDiscardProposal?: () => void;
  /** B2: a change row hovered, and a change row clicked. */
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
  /** Select a step from an open item the composer raised about it (§4). */
  onComposerSelectNode?: (nodeId: string) => void;
  /** The canvas's own history stack — offered on the Composer's build card so
   *  "one undo away" is a button, not just ⌘Z. Same guard as the toolbar's
   *  Undo: a no-op while a turn is in flight or the stack is empty. */
  onComposerUndo?: () => void;
  composerCanUndo?: boolean;
  /** T4.4: whether the dock holds its full column or B5's 52px rail. The panels
   *  inside stay **mounted either way** — an in-flight composer turn or a crew
   *  chat SSE stream must survive a collapse. Undefined means always open, for
   *  the tests and non-canvas callers that have no collapse control. */
  dockOpen?: boolean;
  onToggleDock?: () => void;
}

export interface EditorSidePanelProps {
  /** What the member workbench's test chat is running, for the run list's
   *  marker. */
  onMemberChatLive?: (live: CrewChatLive) => void;
  /** Step Workbench 4.2: the draft as edited, for Test step. */
  getDefinition?: () => unknown;
  /** Step Workbench 4.2: Continue from here — a real `scope=from` run. */
  onContinueFrom?: (nodeId: string) => void;
  /** resume-plan R8: a step that failed in the pinned run — the run panel
   *  again, started on that step, with the run as its data. */
  onResumeFrom?: (nodeId: string) => void;
  /** Step Workbench 4.3: the selected step's neighbours, for the rail. */
  rail?: Rail;
  /** Step Workbench 4.4: put a whole config back, as one undo entry. */
  onRestoreConfig?: (params: Record<string, unknown>) => void;
  /** Step Workbench 6.1: the selected step changed since the open run, or a
   *  step feeding it did; and how to refresh its input. */
  changedSinceRun?: boolean;
  inputStale?: boolean;
  /** resume-plan R3: what changed since the run, for the Output pane. */
  runChange?: RunChange | null;
  /** resume-plan R7c (D12): the run panel, floated at the narrow inspector
   *  width so the canvas stays in view. While it is open the step drawer is
   *  shut; the panel's Back reopens it. */
  runPlan?: ReactNode;
  /** Bumped each time the run panel is opened, also onto a panel already
   *  open (Continue from here in a drawer opened over it), so the drawer
   *  shuts every time rather than only on the panel's first open. */
  runPlanSignal?: number;
  onRefreshInput?: (sourceNodeId: string) => void;
  /** C3: where a full-editor overlay owned by the inspector mounts. The code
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
  /** C6: the selected step's inbound edges, by input port — what a Merge's
   *  Inputs card names. Derived on the canvas because the panel has no edges. */
  inboundSources?: InboundSource[];
  /** Crew editor. Not a cell occupant any more (E7 moved the chat dock to the
   *  left edge) — it is still what suppresses the inspector's **Run from here**,
   *  which a crew has no per-step run for. */
  showCrewChat: boolean;
  /** A crew's member drawer carries the crew chat. Off while a past run is
   *  viewed: the chat talks to the draft, not to the run on the canvas. */
  memberChat?: boolean;
  /** B2: the pending proposal's before/after for the selected step, when it
   *  has one — the inspector prints it above the fields it is about. */
  proposedEdit?: NodeEdit;
  /** Soft freeze: hold the user's param edits while a turn is in flight. */
  composerBusy?: boolean;
  /** What the inert step panel says about why. Defaults to the Composer's
   *  soft-freeze line; a viewed run (V2) says it is a past run instead. */
  readOnlyNote?: string;
  /** test-case-configuration K9: the loaded test case's band on the step panel. */
  caseBand?: ReactNode;
  /** The draft on a past run's data: the step panel's "not this run" band. */
  runDataBand?: ReactNode;
  /** Workbench redesign H3: the same choice as `caseBand`, as data, for the
   *  workbench's case chip. */
  caseScope?: CaseScope;
  /** send-plan S11: the picked case replays this step's pinned output. The
   *  panel shows the settings that made it, read-only, with `note` in its
   *  band; the workbench's test controls stay (unlike `composerBusy`). */
  casePin?: { params: Record<string, unknown>; note: ReactNode };
  /** Persisted flow id. */
  flowId: string;
  /** The selected node, or null when nothing is selected. */
  selected: CanvasNode | null;
  selectedId: string | null;
  /** A selected synthetic crew-member node (Task 2.2) — takes the panel cell,
   *  ahead of chat/inspector, and renders the member editor. */
  selectedMember?: MemberCanvasNode | null;
  upstreamNames: string[];
  upstreamSteps: UpstreamRef[];
  runId?: string;
  pinnedData: PinnedData;
  /** manual-trigger-panel D1: write a trigger's typed values (its pin). */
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
  /** CF3.2 — the member panel's **Test this member**: focus the crew's docked
   *  test chat with this member named in it. Omitted on a canvas with no crew
   *  chat, where the footer then carries no test verb rather than a dead one. */
  onMemberTest?: () => void;
  /** CF3.1 — shut the member inspector while keeping the member selected on the
   *  canvas, mirroring the step panel's close. */
  onMemberClose?: () => void;
  /** The crew's published version, for the member drawer's test chat badge. */
  publishedVersion?: number;
  onRunFrom?: (nodeId: string) => void;
  /** Why "Run from here" is unavailable, when it is. A child's step is run by
   *  its parent, and saying so beats a control that is simply missing. */
  runFromDisabledReason?: string;
  /** Earlier steps with no data that "Run from here" will run first. */
  /** Send plan S4: the flow's sending / can't-dry-run steps and this step's Live up to here. */
  sendPlanSteps?: SendPlanSteps;
  /** The flow this step belongs to, when that is *not* the flow on the canvas —
   *  i.e. a step inside an expanded sub-workflow frame. A step panel that looks
   *  identical whichever document you are editing is how somebody edits the
   *  wrong workflow. */
  belongsToFlow?: string;
  runPending?: boolean;
  /** P2c: the draft's §6.7 variables, for the step panel's "This run" group,
   *  and the way to Flow settings from its empty state. */
  variables?: readonly VariableSpec[];
  onEditVariables?: () => void;
  /** Declare a variable from the step that writes it — passed straight through
   *  to the step panel's undeclared-write notice. */
  onDeclareVariable?: (spec: VariableSpec) => void;
  /** C8: every id in execution order, for the inspector's `◂` / `▸` nav. */
  stepOrderIds?: string[];
  /** UX1 H2: the flow's name, for the workbench bar's breadcrumb. */
  flowName?: string;
  /** UQ7: the flow toolbar is hidden (focus mode hides its pills while a
   *  panel is open), so the workbench bar carries Tests ▾ itself. */
  flowBarHidden?: boolean;
  /** C8: select another step from the inspector's nav. */
  onSelectStep?: (id: string) => void;
  /** The crew lead panel's "Add member" — opens the canvas's member catalogue. */
  onAddMember?: () => void;
  /** C8: the step a run is executing, when it is not the selected one. */
  otherRunningStep?: string | null;
  /** C8: stop the run in flight and run from the selected step instead. */
  onStopAndRun?: () => void;
  /** C5: how many steps a run from the selected step would re-run after it. */
  downstreamCount?: number;
  /** C5: hovering Run from here dims the canvas outside that run's scope. */
  onRunScopeHover?: (active: boolean) => void;
  /** §17.10 per-node settings (retries / on_error / timeout). */
  onSettingsChange?: (patch: Partial<NodeSettings>) => void;
  /** W4: live (per-keystroke) update / blur commit for the note field, same
   *  batching boundary as `onParamInput`/`onParamCommit`. */
  onNoteInput?: (note: string | null) => void;
  onNoteCommit?: () => void;
  /** The selected step's state in the current run, for the inspector header. */
  selectedRunState?: NodeRunState;
  /** P0.3: whether the run `selectedRunState` came from has finished. Undefined
   *  when no run is in view, which is what the chip reads as "not run yet". */
  selectedRunFinished?: boolean;
  onDuplicateNode?: () => void;
  onReplaceNode?: () => void;
  onDeleteNode?: () => void;
  /** Draft history: open the selected step's Settings history. */
  onSettingsHistory?: () => void;
  /** The canvas's undo / redo, repeated in the step panel header. */
  stepHistory?: StepHistoryControls;
  /** T1.3: rename the selected step. Undefined when there is nothing selected
   *  or the Composer holds the flow. */
  onRenameNode?: (nextId: string) => void;
  /** Every id currently in the graph — what a rename is checked against. */
  nodeIds?: string[];
  /** T1.1: bumped when a step is clicked on the canvas, including one that is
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
  /** C7: told the width the panel has been dragged to, and `null` when it has
   *  been reset to "never dragged". Reported *up* rather than applied here
   *  because `--inspector-w` is read by the canvas furniture, the read-through
   *  strip, the run drawer's right inset and the drawer keyframe as well as by
   *  this panel, and the one element that is an ancestor of all of them is the
   *  editor grid — which this component is inside.
   *  Everything visual comes back through that property, so the panel's own box
   *  still measures itself in `INSPECTOR_WIDTH_CLASS` and never in state. */
  onInspectorWidthChange?: (width: number | null) => void;
  /** Design spec §A3: told when the Code field's insert picker (in the panel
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

/** `--motion-duration-short`, which is what the drawer's keyframe and its
 *  transition both run at. Duplicated here because React Flow's pan takes a
 *  number of milliseconds, not a custom property — the canvas and the panel
 *  moving for different lengths of time is exactly the mismatch the eye
 *  catches, so `tokens.test.ts` holds the two together.
 *
 *  Paired with `EASE_STANDARD`, which is `--motion-easing-standard` written as
 *  a JS function: same length *and* same curve, or the two would agree only at
 *  the ends and visibly disagree in the middle. */
export const DRAWER_MS = 200;

/** The drawer's motion, as React Flow takes it. */
const DRAWER_PAN = { duration: DRAWER_MS, ease: EASE_STANDARD } as const;

/**
 * T4.4 — the dock's collapse/expand control, on the panel's own edge.
 *
 * The column used to be reserved whether or not anything wanted it: 320px of
 * composer (380 on a crew) held open while the author dragged steps around.
 * This gives it back on demand, and the *panel stays mounted* behind the
 * collapse — an in-flight composer turn or a crew-chat stream must not be
 * killed by someone asking for room.
 *
 * One control in two positions rather than two controls. Open, the handle hangs
 * off the dock's **right** edge below the floating run rail (`top-16`) — E7 put
 * the dock on the left, and a handle that stayed on the left would be a control
 * for closing the panel sitting outside the window. Collapsed, the control is
 * the whole rail (`CollapsedDockButton`). Both are ≥44px on a coarse pointer
 * (phase-1's touch baseline) and neither is a hover-only reveal, because a
 * control you cannot find on a tablet is a column you can never get back.
 */
function DockHandle({ open, onClick }: { open: true; onClick: () => void }) {
  return (
    <button
      type="button"
      data-testid="dock-handle"
      aria-expanded={open}
      title="Hide the panel (⌘\\)"
      onClick={onClick}
      className={cn(
        'z-30 flex items-center justify-center rounded-md border border-line-2 bg-surface text-ink-3 shadow-sm',
        'hover:border-brand hover:text-brand-ink pointer-coarse:min-h-[44px] pointer-coarse:min-w-[44px]',
        // Hangs entirely over the canvas, flush with the dock's right edge.
        // `-right-3` on a 28px control left 16px sitting on the Composer lede
        // ("Describe…"). `translate-x-full` keeps the whole button out of the
        // panel at both the 28px and the 44px coarse sizes.
        'absolute right-0 top-16 h-7 w-7 translate-x-full',
      )}
    >
      <PanelLeftClose className="h-4 w-4" aria-hidden />
      <span className="sr-only">Hide the panel</span>
    </button>
  );
}

/**
 * The collapsed dock: the rail's full height *is* the button. Nothing else
 * lives on a 52px column, so asking the author to hit the 34px badge on it was
 * a precision demand with no competing target to justify it — the badge is now
 * the affordance, not the hit area.
 *
 * It keeps `dock-handle`'s testid and `aria-expanded={false}`: to a screen
 * reader and to a test this is still the one control that reopens the column,
 * and folding the badge into it means there is no nested button to disagree
 * with about what a click on the rail does.
 */
function CollapsedDockButton({
  onClick,
  collapsedBrand,
  children,
}: {
  onClick: () => void;
  /** Swaps the generic panel icon for the occupant's own badge so the strip
   *  reads as "Composer" (or "Thread") rather than anonymous chrome. */
  collapsedBrand?: 'composer' | 'thread';
  children?: ReactNode;
}) {
  const composer = collapsedBrand === 'composer';
  const thread = collapsedBrand === 'thread';
  return (
    <button
      type="button"
      data-testid="dock-handle"
      data-brand={collapsedBrand}
      aria-expanded={false}
      title={
        composer ? 'Show the Composer (⌘\\)' : thread ? 'Show the thread (⌘\\)' : 'Show the panel (⌘\\)'
      }
      onClick={onClick}
      className={cn(
        // `pt-3` sits on the button, not the rail around it: the badge still
        // shares the floating run pill's top edge, and the padding above it is
        // part of the hit area rather than an inert 12px lip.
        'group z-30 flex min-h-0 flex-1 flex-col items-center gap-2.5 pt-3 transition-colors',
        composer ? 'hover:bg-compose-soft' : thread ? 'hover:bg-dry-run-soft' : 'hover:bg-surface-2',
      )}
    >
      {/* Soft, not solid. The rail is a closed door, not an action — a filled
          violet tile on a 52px strip reads with the weight of the panel's own
          Send button while doing nothing but reopening a column. The wash and
          the ring say "Composer" just as clearly at a tenth the volume.
          `group-hover` moves with the rail now, so the badge still lights up
          for a click landing anywhere on the column. */}
      <span
        aria-hidden
        className={cn(
          'grid shrink-0 place-items-center',
          composer
            ? 'h-[34px] w-[34px] rounded-xl border border-compose-ring bg-compose-soft text-compose group-hover:bg-compose-soft-2'
            : thread
              ? 'h-[34px] w-[34px] rounded-xl border border-dry-run/30 bg-dry-run-soft text-dry-run-ink'
              : 'h-8 w-8 rounded-md border border-line-2 bg-surface text-ink-3 shadow-sm group-hover:border-brand group-hover:text-brand-ink',
        )}
      >
        {composer ? (
          <Sparkles className="h-[17px] w-[17px]" strokeWidth={2.25} />
        ) : thread ? (
          <Spool className="h-[17px] w-[17px]" strokeWidth={2.25} />
        ) : (
          <PanelLeftOpen className="h-4 w-4" />
        )}
      </span>
      <span className="sr-only">
        {composer ? 'Show the Composer' : thread ? 'Show the thread' : 'Show the panel'}
      </span>
      {children}
    </button>
  );
}

/**
 * C7 — how wide the reader has made the step panel, and the drag that sets it.
 *
 * Mirrors `useCodeHeight` down to the pointer capture and the double-click
 * reset, because it is the same gesture on a different axis and a second
 * dialect of it would be a second thing to get right. Three things differ, and
 * each of them is a property of *this* dock rather than a preference:
 *
 * - **The value can be `null`.** The other docks open at a default written
 *   down in JS; this one opens at a CSS `clamp` of the viewport. "Never
 *   dragged" therefore has to stay expressible all the way out to the caller,
 *   or resetting would mean pinning the panel at whatever the clamp happened
 *   to say on the monitor the reset was pressed on.
 * - **The clamp needs the viewport**, which the drag reads at pointer-down
 *   rather than on every move: a window resized mid-drag is not a thing, and
 *   `window.innerWidth` per pointer event is a layout read per frame.
 * - **Nothing here sizes anything.** The number goes up to the grid, which
 *   publishes it as `--inspector-w`; the panel then measures itself off that
 *   property like every other consumer. State that drew the panel *and* was
 *   reported upward would be the same width in two places, disagreeing for one
 *   frame on every drag.
 */
/** Step Workbench 3.3 (D10): the drawer's width as a utility — the whole
 *  canvas column, and the whole editor below 1100 px. */
/* The drawer is a sheet over the whole canvas column: opaque, edge to edge,
   so no tile, edge, Add step pill or run dock shows through or around it. It
   never covers the Composer (`--editor-left` is that column's width). The
   40 px strip of canvas it used to leave read as the drawer sitting *on top
   of* the flow rather than replacing it; the step rail in the drawer's header
   is the orientation that strip was for. */
// Spelled out: Tailwind only compiles class names it can read whole.
const WORKBENCH_WIDTH_CLASS = 'w-full min-[1100px]:w-[calc(100%-var(--editor-left,0px))]';
/** The drawer's tray: the ground the three panes sit on. */
const WORKBENCH_TRAY_CLASS = 'pointer-events-auto bg-surface-2 border-l border-line-2';
const WORKBENCH_RIGHT = '100%';
/** Step Workbench 6.1: the stable "nothing changed" answer. */
const NO_CHANGES: ReadonlySet<string> = new Set<string>();

function useInspectorWidth(onChange?: (width: number | null) => void) {
  const [width, setWidth] = useState<number | null>(() => {
    const stored = readInspectorWidth();
    return stored === null ? null : clampInspectorWidth(stored, window.innerWidth);
  });
  const [resizing, setResizing] = useState(false);
  const latest = useRef(width);
  latest.current = width;

  // Reported from an effect, so a width restored from storage reaches the grid
  // on the first render — the same argument `onPanelOpenChange` makes for the
  // open that nobody pressed.
  useEffect(() => {
    onChange?.(width);
  }, [width, onChange]);

  const startResize = useCallback((event: React.PointerEvent) => {
    const viewport = window.innerWidth;
    const startWidth = latest.current ?? inspectorWidthPx(viewport);
    const startX = event.clientX;
    setResizing(true);
    const target = event.currentTarget as HTMLElement;
    target.setPointerCapture(event.pointerId);

    const onMove = (move: PointerEvent) => {
      setWidth(inspectorWidthFromDrag(startWidth, startX, move.clientX, viewport));
    };
    const onUp = () => {
      setResizing(false);
      target.removeEventListener('pointermove', onMove);
      target.removeEventListener('pointerup', onUp);
      // One write on release rather than one per pixel, and only if the drag
      // actually moved: a click on the grip is not a preference.
      if (latest.current !== null) writeInspectorWidth(latest.current);
    };
    target.addEventListener('pointermove', onMove);
    target.addEventListener('pointerup', onUp);
  }, []);

  /** Double-click the grip, and **Reset layout** — back to "never dragged",
   *  which is the viewport clamp, rather than to a default written down here a
   *  second time. */
  const reset = useCallback(() => {
    clearInspectorWidth();
    setWidth(null);
  }, []);
  useLayoutReset(reset);

  return { width, resizing, startResize, reset };
}

const CREW_PANEL_TABS = [
  {
    value: 'build',
    label: (
      <span className="inline-flex items-center gap-1.5">
        <SlidersHorizontal className="size-4" aria-hidden />
        Configure
      </span>
    ),
  },
  {
    value: 'test',
    label: (
      <span className="inline-flex items-center gap-1.5">
        <MessageSquare className="size-4" aria-hidden />
        Try it
      </span>
    ),
  },
] as const;

/**
 * E7 — the editor's **first** column: the Composer, and on a crew the
 * **Configure | Try it** strip that puts the crew chat behind it.
 *
 * It used to be the third column, taking turns with the node inspector for one
 * cell on the right. Turn-taking was the defect: the Composer's whole job is to
 * describe a change to the flow you are looking at, and selecting the step you
 * wanted to describe was what closed it. On the left it simply stays, the
 * inspector floats on the right, and the canvas keeps what is between them.
 *
 * Both panels stay mounted (hidden via CSS) across a tab switch *and* across a
 * collapse to B5's rail: an in-flight composer turn or a crew-chat SSE stream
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
  /** The badge on T4.4's collapsed strip — Composer when that is what hides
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
     one place for T4.4's collapse affordance rather than three. */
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
      {/* §20.3 + T4.4: mounted-hidden while the dock is collapsed, so an
          in-flight turn's EventSource and transcript survive the user reaching
          for more room.

          E7 dropped the other half of that condition. This used to hide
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

          B5 folds the Composer's rail into this strip rather than adding a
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

/**
 * The editor's right-hand cell: the crew's member inspector and agent config
 * facet, which take a real grid track, and the node inspector, which floats
 * over the canvas at `INSPECTOR_WIDTH_CLASS`. Exactly one of them occupies it
 * at a time — `sidePanelOccupant` decides, and it is extracted so that gating
 * is unit testable without mounting React Flow.
 *
 * E7 took the chat panels out of this cell entirely; they are `EditorChatDock`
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
  // T1.1: closing the panel is not deselecting. The step stays lit on the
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
  /* resume-plan R7c: the run panel takes the right edge; the step drawer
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

  /* send-plan S11: a pinned step's panel shows the case's record, not the
     draft. The guard stops typing, not a field that writes on mount (a code
     editor settling its value), and any such write would put the record over
     the draft. So the record's panel writes nothing at all. */
  const ignoreEdit = () => {};
  const inspector = (
    <ParamPanel
      flowName={flowName}
      readOnly={composerBusy || Boolean(casePin)}
      readOnlyNote={(!composerBusy && casePin?.note) || readOnlyNote}
      /* K9 / H3: in the workbench the case chip in its bar says when the case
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
      /* CF4.1 — crew-specific, and here is why, so the next reader does not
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
              /* C7: not while the grip is held. A 200ms ease on the width is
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
              /* Step Workbench 3.3 (D10): a step opens in the workbench drawer,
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
            {/* C7: the grip, over the card's own left edge rather than at the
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

/** resume-plan R7c: the run panel as the page hands it to the canvas, which
 *  adds what only it can do — select and frame a row's step, and reopen the
 *  step drawer for Back. */
export type RunPlanDock = Omit<RunPlanPanelProps, 'onSelectRow' | 'selectedNodeId' | 'onBack' | 'backLabel'> & {
  /** Continue from here: the step whose panel Back returns to. */
  backTo?: string;
  /** Bumped on every open, so an open over the step drawer shuts it. */
  openSignal?: number;
};

export interface FlowCanvasProps {
  /** CE20: the agents the live version pinned that have a newer version. */
  agentDrift?: readonly AgentDrift[];
  /** resume-plan R7c: the run panel, while it is open. */
  runPlan?: RunPlanDock | null;
  /** The run drawer's mode to open in, when the page remounts the canvas
   *  (run view modes: view ⇄ draft) and the drawer should stay as it was.
   *  Absent: docked on a pinned run, else collapsed. */
  initialDrawerMode?: RunDrawerMode;
  /** Told each time the run drawer's mode changes, so the page can hand it
   *  back as `initialDrawerMode` across a remount. */
  onDrawerModeChange?: (mode: RunDrawerMode) => void;
  definition: FlowDefinition;
  manifests: Map<string, NodeManifest>;
  /** Persisted flow id — crew chat threads are keyed on this. */
  flowId: string;
  /** This workflow's name, used to name the flow "Move into a loop" creates
   *  (T3.1). Optional so non-page callers (tests, storyboards) can skip it. */
  flowName?: string;
  /** Bumped by the header's "Try your crew" control to focus the crew chat input. */
  chatFocusSignal?: number;
  /** Passed to `EditorChatDock` — see there. */
  chatHideSignal?: number;
  onTestChatShownChange?: (shown: boolean) => void;
  /** Ask for that same bump from inside the canvas (CF3.2's **Test this
   *  member**). The counter is the page's — it owns the header control that
   *  also bumps it — so the canvas asks rather than keeping a second one and
   *  summing the two, which is how a signal starts arriving twice. */
  onTestChat?: () => void;
  /** Called with the serialized draft after every graph edit (P2.6 save). */
  onDefinitionChange?: (definition: FlowDefinition) => void;
  /** D2: the drafts of every **child** flow edited in this canvas that the
   *  server does not have yet. Reported whenever that set changes, so one Save
   *  press can persist the parent and each of these through its own
   *  `PUT /flows/{id}`. Empty on a canvas where no frame has been edited, which
   *  is the ordinary case. */
  onChildDraftsChange?: (drafts: readonly ChildDraft[]) => void;
  /** Which child flows just saved. Bumping `nonce` clears their dirty flags —
   *  the same shape `reopenSignal` uses, and for the same reason: the page owns
   *  the request, the canvas owns the state, and neither should hold the
   *  other's. Only the ids that *actually* saved, so a partial failure leaves
   *  the rest still marked. */
  savedChildren?: { ids: readonly string[]; nonce: number };
  /** Draft history: a draft the server just restored. Bumping `nonce` applies
   *  it to the canvas as one undo entry (the composer's apply path), so ⌘Z
   *  takes the restore back. */
  restoredDraft?: { definition: FlowDefinition; nonce: number };
  /** Draft history: restore one step from a saved draft. The page owns the
   *  request (it flushes pending saves first) and answers with `restoredDraft`. */
  onRestoreStep?: (revisionId: string, nodeId: string) => Promise<void>;
  /** Version clarity D2b: open the version a pinned run ran on, read-only — the
   *  run headline's "View vN" beside "ran on vN". */
  onViewVersion?: (version: number) => void;
  /** Task 1.2: crew lint issues, emitted only when the issue *set* changes (not
   *  per drag) — the page uses it to block Publish and list flow-level issues. */
  onLintChange?: (issues: FlowLintIssue[]) => void;
  /** Live test-run progress: drives the node rings + the output drawer. */
  run?: RunProgress | null;
  /** P2c: the draft's §6.7 variables, for the step panel's "This run" group,
   *  and the way to Flow settings from its empty state. */
  variables?: readonly VariableSpec[];
  onEditVariables?: () => void;
  /** Declare a variable from the step that writes it — passed straight through
   *  to the step panel's undeclared-write notice. */
  onDeclareVariable?: (spec: VariableSpec) => void;
  /** Partial execution (P3.4): start a test run from the given step. */
  /** Step Workbench 4.2: the draft as edited, for Test step. */
  getDefinition?: () => unknown;
  /** Step Workbench 4.2: Continue from here — a real `scope=from` run. */
  /** Step Workbench 6.1: re-run one upstream step (`scope=step`) on the open
   *  run's data, so a stale input is refreshed and nothing downstream runs. */
  /** Step Workbench 6.2 (D12): move an old draft's pins (a trigger's too) into
   *  its test case named "Default" — an ordinary case since evals-only test
   *  data. Resolves once stored; the canvas then drops them from the draft. */
  /** Step Workbench 8.4: told whenever build progress changes, for the
   *  publish preflight. */
  onBuildProgress?: (progress: BuildProgress) => void;
  onMigratePins?: (body: {
    pins: Record<string, PinnedItem[]>;
    ports: Record<string, string>;
    /** Which pinned steps are triggers: their pin is the case's trigger items. */
    triggers: string[];
  }) => Promise<unknown>;
  onRefreshInput?: (sourceNodeId: string, runId: string) => void;
  onContinueFrom?: (nodeId: string) => void;
  /** resume-plan R8: a step that failed in the pinned run — the run panel
   *  again, started on that step, with the run as its data. */
  onResumeFrom?: (nodeId: string) => void;
  onRunFrom?: (nodeId: string) => void;
  /** Disables "Run from here" while a run is already in flight. */
  runPending?: boolean;
  /** C8: stop the run in flight and run from this step instead — the way out of
   *  the "another run is in progress" banner. Needs the page, which owns the
   *  cancel mutation; omit and the banner still explains, it just cannot act. */
  onStopAndRun?: (nodeId: string) => void;
  /** Fires the whole draft — the header's "Run", reachable from ⌘K so a
   *  build/run loop never needs the mouse. Undefined for a crew, which has no
   *  test run at all (the backend 409s); the command is then absent, not
   *  disabled, because it is not a thing a crew can do. */
  onTestRun?: () => void;
  /** T3.2: a step to select on arrival — a failed run's banner links here with
   *  the node its failure names, and the point of the link is landing on that
   *  node's params rather than on the graph in general. */
  focusNodeId?: string | null;
  /** R2-F-004: the crew Test panel's badge reads this rather than hardcoding
   *  "Draft" — 0 or undefined means never published. */
  publishedVersion?: number;
  /** T4.7: whether the editor is in focus mode, and how to leave it. Owned by
   *  the page (it also drives the app shell), handled here because the canvas
   *  owns the keyboard and the command palette. */
  focusMode?: boolean;
  onToggleFocusMode?: () => void;
  /** T2.6: the flows walked through to get here, innermost last. Handed to the
   *  drill-in context so a link into a child can extend it. */
  trail?: readonly TrailStep[];
  /** T2.6: a viewport to restore instead of the mount-time `fitView` — set by
   *  a breadcrumb going back, so returning to a parent shows the canvas you
   *  left rather than a re-fitted one. */
  restoreViewport?: { x: number; y: number; zoom: number } | null;
  /** Chrome the page floats over the canvas — the refusal/gate banners, and in
   *  focus mode the toolbar pills. It is rendered *inside* the canvas column
   *  rather than over the whole editor because the step panel is a column of
   *  its own now: a full-width overlay would centre its banners across the
   *  panel as well and drop the right-hand pill cluster (Publish, the run
   *  control, the way out of focus mode) straight on the panel's header. The
   *  page still owns what these are; the canvas owns where they may reach. */
  canvasOverlay?: React.ReactNode;
  /** Run view modes (V2): the canvas is showing a past run on the definition
   *  that ran, which is immutable. Every edit is refused at the same guards as
   *  the composer's soft freeze, the step panel is inert, and the Composer is
   *  not offered. The page withholds `onDefinitionChange` alongside this, so the
   *  run's graph can never reach the draft. */
  readOnly?: boolean;
  /** canvas-mode-salience S4: on a read-only *view* (a run as it ran, a
   *  published version), the pill that stands where the edit cluster was. Not
   *  given when the canvas is read-only for another reason (an edit lock, which
   *  has its own band). */
  readOnlyPill?: ReadOnlyPillContent;
  /** flow-test-management R5: the run drawer offers **Save as test case** for
   *  a finished pinned run. The page turns it off where its header carries the
   *  button instead (viewing a run, W1) and for a crew. Not tied to `readOnly`:
   *  a case is saved from the run, not the draft, so a draft someone else is
   *  editing doesn't take it away. */
  saveRunAsCase?: boolean;
}

function FlowCanvasInner({
  agentDrift = NO_DRIFT,
  initialDrawerMode,
  onDrawerModeChange,
  definition,
  manifests,
  flowId,
  flowName,
  chatFocusSignal,
  chatHideSignal,
  onTestChatShownChange,
  onTestChat,
  onDefinitionChange,
  onChildDraftsChange,
  savedChildren,
  restoredDraft,
  onRestoreStep,
  onViewVersion,
  onLintChange,
  run,
  variables,
  onEditVariables,
  onDeclareVariable,
  onRunFrom,
  getDefinition,
  onContinueFrom,
  onResumeFrom,
  onRefreshInput,
  onMigratePins,
  onBuildProgress,
  runPending,
  onStopAndRun,
  onTestRun,
  runPlan,
  focusNodeId,
  publishedVersion,
  focusMode,
  onToggleFocusMode,
  trail,
  restoreViewport,
  canvasOverlay,
  readOnly = false,
  readOnlyPill,
  saveRunAsCase = false,
}: FlowCanvasProps) {
  const initial = useMemo(() => flowToGraph(definition, manifests), [definition, manifests]);
  const [nodes, setNodes, onNodesChange] = useNodesState<CanvasNode>(initial.nodes);
  const [edges, setEdges, onEdgesChange] = useEdgesState<Edge>(initial.edges);
  const [pinnedData, setPinnedData] = useState<PinnedData>(definition.pinned_data ?? {});
  /* Where each trigger's fixture came from. Canvas state rather than a param,
     because it moves with the pin: the two are written in one gesture, undone
     in one entry, and a source that outlived its fixture would be a chip about
     nothing. It rides out in `settings.test_data_sources` (§17.10 draft-only,
     stripped wherever pins are). */
  const [testDataSources, setTestDataSources] = useState<Record<string, TestDataSource>>(
    definition.settings?.test_data_sources ?? {},
  );
  const { screenToFlowPosition, fitView, getNode, getViewport, setViewport } = useReactFlow();
  /* The canvas's own zoom floor, read from the store rather than repeated as a
     literal: the framing below must not zoom past what a user could reach with
     the controls. */
  const minZoom = useStore((state) => state.minZoom);
  const { toast } = useToast();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const wrapper = useRef<HTMLDivElement>(null);
  /* The grid root. Measured (rather than the canvas column) whenever the canvas
     has to reason about the width it is *about* to have: the grid's box does
     not change when the panel opens, so it is the one stable reference while
     the drawer is mid-slide. */
  const editorGrid = useRef<HTMLDivElement>(null);
  const clickDrops = useRef(0);
  const [selectedId, setSelectedId] = useState<string | null>(null);

  /* T3.1: the whole selection, not just the inspector's node — "Move into a
     loop" turns a run of selected steps into a Loop + body flow. */
  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  /* The right-click menu's anchor, in wrapper-relative pixels (null = closed). */
  const [menuAt, setMenuAt] = useState<{ x: number; y: number } | null>(null);
  /* True while the body flow is being created and published — the action is two
     server round trips, and a second click mid-flight would make two bodies. */
  const [extracting, setExtracting] = useState(false);
  /* Measured dimensions of the synthetic member nodes, captured from React Flow's
     ResizeObserver and fed back as `measured` (member-dims.ts). Without this the
     member nodes — merged into the display graph but never into `nodes` state —
     stay `visibility:hidden` forever (v12 can't retain measured dims for our
     re-projected, unmeasured node objects). Real-node changes never land here. */
  const [memberDims, setMemberDims] = useState<MemberDims>({});
  /* CF5: where this crew's members have been dragged, per user per flow. Not in
     the document — `crew-layout.ts` explains why a member's position cannot be —
     so it lives beside `memberDims` rather than in `nodes` state, and it is
     applied to the projection at display time exactly as the measured dims are. */
  const { layout: crewLayout, place: placeMember, forget: forgetMemberLayout } =
    useCrewLayout(flowId);
  /* The crew lead, mirrored for `handleNodesChange`. A drop is stored as an
     offset from the lead, and that callback is React Flow's own — rebuilding it
     on every node edit would re-register the canvas's change handler on every
     keystroke, which is the churn `docRegistryRef` exists to avoid. */
  const crewLeadRef = useRef<CanvasNode | null>(null);
  crewLeadRef.current = crewLeadCanvasNode(nodes);
  /* §20.3 soft freeze: true while a composer turn is in flight. The agent works
     on the snapshot it was sent, so letting the user edit underneath it would
     silently lose one side of the change (rebase-on-conflict is a named wave-2
     follow-up). `composerStop` is the turn's own abort, surfaced on the canvas
     overlay so the user does not have to find the panel footer. */
  const [composerBusy, setComposerBusy] = useState(false);
  /* Every edit guard asks this, not `composerBusy`: a composer turn freezes the
     canvas for a while, a viewed run (V2) for as long as it is on screen. */
  const frozen = composerBusy || readOnly;
  const composerStop = useRef<(() => void) | null>(null);
  const onComposerTurnActive = useCallback((active: boolean, stop?: () => void) => {
    composerStop.current = stop ?? null;
    setComposerBusy(active);
  }, []);

  /* P10.22 undo/redo: a bounded, FE-only stack of draft snapshots, initialized
     from the mount definition (so it resets whenever the canvas is re-mounted
     for a fresh flow load — the only outside-the-editor draft replacement in
     this architecture, since the canvas otherwise owns the live graph).

     D2 widened a snapshot to a *map* of open documents, so one stack spans the
     parent and every child whose frame is open. Phase 4 puts only the parent in
     it — nothing inside a frame is editable yet — but the shape is the final
     one, so phase 5 adds documents to the map rather than changing the stack.
     `historySnapshot` below is the single place that map is built. */
  const [history, dispatchHistory] = useReducer(
    historyReducer,
    docSnapshot(flowId, definition),
    initHistory,
  );
  /* H7 (draft history): an edit that removes something — a step, or fields
     from one — says so, with Undo. Read off the stack rather than hooked into
     each of the places that commit: a new present that is not an undo/redo
     replay (`replaying`) is a commit. The toast's Undo only acts while that
     commit is still the newest entry — undoing whatever came after it instead
     would be worse than nothing. Server-side draft history covers everything
     after these few seconds. */
  const historyRef = useRef(history);
  historyRef.current = history;
  const replaying = useRef(false);
  const undoRef = useRef<() => void>(() => {});
  /* What the next commit's toast should say instead of the generic removal
     notice. A replace removes a step by design, and "Deleted step b" beside
     "Replaced b with …" reads as two things having happened. Set by
     `replaceStep`, read once by the effect below. */
  const commitNotice = useRef<string | null>(null);
  const previousPresent = useRef(history.present);
  useEffect(() => {
    const before = previousPresent.current;
    previousPresent.current = history.present;
    if (replaying.current) {
      replaying.current = false;
      return;
    }
    if (before === history.present) return;
    const notice = commitNotice.current ?? removalNotice(before[flowId], history.present[flowId]);
    commitNotice.current = null;
    if (!notice) return;
    const committed = history.present;
    toast(notice, 'info', {
      action: {
        label: 'Undo',
        onClick: () => {
          if (historyRef.current.present === committed) undoRef.current();
        },
      },
    });
  }, [history.present, flowId, toast]);
  /* Every document the undo stack should hold right now: the parent's live
     draft plus each open child's. One helper, because a commit dispatched from
     six places must not be able to disagree with the others about which
     documents exist — and because a snapshot missing a child would make ⌘Z
     restore a canvas the child is not part of. */
  const historySnapshot = useCallback(
    (draft: FlowDefinition) => ({ ...docsSnapshot(docRegistryRef.current), [flowId]: draft }),
    [flowId],
  );
  /* The most recently emitted draft (final drag position included) — drag-end
     commits this directly rather than waiting on a further render. */
  const latestDraft = useRef<FlowDefinition>(definition);
  /* Set by a discrete structural edit (add/connect/param/delete) so the next
     emitted draft is pushed as one history entry; never set during a drag or
     on selection/viewport changes. */
  const pendingCommit = useRef(false);
  /* While a step is being dragged React Flow updates `nodes` on every pointer
     move. Serializing the whole flow and reporting it upward each frame (where
     the page stringifies it to compare with the saved copy) made dragging on a
     large flow stutter, and nothing needs the in-between positions: the drag
     is reported once, when it ends (`onNodeDragStop`). */
  const dragging = useRef(false);
  const [dragEnded, setDragEnded] = useState(0);

  /* Report the serializable draft upward after every graph edit. Mid-edit
     graphs can be cyclic through main ports — skip those reports (the last
     acyclic draft stands until the cycle is broken). A discrete edit flagged
     `pendingCommit` is coalesced into exactly one undo entry here, after the
     new graph state has rendered. */
  useEffect(() => {
    if (!onDefinitionChange || dragging.current) return;
    let draft: FlowDefinition;
    try {
      /* Provenance travels in the definition's settings, so the emitted draft
         carries the canvas's copy rather than the one the flow was loaded
         with — otherwise a source recorded here would be dropped by the next
         node drag. */
      const previous: FlowDefinition = {
        ...definition,
        settings: { ...definition.settings, test_data_sources: testDataSources },
      };
      draft = graphToFlow(nodes, edges, previous, pinnedData, (dropped) => {
        // Belt-and-braces (R3-F-001): a connection referencing a node that
        // isn't on the canvas would otherwise fail Save server-side with no
        // way to recover short of reloading. Drop it here and say so, rather
        // than losing it silently.
        const count = dropped.length;
        toast(
          `Removed ${count} broken connection${count === 1 ? '' : 's'} that pointed at a step no longer on the canvas.`,
          'error',
        );
      });
    } catch {
      /* Cycle in progress: this transient graph is never emitted. Abandon any
         pending commit rather than carrying the stale flag forward — the edit
         that breaks the cycle will flag its own. Leaving it set would fire a
         spurious commit (wiping redo) on the next unrelated successful pass. */
      pendingCommit.current = false;
      return;
    }
    onDefinitionChange(draft);
    latestDraft.current = draft;
    if (pendingCommit.current) {
      pendingCommit.current = false;
      dispatchHistory({ type: 'commit', snapshot: historySnapshot(draft) });
    }
    // `dragEnded` re-runs this once a drag ends, with the final positions.
  }, [nodes, edges, definition, pinnedData, testDataSources, onDefinitionChange, toast, dragEnded]);

  /* Restore a snapshot onto the canvas. Runs through the same state as a live
     edit (which re-emits it via onDefinitionChange → the normal save path), and
     never sets `pendingCommit`, so applying an undo never pushes a new entry. */
  const applyDraft = useCallback(
    (snapshot: FlowDefinition) => {
      const graph = flowToGraph(snapshot, manifests);
      /* Carry the selection across. `flowToGraph` builds nodes with no
         `selected` flag, and React Flow reports that as an empty selection on
         the next tick — which cleared `selectedId` and closed the step panel
         on every ⌘Z (and on the removal toast's Undo), even when the step was
         still there. A step that survives the restore stays selected. */
      setNodes((current) => {
        const selected = new Set(current.filter((node) => node.selected).map((node) => node.id));
        return selected.size
          ? graph.nodes.map((node) => (selected.has(node.id) ? { ...node, selected: true } : node))
          : graph.nodes;
      });
      setEdges(graph.edges);
      setPinnedData(snapshot.pinned_data ?? {});
      setTestDataSources(snapshot.settings?.test_data_sources ?? {});
      /* Reconcile the inspector: if the restored graph no longer contains the
         selected node (undo of an add, redo of a delete), drop the selection so
         the panel never points at a node that isn't on the canvas. Synthetic
         member ids count too — a member survives undo of its own rename. */
      const memberIds = crewMemberGraph(snapshot.flow_type, graph.nodes).nodes;
      const validIds = new Set([...graph.nodes, ...memberIds].map((node) => node.id));
      setSelectedId((current) => (current && validIds.has(current) ? current : null));
      /* Same reconciliation for T3.1's multi-selection: drop the ids the
         restored graph no longer has (the survivors keep their flag above). */
      setSelectedIds((current) => current.filter((id) => validIds.has(id)));
    },
    [manifests, setNodes, setEdges, setPinnedData],
  );

  /* §20.3: the whole product of a composer turn lands here, in one shot. The
     explicit commit is the point — it makes the turn exactly one history entry,
     so ⌘Z restores the pre-turn canvas rather than unwinding the agent's edits
     one at a time. `applyDraft` re-emits through `onDefinitionChange`, so the
     ordinary autosave path carries it to the server. Node positions come from
     the worker's auto-layout and are applied as-is. */
  const onComposerApply = useCallback(
    (definition: FlowDefinition) => {
      applyDraft(definition);
      latestDraft.current = definition;
      dispatchHistory({ type: 'commit', snapshot: historySnapshot(definition) });
    },
    [applyDraft],
  );

  /* Soft freeze (§20.3) covers undo/redo too, and for a sharper reason than the
     other edits: the agent is composing against the snapshot it was sent, so an
     undo landed mid-turn is overwritten seconds later by `onComposerApply` —
     the user would watch their own ⌘Z evaporate. Guarded in the callback rather
     than at the key handler so the toolbar buttons are covered by the same
     line. */
  /* Restoring a snapshot means restoring *every* document in it, not just the
     parent — that is the whole point of one stack spanning the canvas (D2). The
     parent goes back through `applyDraft` (which re-emits it and carries it to
     the server the ordinary way); each child goes back into the registry, which
     the projection reads, so the frame repaints with it.

     A restored child stays **dirty**: undo moves the draft, it does not un-make
     the fact that this canvas has changes the server has not got. */
  const applySnapshot = useCallback(
    (snapshot: Readonly<Record<string, FlowDefinition>>) => {
      const parentDraft = snapshot[flowId];
      if (parentDraft) applyDraft(parentDraft);
      setDocRegistry((registry) => {
        let next = registry;
        for (const [docId, docDraft] of Object.entries(snapshot)) {
          if (docId === flowId) continue;
          if (next.get(docId)?.definition === docDraft) continue;
          next = withDocEdit(next, docId, docDraft);
        }
        return next;
      });
    },
    [flowId, applyDraft],
  );

  const undo = useCallback(() => {
    if (frozen || !canUndo(history)) return;
    applySnapshot(history.past[history.past.length - 1]!);
    replaying.current = true;
    dispatchHistory({ type: 'undo' });
  }, [history, applySnapshot, frozen]);
  undoRef.current = undo;

  /* Draft history: a restore the page wrote lands as one undo entry, exactly
     like a composer turn. */
  const lastRestored = useRef(restoredDraft?.nonce ?? 0);
  useEffect(() => {
    if (!restoredDraft || restoredDraft.nonce === lastRestored.current) return;
    lastRestored.current = restoredDraft.nonce;
    onComposerApply(restoredDraft.definition);
  }, [restoredDraft, onComposerApply]);
  const [settingsHistoryFor, setSettingsHistoryFor] = useState<string | null>(null);

  const redo = useCallback(() => {
    if (frozen || !canRedo(history)) return;
    applySnapshot(history.future[0]!);
    replaying.current = true;
    dispatchHistory({ type: 'redo' });
  }, [history, applySnapshot, frozen]);
  /* The same stack, offered again in the step panel header: the panel can
     cover the toolbar's ↶ ↷, and ⌘Z in a text field is the field's own. */
  const stepHistory = useMemo<StepHistoryControls>(
    () => ({
      canUndo: !frozen && canUndo(history),
      canRedo: !frozen && canRedo(history),
      onUndo: undo,
      onRedo: redo,
    }),
    [frozen, history, undo, redo],
  );

  /* §20.3 §4: an open item names a step; clicking it lands the user on that
     step's params, which is where the credential or the missing value actually
     gets filled in. React Flow owns `selected` for real nodes, so the flag and
     `selectedId` are set together — `onSelectionChange` reconciles them as
     usual. One membership test decides both, so a node that is no longer on
     the canvas (the user deleted it after the turn) selects nothing rather
     than half-selecting. */
  const selectNodeById = useCallback(
    (nodeId: string) => {
      if (!nodes.some((node) => node.id === nodeId)) return;
      setNodes((current) => current.map((node) => ({ ...node, selected: node.id === nodeId })));
      setSelectedId(nodeId);
      /* **And `selectedIds`, or a projected step stays lit.** This canvas keeps
         selection in two places, because two kinds of node need it kept
         differently: React Flow owns the flag on a real node, while a step
         inside a frame is re-made every render with `selected` stamped from
         `selectedIds`/`selectedId`. Setting only the flags left a child's step
         listed here, so it went on drawing itself selected next to the parent
         step that had just replaced it. */
      setSelectedIds([nodeId]);
    },
    [nodes, setNodes],
  );

  /**
   * The step the panel shows, and the step every panel action writes to: the
   * canvas selection.
   *
   * Named rather than spelled `selectedId` at each site because *which* step the
   * panel acts on is a decision, and it has been made three ways in one day —
   * follow the selection, hold the step it was opened for, follow the selection
   * again. It follows. Opening the panel with a step selected, then clicking a
   * neighbour, gives you the neighbour's panel.
   *
   * What does **not** follow is opening: a click on a step whose panel is shut
   * leaves it shut (`inspectorOpen`), which is the part that was actually wrong
   * and is unaffected by this. The two questions are separate — *which* step,
   * and *whether* the drawer is open — and conflating them is what made the
   * first version of this feel like the canvas had a mode.
   */
  const panelId = selectedId;

  /* Opening the panel is a *prop change the panel can notice*, and selecting a
     step is not one when that step is already selected. So the open is carried
     by a counter the panel watches, not by the selection. */
  const [inspectorReopen, setInspectorReopen] = useState(0);

  const [inspectorClose, setInspectorClose] = useState(0);
  /* Leave the panel: shut the drawer and let go of the step it was bound to.
     Both halves, always — a drawer that closes while still holding a step would
     reopen onto whatever the canvas had moved on from.

     There was briefly a *deferred* version of this, fired by a click on another
     step, with a grace period so the first click of a double-click did not
     blink the drawer shut before the second click reopened it. It is gone with
     the behaviour that needed it: clicking another step no longer closes the
     panel at all, because the panel belongs to the step it was opened for. */
  const closePanelNow = useCallback(() => {
    setInspectorClose((n) => n + 1);
  }, []);

  /* **The only way into a step's panel.** Select the step, then say so again in
     case it was already selected and the panel had been closed. Both halves
     matter, and having them in one place is what stops the canvas growing a
     second panel-open path that behaves subtly differently.

     Selecting a step no longer opens its panel by itself — a single click lights
     the tile and nothing more, so the canvas can be picked over, box-selected
     and rearranged without a drawer opening under every click. Everything that
     *means* "configure this step" comes through here: the double-click (D6), the
     tile's pencil, ⌘K's "go to step", and the failed run banner landing on the
     step that failed.

     It sits this high — above `jumpToNode` and the focus effect rather than down
     with the other tile callbacks — precisely because those two are callers. A
     `useCallback` deps array is read at render time, so a panel opener declared
     below them could not be one. */
  /* Selects any tile, a projected one (a child step, a crew member) as well as
     a real one, and opens nothing: `openNodePanel` below is this plus the
     panel, and F4's crew focus is this alone. */
  const selectAnyNode = useCallback(
    (nodeId: string) => {
      /* A projected child step selects differently, and used to be refused
         outright here — "its own panel arrives with the multi-document work".
         That work landed in phases 5 and 6: a child's steps are selected and
         configured in the parent's canvas, and the panel resolves a `sub:` id
         through `selectedChild`. The refusal outlived its reason, and what it
         left behind was a pencil and a double-click that did nothing at all on
         every step inside an open frame.

         It cannot go through `selectNodeById`, which tests membership of the
         parent's `nodes` and would find no such id. The flags are set directly,
         which is what `handleNodesChange` does for these nodes too — a
         projected node's `selected` is stamped from `selectedIds`/`selectedId`
         every render, so those two *are* its selection. */
      /* Projected ids (`sub:…` child steps, `member:…` crew members) are not
         in `nodes` state, so `selectNodeById` would return without selecting
         them — which is how a double-click on a crew member used to do
         nothing at all. Same branch as a child step: stamp the two selection
         flags the display graph reads, and drop any real tile that was lit. */
      if (parseSubflowNodeId(nodeId) || isCrewMemberNodeId(nodeId)) {
        /* The mirror of the note in `selectNodeById`: this branch owns the two
           ids a projected node reads, and the parent's own tiles carry a flag
           it cannot reach. Without clearing them the step you came *from* stays
           lit beside the child step you just opened.

           A plain click has never had this problem — React Flow emits the
           `select:false` for the old node in the same batch as the new one's
           `select:true`, and `handleNodesChange` routes each half where it
           belongs. It is only the openers that go around that batch: the
           pencil, and the double-click. */
        setNodes((current) =>
          current.some((node) => node.selected)
            ? current.map((node) => (node.selected ? { ...node, selected: false } : node))
            : current,
        );
        setSelectedId(nodeId);
        setSelectedIds([nodeId]);
      } else {
        selectNodeById(nodeId);
      }
    },
    [selectNodeById, setNodes],
  );
  const openNodePanel = useCallback(
    (nodeId: string) => {
      selectAnyNode(nodeId);
      setInspectorReopen((n) => n + 1);
    },
    [selectAnyNode],
  );

  /* The panel's "go to this step". A crew member lives only in the display
     graph (IC1), and selecting it is not enough: its panel opens on the
     reopen signal, the way the tile's pencil and double-click open it. */
  const selectFromPanel = useCallback(
    (nodeId: string) => {
      if (isSyntheticMemberId(nodeId)) openNodePanel(nodeId);
      else selectNodeById(nodeId);
    },
    [openNodePanel, selectNodeById],
  );

  /* E6's `selection` escape layer: deselect, which closes the inspector with
     it. Both halves are cleared here rather than left to `onSelectionChange`,
     because a member node's selection never reaches React Flow at all
     (`handleNodesChange` owns it) — clearing only the flags would leave the
     inspector open on a member nothing on the canvas still calls selected.

     Returns whether there was a selection to clear, so a press with nothing
     selected falls through to the next layer rather than being swallowed. */
  /* ---- B1/B2: a turn proposes, the canvas draws it, the user decides ----- */

  /* The turn's product, held instead of applied. Only ever one: a second turn
     supersedes the first (the panel marks the old card discarded), because two
     proposals drawn over one graph is two futures on one canvas. */
  const [proposal, setProposal] = useState<FlowDefinition | null>(null);
  /* The steps the proposal the user *just approved* added — carried for the
     rest of the turn as a `✦ Added` tag and a green ring, so the thing you
     approved and the thing that landed can be seen to be the same thing. */
  const [appliedNodes, setAppliedNodes] = useState<ReadonlySet<string>>(EMPTY_IDS);
  /* B2: the steps a hovered change row names. Declared up here rather than
     beside the run-scope dim it shares an effect with, because `displayNodes`
     reads it and hook order is call order. */
  const [changeScope, setChangeScope] = useState<ReadonlySet<string> | null>(null);

  const onComposerPropose = useCallback((definition: FlowDefinition) => {
    // The previous turn's applause stops when the next turn speaks.
    setAppliedNodes(EMPTY_IDS);
    setProposal(definition);
  }, []);

  const onComposerDiscardProposal = useCallback(() => {
    setProposal(null);
    setChangeScope(null);
  }, []);

  /* Apply is the *first* moment the document changes. It goes through the same
     `onComposerApply` a turn used to reach directly, so the whole proposal is
     still exactly one history entry and ⌘Z is still the way back. */
  const onComposerApplyProposal = useCallback(
    (definition: FlowDefinition) => {
      const existing = new Set(nodes.map((node) => node.id));
      setAppliedNodes(
        new Set(definition.nodes.filter((node) => !existing.has(node.id)).map((node) => node.id)),
      );
      setProposal(null);
      setChangeScope(null);
      onComposerApply(definition);
    },
    [nodes, onComposerApply],
  );

  /* A change row says "HTTP Request", not `tamtree.http_request`. The manifests
     live here, so the name does too — `proposal.ts` stays free of them and
     falls back to a de-slugged type when one has not loaded. */
  const typeName = useCallback(
    (type: string) => manifests.get(type)?.display_name,
    [manifests],
  );

  /* The same map, as the lookup the run surfaces take (`RunNodeTile`'s
     `ManifestLookup`). Memoised on `manifests` and not written inline at the
     call site: the drawer's tree memoises on the props it is given, and a fresh
     lambda every render would rebuild the tree every render and take the
     reader's expand state with it. */
  const manifestOf = useCallback((type: string) => manifests.get(type), [manifests]);

  const onComposerHighlight = useCallback((nodeIds: readonly string[] | null) => {
    setChangeScope(nodeIds && nodeIds.length > 0 ? new Set(nodeIds) : null);
  }, []);

  /* A change row was clicked. A row about a step that exists selects it — the
     inspector is where the user finishes the job, and B2's before/after card is
     waiting there. A row about a ghost has no inspector to open (the document
     has never heard of that step), so it frames it instead: seeing where the
     new step would sit is the whole of what can be said about it yet. */
  const onComposerGoToChange = useCallback(
    (nodeIds: readonly string[], ghost: boolean) => {
      const frame = () => {
        if (nodeIds.length === 0) return;
        void fitView({ nodes: nodeIds.map((id) => ({ id })), ...FOCUS_VIEW_OPTIONS });
      };
      if (ghost) {
        frame();
        return;
      }
      const target = nodeIds.find((id) => nodes.some((node) => node.id === id));
      if (!target) {
        frame();
        return;
      }
      selectNodeById(target);
      void fitView({ nodes: [{ id: target }], ...FOCUS_VIEW_OPTIONS });
    },
    [nodes, selectNodeById, fitView],
  );

  /* What the proposal does to the graph *as it stands now* — recomputed on
     every edit under it, so a ghost never outlives the step it was about. */
  const proposalView = useMemo(
    () =>
      proposal
        ? proposalOverlay(
            nodes.map((node) => node.data.instance),
            graphToConnections(edges),
            proposal,
            /* Flow settings and variables are not on the canvas, so they come
               from the definition rather than from the graph — but they still
               count, or the bar and the card disagree. */
            { settings: definition.settings, variables: definition.variables },
          )
        : null,
    [proposal, nodes, edges, definition.settings, definition.variables],
  );

  /* The number in the bar, and the number in the card, from one overlay — a
     canvas claiming "2 changes" beside a list of three is the exact failure
     `compareGraphs` exists to prevent. */
  const proposalChangeCount = proposalView ? overlayChangeCount(proposalView) : 0;

  /* The ghosts as React Flow sees them. Built by the same `flowToGraph` the
     real canvas is built by — a second converter is how the ghost and the tile
     it becomes on Apply would drift — then locked down: out of `nodes` state
     entirely, so `graphToFlow` never sees one and a proposal can never be
     saved by accident, and undraggable/unselectable/undeletable, so none of
     the canvas's verbs can reach a step that is not there. */
  const ghostGraph = useMemo(() => {
    if (!proposalView || proposalView.ghostNodes.length === 0) {
      return { nodes: [] as CanvasNode[], edges: [] as Edge[] };
    }
    const graph = flowToGraph(
      {
        ...(proposal as FlowDefinition),
        nodes: proposalView.ghostNodes,
        connections: proposalView.ghostEdges,
      },
      manifests,
    );
    return {
      nodes: graph.nodes.map((node) => ({
        ...node,
        draggable: false,
        selectable: false,
        deletable: false,
        focusable: false,
        /* React Flow keeps no measurement for a node that is not in its own
           state — the crew-member projection feeds one back from a
           ResizeObserver for exactly this reason, and a node with no size
           renders `visibility: hidden` forever. A tile does not need
           observing: `TILE_SIZE` is its geometry in every state, by
           construction (`tiles.ts`). */
        measured: { width: TILE_SIZE, height: TILE_SIZE },
        data: { ...node.data, proposed: 'added' as const },
      })),
      edges: graph.edges.map((edge) => ({
        ...edge,
        selectable: false,
        deletable: false,
        // A ghost is a proposal, not a connection. It becomes editable by being
        // applied.
        reconnectable: false,
        data: { ...edge.data, proposed: 'added' as const },
      })),
    };
  }, [proposalView, proposal, manifests]);

  const clearSelection = useCallback(() => {
    if (!selectedId && selectedIds.length === 0) return false;
    setNodes((current) =>
      current.map((node) => (node.selected ? { ...node, selected: false } : node)),
    );
    setSelectedId(null);
    setSelectedIds([]);
    return true;
  }, [selectedId, selectedIds.length, setNodes]);

  /* ---- the canvas moves with the drawer -------------------------------- */

  /* The panel is a column, so opening it takes ~40% of the canvas's width away
     from its right edge. Left alone, React Flow keeps its transform and the
     workflow simply loses whatever was under the panel: the graph does not
     move, it gets cropped — and the step you clicked in order to configure is
     as likely as any other to be the part that went under it.

     So the panel opening *focuses* the step: it lands in the middle of the
     column that remains, at the Focus control's own capped zoom and padding,
     with its neighbours still visible. "Put this step in the middle" already
     exists on this canvas as a button and as a ⌘K command, and a third framing
     that was nearly but not quite those would make the canvas feel like it had
     moods.

     The framing is `getViewportForBounds` — React Flow's own fit arithmetic —
     rather than `fitView`, because `fitView` insists on measuring the canvas
     itself, and the number it would read is wrong for the whole length of the
     drawer: its ResizeObserver walks the width down as the panel slides, so a
     call on the first frame centres the step against the width the canvas is
     *leaving*. Waiting the drawer out and then calling `fitView` was correct
     and slow — a drawer, then a pan, with the canvas sitting still in between.
     Handing the fit the width the column is *about* to have (`inspectorWidthPx`
     — a pure function of the viewport, so it is true before the motion starts)
     removes the wait: the panel slides in while the canvas pans, over the same
     duration and, via `EASE_STANDARD`, the same curve.

     Closing puts the canvas back exactly where it was. Configuring a step is a
     detour, not a navigation: you were looking at some part of the workflow
     when you clicked, and that is what should be there when you are done. The
     viewport is captured once per visit — the *first* focus after the panel
     opens — so stepping from one step to the next reframes each of them but
     still returns you to where you started, not to the step before. */
  const [panelOpen, setPanelOpen] = useState(false);
  /** C7: the width the panel has been dragged to, or `null` for "never
   *  dragged" — the viewport clamp in `tokens.css`, which is the default and
   *  is deliberately not copied here. Reported up by the panel because the
   *  grid is what publishes it (see `--inspector-w` below) and what frames the
   *  step against it. A ref alongside the state so the framing effect can read
   *  the current width without re-running every time the grip moves a pixel:
   *  a drag is not a reason to re-frame the canvas, and the fit only ever asks
   *  on a selection change. */
  const [inspectorWidth, setInspectorWidth] = useState<number | null>(null);
  const lastMove = useRef<{ id: string | null; open: boolean }>({ id: null, open: false });
  /** Where the canvas was before the panel took it over, or null while no panel
   *  visit is in progress. */
  const beforePanel = useRef<{ x: number; y: number; zoom: number } | null>(null);
  useEffect(() => {
    const previous = lastMove.current;
    if (previous.id === selectedId && previous.open === panelOpen) return;
    if (!wrapper.current) return; // the canvas is not on screen yet
    /* From React Flow's **store**, not from `nodes`. Three things follow, and
       all three were bugs:

       - `nodes` holds the *saved* layout. With a sub-workflow frame open those
         differ — the reflow shifts everything after the frame — so this framed
         a point a few hundred pixels from the step the panel had just opened on.
       - A projected child step is not in `nodes` at all, so opening a panel on
         one framed nothing.
       - The store carries *measured* dimensions, which is what the zero-size
         guard below is waiting for.

       It is also the same place the Focus control reads, which is the point:
       "open this step" and "centre this step" should land the viewport in the
       same spot, and they could not while they were reading two sources. */
    const node = selectedId ? getNode(selectedId) : null;
    /* A selection whose node is not on the canvas yet is a graph still loading,
       not a decision — leave the marker alone so the next render retries. */
    if (selectedId && !node) return;
    lastMove.current = { id: selectedId, open: panelOpen };

    if (node && panelOpen) {
      const bounds = getNodesBounds([node]);
      if (bounds.width === 0 || bounds.height === 0) return; // not measured yet
      /* Captured before the first framing of this visit, and only then: a
         second capture would make "back" mean the last step you looked at
         rather than the workflow you left. */
      beforePanel.current ??= getViewport();
      /* **The Focus control's own call, not an imitation of it.**

         This used to frame the step into the canvas *column* that is left once
         the drawer has taken its width — `canvasFitWidthPx` and
         `getViewportForBounds` — while Focus framed it into the whole canvas
         with `fitView`. Both are defensible and they are not the same place, so
         opening a step's panel and pressing Focus on that same step put the
         viewport in two different spots. Asked for directly: the two should
         match, and matching them means one of the two calls has to go.

         Focus is the one that stays, because it is the one a reader can invoke
         deliberately and compare against. The panel floats over the canvas
         rather than pushing it, so a step centred in the full canvas is still
         visible beside it. */
      if (wrapper.current) {
        /* Step Workbench 3.3 (D10): the drawer covers 88 % of the editor, so
           the tile is framed into the strip it leaves, at the current zoom,
           on the drawer's own curve. */
        const box = wrapper.current.getBoundingClientRect();
        void setViewport(
          stripViewport(
            bounds,
            { width: box.width, height: box.height },
            getViewport().zoom,
          ),
          DRAWER_PAN,
        );
        return;
      }
      void fitView({ nodes: [{ id: node.id }], ...FOCUS_VIEW_OPTIONS });
      return;
    }

    /* The panel is gone — closed, or the step deselected. Give the canvas back,
       on the drawer's own duration and curve so the width returning and the
       workflow returning are one movement. */
    const restore = beforePanel.current;
    beforePanel.current = null;
    if (restore) void setViewport(restore, DRAWER_PAN);
  }, [selectedId, panelOpen, nodes, fitView, getNode, getViewport, setViewport]);

  /* T3.2: arriving from a failed run's banner, land on the step that failed.
     The ref makes it a once-per-id move rather than a standing instruction —
     the graph re-renders constantly, and re-asserting the selection on every
     one of those would fight whatever the user clicked next. */
  const focused = useRef<string | null>(null);
  useEffect(() => {
    if (!focusNodeId || focused.current === focusNodeId) return;
    if (!nodes.some((node) => node.id === focusNodeId)) return; // graph still loading
    focused.current = focusNodeId;
    /* Opened, not merely selected: the banner sends you here to see why the step
       failed, and its params are the answer. Explicit now that a selection on
       its own leaves the panel as it found it. */
    openNodePanel(focusNodeId);
  }, [focusNodeId, nodes, openNodePanel]);

  /* T4.4: the composer/inspector dock, remembered per user. Open on a first
     visit so the composer is discoverable, then it obeys you. Declared here
     rather than beside the other canvas-furniture toggles below because the
     keyboard effect that follows binds ⌘\ to it. */
  const [dockOpen, setDockOpen] = useDockOpen();
  const toggleDock = useCallback(() => setDockOpen(!dockOpen), [dockOpen, setDockOpen]);
  /* T2.6: a breadcrumb going back hands us the viewport the parent's canvas was
     sitting at. `<ReactFlow fitView>` runs unconditionally on mount, so this
     has to land *after* it — once the graph has nodes, which is also the first
     moment the coordinates mean anything. Keyed on the value so returning to
     the same parent twice restores twice, and skipped entirely on a normal
     open, where fitting the whole flow is still the right welcome. */
  const restored = useRef<string | null>(null);
  useEffect(() => {
    if (!restoreViewport) {
      restored.current = null;
      return;
    }
    const key = `${restoreViewport.x},${restoreViewport.y},${restoreViewport.zoom}`;
    if (restored.current === key) return;
    if (nodes.length === 0) return; // graph still loading
    restored.current = key;
    void setViewport(restoreViewport);
  }, [restoreViewport, nodes.length, setViewport]);

  /* A1/A3: the run this editor is showing — `?run=`, and nothing else.
     `drawerRunId = run?.runId ?? latestRunId` used to decide this further down,
     and that one line is what let a schedule firing (or a teammate pressing
     Run) repaint the whole canvas from a different execution between two
     refetches. There is no fallback now: no `?run=` is *build mode*, which
     paints nothing (D4).

     `live` is this session's stream only while it *is* the pinned run — pin an
     older run mid-flight and the stream stops describing what is on screen, so
     it is withheld rather than blended in.

     Declared ahead of `useRunDrawer` (moved up from its A3 neighbours below)
     because the drawer's opening mode needs the answer at mount. */
  const editorRun = useEditorRun(run);
  const pinnedRunId = editorRun.runId;
  /* Step Workbench 6.1 (G10): which steps were edited since the run on screen.
     From the run's own definition snapshot, so a draft that has moved on is
     compared with what actually ran. Set as a tile flag only when it changes,
     the same guard the run-scope effect uses. */
  const ranDefinition = useQuery({
    queryKey: ['run-definition', pinnedRunId],
    queryFn: () => getRunDefinition(pinnedRunId!),
    enabled: Boolean(pinnedRunId),
    staleTime: Infinity,
  });
  const changedSinceRun = useMemo(() => {
    const ran = ranDefinition.data?.definition;
    if (!pinnedRunId || !ran) return NO_CHANGES;
    return changedSince(ran, {
      ...ran,
      nodes: nodes.map((node) => node.data.instance).filter(Boolean),
    } as FlowDefinition);
  }, [ranDefinition.data, pinnedRunId, nodes]);
  const staleInputs = useMemo(
    () =>
      staleDownstream(
        changedSinceRun,
        edges.map((edge) => ({ from_node: edge.source, to_node: edge.target })),
      ),
    [changedSinceRun, edges],
  );
  /* resume-plan R8: the step whose panel row is under the pointer, ringed on
     the canvas. Cleared when the panel closes, so no ring outlives it. */
  const [planHoverId, setPlanHoverId] = useState<string | null>(null);
  const planHoverShown = runPlan ? planHoverId : null;
  /* D15: the panel is open on a plan that hasn't run. */
  const planning = Boolean(runPlan) && (runPlan?.phase ?? 'plan') === 'plan';
  useEffect(() => {
    setNodes((current) =>
      current.map((node) => {
        const planHover = node.id === planHoverShown ? true : undefined;
        return node.data.planHover === planHover ? node : { ...node, data: { ...node.data, planHover } };
      }),
    );
  }, [planHoverShown, setNodes]);
  /* resume-plan R7c (D10): a row selects and frames its step; clicking a step
     selects its row (the panel follows `selectedId`). Back closes the panel
     onto the step's own drawer. */
  const runPlanPanel = runPlan ? (
    <RunPlanPanel
      {...runPlan}
      manifests={manifests}
      onHoverRow={(nodeId) => {
        setPlanHoverId(nodeId);
        runPlan.onHoverRow?.(nodeId);
      }}
      selectedNodeId={selectedId}
      onSelectRow={(nodeId) => {
        selectNodeById(nodeId);
        void fitView({ nodes: [{ id: nodeId }], ...FOCUS_VIEW_OPTIONS });
      }}
      backLabel={runPlan.backTo ? `${runPlan.backTo}’s settings` : undefined}
      onBack={
        runPlan.backTo
          ? () => {
              const backTo = runPlan.backTo!;
              runPlan.onClose();
              selectNodeById(backTo);
              setInspectorReopen((signal) => signal + 1);
            }
          : undefined
      }
    />
  ) : null;
  /* resume-plan R3: the selected step's changed fields, and the changed steps
     feeding it, so the Output pane says exactly what is out of date. */
  const selectedRunChange = useMemo(() => {
    const ran = ranDefinition.data?.definition;
    if (!pinnedRunId || !ran || !selectedId) return null;
    if (!changedSinceRun.has(selectedId) && !staleInputs.has(selectedId)) return null;
    return runChangeFor(
      selectedId,
      pinnedRunId,
      ran,
      nodes.map((node) => node.data.instance).filter(Boolean),
      changedSinceRun,
      edges.map((edge) => ({ from_node: edge.source, to_node: edge.target })),
    );
  }, [ranDefinition.data, pinnedRunId, selectedId, changedSinceRun, staleInputs, nodes, edges]);
  useEffect(() => {
    setNodes((current) => {
      // The same array when no flag moves: a new one would re-run the memo
      // above, which reads `nodes`, and loop.
      if (current.every((node) => node.data.changedSinceRun === (changedSinceRun.has(node.id) || undefined))) {
        return current;
      }
      return current.map((node) => {
        const flag = changedSinceRun.has(node.id) || undefined;
        if (node.data.changedSinceRun === flag) return node;
        return { ...node, data: { ...node.data, changedSinceRun: flag } };
      });
    });
  }, [changedSinceRun, setNodes]);
  const live = editorRun.live;

  /* A1: the run drawer's mode and height. Owned here, not by the drawer, because
     the drawer has two mount points — a row of the canvas column when docked,
     an overlay of the whole editor grid when expanded — and a component that
     moves between them unmounts on the way. See `useRunDrawer`. Declared above
     the key handlers because the escape chain below reads it. Opens docked when
     the URL already pins a run — a deep link or "reveal the failed step" landed
     here to show that run, not to hide it — and collapsed otherwise, for both
     flow types, so a plain visit to the editor starts on the canvas rather than
     the run history. */
  const runDrawer = useRunDrawer(initialDrawerMode ?? (pinnedRunId ? 'docked' : 'collapsed'), {
    // F1: a crew's runs are conversations, read whole beside an inspector.
    conversation: definition.flow_type === 'crew',
  });
  useEffect(() => {
    onDrawerModeChange?.(runDrawer.mode);
  }, [runDrawer.mode, onDrawerModeChange]);

  /* Pinning a run after mount — pressing Run, stepping Newer/Older, picking a
     row once the list is open — opens a folded drawer the same way
     `jumpToFailure`/`showApproval` already do for a failure or a parked gate:
     a fresh `?run=` is the reader asking to see that run, and a drawer that
     stayed collapsed under it would answer with silence. Only the empty→set
     edge fires, so stepping between two already-pinned runs (Newer/Older)
     leaves a manually-collapsed drawer alone. */
  const wasPinned = useRef(Boolean(pinnedRunId));
  useEffect(() => {
    if (pinnedRunId && !wasPinned.current && runDrawer.mode === 'collapsed') {
      runDrawer.setMode('docked');
    }
    wasPinned.current = Boolean(pinnedRunId);
  }, [pinnedRunId, runDrawer]);

  /* C3: the mount point full-editor overlays portal into — see
     `EditorSidePanelProps.overlayHost`. State rather than a ref, because the
     host has to be a *rendered* value and a ref's `.current` is still null on
     the render that would pass it down. */
  const [overlayHost, setOverlayHost] = useState<HTMLElement | null>(null);
  /* Decision 7: the canvas pane, the box above the run drawer, as a rendered
     value for the same reason — the Configure pills portal into it. */
  const [canvasPane, setCanvasPane] = useState<HTMLDivElement | null>(null);
  const wrapperRef = useCallback((element: HTMLDivElement | null) => {
    wrapper.current = element;
    setCanvasPane(element);
  }, []);

  /* Undo/redo keys are bound at the document while the canvas is mounted, not on
     the wrapper div: a wrapper listener only fires once focus already sits on a
     focusable descendant, so a palette-click-only session (focus stays on the
     palette button, a sibling subtree) never reached it. `isEditableTarget`
     still excludes text-input contexts (PillInput / CodeMirror own their undo). */
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (!(event.metaKey || event.ctrlKey)) return;
      if (isEditableTarget(event.target)) return;
      const key = event.key.toLowerCase();
      if (key === 'z' && !event.shiftKey) {
        event.preventDefault();
        undo();
      } else if ((key === 'z' && event.shiftKey) || key === 'y') {
        event.preventDefault();
        redo();
      } else if (key === '\\') {
        /* T4.4 — the dock, the editor's other "give me the canvas back" key.
           Deliberately the same chord VS Code and Slack use for their side
           panels, so it is a keystroke people already have. */
        event.preventDefault();
        toggleDock();
      } else if (key === '.') {
        /* T4.7 — focus mode. `.` rather than a letter because every letter with
           a claim on "focus" is already taken by the browser. */
        event.preventDefault();
        onToggleFocusMode?.();
      }
    };
    document.addEventListener('keydown', onKeyDown);
    return () => document.removeEventListener('keydown', onKeyDown);
  }, [undo, redo, toggleDock, onToggleFocusMode]);

  /* E6: the one Esc rule, and the canvas's three layers of it. The order itself
     lives in `keyboard.ts` — this is only the list of what the canvas can
     dismiss, which is the half a component is entitled to know.

     Each handler is its own liveness test, so a press falls through a layer
     that has nothing to show. That fall-through is the fix: `collapseOverlay`
     has always reported whether it did anything, and the handler this replaces
     threw the answer away and returned regardless — so `Esc` on a docked drawer
     dismissed nothing at all, and the selection had no keyboard route out. */
  useEscapeChain({
    menu: () => {
      if (!menuAt) return false;
      setMenuAt(null);
      return true;
    },
    'expanded-drawer': runDrawer.collapseOverlay,
    /* B1: with a run open, Escape goes back to the list — the same thing
       `← Runs` does, and for the same reason it clears `?run=` rather than
       navigating. Its own liveness test, like every layer here: a collapsed
       drawer is showing no run detail, so the press falls through to the
       selection instead of silently unpinning a run nobody can see. */
    'run-detail': () => {
      if (!RUN_HISTORY_ENABLED || !pinnedRunId || runDrawer.mode === 'collapsed') return false;
      editorRun.clear();
      return true;
    },
    selection: clearSelection,
  });

  /* Space arms panning — mirrored onto the wrapper as `data-pan-armed` purely
     so CSS can show the `grab` cursor (index.css). React Flow does the panning
     itself off `panActivationKeyCode`, but it exposes no "the key is down" state
     to style from, and a pointer that never changes shape gives no hint the
     mode exists. Cursor sequence: default → grab (space held) → grabbing
     (dragging). `isEditableTarget` keeps a space typed into the inspector from
     arming the canvas; the blur/visibility reset stops the class sticking when
     the tab is switched away mid-hold. */
  const [pickerOpen, setPickerOpen] = useState(false);
  /* CF1.2: the crew's own catalogue. A separate flag rather than a mode on
     `pickerOpen`, because the two dialogs answer different questions and only
     one of them is ever reachable on a given canvas — `addPickerOpen` below is
     the single "some catalogue is open" predicate every guard reads, so no
     shortcut has to know which flow type it is on. */
  const [memberPickerOpen, setMemberPickerOpen] = useState(false);
  // LA4: the Add member dialog's New agent card asks for the agent's name and
  // job in a dialog of its own, then adds the member based on it.
  const [newMemberAgentOpen, setNewMemberAgentOpen] = useState(false);
  /* What `flow_type` is allowed to decide (DoD 1): the *vocabulary* — which
     catalogue the one add gesture opens. Never where a control sits. */
  const isCrew = definition.flow_type === 'crew';
  /* The step a `+` on a tile was pressed on, so the dialog appends after *that*
     step rather than after whatever happened to be selected. Null for every
     other route into the dialog, which keeps their behaviour unchanged. */
  const [addAfterId, setAddAfterId] = useState<string | null>(null);
  /* "Replace step…": the step the picker is choosing a stand-in for. Same
     dialog as every other add (T4.3), titled for the question it is asking. */
  const [replaceId, setReplaceId] = useState<string | null>(null);
  /* An output port's drag let go over empty canvas: the picker opens to
     choose what it connects to (`drop-connect.ts`). */
  const [portDropTarget, setPortDropTarget] = useState<PortDrop | null>(null);
  /* Search text the picker opens with — ⌘K hands over a query that matched no
     command rather than dead-ending on it. Cleared with the picker. */
  const [pickerQuery, setPickerQuery] = useState<string | undefined>(undefined);
  const [paletteOpen, setPaletteOpen] = useState(false);
  /* Two pieces of canvas furniture ⌘K can toggle. Both live here rather than
     inside their components so a command and a click are the same edit. */
  const [showMiniMap, setShowMiniMap] = useState(true);
  /* The connection a "+" was clicked on. Non-null puts the one picker into
     insert mode rather than opening a second one — same surface, different
     question. */
  const [insertTarget, setInsertTarget] = useState<EdgeInsertTarget | null>(null);
  /* CF1.2: one gesture, two vocabularies. Every standing route into "add
     something" — the floating pill, `/`, ⌘K, the empty state — calls this and
     the flow type decides which catalogue opens. Before it, the crew had no
     standing route at all: `flow_type === 'pipeline'` gated the pill, commented
     "a crew builds from its palette column, not from the catalogue", which was
     the divergence written down. There is no palette column any more.
     `pickerQuery` is shared because it is the same handover from ⌘K either way:
     a word that matched no command. */
  const openAddCatalogue = useCallback(
    (query?: string) => {
      setPickerQuery(query);
      if (isCrew) setMemberPickerOpen(true);
      else setPickerOpen(true);
    },
    [isCrew],
  );
  /* "Some catalogue is open", for the shortcut guards. They stand aside for one
     rather than stacking a second search on top of the first, and none of them
     needs to know which flow type it is on. */
  const catalogueOpen =
    pickerOpen ||
    memberPickerOpen ||
    insertTarget !== null ||
    replaceId !== null ||
    portDropTarget !== null;
  /* "This step has more than one output — connect one to continue." Set by a
     splice that could only wire its upstream half; cleared as soon as the step
     has an outgoing connection, by any route. */
  const [insertHint, setInsertHint] = useState<{
    nodeId: string;
    targetId: string;
    name: string;
  } | null>(null);
  /* The pointer mode. D5: hand every visit, deliberately not persisted — see
     `canvas-tool.ts` for why this is a mode at all rather than the old fixed
     behaviour. */
  const [tool, setTool] = useState<CanvasTool>(DEFAULT_CANVAS_TOOL);
  /* Step Workbench 3.3 (D10): Enter on a selected tile, or ⌘E, opens it in
     the workbench drawer. A single click only selects, as before. */
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (!selectedId || panelOpen || event.repeat || event.altKey || event.shiftKey) return;
      const modified = event.metaKey || event.ctrlKey;
      const enter = event.key === 'Enter' && !modified;
      const cmdE = modified && event.key.toLowerCase() === 'e';
      if (!enter && !cmdE) return;
      if (enter && isEditableTarget(event.target)) return;
      event.preventDefault();
      openNodePanel(selectedId);
    };
    document.addEventListener('keydown', onKeyDown);
    return () => document.removeEventListener('keydown', onKeyDown);
  }, [selectedId, panelOpen, openNodePanel]);

  const toolGestures = gesturesFor(tool);
  /* V/E/H, sharing the space-hold listener's guard. These are plain unmodified
     letters, so `isEditableTarget` is the *whole* safety mechanism — an `H`
     typed into the inspector must not switch the canvas out from under it. */
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.metaKey || event.ctrlKey || event.altKey || event.repeat) return;
      if (isEditableTarget(event.target)) return;
      const next = toolForKeyCode(event.code);
      if (!next) return;
      setTool(next);
    };
    document.addEventListener('keydown', onKeyDown);
    return () => document.removeEventListener('keydown', onKeyDown);
  }, []);

  const [panArmed, setPanArmed] = useState(false);
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.code !== 'Space' || event.repeat) return;
      if (isEditableTarget(event.target)) return;
      setPanArmed(true);
    };
    const onKeyUp = (event: KeyboardEvent) => {
      if (event.code === 'Space') setPanArmed(false);
    };
    const disarm = () => setPanArmed(false);
    document.addEventListener('keydown', onKeyDown);
    document.addEventListener('keyup', onKeyUp);
    window.addEventListener('blur', disarm);
    document.addEventListener('visibilitychange', disarm);
    return () => {
      document.removeEventListener('keydown', onKeyDown);
      document.removeEventListener('keyup', onKeyUp);
      window.removeEventListener('blur', disarm);
      document.removeEventListener('visibilitychange', disarm);
    };
  }, []);

  /* Pin state → node badges. */
  /* Step Workbench 8.4 (G11): build progress — tested, stale, untested,
     failed — from this session's attempts and the run on screen. Its pill
     ("N of M steps tested") is gone — it told nobody anything they acted on;
     the publish preflight still reads `onlyDryRun` from here. */
  const attemptsRevision = useAttemptsRevision();
  const progress = useMemo(() => {
    void attemptsRevision;
    const steps = nodes
      .filter((node) => node.data.manifest?.kind !== 'trigger' && node.type === 'tamtree')
      .map((node) => ({
        id: node.id,
        attempts: flowId ? attemptsFor(flowId, node.id) : [],
        runStatus: node.data.runStatus,
        changed: Boolean(node.data.changedSinceRun),
        sideEffecting: node.data.manifest
          ? isSideEffecting(node.data.manifest, node.data.instance.params)
          : false,
      }));
    return buildProgress(steps);
  }, [nodes, flowId, attemptsRevision]);
  useEffect(() => {
    onBuildProgress?.(progress);
  }, [progress, onBuildProgress]);
  useEffect(() => {
    setNodes((current) => {
      if (current.every((node) => node.data.buildState === progress.states[node.id])) return current;
      return current.map((node) =>
        node.data.buildState === progress.states[node.id]
          ? node
          : { ...node, data: { ...node.data, buildState: progress.states[node.id] } },
      );
    });
  }, [progress, setNodes]);

  /* 6.2 (D12): the steps the picked test case mocks. */
  const { selection: testWithSelection } = useTestWith();
  const caseSuites = useQuery({
    queryKey: flowSuitesKey(flowId ?? ''),
    queryFn: () => getFlowSuites(flowId!),
    enabled: Boolean(flowId),
  });
  const caseMocked = useMemo(() => {
    if (testWithSelection.kind !== 'case') return NO_CHANGES;
    const caseId = testWithSelection.caseId;
    const testCase = caseSuites.data?.own?.cases.find((candidate) => candidate.id === caseId);
    return new Set(Object.keys(testCase?.fixture?.mocks ?? {}));
  }, [testWithSelection, caseSuites.data]);

  useEffect(() => {
    setNodes((current) =>
      current.map((node) => {
        // 6.2 (D12): a step mocked by the case in use is pinned too.
        const pinned = Boolean(pinnedData[node.id]?.length) || caseMocked.has(node.id);
        if (Boolean(node.data.pinned) === pinned) return node;
        return { ...node, data: { ...node.data, pinned } };
      }),
    );
  }, [pinnedData, caseMocked, setNodes]);

  /* Step Workbench 6.2 (D12) and O14: a step's pin is case data now. On the
     first load of a flow that still has step pins, they move into its test
     case named "Default" as mocks (they still read as Pinned) and leave the
     draft as one undo entry. Evals-only test data keeps this move for old
     drafts: that case is an ordinary one now, run only when picked, and a pin
     left in the draft would ride along on every plain run (the engine still
     reads `pinned_data`). A trigger's pin is the exception and stays (see
     below). Once per mount. */
  const migratedPins = useRef(false);
  useEffect(() => {
    if (migratedPins.current || !onMigratePins || frozen) return;
    /* A trigger's pin stays: it is the values typed on its panel for runs with
       no test case picked (manual-trigger-panel D1), and a picked case always
       wins over it on the server. */
    const stepPins = Object.fromEntries(
      Object.entries(pinnedData).filter(([nodeId, items]) => {
        const node = nodes.find((candidate) => candidate.id === nodeId);
        return items.length > 0 && node && node.data.manifest?.kind !== 'trigger';
      }),
    );
    if (Object.keys(stepPins).length === 0) return;
    migratedPins.current = true;
    const ports = Object.fromEntries(
      Object.keys(stepPins).map((nodeId) => {
        const node = nodes.find((candidate) => candidate.id === nodeId);
        return [nodeId, node?.data.instance.type === 'tamtree.if' ? 'true' : 'main'];
      }),
    );
    void onMigratePins({ pins: stepPins, ports, triggers: [] })
      .then(() => {
        setPinnedData((current) =>
          Object.fromEntries(Object.entries(current).filter(([id]) => !(id in stepPins))),
        );
        pendingCommit.current = true;
      })
      .catch(() => {
        // Left in the draft, where the engine still reads them; next load retries.
        migratedPins.current = false;
      });
  }, [pinnedData, nodes, onMigratePins, frozen]);

  /* manual-trigger-panel D1: the values typed on a trigger's panel are its pin,
     for runs with no test case picked. One undo entry per committed value. */
  const onTriggerDataChange = useCallback(
    (nodeId: string, items: PinnedItem[] | null) => {
      if (frozen) return;
      setPinnedData((current) => {
        if (items && items.length > 0) return { ...current, [nodeId]: items };
        if (!(nodeId in current)) return current;
        return Object.fromEntries(Object.entries(current).filter(([id]) => id !== nodeId));
      });
      pendingCommit.current = true;
    },
    [frozen],
  );

  /* Live run progress → the tile's state layer, plus the failure reason and
     the run it belongs to (so the failed tile's chip can link to the trace).

     A3: the *pinned* run's stream, not merely this session's. Pin an older run
     while your own is still going and this clears, because the tile would
     otherwise carry one run's live status over another run's border. */
  useEffect(() => {
    setNodes((current) =>
      current.map((node) => {
        const state = live?.nodes[node.id];
        const status = state?.status ?? 'idle';
        const runError = state?.error ?? undefined;
        const runId = live?.runId;
        // W2: only meaningful while `status === 'running'`; carried along here
        // rather than in its own effect because it always changes in lockstep
        // with `status` (both come off the same `state`).
        const startedAt = state?.startedAt;
        // §17.13: a suspended step's wait, for the tile's countdown.
        const runWaiting = state?.waiting ?? null;
        // A7: the stream carrying this run has stopped delivering. The tile
        // keeps what it knows and stops animating it — see `TamtreeNodeData`.
        const runStale = live?.connection === 'lost' || undefined;
        // D8: undefined rather than `false`, like `runStale`, so a step that
        // ran for real adds nothing to the node data.
        const runDryRun = state?.dryRun || undefined;
        // Send plan S7: a side-effecting step that finished without a dry run sent.
        const runSent =
          (state?.status === 'succeeded' &&
            !state.dryRun &&
            node.data.manifest !== null &&
            node.data.manifest !== undefined &&
            isSideEffecting(node.data.manifest, node.data.instance.params)) ||
          undefined;
        if (
          node.data.runStatus === status &&
          node.data.runError === runError &&
          node.data.runId === runId &&
          node.data.startedAt === startedAt &&
          node.data.runWaiting === runWaiting &&
          node.data.runStale === runStale &&
          node.data.runDryRun === runDryRun &&
          node.data.runSent === runSent
        ) {
          return node;
        }
        return {
          ...node,
          data: {
            ...node.data,
            runStatus: status,
            runError,
            runId,
            startedAt,
            runWaiting,
            runStale,
            runDryRun,
            runSent,
          },
        };
      }),
    );
  }, [live, setNodes]);


  /* P12.2 TR10e: registered-trigger health → the dot on trigger nodes. Polled
     on a 30 s interval and on window focus — fires are minutes apart at best
     (the poll-interval floor), so this needs no SSE. Empty until the flow is
     activated; a failed fetch simply leaves the dots off. */
  const triggerHealth = useQuery({
    queryKey: ['trigger-health', flowId],
    queryFn: () => listTriggerHealth(flowId),
    enabled: Boolean(flowId),
    refetchInterval: 30_000,
    refetchOnWindowFocus: true,
  });
  const healthByNode = useMemo(() => {
    const byNode = new Map<string, TriggerHealth>();
    for (const item of triggerHealth.data?.items ?? []) {
      if (item.node_id) byNode.set(item.node_id, item);
    }
    return byNode;
  }, [triggerHealth.data]);
  useEffect(() => {
    setNodes((current) =>
      current.map((node) => {
        const health = healthByNode.get(node.id);
        if (node.data.health === health) return node;
        return { ...node, data: { ...node.data, health } };
      }),
    );
  }, [healthByNode, setNodes]);

  /* W1: per-step last-run telemetry — a quiet history pill in the tile's
     label stack ("ran 2m ago · 180ms · $0.002"). Read-only and draft-safe: it
     never touches border/edge state, only `data.lastRun`. One fetch per flow
     for the latest run id, then that run's steps; a flow with no runs makes
     the one request and stops — `getRunSteps` stays disabled with no run to
     ask about, so an empty `items` never turns into a retry loop.

     The latest run is still read in build mode (nothing is pinned, and "what
     did this do last time" is the honest thing for an idle tile to say) and to
     tell the chip whether the pinned run is the newest one (A4). What it no
     longer does is decide what the editor is *showing*. */
  const latestRun = useQuery({
    queryKey: ['runs', flowId, 'latest'],
    queryFn: () => listRuns({ flowId, limit: 1 }),
    enabled: Boolean(flowId),
    staleTime: 5 * 60_000,
  });
  const latestRunId = latestRun.data?.items[0]?.id ?? null;

  /* The pinned run's own record — its status (is it still going?), and from A7
     on its `flow_version`. On the same `['run', id]` key `RunDetailPage` uses,
     so arriving from a run page costs no round trip. Only the run's own status
     can answer "has it finished": its rows cannot, because a run killed
     mid-step leaves that step's row open forever. */
  const pinnedRun = useQuery({
    queryKey: ['run', pinnedRunId],
    queryFn: () => getRun(pinnedRunId as string),
    enabled: Boolean(pinnedRunId),
    staleTime: 5 * 60_000,
    /* Polls off its *own* status, not the live stream's. `useRunTree` polls on
       `live` and the drawer's tree is right to — but a run pinned by `?run=` in
       a tab that never streamed it has no `live` at all, and that is exactly the
       cold-arrival case A2's banner exists for. Without this the record is
       fetched once: answering the gate invalidates it, the refetch races
       Temporal's resume and comes back still `awaiting_human`, and nothing ever
       asks again — so the banner keeps posing a question the run answered
       seconds ago. `POLL_MS` matches `RunDetailPage`, which has always polled
       this same key this way; the interval stops itself the moment the record
       goes terminal. */
    refetchInterval: (query) =>
      isRunInFlight(query.state.data?.status) ? PINNED_RUN_POLL_MS : false,
  });
  /* The live stream is ahead of any fetch, so it answers first where it
     applies; otherwise the record does. */
  const pinnedStatus = live?.status ?? pinnedRun.data?.status ?? null;
  const pinnedInFlight = isRunInFlight(pinnedStatus);

  /* A2 — the gate a pinned run is parked on, if it is parked on one.
     `tamtree.approval` publishes what it is asking into the run's trace, and
     the *trace* is what this reads (D1): a run can sit parked for a day, and
     the editor can pin a run it never streamed at all, so component state and
     the live frame are both the wrong place to keep the ask. The stream only
     invalidates this — two readers of one gate is how the drawer and
     `/runs/:id` would end up disagreeing about whether it has been answered.

     Enabled off the run *record*, not `pinnedStatus`: the record is the thing
     that survives a reload, and answering the gate refetches it, which is what
     takes the banner away. The default `TRACE_EVENT_TYPES` is deliberate — the
     detail page reads this key with the same filter, and a narrower set here
     would poison its cache. */
  const parked = pinnedRun.data?.status === 'awaiting_human';
  /* §2.4 — the second reason to want this run's events: the detail pane's
     **What the agent did** view (B5). Two conditions, and the second needs
     explaining.

     A run's event list is one fetch, but it is not free, and a drawer being
     open is not on its own a reason to want it — most runs have no agent step
     and their trace tab never appears. What says it is wanted is the run
     having a `crew.*` or `tamtree.agent` row at all.

     Those rows are `useRunTree`'s query, which is declared *below* this one
     because the gate this query answers feeds it (`waitingStepId`). So this
     reads the same cache entry through an observer that never fetches:
     `enabled: false` subscribes to `['run-steps', id]` and returns whatever is
     there, updating when `useRunTree`'s own fetch lands. No second request, no
     duplicated fetch policy, and no ordering to unpick. */
  const cachedSteps = useQuery({
    queryKey: ['run-steps', pinnedRunId],
    queryFn: () => getRunSteps(pinnedRunId as string),
    enabled: false,
  });
  const hasAgentStep = useMemo(
    () => (cachedSteps.data?.items ?? []).some((step) => hasAgentTrace(step.node_type)),
    [cachedSteps.data],
  );
  const runEvents = useQuery({
    queryKey: ['run-events', pinnedRunId],
    queryFn: () => getRunEvents(pinnedRunId as string),
    /* `parked` keeps its old, unconditional enablement on purpose. A4's header
       announcement — "Waiting for you — Review" — renders in *every* drawer
       mode, and collapsed it is the only thing on screen saying this run wants
       a person; gating the gate's own query on the drawer being open would have
       taken that away. The trace is otherwise read inside a body nobody can
       see while collapsed, with two exceptions. A crew's canvas tiles take
       their state from it (a crew run writes no step row for the lead or a
       member), so a crew reads it in every mode, or the tiles would go idle
       when the drawer closes. And the Run details fold reads its checks from
       it, so any run reads it while that fold is on screen. */
    enabled:
      Boolean(pinnedRunId) &&
      (parked ||
        isCrew ||
        isOverlayMode(runDrawer.mode) ||
        (runDrawer.mode !== 'collapsed' && hasAgentStep)),
    /* The trace keeps growing while the run does. Fetched once, a crew run's
       events froze at the delegations: the members' returns landed after, the
       record went terminal, and every delegation read as one that never came
       back — "Failed" on a run that succeeded. So it polls alongside the
       record, and the terminal flip below takes the last frame. */
    refetchInterval: pinnedInFlight ? PINNED_RUN_POLL_MS : false,
  });
  const wasInFlight = useRef(pinnedInFlight);
  useEffect(() => {
    if (wasInFlight.current && !pinnedInFlight && pinnedRunId) {
      void queryClient.invalidateQueries({ queryKey: ['run-events', pinnedRunId] });
    }
    wasInFlight.current = pinnedInFlight;
  }, [pinnedInFlight, pinnedRunId, queryClient]);
  const pendingGate = useMemo(
    () =>
      pinnedRun.data && runEvents.data
        ? pendingApproval(pinnedRun.data, runEvents.data.items)
        : null,
    [pinnedRun.data, runEvents.data],
  );

  /* Bucket 4 — the run-level verdict, off the record the drawer already holds.
     No new fetch: `pinnedRun` is the same `['run', id]` query `/runs/:id` uses,
     and `error` / `error_details` are fields it has always returned and this
     surface has never read.

     Gated on `failed` exactly as the page gates it: a *cancelled* run puts its
     reason in the same `error` column, and a cancel is a decision somebody
     made, not a fault to assign blame for. */
  const pinnedFailure = useMemo(
    () =>
      pinnedRun.data?.status === 'failed' ? parseRunFailure(pinnedRun.data.error) : null,
    [pinnedRun.data],
  );

  /* A7 — the canvas is the draft, and a pinned run may not be. `flow_version`
     is 0 for a manual test (the draft is exactly what it ran, so there is
     nothing to say) and the published version otherwise — which the canvas is
     not showing, whatever else is true. Undefined means "no disagreement to
     report", which is also the answer while the record is still loading. */
  const ranOnVersion =
    pinnedRun.data && pinnedRun.data.flow_version > 0 ? pinnedRun.data.flow_version : undefined;

  /* A6 — never substitute. A `?run=` that cannot be honoured drops to build
     mode and *says so*; it does not quietly fall through to some other run,
     which is the whole behaviour this change exists to end. Two ways it can
     happen, and they need different sentences: a run purged by retention
     (`settings.retention_days`, 365 days by default) or a mistyped link 404s,
     and a link pasted from a *different* workflow resolves to a run that is
     not this flow's. Either way the param goes — `replace`, so Back does not
     walk straight into the dead link again.

     A run that fails to load for any other reason (offline, a 500) is left
     alone: the id is not known to be wrong, and dropping it would lose the
     reader's place over a transient fetch. */
  useEffect(() => {
    if (!pinnedRunId) return;
    const notFound = pinnedRun.error instanceof ApiError && pinnedRun.error.status === 404;
    const foreign = Boolean(pinnedRun.data && pinnedRun.data.flow_id !== flowId);
    if (!notFound && !foreign) return;
    editorRun.clear({ replace: true });
    toast(
      notFound ? 'That run is no longer available.' : 'That run belongs to a different workflow.',
      'info',
    );
  }, [pinnedRunId, pinnedRun.error, pinnedRun.data, flowId, editorRun, toast]);

  /* `selectedId` / `selectNodeById` are handed in rather than mirrored: there
     is exactly one selection in this editor, and the tree reads and writes the
     canvas's own (A5). Owned here for the same reason `useRunDrawer` is — the
     drawer unmounts when it moves between its two mount points. */
  const canvasNodeIds = useMemo(() => definition.nodes.map((node) => node.id), [definition.nodes]);
  /* The canvas's own ids and edges, not the definition's: these are the ids
     `displayEdges` and the tiles are keyed by, and a graph keyed differently
     from what reads it is a lookup that silently returns nothing. */
  const runGraphEdges = useMemo(
    () =>
      edges.map((edge) => ({
        id: edge.id,
        source: edge.source,
        target: edge.target,
        sourceHandle: edge.sourceHandle,
      })),
    [edges],
  );
  /* F4: the turn the crew pane has picked a step of, when it is not the
     pinned run itself: the tiles then show that turn. Tied to the pinned run
     it was picked under, so moving to another run drops it. */
  const [crewFocus, setCrewFocus] = useState<(CrewFocus & { pinned: string }) | null>(null);
  const focusedTurn =
    crewFocus && crewFocus.pinned === pinnedRunId && crewFocus.runId !== pinnedRunId
      ? crewFocus
      : null;
  /* B4: a crew run records no step row for its lead or members, so their
     tiles take their state from the run's status and its delegations. */
  const crewFacts = useMemo(
    () =>
      !pinnedRunId
        ? undefined
        : focusedTurn
          ? crewDefinitionStates(definition, focusedTurn.events, focusedTurn.status)
          : crewDefinitionStates(definition, runEvents.data?.items, pinnedStatus),
    [pinnedRunId, definition, runEvents.data, pinnedStatus, focusedTurn],
  );
  /* F4: and the agent that did the picked step is lit, with the canvas's own
     selection (which no longer opens a panel by itself). */
  const onCrewFocus = useCallback(
    (focus: CrewFocus) => {
      if (!pinnedRunId) return;
      setCrewFocus({ ...focus, pinned: pinnedRunId });
      if (focus.agent === undefined) return;
      const tile = crewTileId(definition, focus.agent);
      if (tile && tile !== selectedId) selectAnyNode(tile);
    },
    [pinnedRunId, definition, selectAnyNode, selectedId],
  );
  const runTree = useRunTree({
    runId: pinnedRunId,
    live,
    canvasNodeIds,
    selectedId,
    onSelectStep: selectNodeById,
    runLabel: pinnedRunId ? `Run ${shortRunId(pinnedRunId)}` : 'Run',
    /* A7: whether the run has ended, from the run *record* rather than rolled
       up from its rows. A run killed mid-step leaves that step's row open
       forever, so asking the rows would be asking the stuck row whether it is
       stuck — see `settleRunningRows`. */
    finished: !pinnedInFlight,
    /* The pinned run's own status — the live stream's while there is one, the
       record's otherwise. Without it a drawer opened cold on a parked run read
       the tree's rollup, which says `running` for a run that is waiting. */
    status: (pinnedStatus ?? undefined) as RunOverallStatus | undefined,
    edges: runGraphEdges,
    inFlight: pinnedInFlight,
    /* B8: synthesise "never ran" rows only when the run executed the graph the
       canvas is showing. `ranOnVersion` is A7's mismatch chip — set exactly
       when the run went through a *published* version and the canvas is the
       draft, which is the case where a synthesised row would describe a
       workflow that never ran. */
    versionMatches: Boolean(pinnedRunId) && ranOnVersion === undefined,
    /* D4 — which row is waiting rather than running. The engine's `running`
       step row is right as persistence and wrong as a word: nothing is
       executing at a gate. */
    waitingStepId: pendingGate?.nodeId ?? null,
    crewFacts,
  });

  /* §2.3 — what this run has cost so far. `runUsage` is `/runs/:id`'s own
     arithmetic, extracted rather than reimplemented (B3): the run row's rollup
     is server truth but is only written in the terminal transition, so a run
     still going sums the rows it has and switches to the authoritative total
     when it lands. Both surfaces now answer this question the same way.

     No new fetch: `pinnedRun` is the same `['run', id]` query, and the rows are
     the ones the tree is already built from. */
  const pinnedUsage = useMemo(
    () => (pinnedRun.data ? runUsage(pinnedRun.data, runTree.steps) : null),
    [pinnedRun.data, runTree.steps],
  );

  /* §2.5 — the vendor trace pages this workspace exports to (OB2-T14).
     `retry: false` because the common non-answer is a 404: most workspaces
     never enabled export, and retrying that is noise.

     **The one fetch in Bucket 2 that is gated on expanded mode**, and the only
     one that buys nothing at docked scale: the links are rendered by the
     `Run details` fold, which only expanded mode draws. Fetching them for a
     drawer that will not show them would make a docked drawer pay for a
     surface it never opens. */
  const detailsVisible = Boolean(pinnedRunId) && isOverlayMode(runDrawer.mode);
  const traceLinksQuery = useQuery({
    queryKey: ['run-trace-links', pinnedRunId],
    queryFn: () => runTraceLinks(pinnedRunId as string),
    enabled: detailsVisible,
    retry: false,
    staleTime: 60_000,
  });


  /* E1/E2: one derivation, one pass, feeding both the tiles and the edges
     (`run-graph.ts` owns the rules). Two things changed here.

     The rules moved out of `edge-run-state.ts` because deciding an edge is
     `skipped` rather than `blocked` needs the whole graph, not two endpoints —
     and because the tiles were inferring the same thing separately, which is
     how the edges and the tiles came to disagree about one run.

     The *input* moved too: from the live SSE stream to `runTree.canvasFacts`,
     which is built from the run's own rows. That is what makes a reloaded
     editor still colour its canvas — the stream only exists for a run this
     session started, so before this, refreshing on a finished run left every
     tile idle beneath a drawer that was showing the same run in full.

     A3: both inputs now describe the *pinned* run and only it. In build mode
     the facts are empty and nothing is in flight, so every tile comes back
     `idle` and every edge neutral — paint is a claim about one execution, and
     an unattributed claim is exactly the doubt this is here to remove (D4).

     B8 moved the call itself into `useRunTree`, which is the one place that can
     order it correctly: the run's rows are the facts, the facts decide the
     graph, and the graph decides which steps to draw as never having run. Two
     call sites would be two derivations of one rule — which is the disagreement
     E1/E2 exist to prevent, so it is not repeated here. */
  /* W3: on the draft, a step changed since the run on screen — or downstream
     of one — is not painted with that run's outcome, and neither is what flows
     out of it: that outcome belongs to a configuration the draft no longer
     has. Empty in view mode (the canvas *is* the run's definition) and in build
     mode (no run), so this only ever trims the draft-with-a-run's-data case. */
  /* Keyed on the ids, not the sets: both are rebuilt from `nodes` on every
     node update, and a fresh identity here would re-derive `runGraphState`,
     whose effect writes `nodes` — a loop (Maximum update depth). */
  const invalidKey = [...new Set([...changedSinceRun, ...staleInputs])].sort().join('\u0000');
  const invalidSinceRun = useMemo(
    () => new Set(invalidKey ? invalidKey.split('\u0000') : []),
    [invalidKey],
  );
  const runGraphState = useMemo(() => {
    const graph = runTree.graph;
    if (invalidSinceRun.size === 0) return graph;
    return {
      ...graph,
      nodes: Object.fromEntries(
        Object.entries(graph.nodes).filter(([nodeId]) => !invalidSinceRun.has(nodeId)),
      ),
      edges: Object.fromEntries(
        Object.entries(graph.edges).filter(
          ([edgeId]) => !invalidSinceRun.has(edges.find((edge) => edge.id === edgeId)?.source ?? ''),
        ),
      ),
    };
  }, [runTree.graph, invalidSinceRun, edges]);

  /* The graph's verdict → the tile's border and badge. Its own effect rather
     than folded into the live-status one above, because the two have different
     lifetimes: that one is the SSE stream (present only during a run this
     session started), this one is derived from the run's rows and is what a
     reloaded editor has. Merging them would make the tile's drawn state depend
     on a stream that may never arrive. */
  useEffect(() => {
    setNodes((current) => {
      // The same array when no tile moves: a new one re-renders every reader
      // of `nodes`, and some of those (G10) feed back into this graph.
      if (current.every((node) => node.data.runState === (runGraphState.nodes[node.id] ?? 'idle'))) {
        return current;
      }
      return current.map((node) => {
        const runState = runGraphState.nodes[node.id] ?? 'idle';
        return node.data.runState === runState
          ? node
          : { ...node, data: { ...node.data, runState } };
      });
    });
  }, [runGraphState, setNodes]);

  /* A live run's terminal transition (this session's `run` prop, from the SSE
     reducer) invalidates the "latest run" read, so the pill picks up the run
     that just finished instead of waiting out `staleTime`. Only fires on a
     running → terminal edge, so mounting on an already-finished run doesn't
     refetch what it just fetched. */
  const prevRunStatus = useRef<RunProgress['status'] | undefined>(undefined);
  useEffect(() => {
    const status = run?.status;
    if (prevRunStatus.current === 'running' && status && status !== 'running') {
      void queryClient.invalidateQueries({ queryKey: ['runs', flowId, 'latest'] });
    }
    prevRunStatus.current = status;
  }, [run?.status, queryClient, flowId]);

  /* A8/D5: the pill follows the *pinned* run when there is one, and the flow's
     latest only in build mode. It used to follow the latest run unconditionally
     while the tile's border followed the drawer's — so one tile could carry run
     A's border over run B's "ran 2m ago · 180ms", which is the same two-runs-on-
     one-screen confusion at tile scale. Costs no extra request: pinned, this is
     the very key `useRunTree` already fetched. */
  const telemetryRunId = pinnedRunId ?? latestRunId;
  const telemetrySteps = useQuery({
    queryKey: ['run-steps', telemetryRunId],
    queryFn: () => getRunSteps(telemetryRunId as string),
    enabled: Boolean(telemetryRunId),
    staleTime: 5 * 60_000,
  });

  /* Keyed off the run's own steps, not the canvas's node list — so this stays
     in the same "derived from external data" shape as `lintByNode` below and
     never needs `nodes` as a dependency (which would feed back into the
     `setNodes` call right after it). A node absent from the run — added
     since, or a skipped branch — simply has no entry, and `lastRunTelemetry`
     already returns `null` for that case. */
  const lastRunByNode = useMemo(() => {
    const steps = telemetrySteps.data?.items;
    if (!steps) return null;
    const now = Date.now();
    const byNode = new Map<string, ReturnType<typeof lastRunTelemetry>>();
    for (const step of steps) {
      if (!step.node_id || byNode.has(step.node_id)) continue;
      byNode.set(step.node_id, lastRunTelemetry(steps, step.node_id, now));
    }
    return byNode;
  }, [telemetrySteps.data]);

  useEffect(() => {
    if (!lastRunByNode) return;
    setNodes((current) => {
      let changed = false;
      const next = current.map((node) => {
        const lastRun = lastRunByNode.get(node.id) ?? null;
        if (node.data.lastRun === lastRun) return node;
        changed = true;
        return { ...node, data: { ...node.data, lastRun } };
      });
      return changed ? next : current;
    });
  }, [lastRunByNode, setNodes]);

  /* Task 1.2: crew lint mirrored from the server rules (§17.10). Derived from
     the live nodes so a dead step / second lead / trigger flags the moment it
     lands, before the 422. Positions don't affect it; only the node set does. */
  /* Shared react-query keys — the member inspector's pickers and the read-through
     strip read the very same cache entries, so this adds no fetch. */
  const {
    personas: personaCatalog,
    policies: policyCatalog,
    skills: skillCatalog,
  } = useAttachmentCatalogs();
  /* The published-agent list, on the same `['agents']` key `AgentReferenceControl`
     already uses — so the lint below adds no fetch either. */
  const agentCatalog = useQuery({ queryKey: ['agents'], queryFn: listAgents });
  /* The workspace's flows, on the same `['flows']` key `CrewReferenceControl`
     already uses — the crew-reference lint below adds no fetch either. */
  const flowCatalog = useQuery({ queryKey: ['flows'], queryFn: () => listFlows() });

  /* The tool lint asks one question — "does this id still resolve?" — so it
     bulk-gets exactly the ids the members reference (D-AI3 `?ids=`) instead of
     the workspace's whole tool catalog. A crew referencing three tools costs
     three rows, not the 600 a 40-server workspace holds. */
  const memberToolRefs = useMemo(() => {
    if (definition.flow_type !== 'crew') return [];
    const lead = nodes.find((node) => CREW_LEAD_TYPES.has(node.data.instance.type));
    const members = lead?.data.instance.params.members;
    if (!Array.isArray(members)) return [];
    return [...new Set((members as MemberRecord[]).flatMap(memberToolIds))];
  }, [definition.flow_type, nodes]);
  const { tools: referencedTools, resolved: toolRefsResolved } = useAttachedTools(memberToolRefs);

  const lintNodes = useMemo(
    () =>
      nodes.map((node) => ({
        id: node.id,
        type: node.data.instance.type,
        kind: node.data.manifest?.kind,
        params: node.data.instance.params,
        /* Required params the inspector is actually showing. Filtered here
           rather than inside `requiredParamLint` because `isFieldVisible` and
           the manifest both live on this side — the same split `param-groups`
           uses. Without the visibility filter a field gated behind a
           `display_options.show` clause (Allowed websites, only shown for
           "Only these websites") would be chipped as blank while invisible. */
        requiredParams: (node.data.manifest?.params ?? [])
          .filter(
            (field) =>
              field.required &&
              isFieldVisible(field, node.data.instance.params, node.data.manifest?.params ?? []),
          )
          .map((field) => ({ name: field.name, label: field.label })),
        /* Which outputs this step declares, for `portReferenceLint`. Names
           only — the rule asks "does this step have a port called that", and
           nothing about the port's type. Absent when the manifest is not in
           hand, which is what lets that rule stay silent rather than guess. */
        outputs: node.data.manifest?.outputs?.map((port) => port.name),
      })),
    [nodes],
  );

  const topologyIssues = useMemo(() => {
    // Each returns [] for the other's flow type, so this is one rule set per
    // flow: crew topology in a crew, the crew-lead-in-a-pipeline rule otherwise.
    return [
      ...crewLint(definition.flow_type, lintNodes),
      ...pipelineLint(definition.flow_type, lintNodes),
      /* LA2: after topology, so a missing lead agent chips the lead ahead of
         the generic required-param warning on the same field. */
      ...crewAgentLint(definition.flow_type, lintNodes),
    ];
  }, [definition.flow_type, lintNodes]);

  /* §6.7 variables, three rules on the read/write asymmetry: a read of
     something undeclared and a declared variable nothing ever sets are
     warnings (a read resolves to nothing, and blocking would make a flow
     unsaveable half way through renaming a variable); an undeclared *write* is
     an error, because `validate_flow` refuses that save outright (D-V7) and
     the canvas is only saying so before the 422. */
  const variableIssues = useMemo(
    () => variableLint(definition.variables, lintNodes),
    [definition.variables, lintNodes],
  );

  /* A pipeline step whose `agent_id` is no longer published (Phase 2 task 2.3).
     Warning severity — the run fails on it, but blocking Publish would strand
     the rest of the draft behind an agent the author may not own. Same
     `['agents']` cache entry as the member lint and the picker, so no fetch. */
  const agentRefIssues = useMemo(
    () =>
      agentReferenceLint(
        definition.flow_type,
        lintNodes,
        agentCatalog.data?.items.map((agent) => agent.id) ?? null,
      ),
    [definition.flow_type, lintNodes, agentCatalog.data],
  );

  /* Phase 3 task 3.3: a pipeline step whose agent carries an approval-gated tool.
     A side-effecting tool cannot run here — a pipeline step has no §6.8 approval
     seam — *unless* its attachment carries `allow_autonomous`, the per-tool
     opt-out the node and the crew harness both honor; those are excluded here so
     the canvas does not warn about a step that will run fine. Warning, not error:
     the `side_effecting` flag lives on the tool catalog, so a tool that starts
     needing approval tomorrow must not retroactively block Publish on a draft
     that was legal when it was written. Same `['agents']` entry again — the
     resolved tool summaries ride along with the agent list (D-AI4). */
  const agentToolIssues = useMemo(
    () =>
      agentToolLint(
        definition.flow_type,
        lintNodes,
        agentsNeedingApproval(agentCatalog.data?.items),
      ),
    [definition.flow_type, lintNodes, agentCatalog.data],
  );

  /* Phase 4 task 4.3: a pipeline's Crew step whose `crew_flow_id` is unset,
     unknown, or names a crew with no published version — the same three answers
     `_plan_node` refuses at run time, moved to where the author can act on them.
     Warnings: publishing the pipeline before the crew is a reasonable order to
     work in, and the run-time refusal is the authoritative gate. Same `['flows']`
     cache entry the picker reads, so no extra fetch. */
  const crewRefIssues = useMemo(
    () =>
      crewReferenceLint(
        definition.flow_type,
        lintNodes,
        flowCatalog.data?.items
          .filter((flow) => flow.flow_type === 'crew')
          .map((flow) => ({ id: flow.id, published: flow.published_version > 0 })) ?? null,
      ),
    [definition.flow_type, lintNodes, flowCatalog.data],
  );

  /* P12: a Sub-workflow step or a Loop body pointing at a flow that no longer
     exists, or at one with no published version — the other two thirds of the
     refusal `_plan_node` makes, which until now only the Crew case warned about.
     A template installs its sub-flows as drafts (§17.9), so this is the first
     thing an author sees instead of a run that dies naming a bare UUID. The
     whole catalog, not the crew slice: a Sub-workflow step may point at any
     pipeline. Same `['flows']` cache entry, so no extra fetch. */
  const subflowRefIssues = useMemo(
    () =>
      subflowReferenceLint(
        lintNodes,
        flowCatalog.data?.items.map((flow) => ({
          id: flow.id,
          published: flow.published_version > 0,
        })) ?? null,
      ),
    [lintNodes, flowCatalog.data],
  );

  /* Phase 7 task 7.5: a Loop step whose while-condition reads nothing from the
     pass (so its length was decided before it started), or whose body is the
     flow being edited (self-recursion dies at the depth guard on level 3).
     Warnings both — `validate_flow` owns the unambiguous defects, and a loop
     pointed at a body still being written is a reasonable half-finished state. */
  const loopWatchedPorts = useMemo(
    () =>
      new Set(
        definition.connections
          .filter((c) => c.from_port === 'failed' || c.from_port === 'status')
          .map((c) => c.from_node),
      ),
    [definition.connections],
  );
  const loopIssues = useMemo(
    () => loopLint(lintNodes, flowId, undefined, loopWatchedPorts),
    [lintNodes, flowId, loopWatchedPorts],
  );

  /* Phase 5 task 5.3: a Respond to Webhook step nothing will ever read — no
     Webhook Trigger in the flow, or one that answers its caller right away.
     Warnings: the step is legal and runs green, so the only sign of trouble is
     a caller quietly getting Tamtree's envelope instead of the flow's answer. */
  const respondIssues = useMemo(() => respondLint(lintNodes), [lintNodes]);

  /* B4-3/R3-F-010: an If whose true or false branch has no outgoing edge —
     including the state click-add's `appendAfter` deliberately leaves behind
     (R3-F-002) when the anchor is an If, since it only ever wires main→main.
     Warning: the engine drops items on an unwired branch rather than
     refusing the run. */
  const ifBranchIssues = useMemo(() => ifBranchLint(lintNodes, edges), [lintNodes, edges]);

  /* A reference to an output a step does not have — `$node("if_1", "maybe")`,
     or a bare `$node("if_1")` on a step that has no `main` at all. Warning:
     D-V7's read/write asymmetry says a *read* must stay saveable mid-edit, and
     rewiring passes through states where a branch is briefly gone. */
  const portRefIssues = useMemo(() => portReferenceLint(lintNodes), [lintNodes]);

  /* Two Input Data rows sharing a name. Error, not warning, and deliberately
     the opposite call from `portRefIssues` directly above: `build_inputs`
     refuses a duplicate outright, so there is no rewiring that passes through
     this state and no form in which the flow runs. Chipped here because the
     insert picker used to create them — the failure otherwise surfaced a run
     later, on a node whose code never executed. */
  const codeInputIssues = useMemo(() => codeInputLint(lintNodes), [lintNodes]);

  /* The lead's own dangling-agent rule, the counterpart to the member one
     below. Error, not warning: the harness resolves the lead's agent with the
     same call and the same raise as a member's, and a crew whose lead cannot
     resolve has nothing to run at all. */
  const crewLeadIssues = useMemo(
    () =>
      crewLeadAgentLint(
        definition.flow_type,
        lintNodes,
        agentCatalog.data?.items.map((agent) => agent.id) ?? null,
      ),
    [definition.flow_type, lintNodes, agentCatalog.data],
  );

  /* CW-MC 1.4: warning-severity lint for member `tool_ids`/`skills` that name a
     deleted catalog row. Anchored to the lead (members are its params, IC1) and
     never blocking — the run skips an unknown id rather than failing, so a
     deleted tool must not brick an existing draft. Catalogs are passed as `null`
     until they load: an unfetched catalog and an empty one look the same from an
     id list, and linting on the first render would flag every member. */
  const memberIssues = useMemo(() => {
    if (definition.flow_type !== 'crew') return [];
    const lead = nodes.find((node) => CREW_LEAD_TYPES.has(node.data.instance.type));
    const members = lead?.data.instance.params.members;
    if (!lead || !Array.isArray(members)) return [];
    return memberCapabilityLint(lead.id, members as MemberRecord[], {
      toolIds: toolRefsResolved ? referencedTools.map((tool) => tool.id) : null,
      skillIds: skillCatalog.data?.items.map((skill) => skill.skill_version_id) ?? null,
      personaIds: personaCatalog.data?.items.map((persona) => persona.id) ?? null,
      policyIds: policyCatalog.data?.items.map((policy) => policy.id) ?? null,
      agentIds: agentCatalog.data?.items.map((agent) => agent.id) ?? null,
    });
  }, [
    definition.flow_type,
    nodes,
    referencedTools,
    toolRefsResolved,
    skillCatalog.data,
    personaCatalog.data,
    policyCatalog.data,
    agentCatalog.data,
  ]);

  /* A required param left blank. Warning: a half-built step is a normal thing
     to save and test through, so this must never block. Last in the list on
     purpose — `lintByNode` takes the first issue per node, so a rule with copy
     written for the specific param (a Crew step's unset `crew_flow_id`) keeps
     the chip and this generic one does not displace it. */
  const requiredParamIssues = useMemo(() => requiredParamLint(lintNodes), [lintNodes]);
  const crewLeadLimitIssues = useMemo(() => crewLeadLimitLint(lintNodes), [lintNodes]);
  /* First in the list: a trigger's own broken cron is what its chip should
     name, ahead of a "not connected" that is true but not what you are fixing. */
  const scheduleIssues = useMemo(() => scheduleTriggerLint(lintNodes), [lintNodes]);

  const lintIssues = useMemo(
    () => [
      ...scheduleIssues,
      ...topologyIssues,
      ...agentRefIssues,
      ...agentToolIssues,
      ...crewRefIssues,
      ...subflowRefIssues,
      ...crewLeadIssues,
      ...memberIssues,
      ...variableIssues,
      ...loopIssues,
      ...respondIssues,
      ...ifBranchIssues,
      ...portRefIssues,
      ...codeInputIssues,
      ...requiredParamIssues,
      ...crewLeadLimitIssues,
    ],
    [
      scheduleIssues,
      topologyIssues,
      agentRefIssues,
      agentToolIssues,
      crewRefIssues,
      subflowRefIssues,
      crewLeadIssues,
      memberIssues,
      variableIssues,
      loopIssues,
      respondIssues,
      ifBranchIssues,
      portRefIssues,
      codeInputIssues,
      requiredParamIssues,
      crewLeadLimitIssues,
    ],
  );

  /* First issue wins per node: topology errors are prepended, so a lead with a
     real defect chips that rather than a member's dangling-reference warning. */
  const lintByNode = useMemo(() => {
    const map = new Map<string, string>();
    for (const issue of lintIssues) {
      if (issue.nodeId && !map.has(issue.nodeId)) map.set(issue.nodeId, issue.message);
    }
    return map;
  }, [lintIssues]);

  /* Stamp the per-node chip. Return `current` unchanged when nothing moved so
     the new-array identity never feeds back into `lintIssues` (no render loop). */
  useEffect(() => {
    setNodes((current) => {
      let changed = false;
      const next = current.map((node) => {
        const message = lintByNode.get(node.id);
        if (node.data.lintMessage === message) return node;
        changed = true;
        return { ...node, data: { ...node.data, lintMessage: message } };
      });
      return changed ? next : current;
    });
  }, [lintByNode, setNodes]);

  /* Bubble the issue set up — but only when it actually changes (content, not
     the per-drag array identity), so the page doesn't re-render on every drag. */
  const lastLintSig = useRef<string>('');
  useEffect(() => {
    const signature = lintIssues
      .map((issue) => `${issue.nodeId ?? ''}\u0000${issue.message}`)
      .join('\u0001');
    if (signature === lastLintSig.current) return;
    lastLintSig.current = signature;
    onLintChange?.(lintIssues);
  }, [lintIssues, onLintChange]);

  const portType = useCallback(
    (nodeId: string, handle: string | null | undefined, side: 'inputs' | 'outputs') => {
      /* A step inside an open frame is not in the parent's array (IC1), so it
         has to be looked up in the projection. Without this every connection
         inside a child was refused as *incompatible* — `portType` returned
         undefined, `isValidConnection` read that as "no such port", and the
         drag snapped back with no reason given. Found in a browser; the flags
         were on and the handles were live, which is what made it look like a
         gesture problem rather than a lookup one. */
      const node =
        nodes.find((candidate) => candidate.id === nodeId) ??
        subflowNodesRef.current.find((candidate) => candidate.id === nodeId);
      const name = handleName(handle, side === 'inputs' ? 'in-' : 'out-');
      const spec = node?.data.manifest?.[side].find((port) => port.name === name);
      return spec?.type as PortType | undefined;
    },
    [nodes],
  );

  const isValidConnection: IsValidConnection = useCallback(
    (connection) => {
      if (!connection.source || !connection.target) return false;
      /* D3: both ends must belong to the same document. One comparison covers
         all three illegal cases — parent→child, child→parent and child A→child
         B — because `undefined === undefined` is the parent-to-parent case and
         two different step ids are two different children.

         Armed now, ahead of phase 6 turning `connectable` on: a cross-document
         edge cannot be *drawn* today, and a rule that arrives in the same
         change as the ability to break it is a rule nobody can test in
         isolation. An edge between two flows has nowhere to be stored — the
         parent's definition cannot name a step it does not contain (IC1) — so
         the way across is the sub-workflow step's own ports, which is exactly
         what they are for. */
      const sourceDoc = parseSubflowNodeId(connection.source)?.stepId;
      const targetDoc = parseSubflowNodeId(connection.target)?.stepId;
      if (sourceDoc !== targetDoc) return false;
      const fromType = portType(connection.source, connection.sourceHandle, 'outputs');
      const toType = portType(connection.target, connection.targetHandle, 'inputs');
      if (!fromType || !toType) return false;
      return arePortsCompatible(fromType, toType);
    },
    [portType],
  );

  /**
   * Apply an edit to the child whose frame `stepId` names, and commit it.
   *
   * The front door every structural handler goes through: it resolves the step
   * to its document, hands the editor the child's current draft, and stores
   * whatever comes back. Returning the same definition means "nothing to do"
   * and costs neither a dirty flag nor a history entry.
   *
   * The soft freeze (§20.3) is enforced here rather than at each caller. A
   * composer turn hands back a whole parent definition, and a child edit landing
   * mid-turn would sit between the pre-turn canvas and the turn's commit — which
   * is exactly the single-⌘Z guarantee the freeze exists to protect. One gate
   * means a seventh mutation path cannot forget it.
   */
  const editChildDoc = useCallback(
    (stepId: string, edit: (child: FlowDefinition) => FlowDefinition): boolean => {
      if (frozen) return false;
      const held = frameOrigins.current.get(stepId);
      if (!held) return false;
      const doc = docRegistryRef.current.get(held.childId);
      if (!doc) return false;
      const next = edit(doc.definition);
      if (next === doc.definition) return false;
      setDocRegistry((registry) => withDocEdit(registry, held.childId, next));
      /* Committed against the parent's last emitted draft: the snapshot is the
         whole canvas, so a child's structural edit is one entry in the same
         stack, in the order it happened. */
      dispatchHistory({
        type: 'commit',
        snapshot: { ...docsSnapshot(docRegistryRef.current), [flowId]: latestDraft.current, [held.childId]: next },
      });
      return true;
    },
    [frozen, flowId],
  );

  /**
   * D3's reason, delivered.
   *
   * React Flow has no "this connection was rejected" callback — `isValidConnection`
   * returns a boolean and the drag simply snaps back — so the *why* has to ride
   * on connect-end, where the handle the drag finished over is still known.
   *
   * The wording teaches the model rather than denying the action. An edge
   * between two workflows has nowhere to live: the parent's definition cannot
   * name a step it does not contain (IC1), and the child's cannot name one
   * outside itself. The way across is the sub-workflow step's own input and
   * output ports, which is exactly what they are for — and a user told that has
   * a next move, where one told "not allowed" has none.
   */
  const onConnectEnd = useCallback(
    (event: MouseEvent | TouchEvent, state: ConnectEndState) => {
      if (state.isValid) return;
      const from = state.fromHandle?.nodeId;
      const to = state.toHandle?.nodeId;
      if (from && !to) {
        /* Let go over blank canvas: offer the picker, wired from that port
           (canvas-replace-step item 4). Not on a crew canvas, whose tiles are
           members, and not inside a frame, whose steps live in the child. */
        if (frozen || isCrew || parseSubflowNodeId(from)) return;
        const pointer = 'changedTouches' in event ? event.changedTouches[0] : event;
        if (!pointer) return;
        const point = screenToFlowPosition({ x: pointer.clientX, y: pointer.clientY });
        const sourceManifest = nodes.find((node) => node.id === from)?.data.manifest;
        const drop = portDrop(state, point, sourceManifest);
        if (drop) setPortDropTarget(drop);
        return;
      }
      if (!from || !to) return;
      if (parseSubflowNodeId(from)?.stepId === parseSubflowNodeId(to)?.stepId) return;
      toast(
        'Steps in different workflows connect through the sub-workflow step’s own inputs and outputs.',
        'error',
      );
    },
    [toast, frozen, isCrew, nodes, screenToFlowPosition],
  );

  /* 5.7: a search step connected to a model step hands it one item rather
     than one per passage, unless its author chose a shape (knowledge-shape.ts).
     Runs inside the same handler as the edge, so it is the same undo entry. */
  const shapeSearchFeedingModel = useCallback(
    (sourceId: string, target: NodeManifest | string) => {
      setNodes((current) => {
        const manifest =
          typeof target === 'string'
            ? current.find((node) => node.id === target)?.data.manifest
            : target;
        if (!isModelStep(manifest)) return current;
        return current.map((node) => {
          if (node.id !== sourceId || !node.data.instance) return node;
          const params = searchParamsFeedingModel(node.data.instance, manifest);
          return params
            ? { ...node, data: { ...node.data, instance: { ...node.data.instance, params } } }
            : node;
        });
      });
    },
    [setNodes],
  );

  const onConnect = useCallback(
    (connection: RFConnection) => {
      if (frozen) return; // soft freeze (§20.3)
      /* Inside a frame the edge belongs to the child, not to this canvas.
         `isValidConnection` has already refused anything crossing documents, so
         by here both endpoints are in the same one. */
      const source = parseSubflowNodeId(connection.source);
      const target = parseSubflowNodeId(connection.target);
      if (source && target) {
        editChildDoc(source.stepId, (child) =>
          connectInChild(child, {
            fromNode: source.childNodeId,
            fromHandle: connection.sourceHandle,
            toNode: target.childNodeId,
            toHandle: connection.targetHandle,
          }),
        );
        return;
      }
      const id = edgeId({
        from_node: connection.source,
        from_port: handleName(connection.sourceHandle, 'out-'),
        to_node: connection.target,
        to_port: handleName(connection.targetHandle, 'in-'),
      });
      // `type: 'data'` — same renderer as every edge from `flowToGraph`.
      setEdges((current) => addEdge({ ...connection, id, type: 'data' }, current));
      shapeSearchFeedingModel(connection.source, connection.target);
      pendingCommit.current = true;
    },
    [setEdges, frozen, editChildDoc, shapeSearchFeedingModel],
  );

  /**
   * Re-aiming a connection you already drew.
   *
   * Until now an edge was final once released: `onConnect` existed and nothing
   * answered for either of its ends, so React Flow drew no reconnect anchors at
   * all and grabbing an arrow did nothing. Rewiring a step meant deleting the
   * connection and drawing it again — two gestures and a moment where the graph
   * says something nobody meant, on what is the single most common structural
   * edit anyone makes to a workflow.
   *
   * Both ends move: drag the head onto another step's input, or the tail onto
   * another output port. `isValidConnection` gates it exactly as it gates a
   * fresh connection, so a reconnect cannot make a link the port types refuse.
   * Dropped on empty canvas the edge snaps back — a connection is not deleted
   * by letting go in the wrong place.
   *
   * The rule itself is in `edge-reconnect.ts` — pure over the edge array, so
   * what the graph becomes can be tested without a canvas to drag on.
   */
  const onReconnect = useCallback(
    (oldEdge: Edge, connection: RFConnection) => {
      if (frozen) return; // soft freeze (§20.3)
      const projected = parseSubflowEdgeId(oldEdge.id);
      const source = parseSubflowNodeId(connection.source);
      const target = parseSubflowNodeId(connection.target);
      if (projected) {
        /* Re-aiming an edge *out* of its own document is the same refusal a
           fresh cross-document connection gets (D3), and `isValidConnection`
           gates a reconnect exactly as it gates a connect — so both endpoints
           are already known to be in this child. The guard stays because the
           edit would otherwise write a dangling node id into the child. */
        if (source?.stepId !== projected.stepId || target?.stepId !== projected.stepId) return;
        editChildDoc(projected.stepId, (child) =>
          reconnectInChild(child, projected.childEdgeId, {
            fromNode: source.childNodeId,
            fromHandle: connection.sourceHandle,
            toNode: target.childNodeId,
            toHandle: connection.targetHandle,
          }),
        );
        return;
      }
      setEdges((current) => reconnectEdges(current, oldEdge.id, connection));
      pendingCommit.current = true;
    },
    [setEdges, frozen, editChildDoc],
  );

  const addNode = useCallback(
    (manifest: NodeManifest, position: { x: number; y: number }) => {
      if (frozen) return; // soft freeze (§20.3)
      setNodes((current) => {
        const existing = new Set(current.map((node) => node.id));
        const instance = newNodeInstance(manifest, position, existing);
        return [
          // The new step takes the selection: it is the one you are about to
          // configure, and a drop that left the previous selection intact sent
          // your next inspector edit to the wrong node.
          ...current.map((node) => (node.selected ? { ...node, selected: false } : node)),
          {
            id: instance.id,
            type: 'tamtree' as const,
            position,
            selected: true,
            data: { instance, manifest, runStatus: 'idle' as const },
          },
        ];
      });
      pendingCommit.current = true;
    },
    [setNodes, frozen],
  );

  /* Add a step immediately after `anchor` and wire it up, as one undo entry.
     Only `main`→`main` is connected: those are the ports that mean "and then",
     and guessing at an If's `true`/`false` or an error output would wire the
     flow wrongly while looking like it had helped. If either side has no main
     port, the step still lands — unconnected and lint-flagged, which is the
     honest outcome and exactly what a drag-drop produces.

     The node id is minted here, before either updater runs — same shape as
     `insertIntoEdge` below, for the same reason. Minting it *inside* the
     `setNodes` updater (the previous shape) works fine standalone, but a
     nested `setEdges` call inside that updater does not: under StrictMode's
     double-invoked updaters, the second pass mints a fresh id off the same
     `existingIds` while the first pass's edge — already queued — still points
     at the id the first pass minted. Both `setEdges` calls are honoured, only
     the second `setNodes` result is kept, so the edge is left pointing at a
     node that no longer exists. One mint, two pure updaters, one commit. */
  const appendAfter = useCallback(
    (anchor: CanvasNode, manifest: NodeManifest) => {
      const position = { x: anchor.position.x + NODE_SLOT_W, y: anchor.position.y };
      const canChain =
        (anchor.data.manifest?.outputs ?? []).some((port) => port.name === 'main') &&
        manifest.inputs.some((port) => port.name === 'main');
      const instance = newNodeInstance(manifest, position, new Set(nodes.map((node) => node.id)));
      /* Laid out beside the anchor in *stored* space, so it has to be pushed
         aside by whatever pushes the anchor aside — otherwise a `+` pressed
         while a frame is open puts the new step beside where the anchor is
         kept rather than beside where it is seen, which on a wide frame means
         inside the frame. */
      inheritMembership(frameMembers.current, anchor.id, instance.id);
      setNodes((current) => [
        ...current.map((node) => (node.selected ? { ...node, selected: false } : node)),
        {
          id: instance.id,
          type: 'tamtree' as const,
          position,
          // The new step is what you want to configure next.
          selected: true,
          data: { instance, manifest, runStatus: 'idle' as const },
        },
      ]);
      if (canChain) {
        const connection = {
          from_node: anchor.id,
          from_port: 'main',
          to_node: instance.id,
          to_port: 'main',
        };
        setEdges((current) => [
          ...current,
          {
            id: edgeId(connection),
            type: 'data' as const,
            source: anchor.id,
            sourceHandle: 'out-main',
            target: instance.id,
            targetHandle: 'in-main',
          },
        ]);
        shapeSearchFeedingModel(anchor.id, manifest);
      }
      pendingCommit.current = true;
    },
    [nodes, setNodes, setEdges, shapeSearchFeedingModel],
  );

  /* The picked step for a port dropped on empty canvas: placed where the drag
     ended, connected from that port, one undo entry (`drop-connect.ts`). */
  const dropStep = useCallback(
    (drop: PortDrop, manifest: NodeManifest) => {
      setPortDropTarget(null);
      if (frozen) return; // soft freeze (§20.3)
      const instance = newNodeInstance(manifest, drop.position, new Set(nodes.map((node) => node.id)));
      inheritMembership(frameMembers.current, drop.source, instance.id);
      setNodes((current) => [
        ...current.map((node) => (node.selected ? { ...node, selected: false } : node)),
        {
          id: instance.id,
          type: 'tamtree' as const,
          position: drop.position,
          selected: true,
          data: { instance, manifest, runStatus: 'idle' as const },
        },
      ]);
      if (!dropEligibility(manifest)) {
        const edge = dropEdge(drop, instance.id);
        setEdges((current) => [
          ...current,
          {
            ...edge,
            id: edgeId({
              from_node: drop.source,
              from_port: drop.sourcePort,
              to_node: instance.id,
              to_port: 'main',
            }),
            type: 'data' as const,
          },
        ]);
        shapeSearchFeedingModel(drop.source, manifest);
      }
      pendingCommit.current = true;
    },
    [frozen, nodes, setNodes, setEdges, shapeSearchFeedingModel],
  );

  /* Splice a step into an existing connection, as **one** undo entry.
     `edge-insert.ts` owns every decision; this owns the state.

     The node id is minted here, before either updater runs, and passed to
     both. `addNode` mints its id *inside* a `setNodes` updater and never gives
     it back, which is fine when nothing else needs it — but the edges cannot
     be built without it, and reading it back out of a state update is exactly
     the race that would split the splice into two history entries (or wire the
     second half to a stale id). One mint, two pure updaters, one commit.

     Both `setNodes` and `setEdges` fire in the same event handler, so React
     batches them into a single render and the effect that emits the draft sees
     the finished graph — which is what makes the coalesced `pendingCommit`
     produce exactly one snapshot. */
  const insertIntoEdge = useCallback(
    (target: EdgeInsertTarget, manifest: NodeManifest) => {
      if (frozen) return; // soft freeze (§20.3)
      const from = nodes.find((node) => node.id === target.source);
      const to = nodes.find((node) => node.id === target.target);
      if (!from || !to) return;
      const ports = insertPorts(manifest);
      if (!ports.in) return; // the picker disables these; belt and braces

      const { position, shift } = insertLayout(from.position, to.position);
      const instance = newNodeInstance(manifest, position, new Set(nodes.map((node) => node.id)));
      /* A tight pair has no room for a third tile, so the downstream half of
         the flow slides right. `stopAt` the source so a loop back to it moves
         nothing. */
      const moving =
        shift > 0 ? downstreamOf(target.target, edges, new Set([target.source])) : new Set<string>();

      setNodes((current) => [
        ...current.map((node) => ({
          ...node,
          ...(node.selected ? { selected: false } : {}),
          ...(moving.has(node.id)
            ? { position: { x: node.position.x + shift, y: node.position.y } }
            : {}),
        })),
        {
          id: instance.id,
          type: 'tamtree' as const,
          position,
          // The step you just inserted is the one you configure next.
          selected: true,
          data: { instance, manifest, runStatus: 'idle' as const, entering: true },
        },
      ]);
      setEdges((current) => spliceEdges(current, target, instance.id, ports));
      // 5.7: either half of the splice may be a search feeding a model.
      shapeSearchFeedingModel(from.id, manifest);
      if (ports.out) shapeSearchFeedingModel(instance.id, target.target);
      pendingCommit.current = true;

      /* No `main` output — an If, a Switch, an Approval. The old connection is
         gone and we refuse to guess which branch replaces it, so say so:
         a silently orphaned step is the failure mode this prompt exists to
         prevent. */
      setInsertHint(
        ports.out
          ? null
          : { nodeId: instance.id, targetId: target.target, name: manifest.display_name },
      );
    },
    [frozen, nodes, edges, setNodes, setEdges, shapeSearchFeedingModel],
  );

  /* Pan to a step and select it — ⌘K's "go to step". The framing is the Focus
     control's, so the button, the command and the framing the panel does on
     open are one behaviour with three doors. */
  const jumpToNode = useCallback(
    (nodeId: string) => {
      /* `openNodePanel`, not a bare select: "go to step" is a request to work on
         that step, and the framing below is written on the assumption that the
         panel opens (`lastMove.current.open`). A plain selection used to open it
         as a side effect; now nothing does but this call. */
      openNodePanel(nodeId);
      /* Claim the panel's own framing for this selection before it can happen —
         two pans for one command is one too many — but capture the viewport it
         would have captured, so closing the panel still returns to the canvas
         this command jumped away from. `fitView` is right here where it is
         wrong above: nothing is resizing, so the width it measures is the
         width it gets. */
      beforePanel.current ??= getViewport();
      lastMove.current = { id: nodeId, open: true };
      void fitView({ nodes: [{ id: nodeId }], ...FOCUS_VIEW_OPTIONS });
    },
    [openNodePanel, fitView, getViewport],
  );

  /* E3 — Follow run.

     The state is here rather than in `CanvasFurniture` for one reason: turning
     it *off* is the important half, and only the canvas hears the gesture that
     does it. React Flow reports a user pan or zoom through `onMoveStart` with
     the source event attached, and its own programmatic transitions — every
     `fitView` in this file, including the one following does — report `null`.
     That is the whole test: a canvas that yanks itself back under the cursor is
     worse than one that never moved, and the moment someone drags the graph
     they have said where they want to be looking. */
  const [followRun, setFollowRun] = useState(true);

  /* The step to keep framed: the graph's verdict, not the stream's, so it is
     the same "running" the tile is drawing. At most one step runs at a time
     today; if that ever stops being true, following the first is still a
     defensible answer and following none is not. */
  const runningId = useMemo(
    () => canvasNodeIds.find((id) => runGraphState.nodes[id] === 'running') ?? null,
    [canvasNodeIds, runGraphState],
  );

  /* …but only while a run is in flight. Panning around a canvas is what
     building one *is*, and a rule that switched follow off on any pan would
     leave it off for the run you press Run for ten minutes later, silently,
     having never once moved the viewport on you.

     In flight, not "a step is running this instant": a run spends real time
     between steps — waiting on a timer, on a queue, on an approval — and a pan
     in one of those gaps means exactly what a pan mid-step means. Tying it to
     the frontier would make the rule fire or not depending on where the run
     happened to be when the hand moved. */
  const runInFlight = pinnedInFlight;
  const inFlightRef = useRef(runInFlight);
  inFlightRef.current = runInFlight;
  const onMoveStart = useCallback<OnMoveStart>((event) => {
    if (event && inFlightRef.current) setFollowRun(false);
  }, []);

  /* E3 — ⚑. The drawer answers "what failed" and the canvas answers "where",
     so this fires both: the tree focuses the row that actually threw (which may
     be inside a sub-flow, where the canvas has nothing to select) and the canvas
     pans to the outermost tile standing in for it. A collapsed drawer opens on
     the way — jumping to a failure and hiding the one surface that can describe
     it would answer half the question. */
  const jumpToFailure = useCallback(() => {
    const stepId = runTree.revealFailure();
    if (runDrawer.mode === 'collapsed') runDrawer.setMode('docked');
    if (stepId) jumpToNode(stepId);
  }, [runTree, runDrawer, jumpToNode]);

  /* Bucket 4's loop-ramp hint: how many items the step that threw was working
     through, read off that node's own error bag — the run record says which
     node failed, never how much it was carrying. A run from before the field
     has none, which must read as "no hint" rather than as "zero items", so the
     guard is `Number.isFinite` on a value that is `NaN` when absent. */
  const itemsLostToFailure = useMemo(() => {
    const count = Number(runTree.failure?.error?.input_items);
    return Number.isFinite(count) ? count : undefined;
  }, [runTree.failure]);

  /* A3/A4 — the parked run's two moves.

     `showApproval` is what the header button does: open the drawer if it is
     folded away and put the keyboard on the banner, so the decision is one
     click and no hunting. It is a jump-to, never a second copy of the control —
     there is exactly one thing on this screen that can approve or reject.

     `focusGateStep` is the banner's own "show me the step": selecting the tile
     is enough for both surfaces, because the tree already follows the canvas
     selection (`useRunTree`'s A5 effect). The gate's node is always a top-level
     node of the open flow — the engine refuses to park inside a sub-flow or a
     loop body — so this mapping never misses. */
  const approvalRef = useRef<HTMLDivElement | null>(null);
  const showApproval = useCallback(() => {
    if (runDrawer.mode === 'collapsed') runDrawer.setMode('docked');
    requestAnimationFrame(() => approvalRef.current?.focus());
  }, [runDrawer]);
  const focusGateStep = useCallback(() => {
    if (pendingGate) jumpToNode(pendingGate.nodeId);
  }, [pendingGate, jumpToNode]);

  /* Answering a gate moves three things at once: the run's status, its rows
     (the downstream steps start existing) and the trace frame the banner is
     read from. The tree is driven by the second. */
  const onGateAnswered = useCallback(() => {
    if (!pinnedRunId) return;
    void queryClient.invalidateQueries({ queryKey: ['run', pinnedRunId] });
    void queryClient.invalidateQueries({ queryKey: ['run-steps', pinnedRunId] });
    void queryClient.invalidateQueries({ queryKey: ['run-events', pinnedRunId] });
  }, [queryClient, pinnedRunId]);

  /* What ⌘K can do right now. Built here because only the canvas knows: a crew
     has no test run, a run already in flight can't start another, and the list
     of steps is the graph. `disabledReason` rather than omission wherever the
     command *exists* but can't fire — "why isn't Run here?" has to have an
     answer, and a list that changes length as you work is one you stop
     trusting. */
  const commands = useMemo<Command[]>(() => {
    const actions: Command[] = [
      {
        id: 'add-step',
        group: 'Actions',
        label: isCrew ? 'Add to your crew' : 'Add a step',
        hint: 'browse the library',
        run: () => openAddCatalogue(),
      },
    ];
    if (onTestRun) {
      actions.push({
        id: 'test-run',
        group: 'Actions',
        label: 'Plan run',
        disabledReason: runPending ? 'a run is already in flight' : null,
        run: onTestRun,
      });
    }
    actions.push(
      {
        id: 'fit-view',
        group: 'Actions',
        label: 'Fit the whole workflow on screen',
        run: () => void fitView({ padding: 0.18, maxZoom: 1, duration: 200 }),
      },
      {
        id: 'toggle-minimap',
        group: 'Actions',
        label: showMiniMap ? 'Hide the minimap' : 'Show the minimap',
        run: () => setShowMiniMap((value) => !value),
      },
      {
        id: 'toggle-dock',
        group: 'Actions',
        label: dockOpen ? 'Hide the panel' : 'Show the panel',
        hint: '⌘\\',
        run: toggleDock,
      },
    );
    /* T4.7: the palette is where a keystroke people have not learned yet is
       discoverable. Absent rather than disabled for a caller with no focus mode
       to toggle — it is not a thing that editor can do. */
    if (onToggleFocusMode) {
      actions.push({
        id: 'toggle-focus',
        group: 'Actions',
        label: focusMode ? 'Show the editor chrome' : 'Focus mode — hide the chrome',
        hint: '⌘.',
        run: onToggleFocusMode,
      });
    }
    const steps: Command[] = nodes.map((node) => ({
      id: `jump-${node.id}`,
      group: 'Steps in this workflow',
      // The id, because that is what the tile's pill says and what expressions
      // reference; the type is the hint, for when you only remember that.
      label: node.data.instance.id,
      hint: node.data.manifest?.display_name ?? node.data.instance.type,
      run: () => jumpToNode(node.id),
    }));
    return [...actions, ...steps];
  }, [
    isCrew,
    openAddCatalogue,
    onTestRun,
    runPending,
    showMiniMap,
    dockOpen,
    toggleDock,
    focusMode,
    onToggleFocusMode,
    nodes,
    fitView,
    jumpToNode,
  ]);

  /* ⌘K is claimed by the editor, and only the editor: this listener exists
     only while the canvas is mounted, so the shortcut cannot leak to any other
     route. Not suppressed inside text inputs — a modified key is not something
     you type, and having to leave a param field before you can reach a command
     is exactly the friction the palette is for. It does stand aside for an
     open dialog, though: stacking a palette on the step picker would be two
     searches at once. */
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== 'k' || !(event.metaKey || event.ctrlKey)) return;
      if (catalogueOpen) return;
      event.preventDefault();
      setPaletteOpen((value) => !value);
    };
    document.addEventListener('keydown', onKeyDown);
    return () => document.removeEventListener('keydown', onKeyDown);
  }, [catalogueOpen]);

  /* T4.3: `/` opens the add-step dialog with the current selection as context —
     the keyboard's own `+`, and the shortcut every canvas tool has trained
     people to expect. Unmodified, so unlike ⌘K it *must* stand aside for text
     input: a slash typed into a param field is a slash, and `isEditableTarget`
     is the same guard undo/redo uses. It also stands aside for an open dialog,
     including this one — reopening the picker from inside its own search box is
     how you lose what you typed. */
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== '/' || event.metaKey || event.ctrlKey || event.altKey) return;
      if (catalogueOpen || paletteOpen) return;
      if (isEditableTarget(event.target)) return;
      if (frozen) return; // soft freeze (§20.3)
      event.preventDefault();
      openAddCatalogue();
    };
    document.addEventListener('keydown', onKeyDown);
    return () => document.removeEventListener('keydown', onKeyDown);
  }, [catalogueOpen, paletteOpen, frozen, openAddCatalogue]);

  /* A1 gives the run view the whole window; **D4** (answered 2026-08-17) decides
     which key does it.

     It shipped as a bare `F`, which — like `/` above and unlike ⌘K — stood
     aside for text input, correctly: an `f` typed into a param field is an `f`.
     What the browser pass found is that selecting a step *autofocuses* the
     inspector's first textarea, so the keyboard route to expand was dead in
     exactly the state you most want it: you have clicked the step you are
     debugging, and now the only way to see its run in full is the mouse.

     ⌘⇧F / Ctrl+⇧F survives text input, so the shortcut works where it is needed.
     Autofocus stays — it is what makes the panel typeable straight after a
     click, and losing that to win a keystroke is the wrong trade. `⇧` is in
     there because ⌘F is Find in every browser.

     E6 owns the vocabulary this now joins (⌘E code workspace, ⌘\ Composer
     rail); until it lands, this is the first member of it. */
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== 'f' && event.key !== 'F') return;
      if (!(event.metaKey || event.ctrlKey) || !event.shiftKey || event.altKey) return;
      if (catalogueOpen || paletteOpen) return;
      event.preventDefault();
      runDrawer.toggleExpand();
    };
    document.addEventListener('keydown', onKeyDown);
    return () => document.removeEventListener('keydown', onKeyDown);
  }, [catalogueOpen, paletteOpen, runDrawer]);

  /* The prompt has done its job the moment the step is wired to anything, and
     it must not outlive the step itself (undo of the splice). Watching the
     graph rather than the click means it clears however the connection was
     made — dragged by hand, undone, or replaced by the composer. */
  useEffect(() => {
    if (!insertHint) return;
    const gone = !nodes.some((node) => node.id === insertHint.nodeId);
    if (gone || edges.some((edge) => edge.source === insertHint.nodeId)) setInsertHint(null);
  }, [nodes, edges, insertHint]);

  /* Click-to-add: **append after the selection**. Building a flow is a
     sequence of "and then…", so a click on a library tile means "next" far
     more often than it means "somewhere on the canvas, unattached". Placing it
     one slot to the right of the selected step and wiring main→main saves the
     drag that otherwise follows every single add.

     With nothing selected there is no "after", so it falls back to a small
     grid near the canvas centre. The grid step is `NODE_SLOT_W`, not the tile
     width: the label pill below a tile is wider than the tile, and two names
     running together is what actually makes a canvas unreadable. (The previous
     26px diagonal stagger was smaller than a tile — untidy with the 190px
     card, and at 72px the second tile covered enough of the first that
     clicking it selected the wrong node.) */

  /* The tile's trailing `+`: append after the step it belongs to, whatever is
     selected. `appendAfter` already does the placement and the main→main wire;
     this only supplies a different anchor. */


  /* The expand-time reflow's two halves (`subflow-reflow.ts`), both refs for the
     same reason `frameOrigins` is one: they are inputs to a derivation, never
     something the UI reads directly, and making either state would re-render the
     canvas on the very render that filled it in.

     `frameMembers` is which nodes each open frame pushes aside, pinned when the
     frame expands. `reflowOffsets` is the shift that falls out of it, republished
     every render so the change handler below can invert it without taking the
     offsets as a dependency — it must not be rebuilt on every frame of a drag. */
  const frameMembers = useRef(new Map<string, ReflowMembership>());
  const reflowOffsets = useRef<ReadonlyMap<string, ReflowPoint>>(new Map());

  /* Divert React Flow node changes: real-node changes flow to `useNodesState`,
     while a synthetic member node's measured dimensions are captured into the
     side map (member-dims.ts) and every other synthetic change is dropped (the
     member node isn't in `nodes` state, so applying it there would be a no-op;
     position/selection are owned elsewhere). This is what keeps member nodes
     visible — see the memberDims comment above. */
  const handleNodesChange = useCallback(
    (changes: Parameters<typeof onNodesChange>[0]) => {
      const {
        realChanges,
        memberDims: measured,
        projectedSelection,
        memberMoves,
        subflowChanges,
      } = partitionCanvasChanges(changes);
      /* A child's steps are edited in place now, so their changes land in that
         child's own document rather than on the floor.

         **A drag in flight does not go to the registry.** Writing every
         intermediate position there rebuilds the whole projection on every
         mouse move, which hands React Flow a fresh object for all forty of a
         child's nodes mid-gesture and resets its drag baseline underneath the
         cursor — measured in a browser, where a 900-unit drag delivered 36.
         So an in-flight position goes to a cheap side map applied at display
         time, exactly as `memberDims` does for measured dimensions, and the
         document is written once when the drag stops. That is also the commit
         granularity the parent's own drags use: one history entry per drag. */
      const settled = new Map<string, typeof changes>();
      let live: Record<string, { x: number; y: number }> | null = null;
      for (const [stepId, forStep] of subflowChanges) {
        const keep: typeof changes = [];
        for (const change of forStep) {
          if (change.type === 'position' && change.dragging && change.position) {
            live ??= {};
            live[subflowNodeId(stepId, change.id)] = change.position;
            continue;
          }
          keep.push(change);
        }
        if (keep.length > 0) settled.set(stepId, keep);
      }
      if (live) setLiveChildPositions((current) => ({ ...current, ...live }));

      if (settled.size > 0) {
        /* One registry update for the whole batch: React Flow emits a change
           per node, and a drag of three steps must not be three renders. */
        setDocRegistry((registry) => {
          let next = registry;
          for (const [stepId, forStep] of settled) {
            const held = frameOrigins.current.get(stepId);
            if (!held) continue; // no open frame — nothing to convert against
            const doc = next.get(held.childId);
            if (!doc) continue;
            const edited = applyChildChanges(doc.definition, forStep, held.origin);
            if (edited !== doc.definition) next = withDocEdit(next, held.childId, edited);
          }
          return next;
        });
        /* The settled positions are in the document now, so the overlay must go
           — leaving it would pin the node to where the drag ended even after an
           undo moved the document back. */
        setLiveChildPositions((current) => {
          if (Object.keys(current).length === 0) return current;
          const next = { ...current };
          let dropped = false;
          for (const [stepId, forStep] of settled) {
            for (const change of forStep) {
              const id = 'id' in change ? subflowNodeId(stepId, change.id) : null;
              if (id && id in next) {
                delete next[id];
                dropped = true;
              }
            }
          }
          return dropped ? next : current;
        });
      }
      if (Object.keys(measured).length > 0) {
        setMemberDims((prev) => mergeMemberDims(prev, measured));
      }
      /* CF5: a dragged member goes to the crew layout, which is where its
         position lives. Every frame moves the state so the tile follows the
         cursor; only the frame that ends the gesture (`dragging === false`) is
         written to storage — the same one-gesture/one-commit granularity a
         child's drag uses above. Without a lead there is nothing to measure the
         offset from, and there is also no member on screen to have dragged. */
      const lead = crewLeadRef.current;
      if (lead && memberMoves.length > 0) {
        for (const move of memberMoves) {
          placeMember(move.id, lead.data.instance.position, move.position, !move.dragging);
        }
      }
      /* Owning projected selection here is what lets a member or a child's step
         be selected at all: their `selected` flags are stamped from `selectedId`
         / `selectedIds` below, so if these changes were dropped the flags could
         never turn true and `onSelectionChange` — which reads them back — could
         never fire.

         **Folded over the current selection, not assigned from the last change.**
         React Flow reports a plain click as a batch — `select:false` on what was
         selected, `select:true` on what now is — and a fold is the only shape
         that honours both halves. Assigning from the last change alone kept the
         deselected node in `selectedIds`, which stamped it selected again on the
         next render: inside a frame, clicking through a child's steps piled them
         up instead of moving between them, and clicking the empty pane let go of
         nothing. */
      if (projectedSelection.length > 0) {
        setSelectedIds((current) => {
          const next = current.filter(
            (id) => !projectedSelection.some((change) => change.id === id),
          );
          for (const change of projectedSelection) if (change.selected) next.push(change.id);
          /* Same array when nothing moved, so a re-click on the step already
             selected does not re-render the whole canvas. */
          return next.length === current.length && next.every((id, i) => id === current[i])
            ? current
            : next;
        });
        setSelectedId((current) => {
          let next = current;
          for (const change of projectedSelection) {
            if (change.selected) next = change.id;
            else if (next === change.id) next = null;
          }
          return next;
        });
      }
      /* Undo the reflow before anything is stored. React Flow reports the
         position it drew — stored + offset — and writing that back would move
         the node for real, invisibly, only showing up as a jump once the frame
         collapsed. The exact inverse of what `displayNodes` applied, which is
         why both live in `subflow-reflow.ts` side by side. */
      if (realChanges.length > 0) {
        const offsets = reflowOffsets.current;
        onNodesChange(
          offsets.size === 0
            ? realChanges
            : realChanges.map((change) => {
                if (change.type !== 'position' || !change.position) return change;
                const offset = offsetOf(offsets, change.id);
                if (offset.x === 0 && offset.y === 0) return change;
                return { ...change, position: toStored(change.position, offset) };
              }),
        );
      }
    },
    [onNodesChange, placeMember],
  );

  /* Track selection for the inspector; React Flow reports the full selection,
     we edit one node at a time so take the first. The whole set is kept
     alongside it for T3.1 — "Move into a loop" acts on a run of steps, and it
     is the only thing on this canvas that reads more than one selected node. */
  const onSelectionChange = useCallback(({ nodes: sel }: { nodes: { id: string }[] }) => {
    setSelectedId(sel[0]?.id ?? null);
    setSelectedIds(sel.map((node) => node.id));
  }, []);


  /* T2.9: which child-flow steps are expanded into a frame. Component state,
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

  /* The child coordinate pinned to each open frame's top-left, for as long as
     that frame is open (`subflow-projection.ts` explains why it cannot be
     derived per render once the contents are draggable). Captured lazily rather
     than in `toggleExpanded`, because at the moment a step expands its child has
     not been fetched yet — there is nothing to take a minimum of. The first
     projection captures it; every projection after that is handed it back.

     A ref, not state: it is an input to the projection, never something the UI
     reads, and making it state would re-render the canvas on the very render
     that filled it in. The child id rides along so that repointing a step at a
     different flow while it is open recaptures instead of framing the new child
     against the old one's origin. */
  const frameOrigins = useRef(new Map<string, { childId: string; origin: FrameOrigin }>());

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

  /* The flows already open above this one, so a child that reaches back to any
     of them is refused rather than recursing. The flow being expanded counts:
     a step that runs its own flow is the shortest cycle there is. */
  const ancestors = useMemo(
    () => new Set([flowId, ...(trail ?? []).map((step) => step.flowId)]),
    [flowId, trail],
  );

  /* One query per expanded child, on the *same* key the editor uses — so
     expanding warms the cache that drilling in then reads, and the child
     editor paints from it without a spinner. */
  const expandedChildren = useMemo(
    () =>
      nodes
        .filter((node) => expandedSteps.has(node.id) && isChildFlowStep(node.data.instance.type))
        .map((node) => ({
          stepId: node.id,
          childId: childFlowId(node.data.instance.type, node.data.instance.params),
        }))
        .filter((entry): entry is { stepId: string; childId: string } => Boolean(entry.childId)),
    [nodes, expandedSteps],
  );

  /* `combine` rather than the raw result array, and this is load-bearing:
     `useQueries` hands back a fresh array of fresh result objects on every
     render, so a memo depending on it never settles — the projection would be
     rebuilt each pass, every node would get a new identity, and React Flow
     would re-render forever. Combining down to just the data lets React
     Query's structural sharing keep the reference stable while nothing has
     actually changed. */
  const childFlows = useQueries({
    queries: expandedChildren.map((entry) => ({
      queryKey: ['flow', entry.childId],
      queryFn: () => getFlow(entry.childId),
      /* C4: an open frame keeps up with who holds the child's edit lock — the
         renewal cadence. The registry keeps this canvas's draft regardless. */
      refetchInterval: 20_000,
    })),
    combine: (results) => results.map((result) => result.data),
  });

  /* Every document the canvas is editing: the parent, plus each open child.
     Derived from the same queries the projection reads, so there is one fetch
     per child and one place that decides which documents exist.

     Phase 4 builds it and stops there — projected nodes are still inert, so
     nothing routes into it yet and nothing reads a child's draft back out. It
     is here now because a registry that appears at the same moment editing does
     is a registry whose reference-stability bugs are indistinguishable from
     drag bugs. `canvas-docs.ts` explains why that stability is load-bearing.

     A ref rather than state for the same reason: in this phase nothing renders
     from it, so making it state would re-render the canvas for a value nobody
     is reading. Phase 5 promotes it when the panel and the projection start
     reading child drafts out of it. */
  const [docRegistry, setDocRegistry] = useState<DocRegistry>(EMPTY_REGISTRY);
  /* A mirror for the callbacks that need the *current* registry without being
     re-created every time a child is edited. `historySnapshot` is the reason:
     it is a dependency of half a dozen commit sites, and rebuilding those on
     every keystroke inside a child would churn the whole canvas. */
  const docRegistryRef = useRef(docRegistry);
  docRegistryRef.current = docRegistry;

  /* The projected child nodes, mirrored for the callbacks defined above the
     projection itself — `portType` is the one that needs them, and threading
     the memo up there would mean moving half this component. */
  const subflowNodesRef = useRef<CanvasNode[]>([]);

  /* Where a child's step is *right now*, while it is being dragged. The
     document is the source of truth and this is a lens over it for the length
     of one gesture — the same shape `memberDims` uses, and for the same reason:
     a value React Flow produces per frame that must not rebuild the projection
     to be seen. Empty except during a drag. */
  const [liveChildPositions, setLiveChildPositions] = useState<
    Record<string, { x: number; y: number }>
  >({});
  const docSources = useMemo(
    () => [
      { flowId, definition, open: true },
      ...expandedChildren.map((entry, index) => {
        const lock = childFlows[index]?.edit_lock;
        return {
          flowId: entry.childId,
          definition: childFlows[index]?.definition,
          open: true,
          /* Someone else's live lock: this frame is theirs to edit for now. */
          lockedBy:
            lock && !lock.held && !lock.stale && lock.holder ? lock.holder.name || 'Someone' : null,
        };
      }),
    ],
    [flowId, definition, expandedChildren, childFlows],
  );
  useEffect(() => {
    /* `buildRegistry` returns the *previous* registry unchanged when nothing
       moved, so this settles immediately rather than looping: React bails out
       of a state update that returns the same reference. That property is the
       reason the registry is built by a pure function rather than assembled
       here. */
    setDocRegistry((previous) => buildRegistry(docSources, previous));
  }, [docSources]);

  /* D2's outbound half: whatever the server does not have yet, reported up to
     the page that can save it. The parent is excluded — its draft travels the
     ordinary `onDefinitionChange` channel and always has.

     Fired from an effect on the registry rather than at each edit site, so the
     six mutation paths that can dirty a child do not each have to remember to
     announce it. */
  /* Names, remembered rather than looked up: a dirty child survives its frame
     collapsing, and once collapsed its query is gone. A refusal still has to be
     able to say which flow it was about. */
  const childNames = useRef(new Map<string, string>());
  for (const child of childFlows) {
    if (child?.id && child.name) childNames.current.set(child.id, child.name);
  }
  useEffect(() => {
    if (!onChildDraftsChange) return;
    onChildDraftsChange(
      dirtyDocs(docRegistry)
        .filter((doc) => doc.flowId !== flowId)
        .map((doc) => ({
          flowId: doc.flowId,
          name: childNames.current.get(doc.flowId) ?? 'this sub-workflow',
          definition: doc.definition,
        })),
    );
  }, [docRegistry, flowId, onChildDraftsChange]);

  /* And the inbound half: the page reports which children actually reached the
     server, and their dirty flags clear. Only those — a partial failure has to
     leave the rest marked, or the author is told work is safe that is not. */
  const lastSavedChildren = useRef(savedChildren?.nonce ?? 0);
  useEffect(() => {
    if (!savedChildren || savedChildren.nonce === lastSavedChildren.current) return;
    lastSavedChildren.current = savedChildren.nonce;
    setDocRegistry((registry) => markSaved(registry, savedChildren.ids));
  }, [savedChildren]);

  /** A child's live draft — the registry's copy, which carries edits made in
   *  this canvas, falling back to what the query returned while the registry is
   *  still catching up on the first render after a child loads. */
  const childDraft = useCallback(
    (childId: string, fetched: FlowDefinition | null | undefined) =>
      docRegistry.get(childId)?.definition ?? fetched ?? null,
    [docRegistry],
  );

  /* The projection, and what each frame's header should say. Refusals are kept
     rather than dropped: a step that cannot expand has to say why, or the
     affordance just looks broken. */
  const subflowGraph = useMemo(() => {
    const frames = new Map<
      string,
      | {
          kind: 'expanded';
          width: number;
          height: number;
          childFlowId: string;
          childName: string;
          steps: number;
          unpublishedChanges: boolean;
          dirty: boolean;
          lockedBy: string | null;
        }
      | { kind: 'refused'; reason: SubflowRefusal }
    >();
    const projected: DisplayNode[] = [];
    const projectedEdges: Edge[] = [];

    expandedChildren.forEach((entry, index) => {
      const child = childFlows[index];
      if (!child) return; // still loading, or a child that is gone
      /* The registry's draft, not the fetched one: edits made inside this frame
         live in the registry, and projecting the server's copy would paint them
         away on the next render. */
      const draft = childDraft(entry.childId, child.definition);
      if (!draft) return;
      /* Set-if-absent, and idempotent: computing the same minimum twice gives
         the same answer, so a StrictMode double render is harmless. */
      const held = frameOrigins.current.get(entry.stepId);
      const origin =
        held && held.childId === entry.childId
          ? held.origin
          : frameOriginFor(draft);
      frameOrigins.current.set(entry.stepId, { childId: entry.childId, origin });

      const projection = projectSubflow({
        stepId: entry.stepId,
        childFlowId: entry.childId,
        child: draft,
        manifests,
        ancestors,
        origin,
      });
      if (projection.kind === 'refused') {
        frames.set(entry.stepId, projection);
        return;
      }
      frames.set(entry.stepId, {
        kind: 'expanded',
        width: projection.width,
        height: projection.height,
        childFlowId: entry.childId,
        childName: child.name,
        steps: draft.nodes?.length ?? 0,
        /* The preview is the child's draft; a run would use its published
           version. Worth saying out loud on the frame. */
        unpublishedChanges: child.published_version === 0,
        /* D2: edited here and not yet sent to the server. Distinct from
           `unpublishedChanges`, which is about the *server's* draft being ahead
           of its published version — this one is about the browser being ahead
           of the server. */
        dirty: docRegistry.get(entry.childId)?.dirty ?? false,
        lockedBy: docRegistry.get(entry.childId)?.lockedBy ?? null,
      });
      projected.push(...(projection.nodes as DisplayNode[]));
      projectedEdges.push(...projection.edges);
    });

    subflowNodesRef.current = projected as CanvasNode[];
    return { frames, nodes: projected, edges: projectedEdges };
  }, [expandedChildren, childFlows, childDraft, docRegistry, manifests, ancestors]);

  /**
   * The display-only shift each of the parent's nodes carries so that an open
   * frame has room to be open (`subflow-reflow.ts`).
   *
   * Membership is captured here, set-if-absent, exactly as `subflowGraph`
   * captures each frame's origin and for the same reason — this is the render on
   * which the frame first exists, so `nodes` still holds the layout as it was
   * before anything made way. Entries for frames that have closed are pruned in
   * the same pass, which is what makes re-expanding measure afresh.
   *
   * Depends on `nodes`, so it re-runs on every frame of a drag. That is the
   * point: the *amount* is read off the frame's live size, so adding a step
   * inside a child widens the frame and its neighbours move in the same frame.
   * Only the membership is frozen.
   */
  const nodeOffsets = useMemo(() => {
    const members = frameMembers.current;
    for (const stepId of members.keys()) {
      if (subflowGraph.frames.get(stepId)?.kind !== 'expanded') members.delete(stepId);
    }
    const extents = new Map<string, { width: number; height: number }>();
    for (const [stepId, frame] of subflowGraph.frames) {
      if (frame.kind !== 'expanded') continue;
      /* A frame that is shutting is already reported at a tile's size, so the
         neighbours start travelling back on the same tick its box starts
         shrinking. Waiting for the unmount is what made the two halves of a
         collapse happen at different times. */
      extents.set(
        stepId,
        collapsing.has(stepId) ? { width: TILE_SIZE, height: TILE_SIZE } : frame,
      );
      if (!members.has(stepId)) members.set(stepId, frameMembership(stepId, nodes));
    }
    const offsets = computeReflowOffsets(extents, members);
    /* Republished for `handleNodesChange`, which inverts it and cannot depend on
       it — see the ref's own comment. */
    reflowOffsets.current = offsets;
    return offsets;
  }, [subflowGraph, nodes, collapsing]);

  /** Add a step to the child `stepId`'s frame, at a point in flow coordinates,
   *  optionally wired after one of that child's own steps. */
  const addStepInFrame = useCallback(
    (
      stepId: string,
      manifest: NodeManifest,
      point: { x: number; y: number },
      after?: string,
    ) => {
      const held = frameOrigins.current.get(stepId);
      const node = nodes.find((candidate) => candidate.id === stepId);
      if (!held || !node) return;
      /* Flow coordinates → the frame's own space → the child's stored space.
         Three subtractions rather than one: the reflow's offset and the frame's
         position are both the parent's business, the origin is the child's.
         `point` is where the frame is *drawn*, because both callers work from
         what is on screen — a pointer for the drop, a projected node's own box
         for the `+`. */
      const frameOrigin = toDisplay(node.position, offsetOf(nodeOffsets, stepId));
      const relative = { x: point.x - frameOrigin.x, y: point.y - frameOrigin.y };
      const position = childPositionFor(relative, held.origin);
      editChildDoc(stepId, (child) => {
        const { definition, instance } = addStepToChild(child, manifest, position);
        if (!after) return definition;
        /* Wired onto the anchor's `main`, and only when both ends have one —
           the same rule the parent's own append follows. */
        const anchorInstance = (child.nodes ?? []).find((candidate) => candidate.id === after);
        const anchorManifest = anchorInstance ? manifests.get(anchorInstance.type) : undefined;
        const canChain =
          (anchorManifest?.outputs ?? []).some((port) => port.name === 'main') &&
          manifest.inputs.some((port) => port.name === 'main');
        if (!canChain) return definition;
        return connectInChild(definition, {
          fromNode: after,
          fromHandle: 'out-main',
          toNode: instance.id,
          toHandle: 'in-main',
        });
      });
    },
    [nodes, nodeOffsets, manifests, editChildDoc],
  );

  /* The three ways a step is added. All three now have to answer *which
     document*, so they sit below the frame hit-test rather than above it. */
  const onPaletteAdd = useCallback(
    (manifest: NodeManifest) => {
      if (frozen) return;
      /* A selection inside a frame anchors there: "add a step" while a child's
         step is selected means add it to that child, next to what you are
         looking at. */
      if (selectedId) {
        const projected = parseSubflowNodeId(selectedId);
        if (projected) {
          addAfterStep(selectedId, manifest);
          return;
        }
      }
      const anchor = nodes.find((node) => node.id === selectedId);
      if (anchor) {
        appendAfter(anchor, manifest);
        return;
      }
      const bounds = wrapper.current?.getBoundingClientRect();
      const screen = bounds
        ? { x: bounds.x + bounds.width / 2, y: bounds.y + bounds.height / 2 }
        : { x: 480, y: 360 };
      const slot = (clickDrops.current = (clickDrops.current + 1) % 8);
      const center = screenToFlowPosition(screen);
      addNode(manifest, {
        x: center.x - DROP_OFFSET.x + (slot % 4) * NODE_SLOT_W,
        // W2.5: 80 is the mock's own row pitch (its last gap is 170, others
        // 180-230) — cosmetic, moves with the tile shrink rather than fighting it.
        y: center.y - DROP_OFFSET.y + Math.floor(slot / 4) * (TILE_SIZE + 80),
      });
    },
    [addNode, appendAfter, frozen, nodes, screenToFlowPosition, selectedId],
  );

  const addAfterStep = useCallback(
    (nodeId: string, manifest: NodeManifest) => {
      if (frozen) return;
      /* The `+` on a step inside a frame appends into *that child*, beside the
         step it was pressed on — the anchor's document decides, never the
         canvas's. */
      const projected = parseSubflowNodeId(nodeId);
      if (projected) {
        /* The projected node carries the step's frame-relative position — the
           projection is where that lives, not the parent's node array. */
        const node = subflowGraph.nodes.find((candidate) => candidate.id === nodeId);
        const frameNode = nodes.find((candidate) => candidate.id === projected.stepId);
        if (node && frameNode) {
          addStepInFrame(
            projected.stepId,
            manifest,
            /* The frame where it is drawn, plus the child step's frame-relative
               box — `addStepInFrame` takes a point on screen and undoes both. */
            (() => {
              const origin = toDisplay(
                frameNode.position,
                offsetOf(nodeOffsets, projected.stepId),
              );
              return {
                x: origin.x + node.position.x + NODE_SLOT_W,
                y: origin.y + node.position.y,
              };
            })(),
            projected.childNodeId,
          );
        }
        setAddAfterId(null);
        return;
      }
      const anchor = nodes.find((node) => node.id === nodeId);
      if (anchor) appendAfter(anchor, manifest);
      setAddAfterId(null);
    },
    [appendAfter, frozen, nodes, nodeOffsets, subflowGraph, addStepInFrame],
  );

  /* CF1.3: a step used to arrive on the canvas by being *dragged* off the
     palette column, and `onDragOver`/`onDrop` were how it landed —
     `application/tamtree-node` carrying the manifest name. The pipeline lost
     its rail in T4.3 and the crew lost its column here, so nothing produces
     that drag type any more and both handlers are gone with it. A step is
     added by picking it; where it lands comes from which `+` was pressed
     (`onPaletteAdd`, `addAfterStep`, `insertIntoEdge`), which is the same
     placement the drop was choosing by hand. */

  /* Which flow each open frame is showing, so a `sub:` id can be traced back to
     the document it belongs to. */
  const childIdForStep = useMemo(
    () => new Map(expandedChildren.map((entry) => [entry.stepId, entry.childId])),
    [expandedChildren],
  );

  /**
   * The document the selection belongs to, or null when it is the parent's.
   *
   * Everything the step panel shows has to come from here rather than from the
   * canvas's own definition. `01-architecture.md` §6 calls this out as the
   * silent failure of the whole subproject: a panel fed the *parent's*
   * variables while a child's step is selected looks completely normal and
   * offers the wrong list. There is no error, no empty state, nothing to
   * notice — you just write an expression against a variable that does not
   * exist where it will run.
   */
  const selectedChild = useMemo(() => {
    const context = selectedChildContext(panelId, childIdForStep, docRegistry);
    if (!context) return null;
    const frame = subflowGraph.frames.get(context.stepId);
    /* The frame's header already names the child; the panel borrows the same
       string so the two cannot disagree about which flow you are in. */
    return {
      ...context,
      childName: frame?.kind === 'expanded' ? frame.childName : context.childId,
    };
  }, [panelId, childIdForStep, docRegistry, subflowGraph]);

  const selected = useMemo(() => {
    if (!panelId) return null;
    const own = nodes.find((node) => node.id === panelId);
    if (own) return own;
    /* A step inside an open frame is not in the parent's array at all (IC1) —
       its node exists only in the projection. Falling through to it here is
       what lets one panel serve both documents. */
    return (subflowGraph.nodes.find((node) => node.id === panelId) as CanvasNode) ?? null;
  }, [nodes, panelId, subflowGraph]);

  /* test-case-configuration K9: a step the picked test case keeps its own
     settings for says so, and where to edit them — the Evals page. The panel
     itself always edits the workflow (evals-only test data). */
  const caseConfig = useCaseStepConfig(flowId, !frozen);
  const caseScope: CaseScope | undefined =
    caseConfig.testCase && panelId && selected
      ? { kept: caseConfig.keeps(panelId), editHref: caseEditHref(caseConfig.testCase) }
      : undefined;
  const caseBand =
    caseConfig.testCase && panelId && selected && caseConfig.keeps(panelId) ? (
      <CaseScopeBand
        caseName={caseConfig.testCase.name || 'Test case'}
        caseId={caseConfig.testCase.id}
        editHref={caseEditHref(caseConfig.testCase)}
      />
    ) : undefined;
  /* `?run=<id>&mode=edit`: the panel edits the draft, not the run it opened
     from — said on the step itself, where the editing happens. */
  const runDataBand =
    editorRun.mode === 'edit' && pinnedRunId && panelId && selected ? (
      <RunDataBand key={pinnedRunId} runId={pinnedRunId} onViewAsRan={() => editorRun.setMode('view')} />
    ) : undefined;

  /* Bring a newly expanded frame into view, framed from the projection's own
     geometry rather than from the DOM.

     It was `fitView({ nodes: [{ id: stepId }] })`, and that is a race: `fitView`
     reads the node's *measured* box out of React Flow's store, and at the moment
     the projection first exists the store can still be holding the collapsed
     tile's 60×60. When it does, the fit frames a tile, clamps at `maxZoom` and
     leaves the frame hanging off the screen — caught in a browser, where a
     40-step child opened at zoom ~0.98 and overflowed the canvas by 500px, then
     passed on the next run. Intermittent, and invisible to any test that only
     checks the frame appeared.

     Nothing needs measuring: the projection computed the frame's size and the
     step already carries its position, so the bounds are known exactly and
     known *now*. `getViewportForBounds` is React Flow's own fit arithmetic —
     the same escape the panel-focus framing above takes, for the same reason
     ("`fitView` insists on measuring"). `minZoom` comes from the store so this
     can never frame past what the zoom controls could reach. */
  useEffect(() => {
    const stepId = pendingFit.current;
    if (!stepId) return;
    const frame = subflowGraph.frames.get(stepId);
    if (frame?.kind !== 'expanded') return;
    const step = nodes.find((node) => node.id === stepId);
    const el = wrapper.current;
    if (!step || !el) return;
    pendingFit.current = null;
    const box = el.getBoundingClientRect();
    void setViewport(
      getViewportForBounds(
        /* The frame's drawn box. On the render this effect runs, `nodeOffsets`
           has already captured the step's own offset — a second open frame to
           its left shifts this one, and fitting the stored box would leave the
           viewport short by that much. */
        { ...toDisplay(step.position, offsetOf(nodeOffsets, stepId)), width: frame.width, height: frame.height },
        box.width,
        box.height,
        minZoom,
        FRAME_FIT.maxZoom,
        FRAME_FIT.padding,
      ),
      { duration: 200 },
    );
  }, [subflowGraph, nodes, nodeOffsets, setViewport, minZoom]);

  /* Task 2.2: the crew-member projection, derived from the live crew-lead node
     (empty for pipelines / lead-less crews). These synthetic nodes are merged
     ONLY into the React Flow display graph below — never into `nodes` state —
     so `graphToFlow` never sees them and IC1 holds by construction. */
  const memberGraph = useMemo(
    () => crewMemberGraph(definition.flow_type, nodes, crewLayout),
    [definition.flow_type, nodes, crewLayout],
  );
  const displayNodes = useMemo<DisplayNode[]>(() => {
    /* An expanded step becomes the frame: same node, same id, same handles,
       re-typed and sized. Nothing about its edges changes, because they were
       attached to the node and not to the tile. Real nodes stay first in the
       array, which is also React Flow's parent-before-child requirement for
       the projected children appended after them. */
    const withFrames = nodes.map((rawNode): DisplayNode => {
            /* The reflow, and the only place it is applied to a parent's node:
               everything downstream — the frame swap, the proposal marks, the
               projected children that hang off `parentId` — reads the shifted
               position from here. Children need no shift of their own; their
               positions are relative to the frame they sit in, so they travel
               with it (`projectSubflow`). */
            const offset = offsetOf(nodeOffsets, rawNode.id);
            const node: CanvasNode =
              offset.x === 0 && offset.y === 0
                ? rawNode
                : { ...rawNode, position: toDisplay(rawNode.position, offset) };
            const expandable =
              isChildFlowStep(node.data.instance.type) &&
              Boolean(childFlowId(node.data.instance.type, node.data.instance.params));
            const frame = subflowGraph.frames.get(node.id);
            if (!frame || frame.kind !== 'expanded') {
              /* Collapsed, or expanded-but-refused: still a tile, and it still
                 needs the pill that opens it. */
              /* D2: a dirty child that has been *collapsed* is the case this
                 exists for. Its edits are real and on screen nowhere — without
                 a mark on the tile there is no evidence unsaved work exists at
                 all, and the author would reload and lose it. */
              const childId = childFlowId(node.data.instance.type, node.data.instance.params);
              const childDirty = Boolean(childId && docRegistry.get(childId)?.dirty);
              return expandable
                ? {
                    ...node,
                    data: {
                      ...node.data,
                      childDirty,
                      expansion: {
                        expanded: expandedSteps.has(node.id),
                        onToggle: () => toggleExpanded(node.id),
                        refused: frame?.kind === 'refused' ? REFUSAL_TEXT[frame.reason] : undefined,
                      },
                    },
                  }
                : node;
            }
            const closing = collapsing.has(node.id);
            return {
              ...node,
              type: 'subflowGroup',
              /* Down to a tile while it is shutting, so the box travels instead
                 of vanishing. The swap to a real tile happens at the end of
                 that, between two boxes of the same size. */
              width: closing ? TILE_SIZE : frame.width,
              height: closing ? TILE_SIZE : frame.height,
              /* A frame is far bigger than the tile it replaces, so it will
                 overlap whatever sat beside the step. Neighbours are not moved
                 (v1 does no auto-relayout), which means one of the two has to
                 win the overlap — and it has to be the frame, or a neighbour
                 paints over the frame's own header and the collapse button
                 becomes unclickable. */
              zIndex: 1,
              /* The header is the only drag handle, so a finger anywhere else
                 inside the frame pans the canvas instead of moving the step. */
              dragHandle: `.${SUBFLOW_HEADER_CLASS}`,
              data: {
                ...node.data,
                subflow: {
                  childFlowId: frame.childFlowId,
                  childName: frame.childName,
                  steps: frame.steps,
                  unpublishedChanges: frame.unpublishedChanges,
                  dirty: frame.dirty,
                  lockedBy: frame.lockedBy,
                  closing,
                  onCollapse: () => toggleExpanded(node.id),
                },
              },
            } as SubflowGroupNodeType;
          });

    /* B1: what a pending proposal — or the one just applied — says about each
       real tile. Display-only, like the ghosts below: writing a mark that lives
       for one decision into `nodes` state would put it on the path every save
       runs through. */
    const marked =
      proposalView || appliedNodes.size > 0
        ? withFrames.map((node): DisplayNode => {
            const mark =
              proposalView?.nodes.get(node.id) ??
              (appliedNodes.has(node.id) ? ('applied' as const) : undefined);
            /* The cast is the same one the frame swap above needs: TypeScript
               will not distribute a spread across a union of node types, and
               every member of that union carries `data`. */
            return mark ? ({ ...node, data: { ...node.data, proposed: mark } } as DisplayNode) : node;
          })
        : withFrames;

    if (
      memberGraph.nodes.length === 0 &&
      subflowGraph.nodes.length === 0 &&
      ghostGraph.nodes.length === 0
    ) {
      return marked;
    }
    return [
      ...marked,
      /* B2: a ghost is out of `nodes` state, so the effect that dims everything
         a hovered change row does *not* name never reaches it. Same set, applied
         here. */
      ...ghostGraph.nodes.map((node) =>
        changeScope && !changeScope.has(node.id)
          ? { ...node, data: { ...node.data, outOfScope: true } }
          : node,
      ),
      /* Same two flags the member projection needs below, and for the same
         reason: React Flow cannot reconcile state for nodes that are not in
         `useNodesState`. `selected` is the one D1 added — a projected node is
         re-made every render with no flag, so without stamping it the tile
         never lights up, `onSelectionChange` never reports it, and anything
         reading `selectedIds` (⌘-click, the marquee, "Move into a loop")
         behaves as though the child's steps were not selected at all. */
      ...subflowGraph.nodes.map((node) => {
        const dims = memberDims[node.id];
        const live = liveChildPositions[node.id];
        /* Faded out while their frame shuts. They cannot be *unmounted*
           gracefully — no transition survives that — so they are taken to zero
           first and removed once they are already invisible. */
        const parent = parseSubflowNodeId(node.id)?.stepId;
        const closing = parent !== undefined && collapsing.has(parent);
        return {
          ...node,
          selected: selectedIds.includes(node.id) || node.id === selectedId,
          ...(live ? { position: live } : {}),
          ...(dims ? { measured: dims } : {}),
          ...(closing ? { style: { ...node.style, opacity: 0 } } : {}),
        };
      }),
      // Own the flags React Flow can't reconcile for out-of-state synthetic
      // nodes: `selected` from `selectedId`, and `measured` fed back from the
      // ResizeObserver (member-dims) so the node has dimensions and paints.
      ...memberGraph.nodes.map((node) => {
        const dims = memberDims[node.id];
        /* LA2: a member's own issue (`crewAgentLint`). The stamping effect
           only reaches `nodes` state, which a member is never in. */
        const lintMessage = lintByNode.get(node.id);
        /* B4: and the run's verdict on it, which the stamping effect cannot
           reach for the same reason. Absent, it reads idle, as before. */
        const runState = runGraphState.nodes[node.id];
        const shown = {
          ...node,
          selected: node.id === selectedId,
          ...(dims ? { measured: dims } : {}),
        };
        return (lintMessage || runState) && node.type === MEMBER_NODE_TYPE
          ? { ...shown, data: { ...node.data, lintMessage, runState } }
          : shown;
      }),
    ];
  }, [
    nodes,
    nodeOffsets,
    memberGraph,
    selectedId,
    selectedIds,
    memberDims,
    lintByNode,
    runGraphState,
    liveChildPositions,
    subflowGraph,
    docRegistry,
    expandedSteps,
    toggleExpanded,
    proposalView,
    appliedNodes,
    ghostGraph,
    changeScope,
    collapsing,
  ]);
  const displayEdges = useMemo(() => {
    /* One pass over the nodes rather than a `find` per edge end: this memo
       re-runs on every frame of a node drag (it depends on `nodes` for the
       port types), and O(edges × nodes) there is a real cost on a big flow. */
    const manifestById = new Map(nodes.map((node) => [node.id, node.data.manifest]));
    const typeOf = (id: string, handle: string | null | undefined, side: 'inputs' | 'outputs') =>
      manifestById
        .get(id)
        ?.[side].find((port) => port.name === handleName(handle, side === 'inputs' ? 'in-' : 'out-'))
        ?.type;
    /* Which connections land on the same input as another. An edge cannot see
       its siblings, and where it bends and where its chip sits both depend on
       them — see `edge-lanes.ts`. */
    const lanes = convergeLanes(edges);
    const decorated = edges.map((edge) => {
      const { state: runState, count } = runGraphState.edges[edge.id] ?? { state: 'idle' as const };
      const portLabel = edgePortLabel(edge.sourceHandle);
      const lane = lanes.get(edge.id);
      /* Whether a step can be spliced in here. Decided from the *port types*
         at both ends, so an Agent's `ai_model` attachment never offers one —
         there is no "between" in a 1:1 reference. Frozen with the rest of the
         canvas while the composer is mid-turn (§20.3): the graph is about to
         be replaced wholesale. */
      const insertable =
        !frozen &&
        isInsertableEdge(
          typeOf(edge.source, edge.sourceHandle, 'outputs'),
          typeOf(edge.target, edge.targetHandle, 'inputs'),
        );
      const data = edge.data as
        | {
            runState?: string;
            portLabel?: string;
            insertable?: boolean;
            count?: number;
            proposed?: string;
            lane?: { index: number; count: number };
          }
        | undefined;
      /* B1: what a pending proposal would do to this connection, marked on the
         real edge — an edge the proposal removes is still on the canvas until
         Apply, and dashing it red is the only way to say so. */
      const proposed = proposalView?.edges.get(edge.id);
      if (
        data?.runState === runState &&
        data?.portLabel === portLabel &&
        data?.insertable === insertable &&
        data?.count === count &&
        data?.proposed === proposed &&
        data?.lane?.index === lane?.index &&
        data?.lane?.count === lane?.count
      ) {
        return edge;
      }
      return {
        ...edge,
        data: { ...edge.data, runState, portLabel, insertable, count, proposed, lane },
      };
    });
    /* Projected edges (`member:…`, ghost delegate, sub-flow preview) are not in
       `useEdgesState` and ship `selectable: false`, so React Flow never marks
       them selected when their endpoint tile is — which is exactly when the
       lead's delegate lines should go brand, same as a pipeline edge beside a
       chosen step. Stamp it here from `selectedId`, the same flag the member
       tile reads. */
    const highlightIfConnected = (edge: Edge): Edge => {
      if (!selectedId || (edge.source !== selectedId && edge.target !== selectedId)) return edge;
      return edge.selected ? edge : { ...edge, selected: true };
    };
    return [
      ...decorated,
      ...ghostGraph.edges.map(highlightIfConnected),
      ...memberGraph.edges.map(highlightIfConnected),
      ...subflowGraph.edges.map(highlightIfConnected),
    ];
  }, [edges, nodes, memberGraph, subflowGraph, runGraphState, frozen, proposalView, ghostGraph, selectedId]);
  /* The ghost is in `memberGraph.nodes` too and is `selectable: false`, so it
     can never be `selectedId` — but the narrowing has to be written down
     anyway: everything downstream reads `data.member`, which a ghost does not
     have. Narrowed on the node *type* rather than on the shape, because that is
     the thing that is actually true. */
  const selectedMember = useMemo(
    () =>
      memberGraph.nodes.find(
        (node): node is MemberCanvasNode =>
          node.type === MEMBER_NODE_TYPE && node.id === selectedId,
      ) ?? null,
    [memberGraph, selectedId],
  );

  /* CF3.2 — who the test chat was last opened *for*. The chat itself is not
     scoped: a crew runs as one conversation, and there is no server route that
     exercises a single member (deferred #3). So this is exactly what it says —
     the name the composer's placeholder puts in front of you, so a message
     typed straight after pressing the button is written to the crew *about*
     the member you were reading. It clears with the selection, because a name
     left in the placeholder after you have moved on is a claim about a member
     nothing on the screen still names. */
  const [testMember, setTestMember] = useState<string | null>(null);
  const selectedMemberId = selectedMember?.id ?? null;
  useEffect(() => {
    setTestMember(null);
  }, [selectedMemberId]);
  const onMemberTest = useCallback(() => {
    if (!selectedMember) return;
    setTestMember(selectedMember.data.member.name || 'this member');
    onTestChat?.();
  }, [selectedMember, onTestChat]);

  const showCrewChat = isCrew;
  /* A viewed run (V2) is shown as it ran, read-only. The crew chat talks to
     the *draft*, so beside a past run it is a conversation with something the
     canvas is not showing — the dock and the member drawer's chat both go. */
  const crewChatOffered = showCrewChat && editorRun.mode !== 'view';
  /* What takes the dock beside a viewed crew run instead: the conversation the
     run is a turn of, read-only. Picking a turn there pins its run, so the
     drawer below is about one run and the dock is how you move between them. */
  const runConversationShown = isCrew && !crewChatOffered && Boolean(pinnedRunId);

  /* Commit an edit to the selected member back onto its lead Agent node's
     `params.members` (the single source of truth). Text edits pass
     `commit:false` and record one history entry on blur; discrete edits (model
     pick, called twice by ModelPickerControl) pass `commit:true` and coalesce
     into one entry after the batched render. */
  const editSelectedMember = useCallback(
    (patch: Partial<MemberRecord>, commit: boolean) => {
      // Soft freeze (§20.3). A member edit is an edit to the lead's
      // `params.members`, so a Build turn on a crew canvas would overwrite it —
      // and its commit would sit between the pre-turn canvas and the turn's,
      // costing the single-⌘Z guarantee. The three member callbacks below all
      // funnel through here.
      if (frozen || !selectedMember) return;
      const { agentNodeId, id: memberId } = selectedMember.data.member;
      setNodes((current) =>
        current.map((node) =>
          node.id === agentNodeId
            ? {
                ...node,
                data: {
                  ...node.data,
                  instance: applyMemberEdit(node.data.instance, memberId, patch),
                },
              }
            : node,
        ),
      );
      if (commit) pendingCommit.current = true;
    },
    [selectedMember, setNodes, frozen],
  );

  const onMemberInput = useCallback(
    (patch: Partial<MemberRecord>) => editSelectedMember(patch, false),
    [editSelectedMember],
  );
  const onMemberModelChange = useCallback(
    (name: 'model_profile' | 'model_tier', value: string) =>
      editSelectedMember({ [name]: value }, true),
    [editSelectedMember],
  );
  /* CW-MC 1.3: a picker toggle (or the legacy-tools switch) is a discrete edit —
     one history entry each, like the model pick. */
  const onMemberCommitPatch = useCallback(
    (patch: Partial<MemberRecord>) => editSelectedMember(patch, true),
    [editSelectedMember],
  );
  const onMemberRemove = useCallback(() => {
    if (frozen || !selectedMember) return;
    const { agentNodeId, id: memberId } = selectedMember.data.member;
    setNodes((current) =>
      current.map((node) =>
        node.id === agentNodeId
          ? {
              ...node,
              data: { ...node.data, instance: removeMember(node.data.instance, memberId) },
            }
          : node,
      ),
    );
    /* The ids of every member after this one shift down by one, so the layout
       has to shift with them or a dropped position lands on the wrong member
       (CF5). `withMemberRemoved` does both halves. */
    forgetMemberLayout(memberId);
    pendingCommit.current = true;
    setSelectedId(null); // the member node is gone
  }, [selectedMember, setNodes, frozen, forgetMemberLayout]);

  /* Append a member to the crew lead — the one place a member is created, from
     any card in the crew catalogue. The seed is the card's whole contribution:
     the member's name, its description and the agent reference that makes the
     rest of it resolve at run time (`addMember`'s own doc explains why seeding
     the reference is safe where seeding `instructions` would not be). An agent
     card brings an existing agent; New agent brings the one it just created
     (LA4). Every member is based on an agent. */
  const addCrewMember = useCallback(
    (seed: MemberSeed) => {
      if (frozen) return; // soft freeze (§20.3), as for the catalogue's steps
      setNodes((current) => {
        const lead = current.find((node) => CREW_LEAD_TYPES.has(node.data.instance.type));
        if (!lead) return current;
        const existing = Array.isArray(lead.data.instance.params.members)
          ? (lead.data.instance.params.members as unknown[]).length
          : 0;
        return current.map((node) =>
          node.id === lead.id
            ? {
                ...node,
                data: {
                  ...node.data,
                  instance: addMember(
                    node.data.instance,
                    /* Minted here rather than in the dialog: the catalogue can
                       sit open while the Composer adds members, and a number
                       chosen when the dialog rendered would collide. */
                    seed.name.trim() || `Member ${existing + 1}`,
                    { description: seed.description, agentId: seed.agentId },
                  ),
                },
              }
            : node,
        );
      });
      pendingCommit.current = true;
    },
    [setNodes, frozen],
  );

  /* One card, picked. The lead is a real flow node and goes through the same
     `onPaletteAdd` a step does; a member is a projection of the lead's params
     and goes through `addCrewMember`. Two objects, one gesture. */
  const onCrewPick = useCallback(
    (pick: CrewPick) => {
      if (pick.kind === 'lead') onPaletteAdd(pick.manifest);
      else if (pick.kind === 'new-agent') setNewMemberAgentOpen(true);
      else addCrewMember(pick.seed);
    },
    [addCrewMember, onPaletteAdd],
  );

  /* C6: what is wired into each of the selected step's *inputs*, port and all.
     `upstreamSteps` below cannot answer this — it is every ancestor, flattened,
     with the port thrown away — and "which branch is on `secondary`" is the
     first question asked of a Merge that produced half what was expected. */
  const inboundSources = useMemo(() => {
    if (!selected) return [];
    return edges
      .filter((edge) => edge.target === selected.id)
      .map((edge) => ({ port: handleName(edge.targetHandle, 'in-'), from: edge.source }));
  }, [selected, edges]);

  /* Steps feeding the selected node — the "Insert data" source and the
     expression hints. `upstreamNames` stays derived from it for the code hint.
     Every ancestor, nearest first, not just the direct input: see
     `upstream-steps.ts` for why the walk matches the runtime's reach. */
  // `nodes` gets a new array identity on every keystroke in any param field —
  // editing the selected step's own code is exactly this, and it does not
  // touch any ancestor's id, kind, category or display name. `upstreamSteps`
  // only reads those four fields, so keying its memo on this string rather
  // than on `nodes` itself keeps its *value* identity stable while typing.
  // Downstream, `useCodeData` depends on `upstreamSteps` identity to decide
  // when to rebuild the `@` completion source (`CodeEditor`'s completion
  // `Compartment`); without this, every keystroke reconfigured that
  // compartment mid-query and could discard a completion result CodeMirror
  // was about to show (found live, Phase 0). Phase 3 added category/kind/
  // display_name to the signature alongside id/kind when `upstreamSteps`
  // grew a `manifest` field (below) for the insert picker's step tiles —
  // still one string, still stable across a keystroke that touches none of
  // them. The `outputs` that field also carries now need no entry of their
  // own: a manifest arrives whole, so a step whose ports could have changed
  // is a step whose kind/category/display_name changed with them.
  const upstreamNodeSignature = useMemo(
    () =>
      nodes
        .map(
          (node) =>
            `${node.id}:${node.data.manifest?.kind}:${node.data.manifest?.category}:${node.data.manifest?.display_name}`,
        )
        .join('|'),
    [nodes],
  );
  const upstreamSteps = useMemo(() => {
    if (!selected) return [];
    /* Inside a frame the walk has to happen in the *child's* graph. The parent's
       edges do not mention a child's steps at all, so walking them would return
       an empty list and the Insert-data menu would quietly offer nothing — the
       same silent wrongness as the variables above, one surface along. */
    if (selectedChild) {
      const childNodes = selectedChild.definition.nodes ?? [];
      const byChildId = new Map(childNodes.map((instance) => [instance.id, instance]));
      const childEdges = (selectedChild.definition.connections ?? []).map((connection) => ({
        source: connection.from_node,
        target: connection.to_node,
      }));
      return upstreamIds(selectedChild.childNodeId, childEdges).flatMap((id) => {
        const instance = byChildId.get(id);
        if (!instance) return [];
        const manifest = manifests.get(instance.type);
        return [
          {
            id,
            name: id,
            isTrigger: manifest?.kind === 'trigger',
            /* The same three fields the parent branch below hands the insert
               picker's step tiles. A child's step has to arrive in the picker
               looking like every other step, or the tile inside a frame is the
               one that renders blank. */
            manifest: manifest
              ? {
                  category: manifest.category,
                  kind: manifest.kind,
                  display_name: manifest.display_name,
                  // The declared ports, so the picker can offer a branch of an
                  // upstream If rather than only its (nonexistent) `main`.
                  outputs: manifest.outputs,
                }
              : undefined,
          },
        ];
      });
    }
    const byId = new Map(nodes.map((node) => [node.id, node]));
    return upstreamIds(selected.id, edges).flatMap((id) => {
      const node = byId.get(id);
      if (!node) return [];
      return [
        {
          id: node.id,
          // The id, because it is what everything else calls this step: the
          // tile caption (`TamtreeNode`) and the `$node("id")` a pick writes.
          // The manifest's display name here made the menu list a step the
          // canvas doesn't show ("Set Fields" for a tile captioned "refund").
          name: node.id,
          // Only the empty-state wording depends on this now: since T3.8 the
          // server resolves a trigger's declared schema and last real fire into
          // the same contract every other step gets.
          isTrigger: node.data.manifest?.kind === 'trigger',
          // Phase 3: the insert picker's own step tiles (`code-adapter.ts`'s
          // `toCatalogStep`) — Phase 2's documented deviation, fixed now that
          // Phase 3 is the phase allowed to touch this file. `node.data`
          // already carries the full manifest; only the three fields the
          // tile actually reads travel here.
          manifest: node.data.manifest
            ? {
                category: node.data.manifest.category,
                kind: node.data.manifest.kind,
                display_name: node.data.manifest.display_name,
                // As in the child branch above: which outputs this step
                // declares is what lets the picker offer one of them.
                outputs: node.data.manifest.outputs,
              }
            : undefined,
        },
      ];
    });
    /* `nodes` is deliberately not a dep here — see `upstreamNodeSignature`
       above. `selectedChild` and `manifests` are: the child branch walks a
       different graph entirely, and neither of them is covered by a signature
       built from the *parent's* nodes. */
  }, [selected, selectedChild, edges, manifests, upstreamNodeSignature]);
  const upstreamNames = useMemo(() => upstreamSteps.map((step) => step.name), [upstreamSteps]);
  /** T1.3: the names already taken, so the rename box can refuse a clash in the
   *  panel rather than at save time. */
  const nodeIdList = useMemo(() => nodes.map((node) => node.id), [nodes]);

  /* C8 — the inspector's `◂` / `▸` walk the flow in **execution** order, not
     the order tiles were dropped on the canvas. `stepOrder` is a topological
     sort that degrades to the given order on a cycle; see `step-order.ts`. */
  const stepOrderIds = useMemo(() => stepOrder(nodeIdList, edges), [nodeIdList, edges]);

  /* B3 — the same walk, named, for the Composer's context chips.

     **A step's name in this editor is its id.** Renaming rewrites the id and
     every reference to it (`onRenameNode`), and `params.name` is not declared
     by most manifests at all — so a chip built from the type's display name
     would put three chips reading "HTTP Request" on a flow with three of them.
     The chips therefore say what C8's `◂ parity` nav and the tile say, with
     the type underneath in the picker, where it is what tells two steps
     somebody called `check_1` and `check_2` apart.

     (`proposal.ts` labels a change row by `params.name` falling back to the
     type instead. That is the right rule *there*: a change row is often about
     a step the canvas does not have yet, whose id means nothing yet.) */
  const contextSteps = useMemo(() => {
    const byId = new Map(nodes.map((node) => [node.id, node]));
    return stepOrderIds.flatMap((id) => {
      const type = byId.get(id)?.data.instance.type;
      if (!type) return [];
      return [{ id, label: id, typeLabel: manifests.get(type)?.display_name ?? type }];
    });
  }, [stepOrderIds, nodes, manifests]);

  /* C8 — the step a run is executing, when it is *not* the selected one. This
     is the banner nobody plans for and everybody hits: you select a step, press
     Run, and nothing happens because something else is already running. */
  const otherRunningStep = useMemo(() => {
    if (!run || run.status !== 'running') return null;
    const running = Object.entries(run.nodes).find(([, state]) => state.status === 'running');
    if (!running) return null;
    return running[0] === selectedId ? null : running[0];
  }, [run, selectedId]);

  /* C5 — how many steps a "Run from here" would re-run after this one.
     `downstreamOf` includes the root, and the count is about what follows, so
     the root comes back off. Reused rather than re-walked: the splice logic
     already owns "everything after this node, cycles terminating". */
  const downstreamCount = useMemo(() => {
    if (!selectedId) return undefined;
    return Math.max(0, downstreamOf(selectedId, edges, new Set<string>()).size - 1);
  }, [selectedId, edges]);

  /* The earlier steps a "Run from here" runs first, because they have no data
     to give it (`upstream_to_run`). They may send or call something, so the
     footer names them before the press and the hover dim includes them. */
  const nodeTypes = useMemo(
    () => new Map(nodes.map((node) => [node.id, node.data.instance.type])),
    [nodes],
  );
  const nodeParams = useMemo(
    () => new Map(nodes.map((node) => [node.id, node.data.instance.params])),
    [nodes],
  );
  const runFirst = useMemo(
    () =>
      selectedId
        ? stepsRunFirst(selectedId, nodeTypes, manifests, edges, pinnedData, nodeParams)
        : [],
    [selectedId, nodeTypes, manifests, edges, pinnedData, nodeParams],
  );
  /* What the step panel's Test step needs from the graph: whether the step can
     send, and whether it can preview (resume-plan R9). */
  const sendPlanSteps = useMemo((): SendPlanSteps => {
    const instances = nodes.map((node) => node.data.instance);
    return { sending: sendingSteps(instances, manifests), blocked: cannotDryRun(instances, manifests) };
  }, [nodes, manifests]);

  /* C5 — hovering Run from here dims everything the run would not touch. The
     set is computed on hover rather than kept live: it is only ever read while
     a pointer rests on one button, and recomputing a graph walk on every edge
     change to serve a hover nobody is performing is work for nothing. */
  const [runScope, setRunScope] = useState<ReadonlySet<string> | null>(null);
  const onRunScopeHover = useCallback(
    (active: boolean) => {
      if (!active || !selectedId) {
        setRunScope(null);
        return;
      }
      setRunScope(new Set([...downstreamOf(selectedId, edges, new Set<string>()), ...runFirst]));
    },
    [selectedId, edges, runFirst],
  );

  /* The dim itself. Its own effect rather than a branch of the run-progress one
     above, because that effect is declared earlier than `runScope` is — hook
     order is call order, and reaching backwards for state that has not been
     declared yet is not something React lets you do quietly. */
  /* B2 joins this effect rather than adding a second dim: hovering a change row
     asks the same question C5's Run-scope hover does — "which steps is this
     about?" — and two mechanisms writing `outOfScope` would fight over any
     frame in which both are set. `runScope` wins, because it is the one whose
     button the pointer is physically resting on. */
  const runBanner = useMemo(() => runModeBanner(live, sendPlanSteps.sending), [live, sendPlanSteps.sending]);
  useEffect(() => {
    const scope = runScope ?? changeScope;
    setNodes((current) =>
      current.map((node) => {
        const outOfScope = scope != null && !scope.has(node.id) ? true : undefined;
        if (node.data.outOfScope === outOfScope) return node;
        return { ...node, data: { ...node.data, outOfScope } };
      }),
    );
  }, [runScope, changeScope, setNodes]);

  /* Live draft update for a param — mutates the params of the step **the panel
     is on**, not of whatever the canvas has selected, and re-emits (autosave
     stays keystroke-responsive). Whether this becomes its own history entry is
     the caller's choice: discrete controls commit here, text/expression
     controls defer to blur (see below). */
  const setParam = useCallback(
    (name: string, value: unknown) => {
      if (!panelId) return;
      setNodes((current) =>
        current.map((node) =>
          node.id === panelId
            ? {
                ...node,
                data: {
                  ...node.data,
                  instance: {
                    ...node.data.instance,
                    params: { ...node.data.instance.params, [name]: value },
                  },
                },
              }
            : node,
        ),
      );
    },
    [panelId, setNodes],
  );

  /* Discrete controls (select / switch / checkbox) fire once per user action:
     the change is its own undo entry, committed after the resulting render. */
  const onParamChange = useCallback(
    (name: string, value: unknown) => {
      setParam(name, value);
      if (panelId) pendingCommit.current = true;
    },
    [setParam, panelId],
  );

  /* Text/expression controls fire per keystroke: update the live draft only —
     no per-keystroke history entry (that would evict genuine structural history
     under HISTORY_CAP). `onParamCommit` (blur) records exactly one entry for the
     whole edit, mirroring how JsonControl already batches to its blur boundary. */
  /* Set by a keystroke (or a slider drag), cleared by the blur that records
     it. A blur with nothing typed records nothing: focus leaving a switch or
     an untouched field after an undo used to commit the re-emitted draft as a
     "new" edit, which wiped the redo stack (⌘Z, then ↷, did nothing). */
  const typedSinceCommit = useRef(false);
  const onParamInput = useCallback(
    (name: string, value: unknown) => {
      typedSinceCommit.current = true;
      setParam(name, value);
    },
    [setParam],
  );
  /* Step Workbench 4.4: an attempt's whole config back on the step, in one
     render and so one undo entry ("Restore this config"). */
  const onRestoreConfig = useCallback(
    (params: Record<string, unknown>) => {
      if (!panelId) return;
      setNodes((current) =>
        current.map((node) =>
          node.id === panelId
            ? { ...node, data: { ...node.data, instance: { ...node.data.instance, params } } }
            : node,
        ),
      );
      pendingCommit.current = true;
    },
    [panelId, setNodes],
  );
  /* send-plan S11–S12: a step whose output the picked case replays shows the
     settings that made it, read-only, with how many the draft has changed and
     an Edit that unpins it (and the pinned steps reading it) or restores the
     record to the draft. */
  const pinRecord = caseConfig.testCase && panelId && selected ? caseConfig.pinRecord(panelId) : null;
  const casePin =
    pinRecord && caseConfig.testCase && selected && panelId
      ? {
          params: pinRecord,
          note: (
            <CasePinNote
              flowId={flowId}
              testCase={caseConfig.testCase}
              step={panelId}
              record={pinRecord}
              manifest={selected.data.manifest}
              draftParams={selected.data.instance?.params}
              readers={downstreamReaders(panelId, nodeTypes, manifests, edges, nodeParams)}
              note={pinNote(
                caseConfig.testCase.name || 'Test case',
                pinDrift(pinRecord, selected.data.manifest, selected.data.instance?.params),
              )}
              onRestore={onRestoreConfig}
            />
          ),
        }
      : undefined;
  const onParamCommit = useCallback(() => {
    if (!typedSinceCommit.current) return;
    typedSinceCommit.current = false;
    dispatchHistory({ type: 'commit', snapshot: historySnapshot(latestDraft.current) });
  }, []);

  /* W4: the note field. Free text, presentation-only (the engine never reads
     it — same contract as `position`), so it follows the identical
     input/commit split as a param's text control. */
  const onNoteInput = useCallback(
    (note: string | null) => {
      if (!selectedId) return;
      typedSinceCommit.current = true;
      setNodes((current) =>
        current.map((node) =>
          node.id === selectedId
            ? { ...node, data: { ...node.data, instance: { ...node.data.instance, note } } }
            : node,
        ),
      );
    },
    [selectedId, setNodes],
  );
  const onNoteCommit = onParamCommit;

  /* §17.10 node settings (retries / on_error / timeout). Same shape as a param
     edit — one discrete undo entry per change, since each is a single
     deliberate toggle rather than a stream of keystrokes. */
  const onSettingsChange = useCallback(
    (patch: Partial<NodeSettings>) => {
      if (!panelId || frozen) return;
      setNodes((current) =>
        current.map((node) =>
          node.id === panelId
            ? {
                ...node,
                data: {
                  ...node.data,
                  instance: {
                    ...node.data.instance,
                    settings: { ...node.data.instance.settings, ...patch },
                  },
                },
              }
            : node,
        ),
      );
      pendingCommit.current = true;
    },
    [panelId, setNodes, frozen],
  );

  /* Duplicate: a copy of the step, offset so it doesn't land underneath the
     original, unconnected, and *selected* — the copy is what you want to edit,
     and leaving the original selected would have you editing the wrong one.
     `newNodeInstance` mints the id against the existing set, so the copy can
     never collide with a node an expression already references. */
  const onDuplicateNode = useCallback(() => {
    if (!panelId || frozen) return;
    setNodes((current) => {
      const source = current.find((node) => node.id === panelId);
      if (!source || !source.data.manifest) return current;
      const position = { x: source.position.x + NODE_SLOT_W, y: source.position.y + 24 };
      const existing = new Set(current.map((node) => node.id));
      const instance = {
        ...newNodeInstance(source.data.manifest, position, existing),
        // Everything the user configured comes along; only identity changes.
        params: structuredClone(source.data.instance.params),
        settings: { ...source.data.instance.settings },
        credentials: { ...source.data.instance.credentials },
      };
      /* The copy sits beside the original in stored space, so it moves with the
         original when a frame is open. Same reason as `appendAfter`. */
      inheritMembership(frameMembers.current, source.id, instance.id);
      return [
        ...current.map((node) => (node.selected ? { ...node, selected: false } : node)),
        {
          id: instance.id,
          type: 'tamtree' as const,
          position,
          selected: true,
          data: { instance, manifest: source.data.manifest, runStatus: 'idle' as const },
        },
      ];
    });
    pendingCommit.current = true;
  }, [panelId, setNodes, frozen]);

  /* Replace: swap the panel's step for one of another kind, as one undo entry.
     `replace-node.ts` owns every decision — the fresh id, which connections
     move, which config carries — and this owns the state, the way
     `insertIntoEdge` does for a splice. The selection follows onto the new
     step in the same render, as a rename's does, so the open panel shows it.
     Pinned output stays behind: it was the old step's shape, not the new one's.

     Whatever could not come across is said, not left to be discovered: a
     connection with nowhere to land, and the steps whose references now point
     at a step with a different output. */
  const onReplaceNode = useCallback(() => {
    if (!panelId || frozen) return;
    /* The panel steps aside while the picker asks its question. The catalogue
       is a canvas overlay and the workbench covers the canvas, so left open it
       would bury the picker it just asked for; closing it also lets you watch
       the tile swap. `replaceStep` opens the panel again, on the new step. */
    closePanelNow();
    setReplaceId(panelId);
  }, [panelId, frozen, closePanelNow]);

  const replaceStep = useCallback(
    (oldId: string, manifest: NodeManifest) => {
      if (frozen) return;
      const result = replaceNode(nodes, edges, oldId, manifest);
      if (!result) return;
      setNodes(result.nodes);
      setEdges(result.edges);
      setPinnedData((current) => {
        if (!(oldId in current)) return current;
        const rest = { ...current };
        delete rest[oldId];
        return rest;
      });
      /* Selected directly, as a rename does: `selectNodeById` checks the id
         against this render's `nodes`, where the new step is not yet. The
         reopen counter then brings the panel back, on the new step. */
      setSelectedId(result.newId);
      setSelectedIds([result.newId]);
      setInspectorReopen((n) => n + 1);
      pendingCommit.current = true;

      const notes: string[] = [];
      if (result.dropped.length > 0) {
        notes.push(
          `${result.dropped.length === 1 ? 'A connection' : `${result.dropped.length} connections`} couldn’t move across (${result.dropped.join(', ')}) — reconnect ${result.dropped.length === 1 ? 'it' : 'them'}.`,
        );
      }
      if (result.readers.length > 0) {
        notes.push(
          `${result.readers.join(', ')} ${result.readers.length === 1 ? 'reads' : 'read'} from it — check the fields still exist.`,
        );
      }
      // Said by the commit's own toast, which carries the Undo.
      commitNotice.current = `Replaced ${oldId} with ${result.newId}.${notes.length > 0 ? ` ${notes.join(' ')}` : ''}`;
    },
    [frozen, nodes, edges, setNodes, setEdges, setPinnedData, setSelectedIds],
  );

  /* Delete: the same thing Backspace does, said out loud. The keyboard route
     is undiscoverable and unavailable to anyone who can't reach that key.

     **The panel's step, not the canvas's selection.** They are the same thing
     until you click elsewhere with the panel open, and this button sits inside
     the panel naming one step — so it has to be that one. Backspace still acts
     on the selection, which is what a key pressed over the canvas should do. */
  const onDeleteNode = useCallback(() => {
    if (!panelId || frozen) return;
    setNodes((current) => current.filter((node) => node.id !== panelId));
    /* The chain through it stays joined (`delete-heal.ts`): the same rule the
       Backspace route applies in `onNodesDeleteHealed`. */
    setEdges((current) => [
      ...current.filter((edge) => edge.source !== panelId && edge.target !== panelId),
      ...bridgeEdges(current, new Set([panelId])),
    ]);
    pendingCommit.current = true;
  }, [panelId, setNodes, setEdges, frozen]);

  /* T1.3 Rename: a step's id is its name — the tile's caption, the pill menu's
     section header, and what `$node("id")` means in every expression in the
     flow. So a rename is a refactor, not a label edit: the node, its edges, its
     pinned output and every reference to it in every other step's params move
     together. Missing one reference would leave a flow that saves cleanly and
     fails at run time with "unknown node", which is exactly the failure a
     rename must not be able to cause.

     Refused rather than silently corrected when the new name is taken or would
     break the `$node("…")` literal — `nodeIdProblem` holds that rule, and the
     panel shows the same sentence it returns.

     Takes an explicit id rather than reading `selectedId`. It had two callers
     — the panel, which renames the selection, and the tile's inline rename,
     which named the step it was drawn on — and only the panel is left now that
     edit mode has gone. The signature stays as it is because it is the honest
     one: a rename names a step, and a body that reads the selection instead
     would refactor whichever step won a race the caller cannot see. */
  const renameNodeById = useCallback(
    (fromId: string, nextId: string) => {
      if (!fromId || frozen) return;
      const name = nextId.trim();
      if (name === fromId) return;
      const existing = new Set(nodes.map((node) => node.id));
      if (nodeIdProblem(name, existing, fromId)) return;
      const selectedId = fromId;
      setNodes((current) =>
        current.map((node) => {
          const params = renameRefsInParams(node.data.instance.params, selectedId, name);
          if (node.id !== selectedId) {
            return params === node.data.instance.params
              ? node
              : { ...node, data: { ...node.data, instance: { ...node.data.instance, params } } };
          }
          return {
            ...node,
            id: name,
            data: { ...node.data, instance: { ...node.data.instance, id: name, params } },
          };
        }),
      );
      setEdges((current) =>
        current.map((edge) =>
          edge.source === selectedId || edge.target === selectedId
            ? {
                ...edge,
                source: edge.source === selectedId ? name : edge.source,
                target: edge.target === selectedId ? name : edge.target,
              }
            : edge,
        ),
      );
      // Pinned output is keyed by node id (§17.10); leaving it behind would
      // strand a pinned sample under a step that no longer exists and quietly
      // un-pin the one being renamed.
      setPinnedData((current) => {
        if (!(selectedId in current)) return current;
        const { [selectedId]: pinned, ...rest } = current;
        return { ...rest, [name]: pinned };
      });
      // Follow the selection across the rename in the same render, rather than
      // waiting for React Flow's selection change: for one frame `selectedId`
      // would otherwise name a node that no longer exists, and the effect that
      // prunes stale selections would deselect the step being renamed.
      setSelectedId((current) => (current === selectedId ? name : current));
      setSelectedIds((current) => current.map((id) => (id === selectedId ? name : id)));
      pendingCommit.current = true;
    },
    [nodes, setNodes, setEdges, setPinnedData, setSelectedIds, frozen],
  );

  /** The panel's signature, unchanged: rename the selection. */
  const onRenameNode = useCallback(
    (nextId: string) => {
      if (!panelId) return;
      // `renameNodeById` moves the selection onto the new name in the same
      // render, so the panel follows for free.
      renameNodeById(panelId, nextId);
    },
    [panelId, renameNodeById],
  );

  /* What a *tile* can start, by context rather than through node data
     (`canvas-actions.tsx` explains why). It sits here, below the callbacks it
     hands out, rather than up with the other memos: every one of them has to
     exist before this runs. */
  const canvasActions = useMemo(
    () => ({
      onAddAfter: frozen ? undefined : (nodeId: string) => setAddAfterId(nodeId),
      onEditNode: openNodePanel,
      /* Soft freeze (§20.3): a rename is a refactor of the definition, so it is
         frozen mid-turn exactly like a drag or a delete. Dropping the callback
         is also what makes the tile render its name as plain text again, so the
         freeze is visible rather than silent. */
      onRenameNode: frozen ? undefined : renameNodeById,
      renameProblem: (nodeId: string, nextId: string) =>
        nodeIdProblem(nextId.trim(), new Set(nodes.map((node) => node.id)), nodeId),
      /* CF1.4: the ghost's own click. Same catalogue the pill opens — dropped
         mid-turn like every other edit gesture, which is also what makes the
         freeze visible on the ghost rather than silent. */
      onAddCrewMember: frozen ? undefined : () => openAddCatalogue(),
      // Step Workbench 8.3: what an edge's hover reads its shape from.
      flowId,
      runId: pinnedRunId,
    }),
    [frozen, openNodePanel, renameNodeById, nodes, openAddCatalogue, flowId, pinnedRunId],
  );

  /* Manifest credential slots bind like params, but into the §17.10
   * `NodeInstance.credentials` map (slot type -> stored credential id). */
  const onCredentialChange = useCallback(
    (type: string, credentialId: string | null) => {
      if (!selectedId) return;
      const bind = (credentials: Record<string, string>) => {
        // `null` empties the slot: the key goes, rather than staying as a null
        // the step would then try to resolve.
        const next = { ...credentials };
        if (credentialId === null) delete next[type];
        else next[type] = credentialId;
        return next;
      };
      setNodes((current) =>
        current.map((node) =>
          node.id === selectedId
            ? {
                ...node,
                data: {
                  ...node.data,
                  instance: {
                    ...node.data.instance,
                    credentials: bind(node.data.instance.credentials),
                  },
                },
              }
            : node,
        ),
      );
      pendingCommit.current = true;
    },
    [selectedId, setNodes],
  );

  /* Drag-end coalesces the whole move into one entry. Nothing was reported
     during the drag (`dragging`), so the end flags a commit and re-runs the
     reporting effect, which emits the final positions and commits them. */
  /* One history entry per drag, whichever document the dragged step belongs to:
     the snapshot is the whole canvas, so a child step's move lands beside the
     parent's own edits in the same stack, in the order they happened. */
  const onNodeDragStart = useCallback(() => {
    dragging.current = true;
  }, []);
  const onNodeDragStop = useCallback(() => {
    dragging.current = false;
    pendingCommit.current = true;
    setDragEnded((count) => count + 1);
  }, []);

  /**
   * D3's delete half: a deletion spanning two documents is refused outright.
   *
   * `onBeforeDelete` is React Flow's veto, which is the only place this can be
   * decided — by the time `onNodesDelete` fires the removal has happened. The
   * alternative was deleting per-document, and that is worse: a delete that
   * silently applies to half a selection leaves the user believing the other
   * half is gone. Refusing does nothing, says why, and leaves the selection
   * intact so they can narrow it.
   */
  const onBeforeDelete = useCallback(
    async ({ nodes: doomedNodes, edges: doomedEdges }: { nodes: CanvasNode[]; edges: Edge[] }) => {
      if (frozen) return false; // soft freeze (§20.3)
      const docs = new Set<string>();
      for (const node of doomedNodes) docs.add(parseSubflowNodeId(node.id)?.stepId ?? '');
      for (const edge of doomedEdges) {
        const projected = parseSubflowEdgeId(edge.id);
        /* An edge's *own* prefix is the honest answer for a projected edge. A
           parent edge attached to a frame is the parent's, whatever it touches. */
        docs.add(projected?.stepId ?? '');
      }
      if (docs.size > 1) {
        toast(
          'That selection spans two workflows. Delete from one workflow at a time.',
          'error',
        );
        return false;
      }
      return true;
    },
    [frozen, toast],
  );

  /* A projected edge is not in `edges` state (IC1), so React Flow's own reducer
     has nothing to remove — its deletion has to be routed to the child that owns
     it, the way node changes are. Everything else passes straight through. */
  const handleEdgesChange = useCallback(
    (changes: Parameters<typeof onEdgesChange>[0]) => {
      const own: typeof changes = [];
      const removedByStep = new Map<string, string[]>();
      for (const change of changes) {
        const projected = change.type === 'remove' ? parseSubflowEdgeId(change.id) : null;
        if (projected) {
          const forStep = removedByStep.get(projected.stepId) ?? [];
          forStep.push(projected.childEdgeId);
          removedByStep.set(projected.stepId, forStep);
          continue;
        }
        if ('id' in change && isProjectedId(change.id)) continue; // select/etc — nothing to store
        own.push(change);
      }
      for (const [stepId, childEdgeIds] of removedByStep) {
        editChildDoc(stepId, (child) => deleteEdgesInChild(child, childEdgeIds));
      }
      if (own.length > 0) onEdgesChange(own);
    },
    [onEdgesChange, editChildDoc],
  );

  /* Delete key / programmatic removal: React batches the node + its edges into
     one render, so a single flagged commit captures the whole deletion.

     A child's steps and edges do not live in `nodes`/`edges` state, so their
     removal has already been routed into the child's document by
     `handleNodesChange` / `onEdgesChange`; what is left here is the history
     entry, which has to be the whole-canvas snapshot rather than the parent's
     `pendingCommit` flag. */
  const onDeleteCommit = useCallback(
    (deleted: { id: string }[]) => {
      if (deleted.some((item) => isProjectedId(item.id))) {
        dispatchHistory({ type: 'commit', snapshot: historySnapshot(latestDraft.current) });
        return;
      }
      pendingCommit.current = true;
    },
    [historySnapshot],
  );

  /* Backspace / the Delete key: React Flow has already removed the steps and
     every edge touching them by the time this fires, so the bridges are worked
     out from `edges` as this render saw it — the graph before the delete — and
     added in the same batch, which keeps the delete and its rejoin one undo
     entry. A child's steps are not in `edges` (IC1), so a delete inside an open
     frame is left as it was. */
  const onNodesDeleteHealed = useCallback(
    (deleted: { id: string }[]) => {
      const own = deleted.filter((node) => !isProjectedId(node.id));
      if (own.length > 0) {
        const bridges = bridgeEdges(edges, new Set(own.map((node) => node.id)));
        if (bridges.length > 0) {
          setEdges((current) => {
            const present = new Set(current.map((edge) => edge.id));
            return [...current, ...bridges.filter((edge) => !present.has(edge.id))];
          });
        }
      }
      onDeleteCommit(deleted);
    },
    [edges, setEdges, onDeleteCommit],
  );

  /* ------------------------------------------------------------------ T3.1 --
     "Move into a loop": turn the selected run of steps into a published body
     flow plus one Loop step that runs it once per item. The ramp from the
     implicit item loop (invisible, all-or-nothing) to the explicit Loop node
     (per-item failure isolation, per-pass retries, visible progress) — see
     https://docs.tamtree.io/user-guide/workflows/pipelines-and-crews/. The rule and the rewrite are pure (`extract-loop.ts`);
     everything React or server-side lives here. */
  const extraction = useMemo(() => {
    if (definition.flow_type !== 'pipeline') {
      return { ok: false, reason: 'Loops are a pipeline step.' } as const;
    }
    /* A marquee or a ⌘-click can now span two documents, because a child's
       steps are selectable in place. The selection itself is allowed — refusing
       to *highlight* things would be a strange rule — but anything that acts on
       it has to be single-document, and this is the one such action today.
       Extracting a run of steps that lives in two flows has no meaning: the new
       loop body would have to be assembled out of two definitions and wired
       back into both. */
    /* `selectedId` as well as the list: a projected node's selection reaches the
       canvas through the change router (`member-dims`) before React Flow
       reports it back, so for one render the child's step is selected and the
       list does not know yet. */
    if ([selectedId, ...selectedIds].some((id) => id && parseSubflowNodeId(id))) {
      return {
        ok: false,
        reason: 'This selection spans two workflows. Select steps from one workflow.',
      } as const;
    }
    return extractionEligibility(nodes, edges, selectedIds);
  }, [definition.flow_type, nodes, edges, selectedId, selectedIds]);

  const moveIntoLoop = useCallback(async () => {
    if (frozen || extracting || !extraction.ok) return;
    setMenuAt(null);
    const loopManifest = manifests.get(LOOP_TYPE);
    const body = loopBodyDefinition(nodes, extraction.chain, manifests);
    if (!loopManifest || !body) {
      toast('Step types are still loading — try again in a moment.', 'error');
      return;
    }
    const head = nodes.find((node) => node.id === extraction.chain[0])!;
    const bodyName = `${flowName ?? 'Workflow'} — loop body`;

    setExtracting(true);
    let created: StudioFlow;
    try {
      created = await createFlow(bodyName, body, 'pipeline');
    } catch (error) {
      setExtracting(false);
      toast(
        `Couldn’t create the loop body: ${error instanceof Error ? error.message : 'the workflow was not created.'}`,
        'error',
      );
      return; // nothing was changed — the canvas is exactly as the author left it
    }
    /* A Loop resolves its body's *published* version at plan time, so the body
       is published here rather than left as a draft the author must remember
       to publish. A gate can legitimately refuse; the canvas rewrite still
       happens (the body exists and is referenced either way) and the toast says
       what is left to do rather than pretending the step is ready to run. */
    let publishFailure: string | null = null;
    try {
      await publishFlow(created.id);
    } catch (error) {
      publishFailure = error instanceof Error ? error.message : 'publishing was refused.';
    }
    queryClient.invalidateQueries({ queryKey: ['flows'] }); // the body-picker's list

    const loop = loopStepInstance(
      loopManifest,
      created.id,
      { x: head.position.x, y: head.position.y },
      new Set(nodes.map((node) => node.id)),
    );
    /* The loop stands exactly where the chain's head stood, so it takes the
       head's place in any open frame's reflow too. */
    inheritMembership(frameMembers.current, head.id, loop.id);
    const next = replaceChainWithLoop(nodes, edges, extraction.chain, loop, loopManifest);
    setNodes(next.nodes);
    setEdges(next.edges);
    setSelectedId(loop.id);
    setSelectedIds([loop.id]);
    /* One flagged commit for the whole rewrite: ⌘Z puts the steps back on this
       canvas in one go. The body flow it created is a separate workflow and
       stays — undo is a canvas history, not a server one, and the toast says so
       rather than letting the author discover the leftover later. */
    pendingCommit.current = true;
    setExtracting(false);

    const count = extraction.chain.length;
    const moved = `Moved ${count} step${count === 1 ? '' : 's'} into “${created.name}”`;
    toast(
      publishFailure === null
        ? `${moved}, which now runs once per item. Undo puts them back here — the new workflow stays.`
        : `${moved}, but it isn’t published: ${publishFailure} Publish it before this loop can run.`,
      publishFailure === null ? 'success' : 'error',
    );
  }, [
    frozen,
    extracting,
    extraction,
    manifests,
    nodes,
    edges,
    flowName,
    queryClient,
    setNodes,
    setEdges,
    toast,
  ]);

  /* Right-click opens the same action at the pointer. Right-clicking a step
     that is not part of the current selection selects it first — otherwise the
     menu would answer about whatever happened to be selected elsewhere. */
  /* D6: double-click opens the step's panel, on **every** node type —
     including a loop, sub-workflow or crew step, where it opens *that step's
     own* panel rather than expanding it.

     It used to expand a child-flow step and do nothing at all on anything
     else, which made the most obvious gesture on a canvas dead on nine tiles
     out of ten. The argument that makes giving it up safe is the one T2.9 made
     for the pill in the first place — "a canvas that only reveals a feature to
     whoever guesses to double-tap has not shipped it". Expansion never relied
     on the gesture: the pill, the frame header's chevron and the context menu
     are all still there, all still visible.

     Both halves of the open matter. Selecting opens the panel through the
     effect in `EditorSidePanel`; the reopen bump covers the case where the node
     was *already* selected and the panel had been closed. Reusing that pair is
     what keeps there being one way to open the panel rather than two. */
  const onNodeDoubleClick = useCallback(
    (_event: ReactMouseEvent, node: { id: string }) => openNodePanel(node.id),
    [openNodePanel],
  );

  /* The step the context menu is anchored on, when it is one that can expand.
     Read from the selection because `openMenu` selects the node it opens on. */
  const menuStep = useMemo(() => {
    if (!menuAt || selectedIds.length !== 1) return null;
    const step = nodes.find((node) => node.id === selectedIds[0]);
    if (!step || !isChildFlowStep(step.data.instance.type)) return null;
    return childFlowId(step.data.instance.type, step.data.instance.params) ? step : null;
  }, [menuAt, selectedIds, nodes]);

  /* T2.10: tapping a step inside an expanded frame opens the child editor with
     that step selected. The preview is read-only, so a tap has nothing else it
     could mean — and landing on the step you pointed at is the difference
     between "open the child" and "find it again in the child". */
  const onProjectedNodeClick = useCallback(
    (stepId: string, childNodeId: string) => {
      const step = nodes.find((node) => node.id === stepId);
      if (!step) return;
      const childId = childFlowId(step.data.instance.type, step.data.instance.params);
      if (!childId) return;
      const { to, state } = drillInTarget({
        from: {
          flowId,
          flowName: flowName ?? 'Workflow',
          trail: trail ?? EMPTY_TRAIL,
          stepId,
          getViewport,
        },
        childFlowId: childId,
        childNodeId,
      });
      void navigate(to, { state });
    },
    [nodes, flowId, flowName, trail, getViewport, navigate],
  );

  const openMenu = useCallback(
    (event: ReactMouseEvent, nodeId?: string) => {
      if (definition.flow_type !== 'pipeline') return;
      event.preventDefault();
      const bounds = wrapper.current?.getBoundingClientRect();
      if (nodeId && !selectedIds.includes(nodeId)) selectNodeById(nodeId);
      setMenuAt({
        x: event.clientX - (bounds?.left ?? 0),
        y: event.clientY - (bounds?.top ?? 0),
      });
    },
    [definition.flow_type, selectedIds, selectNodeById],
  );

  /* A1: the run drawer, built once and mounted in one of two places — a row at
     the foot of the canvas column, or an overlay of the whole editor grid when
     expanded (which is how it covers the side panel too). One element, two
     mount points; its state lives in `useRunDrawer` precisely because moving
     between them unmounts it.

     B1 — **two views, one derived state.** `?run=` present ⇒ the run's detail;
     absent ⇒ the flow's run list. Derived, never stored: two pieces of state
     could disagree about which view is showing, and the back button walks a
     derived one for free. It also keeps the build-and-test loop exactly as it
     was — pressing Run pins the new run (A2), so the drawer lands on it. */
  /* What this editor is executing, for the run list's marker: the Try it
     chat's conversation (and the member workbench's), and a turn as soon as
     it starts — the list is refetched then, rather than on its idle poll, so
     the run is in the list without waiting. */
  const [dockChatId, setDockChatId] = useState<string | null>(null);
  const [memberChatId, setMemberChatId] = useState<string | null>(null);
  const liveConversationIds = useMemo(
    () => [dockChatId, memberChatId].filter((id): id is string => id !== null),
    [dockChatId, memberChatId],
  );
  const refreshRunList = useCallback(
    () => void queryClient.invalidateQueries({ queryKey: ['editor-runs', flowId] }),
    [queryClient, flowId],
  );
  const onDockChatLive = useCallback(
    (chat: CrewChatLive) => {
      setDockChatId(chat.conversationId);
      if (chat.runId) refreshRunList();
    },
    [refreshRunList],
  );
  const onMemberChatLive = useCallback(
    (chat: CrewChatLive) => {
      setMemberChatId(chat.conversationId);
      if (chat.runId) refreshRunList();
    },
    [refreshRunList],
  );
  // A workflow's own test run: refreshed the moment it starts, likewise.
  const sessionRunId = run?.runId ?? null;
  useEffect(() => {
    if (sessionRunId) refreshRunList();
  }, [sessionRunId, refreshRunList]);

  const runList = useRunList({
    flowId,
    // A4: a crew's runs are chat turns, so its list groups them by conversation.
    groupable: isCrew,
    pageSize: runListPageSize(runDrawer.height),
    /* A surface nobody can see must not fetch, and must not poll — `RunDrawer`
       unmounts its body while collapsed. **And detail view no longer counts as
       seeing it:** this list used to stay on with a run pinned, purely to feed
       Newer/Older, and W6 handed that walk to `RunSwitcher` and its own fixed
       window. Enabled and visible are therefore the same condition now — the
       list fetches exactly when it is drawn. */
    enabled: RUN_HISTORY_ENABLED && runDrawer.mode !== 'collapsed' && !pinnedRunId,
    visible: RUN_HISTORY_ENABLED && runDrawer.mode !== 'collapsed' && !pinnedRunId,
  });
  /**
   * W6 — the hairline's numbers, from whichever source can actually answer.
   *
   * The stream first, because while it is open it is ahead of every fetch. The
   * fetched tree otherwise, which is the half that was missing: a run this
   * browser did not start has no stream at all, so `?run=<a running id>` in a
   * fresh tab painted every tile correctly under a canvas with no progress on
   * it. `runProgress` is the page hero's own model, which is why the two
   * surfaces now count a run's steps the same way.
   */
  const canvasProgress = useMemo<CanvasRunProgress | null>(() => {
    if (live) {
      const summary = runSummary(live, live.totalSteps, live.startedAt);
      return {
        fraction: summary.fraction,
        completed: summary.completed,
        total: live.totalSteps,
        label: summary.label,
        failed: summary.failed,
        status: live.status,
      };
    }
    if (!pinnedRunId || !runTree.root) return null;
    const progress = runProgress({
      root: runTree.root,
      waitingStepId: runTree.context.waitingStepId,
    });
    return {
      fraction: progress.total > 0 ? progress.done / progress.total : 0,
      completed: progress.done,
      total: progress.total,
      label: progress.label,
      failed: progress.segments.some((segment) => segment.state === 'failed'),
      /* The run record's status, not the tree's rollup — no row is ever
         `cancelled`, so a rollup calls a stopped run done. */
      status: runTree.context.runStatus ?? 'running',
    };
  }, [live, pinnedRunId, runTree.root, runTree.context.waitingStepId, runTree.context.runStatus]);

  const runDrawerElement =
    pinnedRunId || RUN_HISTORY_ENABLED ? (
    <RunDrawer
      mode={runDrawer.mode}
      height={runDrawer.height}
      resizing={runDrawer.resizing}
      onModeChange={runDrawer.setMode}
      onToggleExpand={runDrawer.toggleExpand}
      onStartResize={runDrawer.startResize}
      onResetLayout={runDrawer.resetLayout}
      rightInset={drawerRightInset(runDrawer.mode, panelOpen)}
      title={pinnedRunId ? 'Run' : isCrew ? 'Conversations' : 'Runs'}
      ariaLabel={pinnedRunId ? 'Run' : isCrew ? 'Conversations' : 'Runs'}
      subtitle={
        pinnedRunId ? (
          <RunHeadline
            label={`#${shortRunId(pinnedRunId)}`}
            startedIso={
              live ? new Date(live.startedAt).toISOString() : (pinnedRun.data?.created_at ?? undefined)
            }
            status={runTree.context.runStatus}
            runFinished={runTree.context.runFinished}
            durationMs={runTree.context.runDurationMs}
            itemsOut={runTree.root?.itemsOut}
            /* §2.3 / §2.6, both off the record the drawer already holds. Each
               renders only when it has something to say — `$0` and `clean` say
               nothing a reader could act on, and this line is five facts long
               already. */
            costUsd={pinnedUsage?.cost}
            trustStatus={pinnedRun.data?.trust_status}
            ranOnVersion={ranOnVersion}
            onViewVersion={onViewVersion}
          />
        ) : runDrawer.mode === 'collapsed' ? (
          // Folded, "Newest first" is a fact about a list nobody can see.
          // What is worth a glance without opening the drawer is the same
          // thing a run detail page opens with: the last run's own status.
          <RunsSummary latest={latestRun.data ? (latestRun.data.items[0] ?? null) : undefined} />
        ) : (
          <span className="truncate text-xs text-ink-3">Newest first</span>
        )
      }
      headerAccessory={
        pinnedRunId ? (
          <>
            {/* A4 — the announcement. `headerAccessory` renders in every drawer
                mode, and collapsed it is the only thing on screen saying this
                run is waiting on a person. It does not grab the drawer open by
                itself (D7): the drawer's height and mode are the reader's own
                state, and a run parking is not the reader's action. */}
            {pendingGate && (
              <button
                type="button"
                onClick={showApproval}
                className="flex items-center gap-1 rounded-btn border border-warn-ink/30 bg-warn-soft px-2 py-0.5 text-xs font-semibold text-warn-ink hover:bg-warn-soft/70"
              >
                Waiting for you — Review
              </button>
            )}
            {/* The way back to the list. It clears `?run=` rather than
                navigating, so the view follows from the one piece of state
                everything else here follows from. */}
            {RUN_HISTORY_ENABLED && (
              <button
                type="button"
                onClick={() => editorRun.clear()}
                className="flex items-center gap-1 rounded-btn px-2 py-0.5 text-xs font-semibold text-ink-2 hover:bg-surface-2"
              >
                <ChevronLeft className="h-3.5 w-3.5" aria-hidden />
                Runs
              </button>
            )}
            {/* D7 — stepping between runs without leaving the canvas.
                `RunSwitcher` is the page's control, at the strip's size, and
                adopting it settles three disagreements this header had with
                `/runs/:id`: the walk had been over the drawer list's *current
                page* — whose size follows the drawer's **height** and whose rows
                follow the drawer's **filters** — and the pair **vanished** at the
                edge where the page disables it. One window of 50, one rule, and
                `onGo` pins rather than navigating: the canvas stays, repainted
                for the run you stepped to. */}
            {RUN_HISTORY_ENABLED && flowId && (
              <RunSwitcher
                flowId={flowId}
                runId={pinnedRunId}
                // A5: a chat turn walks its conversation, not the flow.
                conversationId={pinnedRun.data?.conversation_id}
                size="sm"
                onGo={(id) => editorRun.pin(id)}
              />
            )}
            {/* flow-test-management R5: a test case is saved from a whole
                run — its input, and its final output as suggested checks. */}
            {flowId && runTree.context.runFinished && saveRunAsCase && (
              <SaveRunAsCase flowId={flowId} runId={pinnedRunId} crew={isCrew} />
            )}
            {onTestRun && !runPending ? (
              <button
                type="button"
                onClick={onTestRun}
                className="rounded-btn px-2 py-0.5 text-xs font-semibold text-ink-2 hover:bg-surface-2"
              >
                Re-run
              </button>
            ) : undefined}
          </>
        ) : undefined
      }
    >
      {pinnedRunId ? (
        <RunBody
          runId={pinnedRunId}
          tree={runTree}
          connections={definition.connections}
          expanded={isOverlayMode(runDrawer.mode)}
          /* W7: the editor holds the manifests the canvas paints from, so the
             pane's header tile wears the step's category hue rather than
             drawing grey beside the canvas tile for the same step. */
          manifestOf={manifestOf}
          /* A3 — the one control that can answer the gate, at the drawer's
             scale. The same component `/runs/:id` mounts: the 409 "someone
             already answered" path is subtle, already correct, and a second
             hand-rolled copy is where the two surfaces would first disagree.
             `tabIndex={-1}` so A4's header button has somewhere to land. */
          approval={
            pendingGate ? (
              <div ref={approvalRef} tabIndex={-1} className="outline-none">
                <ApprovalBanner
                  dense
                  runId={pinnedRunId}
                  pending={pendingGate}
                  onAnswered={onGateAnswered}
                  onFocusStep={focusGateStep}
                />
              </div>
            ) : undefined
          }
          /* Bucket 4 — the run-level "whose fault was this", which the drawer
             has never shown. The tree already opens itself on the step that
             threw and the pane prints that step's trace, so what is missing is
             never *where*: it is the classification, the support ref, and the
             `error_details` capture an operator debugging someone else's
             workflow actually wants.

             `dense`, and `onFocusStep` instead of `flowId` — in here the link
             "Open the step that failed" is a navigation to the page you are
             already on. `jumpToFailure` is the ⚑ action E3 already built, which
             reveals the row (possibly inside a sub-flow, where the canvas has
             no tile) *and* pans to the outermost tile standing in for it. One
             behaviour, two entry points, rather than a second dialect of it.

             `inputItems` comes off the tree's **deepest** failure, where the
             page reads the first flat `failed` row. For a failure inside a loop
             body they are different rows, and the deep one is the correct one:
             `input_items` is recorded by the step that was actually iterating. */
          failure={
            pinnedFailure ? (
              <RunFailureBanner
                dense
                failure={pinnedFailure}
                runId={pinnedRunId}
                details={pinnedRun.data?.error_details}
                inputItems={itemsLostToFailure}
                onFocusStep={jumpToFailure}
              />
            ) : undefined
          }
          /* §2.4 — **What the agent did**, the largest gap in the audit and the
             one that matters most for an agent-first product. The pane offers
             it as a view on the rows that have internals and nowhere else; the
             drawer's job is only to hand over the events it fetched. */
          traceEvents={runEvents.data?.items}
          traceLoading={runEvents.isLoading}
          /* C4: a crew run's story is its trace, in parts, not a tree. */
          conversation={isCrew}
          /* F1: and the conversation it is a turn of, read whole. */
          conversationId={pinnedRun.data?.conversation_id ?? null}
          /* Its turns are in the dock's conversation panel when that is shown;
             the drawer then lists this run's steps alone. */
          crewTurns={runConversationShown ? 'own' : 'all'}
          onCrewFocus={onCrewFocus}
          /* B4 — §4.8's fold, the same component `/runs/:id` mounts at the
             foot of its page: what the run cost, what the checks did to it,
             which version ran, what triggered it, where the time went and the
             vendor trace pages it can be opened in. It closes three of this
             bucket's gaps (§2.3, §2.5, §2.6) in one mount, and it fetches
             nothing — everything it draws is a prop.

             Expanded only. Docked, the same two facts a reader would look for
             are already in the headline (B3), and six tiles of run record under
             a 229px body would be the surface competing with the tree instead
             of supporting it. This is the reading room; that is the glance. */
          details={
            detailsVisible && pinnedRun.data ? (
              <RunDetailsFold
                run={pinnedRun.data}
                steps={runTree.steps}
                usage={
                  pinnedUsage ?? {
                    tokens: 0,
                    cost: 0,
                    source: null,
                    unpricedSteps: 0,
                    meteredSteps: 0,
                    pinnedSteps: 0,
                    reusedSteps: 0,
                  }
                }
                traceLinks={Array.isArray(traceLinksQuery.data) ? traceLinksQuery.data : []}
                events={runEvents.data?.items}
              />
            ) : undefined
          }
          /* A nested row's "Open sub-flow" is the same navigation an expanded
             frame's step already offers — one drill-in, not two that differ. */
          onOpenSubflow={onProjectedNodeClick}
          /* Evals-only test data: a pin is a mock of the picked test case,
             set from the workbench's Pin output; the trace only shows it. */
          isPinned={(stepId) => caseMocked.has(stepId)}
        />
      ) : (
        <RunListView
          flowId={flowId}
          list={runList}
          pinnedRunId={pinnedRunId}
          liveRunId={sessionRunId}
          liveConversationIds={liveConversationIds}
          canTestRun={Boolean(onTestRun)}
          onSelect={(runId) => editorRun.pin(runId)}
        />
      )}
    </RunDrawer>
  ) : null;

  return (
    <div
      ref={editorGrid}
      /* `grid-rows-[minmax(0,1fr)]` pins the single row to the container's own
         height. Without it the row is `auto`, so the tallest column's content
         stretched it ~40px past the editor — pushing the bottom of the canvas,
         and with it the read-through strip's second row, below the viewport.
         Invisible until the strip wrapped to two rows; load-bearing since 3.2b
         made those tiles the only route to persona/memory/guardrails. */
      className={cn(
        /* `relative` + `overflow-hidden`: `relative` is what the floating step
           panel and the "Configure step" pill are positioned against, and the
           clip keeps the panel's own contents from widening the page while it
           is sliding off the right edge. Overlays that must escape (Radix menus,
           the node picker, the command palette) are portalled or `fixed`, and
           this box carries no transform, so none of them is caught by it. */
        'relative grid h-full overflow-hidden grid-rows-[minmax(0,1fr)]',
        /* The columns themselves come through `--editor-cols` below — the same
           device `--inspector-w` already uses on this element, and the one
           that keeps the track list out of the class string where Tailwind
           would have to see all eight arms spelled out. */
        'grid-cols-[var(--editor-cols)]',
      )}
      style={
        {
          /* E7: Composer, (crew palette,) canvas, (crew right dock) — computed
             rather than laddered through `grid-cols-[…]` classes, because three
             independent booleans is eight arms and Tailwind cannot compile an
             arbitrary value it never sees spelled out. `editorGridColumns` owns
             the arithmetic and `inspector-layout.test.ts` holds it.

             The step panel is deliberately absent from that list: it floats
             over the canvas, and a reserved band down the right is exactly what
             made it read as a section of the app rather than a card on the
             workflow. The collapsed Composer is still a track (52px, not zero),
             so opening it moves the canvas by the dock's width and no more. */
          '--editor-cols': editorGridColumns({
            chatDockOpen: dockOpen,
            crew: crewChatOffered || runConversationShown,
            /* Nothing docks right any more: the step panel and the member
               drawer float, and the agent drawer that did dock was removed. */
            rightDock: false,
            // `EditorChatDock` renders nothing with neither chat to show.
            noDock: readOnly && !crewChatOffered && !runConversationShown,
          }),
          /* C7: the width the reader dragged the inspector to, overriding the
             `:root` clamp for this editor and everything inside it — the panel
             box, the card, the drawer keyframe, the furniture row and the
             read-through strip's right inset all read the same property, so
             one declaration here moves all of them together and none of them
             learns that a drag exists.

             Omitted, not zeroed, when nothing was dragged: an inline `''` on a
             custom property is still a declaration, and it would shadow the
             clamp with nothing. Undefined leaves `tokens.css` in charge, which
             is what "never dragged" means. */
          '--inspector-w': inspectorWidth === null ? undefined : `${inspectorWidth}px`,
          '--editor-left': `${editorLeftTrackPx({ chatDockOpen: dockOpen, crew: crewChatOffered })}px`,
        } as React.CSSProperties
      }
    >
      {/* E7: first column, first in the DOM. The Composer is the surface you
          describe a change from, and it now stays put while you select the step
          you are describing — the canvas and the step panel are both to its
          right and neither displaces it. */}
      <EditorChatDock
        conversation={
          runConversationShown && pinnedRunId ? (
            <ConversationPanel
              conversationId={pinnedRun.data?.conversation_id ?? null}
              runId={pinnedRunId}
              runStatus={runTree.context.runStatus}
              events={runEvents.data?.items}
              onOpenRun={(id) => editorRun.pin(id)}
            />
          ) : undefined
        }
        onCrewChatLive={onDockChatLive}
        showCrewChat={crewChatOffered}
        /* A viewed run is not a draft: there is nothing for the Composer to
           change (V2). */
        showComposer={!readOnly}
        flowType={definition.flow_type}
        flowId={flowId}
        chatFocusSignal={chatFocusSignal}
        chatHideSignal={chatHideSignal}
        onTestChatShownChange={onTestChatShownChange}
        testMember={testMember}
        publishedVersion={publishedVersion}
        selectedId={selectedId}
        contextSteps={contextSteps}
        getDraft={() => latestDraft.current}
        onComposerApply={onComposerApply}
        onComposerPropose={onComposerPropose}
        onComposerApplyProposal={onComposerApplyProposal}
        onComposerDiscardProposal={onComposerDiscardProposal}
        onComposerHighlight={onComposerHighlight}
        onComposerGoToChange={onComposerGoToChange}
        typeName={typeName}
        onComposerTurnActive={onComposerTurnActive}
        composerBusy={composerBusy}
        onComposerSelectNode={selectNodeById}
        onComposerUndo={undo}
        composerCanUndo={canUndo(history)}
        dockOpen={dockOpen}
        onToggleDock={toggleDock}
      />
      {/* `min-h-0` alongside `min-w-0`: a grid item defaults to `min-height:auto`
          and so refuses to shrink below its content, which let this column
          overflow the editor's grid row by ~40px. Nothing showed until the
          read-through strip wrapped to two rows — its bottom row then sat below
          the viewport, and after 3.2b those tiles are the only way to reach
          persona/memory/guardrails config. */}
      {/* T4.3: the node library rail used to sit here, between the toolbar and
          the canvas — ~170px of header row, wrapping tab row and tile strip,
          open whether or not you were adding a step. It is gone; adding is
          `+`-driven and every `+` opens `AddStepDialog`. */}
      <div className="flex min-h-0 min-w-0 flex-col">
        <div
          ref={wrapperRef}
          className="relative min-h-0 min-w-0 flex-1"
          data-pan-armed={panArmed || undefined}
          /* The pane's cursor is CSS's to decide (index.css) — it has to react
             to `.dragging`, which React Flow owns and does not report here. */
          data-tool={tool}
          data-settling={settling || undefined}
          data-closing={collapsing.size > 0 || undefined}
        >
        <RunProgressBar progress={canvasProgress} />
        {/* The page's floating chrome stops where the step panel begins. The
            canvas is full width again now that the panel floats over it, so a
            layer spanning it would centre the banners across the card and drop
            the right-hand pill cluster (Publish, the run control, the way out
            of focus mode) straight onto the panel's header — which is exactly
            what happened before this layer existed.

            A box that *ends* where the panel begins, not a padded one: the
            containing block for an absolutely positioned child is its
            ancestor's padding box, and a padding box includes its own padding —
            so padding here would inset nothing and every pill would sit exactly
            where it did before. The offset has to move the box's own edge.
            Children then position against it (`inset-x-0`, `right-3`) without
            any of them knowing the panel is there. `inspectorWidthPx` for the
            `var(--inspector-w)`, not the measured width: it is the value the
            panel is drawn at, and being CSS it re-resolves on a window resize
            without this component hearing about it.

            And it moves *with* the drawer, on the same duration and curve: the
            toolbar pill is anchored to this box's right edge, so an untransi-
            tioned offset teleports it the moment a step is selected while the
            panel it is making room for is still sliding in. Everything on this
            ground travels together or the ground is not one thing. */}
        <div
          className={cn(
            'pointer-events-none absolute bottom-0 left-0 top-0',
            'transition-[right] duration-short ease-standard',
          )}
          style={{
            // `panelOpen` is only ever the step panel, now the workbench (D10).
            right: panelOpen ? WORKBENCH_RIGHT : 0,
          }}
        >
          {/* The workbench drawer covers the canvas but a 40 px strip, so the
              floating pills (and banners) would only spill over the Composer.
              The drawer's header carries Test with and the run controls. */}
          {!panelOpen && canvasOverlay}
        </div>
        {/* T4.7: focus mode floats the identity pill at top-left, which is
            where this cluster lives. It moves to the bottom-left rather than
            stacking below the pill — that is where canvas controls sit by
            convention (React Flow's own `<Controls>` shipped there), and the
            bottom-left is the one corner nothing else in this editor claims. */}
        {/* Every control here edits the draft; a viewed run has none (V2).
            Its place goes to the pill that says so (canvas-mode-salience S4). */}
        {readOnly && readOnlyPill && (
          <ReadOnlyCanvasPill
            content={readOnlyPill}
            className={focusMode ? 'bottom-3 left-3' : `left-3 ${FLOAT_TOP_CLASS}`}
          />
        )}
        {!readOnly && (
          <div
            className={cn(
              'absolute z-10 flex items-center gap-1 rounded-full border border-line bg-surface/95 p-1 backdrop-blur',
              focusMode ? 'bottom-3 left-3' : `left-3 ${FLOAT_TOP_CLASS}`,
            )}
          >
            {/* T4.3: with the rail gone this is the standing "add" affordance —
                the one that does not require an edge to hover or an empty canvas
                to be looking at. It rides the existing cluster rather than
                becoming a second floating thing: the canvas already has a pill
                here in both modes, and two competing floating clusters is how a
                chrome diet grows its own chrome back.

                CF1.2: **both** flow types, which is the point. This was gated on
                `flow_type === 'pipeline'` and commented "a crew builds from its
                palette column, not from the catalogue" — one sentence that was
                the entire divergence between the two canvases. The column is
                gone; only the label, the title and which catalogue opens differ,
                and those are vocabulary, which is all `flow_type` is allowed to
                decide. */}
            <Button
              type="button"
              variant="accent"
              size="sm"
              title={isCrew ? 'Add to your crew (/)' : 'Add a step (/)'}
              disabled={frozen}
              onClick={() => openAddCatalogue()}
              icon={<Plus className="h-4 w-4" aria-hidden />}
              className="pointer-coarse:min-h-[44px]"
            >
              {isCrew ? 'Add member' : 'Add step'}
            </Button>
            <span className="mx-0.5 h-4 w-px bg-line" aria-hidden />
            <button
              type="button"
              aria-label="Undo"
              title="Undo (⌘Z)"
              disabled={frozen || !canUndo(history)}
              onClick={undo}
              className="rounded-full p-1.5 text-ink-2 hover:bg-surface-2 disabled:cursor-not-allowed disabled:opacity-40 disabled:hover:bg-transparent"
            >
              <Undo2 className="h-4 w-4" aria-hidden />
            </button>
            <button
              type="button"
              aria-label="Redo"
              title="Redo (⇧⌘Z)"
              disabled={frozen || !canRedo(history)}
              onClick={redo}
              className="rounded-full p-1.5 text-ink-2 hover:bg-surface-2 disabled:cursor-not-allowed disabled:opacity-40 disabled:hover:bg-transparent"
            >
              <Redo2 className="h-4 w-4" aria-hidden />
            </button>
            {/* T3.1. Always on a pipeline canvas, never hidden when it can't
                fire: the disabled tooltip is how an author finds out the action
                exists at all, and then why this particular selection isn't a loop
                body yet. `title` carries the reason verbatim from the pure rule.
                Icon-only (title carries the label) to keep this cluster from
                growing as wide as its longest verb.

                CF4.1 — pipeline-only, and genuinely so: the action takes a
                *selection of steps* and moves them into a sub-workflow that runs
                once per item. A crew's canvas holds a lead and its delegates, not
                a run of steps to lift out, so there is nothing here for the rule
                to be true of. This is the one gate in the cluster `flow_type` is
                deciding *behaviour* with rather than vocabulary. */}
            {definition.flow_type === 'pipeline' && (
              <>
                <span className="mx-0.5 h-4 w-px bg-line" aria-hidden />
                <button
                  type="button"
                  aria-label={extracting ? 'Moving into a loop…' : 'Move into a loop'}
                  title={
                    extraction.ok
                      ? 'Move into a loop — run these steps once per item, in a loop of their own'
                      : extraction.reason
                  }
                  disabled={frozen || extracting || !extraction.ok}
                  onClick={() => void moveIntoLoop()}
                  className="rounded-full p-1.5 text-ink-2 hover:bg-surface-2 disabled:cursor-not-allowed disabled:opacity-40 disabled:hover:bg-transparent"
                >
                  <Repeat2 className="h-4 w-4" aria-hidden />
                </button>
              </>
            )}
          </div>
        )}
        {/* The same action at the pointer. One item, because one action is all
            the canvas has — a menu that only ever shows what it can do beats a
            list of greyed-out verbs. */}
        {menuAt && (
          <div
            className="absolute z-20 min-w-[210px] rounded-md border border-line bg-surface p-1 shadow-pop"
            style={{ left: menuAt.x, top: menuAt.y }}
            role="menu"
          >
            <button
              type="button"
              role="menuitem"
              title={extraction.ok ? undefined : extraction.reason}
              disabled={frozen || extracting || !extraction.ok}
              onClick={() => void moveIntoLoop()}
              className="flex w-full items-center gap-2 rounded px-2 py-1.5 text-left text-sm font-medium text-ink-2 hover:bg-surface-2 disabled:cursor-not-allowed disabled:opacity-40 disabled:hover:bg-transparent"
            >
              <Repeat2 className="h-[14px] w-[14px] shrink-0" aria-hidden />
              Move into a loop
            </button>
            {/* T2.9: the third way into expansion, after the tile's pill and
                double-tap. A menu that only lists what it can do beats a list
                of greyed-out verbs, so this appears only on a step that has a
                child flow to show. */}
            {menuStep && (
              <button
                type="button"
                role="menuitem"
                onClick={() => {
                  toggleExpanded(menuStep.id);
                  setMenuAt(null);
                }}
                className="flex w-full items-center gap-2 rounded px-2 py-1.5 text-left text-sm font-medium text-ink-2 hover:bg-surface-2"
              >
                <Repeat2 className="h-[14px] w-[14px] shrink-0" aria-hidden />
                {expandedSteps.has(menuStep.id) ? 'Collapse sub-workflow' : 'Expand sub-workflow'}
              </button>
            )}
            {!extraction.ok && (
              <p className="max-w-[260px] px-2 pb-1 pt-0.5 text-xs leading-snug text-ink-3">
                {extraction.reason}
              </p>
            )}
          </div>
        )}
        {/* Send plan S7a: the run's mode for the whole flow, in the strip the
            composer and propose pills use — which win it when they are up. */}
        {runBanner && !planning && !composerBusy && !(proposalView && !isEmptyOverlay(proposalView)) && (
          <RunModeBanner banner={runBanner} className={focusMode ? 'top-[60px]' : FLOAT_TOP_CLASS} />
        )}
        {/* resume-plan D15: while the run panel holds a plan, the canvas says
            nothing has run yet. It takes the run mode's place in the strip:
            the plan's rows already say what sends. */}
        {planning && !composerBusy && !(proposalView && !isEmptyOverlay(proposalView)) && (
          <div
            data-testid="run-plan-flag"
            className={cn(
              'absolute left-1/2 z-10 flex -translate-x-1/2 items-center gap-2 rounded-full border border-dashed border-line-2 bg-surface/95 px-3.5 py-1 text-sm text-ink-2 backdrop-blur',
              focusMode ? 'top-[60px]' : FLOAT_TOP_CLASS,
            )}
          >
            <span>
              Planning a run{runPlan?.startName ? <> from <b className="font-semibold text-ink">{runPlan.startName}</b></> : null}: nothing
              has run yet
            </span>
          </div>
        )}
        {composerBusy && (
          <div
            className={cn(
              'absolute left-1/2 z-10 flex -translate-x-1/2 items-center gap-2 rounded-full border border-line bg-surface/95 py-1 pl-3.5 pr-1.5 text-sm text-ink-2 backdrop-blur',
              // Clears the floating pills, which own the top strip in focus mode.
              focusMode ? 'top-[60px]' : FLOAT_TOP_CLASS,
            )}
          >
            <span className="animate-pulse">Composer is editing</span>
            <button
              type="button"
              className="rounded-full px-2 py-0.5 text-sm font-medium text-ink-2 hover:bg-surface-2"
              onClick={() => composerStop.current?.()}
            >
              ⏹ Stop
            </button>
          </div>
        )}
        {/* B1's propose bar. It deliberately carries **no Apply button**: the
            decision belongs beside the list of what would change, and two
            Apply buttons in one editor is two places to learn, one of which
            asks you to approve a set of edits you cannot see from there. So
            this says what is on the canvas and points at where to decide —
            opening the dock when it is closed, because otherwise it would be
            pointing at something that is not on screen. */}
        {proposalView && !isEmptyOverlay(proposalView) && !composerBusy && (
          <div
            data-testid="propose-bar"
            className={cn(
              'absolute left-1/2 z-10 flex -translate-x-1/2 items-center gap-2 rounded-full border border-compose-soft-2 bg-surface/95 py-1 pl-3.5 pr-1.5 text-sm text-ink-2 shadow-sm backdrop-blur',
              focusMode ? 'top-[60px]' : FLOAT_TOP_CLASS,
            )}
          >
            <span className="font-semibold text-compose-ink">
              ✦ {proposalChangeCount === 1 ? '1 change' : `${proposalChangeCount} changes`} proposed
            </span>
            <span className="text-ink-3">· shown dashed</span>
            <button
              type="button"
              className="rounded-full px-2 py-0.5 text-sm font-semibold text-ink-2 hover:bg-surface-2"
              onClick={() => {
                if (!dockOpen) toggleDock();
              }}
            >
              Decide in the Composer
            </button>
          </div>
        )}
        {/* An edge's "+" is drawn deep inside React Flow's own edge layer, so
            the request comes back up by context rather than through a dozen
            props. `null` while the composer holds the freeze — the affordance
            is already hidden, this is the second lock. */}
        <EdgeInsertContext.Provider value={frozen ? null : setInsertTarget}>
        <CanvasActionsProvider value={canvasActions}>
        <ReactFlow
          // Member nodes are dispatched to `MemberNode` by their `type` string
          // at runtime; the cast keeps React Flow's node generic as `CanvasNode`
          // so `onNodesChange` (which only ever touches real state) stays typed.
          nodes={displayNodes as CanvasNode[]}
          edges={displayEdges}
          /* D4: with the sub-workflow cap at 100, two expanded frames can put
             more tiles on this canvas than any hand-built flow ever had. Past
             the threshold React Flow culls what is off-screen.

             Derived rather than always-on, deliberately. It costs a per-node
             visibility check every viewport change, which a 20-node canvas does
             not need, and it interacts badly with `fitView` measuring nodes
             that have not been painted yet — the auto-fit on expand is exactly
             that case. The common canvas keeps the simpler path. */
          onlyRenderVisibleElements={displayNodes.length > CULL_THRESHOLD}
          nodeTypes={NODE_TYPES}
          edgeTypes={EDGE_TYPES}
          onNodesChange={handleNodesChange}
          onEdgesChange={handleEdgesChange}
          onConnect={onConnect}
          onConnectEnd={onConnectEnd}
          onReconnect={onReconnect}
          /* The grab area at each end of an edge. React Flow's default 10px is
             tuned for a canvas of bare dots; these tiles carry their own ports
             within a few pixels of the anchor, so a little more room is the
             difference between grabbing the arrow and grabbing the handle
             beside it. */
          reconnectRadius={18}
          onNodeDragStart={onNodeDragStart}
          onNodeDragStop={onNodeDragStop}
          onBeforeDelete={onBeforeDelete}
          onNodesDelete={onNodesDeleteHealed}
          onEdgesDelete={onDeleteCommit}
          onSelectionChange={onSelectionChange}
          /* T3.1: right-click on a step, on a multi-node selection, or on the
             canvas all reach the same one-item menu; any left click dismisses
             it. `multiSelectionKeyCode` is React Flow's default (⌘/Ctrl-click)
             and box-select is Shift-drag — both already work here, so the
             selection this action reads needs no new wiring. */
          onNodeContextMenu={(event, node) => openMenu(event, node.id)}
          onSelectionContextMenu={(event) => openMenu(event)}
          onPaneContextMenu={(event) => openMenu(event as ReactMouseEvent)}
          /* Clicking bare canvas lets go of everything, which is what every
             other canvas does and what a click on nothing means. Said outright
             rather than left to React Flow's own pane deselect, because that
             one reaches only the nodes it holds state for — a projected child
             step is re-made from `selectedIds` every render, so it is only
             released if this releases it. `clearSelection` is the same helper
             Escape's `selection` layer uses (E6); the panel stays as it is,
             since closing it is a separate gesture (T1.1). */
          onPaneClick={() => {
            setMenuAt(null);
            clearSelection();
            /* Out of the panel entirely: the drawer shuts *and* it lets go of
               the step it was bound to. Closing without releasing would leave a
               panel that reopens onto a step nobody is looking at any more. */
            closePanelNow();
          }}
          /* A click selects, and that is all it does. It used to also (re)open
             the step panel, which made every pass over the canvas — picking a
             step out to read it, starting a marquee, ⌘-clicking a second tile —
             throw a drawer open over the workflow being looked at. Opening is
             now only what asks for it: double-click, the tile's pencil, edit
             mode, ⌘K, the run banner. All of them go through `openNodePanel`.

             T2.10 used to send a click inside a frame straight to the child
             editor, because the preview was read-only and a click had nothing
             else it could mean. Under D1 it does: a child's steps are selected
             and configured here. Drilling in survives as the frame header's own
             link, which is now the deliberate way out rather than the only way
             to edit. */
          /* A click selects, and selecting is all it does to the *drawer*: it
             does not open a shut panel, and it does not close an open one.
             What it does change is what an already-open panel is showing, and
             that falls out of `panelId` following the selection rather than
             from anything here. Leaving is deliberate: the pane, or the panel's
             own close button. */
          onNodeClick={() => setMenuAt(null)}
          isValidConnection={isValidConnection}
          /* Soft freeze (§20.3): a drag mid-turn is silently thrown away —
             the composed definition carries the worker's own layout and is
             applied as-is — and its drag-stop commit would sit between the
             pre-turn canvas and the turn's commit, costing the single-⌘Z
             guarantee. */
          nodesDraggable={!frozen}
          /* Soft freeze (§20.3): `null` unbinds the delete keys outright, so a
             stray Backspace mid-turn cannot remove a node the composer is
             about to hand back in its definition. */
          deleteKeyCode={frozen ? null : ['Backspace', 'Delete']}
          /* Edges get their own token, not `--line-2`: that is a *border*
             colour, and once tiles carry borders of their own an edge drawn in
             the same value stops reading as a connection. */
          defaultEdgeOptions={{ style: { stroke: 'var(--edge)', strokeWidth: 2 } }}
          /* The line you drag while making — or re-aiming — a connection. It was
             React Flow's default bezier, on a canvas where every settled edge
             turns at right angles over a 12px corner (`DataEdge`): the drawing
             gesture looked nothing like its own result, and the moment of
             release was a visible snap. Same routing and same weight, so the
             line you are dragging is already the edge you are about to get. */
          connectionLineType={ConnectionLineType.SmoothStep}
          connectionLineStyle={{ stroke: 'var(--edge)', strokeWidth: 2 }}
          /* Pan/zoom conventions, matching Figma / Miro / tldraw / n8n and
             React Flow's own defaults. The pointer is the resting tool: a plain
             click on blank canvas *deselects* (which the inspector's empty
             state depends on), so left-drag is deliberately not a pan.
             `[1]` = middle mouse button; space-hold is `panActivationKeyCode`.
             With `panOnScroll` on, a two-finger scroll pans and React Flow's
             own wheel handler zooms at the pointer under the zoom activation
             key — so `zoomActivationKeyCode` is pinned here rather than left
             to a platform default, and `zoomOnScroll` is deliberately *not*
             touched (it only gates the wheel filter, which `panOnScroll`
             already owns).

             Panning is now per-mode (`canvas-tool.ts`) rather than the fixed
             `[1]`. Hand and edit bind the left button; select gives it to the
             marquee and pushes panning back to the middle. The deselect the old
             rule protected survives either way: React Flow fires `onPaneClick`
             on a zero-distance drag, so a *click* on blank canvas still clears
             the selection while a *drag* pans. Space-hold and Shift-drag are
             overrides in every mode. */
          panOnDrag={toolGestures.panOnDrag}
          selectionOnDrag={toolGestures.selectionOnDrag}
          panActivationKeyCode="Space"
          panOnScroll
          zoomActivationKeyCode={['Meta', 'Control']}
          /* No React Flow attribution on either
             canvas, the same as RunMap. */
          proOptions={{ hideAttribution: true }}
          fitView
          fitViewOptions={{ maxZoom: 1 }}
          /* T2.9: double-tap expands a child-flow step. React Flow's own
             double-click zoom would fire underneath it, so it goes — the zoom
             controls and pinch both still work, and nothing else on this
             canvas used double-click. */
          zoomOnDoubleClick={false}
          onNodeDoubleClick={onNodeDoubleClick}
          /* E3: a user pan or zoom switches Follow run off. React Flow hands
             the source event here and `null` for its own transitions, which is
             what keeps `fitView` from switching off the thing that called it. */
          onMoveStart={onMoveStart}
          /* React Flow's default floor of 0.5 is too close for a workflow of
             any size: you can never get far enough out to see its shape, which
             is the one thing the tile redesign is for. 0.25 was roughly where a
             30-step flow fits a laptop screen — and it's the range the label
             pills collapse in (`LABEL_COLLAPSE_ZOOM`), which is dead code at a
             0.5 floor.

             D4 extends the same argument. With the sub-workflow cap at 100, an
             expanded frame can hold a graph larger than the parent, and 0.25 is
             not far enough out for the auto-fit to frame it: `fitView` would
             clamp, the frame would overflow the screen, and there would be no
             way to zoom out further. */
          minZoom={0.1}
          /* W2.6: the canvas ground splits off from `--page` into its own
             `--canvas-bg` — the mock's backdrop is a hair cooler/darker than
             every other surface in the app. This has to be an inline style,
             not a `bg-*` class: React Flow injects its own `<style>` tag at
             runtime setting `.react-flow { background-color: var(--xy-
             background-color, ...) }`, which ties with any Tailwind utility
             class on specificity and wins on DOM order (verified live — a
             `bg-canvas` class here computed to the default transparent).
             Inline `style` beats both. */
          style={{ backgroundColor: 'var(--canvas-bg)' }}
        >
          {/* Dot grid: 32px gap, 2.2px dots — looser than W2.5's 22px module but
              not as sparse as 44; heavier marks keep the ground readable. */}
          <Background variant={BackgroundVariant.Dots} gap={32} size={2.2} color="var(--canvas-dot)" />
          <CanvasFurniture
            selectedId={selectedId}
            showMiniMap={showMiniMap}
            /* E3/E4: the run cluster, the legend and the minimap's run colours
               all appear on the same condition the drawer does — there is a run
               to talk about, this session's or the flow's last. */
            hasRun={Boolean(pinnedRunId)}
            runningId={runningId}
            followRun={followRun}
            onFollowRunChange={setFollowRun}
            onJumpToFailure={runTree.failure ? jumpToFailure : null}
            /* Clear of the floating step panel. `var(--inspector-w)` rather
               than the measured width: it is the same value the panel is drawn
               at, and being CSS it re-resolves on a resize without this
               component hearing about it. */
            rightInset={panelOpen ? 'var(--inspector-w)' : `${FLOAT_INSET_PX}px`}
            tool={tool}
            onToolChange={setTool}
          />
        </ReactFlow>
        </CanvasActionsProvider>
        </EdgeInsertContext.Provider>
        {/* CF1.4: both flow types. The carve-out that kept this off a crew
            cited the sidebar palette's own empty state as the competing one,
            and CF1.3 deleted that palette. An empty crew canvas is a crew with
            no lead; a crew with a lead and no members is not empty, and the
            dashed ghost on the canvas speaks for that state instead. */}
        {nodes.length === 0 && (
          <EmptyCanvasState
            flowType={isCrew ? 'crew' : 'pipeline'}
            onAddStep={() => openAddCatalogue()}
          />
        )}
        {insertHint && (
          /* Bottom-centre, above the attribution and clear of the furniture in
             the opposite corner. It stays until the step is wired or dismissed:
             this is an unfinished edit, not a notification, and a toast that
             times out would leave a silently disconnected flow behind. */
          <div
            role="status"
            className="absolute bottom-4 left-1/2 z-10 flex -translate-x-1/2 items-center gap-2 rounded-full border border-line bg-surface/95 py-1.5 pl-3.5 pr-1.5 text-sm text-ink-2 backdrop-blur"
          >
            <span>
              <strong className="font-semibold text-ink">{insertHint.name}</strong> has more than
              one output — connect one to{' '}
              <strong className="font-semibold text-ink">{insertHint.targetId}</strong> to continue.
            </span>
            <button
              type="button"
              aria-label="Dismiss"
              onClick={() => setInsertHint(null)}
              className="rounded-full px-2 py-0.5 text-sm text-ink-3 hover:bg-surface-2 hover:text-ink-2"
            >
              ✕
            </button>
          </div>
        )}
        {/* A1: the per-node output used to float here, over the canvas foot,
            and it now renders inside the run drawer instead. That also settles
            W3's collision with the read-through strip by removing one of the
            two things that were competing for this corner — the strip keeps it
            outright, and the output has a home of its own. */}
        </div>
        {/* Docked or collapsed: a real row of the canvas column, so the graph
            shrinks to make room rather than hiding under a sheet — and one
            panel-width short of the column's right edge whenever a step is
            open, so the step panel can run to the floor beside it. */}
        {!isOverlayMode(runDrawer.mode) && runDrawerElement}
      </div>
      {/* Expanded: mounted against the editor grid instead, which is what lets
          it cover the side panel as well as the canvas. */}
      {isOverlayMode(runDrawer.mode) && runDrawerElement}
      {/* C3's mount point. `display: contents` so it is not a grid track of its
          own — what portals into it positions against this grid, which is the
          whole point of the arrangement. Empty whenever no overlay is open. */}
      <div ref={setOverlayHost} className="contents" />
      {/* T4.3: one dialog, every question. "What can I add?" (the floating Add
          step, the empty-canvas CTA, ⌘K) and "what goes *here*?" (an edge's +)
          are the same catalogue, the same search and the same keyboard, plus
          the eligibility rule for the position — and where the step lands comes
          from which affordance opened this, not from a second component. A
          second browsing UI for the second question is how you end up with two
          things to learn and two places for a bug to live. */}
      <AddStepDialog
        open={
          pickerOpen ||
          insertTarget !== null ||
          addAfterId !== null ||
          replaceId !== null ||
          portDropTarget !== null
        }
        onClose={() => {
          setPickerOpen(false);
          setPickerQuery(undefined);
          setInsertTarget(null);
          setAddAfterId(null);
          setReplaceId(null);
          setPortDropTarget(null);
        }}
        manifests={manifests}
        excludeTypes={CREW_LEAD_TYPES}
        initialQuery={pickerQuery}
        title={
          replaceId
            ? `Replace ${replaceId} with…`
            : portDropTarget
              ? `Connect a step to ${portDropTarget.source}`
              : insertTarget
              ? `Insert a step between ${insertTarget.source} and ${insertTarget.target}`
              : undefined
        }
        eligibility={
          replaceId
            ? replaceEligibility(edges, replaceId)
            : portDropTarget
              ? dropEligibility
              : insertTarget
                ? insertEligibility
                : undefined
        }
        onPick={
          replaceId
            ? (manifest) => replaceStep(replaceId, manifest)
            : portDropTarget
            ? (manifest) => dropStep(portDropTarget, manifest)
            : insertTarget
            ? (manifest) => insertIntoEdge(insertTarget, manifest)
            : addAfterId
              ? (manifest) => addAfterStep(addAfterId, manifest)
              : onPaletteAdd
        }
      />
      {/* CF1.1: the same room, a different catalogue. A crew's `+` asks "who
          joins this crew?" and a pipeline's asks "what happens next?", which
          are different questions with different answers — but they are the same
          *gesture*, so they are the same dialog with two adapters over it
          rather than two browsing UIs to learn. */}
      <AddMemberDialog
        open={memberPickerOpen}
        onClose={() => {
          setMemberPickerOpen(false);
          setPickerQuery(undefined);
        }}
        definition={definition}
        manifests={manifests}
        onPick={onCrewPick}
        initialQuery={pickerQuery}
      />
      <NewMemberAgentDialog
        open={newMemberAgentOpen}
        onClose={() => setNewMemberAgentOpen(false)}
        onCreated={addCrewMember}
      />
      {settingsHistoryFor && onRestoreStep && (
        <StepSettingsHistory
          flowId={flowId}
          nodeId={settingsHistoryFor}
          current={latestDraft.current.nodes.find((node) => node.id === settingsHistoryFor) ?? null}
          onRestore={onRestoreStep}
          onClose={() => setSettingsHistoryFor(null)}
        />
      )}
      <CommandPalette
        open={paletteOpen}
        onClose={() => setPaletteOpen(false)}
        commands={commands}
        /* A query that matched no command is handed to the picker rather than
           dropped — the words were almost always a step name. */
        onSearchSteps={openAddCatalogue}
        onSearchEverywhere={openGlobalSearch}
      />
      {/* T2.6: the panel's reference controls link into the child flow, and the
          trail they carry has to name the flow they are leaving and where its
          canvas was sitting. Only the canvas knows both, so it provides them
          here rather than every control taking three more props. */}
      <DrillInProvider
        flowId={flowId}
        flowName={flowName ?? 'Workflow'}
        trail={trail ?? EMPTY_TRAIL}
        stepId={selectedId ?? undefined}
        getViewport={getViewport}
      >
      <AgentDriftContext.Provider value={agentDrift}>
      <EditorSidePanel
        onMemberChatLive={onMemberChatLive}
        overlayHost={overlayHost}
        canvasPane={canvasPane}
        inboundSources={inboundSources}
        showCrewChat={showCrewChat}
        memberChat={crewChatOffered}
        proposedEdit={panelId ? proposalView?.edits.get(panelId) : undefined}
        composerBusy={frozen}
        readOnlyNote={readOnly ? VIEWING_RUN_NOTE : undefined}
        caseBand={caseBand}
        runDataBand={runDataBand}
        caseScope={caseScope}
        casePin={casePin}
        flowId={flowId}
        selected={selected}
        selectedId={panelId}
        selectedMember={selectedMember}
        upstreamNames={upstreamNames}
        upstreamSteps={upstreamSteps}
        runId={pinnedRunId ?? undefined}
        pinnedData={pinnedData}
        onTriggerDataChange={readOnly ? undefined : onTriggerDataChange}
        onAddTrigger={readOnly ? undefined : () => openAddCatalogue('trigger')}
        onParamChange={onParamChange}
        onParamInput={onParamInput}
        onParamCommit={onParamCommit}
        onCredentialChange={onCredentialChange}
        onMemberInput={onMemberInput}
        onMemberModelChange={onMemberModelChange}
        onMemberCommitPatch={onMemberCommitPatch}
        onMemberRemove={onMemberRemove}
        /* Only where there is a crew chat to focus. A pipeline has no member
           panel at all, but the guard is on the thing the button *reaches*
           rather than on the flow type, so a canvas that stops mounting the
           chat stops offering the verb rather than offering a dead one. */
        onMemberTest={crewChatOffered ? onMemberTest : undefined}
        onMemberClose={closePanelNow}
        onRunFrom={onRunFrom}
        /* A child is run *by its parent*, never from here — and the call would
           post a `sub:` id to the run API, which names no step the server has
           ever heard of. Disabled with the reason shown, which is how an author
           finds out the rule rather than a control that silently vanishes. */
        runFromDisabledReason={
          selectedChild
            ? `This step belongs to ${selectedChild.childName}. Run the workflow that calls it.`
            : undefined
        }
        sendPlanSteps={selectedChild ? undefined : sendPlanSteps}
        runPending={runPending}
        /* §6: the **child's** variables when a child's step is selected. This is
           the one that fails silently — a panel offering the parent's list looks
           entirely normal and sends you to write an expression against a
           variable that does not exist where the step runs. */
        variables={selectedChild ? (selectedChild.definition.variables ?? []) : variables}
        onEditVariables={onEditVariables}
        /* And withheld for a child's step, for the same reason the list above
           is swapped: the callback edits *this* canvas's draft, so declaring
           from inside a sub-workflow would add the variable to the wrong
           document. The notice then offers Flow settings, which is where it
           sent everyone before. */
        onDeclareVariable={selectedChild ? undefined : onDeclareVariable}
        stepOrderIds={stepOrderIds}
        flowName={flowName}
        flowBarHidden={focusMode}
        onSelectStep={selectFromPanel}
        onAddMember={isCrew ? () => openAddCatalogue() : undefined}
        getDefinition={getDefinition}
        onContinueFrom={selectedChild ? undefined : onContinueFrom}
        onResumeFrom={selectedChild ? undefined : onResumeFrom}
        rail={selectedId && !selectedChild ? railFor(selectedId, edges) : undefined}
        onRestoreConfig={selectedChild ? undefined : onRestoreConfig}
        changedSinceRun={selectedId ? changedSinceRun.has(selectedId) : false}
        inputStale={selectedId ? staleInputs.has(selectedId) : false}
        runChange={selectedRunChange}
        runPlan={runPlanPanel}
        runPlanSignal={runPlan?.openSignal}
        onRefreshInput={
          onRunFrom && pinnedRunId
            ? (sourceId) => onRefreshInput?.(sourceId, pinnedRunId)
            : undefined
        }
        otherRunningStep={otherRunningStep}
        onStopAndRun={
          onStopAndRun && panelId ? () => onStopAndRun(panelId) : undefined
        }
        downstreamCount={selectedChild ? 0 : downstreamCount}
        /* Which flow this step belongs to. A step panel that looks identical
           whether you are editing this workflow or one nested inside it is how
           somebody edits the wrong workflow. */
        belongsToFlow={selectedChild?.childName}
        onRunScopeHover={onRunScopeHover}
        onSettingsChange={onSettingsChange}
        onNoteInput={onNoteInput}
        onNoteCommit={onNoteCommit}
        /* The stream first, the fetched rows behind it.
           `live` covers only a run *this session started*, so on its own it left
           the panel blank for every pinned run: the status chip and the run
           banner said nothing while the tiles beside them were fully painted,
           because those read `canvasFacts` off the fetched rows. `nodeStates` is
           that same record in the panel's shape.
           Live still wins where it has an answer — it is ahead of the 1.5 s poll
           and it is the only source carrying the client-stamped `startedAt` the
           running banner ticks from. */
        selectedRunState={
          panelId ? (live?.nodes[panelId] ?? runTree.nodeStates.get(panelId)) : undefined
        }
        /* P0.3: `undefined` while no run is in view — the chip's "not run yet".
           Once one is, §6.2's terminal statuses are the ones that mean over.
           With a run pinned and no stream, the tree's own verdict is the
           answer: it reads the run record, where `live` was never opened. */
        selectedRunFinished={
          live ? !isRunInFlight(live.status) : pinnedRunId ? runTree.context.runFinished : undefined
        }
        /* Structural editing inside a frame is phase 6's, and these are exactly
           that: duplicate and delete change the child's shape, and a rename is a
           refactor of every `$node("…")` in the child. Dropping the callbacks
           hides the controls rather than offering three buttons that would
           write to the wrong document. */
        onDuplicateNode={panelId && !selectedChild ? onDuplicateNode : undefined}
        onReplaceNode={panelId && !selectedChild && !isCrew ? onReplaceNode : undefined}
        onDeleteNode={panelId && !selectedChild ? onDeleteNode : undefined}
        /* Draft history is per flow; a child's step has its own flow's history,
           which this canvas's restore would write to the wrong document. */
        onSettingsHistory={
          panelId && !selectedChild && onRestoreStep ? () => setSettingsHistoryFor(panelId) : undefined
        }
        stepHistory={stepHistory}
        onRenameNode={panelId && !selectedChild ? onRenameNode : undefined}
        /* The names already taken — in the document the step actually lives in,
           so a clash is judged against the right flow. */
        nodeIds={selectedChild ? (selectedChild.definition.nodes ?? []).map((n) => n.id) : nodeIdList}
        reopenSignal={inspectorReopen}
        closeSignal={inspectorClose}
        onPanelOpenChange={setPanelOpen}
        publishedVersion={publishedVersion}
        onInspectorWidthChange={setInspectorWidth}
      />
      </AgentDriftContext.Provider>
      </DrillInProvider>
    </div>
  );
}

export function FlowCanvas(props: FlowCanvasProps) {
  return (
    <ReactFlowProvider>
      <FlowCanvasInner {...props} />
    </ReactFlowProvider>
  );
}

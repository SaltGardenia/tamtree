/**
 * /flows/:id/edit — the pipeline canvas over a persisted draft.
 * Loads the flow's draft definition, saves edits back with PUT, and runs
 * the draft ("Run"): POST …/test-run then live events over
 * SSE drive the node status rings and the per-node output drawer.
 */

import { keepPreviousData, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import {
  ArrowLeft,
  ArrowUpRight,
  CircleHelp,
  Download,
  FileCode2,
  FlaskConical,
  History,
  LayoutDashboard,
  Maximize2,
  MessageSquare,
  Minimize2,
  Moon,
  MoreHorizontal,
  Pencil,
  Play,
  RotateCcw,
  RotateCw,
  Settings,
  Share2,
  Sun,
  Upload,
} from 'lucide-react';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { RunDrawerMode } from '../../editor/rundrawer/drawer-layout';
import { Link, useLocation, useNavigate, useParams, useSearchParams } from 'react-router';

import { TemplateOriginChip } from '../../components/TemplateOriginChip';
import { ExportWorkflowDialog } from '../../components/templates/ExportWorkflowDialog';
import { PublishTemplateModal } from '../../components/templates/PublishTemplateModal';
import { StopRunDialog } from '../../components/runs/StopRunDialog';
import {
  Button,
  ConfirmDialog,
  Menu,
  MenuContent,
  MenuItem,
  MenuSeparator,
  MenuTrigger,
  Modal,
  Popover,
  PopoverContent,
  PopoverTrigger,
  useToast,
  Tooltip,
} from '../../components/ui';
import { useShellMode } from '../../layouts/AppShell';
import { useTheme } from '../../lib/ui/theme';
import { useRecordOpen } from '../../lib/api/search';
import {
  AUTOSAVE_DEBOUNCE_MS,
  AUTOSAVE_ENABLED,
  DraftSaveContext,
  SaveStatus,
  type SaveState,
} from '../../editor/publish/SaveStatus';
import { resetEditorLayout, useFocusMode } from '../../editor/editor-prefs';
import { trailCrumbs, type DrillInState, type TrailStep } from '../../editor/subflow/drill-in';
import {
  cannotDryRun,
  sendingSteps,
} from '../../editor/run/send-plan';
import { FLOAT_TOP_CLASS } from '../../editor/steppanel/inspector-layout';
import type { ChildDraft } from '../../editor/canvas/EditorSidePanel';
import { FlowCanvas } from '../../editor/canvas/FlowCanvas';
import { FlowSettingsDialog } from '../../editor/FlowSettingsDialog';
import { cn } from '../../lib/ui/utils';
import { GateStatusBanner } from '../../editor/run/GateStatusBanner';
import { diffDefinitions } from '../../editor/history/diff';
import { DiffList } from '../../editor/history/DiffList';
import { EditLockBand } from '../../editor/publish/EditLockBand';
import { StaleDraftBand } from '../../editor/publish/StaleDraftBand';
import { lockFromRefusal, useEditLock } from '../../editor/publish/useEditLock';
import { useCan } from '../../lib/session';
import { LiveStatusChip } from '../../editor/run/LiveStatusChip';
import { ModeChip } from '../../editor/ModeChip';
import { liveTriggerNames } from '../../editor/live-triggers';
import { draftChangeCount, PublishControls } from '../../editor/publish/PublishControls';
import { activateAfterPublish, activationOnGateSettled, PublishNoteDialog } from '../../editor/publish/PublishNoteDialog';
import { VersionHistoryDialog, type HistoryTab } from '../../editor/history/VersionHistoryDialog';
import {
  conversionEligibility,
  crewFromPipelineDefinition,
  oppositeKind,
  pipelineFromCrewDefinition,
  pipelineRunnerAgent,
} from '../../editor/conversion';
import { blockingLint, type FlowLintIssue } from '../../editor/flow-lint';
import { FlowIssuesBanner } from '../../editor/FlowIssuesBanner';
import { applyRunEvent, newRunProgress, type RunProgress } from '../../editor/run/run';
import { RunChip, runChipStatus } from '../../editor/run/RunChip';
import { SaveRunAsCaseDialog } from '../../editor/publish/SaveRunAsCase';
import { ViewedRunWithoutCanvas } from '../../editor/run/ViewedRunWithoutCanvas';
import { runAffordance } from '../../editor/run/run-affordance';
import { testRunInput, triggerFixture } from '../../editor/test-data/test-data';
import { showRunChip, toolbarLayout } from '../../editor/canvas/toolbar-layout';
import { TestsMenu } from '../../editor/steppanel/CaseStrip';
import { forgetStepData } from '../../editor/steppanel/flow-data';
import { useTestWith } from '../../editor/test-data/use-test-with';
import {
  flowSuitesKey,
  getFlowSuites,
  pinsToDefaultCase,
  triggerEvalRunOn,
} from '../../lib/api/evals';
import { isDialogOpen } from '../../lib/ui/dialog-stack';
import { isRunInFlight, shortRunId, useEditorRun } from '../../editor/run/use-editor-run';
import {
  compileRows,
  planRows,
  rowOutcome,
  type PlanEntry,
  type PlanPhase,
  type PlanRow,
  type RowChoices,
} from '../../editor/run/run-plan-rows';
import { CanvasModeFrame, CanvasModeStrip, type CanvasMode } from '../../editor/canvas/CanvasModeStrip';
import type {
  FlowDefinition,
  FlowSettings,
  NodeManifest,
  PinnedItem,
  VariableSpec,
} from '../../editor/types';
import { usePageHeader } from '../../layouts/AppShell';
import { useRunStream } from '../../hooks/useRunStream';
import { createAgent, deleteAgent } from '../../lib/api/agents';
import { api, ApiError, runTriggerErrorMessage } from '../../lib/api/api';
import { DOCS_BASE } from '../../lib/docs';
import { parseFlowIssues } from '../../lib/flows/flow-issues';
import {
  activateFlow,
  cancelRun,
  createFlow,
  deactivateFlow,
  getFlow,
  getAgentDrift,
  getFlowVersion,
  type AgentDrift,
  getNodeOutput,
  getRun,
  getRunDefinition,
  listRuns,
  publishFlow,
  restoreDraftRevision,
  restoreDraftStep,
  restoreFlowVersion,
  getRunPlan,
  getRunSteps,
  RUN_STEP_PATH_SEP,
  startTestRun,
  type PublishStatus,
  type TestRunOptions,
  updateFlow,
  waitingDigestItems,
  type StudioFlow,
} from '../../lib/api/flows';
import { getJudgeProfile, judgeUnusable } from '../../lib/api/guardrails';
import { listModelProfiles } from '../../lib/api/models';
import { listPolicies } from '../../lib/api/policies';
import { starterDefinitionFor } from './FlowsPage';

/** The editor title was read-only, so the only way to
 *  rename a flow was the settings-error-handler dialog or an out-of-band API
 *  call. Click to edit; Enter/blur commits a real change, Escape reverts. */
function EditableFlowName({
  name,
  onRename,
}: {
  name: string;
  onRename: (name: string) => void;
}) {
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(name);

  useEffect(() => {
    if (!editing) setDraft(name);
  }, [name, editing]);

  if (!editing) {
    return (
      <button
        type="button"
        aria-label="Rename workflow"
        title="Rename"
        className="max-w-[280px] truncate rounded px-1 text-base font-[650] text-ink hover:bg-surface-2"
        onClick={() => setEditing(true)}
      >
        {name}
      </button>
    );
  }

  const commit = () => {
    setEditing(false);
    const trimmed = draft.trim();
    if (trimmed && trimmed !== name) onRename(trimmed);
  };

  return (
    <input
      autoFocus
      aria-label="Workflow name"
      value={draft}
      onFocus={(event) => event.target.select()}
      onChange={(event) => setDraft(event.target.value)}
      onBlur={commit}
      onKeyDown={(event) => {
        if (event.key === 'Enter') {
          event.preventDefault();
          commit();
        } else if (event.key === 'Escape') {
          /* Claim the press, the same way Enter does. This field commits on
             blur, and the editor's Escape chain (`editor/canvas/keyboard.ts`) blurs a
             focused field as its first layer — so without this, an Escape
             pressed to *revert* the name blurred the input, `onBlur` ran
             `commit` on the closure's still-unreverted draft, and the revert
             saved the very edit it was cancelling. */
          event.preventDefault();
          setDraft(name);
          setEditing(false);
        }
      }}
      className="max-w-[280px] rounded border border-line-2 bg-surface px-1.5 py-0.5 text-base font-[650] text-ink focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-brand"
    />
  );
}

/**
 * "this workflow is managed by code", as a chip rather than a banner.
 *
 * It used to be a full-width warning strip, permanently on, above the canvas.
 * Two things were wrong with that. It is not an event — nothing just happened,
 * the flow has been code-managed since it was compiled — and a permanent alert
 * is one the reader stops seeing, which is the opposite of what a guard rail is
 * for. And it cost ~40px of canvas to shout a fact at the one person who
 * already knows it, forever.
 *
 * So: a chip beside the flow name (glanceable, permanent, cheap) with the
 * banner's full sentence one click away. Nothing is lost — the sentence that
 * actually matters, the one about `tamtree push` overwriting your edit, is also
 * repeated verbatim in the override-confirm dialog you must pass to save.
 */
function CodeManagedChip() {
  const [open, setOpen] = useState(false);
  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger asChild>
        <button
          type="button"
          aria-label="This workflow is managed by code — what that means"
          className="flex shrink-0 items-center gap-1 rounded-full bg-warn-soft px-2 py-0.5 text-sm font-semibold text-warn-ink hover:opacity-80"
        >
          <FileCode2 className="h-3.5 w-3.5" aria-hidden />
          Code-managed
        </button>
      </PopoverTrigger>
      <PopoverContent align="start" className="w-[340px] p-3">
        <p className="text-sm leading-snug text-ink-2">
          This workflow is managed by code — the repository is its source of truth. Edit it in
          code and run <code className="font-mono text-ink">tamtree push</code>. Saving here
          overrides that, and the next push will overwrite your change.
        </p>
      </PopoverContent>
    </Popover>
  );
}
/** Stable identity for "arrived directly", so the trail is not a new array on
 *  every render of a page that does not remount between flows. */
const EMPTY_TRAIL: readonly TrailStep[] = [];
const EMPTY_DRIFT: readonly AgentDrift[] = [];


export function FlowEditorPage() {
  const { id = '' } = useParams();
  useRecordOpen('flow', id || undefined);
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  const location = useLocation();
  const { toast } = useToast();
  const { theme, toggle: toggleTheme } = useTheme();
  const ThemeIcon = theme === 'dark' ? Sun : Moon;
  /* Focus mode is the landing state (user decision) and is remembered per
     flow, so a workflow you keep publishing can keep its toolbar while one you
     are drafting gets the whole screen. */
  const [focusMode, setFocusMode] = useFocusMode(id);
  const toggleFocusMode = useCallback(() => setFocusMode(!focusMode), [focusMode, setFocusMode]);
  /* The route takes the editor shell — 60px icon rail, no header
     row — and focus mode drops the rail too. The rail's twenty destinations and
     the header's global search are what you use to *find* a workflow; you are
     past that, you are editing one. */
  useShellMode(focusMode ? 'focus' : 'editor');

  // `?node=` is how a failed run's banner says "the problem is here".
  // A search param rather than router state, so the link survives being sent
  // to whoever actually owns the workflow.
  const focusNodeId = new URLSearchParams(location.search).get('node');

  // A composition landed us here with a note about what was created — surface
  // it once per navigation, then clear it through the router so a refresh/back
  // doesn't re-toast. Keyed on `location.key` (not mount) because composing from
  // an editor navigates editor→editor on the same route, which does NOT remount
  // this page. The state:null replace mints a new key with no toast, so the
  // effect settles after one extra render rather than looping.
  useEffect(() => {
    const arrival = (location.state as { toast?: string } | null)?.toast;
    if (arrival) {
      toast(arrival, 'success');
      /* Keep the drill-in trail across the clear. The toast is the only thing
         being consumed here; wiping state wholesale would strip the crumbs off
         a child flow that was navigated to *and* announced. */
      const kept = (location.state as DrillInState | null)?.trail;
      void navigate(location.pathname + location.search, {
        replace: true,
        state: kept ? { trail: kept } : null,
      });
    }
  }, [location.key, location.state, location.pathname, location.search, navigate, toast]);

  /* How this tab got here. Lives in router state rather than the URL —
     the crumbs describe this tab's path, not a property of the flow, so a
     refresh honestly lands on a plain editor. Depth is bounded at three by the
     engine's own nesting limit. */
  const drillIn = (location.state as DrillInState | null) ?? null;
  const trail = drillIn?.trail ?? EMPTY_TRAIL;

  const manifestsQuery = useQuery({
    queryKey: ['node-types'],
    queryFn: () => api<{ items: NodeManifest[] }>('/api/node-types'),
    staleTime: 5 * 60_000,
  });
  const flowQuery = useQuery({ queryKey: ['flow', id], queryFn: () => getFlow(id) });

  // The same query keys the Trust page's
  // UnusableJudgeBanner/RuleGroups read, so mounting these costs no extra
  // round trip when the workspace has already visited /trust this session.
  const judgeQuery = useQuery({ queryKey: ['guardrail-judge-profile'], queryFn: getJudgeProfile });
  const modelsQuery = useQuery({ queryKey: ['models'], queryFn: listModelProfiles });
  const policiesQuery = useQuery({ queryKey: ['policies'], queryFn: listPolicies });
  const mandatoryDependsOnUnusableJudge =
    (policiesQuery.data?.items ?? []).some(
      (policy) => policy.enforcement === 'mandatory' && policy.enabled,
    ) && judgeUnusable(judgeQuery.data?.profile_name, modelsQuery.data?.items ?? []);
  const [confirmPublishOpen, setConfirmPublishOpen] = useState(false);
  /* Steps that touch the outside world but were only ever
     dry-run in this session — the publish preflight names them. */
  const [onlyDryRun, setOnlyDryRun] = useState<string[]>([]);
  const [confirmDryRunOpen, setConfirmDryRunOpen] = useState(false);
  /* Digest: turning off a flow whose digests hold items keeps them —
     they go out on the next activation — and that is worth saying first. */
  const [confirmDeactivate, setConfirmDeactivate] = useState<{
    items: number;
    digests: string[];
  } | null>(null);

  const manifests = useMemo(
    () => new Map((manifestsQuery.data?.items ?? []).map((m) => [m.name, m])),
    [manifestsQuery.data],
  );

  /* The canvas owns the live graph; the latest serializable definition is
     kept here (ref, not state — no re-render per drag) for save/run. */
  const draft = useRef<FlowDefinition | null>(null);
  /* The draft revision the canvas content started from — set when the
     canvas seeds, and moved only by this tab's own writes, never by a
     background refetch (that would hide exactly the change it guards
     against). `undefined`: the server didn't say, so nothing is sent. */
  const baseRevisionRef = useRef<string | null | undefined>(undefined);
  const flowDataRef = useRef<StudioFlow | undefined>(undefined);
  flowDataRef.current = flowQuery.data;
  /* A save was refused because someone else wrote the draft since. */
  const [staleDraft, setStaleDraft] = useState<{
    revisionId: string | null;
    changedBy: string | null;
    changedAt: string | null;
    source: string | null;
  } | null>(null);
  const staleRef = useRef(false);
  staleRef.current = staleDraft !== null;
  /* Which flow `draft.current` is a draft *of*. The page is not remounted on
     editor→editor navigation, so the ref can outlive its flow; anything that
     hands the draft back to a remounting canvas (leaving a viewed run)
     must check it is this flow's. Synced from render, like `activeRunIdRef`. */
  const flowIdRef = useRef(id);
  flowIdRef.current = id;
  const draftFlowId = useRef<string | null>(null);
  /* What the server currently holds, so edits can be told apart from the
     canvas's own mount-time echo of the definition it was handed. That echo
     is *not* the raw `editorDefinition` — `FlowCanvas` re-serializes through
     `graphToFlow` on every emission (defaulted fields, an injected
     `settings.test_data_sources`, …), so seeding this from the server
     response directly compares apples to the canvas's oranges and reads
     dirty from the first frame. `seededRef` instead treats the canvas's own
     *first* emission as the clean baseline, whatever shape it normalizes to. */
  const persistedDefinitionRef = useRef<FlowDefinition | null>(null);
  /* Its JSON, kept beside it: `onDefinitionChange` compares against it on
     every emission, and re-stringifying an unchanged definition each time
     doubled the cost of every edit on a large flow. */
  const persistedJsonRef = useRef<string | null>(null);
  const seededRef = useRef(false);
  const [dirty, setDirty] = useState(false);

  /* Autosave's three moving parts, all refs so `onDefinitionChange` (a `[]`
     `useCallback`, defined once) always reads the latest value rather than
     whatever was in scope on mount. Synced from render further down, same
     convention as `activeRunIdRef`. */
  const isManagedByCodeRef = useRef(false);
  const saveMutateRef = useRef<(override: boolean) => void>(() => {});
  const savePendingRef = useRef(false);
  const autosaveTimer = useRef<ReturnType<typeof setTimeout> | null>(null);

  const onDefinitionChange = useCallback((definition: FlowDefinition) => {
    draft.current = definition;
    draftFlowId.current = flowIdRef.current;
    if (!seededRef.current) {
      seededRef.current = true;
      persistedDefinitionRef.current = definition;
      persistedJsonRef.current = JSON.stringify(definition);
      const seededFrom = flowDataRef.current;
      baseRevisionRef.current =
        seededFrom && 'draft_revision_id' in seededFrom ? (seededFrom.draft_revision_id ?? null) : undefined;
      setDirty(false);
      return;
    }
    const persisted = persistedJsonRef.current;
    const changed = persisted !== null && JSON.stringify(definition) !== persisted;
    setDirty(changed);

    if (autosaveTimer.current) {
      clearTimeout(autosaveTimer.current);
      autosaveTimer.current = null;
    }
    /* A code-managed flow never autosaves — the override is a deliberate,
       confirmed act, not something a debounce may do on the author's
       behalf. It still leaves via the manual Save button and its dialog. */
    /* While a stale save waits on the author's choice, autosave holds off —
       every attempt would be refused the same way. */
    if (!changed || !AUTOSAVE_ENABLED || isManagedByCodeRef.current || staleRef.current) return;
    const fire = () => {
      if (savePendingRef.current) {
        // A save from a moment ago is still in flight; try again shortly
        // rather than dropping this edit on the floor.
        autosaveTimer.current = setTimeout(fire, AUTOSAVE_DEBOUNCE_MS);
        return;
      }
      autosaveTimer.current = null;
      saveMutateRef.current(false);
    };
    autosaveTimer.current = setTimeout(fire, AUTOSAVE_DEBOUNCE_MS);
  }, []);

  // Timers don't stop themselves when the editor unmounts (e.g. navigating
  // away before the debounce fires).
  useEffect(() => {
    return () => {
      if (autosaveTimer.current) clearTimeout(autosaveTimer.current);
    };
  }, []);

  // A closed tab or refresh bypasses the in-app "Back to workflows" guard
  // entirely — this is the only warning a hard reload or tab close gets.
  useEffect(() => {
    if (!dirty) return;
    const warn = (event: BeforeUnloadEvent) => event.preventDefault();
    window.addEventListener('beforeunload', warn);
    return () => window.removeEventListener('beforeunload', warn);
  }, [dirty]);

  /* The drafts of every child flow edited inside this canvas that the
     server does not have yet. A ref for the same reason `draft` is one — it
     changes per edit and nothing here re-renders on it — plus a count in state,
     because the save status *does* need to say how many documents are waiting. */
  const childDrafts = useRef<readonly ChildDraft[]>([]);
  const [childDraftCount, setChildDraftCount] = useState(0);
  const onChildDraftsChange = useCallback((drafts: readonly ChildDraft[]) => {
    childDrafts.current = drafts;
    setChildDraftCount(drafts.length);
  }, []);
  /* Which children reached the server, handed back to the canvas so it can clear
     their dirty flags. A nonce because the same set can save twice. */
  const [savedChildren, setSavedChildren] = useState<{ ids: readonly string[]; nonce: number }>({
    ids: [],
    nonce: 0,
  });

  /**
   * Persist every dirty child, after the parent.
   *
   * **The parent goes first, and its refusal stops everything.** A save that
   * wrote three children and then hit a code-managed parent would leave the
   * author with changes half on the server and no way to reason about which —
   * the worst outcome available here. So this only ever runs once the parent's
   * own `PUT` has resolved.
   *
   * `override_managed` is per document: a child can be code-managed while its
   * parent is not, and that child refuses on its own terms. A refusal names the
   * flow, because with several documents in flight "save failed" is
   * unactionable.
   *
   * Children are saved in sequence rather than in parallel. It is a handful of
   * requests, and a sequence means the first refusal is reported against the
   * right flow with the earlier ones already durable.
   */
  const saveChildren = useCallback(async (): Promise<string[]> => {
    const pending = childDrafts.current;
    setRefusedChild(null);
    if (pending.length === 0) return [];
    const saved: string[] = [];
    for (const child of pending) {
      try {
        await updateFlow(child.flowId, { definition: child.definition });
        saved.push(child.flowId);
        /* The key the canvas's own `useQueries` reads and the one a drill-in
           would read, so a stale child cannot survive its own save. */
        void queryClient.invalidateQueries({ queryKey: ['flow', child.flowId] });
      } catch (error) {
        setSavedChildren((current) => ({ ids: saved, nonce: current.nonce + 1 }));
        /* The original error is rethrown untouched, so the existing refusal
           banner still finds its structured issues; which flow it was about
           travels alongside rather than wrapped around it. */
        setRefusedChild(child.name);
        /* A child someone else is editing refuses this tab (423). That is
           the child's lock, not this canvas's — say so as a refusal rather
           than turning the whole parent read-only. */
        const childLock = lockFromRefusal(error);
        if (childLock) {
          throw new ApiError(409, {
            code: 'child_locked',
            message: `${childLock.holder?.name || 'Someone'} is editing “${child.name}” — its changes here weren’t saved.`,
          });
        }
        throw error;
      }
    }
    setSavedChildren((current) => ({ ids: saved, nonce: current.nonce + 1 }));
    void queryClient.invalidateQueries({ queryKey: ['flows'] });
    return saved;
  }, [queryClient]);

  const [progress, setProgress] = useState<RunProgress | null>(null);
  /* Which execution this editor is showing, from `?run=`. The canvas calls
     the same hook — there is no state to share, because the URL is the store. */
  const editorRun = useEditorRun(progress);
  /* What the toolbar chip needs to *name* the pinned run — its record, and
     whether it is the flow's newest. Both sit on the very query keys the canvas
     already reads (`RunDetailPage` owns the first), so mounting them here costs
     no round trip: react-query hands both mounts the one cache entry. */
  const pinnedRun = useQuery({
    queryKey: ['run', editorRun.runId],
    queryFn: () => getRun(editorRun.runId as string),
    enabled: Boolean(editorRun.runId),
    staleTime: 5 * 60_000,
  });
  /* Run view modes: viewing a run shows the definition that ran, not the
     draft with the run painted over it. Same key as the canvas's query and
     the run page's, so it is one fetch; immutable, hence `Infinity`. A 404 is
     a run with no record of what ran (a pruned version, a pre-snapshot draft
     run): its results are still shown, without a canvas. */
  /* A run that 404s or belongs to another flow is not viewed: the draft canvas
     mounts as before, and its own effect drops the bad `?run=` with a toast.
     Sticky per run id: that canvas's own query refetches on mount, and reading
     the passing `pending` as "maybe viewable" would swap the canvas back out,
     unmounting the very effect that clears the link — round and round. */
  const runIsUnknown =
    (pinnedRun.error instanceof ApiError && pinnedRun.error.status === 404) ||
    Boolean(pinnedRun.data && pinnedRun.data.flow_id !== id);
  const [unknownRunId, setUnknownRunId] = useState<string | null>(null);
  useEffect(() => {
    if (runIsUnknown && editorRun.runId) setUnknownRunId(editorRun.runId);
  }, [runIsUnknown, editorRun.runId]);
  const unknownRun = runIsUnknown || (editorRun.runId !== null && unknownRunId === editorRun.runId);
  const viewing = editorRun.mode === 'view' && !unknownRun;
  /* Crew run view: a crew run has one face. "Edit with this data" is the
     draft re-run on the run's trigger input, and a crew has neither — its run
     button is always a new chat, and it records no steps to re-run. So a crew
     run is only ever viewed, and `?mode=edit` on one is read as the view. */
  const crewFlow = flowQuery.data?.flow_type === 'crew';
  const { mode: runMode, runId: pinnedRunId, pin: pinRun } = editorRun;
  useEffect(() => {
    if (crewFlow && runMode === 'edit' && pinnedRunId) {
      pinRun(pinnedRunId, { replace: true, mode: 'view' });
    }
  }, [crewFlow, runMode, pinnedRunId, pinRun]);
  /* `?version=N` opens that version on the canvas,
     read-only, and leaves the draft alone — the run view's treatment, for a
     version rather than a run. A viewed run wins over it. Viewing takes no edit
     lock. Same query key as the history's diff view: one fetch, immutable. */
  const [searchParams, setSearchParams] = useSearchParams();
  const versionParam = Number(searchParams.get('version'));
  const viewedVersionNumber =
    !viewing && Number.isInteger(versionParam) && versionParam > 0 ? versionParam : null;
  const viewedVersion = useQuery({
    queryKey: ['flow-version', id, viewedVersionNumber],
    queryFn: () => getFlowVersion(id, viewedVersionNumber as number),
    enabled: viewedVersionNumber !== null,
    staleTime: Infinity,
    retry: false,
  });
  const viewingVersion = viewedVersionNumber !== null && !viewedVersion.isError;
  /* Either way, the canvas is not the draft: nothing on it may write the draft. */
  const readOnlyView = viewing || viewingVersion;
  const exitVersionView = useCallback(() => {
    setSearchParams(
      (params) => {
        const next = new URLSearchParams(params);
        next.delete('version');
        return next;
      },
      { replace: true },
    );
  }, [setSearchParams]);
  const openVersionView = useCallback(
    (version: number) => {
      setSearchParams((params) => {
        const next = new URLSearchParams(params);
        next.delete('run');
        next.delete('mode');
        next.set('version', String(version));
        return next;
      });
    },
    [setSearchParams],
  );
  /* A link to a version this flow doesn't have: say so and show the draft. */
  useEffect(() => {
    if (viewedVersion.isError && viewedVersionNumber !== null) {
      toast(`This workflow has no v${viewedVersionNumber} — showing the draft.`, 'error');
      exitVersionView();
    }
  }, [viewedVersion.isError, viewedVersionNumber, toast, exitVersionView]);
  /* Escape returns to the draft — last, after the canvas's own chain (its
     `document` listener runs first and marks what it handled) and never under
     an open dialog. */
  useEffect(() => {
    if (!viewingVersion) return undefined;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== 'Escape' || event.defaultPrevented || isDialogOpen()) return;
      exitVersionView();
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [viewingVersion, exitVersionView]);
  /* One editor at a time. Only an editable canvas takes the edit lock —
     a viewed run is read-only anyway, and a viewer never edits. While someone
     else holds it the canvas is read-only; when it comes back, the canvas
     remounts on the latest draft (`lockEpoch`), which is whatever they saved. */
  const canWrite = useCan('draft:flows');
  const canRun = useCan('run:flow');
  const canDeleteFlow = useCan('write:flows');
  const isWorkspaceAdmin = useCan('override:edit-lock');
  const [lockEpoch, setLockEpoch] = useState(0);
  const onLockRegained = useCallback(() => {
    if (autosaveTimer.current) {
      clearTimeout(autosaveTimer.current);
      autosaveTimer.current = null;
    }
    const forget = () => {
      draft.current = null;
      draftFlowId.current = null;
      seededRef.current = false;
    };
    forget();
    void queryClient.invalidateQueries({ queryKey: ['flow', id] }).then(() => {
      /* Again, at the remount: the old canvas got its draft callbacks back the
         moment the lock did, and re-emits what it was showing while the
         refetch is in flight. Seeding the new canvas from that would put the
         stale draft back — and its next autosave would overwrite whatever the
         other editor saved (found by the two-tab e2e). */
      forget();
      setLockEpoch((epoch) => epoch + 1);
    });
  }, [queryClient, id]);
  const editLock = useEditLock(id, {
    enabled: !readOnlyView && canWrite && Boolean(flowQuery.data),
    onRegained: onLockRegained,
  });
  const lockedOut = editLock.readOnly;
  const drawerMode = useRef<RunDrawerMode | undefined>(undefined);
  const rememberDrawerMode = useCallback((mode: RunDrawerMode) => {
    drawerMode.current = mode;
  }, []);
  const [savingRunAsCase, setSavingRunAsCase] = useState(false);
  /* ⋯ → Tests… opens the tests menu, which has no button of its own in
     the draft. */
  const [testsOpen, setTestsOpen] = useState(false);
  /* Set while ⋯ closes on Tests…: the menu hands focus back to ⋯ as it goes,
     and the tests popover reads that as focus leaving it and shuts. */
  const openingTests = useRef(false);
  /* The run panel's own run, being saved as a test case. */
  const [savingPanelRun, setSavingPanelRun] = useState<string | null>(null);
  const viewedDefinition = useQuery({
    queryKey: ['run-definition', editorRun.runId],
    queryFn: () => getRunDefinition(editorRun.runId as string),
    enabled: viewing && Boolean(editorRun.runId),
    staleTime: Infinity,
    retry: false,
  });
  const latestRun = useQuery({
    queryKey: ['runs', id, 'latest'],
    queryFn: () => listRuns({ flowId: id, limit: 1 }),
    enabled: Boolean(id),
    staleTime: 5 * 60_000,
  });
  const latestRunId = latestRun.data?.items[0]?.id ?? null;
  /* The live version's definition, so the chip can say how far the draft
     has moved from it. Versions are immutable, so one fetch per version. */
  const liveVersionNumber = flowQuery.data?.published_version ?? 0;
  const liveVersion = useQuery({
    queryKey: ['flow-version', id, liveVersionNumber],
    queryFn: () => getFlowVersion(id, liveVersionNumber),
    enabled: !viewing && liveVersionNumber > 0,
    staleTime: Infinity,
  });
  /* The agents the live version pinned that have a newer version — each
     is a change the next Publish makes, though the draft never moved. Keyed on
     the live version, so a publish refetches it. */
  const agentDrift = useQuery({
    queryKey: ['agent-drift', id, liveVersionNumber],
    queryFn: () => getAgentDrift(id),
    enabled: !viewing && liveVersionNumber > 0,
  });
  const driftItems = agentDrift.data?.items ?? EMPTY_DRIFT;
  /* On a run's data, what that run executed — so the strip can say how far
     the draft has moved from it. The same key the view mode reads, so flipping
     between the two faces of a run is one fetch. */
  const runDataDefinition = useQuery({
    queryKey: ['run-definition', editorRun.runId],
    queryFn: () => getRunDefinition(editorRun.runId as string),
    enabled: editorRun.mode === 'edit' && Boolean(editorRun.runId),
    staleTime: Infinity,
    retry: false,
  });
  /* `?history=1` opens the version history on arrival — the run detail page's
     "Which version ran" tile links here, and the dialog has no other address.
     A search param rather than router state, for the same reason `?node=` is
     one: the link has to survive being sent to whoever owns the workflow.
     Initial state only; closing it does not rewrite the URL, and a reload is
     an honest re-open of what the link asked for. */
  const [historyOpen, setHistoryOpen] = useState(
    () => new URLSearchParams(location.search).get('history') === '1',
  );
  const [historyTab, setHistoryTab] = useState<HistoryTab>('published');
  /* A version waiting on its confirm before it replaces the draft —
     the live one (Discard draft) or the one a run used (Start from vN). */
  const [restoreAsk, setRestoreAsk] = useState<{
    version: number;
    kind: 'discard' | 'run' | 'view';
  } | null>(
    null,
  );
  const [runDiffOpen, setRunDiffOpen] = useState(false);
  const openDraftHistory = useCallback(() => {
    setHistoryTab('drafts');
    setHistoryOpen(true);
  }, []);
  const [settingsOpen, setSettingsOpen] = useState(false);
  /* Publishing this flow as a workspace template. Its own state rather
     than a route, because it is an action on the flow you are editing and
     leaving the editor to take it would lose the draft. */
  const [publishOpen, setPublishOpen] = useState(false);
  const [exportOpen, setExportOpen] = useState(false);
  /* "Try your crew" (crew) focuses the always-mounted chat panel input; a bump on
     this counter is the signal the panel focuses on. */
  const [chatFocusSignal, setChatFocusSignal] = useState(0);
  /* …and it is a toggle: pressed while the Test panel is on screen, where a
     second press collapses the dock (the dock owns that state, so it reports
     up and takes the request back down as a counter, the same way). */
  const [chatHideSignal, setChatHideSignal] = useState(0);
  const [testChatShown, setTestChatShown] = useState(false);
  /* The trigger payload is no longer state here. It is the **trigger's own
     fixture** (`pinned_data[triggerId]`), read off the draft at run time — so
     it survives a reload, versions with the flow, and cannot disagree with what
     the trigger's Test data card shows. A payload the run control kept a copy
     of was one of the three competing channels this replaced; keeping none is
     what makes "one question, one place, one stored value" true.

     It also removes a bug the copy carried: composing navigates editor→editor
     on the same route without remounting this page, so a payload typed for one
     workflow silently rode along to the next. A fixture belongs to its flow. */
  /* Crew lint issues from the canvas — block Publish, and surface
     flow-level ones (e.g. "add an Agent") that have no node to chip. */
  const [lintIssues, setLintIssues] = useState<FlowLintIssue[]>([]);
  /* The server's own refusal of a save or publish. Held in state rather
     than read off `save.error` so dismissing it sticks — and so a *successful*
     retry clears it, which is the only other way it should ever go away. */
  const [refusal, setRefusal] = useState<unknown>(null);
  /* A draft write refused with 423 means another tab holds the lock now —
     the canvas goes read-only and names them, instead of showing an error. */
  const markLockLost = editLock.markLost;
  const onWriteError = useCallback(
    (error: unknown) => {
      if (error instanceof ApiError && error.status === 409 && error.code === 'stale_draft') {
        if (autosaveTimer.current) {
          clearTimeout(autosaveTimer.current);
          autosaveTimer.current = null;
        }
        const detail = (error.detail ?? {}) as Record<string, string | null | undefined>;
        setStaleDraft({
          revisionId: detail.revision_id ?? null,
          changedBy: detail.changed_by ?? null,
          changedAt: detail.changed_at ?? null,
          source: detail.source ?? null,
        });
        return;
      }
      const lock = lockFromRefusal(error);
      if (lock) {
        if (autosaveTimer.current) {
          clearTimeout(autosaveTimer.current);
          autosaveTimer.current = null;
        }
        markLockLost(lock);
        return;
      }
      setRefusal(error);
    },
    [markLockLost],
  );
  /** Which *child* flow a refused save was about, when it was not the parent. */
  const [refusedChild, setRefusedChild] = useState<string | null>(null);
  /* The node an issue row asked the canvas to select. Separate from the `?node=`
     param so a link from a failed run and a click in this banner cannot fight
     over one value. */
  const [issueFocusNodeId, setIssueFocusNodeId] = useState<string | null>(null);
  const [activeRunId, setActiveRunId] = useState<string | null>(null);
  const activeRunIdRef = useRef<string | null>(null);
  activeRunIdRef.current = activeRunId;

  useRunStream(activeRunId, {
    onEvent: (data) => {
      setProgress((current) => {
        if (!current || current.runId !== activeRunIdRef.current) return current;
        return applyRunEvent(current, data);
      });
      /* A gate parked, or was answered. The drawer's approval banner is
         built from the persisted trace rather than from this frame, so
         what the stream owes it is an invalidation and nothing more: the run
         row's status moved, and so did the frame the banner reads. Both keys
         are the ones `/runs/:id` uses, so a reader with both surfaces open
         sees one answer. */
      const name =
        typeof data === 'object' && data !== null && 'event' in data
          ? (data as { event?: unknown }).event
          : undefined;
      const runId = activeRunIdRef.current;
      if (runId && (name === 'awaiting_human' || name === 'human_message')) {
        void queryClient.invalidateQueries({ queryKey: ['run', runId] });
        void queryClient.invalidateQueries({ queryKey: ['run-events', runId] });
      }
    },
    onTerminal: () => setActiveRunId(null),
    /* The editor followed the stream without ever asking whether it was
       still there, so a run whose connection died at step 3 of 5 kept a tile
       spinning and a clock ticking for as long as the tab stayed open — a
       frozen run rendered as a live one, which is the one thing a run surface
       must not do. Debounced in the hook (10s), so a routine reconnect never
       reaches here. */
    onConnectionChange: (live) => {
      setProgress((current) =>
        !current || current.runId !== activeRunIdRef.current
          ? current
          : { ...current, connection: live ? 'live' : 'lost' },
      );
    },
  });

  const onFlowChanged = useCallback(
    (flow: StudioFlow) => {
      queryClient.setQueryData(['flow', id], flow);
      void queryClient.invalidateQueries({ queryKey: ['flows'] });
    },
    [queryClient, id],
  );

  // A promotion gate settled server-side — refetch the flow so the
  // toolbar chip and Active toggle reflect the published/blocked outcome.
  const onGateSettled = useCallback(() => {
    void queryClient.invalidateQueries({ queryKey: ['flow', id] });
  }, [queryClient, id]);

  // A rollback republishes an older version through the gate — refetch
  // the flow so its `pending_gate` status starts the GateStatusBanner polling,
  // exactly as a Publish click does.
  const onRolledBack = useCallback(() => {
    void queryClient.invalidateQueries({ queryKey: ['flow', id] });
    void queryClient.invalidateQueries({ queryKey: ['flows'] });
  }, [queryClient, id]);

  // Saving a hand-edit to a code-managed flow needs an explicit override. The
  // Save button routes through a confirm dialog; other deliberate persistence
  // paths (publish/run/settings) pass the override directly, with the banner
  // already visible.
  const [confirmSaveOpen, setConfirmSaveOpen] = useState(false);
  const isManagedByCode = flowQuery.data?.managed_by === 'code';
  isManagedByCodeRef.current = isManagedByCode;

  /* When the last save landed, for the status slot. Held here rather than
     read off `save.submittedAt` because a publish and a test run persist the
     draft too — every one of them is a save the author's status label should
     count, and only this page can see all three. */
  const [savedAt, setSavedAt] = useState<number | null>(null);

  /* Every path that persists the canvas (Save, Publish, Run) marks the draft
     clean the same way, so the leave-guard, beforeunload warning and autosave
     debounce below all see one true "is there unsaved work" answer rather
     than three approximations of it.
     Takes the definition that was *actually sent*, not `draft.current` at
     call time — an edit made while the request was in flight has already
     moved `draft.current` past what the server has, and marking that clean
     would silently drop it. */
  const markPersisted = useCallback((sent: FlowDefinition | null) => {
    if (!sent) return;
    persistedDefinitionRef.current = sent;
    persistedJsonRef.current = JSON.stringify(sent);
    setDirty(JSON.stringify(draft.current) !== persistedJsonRef.current);
  }, []);

  /* What a definition save names as the revision it started from, and
     taking the newest one from this tab's own write. */
  const baseFor = useCallback(
    (): { base_revision_id?: string | null } =>
      baseRevisionRef.current === undefined ? {} : { base_revision_id: baseRevisionRef.current },
    [],
  );
  const adoptBase = useCallback((flow: StudioFlow) => {
    if ('draft_revision_id' in flow) baseRevisionRef.current = flow.draft_revision_id ?? null;
  }, []);

  const save = useMutation({
    mutationFn: async (override: boolean) => {
      const definition = draft.current ?? flowQuery.data?.definition ?? undefined;
      const flow = await updateFlow(
        id,
        definition ? { definition, override_managed: override, ...baseFor() } : {},
      );
      adoptBase(flow);
      // Only once the parent is durable — see `saveChildren`.
      await saveChildren();
      return { flow, definition: definition ?? null };
    },
    onSuccess: ({ flow, definition }) => {
      setRefusal(null);
      setStaleDraft(null);
      setSavedAt(Date.now());
      markPersisted(definition);
      onFlowChanged(flow);
    },
    onError: onWriteError,
  });
  saveMutateRef.current = save.mutate;
  savePendingRef.current = save.isPending;

  /* Draft history: a restore is written by the server (which records it as its
     own checkpoint, so the draft it replaces stays in history) and then handed
     to the canvas as one ⌘Z entry (`restoredDraft`). Pending edits are saved
     first, so the server restores into the draft on screen rather than one a
     debounce behind it; a code-managed flow has no autosave to flush, and its
     unsaved edits stay one ⌘Z away. */
  const [restoredDraft, setRestoredDraft] = useState<{
    definition: FlowDefinition;
    nonce: number;
  } | null>(null);
  const applyRestore = useCallback(
    async (write: (override: boolean) => Promise<StudioFlow>) => {
      if (autosaveTimer.current) {
        clearTimeout(autosaveTimer.current);
        autosaveTimer.current = null;
      }
      if (dirty && !isManagedByCode) await save.mutateAsync(false);
      const flow = await write(isManagedByCode);
      adoptBase(flow);
      setStaleDraft(null);
      if (!flow.definition) return;
      draft.current = flow.definition;
      markPersisted(flow.definition);
      setSavedAt(Date.now());
      onFlowChanged(flow);
      void queryClient.invalidateQueries({ queryKey: ['draft-revisions', id] });
      setRestoredDraft((current) => ({
        definition: flow.definition as FlowDefinition,
        nonce: (current?.nonce ?? 0) + 1,
      }));
    },
    [dirty, isManagedByCode, save, markPersisted, onFlowChanged, queryClient, id, adoptBase],
  );
  const onRestoreDraft = useCallback(
    async (revisionId: string) => {
      await applyRestore((override) => restoreDraftRevision(id, revisionId, override));
      setHistoryOpen(false);
    },
    [applyRestore, id],
  );
  /* A published version into the draft, publishing
     nothing — through the same flush-write-⌘Z path as a draft restore. */
  const onRestoreVersion = useCallback(
    (version: number) =>
      applyRestore((override) => restoreFlowVersion(id, version, override)),
    [applyRestore, id],
  );
  const restoreVersion = useMutation({
    mutationFn: onRestoreVersion,
    onSuccess: () => setRestoreAsk(null),
  });
  const onRestoreStep = useCallback(
    (revisionId: string, nodeId: string) =>
      applyRestore((override) => restoreDraftStep(id, revisionId, nodeId, override)),
    [applyRestore, id],
  );

  const onSave = useCallback(() => {
    if (isManagedByCode) setConfirmSaveOpen(true);
    else save.mutate(false);
  }, [isManagedByCode, save]);

  /* ⌘S: save now, from anywhere in the editor — a text field included, since
     the habit does not check where the caret is. The browser's own "save page"
     is never what is meant here. A viewed run has nothing to save. */
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (!(event.metaKey || event.ctrlKey) || event.shiftKey || event.altKey) return;
      if (event.key.toLowerCase() !== 's') return;
      event.preventDefault();
      if (!readOnlyView && !save.isPending) onSave();
    };
    document.addEventListener('keydown', onKeyDown);
    return () => document.removeEventListener('keydown', onKeyDown);
  }, [onSave, readOnlyView, save.isPending]);

  const onSaveSettings = useCallback(
    (settings: FlowSettings, variables: VariableSpec[]) => {
      const base = draft.current ?? flowQuery.data?.definition;
      if (base) draft.current = { ...base, settings, variables };
      setSettingsOpen(false);
      save.mutate(flowQuery.data?.managed_by === 'code');
    },
    [flowQuery.data, save],
  );

  /* Declaring a variable from the step that writes it. Deliberately
     *the same edit* the settings dialog makes rather than a path of its own:
     appending a `VariableSpec` to the draft and saving is all Flow settings
     ever did, and a second route that wrote the draft differently is how the
     two would come to disagree about what a declaration is. Settings keeps the
     managing — retype, default, remove; it stops being the only door in.

     Re-declaring an existing name is a no-op rather than a duplicate:
     `validate_flow` refuses a flow that declares one twice, and the notice
     that calls this only ever names something undeclared, so an arriving
     duplicate is a double click. */
  const onDeclareVariable = useCallback(
    (spec: VariableSpec) => {
      const base = draft.current ?? flowQuery.data?.definition;
      if (!base) return;
      const existing = base.variables ?? [];
      if (existing.some((row) => row.name === spec.name)) return;
      onSaveSettings(base.settings ?? {}, [...existing, spec]);
    },
    [flowQuery.data, onSaveSettings],
  );

  /* Publish asks "What changed?" last, after any warning has been
     answered; the answer rides on a ref so every path into `publish` sends it. */
  const [noteOpen, setNoteOpen] = useState(false);
  const [publishNote, setPublishNote] = useState('');
  const publishNoteRef = useRef('');
  /* The dialog's Activate answer, held while a promotion gate decides
     whether the version goes live at all — `activateAfterPublish`'s
     verdict, applied when the gate reports `published`. */
  const activateOnGate = useRef<boolean | null>(null);
  /* The variable is the dialog's Activate answer; only `onSuccess` reads it. */
  const publish = useMutation<
    { flow: StudioFlow; definitionAtPublish: FlowDefinition | null },
    unknown,
    boolean | null | void
  >({
    mutationFn: async () => {
      // Publish what's on the canvas: persist the draft first. A deliberate
      // publish of a code-managed flow overrides the guard (the banner is shown).
      const definitionAtPublish = draft.current;
      if (definitionAtPublish) {
        adoptBase(
          await updateFlow(id, {
            definition: definitionAtPublish,
            override_managed: flowQuery.data?.managed_by === 'code',
            ...baseFor(),
          }),
        );
      }
      /* Children are persisted too, but **publishing stays the parent's own
         action** — a child is published from its own editor. That is a real
         semantic and not an omission: the frame previews the child's *draft*
         while the engine runs its *published* version, which is what the frame
         header's `Draft` chip is there to say. */
      await saveChildren();
      return { flow: await publishFlow(id, publishNoteRef.current), definitionAtPublish };
    },
    onSuccess: ({ flow, definitionAtPublish }, activate) => {
      setRefusal(null);
      setPublishNote('');
      publishNoteRef.current = '';
      markPersisted(definitionAtPublish);
      onFlowChanged(flow);
      const next = activateAfterPublish(activate ?? null, flow.is_active);
      if (next === null) return;
      /* A gated version isn't live yet — switching it on now would arm the
         old version's triggers. Wait for the gate's verdict. */
      if (flow.publish_status === 'pending_gate') activateOnGate.current = next;
      else void onToggleActive(next);
    },
    onError: onWriteError,
  });

  const toggleActive = useMutation({
    mutationFn: (next: boolean) => (next ? activateFlow(id) : deactivateFlow(id)),
    onSuccess: onFlowChanged,
  });

  /** Turning off asks first only when a digest is holding items; a failed
   *  look-up never blocks the switch, it just skips the question. */
  const onToggleActive = async (next: boolean) => {
    if (!next) {
      const waiting = await waitingDigestItems(id).catch(() => null);
      if (waiting && waiting.items > 0) {
        setConfirmDeactivate(waiting);
        return;
      }
    }
    toggleActive.mutate(next);
  };

  /** The gate settled: switch Active as the publish dialog asked, but only if
   *  the version went live — a blocked one is not activated, and says so. */
  const onPublishGateSettled = (status: PublishStatus['status'] | undefined) => {
    onGateSettled();
    const { next, notActivated } = activationOnGateSettled(activateOnGate.current, status);
    activateOnGate.current = null;
    if (next !== null) void onToggleActive(next);
    if (notActivated)
      toast('The promotion gate blocked this version, so the workflow was not activated.', 'error');
  };

  const renameFlow = useMutation({
    mutationFn: (name: string) => updateFlow(id, { name }),
    onSuccess: onFlowChanged,
  });

  const run = useMutation({
    mutationFn: async (target?: string | { startNodeId?: string; options: TestRunOptions }) => {
      const startNodeId = typeof target === 'string' ? target : target?.startNodeId;
      let runOptions = typeof target === 'object' ? target.options : undefined;
      // The run starts from the Test with selection: a picked case (test case
      // mode) brings its trigger items and its mocks; a past run being edited
      // brings its recorded trigger payload. Nothing picked is a run with no
      // test data — test data lives in test cases, managed on the Evals page
      // (evals-only test data, which retired the Default-case fallback).
      const selection = testWithRef.current;
      if (!runOptions?.caseId && !runOptions?.sourceRunId && selection.kind === 'case') {
        runOptions = { ...(runOptions ?? {}), caseId: selection.caseId };
      }
      const explicitCase = Boolean(runOptions?.caseId);
      /* What sends is in the request, from the run
         panel's rows; every other side-effecting step dry-runs. */
      runOptions = { dryRun: true, ...(runOptions ?? {}) };
      // Test the draft as it stands: persist the canvas state first. A
      // test-run of a code-managed flow overrides the guard (the banner is shown).
      const definitionAtRun = draft.current;
      if (definitionAtRun) {
        adoptBase(
          await updateFlow(id, {
            definition: definitionAtRun,
            override_managed: flowQuery.data?.managed_by === 'code',
            ...baseFor(),
          }),
        );
      }
      /* A past run's payload travels as the request's `input` — the same
         channel the API, the CLI, the webhook ingress and the poller already
         use — so a test run and a real one reach the first step by one path. */
      const fixture = triggerFixture(definitionAtRun ?? editorDefinition, manifests);
      // A test case brings its own trigger items (4.1). A chosen run's payload
      // is its trigger's recorded output. Otherwise it is the trigger's typed
      // values, when it has any.
      let input: Record<string, unknown> | undefined;
      if (!explicitCase && selection.kind === 'run' && !runOptions?.sourceRunId && fixture) {
        const recorded = await queryClient
          .fetchQuery({
            queryKey: ['node-output', selection.runId, fixture.nodeId],
            queryFn: () => getNodeOutput(selection.runId, fixture.nodeId),
            retry: false,
          })
          .catch(() => undefined);
        input = testRunInput(recorded?.ports?.['main'] as PinnedItem[] | undefined);
      } else if (!explicitCase && selection.kind === 'none' && !runOptions?.sourceRunId) {
        // Nothing picked: the values typed on the trigger's panel, its pin.
        // A whole-flow run never precompletes a
        // trigger from its pin, so they travel as the request's input.
        input = testRunInput(fixture?.items);
      }
      const started = await startTestRun(id, startNodeId, input, runOptions);
      return { started, definitionAtRun };
    },
    onSuccess: ({ started, definitionAtRun }) => {
      // `draft.current` is only populated once the canvas has emitted a
      // change, so a run started on a freshly loaded flow would otherwise
      // report "0 steps" and leave the progress bar meaningless.
      const steps = (draft.current ?? flowQuery.data?.definition)?.nodes.length ?? 0;
      markPersisted(definitionAtRun);
      // The Input pane reads this run from here on, not what an earlier Test
      // step saw (Continue from here kept showing the old upstream values).
      forgetStepData(id);
      setProgress(newRunProgress(started.id, steps));
      setActiveRunId(started.id);
      /* Pressing Run is the user saying which execution they mean, so it
         writes `?run=`. `replace`, because Run is an action rather than
         navigation — Back should return to wherever the reader came from, not
         to the same editor one run ago. This is the *only* place a started run
         reaches the URL: the stream's terminal event, every poll and every
         invalidate deliberately leave it alone (see `use-editor-run.ts`).
         In edit mode: the run is of the draft on screen, which the person was
         just editing and will most likely keep editing (run view modes). */
      editorRun.pin(started.id, { replace: true, mode: 'edit' });
    },
  });

  /* The canvas's own Stop, for the test run it just started — same endpoint
     the run detail page uses. The stream carries the eventual `cancelled`
     status back through `applyRunEvent`; this call only requests it.

     Two ways that read as broken are fixed here. The button labelled itself from
     `isPending` alone, so the moment the POST returned — long before the
     worker actually wound the run down — it flipped from "Stopping…" back to
     "Stop", as though the click had been dropped. It now stays acknowledged
     until the run reaches a terminal state, which is the thing the person
     asked for and the only honest end of the interaction. And a *failed*
     cancel used to be silent; it now says so, through the same refusal banner
     save and publish use. */
  const cancelTestRun = useMutation({
    /* (Bucket 1): the run id is a parameter, not a fixed target. Stop used
       to be wired to `progress.runId` — this session's own run — so a run a
       schedule or a teammate started could be pinned, watched and painted onto
       the canvas with no way to stop it, though `POST /api/runs/{id}/cancel`
       is at the `_EDITOR` rung like everything else the editor does. Passing
       the id rather than widening what the mutation points at is what keeps
       `onStopAndRun` aimed at the session run, which is the run its banner is
       about. */
    mutationFn: (runId: string) => cancelRun(runId),
    onSuccess: () => setRefusal(null),
    onError: onWriteError,
  });
  /* The acknowledgement outlives the request: a cancel returns long before the
     worker winds the run down, and a button that flips back to "Stop" in that
     gap reads as a dropped click. Keyed on the *pinned* run's status rather
     than this session's, since that is now what the button may be stopping —
     and on `isRunInFlight`, so a run that parks on a gate mid-cancel is still
     counted as not yet stopped. */
  const stoppableRunId = editorRun.runId ?? progress?.runId ?? null;
  const stoppableStatus = editorRun.live?.status ?? pinnedRun.data?.status ?? null;
  const stopping =
    cancelTestRun.isPending || (cancelTestRun.isSuccess && isRunInFlight(stoppableStatus));
  const [confirmingStop, setConfirmingStop] = useState(false);

  const flow = flowQuery.data;

  /* The shell bar carries the way back. The editor used to hand the
     shell nothing, so it fell back to a generic "Home › Workflows" that named
     neither this flow nor the parent it was opened from. With a trail it reads
     "Home › Workflows › Main flow › Enrich leads", and every crumb is a real
     link that restores the canvas it left. */
  usePageHeader({
    title: flow?.name ?? 'Workflow',
    back: '/flows',
    trail: useMemo(() => trailCrumbs(trail), [trail]),
  });

  const editorDefinition = useMemo((): FlowDefinition | null => {
    if (!flow?.definition) return null;
    return { ...flow.definition, flow_type: flow.flow_type };
  }, [flow]);
  // Read at run time, from the router rather than `window.location`.
  const { selection: testWith, clear: clearTestWith } = useTestWith();
  /* The toolbar's Sends control and Run's label read the flow's
     one send setting (or a picked case's) — the same the step panel does. */
  const sendSteps = useMemo(() => {
    const nodes = editorDefinition?.nodes ?? [];
    return { sending: sendingSteps(nodes, manifests), blocked: cannotDryRun(nodes, manifests) };
  }, [editorDefinition, manifests]);
  /* The canvas mode strip names a chosen case. The same query Test with makes,
     so it is one request between them. */
  const flowSuites = useQuery({
    queryKey: flowSuitesKey(id),
    queryFn: () => getFlowSuites(id),
    enabled: testWith.kind === 'case' || viewingVersion,
  });
  /* "Run tests on vN" on a viewed version — the flow's own cases, on that
     version, like the history row's.: and "Run all tests" in test
     case mode, on the draft as edited. The toast leads to the results rather
     than holding the bar on a run that takes a while. */
  const ownSuite =
    flowSuites.data?.own && flowSuites.data.own.cases.length > 0 ? flowSuites.data.own.suite : null;
  const runTests = useMutation({
    mutationFn: (target: number | 'draft') =>
      triggerEvalRunOn(ownSuite!.id, id, target, target === 'draft' ? { definition: draft.current ?? undefined } : {}),
    onSuccess: (_run, target) =>
      toast(`Running the test cases on ${target === 'draft' ? 'the draft' : `v${target}`}.`, 'success', {
        action: { label: 'View results', onClick: () => navigate(`/evals/${ownSuite!.id}`) },
      }),
    onError: () => toast('Couldn’t start the tests — try again.', 'error'),
  });
  const testWithRef = useRef(testWith);
  testWithRef.current = testWith;

  /* Continue from here and Resume open the run
     panel; only its button runs. The picks are this run's, reset whenever the
     panel opens on another start. */
  const [runPanel, setRunPanel] = useState<{
    entry: PlanEntry;
    startNodeId?: string;
    backTo?: string;
    /** Bumped on every open, so the canvas shuts a step drawer opened over it. */
    openSignal: number;
    /** Once its Run is pressed, the run, the rows it ran with and the
     *  request, so the rows can show progress and Run again can repeat it. */
    ran?: {
      runId: string;
      rows: PlanRow[];
      dataFrom: string;
      request: { startNodeId?: string; options: TestRunOptions };
    };
  } | null>(null);
  const [planChoices, setPlanChoices] = useState<RowChoices>({});
  /* The panel plans and runs the draft: switching to a viewed run ("As it
     ran", a version) or losing the edit lock shuts it, as the drawer's other
     draft-only controls go away. It does not come back on the way out. */
  useEffect(() => {
    if (readOnlyView || lockedOut) setRunPanel(null);
  }, [readOnlyView, lockedOut]);
  const openRunPanel = useCallback((entry: PlanEntry, startNodeId?: string, backTo?: string) => {
    setPlanChoices({});
    setRunPanel((current) => ({ entry, startNodeId, backTo, openSignal: (current?.openSignal ?? 0) + 1 }));
  }, []);
  /* With a past run as Data from there is no whole-draft run: running it all
     again from the trigger would only repeat that run.
     Run… then starts on the first step after the trigger, the trigger reused
     from the run, and Start at offers steps only. */
  const panelStart = (() => {
    /* A start the author asked for stays, whatever Data
       from becomes. With no data, a later start is blocked and says so; it is
       never quietly widened to the whole draft. */
    if (runPanel?.startNodeId || testWith.kind !== 'run') return runPanel?.startNodeId;
    const definition = draft.current ?? flowQuery.data?.definition;
    const steps = (definition?.nodes ?? []).filter((node) => manifests.get(node.type)?.kind !== 'trigger');
    const triggers = new Set((definition?.nodes ?? []).map((node) => node.id).filter((nodeId) => !steps.some((node) => node.id === nodeId)));
    const fed = definition?.connections.find((connection) => triggers.has(connection.from_node))?.to_node;
    return fed ?? steps[0]?.id;
  })();
  /* Shown as Continue from that step, though the toolbar's Run… opened it. */
  const panelEntry: PlanEntry | undefined = runPanel
    ? runPanel.entry === 'run' && panelStart
      ? 'continue'
      : !panelStart && testWith.kind === 'none'
        ? 'run'
        : runPanel.entry
    : undefined;
  /* Continue and Resume reuse the run's outputs before the start; with no
     start (a test case or no data) a whole-draft run reuses nothing. */
  const panelSource = {
    ...(testWith.kind === 'case' ? { caseId: testWith.caseId } : {}),
    ...(testWith.kind === 'run' && panelStart ? { sourceRunId: testWith.runId } : {}),
  };
  /* Re-planned with the author's picks only: the defaults are the server's
     answer to those, so planning with them as well would chase its own tail. */
  const panelPlan = useQuery({
    queryKey: [
      'run-panel-plan',
      id,
      panelStart ?? null,
      panelSource.caseId ?? null,
      panelSource.sourceRunId ?? null,
      planChoices,
      flowQuery.dataUpdatedAt,
    ],
    queryFn: async () => {
      const explicit = Object.entries(planChoices);
      const options: TestRunOptions = {
        scope: panelStart ? ('from' as const) : ('flow' as const),
        ...panelSource,
        dryRun: true,
        live: explicit.filter(([, source]) => source === 'send').map(([node]) => node),
        rerun: explicit
          .filter(([, source]) => source === 'run' || source === 'send' || source === 'preview')
          .map(([node]) => node),
        stopBefore: explicit.filter(([, source]) => source === 'stop').map(([node]) => node),
      };
      return getRunPlan(id, panelStart, options);
    },
    /* Not while its run goes: starting it pins the run, which moves Data from
       to it. Back to plan re-plans on that run, which is what Resume wants. */
    enabled: Boolean(runPanel) && !runPanel?.ran,
    placeholderData: keepPreviousData,
  });
  const panelRows = panelPlan.data ? planRows(panelPlan.data.plan, panelStart, planChoices) : undefined;
  /* This start's gate. A plan kept from the previous
     start while the next one loads must not block it. */
  const panelGate =
    panelStart && panelPlan.data?.blocked?.node_id === panelStart ? panelPlan.data.blocked : null;
  const panelDataFrom =
    testWith.kind === 'run'
      ? `Run #${shortRunId(testWith.runId)}`
      : testWith.kind === 'case'
        ? `Test case “${flowSuites.data?.own?.cases.find((testCase) => testCase.id === testWith.caseId)?.name || '…'}”`
        : 'No data';
  /* Start at: the plan's steps in run order, then any it left out; never
     the trigger, which is the whole-draft choice. A step the plan's gate
     blocks is grayed out with why. */
  const panelStartOptions = (() => {
    const blocked = new Map((panelPlan.data?.starts ?? []).map((gate) => [gate.node_id, gate]));
    const nodes = (draft.current ?? flowQuery.data?.definition)?.nodes ?? [];
    const steps = nodes.filter((node) => manifests.get(node.type)?.kind !== 'trigger');
    const planned = (panelRows ?? []).map((row) => row.step.node_id);
    const ordered = [
      ...planned.filter((nodeId) => steps.some((node) => node.id === nodeId)),
      ...steps.map((node) => node.id).filter((nodeId) => !planned.includes(nodeId)),
    ];
    return ordered.map((nodeId) => ({ id: nodeId, name: nodeId, blocked: blocked.get(nodeId) }));
  })();
  /* The panel's own run, while the stream still describes it. */
  const panelRun =
    runPanel?.ran && progress?.runId === runPanel.ran.runId ? progress : null;
  const panelPhase: PlanPhase = !runPanel?.ran
    ? 'plan'
    : panelRun && isRunInFlight(panelRun.status)
      ? 'progress'
      : 'result';
  const panelOutcomes = runPanel?.ran
    ? Object.fromEntries(
        runPanel.ran.rows.map((row) => [
          row.step.node_id,
          rowOutcome(row.choice, panelRun?.nodes[row.step.node_id], panelPhase === 'result'),
        ]),
      )
    : undefined;
  const panelErrors = panelRun
    ? Object.fromEntries(Object.entries(panelRun.nodes).map(([nodeId, state]) => [nodeId, state.error]))
    : undefined;
  const startPanelRun = (request: { startNodeId?: string; options: TestRunOptions }, rows: PlanRow[]) => {
    const dataFrom = runPanel?.ran?.dataFrom ?? panelDataFrom;
    cancelTestRun.reset();
    run.mutate(request, {
      onSuccess: ({ started }) =>
        setRunPanel((current) => current && { ...current, ran: { runId: started.id, rows, dataFrom, request } }),
    });
  };

  /* Resume from <step> — the pinned run failed or was stopped, and this is
     the step it ended at. The live stream says first; a run pinned from
     history says through its step rows (the run drawer's own cache entry). */
  const pinnedStatus = editorRun.live?.status ?? pinnedRun.data?.status ?? null;
  const pinnedEnded = pinnedStatus === 'failed' || pinnedStatus === 'cancelled';
  const pinnedSteps = useQuery({
    queryKey: ['run-steps', editorRun.runId],
    queryFn: () => getRunSteps(editorRun.runId as string),
    enabled: Boolean(editorRun.runId) && pinnedEnded && !editorRun.live,
    staleTime: 5 * 60_000,
  });
  const resumeNodeId = useMemo(() => {
    if (!pinnedEnded) return null;
    const liveFailed = Object.entries(editorRun.live?.nodes ?? {}).find(([, state]) => state.status === 'failed');
    const rows = pinnedSteps.data?.items ?? [];
    const ended = rows.find((step) => step.status === 'failed') ?? rows.find((step) => step.status === 'cancelled');
    const nodeId = liveFailed?.[0] ?? ended?.node_id?.split(RUN_STEP_PATH_SEP)[0] ?? null;
    // A step deleted since the run has nothing to resume from.
    const nodes = (draft.current ?? flowQuery.data?.definition)?.nodes ?? [];
    return nodeId && nodes.some((node) => node.id === nodeId) ? nodeId : null;
  }, [pinnedEnded, editorRun.live, pinnedSteps.data, flowQuery.data]);
  /* The panel's Resume names why its start failed in the run. */
  const panelFailure = (() => {
    if (runPanel?.entry !== 'resume' || !runPanel.startNodeId) return null;
    const nodeId = runPanel.startNodeId;
    const live = editorRun.live?.nodes[nodeId]?.error;
    const recorded = pinnedSteps.data?.items.find(
      (step) => step.node_id?.split(RUN_STEP_PATH_SEP)[0] === nodeId && step.status === 'failed',
    )?.error;
    const error = live ?? (typeof recorded?.message === 'string' ? recorded.message : null);
    return error ? { step: nodeId, error } : null;
  })();

  // Type conversion. A still-empty flow switches type by swapping in
  // the opposite starter; the server re-derives flow_type + task_queue from the
  // posted definition, so the canvas must re-mount to pick up the new starter
  // (keyed by flow_type below). Any error-handler choice carries over.
  const changeType = useMutation({
    mutationFn: () => {
      const base = draft.current ?? editorDefinition;
      const next = oppositeKind(flow!.flow_type);
      const definition: FlowDefinition = {
        ...starterDefinitionFor(next, manifests),
        ...(base?.settings ? { settings: base.settings } : {}),
      };
      return updateFlow(id, { definition, ...baseFor() });
    },
    onSuccess: (updated) => {
      adoptBase(updated);
      draft.current = null;
      // The canvas re-mounts on the new flow_type (keyed below), so its next
      // emission is a fresh mount echo — let `onDefinitionChange` reseed the
      // baseline from *that* rather than from `updated.definition` directly
      // (same normalization mismatch `seededRef` exists to avoid).
      seededRef.current = false;
      setDirty(false);
      setSettingsOpen(false);
      onFlowChanged(updated);
    },
  });

  // Guided composition — crew → pipeline: a new pipeline that runs this crew as
  // one step. Non-destructive; the original crew is untouched.
  const composePipelineFromCrew = useMutation({
    mutationFn: async () => {
      const definition = pipelineFromCrewDefinition(id, manifests);
      if (!definition) throw new Error('Node types are still loading — try again.');
      return createFlow(`Run “${flow!.name}” as a step`, definition, 'pipeline');
    },
    onSuccess: (created) => {
      setSettingsOpen(false);
      void navigate(`/flows/${created.id}/edit`, {
        state: { toast: `Created “${created.name}” — it runs this crew as one step.` },
      });
    },
  });

  // Guided composition — pipeline → crew: create a lead agent whose instructions
  // name this pipeline for the run_pipeline tool, then a crew that references it.
  const composeCrewFromPipeline = useMutation({
    mutationFn: async () => {
      // Agent names are unique per workspace (409 on collision), and the runner
      // name is derived from the pipeline — composing the same pipeline twice, or
      // a pre-existing same-named agent, would collide. Disambiguate on conflict.
      const base = pipelineRunnerAgent(flow!.name, id);
      const createLead = async () => {
        for (let attempt = 1; attempt <= 25; attempt++) {
          const name = attempt === 1 ? base.name : `${base.name} ${attempt}`;
          try {
            return await createAgent({ ...base, name });
          } catch (error) {
            if (error instanceof ApiError && error.status === 409) continue;
            throw error;
          }
        }
        throw new Error(`Couldn’t name a lead agent — “${base.name}” and its variants are taken.`);
      };
      const lead = await createLead();
      try {
        const definition = crewFromPipelineDefinition(lead.id, manifests);
        if (!definition) throw new Error('Node types are still loading — try again.');
        const crew = await createFlow(`${flow!.name} crew`, definition, 'crew');
        return { crew, lead };
      } catch (error) {
        // Don't strand the just-created lead agent if the crew never lands.
        await deleteAgent(lead.id).catch(() => {});
        throw error;
      }
    },
    onSuccess: ({ crew, lead }) => {
      setSettingsOpen(false);
      void navigate(`/flows/${crew.id}/edit`, {
        state: {
          toast: `Created crew “${crew.name}” with lead “${lead.name}” — it can run this pipeline.`,
        },
      });
    },
  });

  if (flowQuery.isLoading || manifestsQuery.isLoading) {
    return <div className="flex h-full items-center justify-center text-ink-3">Loading…</div>;
  }
  if (flowQuery.isError || manifestsQuery.isError || !editorDefinition) {
    return (
      <div className="flex h-full items-center justify-center text-danger-ink">
        Couldn’t load this workflow — refresh to try again.
      </div>
    );
  }

  const running = progress?.status === 'running';
  /* The header run control, decided by flow type: pipelines get "Run"
     (fires the draft), crews get "Try your crew" (opens the chat panel — a crew
     has no test run, the backend 409s). Keeping the mutation behind this helper
     is what guarantees a crew editor can never reach `startTestRun` (DoD-2). */
  const affordance = runAffordance(flow!.flow_type, {
    running,
    pending: run.isPending,
    onRunData: editorRun.mode === 'edit' && Boolean(editorRun.runId),
  });
  /* Flow-level lint (no node to chip, e.g. "add an Agent") surfaces in the
     header; error-severity lint blocks Publish until it is fixed (DoD-1).
     Warnings (CW-MC 1.4: a member pointing at a deleted tool) still chip the
     canvas but never gate — the run skips the dead id, so blocking would strand
     a draft on a change made elsewhere in the workspace.

     The reason names no rule family. It used to say "crew issues", which was
     honest only while every error-severity rule was a crew topology one; the
      undeclared-write error is the first that is not, and a pipeline with
     no crew in it being told to fix its crew is worse than saying less. */
  const flowLevelLint = lintIssues.filter((issue) => issue.nodeId === null);
  const publishBlockedReason = lockedOut
    ? 'Someone else is editing this workflow — it is read-only for you'
    : blockingLint(lintIssues).length > 0
      ? 'Fix the problems on the canvas before publishing'
      : null;
  /* What the server said when it refused the last save or publish. The
     issue list is the good case; the message is the floor, so a refusal that
     carried no issues still reaches the author instead of vanishing. */
  const refusalIssues = parseFlowIssues(refusal);
  const refusalMessage =
    refusal instanceof Error && refusalIssues.length === 0 ? refusal.message : null;
  /* With several documents in flight, an unattributed refusal is
     unactionable — "save failed" does not say which of three workflows still
     has unsaved work in it. The parent's own refusals keep their existing
     wording, because there is only ever one of those. */
  const refusalPrefix = refusedChild ? `Couldn’t save ${refusedChild}. ` : '';
  /* `error` outranks a past success: the label's job is to say whether
     what is on screen is safe, and a failed save means it is not, however
     recently an earlier one worked. */
  const saveState: SaveState = save.isPending
    ? 'saving'
    : save.isError
      ? 'error'
      : savedAt !== null
        ? 'saved'
        : 'idle';

  /* The toolbar has two renderings and one set of controls. In `editor`
     mode it is the 46px bar it has always been; in focus mode the same three
     clusters float over the canvas as pills, and the canvas runs full-bleed
     underneath them.
     What does *not* change between the two is which controls exist. The
     analysis' objection to a canvas-only default was that Publish, run state
     and autosave status lose their home; floating that cluster answers it,
     hiding it would not. Building them as three consts rather than two toolbars
     is what guarantees the two states cannot drift apart. */
  const identityCluster = (
    <>
      {/* The app-shell header row is gone on this route, so the way out
          comes back here. It is the crumb that header used to carry, not a new
          control — the shell's own `pageHeader.back` link in the same words. */}
      <Link
        to="/flows"
        title="Back to workflows"
        className="flex shrink-0 items-center gap-1.5 rounded-sm px-1.5 py-1 text-sm font-medium text-ink-2 hover:bg-surface-2 hover:text-ink"
        onClick={(event) => {
          if (dirty && !window.confirm('Leave without saving your changes?')) event.preventDefault();
        }}
      >
        <ArrowLeft className="h-4 w-4 shrink-0 text-ink-3" aria-hidden />
        <span className="max-md:sr-only">Workflows</span>
      </Link>
      <span className="h-5 w-px shrink-0 bg-line" aria-hidden />
      <EditableFlowName name={flow!.name} onRename={(name) => renameFlow.mutate(name)} />
      <span
        className={
          flow!.flow_type === 'crew'
            ? 'shrink-0 rounded-full bg-brand-soft px-2 py-0.5 text-sm font-semibold text-brand-ink'
            : 'shrink-0 rounded-full bg-running-soft px-2 py-0.5 text-sm font-semibold text-running-ink'
        }
      >
        {flow!.flow_type === 'crew' ? 'AI crew' : 'Step-by-step'}
      </span>
      <TemplateOriginChip kind="Flow" resourceId={id} />
      {isManagedByCode && <CodeManagedChip />}
      {/* The crew hint sentence is gone. The chip immediately to its
          left already says "AI crew", and a permanent line of explanation is
          the most expensive way in the bar to say something twice. */}
      {flowLevelLint.map((issue) => (
        <span key={issue.message} className="truncate text-sm font-medium text-warn-ink">
          ⚠ {issue.message}
        </span>
      ))}
    </>
  );

  /* Run state. Its own cluster because in focus mode it belongs with the
     actions on the right, and in the bar it belongs beside the identity — it is
     the answer to "what is this thing doing right now", which sits differently
     in the two layouts.

     It is also the editor's *attribution*. The drawer can be collapsed
     while the canvas stays painted, so the drawer header cannot be the only
     thing naming the run — which is why the chip now shows whenever a run is
     pinned, not only when this session started one. */
  /* A test case is saved from what a run produced, so from a finished
     run only. A crew's is the turn: its message,
     the turns before it, and a judge on the reply. The run chip's menu offers
     it whether the run is viewed or edited on. */
  const canSaveRunAsCase =
    Boolean(editorRun.runId) &&
    Boolean(pinnedRun.data) &&
    !isRunInFlight(pinnedRun.data?.status);

  /* Changed steps + connections between the live version and the draft.
     A plain computation (this is past the loading returns): the draft is a ref
     and edits don't re-render the page, so the count is as fresh as the last
     render — a save landing (`savedAt`, the refreshed flow) is one, so between
     keystroke and autosave it can trail by a debounce. */
  const draftForCount =
    draft.current && draftFlowId.current === id ? draft.current : flowQuery.data?.definition;
  const changeCount =
    liveVersion.data?.definition && draftForCount
      ? draftChangeCount(diffDefinitions(liveVersion.data.definition, draftForCount)) +
        driftItems.length
      : null;
  /* What the Active switch turns on — the live version's self-firing
     triggers. `null` until the live version loads, which shows the quiet grey
     chip for a moment rather than a warning — or a disabled switch — that
     might not apply. */
  const liveTriggers = liveVersion.data ? liveTriggerNames(liveVersion.data.definition, manifests) : null;
  /* And the ones the next publish puts live — the draft's. */
  const draftTriggers = liveTriggerNames(draftForCount, manifests);

  /* On a run's data, how far the draft has moved from what the run
     executed (steps only — "N steps differ"), and which version it was, when
     it was one (a draft run's snapshot has no version to start from).: a
     crew run asks the same question from its one view — "what did I change
     since this crew ran?" is the first thing a regression needs. */
  const ranDefinition =
    editorRun.mode === 'edit'
      ? runDataDefinition.data
      : viewing && crewFlow
        ? viewedDefinition.data
        : undefined;
  const runDiff =
    ranDefinition && draftForCount ? diffDefinitions(ranDefinition.definition, draftForCount) : null;
  const runStepsDiffer = runDiff
    ? runDiff.nodesAdded.length + runDiff.nodesRemoved.length + runDiff.nodesChanged.length
    : null;
  const runVersion = ranDefinition?.source === 'version' ? ranDefinition.flow_version : null;

  /* What the chip says the viewed run ran — a published version by number,
     else the draft as it was snapshotted. Unknown until the definition loads. */
  const viewedVersionLabel = viewedDefinition.data
    ? viewedDefinition.data.source === 'version'
      ? `v${viewedDefinition.data.flow_version}`
      : 'draft'
    : '';
  /* Which canvas this is, said on the canvas (`CanvasModeStrip`). */
  const viewedVersionData = viewedVersion.data;
  const canvasMode: CanvasMode = viewingVersion
    ? {
        kind: 'version-view',
        version: viewedVersionNumber as number,
        publishedAt: viewedVersionData?.published_at ?? null,
        publishedBy: viewedVersionData?.published_by_name ?? null,
      }
    : viewing
    ? {
        kind: 'run-view',
        runLabel: `Run #${shortRunId(editorRun.runId as string)}`,
        version: viewedVersionLabel,
        ...(crewFlow ? { crew: true, stepsDiffer: runStepsDiffer } : {}),
      }
    : editorRun.mode === 'edit' && editorRun.runId
      ? {
          kind: 'run-data',
          runLabel: `Run #${shortRunId(editorRun.runId)}`,
          /* What the run executed, off its own record (the definition
             query only loads while viewing). */
          version: pinnedRun.data
            ? pinnedRun.data.flow_version > 0
              ? `v${pinnedRun.data.flow_version}`
              : 'draft'
            : '',
          stepsDiffer: runStepsDiffer,
        }
      : testWith.kind === 'case'
        ? {
            kind: 'case',
            caseName:
              flowSuites.data?.own?.cases.find((testCase) => testCase.id === testWith.caseId)?.name ||
              'Test case',
          }
        : { kind: 'draft' };

  /* What a mounting canvas starts from. Viewing: the run's own definition. Not
     viewing: the draft as edited when there is one for *this* flow — leaving a
     viewed run remounts the canvas, and seeding it from the server would throw
     away unsaved edits — else what the server holds. */
  const canvasDefinition: FlowDefinition | null = viewingVersion
    ? viewedVersionData
      ? { ...viewedVersionData.definition, flow_type: flow!.flow_type }
      : null
    : viewing
    ? viewedDefinition.data
      ? { ...viewedDefinition.data.definition, flow_type: flow!.flow_type }
      : null
    : draft.current && draftFlowId.current === id
      ? { ...draft.current, flow_type: flow!.flow_type }
      : editorDefinition;
  /* A callback that writes the draft, or starts a run from it, is withheld
     while a run is viewed. The canvas refuses edits too (`readOnly`); this is
     the half that guarantees the run's graph never reaches the draft. */
  const draftOnly = <T,>(callback: T | undefined): T | undefined =>
    readOnlyView || lockedOut ? undefined : callback;

  const runCluster = (
    <>
      {(progress || pinnedRun.data || run.isError) &&
        showRunChip(canvasMode.kind, {
          inFlight: isRunInFlight(editorRun.live?.status ?? pinnedRun.data?.status),
          triggerError: run.isError,
        }) && (
        <RunChip
          progress={editorRun.live}
          sending={sendSteps.sending}
          run={pinnedRun.data ?? null}
          isLatest={Boolean(editorRun.runId) && editorRun.runId === latestRunId}
          onClear={editorRun.runId ? () => editorRun.clear() : undefined}
          /* No Edit with this data / View as it ran here: a pinned run always
             has the canvas mode strip, whose switch does both in one click. */
          onSaveAsCase={canSaveRunAsCase ? () => setSavingRunAsCase(true) : undefined}
          /* The draft, on this run's data — `?run=` is the Test with
             selection, which the run mutation reads. It pins the new run in
             edit mode, since it is a run of the draft. Offered on the draft
             with the run's data as well as while viewing. */
          onRerun={
            editorRun.runId && affordance.kind === 'test_run' && !lockedOut && !run.isPending && !running
              ? () => {
                  // The draft runs, on this run's data, through the panel.
                  editorRun.setMode('edit');
                  openRunPanel('run');
                }
              : undefined
          }
          triggerError={run.isError ? runTriggerErrorMessage(run.error) : null}
        />
      )}
      {stoppableRunId && isRunInFlight(stoppableStatus) && (
        <Button
          variant="ghost"
          size="sm"
          disabled={stopping}
          /* Confirmed, not fired on the click. A bare ghost button is
             defensible for a run you started ten seconds ago and is not for
             one a schedule or a teammate started — and this control now
             reaches both. The copy is the run detail page's, which already
             spells out the Temporal semantics. */
          onClick={() => setConfirmingStop(true)}
        >
          {stopping ? 'Stopping…' : 'Stop'}
        </Button>
      )}
    </>
  );

  /* What the bar shows in this canvas mode — the design guide's table,
     decided in `toolbarLayout` and only rendered here. */
  const toolbar = toolbarLayout(canvasMode.kind, {
    flowType: flow!.flow_type,
    publishedVersion: flow!.published_version,
    isActive: flow!.is_active,
    changeCount,
    hasTriggers: liveTriggers === null ? null : liveTriggers.length > 0,
    draftHasTriggers: draftTriggers.length > 0,
    canSaveRunAsCase,
    canRestoreVersion: viewingVersion && canWrite,
    canRunVersionTests:
      viewingVersion &&
      Boolean(ownSuite) &&
      (viewedVersionData?.status === 'published' || viewedVersionData?.status === 'archived'),
  });
  const publishBlocked =
    publish.isPending || flow!.publish_status === 'pending_gate' || Boolean(publishBlockedReason);
  const startPublish = () =>
    onlyDryRun.length > 0
      ? setConfirmDryRunOpen(true)
      : mandatoryDependsOnUnusableJudge
        ? setConfirmPublishOpen(true)
        : setNoteOpen(true);

  const actionCluster = (
    <>
      {/* Left: where you are (design rule 1) — autosave's receipt (see
          SaveStatus), then one status chip. The read-only modes have no
          receipt: nothing on a past run or a published version is saved. */}
      {toolbar.saveReceipt && (
        <SaveStatus
          state={saveState}
          savedAt={savedAt}
          pendingChildren={childDraftCount}
          onSave={onSave}
          needsPress={isManagedByCode || childDraftCount > 0}
          onOpenHistory={openDraftHistory}
        />
      )}
        {/* Live status is its own chip — what is live and whether its
            triggers fire — and Publish is the verb alone, offered only while
            the draft differs from what is live. */}
        {toolbar.status.kind === 'live' && (
          <LiveStatusChip
            publishedVersion={flow!.published_version}
            isActive={flow!.is_active}
            triggerNames={liveTriggers}
            draftHasTriggers={draftTriggers.length > 0}
            publishedAt={liveVersion.data?.published_at ?? null}
            changeCount={changeCount}
            togglePending={toggleActive.isPending}
            gating={flow!.publish_status === 'pending_gate'}
            onToggleActive={(next) => void onToggleActive(next)}
            onOpenHistory={() => setHistoryOpen(true)}
            onDiscardDraft={() => setRestoreAsk({ version: flow!.published_version, kind: 'discard' })}
          />
        )}
        {/* In test case mode the chip is the case — it switches cases —
            with the suite's last results beside it. In the draft the same
            menu has no button and opens from ⋯ → Tests…. One instance in one
            place for both, so picking a case (which enters case mode) keeps
            its "doesn't fit" notice instead of unmounting it. */}
        {(toolbar.status.kind === 'case' || (toolbar.overflowAdds.includes('tests') && !lockedOut)) && (
          <TestsMenu
            flowId={id}
            anchorOnly={toolbar.status.kind !== 'case'}
            open={testsOpen}
            onOpenChange={setTestsOpen}
          />
        )}
        {canvasMode.kind !== 'draft' && canvasMode.kind !== 'case' && (
          <ModeChip
            mode={canvasMode}
            run={
              editorRun.live || pinnedRun.data
                ? runChipStatus(editorRun.live ?? null, pinnedRun.data ?? null, Date.now())
                : null
            }
            detailsTo={editorRun.runId ? `/runs/${editorRun.runId}` : null}
          />
        )}
        {/* On a run's data, how far the draft has moved since the run,
            one click from the list of what changed. */}
        {canvasMode.kind === 'run-data' && Boolean(runStepsDiffer) && (
          <Button variant="ghost" size="sm" className="shrink-0 underline-offset-2 hover:underline" onClick={() => setRunDiffOpen(true)}>
            {runStepsDiffer} {runStepsDiffer === 1 ? 'step changed' : 'steps changed'}
          </Button>
        )}
        {/* Right: what you can do (rule 2) — one outlined secondary, one
            filled primary, then ⋯. */}
        {toolbar.secondary === 'publish' && (
          <PublishControls
            publishedVersion={flow!.published_version}
            publishPending={publish.isPending}
            publishStatus={flow!.publish_status}
            publishBlockedReason={publishBlockedReason}
            onPublish={startPublish}
            changeCount={changeCount}
          />
        )}
        {toolbar.secondary === 'run-all-tests' && ownSuite && (
          <Button
            variant="secondary"
            size="sm"
            disabled={runTests.isPending}
            onClick={() => runTests.mutate('draft')}
            icon={<FlaskConical className="h-4 w-4" aria-hidden />}
          >
            Run all tests
          </Button>
        )}
        {/* A test case is saved from what a run produced; a run is
            immutable and has no draft to save. */}
        {toolbar.secondary === 'save-as-case' && (
          <Button
            variant="secondary"
            size="sm"
            onClick={() => setSavingRunAsCase(true)}
            icon={<FlaskConical className="h-4 w-4" aria-hidden />}
          >
            Save as test case
          </Button>
        )}
        {/* A viewed version's actions moved here from its band, which
            keeps only the way back. */}
        {toolbar.secondary === 'run-tests-on-version' && (
          <Button
            variant="secondary"
            size="sm"
            disabled={runTests.isPending}
            onClick={() => runTests.mutate(viewedVersionNumber as number)}
            icon={<FlaskConical className="h-4 w-4" aria-hidden />}
          >
            Run tests on v{viewedVersionNumber}
          </Button>
        )}
        {/* The run control is a split button, and the test payload is its
            menu. "Test input" was a top-level slot for something that only ever
            modifies the run beside it — a setting on an action, which is what a
            split button is for. A crew has no test run, so it gets the plain
            button and no menu. */}
        {(toolbar.primary === 'plan-run' || toolbar.primary === 'plan-rerun' || toolbar.primary === 'try-crew') && (
        <div className="flex shrink-0 items-center gap-1">
          <Tooltip
            content={
              affordance.kind !== 'test_run'
                ? affordance.label
                : flow!.published_version > 0
                  ? `Plan a run of the draft, not the live v${flow!.published_version}`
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
            variant={affordance.kind === 'test_run' && runPanel ? 'run' : undefined}
            onClick={() =>
              affordance.kind === 'test_chat'
                ? testChatShown
                  ? setChatHideSignal((signal) => signal + 1)
                  : setChatFocusSignal((signal) => signal + 1)
                : runPanel?.entry === 'run'
                  ? setRunPanel(null)
                  : openRunPanel('run')
            }
            disabled={!affordance.enabled || lockedOut}
            aria-pressed={affordance.kind === 'test_run' ? runPanel?.entry === 'run' : testChatShown}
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
        )}
        {toolbar.primary === 'edit-with-data' && (
          <Button
            size="sm"
            data-testid="toolbar-edit-with-data"
            onClick={() => editorRun.setMode('edit')}
            icon={<Pencil className="h-4 w-4" aria-hidden />}
          >
            Edit with this data
          </Button>
        )}
        {toolbar.primary === 'restore-to-draft' && (
          <Button
            size="sm"
            onClick={() => setRestoreAsk({ version: viewedVersionNumber as number, kind: 'view' })}
            icon={<RotateCcw className="h-4 w-4" aria-hidden />}
          >
            Restore to draft…
          </Button>
        )}
        {/* History, Settings and the app header's theme/Help all land
            here. Every one of them opens a dialog or a new tab, none is reached
            more than a few times a session, and between them they were four
            permanent slots in an eleven-slot bar. */}
        {toolbar.overflow && (
        <Menu>
          <Tooltip content={'More actions'}>
            <MenuTrigger asChild>
              <Button variant="ghost" size="sm" aria-label="More actions" className="px-1.5">
                <MoreHorizontal className="h-4 w-4" aria-hidden />
              </Button>
            </MenuTrigger>
          </Tooltip>
          <MenuContent
            onCloseAutoFocus={(event) => {
              if (!openingTests.current) return;
              openingTests.current = false;
              event.preventDefault();
            }}
          >
            {/* What this mode moved out of the bar. Version history
                is otherwise the live chip's, where the versions are. */}
            {toolbar.overflowAdds.includes('tests') && (
              <MenuItem
                icon={<FlaskConical className="h-4 w-4" />}
                disabled={lockedOut}
                onSelect={() => {
                  openingTests.current = true;
                  setTestsOpen(true);
                }}
              >
                Tests…
              </MenuItem>
            )}
            {toolbar.overflowAdds.includes('publish') && (
              <MenuItem
                icon={<Upload className="h-4 w-4" />}
                disabled={publishBlocked || readOnlyView}
                onSelect={startPublish}
              >
                Publish…
              </MenuItem>
            )}
            {toolbar.overflowAdds.includes('version-history') && (
              <MenuItem icon={<History className="h-4 w-4" />} onSelect={() => setHistoryOpen(true)}>
                Version history…
              </MenuItem>
            )}
            {toolbar.overflowAdds.includes('manage-tests') && ownSuite && (
              <MenuItem
                icon={<ArrowUpRight className="h-4 w-4" />}
                onSelect={() => navigate(`/evals/${ownSuite.id}`)}
              >
                Manage tests
              </MenuItem>
            )}
            {toolbar.overflowAdds.length > 0 && <MenuSeparator />}
            <MenuItem
              icon={<Settings className="h-4 w-4" />}
              onSelect={() => setSettingsOpen(true)}
            >
              Workflow settings
            </MenuItem>
            {/* The catalog's own entry point. In the overflow
                rather than the bar for the same reason as the rest of it —
                you publish a workflow as a template once, not once a
                session. */}
            <MenuItem
              icon={<Share2 className="h-4 w-4" />}
              onSelect={() => setPublishOpen(true)}
            >
              Publish as template
            </MenuItem>
            {/* Moving a tested workflow to another
                workspace (local → production) starts here, where the author
                already is, rather than only from the Flows list. */}
            <MenuItem
              icon={<Download className="h-4 w-4" />}
              onSelect={() => setExportOpen(true)}
            >
              Export…
            </MenuItem>
            <MenuSeparator />
            {/* Both were in the app-shell header that was removed. They are global,
                not editor actions, which is exactly why they belong in the
                overflow rather than back in the bar. */}
            <MenuItem icon={<ThemeIcon className="h-4 w-4" />} onSelect={() => toggleTheme()}>
              {theme === 'dark' ? 'Light theme' : 'Dark theme'}
            </MenuItem>
            <MenuItem
              icon={<CircleHelp className="h-4 w-4" />}
              onSelect={() => window.open(DOCS_BASE, '_blank', 'noreferrer')}
            >
              Help &amp; docs
            </MenuItem>
            <MenuSeparator />
            {/* Focus mode is the default, so this item is mostly the way
                *back* — and the only discoverable one, since ⌘. is a keystroke
                nobody has been taught. It stays in both renderings for that
                reason. */}
            <MenuItem
              icon={
                focusMode ? (
                  <Minimize2 className="h-4 w-4" />
                ) : (
                  <Maximize2 className="h-4 w-4" />
                )
              }
              onSelect={toggleFocusMode}
            >
              <span className="flex-1">{focusMode ? 'Show the toolbar' : 'Focus mode'}</span>
              <kbd className="rounded-sm border border-line-2 px-1 font-mono text-xs text-ink-3">
                ⌘.
              </kbd>
            </MenuItem>
            {/* Beneath focus mode, because both are "put the editor back
                the way I can work in it" — and in the overflow rather than the
                bar, because you press it on the day a dock ends up somewhere
                you cannot drag it back from, and not otherwise.

                Focus mode is pointedly *not* one of the things it resets: that
                default is on, so a reset would hide the toolbar this item
                lives on, and a control that removes itself when pressed is not
                a way back from anything (`editor-prefs.ts`). */}
            <MenuItem
              icon={<LayoutDashboard className="h-4 w-4" />}
              onSelect={() => resetEditorLayout()}
            >
              Reset layout
            </MenuItem>
          </MenuContent>
        </Menu>
        )}
    </>
  );

  /* The pill the two floating clusters share. Translucent over the canvas so it
     reads as chrome laid on the workflow rather than a bar the workflow was cut
     to fit, which is the whole point of the mode. */
  /* `top-6`, not `top-3`: the same inset the step panel's card floats at, so
     every floating section in the editor shares one top edge (see
     `FLOAT_TOP_CLASS`). */
  const PILL =
    'pointer-events-auto flex items-center gap-2 rounded-full ' +
    'border border-line-2 bg-surface/95 px-2 py-1 shadow-pop backdrop-blur';

  /* Chrome that floats over the canvas. Handed to `FlowCanvas` rather than
     rendered here, because it belongs to the canvas *column* and not to the
     editor: the step panel is a column beside it, and a layer spanning the
     whole editor would centre these banners across the panel too and land the
     right-hand pill cluster on the panel's own header. */
  const canvasOverlay = (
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
        <FlowIssuesBanner
          issues={refusalIssues}
          fallbackMessage={refusalMessage ? `${refusalPrefix}${refusalMessage}` : refusalPrefix || null}
          onSelectNode={setIssueFocusNodeId}
          onDismiss={() => setRefusal(null)}
        />
        <GateStatusBanner
          flowId={id}
          publishStatus={flow!.publish_status}
          onSettled={onPublishGateSettled}
        />
      </div>
      {focusMode && (
        /* `pointer-events-none` on the layer, `auto` on each pill: the canvas
            underneath must stay pannable everywhere the pills are not. */
        <div className={`pointer-events-none absolute inset-x-3 ${FLOAT_TOP_CLASS} z-40 flex items-start justify-between gap-3`}>
          {/* One row, not two pills each placed on its own: the actions keep
              their width and the identity gives way (its name truncates),
              where a fixed 48 % cap let the right pill land on the left one
              and cut "Step-by-step" to "Ste". */}
          <div className={`${PILL} min-w-0 overflow-hidden`}>{identityCluster}</div>
          <div className={`${PILL} shrink-0`}>
            {runCluster}
            {actionCluster}
          </div>
        </div>
      )}
    </>
  );

  return (
    <div className="flex h-full flex-col">
      {!focusMode && (
        <div className="flex items-center gap-2 border-b border-line bg-surface px-3 py-2">
          {identityCluster}
          {/* Rule 2a: the status side and the actions sit together at the
              right, 8px apart, with no spacer between them. */}
          <span className="ml-auto" />
          {runCluster}
          {actionCluster}
        </div>
      )}
      <CanvasModeStrip
        mode={canvasMode}
        onEditWithData={viewing && !crewFlow ? () => editorRun.setMode('edit') : undefined}
        onViewAsRan={editorRun.mode === 'edit' && editorRun.runId ? () => editorRun.setMode('view') : undefined}
        onDraft={viewingVersion ? exitVersionView : clearTestWith}
        onShowDifferences={runStepsDiffer ? () => setRunDiffOpen(true) : undefined}
        /* The strip's way back into a run that failed or was stopped. A
           viewed run switches to its data first; only the draft runs. */
        resumeFrom={resumeNodeId ?? undefined}
        onResume={
          resumeNodeId && canRun && !lockedOut && !viewingVersion && affordance.kind === 'test_run'
            ? () => {
                if (viewing) editorRun.setMode('edit');
                openRunPanel('resume', resumeNodeId);
              }
            : undefined
        }
        onStartFromVersion={
          runVersion !== null && runStepsDiffer
            ? () => setRestoreAsk({ version: runVersion, kind: 'run' })
            : undefined
        }
      />
      {staleDraft && !lockedOut && !readOnlyView && (
        <StaleDraftBand
          changedBy={staleDraft.changedBy}
          changedAt={staleDraft.changedAt}
          source={staleDraft.source}
          overwriting={save.isPending}
          onReview={openDraftHistory}
          onLoadLatest={() => {
            setStaleDraft(null);
            onLockRegained();
          }}
          onOverwrite={() => {
            baseRevisionRef.current = staleDraft.revisionId;
            setStaleDraft(null);
            save.mutate(isManagedByCode);
          }}
        />
      )}
      {lockedOut && editLock.state.kind === 'locked' && (
        <EditLockBand
          lock={editLock.state.lock}
          canTakeOver={editLock.state.lock.stale || isWorkspaceAdmin}
          takingOver={editLock.takingOver}
          error={editLock.takeOverError}
          onTakeOver={() => void editLock.takeOver()}
        />
      )}
      {/* `data-canvas-mode` re-points the canvas ground and dots at the mode's
          wash (editor/tokens.css). */}
      <div className="relative min-h-0 flex-1" data-canvas-mode={canvasMode.kind}>
        <CanvasModeFrame mode={canvasMode} />
        {/* A viewed run whose definition is gone (or still loading) has no
            canvas to draw — its results are shown without one, never refused. */}
        {canvasDefinition === null && viewingVersion ? (
          <p className="p-6 text-sm text-ink-3">Loading v{viewedVersionNumber}…</p>
        ) : canvasDefinition === null ? (
          <ViewedRunWithoutCanvas
            runId={editorRun.runId as string}
            loading={viewedDefinition.isPending}
          />
        ) : (
          /* Workbench redesign: the step drawer's footer reads the same
             save state the toolbar shows. */
          <DraftSaveContext.Provider
            value={{
              state: saveState,
              dirty: dirty && AUTOSAVE_ENABLED,
              onRetry: onSave,
              needsPress: isManagedByCode || childDraftCount > 0,
            }}
          >
          <FlowCanvas
            /* Keyed on the flow, not just its type. The canvas seeds its node
               state from `definition` once, at mount, and nothing syncs it
               afterwards — so navigating editor→editor (which does NOT remount
               this page) used to leave the previous flow's graph on screen under
               the new flow's name. Unreachable until recently, because the only way
               into a child flow was a new tab. A remount is also the right reset
               for everything else that is per-flow: undo history, selection, and
               the inspector. */
            agentDrift={driftItems}
            key={
              viewing
                ? `view:${editorRun.runId}`
                : viewingVersion
                  ? `version:${viewedVersionNumber}`
                  : `${flow!.flow_type}:${id}:${lockEpoch}`
            }
            /* Leaving a viewed run remounts the canvas (the key above); the run
               drawer comes back as it was — on the list, with its filters —
               rather than folding to its resting state. */
            initialDrawerMode={readOnlyView ? undefined : drawerMode.current}
            onDrawerModeChange={rememberDrawerMode}
            flowId={id}
            flowName={flow!.name}
            onChildDraftsChange={draftOnly(onChildDraftsChange)}
            savedChildren={savedChildren}
            restoredDraft={draftOnly(restoredDraft ?? undefined)}
            onRestoreStep={draftOnly(onRestoreStep)}
            onViewVersion={readOnlyView ? undefined : openVersionView}
            publishedVersion={flow!.published_version}
            /* The run's own definition while viewing it; see `canvasDefinition`. */
            definition={canvasDefinition}
            readOnly={readOnlyView || lockedOut}
            readOnlyPill={
              viewingVersion
                ? { reason: `v${viewedVersionNumber} is a published version, so it can’t be edited here` }
                : viewing
                  ? {
                      reason: 'this is a past run, as it ran',
                      action:
                        crewFlow
                          ? undefined
                          : { label: 'Edit with this data', onSelect: () => editorRun.setMode('edit') },
                    }
                  : undefined
            }
            /* Viewing a run, the header carries Save as test case. */
            saveRunAsCase={!readOnlyView}
            /* The draft's variables, for the step panel's "This run"
               group. Read the same way the settings dialog reads them — the live
               draft when there is one, the loaded definition otherwise — because
               the canvas seeds `definition` once at mount and a variable declared
               this session would otherwise be missing from the menu that offers
               it. Saving settings closes the dialog, which re-renders this page,
               which is what carries the new list down. */
            variables={(draft.current ?? editorDefinition)?.variables}
            onEditVariables={draftOnly(() => setSettingsOpen(true))}
            onDeclareVariable={draftOnly(onDeclareVariable)}
            manifests={manifests}
            chatFocusSignal={chatFocusSignal}
            chatHideSignal={chatHideSignal}
            onTestChatShownChange={setTestChatShown}
            /* The member panel's "Test this member" asks for the same
               bump the header's "Try your crew" makes, so both routes into the Test
               tab are one counter and one behaviour. */
            onTestChat={draftOnly(() => setChatFocusSignal((signal) => signal + 1))}
            onDefinitionChange={draftOnly(onDefinitionChange)}
            onLintChange={draftOnly(setLintIssues)}
            run={progress}
            // Partial "Run from here" is a pipeline test-run path; keeping it
            // behind the same helper as the header button means a crew editor has
            // no route to `startTestRun` at all (step 4, DoD-2).
            onRunFrom={draftOnly(
              affordance.kind === 'test_run' ? (nodeId) => openRunPanel('continue', nodeId, nodeId) : undefined
            )}
            // The whole-draft run, for ⌘K. Behind the same affordance helper, so
            // a crew editor still has no route to `startTestRun` at all — not
            // from a control and not from a keystroke.
            onTestRun={draftOnly(affordance.kind === 'test_run' ? () => openRunPanel('run') : undefined)}
            /* Test step sends the draft as edited; Continue
               from here is a real run of the step and everything after it, on
               the Test with source, dry-run unless sent for real. */
            getDefinition={() => draft.current ?? flowQuery.data?.definition}
            onBuildProgress={draftOnly((progress) =>
              setOnlyDryRun((current) =>
                current.join() === progress.onlyDryRun.join() ? current : progress.onlyDryRun,
              )
            )}
            onMigratePins={draftOnly(async (body) => {
              await pinsToDefaultCase(id, {
                ports: body.ports,
                triggers: body.triggers,
                pins: body.pins as unknown as Record<string, Array<Record<string, unknown>>>,
              });
              await queryClient.invalidateQueries({ queryKey: flowSuitesKey(id) });
            })}
            /* 6.1: re-run only the step feeding a stale input, on the open run's
               data for everything before it; nothing downstream executes. */
            onRefreshInput={draftOnly(
              affordance.kind === 'test_run'
                ? (sourceId, sourceRunId) =>
                    run.mutate({
                      startNodeId: sourceId,
                      // A refresh re-runs one step on the run's data; it sends nothing.
                      options: { scope: 'step', sourceRunId, dryRun: true },
                    })
                : undefined
            )}
            /* Continue from here opens the run
               panel on this step; the panel's own button runs. */
            onContinueFrom={draftOnly(
              affordance.kind === 'test_run' ? (nodeId) => openRunPanel('continue', nodeId, nodeId) : undefined
            )}
            /* A step that failed in the pinned run resumes from its
               Output pane: the panel again, started on it. */
            onResumeFrom={draftOnly(
              affordance.kind === 'test_run' && pinnedEnded
                ? (nodeId: string) => openRunPanel('resume', nodeId)
                : undefined
            )}
            runPlan={
              runPanel && affordance.kind === 'test_run' && !readOnlyView && !lockedOut
                ? {
                    entry: panelEntry ?? runPanel.entry,
                    rows: panelRows,
                    loading: panelPlan.isFetching,
                    error: panelPlan.error ? 'Couldn’t plan this run — try again.' : null,
                    dataFrom: panelDataFrom,
                    startNodeId: panelStart,
                    wholeDraft: testWith.kind !== 'run',
                    startOptions: panelStartOptions,
                    /* Start at moves the start; a whole-draft run is Run…, a
                       start on a step is Continue (Resume stays Resume). */
                    onStartChange: (startNodeId) =>
                      setRunPanel(
                        (current) =>
                          current && {
                            ...current,
                            startNodeId,
                            entry: !startNodeId ? 'run' : current.entry === 'run' ? 'continue' : current.entry,
                          },
                      ),
                    flowName: flowQuery.data?.name,
                    failure: panelFailure,
                    gate: panelGate,
                    backTo: runPanel.backTo,
                    openSignal: runPanel.openSignal,
                    running: run.isPending,
                    onChoose: (nodeId, source) => setPlanChoices((current) => ({ ...current, [nodeId]: source })),
                    onChooseAll: setPlanChoices,
                    onClose: () => setRunPanel(null),
                    onRun: () => {
                      if (!panelRows) return;
                      startPanelRun(
                        {
                          startNodeId: panelStart,
                          options: {
                            ...(panelStart ? { scope: 'from' as const } : {}),
                            ...panelSource,
                            ...compileRows(panelRows),
                          },
                        },
                        panelRows,
                      );
                    },
                    /* The rows it ran with, now the run's progress and
                       then its result. */
                    ...(runPanel.ran
                      ? {
                          rows: runPanel.ran.rows,
                          loading: false,
                          error: null,
                          dataFrom: runPanel.ran.dataFrom,
                        }
                      : {}),
                    phase: panelPhase,
                    outcomes: panelOutcomes,
                    errors: panelErrors,
                    runStatus: panelRun?.status ?? null,
                    onStop: runPanel.ran ? () => cancelTestRun.mutate(runPanel.ran!.runId) : undefined,
                    stopping: cancelTestRun.isPending || (cancelTestRun.isSuccess && panelPhase === 'progress'),
                    onBackToPlan: () => setRunPanel((current) => current && { ...current, ran: undefined }),
                    onRunAgain: runPanel.ran
                      ? () => startPanelRun(runPanel.ran!.request, runPanel.ran!.rows)
                      : undefined,
                    onResumeFrom: (nodeId) => openRunPanel('resume', nodeId),
                    /* The result line says which run the reused rows came
                       from, and the ended run can be saved as a test case. */
                    reusedFrom: runPanel.ran?.request.options.sourceRunId
                      ? `run #${shortRunId(runPanel.ran.request.options.sourceRunId)}`
                      : undefined,
                    onSaveAsCase:
                      runPanel.ran && panelPhase === 'result'
                        ? () => setSavingPanelRun(runPanel.ran!.runId)
                        : undefined,
                  }
                : null
            }
            /* The way out of the inspector's "another run is in progress"
               banner. Cancel first and start only once the run is actually
               terminal — firing both together would race the worker, and the
               backend refuses a second run while one is in flight, so the
               optimistic version's failure mode is "nothing happened" with a
               banner still saying a run is in progress. */
            onStopAndRun={draftOnly(
              affordance.kind === 'test_run'
                ? (nodeId) =>
                    cancelTestRun.mutateAsync(progress!.runId).then(
                      () => openRunPanel('continue', nodeId, nodeId),
                      // A refused cancel already surfaced through `setRefusal`;
                      // starting a second run on top of one we failed to stop
                      // would be the worse of the two outcomes.
                      () => undefined,
                    )
                : undefined
            )}
            runPending={run.isPending || running}
            focusNodeId={issueFocusNodeId ?? focusNodeId}
            /* The canvas owns the keyboard and the command palette, so ⌘. and the
               "show the chrome" command live there; the state lives here because
               it also drives the app shell. */
            focusMode={focusMode}
            onToggleFocusMode={toggleFocusMode}
            trail={trail}
            restoreViewport={drillIn?.viewport ?? null}
            canvasOverlay={canvasOverlay}
          />
          </DraftSaveContext.Provider>
        )}
      </div>
      {/* The dialog, at the page root: `Modal` is `position: fixed` without a
          portal, and the header pill's backdrop blur makes it the containing
          block — inside it the dialog was clipped to the pill. */}
      {canSaveRunAsCase && (
        <SaveRunAsCaseDialog
          flowId={id}
          runId={editorRun.runId as string}
          open={savingRunAsCase}
          onClose={() => setSavingRunAsCase(false)}
          crew={flow!.flow_type === 'crew'}
        />
      )}
      {savingPanelRun && (
        <SaveRunAsCaseDialog
          flowId={id}
          runId={savingPanelRun}
          open
          onClose={() => setSavingPanelRun(null)}
          crew={flow!.flow_type === 'crew'}
        />
      )}
      {historyOpen && (
        <VersionHistoryDialog
          flowId={id}
          currentDraft={draft.current ?? editorDefinition}
          onClose={() => {
            setHistoryOpen(false);
            setHistoryTab('published');
          }}
          onRolledBack={onRolledBack}
          initialTab={historyTab}
          onRestoreDraft={onRestoreDraft}
          managedByCode={isManagedByCode}
          onRestoreVersion={onRestoreVersion}
          draftHasChanges={changeCount !== 0}
          hasChildren={flow!.sub_workflow_ids.length > 0}
          canDelete={canDeleteFlow}
          onViewVersion={(version) => {
            setHistoryOpen(false);
            setHistoryTab('published');
            openVersionView(version);
          }}
        />
      )}
      {/* One confirm for both ways a version replaces the draft from
          outside the history dialog. Nothing is published either way. */}
      <ConfirmDialog
        isOpen={restoreAsk !== null}
        onClose={() => {
          setRestoreAsk(null);
          restoreVersion.reset();
        }}
        onConfirm={() =>
          restoreAsk &&
          restoreVersion.mutate(restoreAsk.version, {
            /* Restored from the viewed version — the draft is now it, so
               show the draft. */
            onSuccess: () => {
              if (restoreAsk.kind === 'view') exitVersionView();
              /* Restored from a viewed crew run — the draft is now the
                 crew that ran, so show the draft. */
              if (restoreAsk.kind === 'run' && viewing) editorRun.clear();
            },
          })
        }
        title={
          restoreAsk?.kind === 'discard'
            ? 'Discard the draft’s changes?'
            : restoreAsk?.kind === 'view'
              ? `Restore v${restoreAsk.version} to the draft?`
              : `Start from v${restoreAsk?.version ?? ''} instead?`
        }
        description={
          <>
            The draft is replaced with v{restoreAsk?.version}
            {restoreAsk?.kind === 'discard'
              ? ', the live version'
              : restoreAsk?.kind === 'view'
                ? ''
                : ', the version this run used'}
            .
            Nothing is published. Your current draft is kept in Draft history
            {flow!.sub_workflow_ids.length > 0 ? '; child workflows keep their own drafts' : ''}.
          </>
        }
        confirmLabel={
          restoreAsk?.kind === 'discard'
            ? 'Discard changes'
            : restoreAsk?.kind === 'view'
              ? 'Restore to draft'
              : `Start from v${restoreAsk?.version ?? ''}`
        }
        isConfirming={restoreVersion.isPending}
        error={restoreVersion.error ? 'Couldn’t restore that version into the draft — try again.' : null}
      />
      {runDiffOpen && runDiff && (
        <Modal
          isOpen
          onClose={() => setRunDiffOpen(false)}
          title="Differences from the run"
          description={`What the draft changed since ${
            runVersion !== null ? `v${runVersion}` : 'the draft'
          } ran this. ${crewFlow ? 'Members' : 'Steps'} removed since the run are listed too.`}
          maxWidth={520}
        >
          <DiffList diff={runDiff} />
        </Modal>
      )}
      {exportOpen && (
        <ExportWorkflowDialog
          flowId={id}
          flowName={flowQuery.data?.name ?? 'this workflow'}
          onClose={() => setExportOpen(false)}
        />
      )}
      {publishOpen && (
        <PublishTemplateModal flowId={id} onClose={() => setPublishOpen(false)} />
      )}
      {settingsOpen && (
        <FlowSettingsDialog
          flowId={id}
          settings={(draft.current ?? editorDefinition)?.settings}
          variables={(draft.current ?? editorDefinition)?.variables}
          onClose={() => setSettingsOpen(false)}
          onSave={onSaveSettings}
          conversion={{
            flowType: flow!.flow_type,
            eligibility: conversionEligibility(draft.current ?? editorDefinition),
            published: flow!.published_version > 0,
            pending:
              changeType.isPending ||
              composePipelineFromCrew.isPending ||
              composeCrewFromPipeline.isPending,
            onChangeType: () => changeType.mutate(),
            onCompose: () =>
              flow!.flow_type === 'crew'
                ? composePipelineFromCrew.mutate()
                : composeCrewFromPipeline.mutate(),
          }}
        />
      )}
      <Modal
        isOpen={confirmSaveOpen}
        onClose={() => setConfirmSaveOpen(false)}
        title="Override code-managed workflow?"
        description="This workflow is compiled from a code project — the repository is its source of truth. Saving your hand-edit here will be overwritten the next time someone runs tamtree push."
        maxWidth={460}
        footer={
          <>
            <Button variant="ghost" size="sm" onClick={() => setConfirmSaveOpen(false)}>
              Cancel
            </Button>
            <Button
              size="sm"
              onClick={() => {
                setConfirmSaveOpen(false);
                save.mutate(true);
              }}
            >
              Override and save
            </Button>
          </>
        }
      />
      <Modal
        isOpen={confirmDeactivate !== null}
        onClose={() => setConfirmDeactivate(null)}
        title="Turn off this workflow?"
        description={
          confirmDeactivate
            ? `${confirmDeactivate.items} item${confirmDeactivate.items === 1 ? ' is' : 's are'} waiting in digest ${confirmDeactivate.digests.join(', ')}. They will be released when you turn this workflow back on.`
            : undefined
        }
        maxWidth={460}
        footer={
          <>
            <Button variant="ghost" size="sm" onClick={() => setConfirmDeactivate(null)}>
              Cancel
            </Button>
            <Button
              size="sm"
              onClick={() => {
                setConfirmDeactivate(null);
                toggleActive.mutate(false);
              }}
            >
              Turn off
            </Button>
          </>
        }
      />
      <Modal
        isOpen={confirmDryRunOpen}
        onClose={() => setConfirmDryRunOpen(false)}
        title="Publish steps that were only ever dry-run?"
        description={`${onlyDryRun.join(', ')} ${onlyDryRun.length === 1 ? 'sends' : 'send'}, charges or writes, and in this session ${onlyDryRun.length === 1 ? 'it was' : 'they were'} only ever tested as a dry run. Once published, ${onlyDryRun.length === 1 ? 'it runs' : 'they run'} for real.`}
        maxWidth={460}
        footer={
          <>
            <Button variant="ghost" size="sm" onClick={() => setConfirmDryRunOpen(false)}>
              Cancel
            </Button>
            <Button
              size="sm"
              onClick={() => {
                setConfirmDryRunOpen(false);
                if (mandatoryDependsOnUnusableJudge) setConfirmPublishOpen(true);
                else setNoteOpen(true);
              }}
            >
              Publish anyway
            </Button>
          </>
        }
      />
      <Modal
        isOpen={confirmPublishOpen}
        onClose={() => setConfirmPublishOpen(false)}
        title="Publish without a working AI reviewer?"
        description={`This workspace has mandatory policies, but the AI reviewer${judgeQuery.data?.profile_name ? ` ("${judgeQuery.data.profile_name}")` : ''} can't produce real verdicts right now — those checks will report errors instead of catching anything. Fix this on the Trust page, or publish anyway.`}
        maxWidth={460}
        footer={
          <>
            <Button variant="ghost" size="sm" onClick={() => setConfirmPublishOpen(false)}>
              Cancel
            </Button>
            <Button
              size="sm"
              onClick={() => {
                setConfirmPublishOpen(false);
                setNoteOpen(true);
              }}
            >
              Publish anyway
            </Button>
          </>
        }
      />
      <PublishNoteDialog
        isOpen={noteOpen}
        onClose={() => setNoteOpen(false)}
        note={publishNote}
        onNoteChange={setPublishNote}
        publishedVersion={flow!.published_version}
        isActive={flow!.is_active}
        changeCount={changeCount}
        triggerNames={draftTriggers}
        onPublish={(activate) => {
          setNoteOpen(false);
          publishNoteRef.current = publishNote;
          publish.mutate(activate);
        }}
      />
      {/* The same question `/runs/:id` asks, in the same words. The
          editor's Stop now reaches runs this session did not start, and
          cancelling someone else's run on a single unguarded click is not the
          same act as cancelling the test run you fired ten seconds ago. */}
      <StopRunDialog
        isOpen={confirmingStop}
        isStopping={cancelTestRun.isPending}
        onClose={() => setConfirmingStop(false)}
        onConfirm={() => {
          setConfirmingStop(false);
          if (stoppableRunId) cancelTestRun.mutate(stoppableRunId);
        }}
      />
    </div>
  );
}

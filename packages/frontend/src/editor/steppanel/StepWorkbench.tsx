/**
 * –3.5: the drawer a step opens in.
 *
 * Input · Settings · Output side by side, each collapsible to a 40 px spine
 * that keeps its name and a one-line summary (⌘1 / ⌘2 / ⌘3; at least one stays
 * open; the layout is remembered). Settings is the step's existing param panel,
 * unchanged — every node type's params render there — so this component owns
 * only the data either side of it:
 *
 * - **Input** (3.4): what arrives — Schema (type, "seen in N of M items",
 *   array length), Records, JSON — for one item at a time.
 * - **Output** (3.5): what came back in the run on screen — Output, Sent (what
 *   the step sent, or in a dry run would have sent) and Logs, with status,
 *   items, duration and cost.
 */
import { useMutation, useQueries, useQuery, useQueryClient } from '@tanstack/react-query';
import {
  Braces,
  Check,
  ChevronLeft,
  ChevronRight,
  CircleAlert,
  CircleCheck,
  CircleX,
  Copy,
  FlaskConical,
  GitCompare,
  ListTree,
  Loader2,
  MousePointerClick,
  PanelLeftClose,
  PanelLeftOpen,
  PanelRightClose,
  PanelRightOpen,
  Pin,
  History,
  Play,
  Rows3,
  ScrollText,
  Send,
  Table2,
  TriangleAlert,
  X,
  type LucideIcon,
} from 'lucide-react';
import { type ReactNode, useCallback, useEffect, useMemo, useRef, useState } from 'react';

import {
  Button,
  Menu,
  MenuContent,
  MenuItem,
  MenuTrigger,
  noticeBox,
  noticeInk,
  SegmentedTabs,
} from '../../components/ui';

import { ItemRecords } from '../../components/runs/runtree/ItemRecords';
import {
  type StepTestResult,
  type TestStepMode,
  getNodeOutput,
  getRunSteps,
  testStep,
} from '../../lib/api/flows';
import { cn } from '../../lib/ui/utils';
import { type Catalog, fieldDragKey } from '../insertpicker/catalog';
import { buildExpressionCatalog, VARIABLES_GROUP_ID } from '../insertpicker/expression-adapter';
import { InsertPanel } from '../insertpicker/InsertPicker';
import { expressionInsertStrategy } from '../insertpicker/insert-strategy';
import { refKey } from '../params/pill-types';
import { type CaseScope, TestWithMenu } from '../test-data/TestWithMenu';
import { upstreamPorts } from '../params/upstream-ref';
import { useStepContracts } from '../use-step-contract';
import type { VariableSpec } from '../types';
import { InsertTargetProvider, useInsertTarget } from './insert-target';
import { dataFields } from '../insertpicker/data-adapter';
import {
  FlowDataContext,
  ORIGIN_LABEL,
  type StepData,
  recordStepData,
  sourceKey,
  useCaseName,
  useFlowData,
} from './flow-data';
import type { PinnedData, PinnedItem } from '../types';
import type { InboundSource } from './MergeInputsCard';
import type { UpstreamRef } from '../params/upstream-ref';
import { useTestWith } from '../test-data/use-test-with';
import { type Attempt, recordAttempt, useAttempts } from './attempts';
import { useStepInput } from './InputCard';
import { ItemTable } from './ItemTable';
import { TestStepPlan, WorkbenchHeader } from './WorkbenchHeader';
import { TestsMenu } from './CaseStrip';
import { AgentActions } from './AgentActions';
import { CaseControls, useCaseMock } from './CaseControls';
import type { FixtureMock } from '../../lib/api/evals';
import { shortRunId } from '../run/use-editor-run';
import type { RunChange } from '../publish/staleness';
import type { SendPlanSteps } from '../run/send-plan';
import { RunBannerSlotContext } from './run-banner-slot';
import { type DiffLine, describeLine, diffValues, shapeDiff } from './attempt-diff';
import { RECORD_KEY, recordLocation, resultPhrase } from './result-phrase';
import {
  type Rail,
  type RailStep,
  carriedInput,
  carryInput,
  railDirection,
  useCarriedInput,
} from './step-rail';
import {
  type PaneId,
  type PaneLayout,
  PANE_SPINE_PX,
  type ShapeDelta,
  inputFieldRef,
  JSON_PREVIEW_LIMIT,
  jsonPreview,
  paneForShortcut,
  shapeDelta,
  readPaneLayout,
  togglePane,
  writePaneLayout,
} from './workbench-layout';

/** Manifest categories whose steps cost nothing to run in a test: no model
 *  call, no wait, no human. Only these run on their own to fill the Input. */
const SAFE_TO_AUTORUN = new Set(['Triggers', 'Logic', 'Data']);

const PANE_LABEL: Record<PaneId, string> = { input: 'Input', settings: 'Settings', output: 'Output' };

/** Settings is the pane you work in, so it takes the larger share: the side
 *  panes are what you read from and what you check. */
const SETTINGS_GROW = 1.45;

export interface StepWorkbenchProps {
  nodeId: string;
  runId?: string;
  upstreamSteps: UpstreamRef[];
  pinnedData?: PinnedData;
  /** The Settings pane: the step's param panel. */
  children: ReactNode;
  /** A first step has no input; the pane says so rather than looking broken. */
  isFirstStep?: boolean;
  /** 4.2: the run controls. Absent (tests, read-only) draws no header. */
  flowId?: string;
  stepName?: string;
  /** The step's params now, for the attempt's config snapshot. */
  params?: Record<string, unknown>;
  /** The manifest's defaults: with `params`, the settings a pin records and
   *  Compare reads against a recording. */
  paramDefaults?: Record<string, unknown>;
  hasDownstream?: boolean;
  /** The draft as edited, unsaved changes included. */
  getDefinition?: () => unknown;
  /** Continue from here: a real `scope=from` run, started by the editor. */
  onContinue?: () => void;
  /** This step failed in the pinned run; the run panel, started
   *  here on that run's data. */
  onResume?: () => void;
  /** What the header's Sends control needs from the graph. */
  sendPlanSteps?: SendPlanSteps;
  /** 4.3: the steps either side, and how to move to one. */
  rail?: Rail;
  onMoveTo?: (nodeId: string) => void;
  /** 4.4: put an attempt's config back on the step, as one undo entry. */
  onRestoreConfig?: (params: Record<string, unknown>) => void;
  /** 3.4: the edges landing on this step, by input port, for a join. */
  inboundSources?: InboundSource[];
  /** 6.1: edited since the open run; a step feeding it was. */
  changedSinceRun?: boolean;
  inputStale?: boolean;
  /** Which fields changed since the run, here and upstream. */
  runChange?: RunChange | null;
  onRefreshInput?: (sourceNodeId: string) => void;
  /** The flow's variables, for the Input pane's Variables group — the same
   *  catalogue an `{ } Insert data` chip opens. */
  variables?: readonly VariableSpec[];
  onEditVariables?: () => void;
  /** A trigger starts the flow: nothing flows into it, so its Input pane
   *  starts collapsed rather than taking a third of the drawer to say so. */
  isTrigger?: boolean;
  /** Close the drawer: the header bar's ×, beside the run controls. */
  onClose?: () => void;
  /** The bar's breadcrumb, `Workflows / <flow> / <step>`. */
  flowName?: string;
  /** Where this step sits in execution order, for the `3 of 9` chip. */
  position?: { position: number; total: number };
  /** Whose settings this step's panel edits while a case is loaded,
   *  carried by the bar's one case chip. */
  caseScope?: CaseScope;
  /** The step's node type, for its result in its own words. */
  /** The step is a crew's lead or member. A crew run writes no output
   *  for either: its work is the conversation, so "returned nothing" and an
   *  item count of 0 would both say something false. */
  crewStep?: boolean;
  nodeType?: string;
  /** The flow toolbar is hidden while this drawer is open (focus mode),
   *  so the bar carries the flow's Tests ▾ — otherwise Run all would be out
   *  of reach until the drawer closed. */
  showTestsMenu?: boolean;
}

export function StepWorkbench({
  nodeId,
  runId,
  upstreamSteps,
  pinnedData,
  children,
  isFirstStep,
  flowId,
  stepName,
  params,
  paramDefaults,
  hasDownstream = false,
  getDefinition,
  onContinue,
  onResume,
  sendPlanSteps,
  rail,
  onMoveTo,
  onRestoreConfig,
  changedSinceRun = false,
  inputStale = false,
  runChange = null,
  onRefreshInput,
  inboundSources = [],
  variables,
  onEditVariables,
  isTrigger = false,
  onClose,
  flowName,
  position,
  caseScope,
  crewStep = false,
  nodeType,
  showTestsMenu = false,
}: StepWorkbenchProps) {
  const [storedLayout, setLayout] = useState<PaneLayout>(readPaneLayout);
  // A step with nothing wired in has no input to show: its Input pane starts
  // as a spine, opened only on request and never written to the remembered
  // layout (the next step with an input should still get its pane).
  const [emptyInputOpen, setEmptyInputOpen] = useState(false);
  const layout: PaneLayout = isFirstStep ? { ...storedLayout, input: emptyInputOpen } : storedLayout;
  const toggle = useCallback(
    (pane: PaneId) => {
      if (pane === 'input' && isFirstStep) {
        setEmptyInputOpen((open) => !open);
        return;
      }
      setLayout((current) => {
        const next = togglePane(current, pane);
        writePaneLayout(next);
        return next;
      });
    },
    [isFirstStep],
  );

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      const pane = paneForShortcut(event);
      if (!pane) return;
      event.preventDefault();
      toggle(pane);
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [toggle]);

  const { selection } = useTestWith();
  // An unpinned step's recording, for Compare.
  const { testCase: caseMockCase, mock: caseMock } = useCaseMock(flowId, nodeId, selection);
  const source = sourceKey(selection);
  const caseName = useCaseName(flowId, selection);
  // The flow's one send setting, shared with the toolbar's Run.
  /* Whether Test step sends this step for real — its own
     choice on its button, never a flow setting. Preview until picked. */
  const [testSends, setTestSends] = useState(false);
  const testWithLabel =
    selection.kind === 'case'
      ? `"${caseName ?? 'the selected case'}"`
      : selection.kind === 'run'
        ? `the data of run #${selection.runId.slice(-6)}`
        : 'pinned data';
  const testSource =
    selection.kind === 'case'
      ? { case_id: selection.caseId }
      : selection.kind === 'run'
        ? { run_id: selection.runId }
        : undefined;

  // Everything this step can read, with values: each earlier step's data for
  // the Test with source on screen (and a trigger's own test data).
  const triggerId = isTrigger ? nodeId : upstreamSteps.find((step) => step.isTrigger)?.id;
  const stepIds = useMemo(
    () => [...(isTrigger ? [nodeId] : []), ...upstreamSteps.map((step) => step.id)],
    [isTrigger, nodeId, upstreamSteps],
  );
  const flowData = useFlowData({ flowId, selection, runId, pinnedData, stepIds, triggerId });

  const stepInput = useStepInput({ upstreamSteps, runId, pinnedData });
  const direct = upstreamSteps[0];
  const directPort = rail?.previous.find((step) => step.id === direct?.id)?.port ?? 'main';
  const directData = direct ? flowData[direct.id] : undefined;
  // 4.3: the previous step's attempt, carried here by the rail, is
  // this step's input until something else is chosen.
  const carried = useCarriedInput(flowId, nodeId);
  const input = carried
    ? {
        ...stepInput,
        items: carried.items as unknown as PinnedItem[],
        hasPin: false,
        isLoading: false,
        source: { ...(stepInput.source ?? { id: carried.from }), name: carried.from },
      }
    : directData
      ? {
          ...stepInput,
          items: (directData.ports[directPort] ?? []) as unknown as PinnedItem[],
          hasPin: directData.origin === 'pin',
          isLoading: false,
          origin: directData.origin,
        }
      : stepInput;
  const runOutput = useStepOutput(runId, nodeId);
  const joinPorts = useJoinInputs(inboundSources, rail, runId, pinnedData);
  // What a Test step is tested on, by input port, kept with the attempt so
  // Save as test case can pin it on the steps feeding this one.
  const testedInputs: Record<string, Array<Record<string, unknown>>> | undefined = carried
    ? { main: carried.items }
    : joinPorts
      ? Object.fromEntries(
          Object.entries(joinPorts).map(([port, entry]) => [
            port,
            entry.items as unknown as Array<Record<string, unknown>>,
          ]),
        )
      : input.items.length > 0
        ? { main: input.items as unknown as Array<Record<string, unknown>> }
        : undefined;
  const attempts = useAttempts(flowId, nodeId);
  const [attemptIndex, setAttemptIndex] = useState(0);
  const [testError, setTestError] = useState<string | null>(null);
  // 5.4: where ParamPanel portals its run banner; absent while Output is collapsed.
  const [bannerSlot, setBannerSlot] = useState<HTMLElement | null>(null);
  /* The newest evidence is the one to look at: a new attempt, or a run that
     finished after the latest attempt (Continue from here kept showing an
     older Test step). -1 shows the run. */
  const latestAttemptAt = attempts[0]?.at ?? 0;
  /* A step the picked case replays shows its pin (Pin again › Old output kept
     showing the run's value): pinning, or opening the step pinned, is newer
     than every attempt before it. A run doesn't outrank the pin. */
  const pinReplayed = Boolean(caseMock) && caseMock?.replay !== false;
  const [pinnedAt, setPinnedAt] = useState<number | null>(null);
  useEffect(() => setPinnedAt(pinReplayed ? Date.now() : null), [pinReplayed]);
  const pinNewer = pinnedAt != null && latestAttemptAt < pinnedAt;
  const runNewer =
    !pinReplayed && Boolean(runId) && runOutput.finishedAt != null && latestAttemptAt < runOutput.finishedAt;
  useEffect(() => setAttemptIndex(runNewer || pinNewer ? -1 : 0), [attempts.length, runNewer, pinNewer]);
  const shown = attemptIndex >= 0 ? attempts[attemptIndex] : undefined;
  const triggerData = isTrigger ? flowData[nodeId] : undefined;
  /* The run's output
     is what this pane falls back to (no attempt shown), but the step — or one
     before it — changed since that run. Shown, dimmed and labelled, with
     exactly what changed: withholding it hid the very data a resume feeds
     downstream. Until the run's definition loads, the fields are unknown. */
  const staleRun: RunChange | null =
    !shown && !pinReplayed && runId && (changedSinceRun || inputStale)
      ? (runChange ?? { runId, fields: [], feeding: [] })
      : null;
  /* With a case picked and no attempt on screen, the step's
     pin is its output — replayed (even with a run open), or, unpinned and no
     run open, only recorded. */
  const casePinned =
    !shown && caseMock && (pinReplayed || !runId)
      ? caseOutput(caseMock, caseMockCase?.name || 'the test case')
      : null;
  const output = shown
    ? attemptOutput(shown, attemptIndex, attempts.length)
    : !runId && triggerData
      ? triggerOutput(triggerData, selection.kind === 'run' ? selection.runId : undefined)
      : (casePinned ?? runOutput);

  const keep = (result: StepTestResult, ranNode: string) => {
    if (!flowId) return;
    recordStepData(flowId, source, {
      ...(result.upstream_outputs ?? {}),
      ...(result.status === 'succeeded' ? { [ranNode]: result.ports } : {}),
    });
  };

  const test = useMutation({
    mutationFn: (mode: TestStepMode) =>
      testStep(flowId!, nodeId, {
        // The step sends only when Send is its choice, which travels as
        // `live`; the mode only says whether to use the pin.
        mode: mode === 'pinned' ? 'pinned' : 'dry_run',
        live: testSends && mode !== 'pinned' ? [nodeId] : [],
        ...(carried ? { inputs: { main: carried.items } } : {}),
        definition: getDefinition?.() ?? undefined,
        source: testSource,
      }),
    onSuccess: (result, mode) => {
      setTestError(null);
      keep(result, nodeId);
      recordAttempt(flowId!, nodeId, {
        mode,
        config: { ...(params ?? {}) },
        source:
          selection.kind === 'case'
            ? `case ${selection.caseId}`
            : selection.kind === 'run'
              ? `run #${selection.runId.slice(-6)}`
              : 'pins',
        inputs: testedInputs,
        result,
      });
      setLayout((current) => (current.output ? current : { ...current, output: true }));
    },
    onError: (error: unknown) =>
      setTestError(error instanceof Error ? error.message : 'The test could not start'),
  });

  // "Run earlier steps": one dry-run Test step of the step before this one,
  // which runs everything it needs first, fills every Input group.
  const loadInput = useMutation({
    mutationFn: () =>
      testStep(flowId!, direct!.id, {
        mode: 'dry_run',
        definition: getDefinition?.() ?? undefined,
        source: testSource,
      }),
    onSuccess: (result) => {
      keep(result, direct!.id);
      setTestError(result.status === 'succeeded' ? null : (result.error ?? 'An earlier step failed'));
    },
    onError: (error: unknown) =>
      setTestError(error instanceof Error ? error.message : 'The earlier steps could not run'),
  });
  // Pending is tracked off the promise, not `loadInput.isPending`: the
  // auto-load below starts from an effect, and StrictMode's dev remount
  // detaches the mutation observer from a mutation already in flight, so
  // `isPending` stayed true forever and "Running the earlier steps…" never
  // cleared, though the data had landed (`onSuccess` is the mutation's own).
  const [loadingInput, setLoadingInput] = useState(false);
  const startLoadInput = useCallback(() => {
    setLoadingInput(true);
    loadInput
      .mutateAsync()
      .catch(() => undefined)
      .finally(() => setLoadingInput(false));
  }, [loadInput]);
  const canLoadInput = Boolean(flowId && direct && !carried);
  // Fill the Input pane on open when the missing steps are free to run: no
  // model calls, no waits, nothing sent (a dry run guards the rest anyway).
  // Anything costlier waits for the author's click.
  const missing = upstreamSteps.filter((step) => !flowData[step.id]);
  // An open run is the data: never run anything over it.
  const autoLoad =
    canLoadInput &&
    !runId &&
    missing.length > 0 &&
    missing.every((step) => SAFE_TO_AUTORUN.has(step.manifest?.category ?? ''));
  const autoLoaded = useRef<string | null>(null);
  useEffect(() => {
    const key = `${nodeId}|${source}`;
    if (!autoLoad || autoLoaded.current === key || loadingInput) return;
    autoLoaded.current = key;
    startLoadInput();
  }, [autoLoad, nodeId, source, loadingInput, startLoadInput]);
  const fields = useInputCatalog({
    flowId,
    runId,
    upstreamSteps,
    variables,
    onEditVariables,
    data: flowData,
    onLoadInput: canLoadInput ? startLoadInput : undefined,
    loadingInput,
  });

  const summaries: Record<PaneId, string> = {
    input: isFirstStep
      ? isTrigger
        ? 'trigger · no input'
        : 'nothing wired in'
      : input.isLoading || loadingInput
        ? 'loading…'
        : input.items.length === 0
          ? 'no items yet'
          : `${input.items.length} item${input.items.length === 1 ? '' : 's'}`,
    settings: '',
    output: output.summary,
  };
  const hasOutput = Boolean(runId) || Boolean(shown) || Boolean(triggerData) || Boolean(casePinned);
  const outputCount = Object.values(output.ports).reduce((sum, items) => sum + items.length, 0);
  // The count beside each side pane's title: the same fact, said the same way.
  // A count pill beside each side pane's title ("Input 2"), with what
  // the count is of on hover; while loading or empty, the summary's words.
  const inputCount = input.items.length;
  const badges: Record<PaneId, string | undefined> = {
    input: isFirstStep
      ? undefined
      : input.isLoading || loadingInput || inputCount === 0
        ? summaries.input
        : String(inputCount),
    settings: undefined,
    output: hasOutput && !output.loading && !crewStep ? String(outputCount) : undefined,
  };
  const inputFrom = carried ? carried.from : input.source?.name;

  /** Move along the rail. Forward, the newest attempt rides along as the next
   *  step's input — the items it routed down that edge's port. */
  const moveTo = useCallback(
    (target: RailStep, direction: 'previous' | 'next') => {
      if (!onMoveTo) return;
      const latest = attempts[0];
      if (direction === 'next' && flowId && latest && latest.result.status === 'succeeded') {
        carryInput(flowId, target.id, {
          from: nodeId,
          dryRun: latest.result.dry_run,
          items: (latest.result.ports[target.port] ?? []) as Array<Record<string, unknown>>,
        });
      }
      onMoveTo(target.id);
    },
    [attempts, flowId, nodeId, onMoveTo],
  );

  useEffect(() => {
    if (!rail || !onMoveTo) return undefined;
    const onKey = (event: KeyboardEvent) => {
      const direction = railDirection(event);
      const target = direction ? rail[direction][0] : undefined;
      if (!direction || !target) return;
      event.preventDefault();
      moveTo(target, direction);
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [rail, onMoveTo, moveTo]);

  const railShown = Boolean(rail && onMoveTo && (rail.previous.length > 0 || rail.next.length > 0));
  const stepTitle = (
    <RailBar
      flowId={flowId}
      flowName={flowName}
      current={stepName ?? nodeId}
      rail={railShown ? rail : undefined}
      position={position}
      latestStatus={attempts[0]?.result.status}
      onMove={moveTo}
    />
  );
  // One bar: where you are on the flow, what data the test uses, the run
  // controls and the way out. The rail used to be a second bar under this
  // one, and the Settings card a third place naming the step and its
  // neighbours; the close lived inside the Settings card, a pane away from
  // everything else that acts on the drawer.
  const closeButton = onClose ? (
    <Button
      variant="icon"
      onClick={onClose}
      aria-label="Close the step panel"
      title="Close (Esc)"
      className="size-8 shrink-0 rounded-btn"
      icon={<X className="size-[18px]" aria-hidden />}
    />
  ) : null;
  const header =
    flowId !== undefined || railShown || closeButton ? (
      <div
        className="@container/bar pointer-events-auto mb-2 flex min-h-12 flex-wrap items-center justify-between gap-x-3 gap-y-1.5 rounded-lg border border-line-2 bg-surface px-3 py-1.5"
        data-testid="workbench-bar"
      >
        <div className="min-w-0 flex-1">{stepTitle}</div>
        <div className="flex shrink-0 items-center gap-2">
          {flowId !== undefined && (
            <>
              {/* One test control in view. With the flow bar hidden its Tests
                  menu comes here, and names the case itself (the scope band
                  says when the case keeps its own settings for this step).
                  Otherwise the chip names the case, and says in its menu when
                  the case keeps its own settings (read-only: edited in Evals).
                  None on a run's data (`?run=<id>&mode=edit`): that view runs
                  the draft on a past execution, not on the flow's tests. */}
              {selection.kind !== 'run' && (
                <>
                  {showTestsMenu ? (
                    <TestsMenu flowId={flowId} />
                  ) : (
                    <TestWithMenu flowId={flowId} variant="chip" scope={caseScope} />
                  )}
                  <span className="h-5 w-px bg-line-2" aria-hidden />
                </>
              )}
              <WorkbenchHeader
                flowId={flowId}
                nodeId={nodeId}
                stepName={stepName ?? nodeId}
                selection={selection}
                hasDownstream={hasDownstream}
                hasPin={Boolean(pinnedData?.[nodeId]?.length)}
                testing={test.isPending}
                sendPlanSteps={sendPlanSteps}
                sends={testSends}
                onSendsChange={setTestSends}
                onTestStep={(mode) => test.mutate(mode)}
                onContinue={onContinue}
              />
            </>
          )}
          {closeButton && flowId !== undefined && <span className="h-5 w-px bg-line-2" aria-hidden />}
          {closeButton}
        </div>
        {flowId !== undefined && (
          <TestStepPlan flowId={flowId} nodeId={nodeId} selection={selection} onFullPlan={onContinue} />
        )}
      </div>
    ) : null;

  // The run banner is about the open run; while Output shows an attempt it
  // would sit above a different result, so it stays in Settings then.
  return (
    <FlowDataContext.Provider value={flowData}>
    <InsertTargetProvider resetKey={nodeId}>
    <RunBannerSlotContext.Provider value={layout.output && !shown ? bannerSlot : null}>
    <div className="flex h-full min-h-0 w-full flex-col">
    {header}
    {testError && (
      <p className={`pointer-events-auto mb-2 rounded-lg border ${noticeBox('error')} px-3 py-1.5 text-sm text-danger-ink`}>
        {testError}
      </p>
    )}
    <div className="flex min-h-0 w-full flex-1 gap-2" data-testid="step-workbench">
      {(['input', 'settings', 'output'] as const).map((pane) => (
        <Pane
          key={pane}
          id={pane}
          open={layout[pane]}
          summary={summaries[pane]}
          onToggle={() => toggle(pane)}
          grow={pane === 'settings' ? SETTINGS_GROW : 1}
          badge={badges[pane]}
          headerState={pane === 'input' && !isFirstStep ? <InsertTargetState /> : undefined}
          source={pane === 'input' && !isFirstStep ? inputFrom : undefined}
        >
          {pane === 'input' ? (
            <>
            {inputStale && !carried && (
              <div className={`mb-2 flex items-center justify-between gap-2 rounded-btn border ${noticeBox('warn')} px-2 py-1.5 text-xs text-warn-ink`} data-testid="input-stale">
                <span>⟳ A step before this one changed since this run.</span>
                {onRefreshInput && input.source && (
                  <button
                    type="button"
                    className="font-[650] underline"
                    onClick={() => onRefreshInput(input.source!.id)}
                  >
                    Refresh input
                  </button>
                )}
              </div>
            )}
            <InputPane
              items={input.items}
              sourceName={
                carried
                  ? `${carried.dryRun ? 'a dry run' : 'an attempt'} of ${carried.from}`
                  : input.source?.name
              }
              loading={input.isLoading}
              isFirstStep={isFirstStep}
              isTrigger={isTrigger}
              flowId={flowId}
              catalog={fields.catalog}
              catalogLoading={fields.loading}
              missing={
                canLoadInput && !loadingInput && !autoLoad ? missing.map((step) => step.name) : []
              }
              loadingInput={loadingInput}
              onLoadInput={canLoadInput ? startLoadInput : undefined}
              pinned={input.hasPin}
              ports={carried ? undefined : joinPorts}
              sourceId={carried ? carried.from : input.source?.id}
              sourcePort={
                rail?.previous.find((step) => step.id === (carried ? carried.from : input.source?.id))
                  ?.port
              }
            />
            </>
          ) : pane === 'settings' ? (
            children
          ) : (
            <>
            <div ref={setBannerSlot} className="mb-2 empty:hidden" data-testid="run-banner-slot" />
            <OutputPane
              nodeType={nodeType}
              crewStep={crewStep}
              stale={staleRun}
              onResume={shown ? undefined : onResume}
              onRevert={
                staleRun?.ranParams && onRestoreConfig
                  ? () => onRestoreConfig(staleRun.ranParams!)
                  : undefined
              }
              changedSinceRun={changedSinceRun && !shown && !staleRun}
              delta={shapeDelta(input.items, output.ports.main ?? [])}
              controls={
                flowId ? (
                  <>
                  <div className="min-w-0 flex-1">
                  <CaseControls
                    flowId={flowId}
                    nodeId={nodeId}
                    selection={selection}
                    attempt={shown}
                    ports={output.ports}
                    params={params}
                    paramDefaults={paramDefaults}
                  />
                  </div>
                  <AgentActions
                    flowId={flowId}
                    nodeId={nodeId}
                    params={params ?? {}}
                    inputItems={input.items as unknown as Array<Record<string, unknown>>}
                    output={Object.values(output.ports)[0]?.map((item) => item.json) ?? null}
                    sent={output.sent}
                    error={output.error ?? null}
                    getDefinition={getDefinition}
                    onAccept={onRestoreConfig}
                  />
                  </>
                ) : null
              }
              nextStep={
                shown && rail?.next[0] && onMoveTo ? () => moveTo(rail.next[0], 'next') : undefined
              }
              state={output}
              hasRun={hasOutput}
              nextName={rail?.next[0]?.id}
              onTest={flowId ? () => test.mutate('dry_run') : undefined}
              testing={test.isPending}
              sourceLabel={testWithLabel}
              recording={
                caseMock?.replay === false && caseMock.recorded
                  ? {
                      caseName: caseMockCase?.name || 'the test case',
                      ports: { [caseMock.port]: caseMock.items },
                      config: caseMock.recorded.params,
                      defaults: paramDefaults ?? {},
                    }
                  : null
              }
              attempt={
                shown
                  ? {
                      current: shown,
                      previous: attempts[attemptIndex + 1],
                      onRestore: onRestoreConfig ? () => onRestoreConfig(shown.config) : undefined,
                      index: attemptIndex,
                      total: attempts.length,
                      onOlder: () => setAttemptIndex(Math.min(attemptIndex + 1, attempts.length - 1)),
                      onNewer: () => setAttemptIndex(Math.max(attemptIndex - 1, 0)),
                    }
                  : null
              }
            />
            </>
          )}
        </Pane>
      ))}
    </div>
    {/* The flow's Tests and Run all moved to the editor toolbar (and to
        this bar's Tests ▾ while that toolbar is hidden). */}
    </div>
    </RunBannerSlotContext.Provider>
    </InsertTargetProvider>
    </FlowDataContext.Provider>
  );
}

/** A trigger's test data as the Output pane reads it: what it hands on. */
function triggerOutput(data: StepData, runId?: string): OutputState {
  const count = Object.values(data.ports).reduce((sum, items) => sum + items.length, 0);
  return {
    loading: false,
    ports: data.ports,
    sent: null,
    logs: null,
    status: 'test_data',
    fromRun: runId ? shortRunId(runId) : undefined,
    durationMs: null,
    costUsd: null,
    summary: `${ORIGIN_LABEL[data.origin]} · ${count} item${count === 1 ? '' : 's'}`,
  };
}

/** A case's pin as the Output pane reads it: what tests
 *  replay, or, unpinned, the recording kept to compare and pin again. */
function caseOutput(mock: FixtureMock, caseName: string): OutputState {
  const count = mock.items.length;
  const items = `${count} item${count === 1 ? '' : 's'}`;
  return {
    loading: false,
    ports: { [mock.port]: mock.items as Array<{ json: Record<string, unknown> }> },
    sent: null,
    logs: null,
    status: mock.replay === false ? 'case_recording' : 'case_pin',
    durationMs: null,
    costUsd: null,
    summary:
      mock.replay === false
        ? `Recorded in “${caseName}”, not replayed · ${items}`
        : `Pinned in “${caseName}” · ${items}`,
  };
}

/** An attempt as the Output pane reads it (4.2/4.4). */
function attemptOutput(attempt: Attempt, index: number, total: number): OutputState {
  const { result } = attempt;
  const count = Object.values(result.ports).reduce((sum, items) => sum + items.length, 0);
  return {
    loading: false,
    ports: result.ports,
    sent: result.sent,
    logs: result.logs,
    status: result.status,
    durationMs: result.duration_ms,
    costUsd: result.cost_usd,
    error: result.error,
    summary: [
      `attempt ${total - index}`,
      result.status === 'succeeded' ? '✓' : result.status === 'failed' ? '✗' : 'needs a run',
      result.dry_run ? 'dry run' : null,
      `${count} item${count === 1 ? '' : 's'}`,
      `${result.duration_ms} ms`,
    ]
      .filter(Boolean)
      .join(' · '),
  };
}

function Pane({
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

/** One segmented control for every pane: Input's views, Output's views.
 *  Labels are given, never derived from the id, so "JSON" stays "JSON". */
function Tabs<T extends string>({
  tabs,
  labels,
  icons,
  value,
  onChange,
}: {
  tabs: readonly T[];
  labels: Record<T, string>;
  /** A mark per tab, so the strip reads before its words do. */
  icons?: Record<T, LucideIcon>;
  value: T;
  onChange: (tab: T) => void;
}) {
  return (
    <div role="tablist" className="flex shrink-0 gap-0.5 rounded-btn border border-line-2 bg-surface-2 p-0.5 text-xs">
      {tabs.map((tab) => (
        <button
          key={tab}
          type="button"
          role="tab"
          aria-selected={tab === value}
          onClick={() => onChange(tab)}
          className={cn(
            'flex h-7 flex-1 items-center justify-center gap-1.5 rounded-sm px-2 font-[650] transition-colors',
            tab === value ? 'bg-surface text-ink shadow-sm' : 'text-ink-3 hover:text-ink',
          )}
        >
          {icons && (() => {
            const Icon: LucideIcon = icons[tab];
            return <Icon className={cn('size-3.5 shrink-0', tab === value && 'text-brand-ink')} aria-hidden />;
          })()}
          {labels[tab]}
        </button>
      ))}
    </div>
  );
}

const INPUT_TABS = ['fields', 'records', 'json'] as const;
const INPUT_TAB_LABEL = { fields: 'Fields', records: 'Records', json: 'JSON' } as const;
const INPUT_TAB_ICON = { fields: ListTree, records: Rows3, json: Braces } as const;

function InputPane({
  items: mainItems,
  sourceName,
  loading,
  isFirstStep,
  isTrigger,
  flowId,
  catalog,
  catalogLoading,
  missing = [],
  loadingInput = false,
  onLoadInput,
  pinned,
  ports,
  sourceId,
  sourcePort,
}: {
  items: PinnedItem[];
  sourceName?: string;
  loading: boolean;
  isFirstStep?: boolean;
  isTrigger?: boolean;
  flowId?: string;
  /** Everything this step can read — every step before it, nearest first,
   *  and the flow's variables: the insert picker's own catalogue. */
  catalog: Catalog;
  catalogLoading: boolean;
  /** Earlier steps with no data on this Test with source yet. */
  missing?: string[];
  loadingInput?: boolean;
  onLoadInput?: () => void;
  pinned: boolean;
  /** 3.4: a join's items per input port; one tab each. */
  ports?: Record<string, JoinPort>;
  /** 3.4: the step the items come from, and its port — what a dragged or
   *  copied field references. */
  sourceId?: string;
  sourcePort?: string;
}) {
  const portNames = ports ? Object.keys(ports) : [];
  const [port, setPort] = useState<string | null>(null);
  const activePort = port && portNames.includes(port) ? port : (portNames[0] ?? null);
  const items = activePort && ports ? ports[activePort].items : mainItems;
  const refSource =
    activePort && ports
      ? { id: ports[activePort].from[0], port: ports[activePort].fromPorts[0] }
      : sourceId
        ? { id: sourceId, port: sourcePort }
        : null;
  const [tab, setTab] = useState<(typeof INPUT_TABS)[number]>('fields');
  const target = useInsertTarget();
  const [index, setIndex] = useState(0);
  useEffect(() => setIndex((current) => (current < items.length ? current : 0)), [items.length]);

  if (isFirstStep) {
    return (
      <p className="text-sm text-ink-3" data-testid="input-none">
        {isTrigger
          ? 'A trigger starts the flow — nothing comes in. Its test data is in Settings.'
          : 'Nothing is connected to this step yet.'}
      </p>
    );
  }
  const item = items[index];
  const noItems = (
    <p className="text-sm text-ink-3">
      {loading
        ? 'Loading the input…'
        : 'No data yet. Test the step before this one, or pick a run in Tests.'}
    </p>
  );
  return (
    <div className="flex h-full min-h-0 flex-col gap-2 text-sm">
      {portNames.length > 1 && tab !== 'fields' && (
        <div role="tablist" aria-label="Input ports" className="flex flex-wrap gap-1" data-testid="input-ports">
          {portNames.map((name) => (
            <button
              key={name}
              type="button"
              role="tab"
              aria-selected={name === activePort}
              onClick={() => setPort(name)}
              className={cn(
                'rounded-full border px-2 py-0.5 text-xs',
                name === activePort ? 'border-brand text-brand-ink' : 'border-line-2 text-ink-2',
              )}
            >
              {name} · {ports![name].items.length}
              <span className="text-ink-3"> from {ports![name].from.join(', ')}</span>
            </button>
          ))}
        </div>
      )}
      <Tabs tabs={INPUT_TABS} labels={INPUT_TAB_LABEL} icons={INPUT_TAB_ICON} value={tab} onChange={setTab} />
      {loadingInput ? (
        <p className="flex items-center gap-2 rounded-btn border border-line-2 bg-surface px-2 py-1.5 text-xs text-ink-2" data-testid="input-loading">
          <Loader2 className="size-3.5 animate-spin" aria-hidden /> Running the earlier steps on your test data…
        </p>
      ) : missing.length > 0 && onLoadInput ? (
        <p className="flex flex-wrap items-center gap-x-2 gap-y-1 rounded-btn border border-line-2 bg-surface px-2 py-1.5 text-xs text-ink-2" data-testid="input-missing">
          <span>
            {missing.join(', ')} {missing.length === 1 ? "hasn't" : "haven't"} run on this test data
            {catalog.steps.some((group) => group.kindLabel === 'last run') ? ' (showing the last run)' : ''}.
          </span>
          <button type="button" onClick={onLoadInput} className="font-[650] text-brand-ink underline">
            Run earlier steps
          </button>
        </p>
      ) : null}
      {tab === 'fields' ? (
        <InputFields flowId={flowId} catalog={catalog} loading={catalogLoading} />
      ) : items.length === 0 ? (
        noItems
      ) : (
        <>
          <div className="flex items-center justify-between gap-2 text-xs text-ink-3">
            <span className="min-w-0 truncate">
              {sourceName ? <>from <span className="font-[650] text-ink-2">{sourceName}</span></> : null}
              {pinned ? ' · pinned' : ''}
            </span>
            {items.length > 1 && (
              <Stepper
                testId="input-item-stepper"
                label="item"
                position={index + 1}
                total={items.length}
                onPrevious={index > 0 ? () => setIndex(index - 1) : undefined}
                onNext={index < items.length - 1 ? () => setIndex(index + 1) : undefined}
                previousLabel="Previous item"
                nextLabel="Next item"
              />
            )}
          </div>
          {tab === 'records' && (
            <ItemRecords
              items={[item]}
              startIndex={index + 1}
              label="Input item"
              onInsertField={
                refSource && target
                  ? (name) => {
                      const ref = inputFieldRef(refSource.id, refSource.port, name);
                      if (!target.insertKey?.(ref.key)) target.insertText?.(ref.text);
                    }
                  : undefined
              }
              insertLabel={target ? `Insert into ${target.label}` : undefined}
            />
          )}
          {tab === 'json' && <JsonView value={item.json} />}
        </>
      )}
    </div>
  );
}

/** The Input header while a Settings field holds the caret — a click
 *  or drop in this pane now edits that field, so the pane says so where its
 *  name is. With nothing focused a click copies, and the header says nothing:
 *  the rows' own titles say "copy". */
function InsertTargetState() {
  const target = useInsertTarget();
  if (!target) return null;
  return (
    <span
      className="flex min-w-0 items-center gap-1.5 rounded-full bg-brand-soft px-2.5 py-0.5 text-sm text-brand-ink"
      data-testid="input-insert-target"
      title="Click or drag a field here to insert it there"
    >
      <MousePointerClick className="size-4 shrink-0" aria-hidden />
      <span className="min-w-0 truncate">
        Inserting into <span className="font-[650]">{target.label}</span>
      </span>
    </span>
  );
}

/** The Fields tab: the insert picker's list, laid flat in the pane. A click
 *  inserts into the Settings field that last held the caret (named here, so
 *  nothing lands somewhere unseen); with none yet, it copies. Rows drag too. */
function InputFields({
  flowId,
  catalog,
  loading,
}: {
  flowId?: string;
  catalog: Catalog;
  loading: boolean;
}) {
  const target = useInsertTarget();
  const strategy = useMemo(() => expressionInsertStrategy(), []);
  const [copied, setCopied] = useState<string | null>(null);
  useEffect(() => setCopied(null), [target]);
  return (
    <div className="flex min-h-0 flex-1 flex-col gap-2">
      {/* Where a click lands is the pane header's state ("Inserting
          into …"), so the standing hint line is gone. What stays here is the
          receipt for a click with no target: the copy. */}
      {!target && copied && (
        <p className="flex items-center gap-1.5 px-1 text-sm text-ink-2" role="status">
          <Check className="size-4 shrink-0 text-good-ink" aria-hidden />
          <span className="min-w-0 truncate">
            Copied <span className="font-mono">{copied}</span>
          </span>
        </p>
      )}
      <div
        className="flex min-h-0 flex-1 flex-col overflow-hidden rounded-md border border-line-2 bg-surface"
        data-testid="input-fields"
      >
        <InsertPanel
          flowId={flowId ?? ''}
          catalog={catalog}
          strategy={strategy}
          loading={loading}
          targetLabel={target?.label}
          onPickField={(step, field) => Boolean(target?.insertKey?.(fieldDragKey(step.id, field.id)))}
          onInsert={(text) => {
            if (target?.insertText) {
              target.insertText(text);
              return;
            }
            void navigator.clipboard?.writeText(text);
            setCopied(text);
          }}
        />
      </div>
    </div>
  );
}

/** What the Input pane's Fields tab lists: the same catalogue every
 *  `{ } Insert data` chip in Settings opens — each step before this one,
 *  per output port, then the flow's variables. Fetched as soon as the drawer
 *  opens: the pane is on screen, so the data is wanted. */
function useInputCatalog({
  flowId,
  runId,
  upstreamSteps,
  variables,
  onEditVariables,
  data,
  onLoadInput,
  loadingInput = false,
}: {
  flowId?: string;
  runId?: string;
  upstreamSteps: UpstreamRef[];
  variables?: readonly VariableSpec[];
  onEditVariables?: () => void;
  /** Real items by step: a group with data lists its values. */
  data: Record<string, StepData>;
  /** Offered on a group with no data yet. */
  onLoadInput?: () => void;
  loadingInput?: boolean;
}): { catalog: Catalog; loading: boolean } {
  const reads = useMemo(() => upstreamPorts(upstreamSteps), [upstreamSteps]);
  const queries = useStepContracts(
    reads.map((step) => ({ flowId, nodeId: step.id, port: step.port, runId, enabled: Boolean(flowId) })),
  );
  const contractData = queries.map((query) => query.data);
  const contracts = useMemo(() => {
    const byRead: Record<string, (typeof contractData)[number]> = {};
    reads.forEach((step, i) => {
      byRead[refKey(step.id, step.port)] = contractData[i];
    });
    return byRead;
  }, [reads, ...contractData]);
  const catalog = useMemo(() => {
    const declared = buildExpressionCatalog({ upstreamSteps: reads, contracts, variables });
    const built: Catalog = {
      ...declared,
      steps: declared.steps.map((group, index) => {
        const ref = reads[index];
        if (!ref || group.id !== refKey(ref.id, ref.port)) return group;
        const known = data[ref.id];
        const items = known?.ports[ref.port ?? 'main'];
        if (known && items && items.length > 0) {
          return {
            ...group,
            kindLabel: ORIGIN_LABEL[known.origin],
            live: true,
            fields: dataFields(items),
          };
        }
        if (loadingInput) {
          return { ...group, fields: [], emptyState: { text: `Running ${ref.name} on your test data…` } };
        }
        const sampled = contracts[refKey(ref.id, ref.port)]?.sample_source;
        if (sampled && group.fields.length > 0) {
          return { ...group, kindLabel: sampled === 'run' ? 'last run' : 'pinned' };
        }
        return {
          ...group,
          emptyState: {
            text: group.fields.length
              ? `${ref.name} hasn't run with this test data yet; these are the fields it declares.`
              : `${ref.name} hasn't run with this test data yet.`,
            action: onLoadInput ? { label: 'Run earlier steps to load their data', onSelect: onLoadInput } : undefined,
          },
        };
      }),
    };
    const varsEmpty = built.steps.some(
      (step) => step.id === VARIABLES_GROUP_ID && step.fields.length === 0,
    );
    if (!onEditVariables || !varsEmpty) return built;
    // The empty Variables group is one dashed card with its way out in
    // it — "Add a variable" — rather than a sentence here and a link at the
    // foot of the pane.
    return {
      ...built,
      steps: built.steps.map((step) =>
        step.id === VARIABLES_GROUP_ID
          ? {
              ...step,
              emptyState: {
                text: 'No variables in this flow yet.',
                action: { label: 'Add a variable', onSelect: onEditVariables },
                card: true,
              },
            }
          : step,
      ),
    };
  }, [reads, contracts, variables, onEditVariables, data, onLoadInput, loadingInput]);
  return { catalog, loading: queries.some((query) => query.isFetching && !query.isError) };
}

/** 3.4: an item's JSON, cut at `JSON_PREVIEW_LIMIT` characters so a large
 *  payload stays responsive; "Show all" renders the rest on request. */
function JsonView({ value, testId = 'input-json' }: { value: unknown; testId?: string }) {
  const [all, setAll] = useState(false);
  useEffect(() => setAll(false), [value]);
  const preview = useMemo(
    () => jsonPreview(value, all ? Number.POSITIVE_INFINITY : JSON_PREVIEW_LIMIT),
    [value, all],
  );
  return (
    <>
      <div className="relative">
        <CopyButton text={() => JSON.stringify(value, null, 2)} />
        <pre
          className="overflow-auto whitespace-pre-wrap break-all rounded bg-surface-2 p-2 pr-9 font-mono text-xs"
          data-testid={testId}
        >
          {preview.text}
        </pre>
      </div>
      {preview.truncated && (
        <button
          type="button"
          onClick={() => setAll(true)}
          className="self-start text-xs font-[650] text-brand-ink underline"
        >
          Show all ({Math.round(preview.full / 1024).toLocaleString()} KB)
        </button>
      )}
    </>
  );
}

/** Copy a block, with a tick for a moment so the click is seen. */
function CopyButton({ text }: { text: () => string }) {
  const [done, setDone] = useState(false);
  useEffect(() => {
    if (!done) return undefined;
    const timer = setTimeout(() => setDone(false), 1200);
    return () => clearTimeout(timer);
  }, [done]);
  return (
    <button
      type="button"
      aria-label={done ? 'Copied' : 'Copy'}
      title="Copy"
      onClick={() => {
        void navigator.clipboard?.writeText(text());
        setDone(true);
      }}
      className="absolute right-1.5 top-1.5 flex size-6 items-center justify-center rounded-btn bg-surface text-ink-3 shadow-sm hover:text-ink"
    >
      {done ? <Check className="size-3.5 text-good-ink" aria-hidden /> : <Copy className="size-3.5" aria-hidden />}
    </button>
  );
}

/** ‹ 2 / 5 › — one stepper for items and attempts. */
function Stepper({
  testId,
  label,
  position,
  total,
  onPrevious,
  onNext,
  previousLabel,
  nextLabel,
}: {
  testId: string;
  label: string;
  position: number;
  total: number;
  onPrevious?: () => void;
  onNext?: () => void;
  previousLabel: string;
  nextLabel: string;
}) {
  const arrow = 'flex size-6 items-center justify-center rounded-btn text-ink-2 hover:bg-surface-2 hover:text-ink disabled:opacity-35 disabled:hover:bg-transparent';
  return (
    <span className="inline-flex shrink-0 items-center gap-0.5 text-xs text-ink-2" data-testid={testId}>
      <button type="button" aria-label={previousLabel} disabled={!onPrevious} onClick={onPrevious} className={arrow}>
        <ChevronLeft className="size-4" aria-hidden />
      </button>
      <span className="tabular-nums" aria-label={`${label} ${position} of ${total}`}>
        {position} / {total}
      </span>
      <button type="button" aria-label={nextLabel} disabled={!onNext} onClick={onNext} className={arrow}>
        <ChevronRight className="size-4" aria-hidden />
      </button>
    </span>
  );
}

interface OutputState {
  loading: boolean;
  ports: Record<string, Array<{ json: Record<string, unknown> }>>;
  sent: Record<string, unknown> | null;
  logs: string[] | null;
  status: string | null;
  durationMs: number | null;
  costUsd: number | null;
  error?: string | null;
  summary: string;
  /** When the run's step finished (ms), to tell it from an older attempt. */
  finishedAt?: number | null;
  /** A trigger's data that came from a run: the run's short id. */
  fromRun?: string;
}

function useStepOutput(runId: string | undefined, nodeId: string): OutputState {
  const output = useQuery({
    queryKey: ['node-output', runId, nodeId],
    queryFn: () => getNodeOutput(runId!, nodeId),
    enabled: Boolean(runId),
    retry: false,
  });
  const steps = useQuery({
    queryKey: ['run-steps', runId],
    queryFn: () => getRunSteps(runId!),
    enabled: Boolean(runId),
  });
  const step = steps.data?.items.find((row) => row.node_id === nodeId);
  const status = step?.status ?? null;
  /* A run started from the panel (Continue from here) is open before this
     step has run, so the output read then is empty. The step rows refresh as
     the run goes; the output is read again when this step's status moves. */
  const queryClient = useQueryClient();
  const seenStatus = useRef(status);
  useEffect(() => {
    if (seenStatus.current === status) return;
    seenStatus.current = status;
    if (runId && status && status !== 'running') {
      void queryClient.invalidateQueries({ queryKey: ['node-output', runId, nodeId] });
    }
  }, [queryClient, runId, nodeId, status]);
  const ports = output.data?.ports ?? {};
  const count = Object.values(ports).reduce((total, items) => total + items.length, 0);
  const parts: string[] = [];
  if (status === 'succeeded') parts.push('✓');
  if (status === 'failed') parts.push('✗ failed');
  if (output.data) parts.push(`${count} item${count === 1 ? '' : 's'}`);
  if (step?.duration_ms != null) parts.push(`${step.duration_ms} ms`);
  return {
    loading: output.isLoading,
    ports,
    sent: output.data?.sent ?? null,
    logs: step?.logs ?? null,
    status,
    durationMs: step?.duration_ms ?? null,
    costUsd: step?.cost_usd ?? null,
    summary: runId ? parts.join(' · ') : 'not run',
    finishedAt: step?.finished_at ? Date.parse(step.finished_at) : null,
  };
}

const OUTPUT_TABS = ['output', 'sent', 'logs', 'compare'] as const;
const OUTPUT_TAB_LABEL = { output: 'Items', sent: 'Sent', logs: 'Logs', compare: 'Compare' } as const;
const OUTPUT_TAB_ICON = { output: Rows3, sent: Send, logs: ScrollText, compare: GitCompare } as const;

/** How the Items tab draws the items — the reader's pick, remembered. */
type ItemsView = 'records' | 'table' | 'json';
const ITEMS_VIEW_KEY = 'tamtree.workbench.items-view';
const ITEMS_VIEWS: ReadonlyArray<{ value: ItemsView; label: string; Icon: LucideIcon }> = [
  // The stored value stays `records` (the remembered pick survives); the
  // reader sees "Details", which is what the view is — one item's fields.
  { value: 'records', label: 'Details', Icon: Rows3 },
  { value: 'table', label: 'Table', Icon: Table2 },
  { value: 'json', label: 'JSON', Icon: Braces },
];

function readItemsView(): ItemsView {
  try {
    const stored = localStorage.getItem(ITEMS_VIEW_KEY);
    return stored === 'table' || stored === 'json' ? stored : 'records';
  } catch {
    return 'records';
  }
}

/** The same labelled segmented control as Input's Fields · Records ·
 *  JSON — a filled active segment in a recessed tray — rather than three
 *  unlabelled icons. */
function ItemsViewSwitch({ value, onChange }: { value: ItemsView; onChange: (view: ItemsView) => void }) {
  return (
    <div
      role="group"
      aria-label="Show items as"
      className="inline-flex shrink-0 gap-0.5 rounded-btn border border-line-2 bg-surface-2 p-0.5 text-xs"
      data-testid="items-view"
    >
      {ITEMS_VIEWS.map(({ value: view, label, Icon }) => (
        <button
          key={view}
          type="button"
          aria-pressed={view === value}
          aria-label={label}
          onClick={() => onChange(view)}
          className={cn(
            'flex h-7 items-center gap-1.5 rounded-sm px-2 font-[650] transition-colors',
            view === value ? 'bg-surface text-ink shadow-sm' : 'text-ink-3 hover:text-ink',
          )}
        >
          <Icon className={cn('size-3.5 shrink-0', view === value && 'text-brand-ink')} aria-hidden />
          {label}
        </button>
      ))}
    </div>
  );
}

interface AttemptNav {
  current: Attempt;
  previous?: Attempt;
  onRestore?: () => void;
  index: number;
  total: number;
  onOlder: () => void;
  onNewer: () => void;
}

function OutputPane({
  nodeType,
  crewStep = false,
  state,
  hasRun,
  attempt,
  nextStep,
  nextName,
  controls,
  changedSinceRun,
  delta,
  onTest,
  testing,
  sourceLabel,
  stale,
  onRevert,
  onResume,
  recording,
}: {
  nodeType?: string;
  /** A crew's lead or member: its work is in the conversation, not here. */
  crewStep?: boolean;
  state: OutputState;
  hasRun: boolean;
  attempt: AttemptNav | null;
  nextStep?: () => void;
  nextName?: string;
  controls?: ReactNode;
  changedSinceRun?: boolean;
  delta?: ShapeDelta | null;
  /** The empty state's one action. */
  onTest?: () => void;
  testing?: boolean;
  /** What a test runs on, for the empty state ("Ada, inbound · dry run"). */
  sourceLabel?: string;
  /** The run's output is shown, but the step or one before it
   *  changed since that run — what changed, field by field. */
  stale?: RunChange | null;
  /** Put the run's settings back on the step (only params changed). */
  onRevert?: () => void;
  /** Offered beside the pinned run's failure. */
  onResume?: () => void;
  /** The output an unpinned step's case recorded, for Compare. */
  recording?: Recording | null;
}) {
  const [tab, setTab] = useState<(typeof OUTPUT_TABS)[number]>('output');
  const [view, setViewState] = useState<ItemsView>(readItemsView);
  const setView = (next: ItemsView) => {
    setViewState(next);
    try {
      localStorage.setItem(ITEMS_VIEW_KEY, next);
    } catch {
      // storage unavailable: the pick lasts for this pane
    }
  };
  if (!hasRun) {
    return (
      <div
        className="flex h-full flex-col items-center justify-center gap-3 px-6 text-center"
        data-testid="output-empty"
      >
        <span className="flex size-10 items-center justify-center rounded-full bg-brand-soft text-brand-ink">
          <Play className="size-5" aria-hidden />
        </span>
        <p className="text-sm font-[650] text-ink">See what this step produces</p>
        <p className="max-w-[34ch] text-xs text-ink-3">
          {`Runs on ${sourceLabel ?? 'your test data'}. A dry run sends nothing for real.`}
        </p>
        {onTest && (
          <Button size="sm" onClick={onTest} disabled={testing} data-testid="output-test-step">
            {testing ? <Loader2 className="size-4 animate-spin" aria-hidden /> : <Play className="size-4" aria-hidden />}
            Test step
            <kbd className="ml-1 text-xs opacity-70">⌘↵</kbd>
          </Button>
        )}
      </div>
    );
  }
  if (state.loading) {
    return (
      <div className="flex flex-col gap-3">
        {stale && <StaleRunNotice stale={stale} onTest={onTest} testing={testing} onRevert={onRevert} />}
        <p className="text-sm text-ink-3">Loading the output…</p>
      </div>
    );
  }
  const ports = Object.entries(state.ports);
  const count = ports.reduce((sum, [, items]) => sum + items.length, 0);
  const dryRun = Boolean(state.sent && state.sent.dry_run);
  // A success is said in the step's own words — "1 record found" — and
  // the count leaves the meta line, since the pill now carries it.
  const succeeded = state.status === 'succeeded';
  const status =
    succeeded
      ? { text: resultPhrase(nodeType, count, dryRun), tone: 'bg-good-soft text-good-ink', Icon: CircleCheck }
      : state.status === 'failed'
        ? { text: 'Failed', tone: 'bg-danger-soft text-danger-ink', Icon: CircleX }
        : state.status === 'needs_run'
          ? { text: 'Needs a real run', tone: 'bg-warn-soft text-warn-ink', Icon: CircleAlert }
          : state.status === 'test_data'
            ? state.fromRun
              ? // A run's data is never called test data.
                { text: `From run #${state.fromRun}`, tone: 'bg-brand-soft text-brand-ink', Icon: History }
              : { text: 'Test data', tone: 'bg-brand-soft text-brand-ink', Icon: FlaskConical }
            : state.status === 'case_pin'
              ? // The case controls below carry Pinned, with Edit and Unpin.
                { text: '', tone: '', Icon: null }
              : state.status === 'case_recording'
                ? { text: 'Recorded · not replayed', tone: 'bg-surface-2 text-ink-2', Icon: Pin }
                : { text: state.status ?? '', tone: 'bg-surface-2 text-ink-2', Icon: null };
  return (
    <div className="flex flex-col gap-3 text-sm">
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1" data-testid="output-status">
        {status.text && (
          <span className={cn('inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-xs font-[750]', status.tone)}>
            {status.Icon && <status.Icon className="size-3.5" aria-hidden />}
            {succeeded && <span className="sr-only">Succeeded: </span>}
            {status.text}
          </span>
        )}
        <span className="text-xs text-ink-3">
          {[
            dryRun ? 'Dry run' : null,
            succeeded || crewStep ? null : `${count} item${count === 1 ? '' : 's'}`,
            state.durationMs != null ? `${state.durationMs} ms` : null,
            state.costUsd != null ? `$${state.costUsd.toFixed(4)}` : null,
          ]
            .filter(Boolean)
            .join(' · ')}
        </span>
        {attempt && attempt.total > 1 && (
          <span className="flex items-center gap-1 text-xs text-ink-3" title="Your test attempts, newest last">
            Try
            <Stepper
              testId="attempt-nav"
              label="attempt"
              position={attempt.total - attempt.index}
              total={attempt.total}
              onPrevious={attempt.index < attempt.total - 1 ? attempt.onOlder : undefined}
              onNext={attempt.index > 0 ? attempt.onNewer : undefined}
              previousLabel="Older attempt"
              nextLabel="Newer attempt"
            />
          </span>
        )}
        {attempt && attempt.total === 1 && (
          <span className="sr-only" data-testid="attempt-nav">
            attempt 1 of 1
          </span>
        )}
        {nextStep && state.status === 'succeeded' && (
          <Button
            size="sm"
            variant="secondary"
            className="ml-auto"
            onClick={nextStep}
            data-testid="open-next-step"
          >
            Open {nextName ?? 'next step'}
            <ChevronRight className="size-4" aria-hidden />
          </Button>
        )}
      </div>
      {state.error && (
        <p className={`rounded-btn border ${noticeBox('error')} px-2 py-1.5 text-xs text-danger-ink`}>{state.error}</p>
      )}
      {state.status === 'failed' && onResume && (
        <Button size="sm" variant="secondary" className="self-start" onClick={onResume} data-testid="output-resume">
          <Play className="size-4" aria-hidden />
          Resume from here…
        </Button>
      )}
      {stale && <StaleRunNotice stale={stale} onTest={onTest} testing={testing} onRevert={onRevert} />}
      {changedSinceRun && (
        <p className={`rounded-btn border ${noticeBox('warn')} px-2 py-1.5 text-xs text-warn-ink`} data-testid="changed-since-run">
          ⟳ Changed since this run: this output is not what the step would produce now. Test step to see.
        </p>
      )}
      {state.status === 'case_recording' && (
        <p className="text-xs text-ink-3" data-testid="case-recording-note">
          Tests run this step now. This is the output the test case recorded; Test step to see what it produces,
          and Compare to set the two side by side.
        </p>
      )}
      {controls && state.status !== 'test_data' && (
        <div className="@container/actions flex items-center gap-1 border-y border-line py-1.5" data-testid="output-actions">
          {controls}
        </div>
      )}
      {state.status === 'test_data' ? (
        <p className="text-xs text-ink-3">What this trigger hands the next step in a test. Edit it under Data it sends.</p>
      ) : (
        <Tabs tabs={OUTPUT_TABS} labels={OUTPUT_TAB_LABEL} icons={OUTPUT_TAB_ICON} value={tab} onChange={setTab} />
      )}
      {tab === 'output' && (delta || ports.length > 0) && (
        <div className="flex flex-wrap items-center justify-between gap-2">
          {delta ? <DeltaLine delta={delta} /> : <span />}
          {ports.length > 0 && <ItemsViewSwitch value={view} onChange={setView} />}
        </div>
      )}
      {tab === 'output' &&
        (ports.length === 0 ? (
          <p className="text-sm text-ink-3">
            {crewStep
              ? 'A crew’s work is in the conversation, in the run panel below.'
              : 'This step returned nothing.'}
          </p>
        ) : (
          ports.map(([port, items]) => (
            /* Dimmed, not hidden: it is what the run recorded, not what the
               step produces now. */
            <div key={port} className={cn(stale && 'opacity-60')} data-testid={stale ? 'output-stale' : undefined}>
              {ports.length > 1 && (
                <p className="mb-1 text-xs font-[650] text-ink-2">
                  {port} · {items.length} item{items.length === 1 ? '' : 's'}
                </p>
              )}
              {view === 'table' ? (
                <ItemTable items={items as PinnedItem[]} label={`Output on ${port}`} />
              ) : view === 'json' ? (
                <JsonView value={items.map((item) => item.json)} testId="output-json" />
              ) : (
                <ItemRecords
                  items={items as PinnedItem[]}
                  label={`Output on ${port}`}
                  variant="workbench"
                  // A record's `_record` is its location badge, not a
                  // field; JSON still shows it whole.
                  hideFields={items.some((item) => recordLocation(item as PinnedItem)) ? [RECORD_KEY] : undefined}
                  describeItem={(item) => {
                    const badge = recordLocation(item);
                    return badge ? { title: 'Record', badge } : null;
                  }}
                />
              )}
            </div>
          ))
        ))}
      {tab === 'sent' &&
        (state.sent ? (
          <div className="relative">
            <CopyButton text={() => JSON.stringify(state.sent, null, 2)} />
            <pre
              className="overflow-auto whitespace-pre-wrap break-all rounded bg-surface-2 p-2 pr-9 font-mono text-xs"
              data-testid="output-sent"
            >
              {JSON.stringify(state.sent, null, 2)}
            </pre>
          </div>
        ) : (
          <p className="text-sm text-ink-3">This step reported nothing it sent.</p>
        ))}
      {tab === 'compare' && <DeltaView attempt={attempt} recording={recording ?? null} />}
      {tab === 'logs' &&
        (state.logs && state.logs.length > 0 ? (
          <pre className="overflow-auto whitespace-pre-wrap rounded bg-surface-2 p-2 font-mono text-xs">
            {state.logs.join('\n')}
          </pre>
        ) : (
          <p className="text-sm text-ink-3">No logs.</p>
        ))}
    </div>
  );
}

const showValue = (value: unknown) => {
  if (value === undefined) return '(not set)';
  const text = typeof value === 'string' ? value : JSON.stringify(value);
  return text.length > 40 ? `${text.slice(0, 40)}…` : text;
};

/** design: the run's output is on screen, but it was
 *  recorded with older settings — this step's, or a step's before it. Says
 *  exactly which fields, and offers the moves that make sense. */
function StaleRunNotice({
  stale,
  onTest,
  testing,
  onRevert,
}: {
  stale: RunChange;
  onTest?: () => void;
  testing?: boolean;
  onRevert?: () => void;
}) {
  const run = `run #${shortRunId(stale.runId)}`;
  const own = stale.fields.length > 0;
  const feeding = stale.feeding
    .map(({ id, fields }) => (fields.length > 0 ? `${id} (${fields.join(', ')})` : id))
    .join(', ');
  return (
    <div className={cn('flex flex-col gap-1.5 rounded-btn border px-2.5 py-2 text-xs', noticeBox('warn'))} data-testid="stale-run-notice">
      <p className={cn('flex items-center gap-1.5 font-[650]', noticeInk('warn'))}>
        <TriangleAlert className="size-3.5 shrink-0" aria-hidden />
        {own || !feeding ? `Output from ${run}, recorded with older settings` : `Output from ${run}: an earlier step changed`}
      </p>
      {own ? (
        <ul className="flex flex-col gap-0.5 text-ink-2" aria-label={`Changed since ${run}`}>
          {stale.fields.map((field) => (
            <li key={field.path} data-testid="stale-field">
              <span className="font-[650]">{field.path.replace(/^params\./, '')}</span>{' '}
              <span className="line-through opacity-70">{showValue(field.before)}</span> → {showValue(field.after)}
            </li>
          ))}
        </ul>
      ) : null}
      {feeding && (
        <p className="text-ink-2" data-testid="stale-feeding">
          {own ? 'An earlier step changed too: ' : 'Changed since that run: '}
          {feeding}
        </p>
      )}
      {!own && !feeding && (
        <p className="text-ink-2">This step, or one before it, changed after that run.</p>
      )}
      <p className="text-ink-3">This is what the step produced in that run, not what it produces now.</p>
      {(onTest || onRevert) && (
        <div className="flex flex-wrap items-center gap-1.5">
          {onTest && (
            <Button size="sm" onClick={onTest} disabled={testing} data-testid="stale-test-step">
              {testing ? <Loader2 className="size-4 animate-spin" aria-hidden /> : <Play className="size-4" aria-hidden />}
              Test step
            </Button>
          )}
          {onRevert && (
            <Button size="sm" variant="ghost" onClick={onRevert} data-testid="stale-revert">
              Revert to run’s settings
            </Button>
          )}
        </div>
      )}
    </div>
  );
}

/** Names past this many collapse into "+N more". */
const DELTA_NAMES_SHOWN = 6;

/** 8.2 /  / redesign: what the step did to the fields, by name —
 *  `+Row +Title` in green, `−topic` in red. Names are what a reader checks
 *  ("did Status come through?"); the counts, and what was kept, are in the
 *  tooltip. `_record` is the record's location, not a field anyone wrote. */
function DeltaLine({ delta }: { delta: ShapeDelta }) {
  const added = delta.added.filter((name) => name !== RECORD_KEY);
  const dropped = delta.dropped.filter((name) => name !== RECORD_KEY);
  const summary = [
    `${added.length} new`,
    `${delta.passed.length} kept${delta.passed.length > 0 ? ` (${delta.passed.join(', ')})` : ''}`,
    `${dropped.length} removed`,
  ].join(' · ');
  const names = [
    ...added.map((name) => ({ name, sign: '+', tone: 'bg-good-soft text-good-ink' })),
    ...dropped.map((name) => ({ name, sign: '−', tone: 'bg-danger-soft text-danger-ink' })),
  ];
  const shown = names.slice(0, DELTA_NAMES_SHOWN);
  const more = names.length - shown.length;
  return (
    <p
      className="flex min-w-0 flex-wrap items-center gap-1"
      data-testid="shape-delta"
      aria-label={`Fields compared with the input: ${summary}`}
      title={summary}
    >
      {names.length === 0 ? (
        <span className="rounded-full bg-surface-2 px-2 py-0.5 text-xs font-[650] text-ink-3">
          Same fields as the input
        </span>
      ) : (
        shown.map(({ name, sign, tone }) => (
          <span
            key={`${sign}${name}`}
            className={cn('inline-flex max-w-[16ch] items-center rounded-full px-2 py-0.5 font-mono text-xs font-[650]', tone)}
          >
            <span className="truncate">
              {sign}
              {name}
            </span>
          </span>
        ))
      )}
      {more > 0 && <span className="text-xs font-[650] text-ink-3">+{more} more</span>}
    </p>
  );
}

/** 4.3: ◂ previous · current · next ▸. A branch or join is a choice by port. */
/** One side of the rail as a real 30px chevron button in `ink-2`,
 *  the neighbour named on hover and to a screen reader. A join or a branch has
 *  several neighbours on a side; the chevron then opens a menu of them, so
 *  every one stays a click away. An end of the flow keeps a disabled chevron,
 *  so the pair holds its width and the position chip does not slide. */
function RailChevron({
  flowId,
  direction,
  steps,
  onMove,
}: {
  flowId?: string;
  direction: 'previous' | 'next';
  steps: RailStep[];
  onMove: (target: RailStep, direction: 'previous' | 'next') => void;
}) {
  const Icon = direction === 'previous' ? ChevronLeft : ChevronRight;
  const word = direction === 'previous' ? 'Previous' : 'Next';
  const shortcut = `⌥${direction === 'previous' ? '[' : ']'}`;
  const chevron =
    'touch-target relative flex h-[30px] min-w-[30px] shrink-0 items-center justify-center gap-0.5 rounded-btn border border-line-2 px-1 text-ink-2 hover:border-line-strong hover:text-ink disabled:pointer-events-none disabled:opacity-40';
  const label = (step: RailStep) => (step.port !== 'main' ? `${step.id} · ${step.port}` : step.id);
  const ready = (step: RailStep) => direction === 'next' && carriedInput(flowId, step.id) !== undefined;

  if (steps.length === 0) {
    return (
      <button type="button" disabled aria-label={`No ${direction} step`} className={chevron}>
        <Icon className="size-4" aria-hidden />
      </button>
    );
  }
  if (steps.length === 1) {
    const step = steps[0];
    return (
      <button
        type="button"
        onClick={() => onMove(step, direction)}
        aria-label={`${word} step, ${label(step)}${ready(step) ? ', input ready' : ''}`}
        title={`${word} step: ${label(step)} (${shortcut})`}
        className={chevron}
        data-testid={`rail-${direction}`}
      >
        <Icon className="size-4" aria-hidden />
        {ready(step) && (
          <span className="absolute -right-0.5 -top-0.5 size-2 rounded-full bg-good" aria-hidden />
        )}
      </button>
    );
  }
  return (
    <Menu>
      <MenuTrigger asChild>
        <button
          type="button"
          aria-label={`${word} steps: ${steps.map(label).join(', ')}`}
          title={`${word} steps (${shortcut} goes to ${label(steps[0])})`}
          className={chevron}
          data-testid={`rail-${direction}`}
        >
          {direction === 'previous' && <Icon className="size-4" aria-hidden />}
          <span className="text-xs font-[650] tabular-nums">{steps.length}</span>
          {direction === 'next' && <Icon className="size-4" aria-hidden />}
        </button>
      </MenuTrigger>
      <MenuContent align="start">
        {steps.map((step) => (
          <MenuItem key={`${step.id}:${step.port}`} onSelect={() => onMove(step, direction)}>
            {label(step)}
            {ready(step) && (
              <Check className="ml-auto size-3.5 text-good-ink" aria-label="input ready" />
            )}
          </MenuItem>
        ))}
      </MenuContent>
    </Menu>
  );
}

/** The bar's left side — the rail's chevrons with the step's position
 *  in the flow between them, then where you are: `Workflows / <flow> / <step>`,
 *  with the latest attempt's pass or fail beside the step. Moving forward along
 *  the rail still carries the newest attempt as the next step's input (4.3). */
export function RailBar({
  flowId,
  flowName,
  current,
  rail,
  position,
  latestStatus,
  onMove,
}: {
  flowId?: string;
  flowName?: string;
  current: string;
  rail?: Rail;
  position?: { position: number; total: number };
  latestStatus?: string;
  onMove: (target: RailStep, direction: 'previous' | 'next') => void;
}) {
  const showPosition = position && position.total > 1 && position.position > 0;
  return (
    <nav aria-label="Step rail" className="flex min-w-0 items-center gap-1.5">
      {rail && <RailChevron flowId={flowId} direction="previous" steps={rail.previous} onMove={onMove} />}
      {showPosition && (
        <span
          className="shrink-0 rounded-full bg-surface-2 px-2 py-0.5 text-xs font-[650] tabular-nums text-ink-2"
          title={`Step ${position.position} of ${position.total} in the order the flow runs`}
          data-testid="step-position"
        >
          {position.position} of {position.total}
        </span>
      )}
      {rail && <RailChevron flowId={flowId} direction="next" steps={rail.next} onMove={onMove} />}
      {(rail || showPosition) && <span className="mx-1 h-5 w-px shrink-0 bg-line-2" aria-hidden />}
      <p className="flex min-w-0 items-center gap-1 text-sm" data-testid="step-breadcrumb">
        <span className="hidden shrink-0 text-ink-3 @min-[720px]/bar:inline">Workflows</span>
        <span className="hidden shrink-0 text-ink-3 @min-[720px]/bar:inline" aria-hidden>/</span>
        {flowName && (
          <>
            <span className="min-w-0 max-w-[24ch] truncate text-ink-3" title={flowName}>
              {flowName}
            </span>
            <span className="shrink-0 text-ink-3" aria-hidden>/</span>
          </>
        )}
        <span className="min-w-0 truncate font-[650] text-ink" title={current}>
          {current}
        </span>
        {latestStatus === 'succeeded' && (
          <CircleCheck className="size-4 shrink-0 text-good-ink" aria-label="passed" />
        )}
        {latestStatus === 'failed' && (
          <CircleX className="size-4 shrink-0 text-danger-ink" aria-label="failed" />
        )}
      </p>
    </nav>
  );
}


/** What an unpinned step's case recorded, kept to compare. */
interface Recording {
  caseName: string;
  ports: Record<string, unknown>;
  /** The recorded settings (effective: defaults filled in). */
  config: Record<string, unknown>;
  /** The manifest's defaults, so an attempt's config compares as it ran. */
  defaults: Record<string, unknown>;
}

/** 4.4: what changed since the attempt before this one — or, for a
 *  step its case unpinned, since the recorded output. */
function DeltaView({ attempt, recording }: { attempt: AttemptNav | null; recording: Recording | null }) {
  const [against, setAgainst] = useState<'recorded' | 'previous'>('recorded');
  if (!attempt) {
    return (
      <p className="text-sm text-ink-3">
        {recording
          ? `Test the step to compare with the output recorded in “${recording.caseName}”.`
          : 'Test the step to compare attempts.'}
      </p>
    );
  }
  const { current, previous } = attempt;
  const useRecording = recording !== null && (against === 'recorded' || !previous);
  if (!previous && !recording) return <p className="text-sm text-ink-3">This is the first attempt.</p>;
  const before = useRecording
    ? { config: recording.config, ports: recording.ports, sent: {} }
    : { config: previous!.config, ports: previous!.result.ports, sent: previous!.result.sent ?? {} };
  const currentConfig = useRecording ? { ...recording.defaults, ...current.config } : current.config;
  const sections: Array<[string, DiffLine[]]> = [
    ['Config', diffValues(before.config, currentConfig)],
    ['Output', diffValues(before.ports, current.result.ports)],
    // A recording keeps no Sent: it was a pinned output, never sent.
    ...(useRecording ? [] : ([['Sent', diffValues(before.sent, current.result.sent ?? {})]] as Array<[string, DiffLine[]]>)),
    ['Shape', shapeDiff(before.ports as typeof current.result.ports, current.result.ports)],
  ];
  return (
    <div className="flex flex-col gap-3 text-xs" data-testid="attempt-delta">
      {recording && previous && (
        <SegmentedTabs
          size="sm"
          aria-label="Compare against"
          className="self-start"
          value={against}
          onChange={setAgainst}
          options={[
            { value: 'recorded', label: 'Recorded output' },
            { value: 'previous', label: 'Previous attempt' },
          ]}
        />
      )}
      <p className="text-ink-3" data-testid="delta-against">
        {useRecording
          ? `Attempt ${attempt.total - attempt.index} against the output recorded in “${recording.caseName}”`
          : `Attempt ${attempt.total - attempt.index} against attempt ${attempt.total - attempt.index - 1}`}
      </p>
      {sections.map(([title, lines]) => (
        <section key={title}>
          <h4 className="mb-1 font-[750] text-ink-2">{title}</h4>
          {lines.length === 0 ? (
            <p className="text-ink-3">No change.</p>
          ) : (
            <ul className="flex flex-col gap-0.5 font-mono">
              {lines.slice(0, 40).map((line) => (
                <li
                  key={`${line.kind}:${line.path}`}
                  className={
                    line.kind === 'added'
                      ? 'text-good-ink'
                      : line.kind === 'removed'
                        ? 'text-danger-ink'
                        : 'text-ink'
                  }
                >
                  {describeLine(line)}
                </li>
              ))}
            </ul>
          )}
        </section>
      ))}
      {attempt.onRestore && (
        <button
          type="button"
          onClick={attempt.onRestore}
          className="self-start rounded border border-line-2 px-2 py-1 font-[650] text-ink-2 hover:border-brand"
          data-testid="restore-config"
        >
          Restore this config
        </button>
      )}
    </div>
  );
}


/** 3.4: one input port of a join — its source steps (and the port each sends
 *  on) and the items they send. */
interface JoinPort {
  from: string[];
  fromPorts: string[];
  items: PinnedItem[];
}

/** 3.4: a join's inputs by port — each source's items on the port they land
 *  on, from the open run's outputs, else the source's pin. Only for a step
 *  with more than one input port wired; one port reads as before. */
function useJoinInputs(
  inbound: InboundSource[],
  rail: Rail | undefined,
  runId: string | undefined,
  pinnedData: PinnedData | undefined,
): Record<string, JoinPort> | undefined {
  const ports = new Set(inbound.map((source) => source.port));
  const isJoin = ports.size > 1;
  const outputs = useQueries({
    queries: (isJoin ? inbound : []).map((source) => ({
      queryKey: ['node-output', runId, source.from],
      queryFn: () => getNodeOutput(runId!, source.from),
      enabled: Boolean(runId),
      retry: false,
    })),
  });
  if (!isJoin) return undefined;
  const result: Record<string, JoinPort> = {};
  inbound.forEach((source, index) => {
    const fromPort = rail?.previous.find((step) => step.id === source.from)?.port ?? 'main';
    const recorded = outputs[index]?.data?.ports[fromPort] as PinnedItem[] | undefined;
    const items = recorded ?? pinnedData?.[source.from] ?? [];
    const entry = (result[source.port] ??= { from: [], fromPorts: [], items: [] });
    entry.from.push(source.from);
    entry.fromPorts.push(fromPort);
    entry.items.push(...items);
  });
  return result;
}

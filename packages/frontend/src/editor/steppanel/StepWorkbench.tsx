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

import { useMutation } from '@tanstack/react-query';
import {
  PanelLeftClose,
  PanelLeftOpen,
  PanelRightClose,
  PanelRightOpen,
  X,
} from 'lucide-react';
import {
  type ReactNode,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from 'react';
import { Button, noticeBox } from '../../components/ui';
import { type StepTestResult, type TestStepMode, testStep } from '../../lib/api/flows';
import { cn } from '../../lib/ui/utils';
import { type CaseScope, TestWithMenu } from '../test-data/TestWithMenu';
import type { VariableSpec } from '../types';
import { InsertTargetProvider } from './insert-target';
import {
  FlowDataContext,
  recordStepData,
  sourceKey,
  useCaseName,
  useFlowData,
} from './flow-data';
import type { PinnedData, PinnedItem } from '../types';
import type { InboundSource } from './MergeInputsCard';
import type { UpstreamRef } from '../params/upstream-ref';
import { useTestWith } from '../test-data/use-test-with';
import { recordAttempt, useAttempts } from './attempts';
import { useStepInput } from './InputCard';
import { TestStepPlan, WorkbenchHeader } from './WorkbenchHeader';
import { TestsMenu } from './CaseStrip';
import { AgentActions } from './AgentActions';
import { CaseControls, useCaseMock } from './CaseControls';
import type { RunChange } from '../publish/staleness';
import type { SendPlanSteps } from '../run/send-plan';
import { RunBannerSlotContext } from './run-banner-slot';
import {
  type Rail,
  type RailStep,
  carryInput,
  railDirection,
  useCarriedInput,
} from './step-rail';
import {
  type PaneId,
  type PaneLayout,
  PANE_SPINE_PX,
  paneForShortcut,
  shapeDelta,
  readPaneLayout,
  togglePane,
  writePaneLayout,
} from './workbench-layout';
import { RailBar } from './RailBar';
import { InputPane, InsertTargetState, useInputCatalog, useJoinInputs } from './WorkbenchInputPane';
import { OutputPane, attemptOutput, caseOutput, triggerOutput, useStepOutput } from './WorkbenchOutputPane';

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

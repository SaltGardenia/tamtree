import type { TestWithSelection } from '../test-data/use-test-with';
import type { useWorkbenchInput } from './use-workbench-input';
import type { useWorkbenchOutput } from './use-workbench-output';
import type { Rail } from './step-rail';
import { type PaneId, shapeDelta } from './workbench-layout';
import { InputPane, type useInputCatalog } from './WorkbenchInputPane';
import { OutputPane } from './WorkbenchOutputPane';
import { InputStaleNotice, WorkbenchOutputControls } from './WorkbenchPaneExtras';

type InputView = ReturnType<typeof useWorkbenchInput>;
type OutputView = ReturnType<typeof useWorkbenchOutput>;

/** Each pane's one-line summary (on its spine) and count badge (beside its
 *  title), and where Input's data comes from. Moved out of `StepWorkbench`. */
export function paneLabels({
  isFirstStep,
  isTrigger,
  crewStep,
  loadingInput,
  input: { input, carried },
  output: { output, hasOutput },
}: {
  isFirstStep?: boolean;
  isTrigger: boolean;
  crewStep: boolean;
  loadingInput: boolean;
  input: InputView;
  output: OutputView;
}) {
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
  return { summaries, badges, inputFrom };
}

/** The Input pane's body: the stale-input notice, then what arrives. Moved
 *  out of `StepWorkbench`. */
export function WorkbenchInputBody({
  view: { input, carried, joinPorts },
  rail,
  inputStale,
  onRefreshInput,
  isFirstStep,
  isTrigger,
  flowId,
  fields,
  missing,
  loadingInput,
  onLoadInput,
}: {
  view: InputView;
  rail?: Rail;
  inputStale: boolean;
  onRefreshInput?: (sourceNodeId: string) => void;
  isFirstStep?: boolean;
  isTrigger: boolean;
  flowId?: string;
  fields: ReturnType<typeof useInputCatalog>;
  /** The earlier steps still to run, by name, when the author has to ask. */
  missing: string[];
  loadingInput: boolean;
  onLoadInput?: () => void;
}) {
  return (
    <>
    {inputStale && !carried && (
      <InputStaleNotice
        onRefresh={
          onRefreshInput && input.source ? () => onRefreshInput(input.source!.id) : undefined
        }
      />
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
      missing={missing}
      loadingInput={loadingInput}
      onLoadInput={onLoadInput}
      pinned={input.hasPin}
      ports={carried ? undefined : joinPorts}
      sourceId={carried ? carried.from : input.source?.id}
      sourcePort={
        rail?.previous.find((step) => step.id === (carried ? carried.from : input.source?.id))
          ?.port
      }
    />
    </>
  );
}

/** The Output pane's body: the slot ParamPanel portals its run banner into,
 *  then what came back. Moved out of `StepWorkbench`. */
export function WorkbenchOutputBody({
  view: { shown, staleRun, output, hasOutput, recording, attempt },
  inputItems,
  setBannerSlot,
  flowId,
  nodeId,
  nodeType,
  crewStep,
  selection,
  params,
  paramDefaults,
  getDefinition,
  onResume,
  onRestoreConfig,
  changedSinceRun,
  nextStep,
  nextName,
  onTest,
  testing,
  sourceLabel,
}: {
  view: OutputView;
  inputItems: InputView['input']['items'];
  setBannerSlot: (element: HTMLElement | null) => void;
  flowId?: string;
  nodeId: string;
  nodeType?: string;
  crewStep: boolean;
  selection: TestWithSelection;
  params?: Record<string, unknown>;
  paramDefaults?: Record<string, unknown>;
  getDefinition?: () => unknown;
  onResume?: () => void;
  onRestoreConfig?: (params: Record<string, unknown>) => void;
  changedSinceRun: boolean;
  nextStep?: () => void;
  nextName?: string;
  onTest?: () => void;
  testing: boolean;
  sourceLabel: string;
}) {
  return (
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
      delta={shapeDelta(inputItems, output.ports.main ?? [])}
      controls={
        flowId ? (
          <WorkbenchOutputControls
            flowId={flowId}
            nodeId={nodeId}
            selection={selection}
            attempt={shown}
            ports={output.ports}
            params={params}
            paramDefaults={paramDefaults}
            inputItems={inputItems as unknown as Array<Record<string, unknown>>}
            output={Object.values(output.ports)[0]?.map((item) => item.json) ?? null}
            sent={output.sent}
            error={output.error ?? null}
            getDefinition={getDefinition}
            onAccept={onRestoreConfig}
          />
        ) : null
      }
      nextStep={nextStep}
      state={output}
      hasRun={hasOutput}
      nextName={nextName}
      onTest={onTest}
      testing={testing}
      sourceLabel={sourceLabel}
      recording={recording}
      attempt={attempt}
    />
    </>
  );
}

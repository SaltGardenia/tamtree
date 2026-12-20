import type { CanvasMode } from '../../editor/canvas/CanvasModeStrip';
import { diffDefinitions } from '../../editor/history/diff';
import { shortRunId, type EditorRunMode } from '../../editor/run/use-editor-run';
import type { FlowDefinition } from '../../editor/types';
import type { FlowVersionDetail, RunDefinition, StudioFlow, StudioRun } from '../../lib/api/flows';

/** What the editor page knows when it decides which canvas it is showing. */
export interface CanvasStateInput {
  flowType: StudioFlow['flow_type'];
  runMode: EditorRunMode;
  runId: string | null;
  /** A run is viewed (read-only, on the definition that ran). */
  viewing: boolean;
  /** A published version is viewed. */
  viewingVersion: boolean;
  viewedVersionNumber: number | null;
  viewedVersion: FlowVersionDetail | undefined;
  /** What the pinned run executed, loaded while editing on its data. */
  runDataDefinition: RunDefinition | undefined;
  /** What the viewed run executed, loaded while viewing it. */
  viewedDefinition: RunDefinition | undefined;
  pinnedRun: StudioRun | undefined;
  /** The test case the Test with selection names, when it names one. */
  caseName: string | null;
  /** The draft as edited, when there is one for *this* flow. */
  ownDraft: FlowDefinition | null;
  /** The draft the change counts compare: `ownDraft`, else what the server holds. */
  draftForCount: FlowDefinition | null | undefined;
  /** What the server holds, as loaded. */
  editorDefinition: FlowDefinition;
}

/** Which canvas the editor shows, and what it starts from. */
export interface CanvasState {
  /** On a run's data: how the draft differs from what the run executed. */
  runDiff: ReturnType<typeof diffDefinitions> | null;
  runStepsDiffer: number | null;
  /** The version the run executed, when it was one. */
  runVersion: number | null;
  canvasMode: CanvasMode;
  canvasDefinition: FlowDefinition | null;
}

/** Which canvas this is (`CanvasModeStrip`), and the definition a mounting
 *  canvas starts from. Plain derivation from the page's state, no hooks. */
export function canvasState(input: CanvasStateInput): CanvasState {
  const { flowType, runMode, runId, viewing, viewingVersion, viewedVersion, pinnedRun, draftForCount } = input;
  const crewFlow = flowType === 'crew';

  /* On a run's data, how far the draft has moved from what the run
     executed (steps only — "N steps differ"), and which version it was, when
     it was one (a draft run's snapshot has no version to start from).: a
     crew run asks the same question from its one view — "what did I change
     since this crew ran?" is the first thing a regression needs. */
  const ranDefinition =
    runMode === 'edit'
      ? input.runDataDefinition
      : viewing && crewFlow
        ? input.viewedDefinition
        : undefined;
  const runDiff =
    ranDefinition && draftForCount ? diffDefinitions(ranDefinition.definition, draftForCount) : null;
  const runStepsDiffer = runDiff
    ? runDiff.nodesAdded.length + runDiff.nodesRemoved.length + runDiff.nodesChanged.length
    : null;
  const runVersion = ranDefinition?.source === 'version' ? ranDefinition.flow_version : null;

  /* What the chip says the viewed run ran — a published version by number,
     else the draft as it was snapshotted. Unknown until the definition loads. */
  const viewedVersionLabel = input.viewedDefinition
    ? input.viewedDefinition.source === 'version'
      ? `v${input.viewedDefinition.flow_version}`
      : 'draft'
    : '';
  /* Which canvas this is, said on the canvas (`CanvasModeStrip`). */
  const canvasMode: CanvasMode = viewingVersion
    ? {
        kind: 'version-view',
        version: input.viewedVersionNumber as number,
        publishedAt: viewedVersion?.published_at ?? null,
        publishedBy: viewedVersion?.published_by_name ?? null,
      }
    : viewing
    ? {
        kind: 'run-view',
        runLabel: `Run #${shortRunId(runId as string)}`,
        version: viewedVersionLabel,
        ...(crewFlow ? { crew: true, stepsDiffer: runStepsDiffer } : {}),
      }
    : runMode === 'edit' && runId
      ? {
          kind: 'run-data',
          runLabel: `Run #${shortRunId(runId)}`,
          /* What the run executed, off its own record (the definition
             query only loads while viewing). */
          version: pinnedRun
            ? pinnedRun.flow_version > 0
              ? `v${pinnedRun.flow_version}`
              : 'draft'
            : '',
          stepsDiffer: runStepsDiffer,
        }
      : input.caseName !== null
        ? { kind: 'case', caseName: input.caseName }
        : { kind: 'draft' };

  /* What a mounting canvas starts from. Viewing: the run's own definition. Not
     viewing: the draft as edited when there is one for *this* flow — leaving a
     viewed run remounts the canvas, and seeding it from the server would throw
     away unsaved edits — else what the server holds. */
  const canvasDefinition: FlowDefinition | null = viewingVersion
    ? viewedVersion
      ? { ...viewedVersion.definition, flow_type: flowType }
      : null
    : viewing
    ? input.viewedDefinition
      ? { ...input.viewedDefinition.definition, flow_type: flowType }
      : null
    : input.ownDraft
      ? { ...input.ownDraft, flow_type: flowType }
      : input.editorDefinition;

  return { runDiff, runStepsDiffer, runVersion, canvasMode, canvasDefinition };
}

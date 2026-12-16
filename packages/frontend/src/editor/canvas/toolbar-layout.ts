/**
 * toolbar-layout — what the editor toolbar shows, per canvas mode.
 *
 * The bar used to show nearly the same controls in every mode, so it said
 * nothing about where you were and offered actions that did not act on what was
 * on screen. The design guide's per-mode table replaces that: the left side
 * says where you are (the save receipt and one status chip), the right side
 * holds at most one outlined secondary, one filled primary, then ⋯.
 *
 * That table is encoded here, the way `run-affordance.ts` encodes the run
 * button: pure, so every row of it is a unit test, and the page only renders
 * what this returns.
 */

import type { CanvasMode } from './CanvasModeStrip';
import type { FlowDefinition } from '../types';

/** The live-status chip's states (design guide, "Live-status chip"). */
export type LiveStatus =
  | 'unpublished'
  /** Live, and nothing in it fires by itself (only a manual or sub-workflow
   *  trigger). `is_active` gates nothing here, so the chip names no on/off
   *  state — `vN live`, grey — whatever the flag says. */
  | 'manual'
  /** Live and on: green dot, neutral chip. */
  | 'active'
  /** Live, off, and the live version has a trigger that would fire: the amber
   *  chip with the inline Activate. */
  | 'inactive-triggers'
  /** Live and off with no warning to give: while the live version is still
   *  loading, or when the draft has removed every trigger the live version
   *  has — Activate would switch on what the next publish takes away. */
  | 'inactive';

/** `hasTriggers` is `null` while the live version loads. Not knowing is not
 *  having none: `manual` would disable the switch for that moment.
 *  `draftHasTriggers` is whether the draft still has a self-firing trigger. */
export function liveStatus(
  publishedVersion: number,
  isActive: boolean,
  hasTriggers: boolean | null,
  draftHasTriggers = true,
): LiveStatus {
  if (publishedVersion <= 0) return 'unpublished';
  if (hasTriggers === false) return 'manual';
  if (isActive) return 'active';
  return hasTriggers && draftHasTriggers ? 'inactive-triggers' : 'inactive';
}

/** The one chip on the left: live status in the draft modes, the mode
 *  otherwise. */
export type ToolbarStatus = { kind: 'live'; status: LiveStatus } | { kind: Exclude<CanvasMode['kind'], 'draft'> };

export type ToolbarAction =
  | 'publish'
  | 'plan-run'
  | 'plan-rerun'
  | 'try-crew'
  | 'run-all-tests'
  | 'save-as-case'
  | 'edit-with-data'
  | 'run-tests-on-version'
  | 'restore-to-draft';

/** What ⋯ adds on top of the items it always carries (settings, export, help,
 *  focus mode), in menu order. */
export type OverflowAddition = 'tests' | 'publish' | 'version-history' | 'manage-tests';

export interface ToolbarLayout {
  /** Autosave's receipt. Not in the read-only modes: nothing there is saved. */
  saveReceipt: boolean;
  status: ToolbarStatus;
  /** The outlined button, or none. */
  secondary: ToolbarAction | null;
  /** The filled button, or none — never more than one in the bar. */
  primary: ToolbarAction | null;
  /** Whether ⋯ is shown at all. The read-only modes have none: the band's Exit
   *  is the way back, and nothing in the menu acts on a run or a version. */
  overflow: boolean;
  overflowAdds: OverflowAddition[];
}

export interface ToolbarState {
  flowType: FlowDefinition['flow_type'];
  publishedVersion: number;
  isActive: boolean;
  /** Changed steps + connections since the live version; `null` while unknown,
   *  which still offers Publish — a guess of "nothing to publish" would hide
   *  the button on a draft that has changes. */
  changeCount: number | null;
  /** Whether the live version has a self-firing trigger (`liveTriggerNames`);
   *  `null` while the live version loads. */
  hasTriggers: boolean | null;
  /** Whether the draft still has a self-firing trigger; when it has none, an
   *  inactive live version is not worth warning about. */
  draftHasTriggers?: boolean;
  /** The run on screen can be saved as a test case. */
  canSaveRunAsCase?: boolean;
  /** The viewed version can be restored into the draft. */
  canRestoreVersion?: boolean;
  /** The flow has its own tests, and the viewed version can be run against them. */
  canRunVersionTests?: boolean;
}

/** Publish is offered until the draft is known to match the live version. */
export function publishOffered(state: Pick<ToolbarState, 'publishedVersion' | 'changeCount'>): boolean {
  return state.publishedVersion <= 0 || state.changeCount !== 0;
}

export function toolbarLayout(mode: CanvasMode['kind'], state: ToolbarState): ToolbarLayout {
  const live: ToolbarStatus = {
    kind: 'live',
    status: liveStatus(state.publishedVersion, state.isActive, state.hasTriggers, state.draftHasTriggers),
  };
  const publish = publishOffered(state) ? 'publish' : null;

  switch (mode) {
    case 'case':
      return {
        saveReceipt: true,
        status: { kind: 'case' },
        secondary: 'run-all-tests',
        primary: 'plan-run',
        overflow: true,
        overflowAdds: ['publish', 'version-history', 'manage-tests'],
      };
    case 'run-data':
      return {
        saveReceipt: true,
        status: { kind: 'run-data' },
        secondary: state.canSaveRunAsCase ? 'save-as-case' : null,
        primary: 'plan-rerun',
        overflow: true,
        overflowAdds: ['publish'],
      };
    case 'run-view':
      return {
        saveReceipt: false,
        status: { kind: 'run-view' },
        secondary: state.canSaveRunAsCase ? 'save-as-case' : null,
        /* A crew run has no data to edit the draft with — its one face
           is this view, left by the band's Exit. */
        primary: state.flowType === 'crew' ? null : 'edit-with-data',
        overflow: false,
        overflowAdds: [],
      };
    case 'version-view':
      return {
        saveReceipt: false,
        status: { kind: 'version-view' },
        secondary: state.canRunVersionTests ? 'run-tests-on-version' : null,
        primary: state.canRestoreVersion ? 'restore-to-draft' : null,
        overflow: false,
        overflowAdds: [],
      };
    case 'draft':
      /* A crew has no test run and no tests: it is tried in its chat. */
      if (state.flowType === 'crew') {
        return {
          saveReceipt: true,
          status: live,
          secondary: publish,
          primary: 'try-crew',
          overflow: true,
          overflowAdds: [],
        };
      }
      return {
        saveReceipt: true,
        status: live,
        secondary: publish,
        primary: 'plan-run',
        overflow: true,
        overflowAdds: ['tests'],
      };
  }
}

/**
 * Whether the bar shows the run chip as well as its status chip. On a run's
 * data or a run as it ran, the mode chip already names the run, and a settled
 * run chip beside it says the same thing twice (design guide, one status chip
 * per mode). It comes back for what only it can show: a run in flight, with its
 * progress and Stop, or a run that failed to start.
 */
export function showRunChip(
  mode: CanvasMode['kind'],
  run: { inFlight: boolean; triggerError: boolean },
): boolean {
  if (mode !== 'run-view' && mode !== 'run-data') return true;
  return run.inFlight || run.triggerError;
}

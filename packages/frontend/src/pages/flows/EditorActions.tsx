import type { ComponentProps } from 'react';
import { FlaskConical, Pencil, RotateCcw } from 'lucide-react';

import { Button } from '../../components/ui';
import type { ToolbarLayout } from '../../editor/canvas/toolbar-layout';
import { PublishControls } from '../../editor/publish/PublishControls';
import { EditorOverflowMenu } from '../../editor/toolbar/EditorOverflowMenu';
import { ToolbarRunButton } from '../../editor/toolbar/ToolbarRunButton';

/** What the editor toolbar hands its action cluster. */
export interface EditorActionsProps {
  /** Which secondary, primary and overflow this canvas mode shows. */
  toolbar: Pick<ToolbarLayout, 'secondary' | 'primary' | 'overflow'>;
  publishControls: ComponentProps<typeof PublishControls>;
  /** The flow has a suite of its own: Run all tests / Run tests on vN. */
  hasSuite: boolean;
  testsPending: boolean;
  onRunDraftTests: () => void;
  /** The viewed version, for Run tests on vN. */
  viewedVersionNumber: number | null;
  onRunVersionTests: () => void;
  onSaveAsCase: () => void;
  runButton: ComponentProps<typeof ToolbarRunButton>;
  onEditWithData: () => void;
  onRestoreToDraft: () => void;
  overflowMenu: ComponentProps<typeof EditorOverflowMenu>;
}

/** The toolbar's right cluster (design rule 2: what you can do) — one outlined
 *  secondary, one filled primary, then ⋯. */
export function EditorActions({
  toolbar,
  publishControls,
  hasSuite,
  testsPending,
  onRunDraftTests,
  viewedVersionNumber,
  onRunVersionTests,
  onSaveAsCase,
  runButton,
  onEditWithData,
  onRestoreToDraft,
  overflowMenu,
}: EditorActionsProps) {
  return (
    <>
      {toolbar.secondary === 'publish' && <PublishControls {...publishControls} />}
      {toolbar.secondary === 'run-all-tests' && hasSuite && (
        <Button
          variant="secondary"
          size="sm"
          disabled={testsPending}
          onClick={onRunDraftTests}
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
          onClick={onSaveAsCase}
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
          disabled={testsPending}
          onClick={onRunVersionTests}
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
        <ToolbarRunButton {...runButton} />
      )}
      {toolbar.primary === 'edit-with-data' && (
        <Button
          size="sm"
          data-testid="toolbar-edit-with-data"
          onClick={onEditWithData}
          icon={<Pencil className="h-4 w-4" aria-hidden />}
        >
          Edit with this data
        </Button>
      )}
      {toolbar.primary === 'restore-to-draft' && (
        <Button size="sm" onClick={onRestoreToDraft} icon={<RotateCcw className="h-4 w-4" aria-hidden />}>
          Restore to draft…
        </Button>
      )}
      {toolbar.overflow && <EditorOverflowMenu {...overflowMenu} />}
    </>
  );
}

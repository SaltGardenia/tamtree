/**
 * **Save as test case** from a run open in the
 * editor. A test case tests the whole flow, so it is saved from a whole run:
 * its trigger payload becomes the case's input, and the run's final output
 * comes back as suggested checks, one per field, which the author keeps or
 * drops. The new case appears in Test with; it isn't selected, because
 * choosing a case clears `?run=`, which would close the run on screen.
 *
 * The case pins every step's output as the run made it, with
 * the settings that made it recorded beside each pin, and keeps no settings
 * as overrides. The second step can still keep some deliberately
 * (`KeepConfigSection`), written back when the
 * dialog closes.
 */

import { useMutation, useQueryClient } from '@tanstack/react-query';
import { FlaskConical } from 'lucide-react';
import { useState } from 'react';
import { Link } from 'react-router';

import { Button, Checkbox, Field, Input, Modal, Table, Td, Th, Tr } from '../../components/ui';
import { assertionClause } from '../../lib/evals/eval-card';
import {
  type EvalAssertion,
  type SeededCase,
  flowSuitesKey,
  saveFlowCaseFromRun,
  updateEvalCase,
} from '../../lib/api/evals';
import { type Selection, overridesFor, selectionFor } from '../test-data/case-config';
import { KeepConfigSection } from '../params/KeepConfigSection';
import { shortRunId } from '../run/use-editor-run';

/** Why the suggested checks don't read the run's last step — it is
 *  stubbed in the case, and a check on a stub only reads the stub back. */
export function stubNote(saved: SeededCase): string | null {
  const { output_step: output, checked_step: checked } = saved;
  if (!output || checked === output) return null;
  if (checked) {
    return `${output} is stubbed in this case, so a check on it would only read its stub back. These checks read ${checked}, the nearest step before it that really runs.`;
  }
  return `Every step that leads to ${output} is stubbed in this case, so nothing is under test. Unstub a step on the test case before adding checks.`;
}

/** Every step's settings as the run ran them: what the dialog offers to keep
 *  (a server before kept them all, as the case's overrides). */
function ranConfig(saved: SeededCase): Record<string, Record<string, unknown>> {
  return saved.config_ran ?? saved.fixture?.overrides ?? {};
}

/** What a saved crew turn case replays and checks, in a sentence. */
export function crewCaseSummary(saved: SeededCase): string {
  const history = Array.isArray(saved.input.history) ? saved.input.history.length : 0;
  const replays =
    history === 0
      ? 'It asks this turn’s message on a new conversation'
      : `It replays the ${history} earlier ${history === 1 ? 'message' : 'messages'} of this conversation, then asks this turn’s message`;
  return `${replays}, and a judge checks the reply against this turn’s. Change the check on the test case.`;
}

/** The drawer header's entry point: a button and its dialog. */
export function SaveRunAsCase({
  flowId,
  runId,
  crew = false,
}: {
  flowId: string;
  runId: string;
  crew?: boolean;
}) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <button
        type="button"
        onClick={() => setOpen(true)}
        className="flex items-center gap-1 rounded-btn px-2 py-0.5 text-xs font-semibold text-ink-2 hover:bg-surface-2"
        data-testid="save-run-as-case"
      >
        <FlaskConical className="h-3.5 w-3.5" aria-hidden />
        Save as test case
      </button>
      <SaveRunAsCaseDialog
        flowId={flowId}
        runId={runId}
        open={open}
        onClose={() => setOpen(false)}
        crew={crew}
      />
    </>
  );
}

/**
 * The dialog on its own, for an entry point that cannot hold it — the run
 * chip's ▾ menu (run view modes), whose items unmount when it closes.
 */
export function SaveRunAsCaseDialog({
  flowId,
  runId,
  open,
  onClose,
  crew = false,
}: {
  flowId: string;
  runId: string;
  open: boolean;
  onClose: () => void;
  /** A crew's case is one turn — its message, the
   *  turns before it replayed, and a judge on the reply — not a workflow case
   *  with pinned steps, so there are no fields to pick and no settings to keep. */
  crew?: boolean;
}) {
  const queryClient = useQueryClient();
  const [name, setName] = useState('');
  const [saved, setSaved] = useState<SeededCase | null>(null);
  const [keep, setKeep] = useState<boolean[]>([]);
  const [selection, setSelection] = useState<Selection>({});
  const [error, setError] = useState<string | null>(null);

  const refresh = () => queryClient.invalidateQueries({ queryKey: flowSuitesKey(flowId) });

  const save = useMutation({
    mutationFn: () =>
      saveFlowCaseFromRun(flowId, runId, {
        name: name.trim() || `${crew ? 'Turn' : 'Run'} #${shortRunId(runId)}`,
        suggest_checks: true,
      }),
    onSuccess: async (result) => {
      setError(null);
      setSaved(result);
      setKeep(result.suggested_checks.map(() => true));
      setSelection(
        selectionFor('none', ranConfig(result), result.config_differences ?? {}),
      );
      await refresh();
    },
    onError: (failure: unknown) =>
      setError(failure instanceof Error ? failure.message : 'Couldn’t save the test case.'),
  });

  /** Close the second step: write back the settings kept (when narrowed
   *  from "everything") and, with `withChecks`, the chosen checks. */
  const finish = useMutation({
    mutationFn: async (withChecks: boolean) => {
      if (!saved) return;
      const chosen = withChecks
        ? (saved.suggested_checks.filter((_, index) => keep[index]) as EvalAssertion[])
        : [];
      const overrides = overridesFor(selection, ranConfig(saved));
      const narrowed = JSON.stringify(overrides) !== JSON.stringify(saved.fixture?.overrides ?? {});
      if (chosen.length > 0 || (narrowed && saved.fixture)) {
        await updateEvalCase(saved.suite_id, saved.id, {
          ...(chosen.length > 0 ? { assertions: [...saved.assertions, ...chosen] } : {}),
          ...(narrowed && saved.fixture ? { fixture: { ...saved.fixture, overrides } } : {}),
        });
      }
      await refresh();
    },
    onSuccess: () => close(),
    onError: (failure: unknown) =>
      setError(failure instanceof Error ? failure.message : 'Couldn’t update the test case.'),
  });

  const close = () => {
    onClose();
    setSaved(null);
    setName('');
    setError(null);
  };

  return (
    <Modal
      isOpen={open}
      onClose={close}
      title={
        saved ? `Saved “${saved.name}”` : crew ? 'Save this turn as a test case' : 'Save this run as a test case'
      }
      description={
        crew
          ? saved
            ? 'The test case is saved.'
            : 'The case asks the crew this turn’s message, after replaying the conversation’s earlier turns, and a judge checks the new reply against this turn’s reply. Tools that change things are simulated when it runs.'
          : saved
            ? 'The test case is saved. Choose what it checks when it reruns this run’s input, and any step settings it should keep as its own.'
            : 'The case reruns the whole workflow with this run’s input and pins every step’s output as it ran, with the settings that made it. A step you unpin later runs with the workflow’s settings.'
      }
      footer={
        saved && crew ? (
          <div className="flex items-center justify-end gap-2">
            <Link
              to={`/evals/${saved.suite_id}`}
              className="mr-auto text-sm font-medium text-ink-2 hover:underline"
            >
              Open the workflow’s tests
            </Link>
            <Button onClick={close}>Done</Button>
          </div>
        ) : saved ? (
          <div className="flex items-center justify-end gap-2">
            <Link
              to={`/evals/${saved.suite_id}`}
              className="mr-auto text-sm font-medium text-ink-2 hover:underline"
            >
              Open the workflow’s tests
            </Link>
            {error && <p className="text-sm text-danger-ink">{error}</p>}
            <Button variant="ghost" onClick={() => finish.mutate(false)} disabled={finish.isPending}>
              Skip checks
            </Button>
            <Button onClick={() => finish.mutate(true)} disabled={finish.isPending}>
              Add these checks
            </Button>
          </div>
        ) : (
          <div className="flex justify-end gap-2">
            <Button variant="ghost" onClick={close}>
              Cancel
            </Button>
            <Button onClick={() => save.mutate()} disabled={save.isPending}>
              Save test case
            </Button>
          </div>
        )
      }
    >
      {saved?.fixture && (
        <div className="mb-4">
          <KeepConfigSection
            overrides={ranConfig(saved)}
            differences={saved.config_differences ?? {}}
            notKept={saved.config_not_kept ?? []}
            selection={selection}
            onChange={setSelection}
          />
        </div>
      )}
      {saved && stubNote(saved) && (
        <p className="mb-2 rounded bg-warn-soft px-3 py-2 text-sm text-warn-ink" data-testid="stubbed-output-note">
          {stubNote(saved)}
        </p>
      )}
      {saved && crew ? (
        <p className="text-sm text-ink-2" data-testid="crew-case-summary">
          {crewCaseSummary(saved)}
        </p>
      ) : saved ? (
        saved.suggested_checks.length === 0 ? (
          <p className="text-sm text-ink-3">
            The run’s output has no fields to check. Add checks on the test case.
          </p>
        ) : (
          <div className="flex flex-col gap-2" data-testid="suggested-checks">
            {/* What a check *is*, said once: a field of one step's output, which
                must come out the same when the case reruns. Without it the list
                was values with no step, no meaning and no consequence. */}
            <p className="text-sm text-ink-2">
              {saved.checked_step ? (
                <>
                  To pass, step <span className="font-mono font-semibold text-ink">{saved.checked_step}</span>
                  {saved.checked_step === saved.output_step ? ', the workflow’s last step,' : ''} must still output
                  these values:
                </>
              ) : (
                'To pass, the workflow must still output these values:'
              )}
            </p>
            <Table dense>
              <thead>
                <tr>
                  <Th className="w-8">
                    <span className="sr-only">Keep</span>
                  </Th>
                  <Th>Field</Th>
                  <Th>Expected value</Th>
                </tr>
              </thead>
              <tbody>
                {saved.suggested_checks.map((check, index) => {
                  const assertion = check as EvalAssertion;
                  const field = typeof assertion.path === 'string' && assertion.path ? assertion.path : null;
                  return (
                    <Tr key={index}>
                      <Td>
                        <Checkbox
                          checked={keep[index] ?? false}
                          onChange={(event) =>
                            setKeep(keep.map((value, i) => (i === index ? event.target.checked : value)))
                          }
                          aria-label={`Check ${assertionClause(assertion)}`}
                        />
                      </Td>
                      {assertion.type === 'equals' && field ? (
                        <>
                          <Td className="pr-3 font-mono text-ink">{field}</Td>
                          <Td className="break-all font-mono text-ink-2">{JSON.stringify(assertion.value)}</Td>
                        </>
                      ) : (
                        <Td colSpan={2} className="text-ink">
                          {assertionClause(assertion)}
                        </Td>
                      )}
                    </Tr>
                  );
                })}
              </tbody>
            </Table>
          </div>
        )
      ) : (
        <Field
          htmlFor="save-run-case-name"
          label="Test case name"
          hint={`Leave it empty to name it Run #${shortRunId(runId)}.`}
          error={error ?? undefined}
        >
          {(control) => (
            <Input
              {...control}
              placeholder={`Run #${shortRunId(runId)}`}
              value={name}
              onChange={(event) => setName(event.target.value)}
            />
          )}
        </Field>
      )}
    </Modal>
  );
}

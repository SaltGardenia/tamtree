/**
 * **Edit** on a pinned step. With a test case picked, a step
 * whose output the case replays shows the settings that made it, read-only.
 * Editing it is one explicit step, through this confirm:
 *
 * - each setting the draft has changed since the record (`recorded → draft`),
 *   or "Nothing differs";
 * - the pinned steps after it that use its output, unpinned with it, so
 *   the change reaches them;
 * - that edits change the workflow, not the test case.
 *
 * **Use my draft settings** unpins the step and those after it (`replay:
 * false`: the output and record stay in the case), drops any settings the
 * case kept for them, and the panel turns editable because the step no longer
 * replays. **Put these settings back in
 * the draft** restores the recorded settings, so the pin is valid again.
 */

import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';
import { createPortal } from 'react-dom';

import { Button, Modal } from '../../components/ui';
import { type FlowCase, flowSuitesKey, updateEvalCase } from '../../lib/api/evals';
import { effectiveParams, restoredParams } from '../test-data/case-pins';
import type { NodeManifest } from '../types';
import { describeLine, diffValues } from './attempt-diff';

export interface CasePinNoteProps {
  flowId: string;
  testCase: FlowCase;
  step: string;
  /** The pin's record (`FixtureMock.recorded.params`). */
  record: Record<string, unknown>;
  manifest: NodeManifest | null | undefined;
  /** The draft's params for the step, as the workflow has them now. */
  draftParams: Record<string, unknown> | undefined;
  /** Every step that uses this step's output (`downstreamReaders`). */
  readers: string[];
  /** The band's line (`pinNote`). */
  note: string;
  /** Put params on the step in the draft, one undo entry. Absent: the action
   *  isn't offered (a step in a sub-workflow). */
  onRestore?: (params: Record<string, unknown>) => void;
}

/** The band's note with its Edit action, and the confirm it opens. */
export function CasePinNote({
  flowId,
  testCase,
  step,
  record,
  manifest,
  draftParams,
  readers,
  note,
  onRestore,
}: CasePinNoteProps) {
  const queryClient = useQueryClient();
  const [open, setOpen] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const mocks = testCase.fixture?.mocks ?? {};
  const lines = diffValues(record, effectiveParams(manifest, draftParams));
  // Only the readers the case still replays; one already unpinned runs.
  const following = readers.filter((id) => mocks[id] !== undefined && mocks[id].replay !== false);

  const unpin = useMutation({
    mutationFn: async () => {
      if (!testCase.fixture) return;
      const next = { ...mocks };
      // "Use my draft settings": a setting the case kept for these steps
      // would still win over the draft's, so it goes with the pin.
      const overrides = { ...(testCase.fixture.overrides ?? {}) };
      for (const id of [step, ...following]) {
        if (next[id]) next[id] = { ...next[id], replay: false };
        delete overrides[id];
      }
      await updateEvalCase(testCase.suite_id, testCase.id, {
        fixture: { ...testCase.fixture, mocks: next, overrides },
      });
      await queryClient.invalidateQueries({ queryKey: flowSuitesKey(flowId) });
    },
    onSuccess: () => close(),
    onError: (failure: unknown) =>
      setError(failure instanceof Error ? failure.message : 'Couldn’t update the test case.'),
  });

  const close = () => {
    setOpen(false);
    setError(null);
  };

  const restore = () => {
    onRestore?.(restoredParams(record, manifest, draftParams));
    close();
  };

  return (
    <>
      {note}{' '}
      <Button
        size="sm"
        variant="secondary"
        className="ml-1 align-middle"
        onClick={() => setOpen(true)}
        data-testid="case-pin-edit"
      >
        Edit
      </Button>
      {open &&
        createPortal(
          <Modal
            isOpen
            onClose={close}
            title={`Edit ${step}`}
            description={`Its output is pinned in “${testCase.name || 'Test case'}”. Edits change the workflow, not this test case.`}
            footer={
              <div className="flex items-center justify-end gap-2">
                {error && <p className="mr-auto text-sm text-danger-ink">{error}</p>}
                <Button variant="ghost" onClick={close}>
                  Cancel
                </Button>
                {onRestore && lines.length > 0 && (
                  <Button variant="secondary" onClick={restore} data-testid="case-pin-restore">
                    Put these settings back in the draft
                  </Button>
                )}
                <Button onClick={() => unpin.mutate()} disabled={unpin.isPending} data-testid="case-pin-unpin">
                  Use my draft settings
                </Button>
              </div>
            }
          >
            <div className="flex flex-col gap-3 text-sm" data-testid="case-pin-edit-dialog">
              <section className="flex flex-col gap-1">
                <h3 className="font-semibold text-ink">Settings the workflow has changed since</h3>
                {lines.length === 0 ? (
                  <p className="text-ink-3">Nothing differs. The workflow still has the settings that made this output.</p>
                ) : (
                  <ul className="flex flex-col gap-0.5 font-mono text-xs" data-testid="case-pin-drift">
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
              <section className="flex flex-col gap-1">
                <h3 className="font-semibold text-ink">Unpinned with it</h3>
                {following.length === 0 ? (
                  <p className="text-ink-3">No pinned step after it uses its output.</p>
                ) : (
                  <p className="text-ink-2" data-testid="case-pin-following">
                    {following.join(', ')}: {following.length === 1 ? 'it uses' : 'they use'} this step’s output, so they
                    run too and your change reaches them.
                  </p>
                )}
              </section>
              <p className="text-ink-2">
                Unpinning keeps the recorded output in the test case, to compare with the new one and to pin again.
              </p>
            </div>
          </Modal>,
          document.body,
        )}
    </>
  );
}

/**
 * The Output pane's case controls.
 *
 * - **Pin output** — the one control for reusing an output, so an expensive
 *   LLM or tool call is not repeated while testing. Only in test case mode: it
 *   writes the picked case's `fixture.mocks` (evals-only test data — there are
 *   no draft pins). Shows what the pin saves and, once pinned, a **Pinned**
 *   chip with Unpin.
 * -: a pin saved from a run carries the settings that made it,
 *   and Unpin keeps both (`replay: false`): the step runs, Compare sets
 *   its new output against the recorded one, and **Pin again** replays the
 *   recording or pins the output on screen with the settings it ran with.
 *
 * Saving a test case is not here: a test case tests the whole flow, so it is
 * saved from a run.
 * - **Add expectation** — a small rule builder over the step-level checks,
 *   including checks on what the step sent.
 */
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { ChevronDown, ListChecks, Pencil, Pin, PinOff } from 'lucide-react';
import { useState } from 'react';

import {
  Button,
  Input,
  Menu,
  MenuContent,
  MenuItem,
  MenuTrigger,
  Modal,
  Textarea,
} from '../../components/ui';
import {
  type EvalAssertion,
  type FixtureMock,
  type FlowCase,
  getFlowSuites,
  updateEvalCase,
} from '../../lib/api/evals';
import { flowSuitesKey } from '../test-data/TestWithMenu';
import type { TestWithSelection } from '../test-data/use-test-with';
import type { Attempt } from './attempts';

type Ports = Record<string, Array<{ json: Record<string, unknown> }>>;

export interface CaseControlsProps {
  flowId: string;
  nodeId: string;
  selection: TestWithSelection;
  /** The attempt on screen, or none. */
  attempt?: Attempt;
  /** The output on screen, by port. */
  ports: Ports;
  /** The step's params now, and its manifest's defaults: the settings a pin
   *  records when it is pinned again from the output on screen. */
  params?: Record<string, unknown>;
  paramDefaults?: Record<string, unknown>;
}

/** The picked case and its mock for `nodeId`, if any. */
export function useCaseMock(
  flowId: string | undefined,
  nodeId: string,
  selection: TestWithSelection,
): { testCase: FlowCase | undefined; mock: FixtureMock | undefined } {
  const suites = useQuery({
    queryKey: flowSuitesKey(flowId ?? ''),
    queryFn: () => getFlowSuites(flowId!),
    enabled: Boolean(flowId),
  });
  const testCase =
    selection.kind === 'case'
      ? suites.data?.own?.cases.find((candidate) => candidate.id === selection.caseId)
      : undefined;
  return { testCase, mock: testCase?.fixture?.mocks?.[nodeId] };
}

function firstPort(ports: Ports): { port: string; items: Array<Record<string, unknown>> } {
  const main = ports.main;
  if (main && main.length > 0) return { port: 'main', items: main };
  const entry = Object.entries(ports).find(([, items]) => items.length > 0);
  return entry ? { port: entry[0], items: entry[1] } : { port: 'main', items: [] };
}

/** Pin and Pin again: the Pinned chip's shape, neutral while not pinned. */
const PIN_PILL =
  'flex items-center gap-1 rounded-full border border-line-2 bg-surface px-2.5 py-0.5 text-xs font-[650] text-ink-2 hover:border-transparent hover:bg-brand-soft hover:text-brand-ink';

export function CaseControls({
  flowId,
  nodeId,
  selection,
  attempt,
  ports,
  params,
  paramDefaults,
}: CaseControlsProps) {
  const queryClient = useQueryClient();
  const { testCase: selectedCase, mock: caseMock } = useCaseMock(flowId, nodeId, selection);
  const refresh = () => queryClient.invalidateQueries({ queryKey: flowSuitesKey(flowId) });

  // -- Pin output ------------------------------------------------------
  const pinned = Boolean(caseMock) && caseMock?.replay !== false;
  // Unpinned, its recording kept.
  const unpinned = caseMock?.replay === false;
  const [editing, setEditing] = useState<string | null>(null);
  const [pinError, setPinError] = useState<string | null>(null);

  const writePin = useMutation({
    mutationFn: async (next: FixtureMock | null) => {
      if (!selectedCase?.fixture) return;
      const mocks = { ...(selectedCase.fixture.mocks ?? {}) };
      if (next) mocks[nodeId] = next;
      else delete mocks[nodeId];
      // An unpinned step runs with the draft's settings, so a setting the case
      // kept for it goes with the pin, as "Use my draft settings" does.
      const kept = selectedCase.fixture.overrides ?? {};
      const overrides =
        next?.replay === false && nodeId in kept
          ? Object.fromEntries(Object.entries(kept).filter(([step]) => step !== nodeId))
          : undefined;
      await updateEvalCase(selectedCase.suite_id, selectedCase.id, {
        fixture: { ...selectedCase.fixture, mocks, ...(overrides ? { overrides } : {}) },
      });
      await refresh();
    },
    onError: (error: unknown) =>
      setPinError(error instanceof Error ? error.message : 'Could not pin the output'),
  });

  const pinFrom = (source: Ports) => writePin.mutate(firstPort(source));
  /** Pin again: the output on screen, recording the settings that made
   *  it — the attempt's own, else the step's now. */
  const repinFrom = (source: Ports, config: Record<string, unknown> | undefined) =>
    writePin.mutate({
      ...firstPort(source),
      recorded: { params: { ...(paramDefaults ?? {}), ...(config ?? {}) }, at_run: null, definition_hash: null },
    });
  /** Unpin. A recorded pin keeps its output and settings, not replayed;
   *  a pin with no record (typed or moved from the draft) is removed. */
  const unpin = () => writePin.mutate(caseMock?.recorded ? { ...caseMock, replay: false } : null);
  const saving =
    attempt && (attempt.result.cost_usd || attempt.result.duration_ms >= 500)
      ? `Reuses this output instead of running the step: about ${
          attempt.result.cost_usd ? `$${attempt.result.cost_usd.toFixed(4)} and ` : ''
        }${(attempt.result.duration_ms / 1000).toFixed(1)} s a test`
      : null;

  // -- Add expectation (5.1) -------------------------------------------------
  const [rule, setRule] = useState<{ type: string; path: string; value: string } | null>(null);
  const addRule = useMutation({
    mutationFn: async () => {
      if (!selectedCase || !rule) return;
      let value: unknown = rule.value;
      try {
        value = JSON.parse(rule.value);
      } catch {
        // a plain string
      }
      const assertion = (
        rule.type === 'step_status'
          ? { type: 'step_status', step: nodeId, status: rule.value || 'succeeded' }
          : rule.type === 'item_count'
            ? { type: 'item_count', step: nodeId, eq: Number(rule.value) }
            : rule.type === 'error_matches'
              ? { type: 'error_matches', step: nodeId, pattern: rule.value }
              : rule.type === 'sent_equals'
                ? { type: 'equals', step: nodeId, source: 'sent', path: rule.path || undefined, value }
                : {
                    type: rule.type,
                    step: nodeId,
                    ...(rule.path ? { path: rule.path } : {}),
                    value: rule.type === 'contains' ? String(rule.value) : value,
                  }) as EvalAssertion;
      await updateEvalCase(selectedCase.suite_id, selectedCase.id, {
        assertions: [...selectedCase.assertions, assertion],
      });
      await refresh();
    },
    onSuccess: () => setRule(null),
  });

  const hasOutput = Object.keys(ports).length > 0;

  // Outside test case mode there is nothing to pin into: a pin is a mock of
  // the picked case, and test data is otherwise managed on the Evals page.
  if (!selectedCase) return null;

  return (
    <div className="flex flex-col gap-2" data-testid="case-controls">
      <div className="flex items-center gap-1">
        {pinned ? (
          <span className="flex items-center gap-1 rounded-full bg-brand-soft px-2.5 py-0.5 text-xs font-[650] text-brand-ink" data-testid="pinned-chip">
            <Pin className="h-3 w-3" aria-hidden /> Pinned
            <button
              type="button"
              aria-label="Edit"
              title="Edit the pinned output"
              className="ml-2 rounded-sm p-0.5 hover:bg-brand-soft-2"
              onClick={() =>
                setEditing(JSON.stringify(caseMock?.items ?? [], null, 2))
              }
            >
              <Pencil className="h-3.5 w-3.5" aria-hidden />
            </button>
            <button
              type="button"
              aria-label="Unpin"
              title="Unpin: the step runs in tests"
              className="ml-0.5 rounded-sm p-0.5 hover:bg-brand-soft-2"
              onClick={unpin}
            >
              <PinOff className="h-3.5 w-3.5" aria-hidden />
            </button>
          </span>
        ) : unpinned && caseMock ? (
          <Menu>
            <MenuTrigger asChild>
              <button
                type="button"
                data-testid="pin-again"
                className={PIN_PILL}
              >
                <Pin className="h-3 w-3" aria-hidden />
                Pin again
                <ChevronDown className="h-3 w-3" aria-hidden />
              </button>
            </MenuTrigger>
            <MenuContent align="end">
              <MenuItem title="The output saved in the test case" onSelect={() => writePin.mutate({ ...caseMock, replay: true })}>
                Old output
              </MenuItem>
              {attempt && (
                <MenuItem title="This output, with the settings that made it" onSelect={() => repinFrom(attempt.result.ports, attempt.config)}>
                  New output
                </MenuItem>
              )}
              {!attempt && hasOutput && (
                <MenuItem title="This output, with the settings that made it" onSelect={() => repinFrom(ports, params)}>
                  New output
                </MenuItem>
              )}
            </MenuContent>
          </Menu>
        ) : (
          <Menu>
            <MenuTrigger asChild>
              <button
                type="button"
                data-testid="pin-output"
                aria-label="Pin output"
                title="Pin output: reuse it instead of running the step"
                className={PIN_PILL}
              >
                <Pin className="h-3 w-3" aria-hidden />
                Pin
                <ChevronDown className="h-3 w-3" aria-hidden />
              </button>
            </MenuTrigger>
            <MenuContent align="end">
              {attempt && (
                <MenuItem onSelect={() => pinFrom(attempt.result.ports)}>This attempt's output</MenuItem>
              )}
              {!attempt && hasOutput && (
                <MenuItem onSelect={() => pinFrom(ports)}>The open run's output</MenuItem>
              )}
              <MenuItem
                onSelect={() =>
                  setEditing(JSON.stringify(firstPort(attempt?.result.ports ?? ports).items, null, 2))
                }
              >
                Type or edit it as JSON…
              </MenuItem>
            </MenuContent>
          </Menu>
        )}
        {selectedCase && (
          <Button
            size="sm"
            variant="ghost"
            aria-label="Add check"
            title="Add check: an expectation this case asserts on the output"
            onClick={() => setRule({ type: 'equals', path: '', value: '' })}
            className="px-1.5"
          >
            <ListChecks className="h-4 w-4" aria-hidden />
          </Button>
        )}
      </div>
      {saving && !pinned && <p className="text-xs text-ink-3">{saving}</p>}
      {pinned && (
        <p className="text-xs text-ink-3">Pinned: tests reuse this output and the step won't run.</p>
      )}
      {unpinned && (
        <p className="text-xs text-ink-3" data-testid="unpinned-note">
          Unpinned: the step runs. Its recorded output stays in the test case; Compare sets the new one against it.
        </p>
      )}
      {pinError && <p className="text-xs text-danger-ink">{pinError}</p>}
      {rule && (
        <div className="flex flex-wrap items-center gap-2 rounded border border-line-2 p-2" data-testid="rule-builder">
          <select
            aria-label="Check"
            className="rounded border border-line-2 bg-surface px-2 py-1 text-xs"
            value={rule.type}
            onChange={(event) => setRule({ ...rule, type: event.target.value })}
          >
            <option value="equals">Output equals</option>
            <option value="contains">Output contains</option>
            <option value="sent_equals">Sent equals</option>
            <option value="item_count">Item count is</option>
            <option value="step_status">Step status is</option>
            <option value="error_matches">Fails with</option>
          </select>
          {['equals', 'contains', 'sent_equals'].includes(rule.type) && (
            <Input
              aria-label="Path"
              placeholder="path, e.g. customer.email"
              className="w-40"
              value={rule.path}
              onChange={(event) => setRule({ ...rule, path: event.target.value })}
            />
          )}
          <Input
            aria-label="Value"
            placeholder="value"
            className="w-40"
            value={rule.value}
            onChange={(event) => setRule({ ...rule, value: event.target.value })}
          />
          <Button size="sm" onClick={() => addRule.mutate()} disabled={addRule.isPending}>
            Add
          </Button>
          <Button size="sm" variant="ghost" onClick={() => setRule(null)}>
            Cancel
          </Button>
        </div>
      )}
      <Modal
        isOpen={editing !== null}
        onClose={() => setEditing(null)}
        title="Pin output"
        description="The items this step outputs in tests, instead of running."
        footer={
          <div className="flex justify-end gap-2">
            <Button variant="ghost" onClick={() => setEditing(null)}>
              Cancel
            </Button>
            <Button
              onClick={() => {
                try {
                  const items = JSON.parse(editing ?? '[]') as Array<Record<string, unknown>>;
                  writePin.mutate({ port: caseMock?.port ?? 'main', items });
                  setEditing(null);
                } catch {
                  setPinError('That is not valid JSON.');
                }
              }}
            >
              Pin
            </Button>
          </div>
        }
      >
        <Textarea
          aria-label="Pinned items (JSON)"
          rows={12}
          className="font-mono text-xs"
          value={editing ?? ''}
          onChange={(event) => setEditing(event.target.value)}
        />
      </Modal>
    </div>
  );
}

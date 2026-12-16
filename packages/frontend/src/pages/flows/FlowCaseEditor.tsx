/**
 * Edit a whole-flow test case in four sections —
 * **Input** (the trigger payload), **Configuration** (flow variables and step
 * setting overrides), **Expected** (checks on the final output or a step) and
 * **Stubs** (steps that return a fixed output instead of running).
 *
 * The steps, their current settings and the flow's variables come from the
 * draft, so an override starts from what the step has now. Step settings are a
 * card per step (`CaseStepSettings`), and a case
 * that no longer fits the draft opens with what doesn't, each with its fix.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Plus, X } from 'lucide-react';
import { useState } from 'react';

import { CaseIssuesNotice, issueText } from '../../components/evals/CaseIssuesNotice';
import { Button, Checkbox, Input, Modal, Textarea } from '../../components/ui';
import type { NodeInstance, NodeManifest } from '../../editor/types';
import { api } from '../../lib/api/api';
import {
  type EvalCase,
  type FlowCase,
  createFlowCase,
  flowSuitesKey,
  updateEvalCase,
} from '../../lib/api/evals';
import { assertionClause } from '../../lib/evals/eval-card';
import { getFlow, getRunDefinition } from '../../lib/api/flows';
import { CaseStepSettings } from './CaseStepSettings';
import {
  CHECK_LABEL,
  type CaseForm,
  EDITABLE_CHECKS,
  type EditableCheck,
  CREW_TURN_TEMPLATE,
  caseFromForm,
  crewCaseFromForm,
  emptyForm,
  evalsCoverage,
  fixForm,
  formFromCase,
  issueResolved,
  replaysInEvals,
  valueText,
} from './flow-case-form';

const SELECT = 'rounded border border-line-2 bg-surface px-2 py-1.5 text-sm';

function SectionHead({ title, detail }: { title: string; detail: string }) {
  return (
    <div className="mb-2">
      <h3 className="text-sm font-semibold text-ink">{title}</h3>
      <p className="text-xs text-ink-3">{detail}</p>
    </div>
  );
}

function RemoveButton({ label, onClick }: { label: string; onClick: () => void }) {
  return (
    <button
      type="button"
      aria-label={label}
      onClick={onClick}
      className="rounded-btn p-1.5 text-ink-3 hover:bg-hover hover:text-ink"
    >
      <X size={14} aria-hidden />
    </button>
  );
}

function AddButton({ label, onClick }: { label: string; onClick: () => void }) {
  return (
    <Button variant="ghost" size="sm" icon={<Plus size={14} aria-hidden />} onClick={onClick}>
      {label}
    </Button>
  );
}

/** What a new case starts from — the editor's Test with menu seeds it with a
 *  generated or copied payload. */
export interface CaseSeed {
  name?: string;
  payload?: unknown;
  /** Generated, not captured from a real event; saved as `synthetic`. */
  synthetic?: boolean;
}

export interface FlowCaseEditorProps {
  flowId: string;
  /** The suite the edited case lives in; defaults to the case's own. */
  suiteId?: string;
  /** The case to edit; absent for a new one. */
  testCase?: FlowCase;
  /** A new case's starting name and input. */
  seed?: CaseSeed;
  onClose: () => void;
  /** Called with the saved case, before `onClose`. */
  onSaved?: (saved: EvalCase) => void;
}

function seededForm(seed?: CaseSeed): CaseForm {
  const form = emptyForm();
  if (!seed) return form;
  return {
    ...form,
    name: seed.name ?? '',
    payload: seed.payload === undefined ? form.payload : JSON.stringify(seed.payload, null, 2),
  };
}

export function FlowCaseEditor({
  flowId,
  suiteId,
  testCase,
  seed,
  onClose,
  onSaved,
}: FlowCaseEditorProps) {
  const queryClient = useQueryClient();
  const [form, setForm] = useState<CaseForm>(() =>
    testCase ? formFromCase(testCase) : seededForm(seed),
  );
  const synthetic = !testCase && seed?.synthetic === true;
  const [error, setError] = useState<string | null>(null);
  const flow = useQuery({ queryKey: ['flow', flowId], queryFn: () => getFlow(flowId) });
  const nodes: NodeInstance[] = flow.data?.definition?.nodes ?? [];
  // A crew's case is a turn: its message, the turns before it and checks on
  // the reply. No steps to configure or stub.
  const crew = flow.data?.flow_type === 'crew';
  const [crewSeeded, setCrewSeeded] = useState(false);
  if (crew && !crewSeeded) {
    setCrewSeeded(true);
    if (!testCase && form.payload === '{}') setForm((current) => ({ ...current, payload: CREW_TURN_TEMPLATE }));
  }
  const variables = flow.data?.definition?.variables ?? [];
  const nodeById = (id: string) => nodes.find((node) => node.id === id);
  const manifests = useQuery({
    queryKey: ['node-types'],
    queryFn: () => api<{ items: NodeManifest[] }>('/api/node-types'),
    staleTime: 5 * 60_000,
  });
  const manifestMap = new Map((manifests.data?.items ?? []).map((manifest) => [manifest.name, manifest]));
  const manifestOf = (step: string) => {
    const node = nodeById(step);
    return node ? manifestMap.get(node.type) : undefined;
  };
  // The run the case was saved from, to show what it ran with — when the run
  // is still stored (retention may have purged it).
  const sourceRunId = testCase?.source_run_id ?? null;
  const ran = useQuery({
    queryKey: ['run-definition', sourceRunId],
    queryFn: () => getRunDefinition(sourceRunId as string),
    enabled: sourceRunId !== null,
    retry: false,
    staleTime: Infinity,
  });
  const issues = testCase?.issues ?? [];
  const openIssues = issues.filter((issue) => !issueResolved(form, issue));
  const STUB_ISSUES = ['step_removed', 'step_type_changed', 'stub_port_unknown'];
  const stubIssue = (step: string) =>
    openIssues.find((issue) => issue.step === step && STUB_ISSUES.includes(issue.kind));
  /** A step the case names that the draft no longer has — said only once the
   *  draft has loaded, so nothing reads as gone while it loads. */
  const gone = (id: string) => flow.isSuccess && !nodeById(id);

  const update = (patch: Partial<CaseForm>) => setForm((current) => ({ ...current, ...patch }));
  const setRow = <K extends 'variables' | 'overrides' | 'checks' | 'stubs'>(
    key: K,
    index: number,
    patch: Partial<CaseForm[K][number]>,
  ) =>
    setForm((current) => ({
      ...current,
      [key]: current[key].map((row, i) => (i === index ? { ...row, ...patch } : row)),
    }));
  const removeRow = (key: 'variables' | 'overrides' | 'checks' | 'stubs', index: number) =>
    setForm((current) => ({ ...current, [key]: current[key].filter((_, i) => i !== index) }));

  const save = useMutation({
    mutationFn: async () => {
      if (crew) {
        const turn = crewCaseFromForm(form);
        if (!turn.ok) throw new Error(turn.error);
        if (testCase) {
          return updateEvalCase(suiteId ?? testCase.suite_id, testCase.id, {
            name: turn.name,
            input: turn.input,
            assertions: turn.assertions,
            // A crew case written before crews took no fixture had one; its
            // trigger would win over the input, so it goes.
            ...(testCase.fixture ? { fixture: null } : {}),
          });
        }
        return createFlowCase(flowId, {
          name: turn.name,
          source: synthetic ? 'synthetic' : 'manual',
          input: turn.input,
          assertions: turn.assertions,
        });
      }
      const stepTypes = Object.fromEntries(nodes.map((node) => [node.id, node.type]));
      const result = caseFromForm(form, testCase?.fixture, stepTypes);
      if (!result.ok) throw new Error(result.error);
      if (testCase) {
        return updateEvalCase(suiteId ?? testCase.suite_id, testCase.id, {
          name: result.name,
          fixture: result.fixture,
          assertions: result.assertions,
        });
      }
      return createFlowCase(flowId, {
        name: result.name,
        source: synthetic ? 'synthetic' : 'manual',
        fixture: result.fixture,
        assertions: result.assertions,
      });
    },
    onSuccess: async (saved) => {
      await queryClient.invalidateQueries({ queryKey: flowSuitesKey(flowId) });
      await queryClient.invalidateQueries({ queryKey: ['eval-suites'] });
      onSaved?.(saved);
      onClose();
    },
    onError: (failure: unknown) =>
      setError(failure instanceof Error ? failure.message : 'Couldn’t save the test case.'),
  });

  return (
    <Modal
      isOpen
      onClose={onClose}
      maxWidth={860}
      title={testCase ? `Edit test case` : synthetic ? 'New synthetic test case' : 'New test case'}
      description={
        crew
          ? 'Run the crew on this turn, after the turns before it, and check its reply.'
          : 'Run the whole flow with this input and configuration, and check what it produces.'
      }
      footer={
        <div className="flex items-center justify-end gap-2">
          {error && <p className="mr-auto text-sm text-danger-ink">{error}</p>}
          <Button variant="ghost" onClick={onClose}>
            Cancel
          </Button>
          <Button onClick={() => save.mutate()} disabled={save.isPending}>
            Save test case
          </Button>
        </div>
      }
    >
      <div className="flex flex-col gap-6" data-testid="flow-case-editor">
        <CaseIssuesNotice
          issues={issues}
          onFix={(issue) => setForm((current) => fixForm(current, issue))}
          isResolved={(issue) => issueResolved(form, issue)}
        />
        <Input
          aria-label="Name"
          placeholder="Name, e.g. Overdue invoice over $1,000"
          value={form.name}
          onChange={(event) => update({ name: event.target.value })}
        />

        <section>
          <SectionHead
            title={crew ? 'Turn' : 'Input'}
            detail={
              crew
                ? 'The message to ask, and the turns before it as history: { "message": "…", "history": [{ "role": "user", "content": "…" }, { "role": "assistant", "content": "…" }] }.'
                : 'What the trigger hands on. One object, or a list for several items.'
            }
          />
          <Textarea
            aria-label={crew ? 'Turn (JSON)' : 'Input (JSON)'}
            rows={8}
            className="font-mono text-xs"
            value={form.payload}
            onChange={(event) => update({ payload: event.target.value })}
          />
          {synthetic && (
            <p className="mt-1 text-xs text-ink-3">Synthetic: generated, not captured from a real event.</p>
          )}
        </section>

        {!crew && (
          <section>
            <SectionHead
              title="Configuration"
              detail="Run the flow with these variables and step settings instead of its own. A step that keeps no settings of its own uses the workflow’s. Values are read as JSON when they parse (42, true, {…}), otherwise as text."
            />
            <div className="flex flex-col gap-2">
              {form.variables.map((row, index) => (
                <div key={`var-${index}`} className="flex items-center gap-2">
                  <span className="w-20 shrink-0 text-xs text-ink-3">Variable</span>
                  <select
                    aria-label="Variable"
                    className={SELECT}
                    value={row.name}
                    onChange={(event) => setRow('variables', index, { name: event.target.value })}
                  >
                    <option value="">Choose…</option>
                    {variables.map((spec) => (
                      <option key={spec.name} value={spec.name}>
                        {spec.name}
                      </option>
                    ))}
                    {row.name && !variables.some((spec) => spec.name === row.name) && (
                      <option value={row.name}>{row.name}</option>
                    )}
                  </select>
                  <Input
                    aria-label={`Value of ${row.name || 'variable'}`}
                    className="flex-1 font-mono text-xs"
                    placeholder={valueText(variables.find((spec) => spec.name === row.name)?.default ?? '')}
                    value={row.value}
                    onChange={(event) => setRow('variables', index, { value: event.target.value })}
                  />
                  <RemoveButton label="Remove variable" onClick={() => removeRow('variables', index)} />
                </div>
              ))}
              <div className="flex gap-1">
                <AddButton
                  label="Variable"
                  onClick={() => update({ variables: [...form.variables, { name: '', value: '' }] })}
                />
              </div>
              <h4 className="mt-2 text-xs font-semibold uppercase text-ink-3">Step settings</h4>
              <CaseStepSettings
                rows={form.overrides}
                onChange={(overrides) => update({ overrides })}
                nodes={nodes}
                manifests={manifests.data?.items ?? []}
                ranNodes={ran.data?.definition.nodes}
                issues={openIssues}
                loaded={flow.isSuccess}
              />
            </div>
          </section>
        )}

        <section>
          <SectionHead
            title="Expected"
            detail={
              crew
                ? 'What must be true of the crew’s reply to the message.'
                : 'What must be true when the flow finishes. A path reaches into the output, e.g. reminder.subject.'
            }
          />
          <div className="flex flex-col gap-2">
            {form.checks.map((row, index) => (
              <div key={`chk-${index}`} className="flex items-center gap-2">
                {!crew && (
                  <select
                    aria-label="Check against"
                    className={SELECT}
                    value={row.target}
                    onChange={(event) => setRow('checks', index, { target: event.target.value })}
                  >
                    <option value="">Final output</option>
                    {nodes.map((candidate) => (
                      <option key={candidate.id} value={candidate.id}>
                        Step {candidate.id}
                      </option>
                    ))}
                  </select>
                )}
                <Input
                  aria-label="Path"
                  className="w-40 font-mono text-xs"
                  placeholder="path (optional)"
                  value={row.path}
                  onChange={(event) => setRow('checks', index, { path: event.target.value })}
                />
                <select
                  aria-label="Check"
                  className={SELECT}
                  value={row.type}
                  onChange={(event) =>
                    setRow('checks', index, { type: event.target.value as EditableCheck })
                  }
                >
                  {EDITABLE_CHECKS.map((type) => (
                    <option key={type} value={type}>
                      {CHECK_LABEL[type]}
                    </option>
                  ))}
                </select>
                <Input
                  aria-label="Expected value"
                  className="flex-1 font-mono text-xs"
                  placeholder="expected value"
                  value={row.value}
                  onChange={(event) => setRow('checks', index, { value: event.target.value })}
                />
                <RemoveButton label="Remove check" onClick={() => removeRow('checks', index)} />
              </div>
            ))}
            {form.otherChecks.length > 0 && (
              <div className="text-xs text-ink-3">
                <p>Also checked, kept as they are:</p>
                <ul className="ml-4 list-disc">
                  {form.otherChecks.map((check, index) => (
                    <li key={index}>
                      {typeof check.step === 'string' ? `Step ${check.step}: ` : ''}
                      {assertionClause(check)}
                    </li>
                  ))}
                </ul>
              </div>
            )}
            <div>
              <AddButton
                label="Check"
                onClick={() =>
                  update({
                    checks: [...form.checks, { target: '', type: 'equals', path: '', value: '' }],
                  })
                }
              />
            </div>
          </div>
        </section>

        {!crew && (
          <section>
            <SectionHead
              title="Stubs"
              detail="Steps that don't run in this test and return this output instead — for paid or external calls."
            />
            {/* A case saved from a run pins every step; Evals
                replays only the pins on steps that send, so say what it tests. */}
            {form.stubs.some((stub) => stub.recorded) && flow.isSuccess && manifestMap.size > 0 && (
              <p className="mb-3 text-xs text-ink-2" data-testid="evals-coverage">
                {(() => {
                  const { tested, total } = evalsCoverage(form.stubs, nodes, manifestMap);
                  return `In Evals this case tests ${tested} of ${total} steps. Pins on steps that send something replay there; the other steps run, unless you keep their pin in Evals.`;
                })()}
              </p>
            )}
            <div className="flex flex-col gap-3">
              {form.stubs.map((stub, index) => (
                <div key={`stub-${index}`} className="flex flex-col gap-1.5">
                  <div className="flex items-center gap-2">
                    <select
                      aria-label="Stubbed step"
                      className={SELECT}
                      value={stub.step}
                      onChange={(event) => setRow('stubs', index, { step: event.target.value })}
                    >
                      <option value="">Step…</option>
                      {nodes.map((candidate) => (
                        <option key={candidate.id} value={candidate.id}>
                          {candidate.id}
                        </option>
                      ))}
                      {stub.step && !nodeById(stub.step) && (
                        <option value={stub.step}>{gone(stub.step) ? `${stub.step} (gone)` : stub.step}</option>
                      )}
                    </select>
                    <Input
                      aria-label="Port"
                      className="w-28 font-mono text-xs"
                      value={stub.port}
                      onChange={(event) => setRow('stubs', index, { port: event.target.value })}
                    />
                    <RemoveButton label="Remove stub" onClick={() => removeRow('stubs', index)} />
                  </div>
                  {stubIssue(stub.step) && (
                    <p className="text-xs text-danger-ink">{issueText(stubIssue(stub.step)?.message ?? '')}</p>
                  )}
                  {stub.recorded && stub.replay === false && (
                    <p className="text-xs text-ink-3">
                      Unpinned: this step runs in every test. Its recorded output is kept to compare and to pin again.
                    </p>
                  )}
                  {stub.recorded &&
                    stub.replay !== false &&
                    !replaysInEvals({ ...stub, inEvals: false }, nodeById(stub.step), manifestOf(stub.step)) && (
                      <Checkbox
                        checked={Boolean(stub.inEvals)}
                        onChange={(event) => setRow('stubs', index, { inEvals: event.target.checked })}
                        label="Keep in Evals"
                        description="Evals runs this step by default, to test it. Keep the pin to replay its output there too."
                        data-testid="keep-in-evals"
                      />
                    )}
                  <Textarea
                    aria-label={`Output of ${stub.step || 'stub'} (JSON)`}
                    rows={4}
                    className="font-mono text-xs"
                    value={stub.items}
                    onChange={(event) => setRow('stubs', index, { items: event.target.value })}
                  />
                </div>
              ))}
              <div>
                <AddButton
                  label="Stub"
                  onClick={() => update({ stubs: [...form.stubs, { step: '', port: 'main', items: '{}' }] })}
                />
              </div>
            </div>
          </section>
        )}
      </div>
    </Modal>
  );
}

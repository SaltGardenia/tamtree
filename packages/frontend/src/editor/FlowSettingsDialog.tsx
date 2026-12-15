/**
 * Flow-level settings plus type conversion & guided composition
 * (crew-canvas). It holds:
 *   - the error-handler choice: which pipeline to run — with the error details —
 *     when a run of this flow fails (the handler starts with an Error Trigger);
 *   - an escape from a wrong pipeline-vs-crew choice: a **trivial** switch
 *     when the flow is still starter-shaped, or **guided composition** (build a
 *     new flow that runs this one as a part) when it carries real work.
 *
 * The conversion props are optional so the plain settings dialog (and its test)
 * work without them; the flow editor passes them to light up the section.
 */

import { useQuery } from '@tanstack/react-query';
import { useState } from 'react';

import { Button, Input, Label, Modal, fieldClass } from '../components/ui';
import { listFlows } from '../lib/api/flows';
import { oppositeKind, type ConversionEligibility } from './conversion';
// The name rule lives with the other mirrors of the server's flow checks.
import { VARIABLE_NAME, VARIABLE_TYPES } from './flow-lint';
import type { FlowSettings, VariableSpec } from './types';

type FlowKind = 'pipeline' | 'crew';

const KIND_LABEL: Record<FlowKind, string> = {
  pipeline: 'step-by-step pipeline',
  crew: 'AI crew',
};

export interface FlowConversion {
  flowType: FlowKind;
  eligibility: ConversionEligibility;
  /** Composition needs this flow published so the child can resolve it. */
  published: boolean;
  pending: boolean;
  /** Trivial switch to the opposite starter (only when `eligibility` trivial). */
  onChangeType: () => void;
  /** Build a new flow that runs this one as a part (only when `compose_only`). */
  onCompose: () => void;
}

export function FlowSettingsDialog({
  flowId,
  settings,
  variables,
  onClose,
  onSave,
  conversion,
}: {
  flowId: string;
  settings: FlowSettings | undefined;
  /** `$vars` declarations; undefined for a draft saved before variables existed. */
  variables?: VariableSpec[];
  onClose: () => void;
  onSave: (settings: FlowSettings, variables: VariableSpec[]) => void;
  conversion?: FlowConversion;
}) {
  const [errorFlowId, setErrorFlowId] = useState(settings?.error_flow_id ?? '');
  const [rows, setRows] = useState<VariableSpec[]>(variables ?? []);
  const flows = useQuery({ queryKey: ['flows'], queryFn: () => listFlows() });
  const handlers = (flows.data?.items ?? []).filter(
    (flow) => flow.flow_type === 'pipeline' && flow.id !== flowId,
  );
  const problems = rows.map((row, index) => variableProblem(row, rows, index));
  const canSave = problems.every((problem) => problem === null);

  return (
    <Modal
      isOpen
      onClose={onClose}
      title="Flow settings"
      description="What should happen around a run of this flow."
      maxWidth={480}
      footer={
        <>
          <Button variant="ghost" size="sm" onClick={onClose}>
            Cancel
          </Button>
          <Button
            size="sm"
            disabled={!canSave}
            onClick={() => onSave({ error_flow_id: errorFlowId || null }, rows)}
          >
            Save
          </Button>
        </>
      }
    >
      <div className="space-y-5">
        <div>
          <Label htmlFor="error-flow" className="mb-1.5 block">
            If this flow fails
          </Label>
          <select
            id="error-flow"
            className={fieldClass}
            value={errorFlowId}
            onChange={(event) => setErrorFlowId(event.target.value)}
          >
            <option value="">Do nothing</option>
            {handlers.map((flow) => (
              <option key={flow.id} value={flow.id}>
                {flow.name}
              </option>
            ))}
          </select>
          <p className="mt-1 text-sm text-ink-3">
            The chosen flow runs with the error details whenever a run of this flow fails. Add an
            Error Trigger node to it so it can read them.
          </p>
        </div>

        <VariablesSection rows={rows} problems={problems} onChange={setRows} />

        {conversion && <ConversionSection conversion={conversion} />}
      </div>
    </Modal>
  );
}

export function variableProblem(
  row: VariableSpec,
  rows: readonly VariableSpec[],
  index: number,
): string | null {
  if (!row.name.trim()) return 'Name this variable';
  if (!VARIABLE_NAME.test(row.name))
    return 'Letters, numbers and underscores only, not starting with a number';
  if (rows.some((other, i) => i !== index && other.name === row.name))
    return 'Another variable already has this name';
  return null;
}

function VariablesSection({
  rows,
  problems,
  onChange,
}: {
  rows: VariableSpec[];
  problems: (string | null)[];
  onChange: (rows: VariableSpec[]) => void;
}) {
  const update = (index: number, patch: Partial<VariableSpec>) =>
    onChange(rows.map((row, i) => (i === index ? { ...row, ...patch } : row)));

  return (
    <div className="border-t border-line pt-4">
      <p className="mb-1 text-sm font-semibold text-ink-2">Variables</p>
      <p className="mb-2.5 text-sm text-ink-3">
        Values a run carries between steps. A <strong>Set Variable</strong> step updates one; any
        step reads it with <code>{"{{ $vars['name'] }}"}</code>. They last for one run.
      </p>

      {rows.length === 0 && (
        <p className="mb-2.5 text-sm text-ink-3">This flow has no variables yet.</p>
      )}

      <div className="space-y-2">
        {rows.map((row, index) => (
          <div key={index} className="rounded border border-line bg-surface-2 p-2.5">
            <div className="flex gap-2">
              <Input
                aria-label={`Variable ${index + 1} name`}
                placeholder="draft_ready"
                value={row.name}
                onChange={(event) => update(index, { name: event.target.value })}
              />
              <select
                aria-label={`Variable ${index + 1} type`}
                className={fieldClass}
                style={{ maxWidth: 120 }}
                value={row.type}
                onChange={(event) =>
                  update(index, { type: event.target.value as VariableSpec['type'] })
                }
              >
                {VARIABLE_TYPES.map((type) => (
                  <option key={type} value={type}>
                    {type}
                  </option>
                ))}
              </select>
              <Button
                variant="ghost"
                size="sm"
                aria-label={`Remove variable ${index + 1}`}
                onClick={() => onChange(rows.filter((_, i) => i !== index))}
              >
                Remove
              </Button>
            </div>
            <Input
              aria-label={`Variable ${index + 1} starting value`}
              className="mt-2"
              placeholder="Starting value (optional)"
              value={startingValueText(row.default)}
              onChange={(event) =>
                update(index, { default: parseStartingValue(event.target.value, row.type) })
              }
            />
            {problems[index] && (
              <p className="mt-1 text-sm text-warn-ink">{problems[index]}</p>
            )}
          </div>
        ))}
      </div>

      <Button
        variant="secondary"
        size="sm"
        className="mt-2.5"
        onClick={() => onChange([...rows, { name: '', type: 'string', default: null }])}
      >
        Add variable
      </Button>
    </div>
  );
}

/** The starting value as text for the input. A `json` variable shows its JSON
 *  so an object or a list can be typed at all; everything else shows plainly. */
function startingValueText(value: unknown): string {
  if (value === null || value === undefined) return '';
  return typeof value === 'string' ? value : JSON.stringify(value);
}

/** Text back to a stored default, in the shape the declared type promises. The
 *  engine checks this too (a mismatch is a save-time error), so parsing here is
 *  what stops an author being told off for typing `3` into a number. */
function parseStartingValue(text: string, type: VariableSpec['type']): unknown {
  if (!text.trim()) return null; // empty means unset, which reads as nothing
  if (type === 'string') return text;
  if (type === 'number') {
    const parsed = Number(text);
    return Number.isFinite(parsed) ? parsed : text; // let the engine name the problem
  }
  if (type === 'boolean') return text.trim().toLowerCase() === 'true';
  try {
    return JSON.parse(text) as unknown;
  } catch {
    return text; // mid-edit JSON: keep the keystrokes, fail at save if still broken
  }
}

const article = (noun: string) => (/^[aeiou]/i.test(noun) ? 'an' : 'a');

function ConversionSection({ conversion }: { conversion: FlowConversion }) {
  const { flowType, eligibility, published, pending, onChangeType, onCompose } = conversion;
  const otherType = oppositeKind(flowType);

  return (
    <div className="border-t border-line pt-4">
      <p className="mb-1.5 text-sm font-semibold text-ink-2">Type</p>

      {eligibility === 'trivial' ? (
        <div className="rounded border border-line bg-surface-2 p-3">
          <p className="text-sm leading-snug text-ink-2">
            This {KIND_LABEL[flowType]} is still empty. You can switch it to{' '}
            {article(KIND_LABEL[otherType])} {KIND_LABEL[otherType]} and start fresh on the canvas.
          </p>
          <Button
            variant="secondary"
            size="sm"
            className="mt-2.5"
            disabled={pending}
            onClick={onChangeType}
          >
            {pending ? 'Switching…' : `Change to ${KIND_LABEL[otherType]}`}
          </Button>
        </div>
      ) : flowType === 'crew' ? (
        <ComposeCard
          title="Use this crew from a pipeline"
          blurb="Create a new pipeline that runs this crew as one step. This crew stays exactly as it is."
          published={published}
          publishNote="Publish this crew first so the new pipeline can run it."
          buttonLabel="Create pipeline"
          pending={pending}
          onCompose={onCompose}
        />
      ) : (
        <ComposeCard
          title="Use this pipeline from a crew"
          blurb="Create a new crew whose lead can run this pipeline as a tool. This pipeline stays exactly as it is."
          published={published}
          publishNote="Publish this pipeline first so the crew can run it."
          buttonLabel="Create crew"
          pending={pending}
          onCompose={onCompose}
        />
      )}
    </div>
  );
}

function ComposeCard({
  title,
  blurb,
  published,
  publishNote,
  buttonLabel,
  pending,
  onCompose,
}: {
  title: string;
  blurb: string;
  published: boolean;
  publishNote: string;
  buttonLabel: string;
  pending: boolean;
  onCompose: () => void;
}) {
  return (
    <div className="rounded border border-line bg-surface-2 p-3">
      <p className="text-sm font-semibold text-ink">{title}</p>
      <p className="mt-1 text-sm leading-snug text-ink-3">{blurb}</p>
      {!published && <p className="mt-1.5 text-sm text-warn-ink">{publishNote}</p>}
      <Button
        variant="secondary"
        size="sm"
        className="mt-2.5"
        disabled={pending || !published}
        onClick={onCompose}
      >
        {pending ? 'Creating…' : buttonLabel}
      </Button>
    </div>
  );
}

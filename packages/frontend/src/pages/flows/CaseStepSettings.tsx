/**
 * A test case's step settings, one card per step.
 *
 * A step either **uses the workflow's** settings (the case keeps nothing for
 * it, so it follows every later edit) or **keeps its own** — some or all of
 * its settings, frozen at the values the case holds. Each kept setting shows
 * the workflow's value now beside it (and, for a case saved from a run, what
 * that run ran with), and can be handed back to the workflow one by one.
 */

import { X } from 'lucide-react';
import { useState } from 'react';

import { Button, Input } from '../../components/ui';
import { issueText } from '../../components/evals/CaseIssuesNotice';
import type { NodeInstance, NodeManifest } from '../../editor/types';
import type { CaseIssue } from '../../lib/api/evals';
import { type CaseForm, effectiveParams, keepStepNow, valueText } from './flow-case-form';

const SELECT = 'rounded border border-line-2 bg-surface px-2 py-1.5 text-sm';

type Rows = CaseForm['overrides'];

export interface CaseStepSettingsProps {
  rows: Rows;
  onChange: (rows: Rows) => void;
  /** The draft's steps: what the case runs against. */
  nodes: NodeInstance[];
  manifests: NodeManifest[];
  /** The steps of the run the case was saved from, when it is still stored. */
  ranNodes?: NodeInstance[];
  /** Issues not yet fixed in the form, to mark on their card or row. */
  issues: CaseIssue[];
  /** Whether the draft has loaded (so a missing step reads as gone). */
  loaded: boolean;
}

export function CaseStepSettings({
  rows,
  onChange,
  nodes,
  manifests,
  ranNodes,
  issues,
  loaded,
}: CaseStepSettingsProps) {
  const nodeById = (id: string) => nodes.find((node) => node.id === id);
  const manifestOf = (node?: NodeInstance) => manifests.find((m) => m.name === node?.type);
  const nowOf = (node?: NodeInstance) =>
    node ? effectiveParams(node.params, manifestOf(node)?.params) : {};
  // A step picked from "Keep a step's own settings…" whose settings are all
  // unset keeps no rows yet; it still gets its card, to pick settings from.
  const [opened, setOpened] = useState<string[]>([]);
  const kept = [...new Set(rows.map((row) => row.step).filter(Boolean))];
  const steps = [...kept, ...opened.filter((step) => !kept.includes(step) && nodeById(step))];
  const hasSettings = (node: NodeInstance) =>
    (manifestOf(node)?.params ?? []).length > 0 || Object.keys(nowOf(node)).length > 0;
  const free = nodes.filter((node) => !steps.includes(node.id) && hasSettings(node));
  const unsettable = nodes.filter((node) => !steps.includes(node.id) && !hasSettings(node));

  const set = (index: number, value: string) =>
    onChange(rows.map((row, i) => (i === index ? { ...row, value } : row)));
  const drop = (index: number) => onChange(rows.filter((_, i) => i !== index));
  const keepNow = (step: string) => onChange(keepStepNow(rows, step, nowOf(nodeById(step))));
  const follow = (step: string) => {
    setOpened((current) => current.filter((candidate) => candidate !== step));
    onChange(rows.filter((row) => row.step !== step));
  };
  const open = (step: string) => {
    setOpened((current) => (current.includes(step) ? current : [...current, step]));
    keepNow(step);
  };

  return (
    <div className="flex flex-col gap-3" data-testid="case-step-settings">
      <div className="flex flex-wrap items-center gap-2">
        <p className="mr-auto text-xs text-ink-3">
          {kept.length === 0
            ? 'Every step uses the workflow’s settings, whatever they are when the test runs.'
            : `${kept.length} of ${nodes.length || kept.length} steps keep their own settings; the rest use the workflow’s.`}
        </p>
        <Button
          variant="ghost"
          size="sm"
          disabled={nodes.length === 0}
          onClick={() =>
            onChange(nodes.reduce<Rows>((acc, node) => keepStepNow(acc, node.id, nowOf(node)), rows))
          }
        >
          Keep every step’s current settings
        </Button>
        <Button
          variant="ghost"
          size="sm"
          disabled={steps.length === 0}
          onClick={() => {
            setOpened([]);
            onChange([]);
          }}
        >
          Follow the workflow for everything
        </Button>
      </div>

      {steps.map((step) => {
        const node = nodeById(step);
        const manifest = manifestOf(node);
        const now = nowOf(node);
        const ran = ranNodes?.find((candidate) => candidate.id === step);
        const ranParams = ran ? effectiveParams(ran.params, manifests.find((m) => m.name === ran.type)?.params) : null;
        const declared = manifest?.params ?? [];
        const keptRows = rows.map((row, index) => ({ row, index })).filter(({ row }) => row.step === step);
        const addable = declared.filter((param) => !keptRows.some(({ row }) => row.param === param.name));
        const stepIssues = issues.filter((issue) => issue.step === step && !issue.setting);
        return (
          <div
            key={step}
            className={`flex flex-col gap-2 rounded border px-3 py-2.5 ${
              stepIssues.length > 0 ? 'border-danger' : 'border-line-2'
            }`}
            data-testid={`case-step-${step}`}
          >
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-sm font-semibold text-ink">
                Step <code className="font-mono">{step}</code>
              </span>
              <span className="text-xs text-ink-3">
                {node ? (manifest?.display_name ?? node.type) : loaded ? 'no longer in the workflow' : ''}
              </span>
              <span className="mr-auto text-xs text-ink-3">
                {keptRows.length === 0
                  ? '· keeps nothing yet'
                  : `· keeps ${keptRows.length} setting${keptRows.length === 1 ? '' : 's'}`}
              </span>
              {node && (
                <Button variant="ghost" size="sm" onClick={() => keepNow(step)}>
                  Replace with the workflow’s now
                </Button>
              )}
              <Button variant="ghost" size="sm" onClick={() => follow(step)}>
                Use the workflow’s settings
              </Button>
            </div>
            {stepIssues.map((issue, i) => (
              <p key={i} className="text-xs text-danger-ink">
                {issueText(issue.message)}
              </p>
            ))}
            {keptRows.map(({ row, index }) => {
              const param = declared.find((p) => p.name === row.param);
              const issue = issues.find((candidate) => candidate.step === step && candidate.setting === row.param);
              const workflowValue = row.param in now ? valueText(now[row.param]) : null;
              const ranValue = ranParams && row.param in ranParams ? valueText(ranParams[row.param]) : null;
              return (
                <div key={`${row.param}-${index}`} className="flex flex-col gap-0.5">
                  <div className="flex items-center gap-2">
                    <span className="w-40 shrink-0 truncate text-xs text-ink-2" title={row.param}>
                      {param?.label ?? row.param}
                    </span>
                    <Input
                      aria-label={`Value of ${step}.${row.param}`}
                      className={`flex-1 font-mono text-xs ${issue ? 'border-danger' : ''}`}
                      value={row.value}
                      onChange={(event) => set(index, event.target.value)}
                    />
                    <button
                      type="button"
                      aria-label={`Use the workflow’s value for ${step}.${row.param}`}
                      title="Use the workflow’s value"
                      onClick={() => drop(index)}
                      className="rounded-btn p-1.5 text-ink-3 hover:bg-hover hover:text-ink"
                    >
                      <X size={14} aria-hidden />
                    </button>
                  </div>
                  <p className="pl-[10.5rem] text-xs text-ink-3">
                    {workflowValue === null
                      ? 'The workflow doesn’t set this now.'
                      : workflowValue === row.value
                        ? 'Same as the workflow now.'
                        : <>Workflow now: <code className="font-mono">{workflowValue}</code></>}
                    {ranValue !== null && ranValue !== row.value && (
                      <> · The run used <code className="font-mono">{ranValue}</code></>
                    )}
                  </p>
                  {issue && <p className="pl-[10.5rem] text-xs text-danger-ink">{issueText(issue.message)}</p>}
                </div>
              );
            })}
            {addable.length > 0 && (
              <select
                aria-label={`Keep another setting of ${step}`}
                className={`${SELECT} self-start`}
                value=""
                onChange={(event) => {
                  const name = event.target.value;
                  if (!name) return;
                  onChange([...rows, { step, param: name, value: valueText(now[name] ?? '') }]);
                }}
              >
                <option value="">Keep another setting…</option>
                {addable.map((p) => (
                  <option key={p.name} value={p.name}>
                    {p.label}
                  </option>
                ))}
              </select>
            )}
          </div>
        );
      })}

      {(free.length > 0 || unsettable.length > 0) && (
        <select
          aria-label="Keep a step’s settings"
          className={`${SELECT} self-start`}
          value=""
          onChange={(event) => {
            if (event.target.value) open(event.target.value);
          }}
        >
          <option value="">Keep a step’s own settings…</option>
          {free.map((node) => (
            <option key={node.id} value={node.id}>
              {node.id}
            </option>
          ))}
          {unsettable.map((node) => (
            <option key={node.id} value={node.id} disabled>
              {node.id} — no settings
            </option>
          ))}
        </select>
      )}
    </div>
  );
}

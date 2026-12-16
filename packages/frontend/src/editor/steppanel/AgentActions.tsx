/**
 * The agent on the bench.
 *
 * - **Make the output look like this**: say (or edit into shape) the output
 *   you want; the model proposes params, and the proposal is **run against the
 *   flow's cases before it is shown** — each as an ephemeral Test step with the
 *   proposed config — with the config Δ beside the results. Accept puts the
 *   config on the step as one undo entry.
 * - **Explain**: what the step did, or why it failed, from the attempt's input,
 *   what it sent and what came back.
 */
import { useMutation, useQuery } from '@tanstack/react-query';
import { Sparkles } from 'lucide-react';
import { useState } from 'react';

import { Button, Menu, MenuContent, MenuItem, MenuTrigger, Modal, Textarea } from '../../components/ui';
import { flowSuitesKey, getFlowSuites } from '../../lib/api/evals';
import {
  type StepTestResult,
  explainStep,
  proposeStepChange,
  testStep,
} from '../../lib/api/flows';
import { describeLine, diffValues } from './attempt-diff';

/** Cases a proposal is tried on before it is shown. */
const MAX_TRIAL_CASES = 5;

interface Trial {
  label: string;
  result: StepTestResult | null;
  error?: string;
}

export interface AgentActionsProps {
  flowId: string;
  nodeId: string;
  params: Record<string, unknown>;
  inputItems: Array<Record<string, unknown>>;
  output: unknown;
  sent: Record<string, unknown> | null;
  error: string | null;
  getDefinition?: () => unknown;
  onAccept?: (params: Record<string, unknown>) => void;
}

/** The draft with this step's params replaced, for trying a proposal. */
export function withParams(definition: unknown, nodeId: string, params: Record<string, unknown>) {
  if (!definition || typeof definition !== 'object') return definition;
  const draft = definition as { nodes?: Array<{ id: string; params: Record<string, unknown> }> };
  return {
    ...draft,
    nodes: (draft.nodes ?? []).map((node) => (node.id === nodeId ? { ...node, params } : node)),
  };
}

export function AgentActions({
  flowId,
  nodeId,
  params,
  inputItems,
  output,
  sent,
  error,
  getDefinition,
  onAccept,
}: AgentActionsProps) {
  const suites = useQuery({ queryKey: flowSuitesKey(flowId), queryFn: () => getFlowSuites(flowId) });
  const [asking, setAsking] = useState(false);
  const [target, setTarget] = useState('');
  const [instruction, setInstruction] = useState('');
  const [proposal, setProposal] = useState<{ params: Record<string, unknown>; summary: string } | null>(
    null,
  );
  const [trials, setTrials] = useState<Trial[]>([]);
  const [explanation, setExplanation] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);

  const propose = useMutation({
    mutationFn: async () => {
      let wanted: unknown = target;
      try {
        wanted = JSON.parse(target);
      } catch {
        // prose is fine too
      }
      const next = await proposeStepChange(flowId, nodeId, {
        target_output: wanted,
        instruction,
        params,
        input_sample: inputItems.slice(0, 3),
        current_output: output,
      });
      // Run it before showing it: on the flow's own cases, else on the data
      // the bench is using now.
      const definition = withParams(getDefinition?.(), nodeId, next.params);
      const cases = (suites.data?.own?.cases ?? []).slice(0, MAX_TRIAL_CASES);
      const runs = cases.length
        ? cases.map((testCase) => ({ label: testCase.name || 'case', source: { case_id: testCase.id } }))
        : [{ label: 'current data', source: undefined }];
      const results = await Promise.all(
        runs.map(async (run): Promise<Trial> => {
          try {
            return {
              label: run.label,
              result: await testStep(flowId, nodeId, {
                definition,
                mode: 'dry_run',
                ...(run.source ? { source: run.source } : {}),
                ...(run.source ? {} : inputItems.length ? { inputs: { main: inputItems } } : {}),
              }),
            };
          } catch (failure) {
            return {
              label: run.label,
              result: null,
              error: failure instanceof Error ? failure.message : 'could not run',
            };
          }
        }),
      );
      return { next, results };
    },
    onSuccess: ({ next, results }) => {
      setProblem(null);
      setProposal(next);
      setTrials(results);
    },
    onError: (failure: unknown) =>
      setProblem(failure instanceof Error ? failure.message : 'The proposal failed'),
  });

  const explain = useMutation({
    mutationFn: () =>
      explainStep(flowId, nodeId, {
        params,
        input_sample: inputItems.slice(0, 3),
        sent,
        output,
        error,
      }),
    onSuccess: (result) => setExplanation(result.explanation),
    onError: (failure: unknown) =>
      setProblem(failure instanceof Error ? failure.message : 'Could not explain the step'),
  });

  const close = () => {
    setAsking(false);
    setProposal(null);
    setTrials([]);
  };

  return (
    <>
      <Menu>
        <MenuTrigger asChild>
          {/* The Composer's violet: everything a model does for you is that colour. */}
          <Button size="sm" variant="ghost" data-testid="ask-ai" title="Ask AI" className="text-compose-ink hover:bg-compose-soft">
            <Sparkles className="h-4 w-4" aria-hidden />
            {/* A narrow Output pane keeps the sparkle and drops the words. */}
            <span className="@max-[360px]/actions:sr-only">Ask AI</span>
          </Button>
        </MenuTrigger>
        <MenuContent align="end">
          <MenuItem
            onSelect={() => {
              setTarget(JSON.stringify(output ?? {}, null, 2));
              setAsking(true);
            }}
          >
            Make the output look like this…
          </MenuItem>
          <MenuItem onSelect={() => explain.mutate()} disabled={explain.isPending}>
            {error ? 'Explain this failure' : 'Explain this step'}
          </MenuItem>
        </MenuContent>
      </Menu>
      {explanation && (
        <div className="rounded border border-line-2 bg-surface-2 p-2 text-xs text-ink" data-testid="explanation">
          {explanation}
          <button type="button" className="ml-2 text-ink-3 underline" onClick={() => setExplanation(null)}>
            Dismiss
          </button>
        </div>
      )}
      {problem && !asking && <p className="text-xs text-danger-ink">{problem}</p>}
      <Modal
        isOpen={asking}
        onClose={close}
        title="Make the output look like this"
        description="Edit the output into the shape you want, or describe it. The proposal is tested on this flow's cases before you see it."
        maxWidth={720}
        footer={
          <div className="flex justify-end gap-2">
            <Button variant="ghost" onClick={close}>
              Cancel
            </Button>
            {proposal ? (
              <Button
                onClick={() => {
                  onAccept?.(proposal.params);
                  close();
                }}
                disabled={!onAccept}
                data-testid="accept-proposal"
              >
                Accept
              </Button>
            ) : (
              <Button onClick={() => propose.mutate()} disabled={propose.isPending} data-testid="propose">
                {propose.isPending ? 'Proposing and testing…' : 'Propose'}
              </Button>
            )}
          </div>
        }
      >
        <div className="flex flex-col gap-3">
          <Textarea
            aria-label="Wanted output"
            rows={8}
            className="font-mono text-xs"
            value={target}
            onChange={(event) => setTarget(event.target.value)}
          />
          <Textarea
            aria-label="Anything else"
            rows={2}
            placeholder="Anything else, e.g. format the date as 15 Jan 2026"
            value={instruction}
            onChange={(event) => setInstruction(event.target.value)}
          />
          {problem && <p className="text-sm text-danger-ink">{problem}</p>}
          {proposal && (
            <div className="flex flex-col gap-2 text-xs" data-testid="proposal">
              {proposal.summary && <p className="text-sm text-ink">{proposal.summary}</p>}
              <ul className="font-mono">
                {diffValues(params, proposal.params).map((line) => (
                  <li key={line.path}>{describeLine(line)}</li>
                ))}
              </ul>
              <ul className="flex flex-col gap-1" data-testid="proposal-trials">
                {trials.map((trial) => (
                  <li key={trial.label}>
                    {trial.result?.status === 'succeeded' ? '✓' : '✗'} {trial.label}
                    {trial.error ? ` — ${trial.error}` : ''}
                    {trial.result?.error ? ` — ${trial.result.error}` : ''}
                    {trial.result?.status === 'succeeded' && (
                      <span className="text-ink-3">
                        {' '}
                        → {JSON.stringify(Object.values(trial.result.ports)[0]?.[0]?.json ?? null).slice(0, 120)}
                      </span>
                    )}
                  </li>
                ))}
              </ul>
            </div>
          )}
        </div>
      </Modal>
    </>
  );
}

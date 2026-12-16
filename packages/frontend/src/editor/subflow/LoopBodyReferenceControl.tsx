/**
 * Child-pipeline param: pick the published pipeline flow a step runs, instead
 * of pasting its flow id. Two params use it — the Loop node's body (once per
 * pass) and Run Sub-workflow's `flow_id` (once) — because both name the same
 * thing: a published pipeline starting with a Sub-workflow Trigger. The type
 * keeps its `loop_body_reference` spelling; renaming it would be a breaking
 * `ParamType` change for every plugin manifest, for a picker that is already
 * the right one.
 *
 * Mirrors `CrewReferenceControl` (same shape of picker, same "list unpublished
 * and say why" reasoning) but offers only *sub-workflows*: pipeline flows whose
 * definition carries a Sub-workflow Trigger (`has_subworkflow_trigger`, computed
 * server-side from the published definition). A crew, or a pipeline with no such
 * trigger, is not a thing this param can point at — the engine refuses it when
 * the step runs, so the picker refuses it while the author is still editing.
 */

import { useQuery } from '@tanstack/react-query';

import { listFlows, type StudioFlowSummary } from '../../lib/api/flows';
import { cn } from '../../lib/ui/utils';
import { OpenChildLink } from './drill-in';
import { CONTROL_CLASS } from '../params/controls';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '../../components/ui';

/** A pipeline whose *published* definition starts with a Sub-workflow Trigger
 *  is a sub-workflow; anything else is an ordinary flow that happens to exist.
 *  Only sub-workflows belong in this picker at all — see `isRunnableLoopBody`
 *  for the second half (publishing), which is a state a sub-workflow passes
 *  through rather than a different kind of flow. */
export function isSubworkflow(flow: StudioFlowSummary): boolean {
  return flow.flow_type === 'pipeline' && flow.has_subworkflow_trigger;
}

/** The runtime resolves `flow_id` against published pipelines only, same as
 *  `resolve_published` for crews, and then refuses a child with no Sub-workflow
 *  Trigger (`stage_loop_iteration`) — this is exactly what the loop can run. */
export function isRunnableLoopBody(flow: StudioFlowSummary): boolean {
  return isSubworkflow(flow) && flow.published_version > 0;
}

export function LoopBodyReferenceControl({
  value,
  onChange,
  label = 'Loop body',
}: {
  value: unknown;
  onChange: (value: unknown) => void;
  label?: string;
}) {
  // Same `['flows']` key `CrewReferenceControl` already uses, so this adds no fetch.
  const flows = useQuery({ queryKey: ['flows'], queryFn: () => listFlows() });
  const all = flows.data?.items ?? [];
  /* Only sub-workflows are offered. Listing every pipeline was the bug behind
     "flow … has no Sub-workflow Trigger, so it cannot run as a loop body": a
     flow with no such trigger is not a body that needs publishing, it is a
     different kind of flow, and no state it can reach makes it selectable
     here. Unpublished sub-workflows *are* still listed (disabled, with the
     reason) — publishing is one click inside the same object. */
  const candidates = all.filter(isSubworkflow);
  const runnable = candidates.filter(isRunnableLoopBody);
  const selectedId = value == null ? '' : String(value);
  const selected = all.find((flow) => flow.id === selectedId);
  /* A stored id whose flow is gone: keep it and say so, same as the crew
     picker — clearing it silently would destroy the author's only record of
     what this step pointed at. */
  const dangling = selectedId !== '' && !flows.isPending && selected === undefined;
  /* Stored before this filter existed, or the trigger was deleted since: the
     flow is real but no longer a sub-workflow. Same reasoning as `dangling` —
     show it (disabled, so it can only be replaced) rather than blank the
     field and lose what the step pointed at. */
  const ineligible = selected !== undefined && !isSubworkflow(selected);
  const options = ineligible && selected ? [...candidates, selected] : candidates;

  return (
    <div className="flex flex-col gap-2">
      <Select value={selectedId || undefined} onValueChange={onChange}>
        <SelectTrigger aria-label={label}>
          <SelectValue placeholder="Choose a flow" />
        </SelectTrigger>
        <SelectContent>
          {options.map((flow) => (
            <SelectItem key={flow.id} value={flow.id} disabled={!isRunnableLoopBody(flow)}>
              {isRunnableLoopBody(flow)
                ? flow.name
                : isSubworkflow(flow)
                  ? `${flow.name} — publish first`
                  : `${flow.name} — not a sub-workflow`}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
      {selected && (
        <p className="text-xs text-ink-3">
          {selected.name} · <span className="font-mono">{selected.id}</span>
        </p>
      )}
      {dangling && (
        <p className="text-xs text-danger-ink">
          This step points at a flow that no longer exists ({selectedId}). Pick another.
        </p>
      )}
      {ineligible && (
        <p className="text-xs text-danger-ink">
          This flow has no Sub-workflow Trigger, so it cannot run here. Add one to it, or pick
          another flow.
        </p>
      )}
      {!flows.isPending && runnable.length === 0 && (
        <p className="text-xs text-ink-2">
          Publish a pipeline flow starting with a Sub-workflow Trigger to use it here.
        </p>
      )}
      {selectedId && !dangling && (
        <OpenChildLink
          childFlowId={selectedId}
          className={cn(CONTROL_CLASS, 'text-left text-brand hover:bg-surface-2')}
          label="Open this flow →"
        />
      )}
    </div>
  );
}

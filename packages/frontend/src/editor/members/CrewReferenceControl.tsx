/**
 * Crew-reference param: pick a published crew for the Crew step,
 * instead of pasting its flow id.
 *
 * The mirror of `AgentReferenceControl`, with one difference that matters: an
 * agent is either published or not there, whereas a crew flow the author is
 * still building is a real, findable thing that simply cannot run yet. So an
 * unpublished crew is listed and disabled with a "publish first" hint rather
 * than hidden — the author learns *why* their crew is not on offer, which a
 * silently short list never tells them.
 *
 * "＋ New crew…" creates one in place, the way the skill and persona
 * pickers do — through the New workflow dialog's own call — and opens it in a
 * new tab, so the pipeline being edited here stays open. The new crew is
 * selected at once; it reads "publish first" until it is, and the `['flows']`
 * query's refetch on window focus picks that up when the author comes back.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';

import { api } from '../../lib/api/api';
import { listFlows, type StudioFlowSummary } from '../../lib/api/flows';
import { createStarterFlow } from '../../pages/flows/FlowsPage';
import type { NodeManifest } from '../types';
import { cn } from '../../lib/ui/utils';
import { OpenChildLink } from '../subflow/drill-in';
import { CONTROL_CLASS } from '../params/controls';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '../../components/ui';

/** The runtime resolves `crew_flow_id` against published crews only
 *  (`resolve_published`), so this is exactly what the step can run. */
export function isRunnableCrew(flow: StudioFlowSummary): boolean {
  return flow.flow_type === 'crew' && flow.published_version > 0;
}

const NEW_CREW = '__new_crew__';

export function CrewReferenceControl({
  value,
  onChange,
  label = 'Crew',
}: {
  value: unknown;
  onChange: (value: unknown) => void;
  label?: string;
}) {
  const queryClient = useQueryClient();
  const flows = useQuery({ queryKey: ['flows'], queryFn: () => listFlows() });
  const manifests = useQuery({
    queryKey: ['node-types'],
    queryFn: () => api<{ items: NodeManifest[] }>('/api/node-types'),
    staleTime: 5 * 60_000,
  });
  // The variable is the tab, opened by the click itself before the request: a
  // `window.open` after an await is no longer a user gesture, and gets
  // blocked as a popup.
  const createCrew = useMutation<StudioFlowSummary, Error, Window | null>({
    mutationFn: () =>
      createStarterFlow({
        kind: 'crew',
        name: 'New crew',
        isDefault: true,
        manifests: new Map(
          (manifests.data?.items ?? []).map((manifest) => [manifest.name, manifest]),
        ),
      }),
    onSuccess: (flow, tab) => {
      void queryClient.invalidateQueries({ queryKey: ['flows'] });
      onChange(flow.id);
      if (tab) tab.location.href = new URL(`/flows/${flow.id}/edit`, window.location.origin).href;
    },
    onError: (_error, tab) => tab?.close(),
  });
  const crews = (flows.data?.items ?? []).filter((flow) => flow.flow_type === 'crew');
  const runnable = crews.filter(isRunnableCrew);
  const selectedId = value == null ? '' : String(value);
  /* A stored id whose crew is gone: keep it and say so. Clearing it silently
     would destroy the author's only record of what this step pointed at, and
     the repair is theirs to make. */
  const selected = crews.find((flow) => flow.id === selectedId);
  const dangling = selectedId !== '' && !flows.isPending && !selected;

  return (
    <div className="flex flex-col gap-2">
      <Select
        value={selectedId || undefined}
        onValueChange={(next) => {
          if (next === NEW_CREW) {
            createCrew.mutate(window.open('', '_blank'));
            return;
          }
          onChange(next);
        }}
      >
        <SelectTrigger aria-label={label}>
          <SelectValue placeholder="Choose a crew" />
        </SelectTrigger>
        <SelectContent>
          {crews.map((flow) => (
            <SelectItem key={flow.id} value={flow.id} disabled={!isRunnableCrew(flow)}>
              {isRunnableCrew(flow) ? flow.name : `${flow.name} — publish first`}
            </SelectItem>
          ))}
          <SelectItem value={NEW_CREW} disabled={createCrew.isPending || manifests.isPending}>
            ＋ New crew…
          </SelectItem>
        </SelectContent>
      </Select>
      {createCrew.isError && (
        <p className="text-xs text-danger-ink">Couldn’t create the crew. Try again.</p>
      )}
      {dangling && (
        <p className="text-xs text-danger-ink">
          This step points at a crew that no longer exists ({selectedId}). Pick another.
        </p>
      )}
      {!flows.isPending && runnable.length === 0 && !selectedId && (
        <p className="text-xs text-ink-2">Publish a crew to use it here.</p>
      )}
      {selected && !isRunnableCrew(selected) && (
        <p className="text-xs text-ink-2">
          Publish {selected.name} to run it here.
        </p>
      )}
      {selected && (
        <OpenChildLink
          childFlowId={selectedId}
          className={cn(CONTROL_CLASS, 'text-left text-brand hover:bg-surface-2')}
          label="Open this crew →"
        />
      )}
    </div>
  );
}

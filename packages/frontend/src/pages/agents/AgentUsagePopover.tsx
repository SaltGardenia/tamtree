/**
 * The header subtitle's usage fact. Deliberately a *different*
 * number from the insights rail's "Used by" widget: this is the active-graph
 * reference count (`GET /api/agents/{id}/usage`), independent of whether any
 * of those workflows have ever run, while the rail widget is run-attributed.
 * A workflow that references this agent but has zero runs shows up
 * here and not there — both are correct, they answer different questions
 * (see `agents_api.py`'s note).
 *
 * "Workflow", not "crew": `_AGENT_ID_REFS` counts any node carrying an
 * `agent_id`, so a pipeline with an Agent step is in this list too.
 *
 * Each workflow also says *how* it uses the agent — "Lead · uses it as
 * is", "Member Researcher · changes Instructions, Tools" — and the header
 * counts the workflows that change it, because those are the ones an edit
 * here reaches only in part.
 */

import { useQuery } from '@tanstack/react-query';
import { Link } from 'react-router';

import { Popover, PopoverContent, PopoverTrigger } from '../../components/ui';
import { overrideSectionList } from '../../editor/params/override-sections';
import { getAgentUsage, type AgentUsageFlow, type AgentUsageReference } from '../../lib/api/agents';

const ROLE_LABEL: Record<AgentUsageReference['role'], string> = {
  lead: 'Lead',
  member: 'Member',
  step: 'Agent step',
};

/** One reference, in words. */
export function referenceLine(ref: AgentUsageReference): string {
  const who = ref.role === 'member' && ref.member_name ? `Member ${ref.member_name}` : ROLE_LABEL[ref.role];
  const changed = ref.overridden ?? [];
  return changed.length ? `${who} · changes ${overrideSectionList(changed)}` : `${who} · uses it as is`;
}

/** Whether a workflow changes the agent anywhere it names it. */
export function flowChangesAgent(flow: AgentUsageFlow): boolean {
  return (flow.references ?? []).some((ref) => (ref.overridden ?? []).length > 0);
}

export function AgentUsagePopover({ agentId }: { agentId: string }) {
  const query = useQuery({
    queryKey: ['agent', agentId, 'usage'],
    queryFn: () => getAgentUsage(agentId),
    enabled: Boolean(agentId),
  });

  if (query.isLoading || !query.data) return null;
  const { items } = query.data;

  if (items.length === 0) {
    return <span>Not used by any workflow yet.</span>;
  }
  const changing = items.filter(flowChangesAgent).length;

  return (
    <Popover>
      <PopoverTrigger className="hover:text-ink hover:underline">
        Used by {items.length} workflow{items.length === 1 ? '' : 's'}
        {changing > 0 ? ` · ${changing} of them change${changing === 1 ? 's' : ''} it` : ''} · edits apply
        everywhere after you save
      </PopoverTrigger>
      <PopoverContent align="start">
        <div className="flex max-h-72 flex-col overflow-y-auto py-1">
          {items.map((flow) => (
            <Link
              key={flow.flow_id}
              to={`/flows/${flow.flow_id}/edit`}
              className="flex flex-col gap-0.5 px-4 py-2 text-sm text-ink hover:bg-hover"
            >
              <span className="flex items-center justify-between gap-2">
                <span className="min-w-0 truncate">{flow.name}</span>
                <span className="shrink-0 text-ink-3">{flow.flow_type}</span>
              </span>
              {(flow.references ?? []).map((ref, index) => (
                <span key={index} className="min-w-0 truncate text-xs text-ink-3">
                  {referenceLine(ref)}
                </span>
              ))}
            </Link>
          ))}
        </div>
      </PopoverContent>
    </Popover>
  );
}

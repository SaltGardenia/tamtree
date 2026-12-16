/**
 * Agent-reference param (P-AGENTS): pick a reusable agent, with a shortcut to
 * open it in a new tab (edit once, every crew updates).
 *
 * Extracted from `ParamPanel` unchanged (CW-MC 2.2) so the crew-member
 * inspector can offer the same control for a member's `agent_id` — building
 * "Billing Specialist" once and dropping it into any crew is the same gesture
 * whether the target is the lead or a member.
 *
 * "＋ New agent…" at the end of the list creates one in place, named for
 * the role it fills, selects it, and opens it in a new tab to configure —
 * every agent in a crew is a workspace agent, so the picker that needs one is
 * where it gets made (the "＋ New crew…" pattern).
 */

import { createContext, useContext, useId } from 'react';
import { useQuery } from '@tanstack/react-query';
import { SquarePen } from 'lucide-react';

import { listAgents } from '../../lib/api/agents';
import type { AgentDrift } from '../../lib/api/flows';
import { buttonClass, Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '../../components/ui';
import { cn } from '../../lib/ui/utils';
import { useCreateAgentInPlace } from './create-agent-in-place';
import { useReadOnly } from '../steppanel/read-only';

/**
 * The agents the live version pinned that have a newer version, from the
 * editor page. A picker naming one says so under itself: the draft (and Try
 * it) already uses the newer version, and the live workflow will once it is
 * published.
 */
export const AgentDriftContext = createContext<readonly AgentDrift[]>([]);

/** The note under a picker whose agent the live workflow runs an older
 *  version of. */
function DriftNote({ agentId }: { agentId: string }) {
  const drift = useContext(AgentDriftContext).find((item) => item.agent_id === agentId);
  if (!drift) return null;
  return (
    <p className="text-sm text-warn-ink" role="status">
      {drift.agent_name} has a newer version (v{drift.current_version}). The live workflow runs
      v{drift.pinned_version} until you publish.
    </p>
  );
}

const EDIT_CLASS = buttonClass(
  { variant: 'secondary' },
  cn(
    'size-[34px] shrink-0 rounded-btn border-brand-soft-2 bg-brand-soft px-0 text-brand-ink hover:bg-brand-soft-2',
  ),
);

/**
 * What "＋ New agent…" names a new agent and starts it with, set by the
 * panel around the picker — it knows the role (the crew lead, the step), the
 * field layers in between don't. Props on the control win.
 */
export const NewAgentDefaultsContext = createContext<{
  name?: string;
  instructions?: string;
}>({});

const NEW_AGENT = '__new_agent__';

export function AgentReferenceControl({
  value,
  onChange,
  label = 'Agent',
  description,
  newAgentName,
  defaultInstructions,
}: {
  value: unknown;
  onChange: (value: unknown) => void;
  /** Accessible name — the member inspector labels its own copy. */
  label?: string;
  /** One-line helper — shown to screen readers, not as a second row. */
  description?: string | null;
  /** What "＋ New agent…" names the agent: the role it fills ("<crew> lead",
   *  the member's name, the step's name), made unique. */
  newAgentName?: string;
  /** The new agent's instructions. Omitted: the server default, which is the
   *  lead's sentence — so only the lead may omit it. */
  defaultInstructions?: string;
}) {
  const descriptionId = useId();
  const readOnly = useReadOnly();
  const agents = useQuery({ queryKey: ['agents'], queryFn: listAgents });
  const items = agents.data?.items ?? [];
  const selectedId = value == null ? '' : String(value);
  const defaults = useContext(NewAgentDefaultsContext);
  const create = useCreateAgentInPlace({ onCreated: (agent) => onChange(agent.id) });

  return (
    <div className="flex flex-col gap-1.5">
    <div className="flex items-center gap-2">
      {description && (
        <span id={descriptionId} className="sr-only">
          {description}
        </span>
      )}
      <div className="min-w-0 flex-1">
        <Select
          value={selectedId || undefined}
          onValueChange={(next) => {
            if (next === NEW_AGENT) {
              create.mutate({
                name: newAgentName ?? defaults.name ?? 'New agent',
                instructions: defaultInstructions ?? defaults.instructions,
                tab: window.open('', '_blank'),
              });
              return;
            }
            onChange(next);
          }}
        >
          <SelectTrigger
            aria-label={label}
            aria-describedby={description ? descriptionId : undefined}
            className="h-[34px] py-0 text-sm"
          >
            <SelectValue placeholder="Choose an agent" />
          </SelectTrigger>
          <SelectContent>
            {items.map((agent) => (
              <SelectItem key={agent.id} value={agent.id}>
                {agent.name}
              </SelectItem>
            ))}
            {!readOnly && (
              <SelectItem value={NEW_AGENT} disabled={create.isPending || agents.isPending}>
                ＋ New agent…
              </SelectItem>
            )}
          </SelectContent>
        </Select>
      </div>
      {/* Its instructions, skills & model define the call — worth an edit
          shortcut beside the picker rather than a second full-width row: the
          verb belongs next to what it acts on. It opens the agent page in a
          new tab: leaving would drop an unsaved flow draft, and an in-place
          drawer was removed on purpose — what a crew changes
          belongs under Override, not in the shared agent beside it. */}
      {selectedId && (
        <a
          href={`/agents/${selectedId}`}
          target="_blank"
          rel="noreferrer"
          aria-label="Edit this agent"
          title="Edit this agent — changes apply everywhere it's used"
          className={EDIT_CLASS}
        >
          <SquarePen className="size-[18px]" aria-hidden />
        </a>
      )}
    </div>
      {create.isError && (
        <p className="text-xs text-danger-ink">Couldn’t create the agent. Try again.</p>
      )}
      {selectedId && <DriftNote agentId={selectedId} />}
    </div>
  );
}

/** The referenced agent's display name, for read-through copy. */
export function useAgentName(agentId: unknown): string | null {
  const agents = useQuery({ queryKey: ['agents'], queryFn: listAgents });
  if (!agentId) return null;
  const id = String(agentId);
  return agents.data?.items.find((agent) => agent.id === id)?.name ?? null;
}

/**
 * The rail beside the persona form, in both of its states.
 *
 * `PersonaRailEmpty` sits next to `PersonaRail` in this file deliberately: a
 * widget added to one is then a visibly missing widget in the other. A copy
 * living in `PersonaNewPage` drifts by the second change.
 *
 * Both widgets are measurements of a record that exists — which version is
 * current, and who speaks in this voice — so on `/personas/new` both are
 * `RailEmpty` rather than a zero.
 */

import { Bot, History } from 'lucide-react';
import { Link } from 'react-router';

import { RailEmpty, RailStat, RailWidget, Timestamp } from '../../components/ui';
import type { Agent } from '../../lib/api/agents';
import type { Persona } from '../../lib/api/personas';

/** Every agent whose voice is this persona. Derived from the agents the
 *  workspace already has in cache rather than from an endpoint of its own —
 *  `/api/personas` reports no usage, and a count that needed a new route would
 *  have been a placeholder here for as long as it took to add one. */
export function agentsUsingPersona(agents: Agent[] | undefined, personaId: string): Agent[] {
  return (agents ?? []).filter((agent) => agent.persona_id === personaId);
}

export function PersonaRail({
  persona,
  agents,
  agentsLoaded,
}: {
  persona: Persona;
  agents: Agent[] | undefined;
  /** False while the agents query is still in flight — an empty list before it
   *  resolves is not "no agents use this", it is "we don't know yet". */
  agentsLoaded: boolean;
}) {
  const users = agentsUsingPersona(agents, persona.id);

  return (
    <div className="flex flex-col gap-4">
      <RailWidget icon={History} label="Version">
        <RailStat label="Current" value={<span className="tabular-nums">v{persona.version}</span>} />
        <RailStat label="Created" value={<Timestamp iso={persona.created_at} />} />
        <RailStat label="Updated" value={<Timestamp iso={persona.updated_at} />} />
      </RailWidget>

      <RailWidget icon={Bot} label="Spoken by" right="Agents">
        {!agentsLoaded ? (
          <RailEmpty>Checking which agents use this…</RailEmpty>
        ) : users.length === 0 ? (
          <RailEmpty>No agent speaks in this voice yet</RailEmpty>
        ) : (
          users.map((agent) => (
            <RailStat
              key={agent.id}
              label={
                <Link to={`/agents/${agent.id}`} className="truncate text-brand-ink hover:underline">
                  {agent.name}
                </Link>
              }
              value={<span className="tabular-nums">v{agent.version}</span>}
            />
          ))
        )}
      </RailWidget>
    </div>
  );
}

export function PersonaRailEmpty() {
  return (
    <div className="flex flex-col gap-4">
      <RailWidget icon={History} label="Version">
        <RailEmpty>Creating this persona writes version 1</RailEmpty>
      </RailWidget>

      <RailWidget icon={Bot} label="Spoken by" right="Agents">
        <RailEmpty>Attach it to an agent once it exists</RailEmpty>
      </RailWidget>
    </div>
  );
}

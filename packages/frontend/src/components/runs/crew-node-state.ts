/**
 * What a crew run did to its lead and members, as canvas tile states.
 *
 * A crew run writes no step row for its lead or for a member tile: its rows are
 * bookkeeping (`crew-usage:…`, `delegate:…`). Both surfaces take a tile's state
 * from step rows, so every crew tile read "Didn't run" on a finished run, and
 * "not started" on the run page's map.
 *
 * The answer is read from what is always written: the run's own status for the
 * lead, and the delegation events for each member, through the same
 * `crewParts` / `crewPartStatus` the run panel lists them with, so the panel
 * and the tiles cannot disagree. Never from `llm_call` events: those exist
 * only where a workspace turned model-call capture on.
 */

import type { FlowDefinition, RunStatus } from '../../editor/types';
import { CREW_LEAD_TYPES } from '../../editor/flow-lint';
import { projectMembers } from '../../editor/members/members-projection';
import type { RunEventOut } from '../../lib/api/flows';
import { crewParts } from './AgentTracePanel';
import { crewPartStatus } from './CrewRunBody';

export interface CrewNodeStatesInput {
  leadNodeId: string;
  /** The member tiles: their canvas ids and the names delegations use. */
  members: readonly { id: string; name: string }[];
  /** The run's trace; `undefined` while it has not loaded. */
  events: readonly RunEventOut[] | undefined;
  /** The run record's status. */
  runStatus: string;
}

/** A run status as a tile's. A queued run has not reached the lead yet, so it
 *  says nothing; nor does a status this build does not know. */
function tileStatus(status: string): RunStatus | null {
  switch (status) {
    case 'succeeded':
      return 'succeeded';
    case 'failed':
    case 'cancelled':
      return 'failed';
    case 'running':
    case 'awaiting_human':
      return 'running';
    default:
      return null;
  }
}

const SEVERITY: Record<string, number> = { failed: 3, cancelled: 2, running: 1, succeeded: 0 };

/**
 * Per crew tile id, its state on this run. A member nobody asked is left out,
 * so it stays idle and "Didn't run" is then true. One asked several times
 * takes the worst of its delegations: failed, then cancelled, then running.
 */
export function crewNodeStates({
  leadNodeId,
  members,
  events,
  runStatus,
}: CrewNodeStatesInput): Map<string, RunStatus> {
  const out = new Map<string, RunStatus>();
  const lead = tileStatus(runStatus);
  if (lead) out.set(leadNodeId, lead);
  if (!events) return out;

  const worst = new Map<string, string>();
  for (const part of crewParts(events)) {
    if (part.member === null) continue;
    const status = crewPartStatus(part, runStatus);
    const was = worst.get(part.member);
    if (was === undefined || (SEVERITY[status] ?? 0) > (SEVERITY[was] ?? 0)) {
      worst.set(part.member, status);
    }
  }
  for (const member of members) {
    const status = worst.get(member.name);
    const tile = status === undefined ? null : tileStatus(status);
    if (tile) out.set(member.id, tile);
  }
  return out;
}

/** `crewNodeStates` for a crew definition: its lead, and its members as the
 *  canvas projects them. Empty for anything that is not a crew with a lead. */
export function crewDefinitionStates(
  definition: Pick<FlowDefinition, 'flow_type' | 'nodes'> | null | undefined,
  events: readonly RunEventOut[] | undefined,
  runStatus: string | null | undefined,
): Map<string, RunStatus> {
  if (!definition || definition.flow_type !== 'crew' || !runStatus) return new Map();
  const lead = definition.nodes.find((node) => CREW_LEAD_TYPES.has(node.type));
  if (!lead) return new Map();
  const members = projectMembers(lead).memberNodes.map((node) => ({ id: node.id, name: node.name }));
  return crewNodeStates({ leadNodeId: lead.id, members, events, runStatus });
}

/** The canvas tile of the agent that did a step: the lead (`null`) or the
 *  member a delegation names. `null` when the canvas has no such tile (a member
 *  renamed or removed since the run). */
export function crewTileId(
  definition: Pick<FlowDefinition, 'flow_type' | 'nodes'> | null | undefined,
  member: string | null,
): string | null {
  if (!definition || definition.flow_type !== 'crew') return null;
  const lead = definition.nodes.find((node) => CREW_LEAD_TYPES.has(node.type));
  if (!lead) return null;
  if (member === null) return lead.id;
  return projectMembers(lead).memberNodes.find((node) => node.name === member)?.id ?? null;
}

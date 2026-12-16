/**
 * A crew's members on the run map.
 *
 * The map draws the definition's nodes, and a crew's definition holds one: the
 * lead. Its members live inside it, in `lead.params.members`, and the editor's
 * canvas projects them into tiles (`projectMembers`). The run page did not, so a
 * crew of seven was drawn as a single tile.
 *
 * Kept **beside** the definition rather than spliced into it: the run tree reads
 * the definition's node ids to decide which steps never ran, and a member tile
 * there would come back as a "never ran" row of the run. The map takes this as a
 * separate overlay and draws it with the definition's cards.
 *
 * Who was asked, how often and for how long is read off the turn's step tree
 * (its delegations), the same tree the crew pane lists them from.
 */

import { CREW_LEAD_TYPES } from '../../../editor/flow-lint';
import { memberPosition, type CrewLayout } from '../../../editor/canvas/crew-layout';
import { projectMembers } from '../../../editor/members/members-projection';
import type { FlowDefinition } from '../../../editor/types';
import type { RunEventOut } from '../../../lib/api/flows';
import { stepDuration, turnTree } from '../step-tree';

export interface CrewMapMember {
  /** The canvas's own member id, `member:<leadId>:<index>`. */
  id: string;
  name: string;
  /** Unscaled canvas units, where the editor draws it. */
  position: { x: number; y: number };
  /** Times the lead asked it in these events; 0 = not asked. */
  asked: number;
  /** Its delegations' durations summed, when the events say. */
  durationMs?: number;
}

export interface CrewMapOverlay {
  leadId: string;
  members: CrewMapMember[];
}

/** The members of a crew definition as the map draws them, or `null` for
 *  anything that is not a crew with a lead and at least one member. */
export function crewMapOverlay(
  definition: Pick<FlowDefinition, 'flow_type' | 'nodes'> | null | undefined,
  events: readonly RunEventOut[] | undefined,
  layout: CrewLayout,
): CrewMapOverlay | null {
  if (!definition || definition.flow_type !== 'crew') return null;
  const lead = definition.nodes.find((node) => CREW_LEAD_TYPES.has(node.type));
  if (!lead) return null;
  const projected = projectMembers(lead).memberNodes;
  if (projected.length === 0) return null;

  // Delegations name the member they asked; a tile is matched by that name,
  // as `crewNodeStates` matches it.
  const asked = new Map<string, { count: number; ms?: number }>();
  for (const node of turnTree(events ?? []).nodes) {
    if (node.kind !== 'delegation' || !node.member) continue;
    const seen = asked.get(node.member) ?? { count: 0 };
    seen.count += 1;
    const ms = stepDuration(node);
    if (ms !== null) seen.ms = (seen.ms ?? 0) + ms;
    asked.set(node.member, seen);
  }

  return {
    leadId: lead.id,
    members: projected.map((member) => {
      const seen = asked.get(member.name);
      return {
        id: member.id,
        name: member.name || `Member ${member.index + 1}`,
        position: memberPosition(member.position, lead.position, layout[member.id]),
        asked: seen?.count ?? 0,
        ...(seen?.ms !== undefined ? { durationMs: seen.ms } : {}),
      };
    }),
  };
}

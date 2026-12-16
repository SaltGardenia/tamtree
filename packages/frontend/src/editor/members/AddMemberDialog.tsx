/**
 * "Add to your crew" — the crew catalogue, on the step picker's shell.
 *
 * ## Why a dialog at all
 *
 * The pipeline deleted its left rail on 2026-08-14 and made every `+` open one
 * catalogue. A crew never followed: it kept a 240px palette column whose entire
 * contents were *two* rows — the lead Agent, and a dashed "Add member" action
 * that appended `Member 3` with every field blank and left you to discover the
 * inspector. That is a rail interaction that outlived its rail. The canvas rework deletes
 * the column; this is what replaces it.
 *
 * ## What a crew member is, to the person adding one
 *
 * The question this dialog answers, and the reason it is not just a shell swap.
 * Three sections, in the order they are worth:
 *
 * - **Lead agent.** A crew has exactly one. Offered always and
 *   *disabled with its reason* once the crew has one — never hidden, because
 *   "why can't I add another lead?" has to have an answer on screen.
 * - **New agent.** Name it and say what it does; a workspace agent is created
 *   from that and the member is based on it (`NewMemberAgentDialog`). It
 *   replaced the Blank member card: every agent in a crew is a workspace
 *   agent, so a member with no agent is no longer a thing to offer.
 * - **From your agents.** The workspace agent catalogue — the same list
 *   `AgentReferenceControl` offers inside the member panel, moved to the moment
 *   the member is created. Picking one seeds the member's name and description
 *   and sets its `agent_id`, so "build Billing Specialist once and drop it into
 *   any crew" is one gesture instead of add-then-find-the-picker.
 *
 * Everything but the lead needs a lead to belong to, so both member sections
 * disable until one exists — again with the reason, not by vanishing.
 *
 * Recents are keyed separately from the step picker's (`RECENT_CREW_KEY`): a
 * crew's habits and a pipeline's are different habits, and six agents at the
 * top of the step catalogue would be six rows of noise.
 */

import { useQuery } from '@tanstack/react-query';
import { UserPlus, UserRound } from 'lucide-react';
import { useMemo } from 'react';

import { listAgents, type Agent } from '../../lib/api/agents';
import {
  CataloguePicker,
  type CatalogueItem,
  type CatalogueSection,
} from '../CataloguePicker';
import { RECENT_CREW_KEY } from '../editor-prefs';
import { CREW_LEAD_TYPES } from '../flow-lint';
import { NodeIcon } from '../canvas/node-icons';
import { CREW_ADD_LEAD_FIRST, CREW_ALREADY_HAS_LEAD, crewLeadNode } from '../palette-mode';
import { MEMBER_TILE, tileFor } from '../canvas/tiles';
import type { FlowDefinition, NodeManifest } from '../types';

/** What picking a card asks the canvas to do. A discriminated union rather than
 *  three callbacks, because the shell hands back one item and the canvas has to
 *  read it in one place — and because "add the lead" and "add a member" are not
 *  variations of one action, they create different objects. */
export type CrewPick =
  | { kind: 'lead'; manifest: NodeManifest }
  | { kind: 'member'; seed: MemberSeed }
  /** Create an agent first — the canvas asks for its name and job. */
  | { kind: 'new-agent' };

/** The fields a new member starts life with. Always based on an agent. */
export interface MemberSeed {
  name: string;
  description: string;
  agentId: string;
}

const LEAD_SECTION = 'lead';
const MEMBERS_SECTION = 'members';
const AGENTS_SECTION = 'agents';

export interface AddMemberDialogProps {
  open: boolean;
  onClose: () => void;
  /** The crew being built — read for whether it already has a lead. */
  definition: FlowDefinition;
  manifests: Map<string, NodeManifest>;
  onPick: (pick: CrewPick) => void;
  /** Search text to open with, from ⌘K. */
  initialQuery?: string;
}

export function AddMemberDialog({
  open,
  onClose,
  definition,
  manifests,
  onPick,
  initialQuery,
}: AddMemberDialogProps) {
  /* Only fetched while the dialog is open: the catalogue is the third section
     of a dialog most opens never scroll to, and the crew canvas already asks
     for this list once through `AgentReferenceControl`. Same query key, so the
     two share a cache rather than racing for it. */
  const agents = useQuery({ queryKey: ['agents'], queryFn: listAgents, enabled: open });

  const hasLead = crewLeadNode(definition) !== null;

  const sections = useMemo((): CatalogueSection<CrewPick>[] => {
    const built: CatalogueSection<CrewPick>[] = [];

    // The single crew lead. Only the real Agent manifest — a crew lead only
    // runs inside a crew, and nothing else in the catalogue can be one.
    const leadManifest = [...manifests.values()].find(
      (manifest) => manifest.kind === 'ai_root' && CREW_LEAD_TYPES.has(manifest.name),
    );
    if (leadManifest) {
      built.push({
        key: LEAD_SECTION,
        title: 'Lead agent',
        items: [
          {
            key: `lead:${leadManifest.name}`,
            title: leadManifest.display_name,
            description: leadManifest.description,
            keywords: `${leadManifest.name} lead`,
            tile: tileFor(leadManifest),
            icon: <NodeIcon type={leadManifest.name} manifest={leadManifest} size={22} />,
            disabledReason: hasLead ? CREW_ALREADY_HAS_LEAD : null,
            value: { kind: 'lead', manifest: leadManifest },
          },
        ],
      });
    }

    const needsLead = hasLead ? null : CREW_ADD_LEAD_FIRST;

    built.push({
      key: MEMBERS_SECTION,
      title: 'Members',
      items: [
        {
          key: 'member:new-agent',
          title: 'New agent',
          description: 'Name it and say what it does. It becomes an agent you can reuse.',
          keywords: 'new agent blank empty member subagent create',
          tile: MEMBER_TILE,
          icon: <UserPlus className="size-[22px]" aria-hidden />,
          disabledReason: needsLead,
          value: { kind: 'new-agent' },
        },
      ],
    });

    const items = agents.data?.items ?? [];
    if (items.length > 0) {
      built.push({
        key: AGENTS_SECTION,
        title: 'From your agents',
        items: items.map((agent) => agentItem(agent, needsLead)),
      });
    }

    return built;
  }, [manifests, agents.data, hasLead]);

  return (
    <CataloguePicker
      open={open}
      onClose={onClose}
      sections={sections}
      onPick={(item) => onPick(item.value)}
      defaultTitle="Add to your crew"
      searchLabel="Search agents and members"
      searchPlaceholder="Search agents and members…"
      allLabel="Everything"
      countNoun="option"
      testId="add-member-dialog"
      recentKey={RECENT_CREW_KEY}
      initialQuery={initialQuery}
    />
  );
}

/** One workspace agent as a card. The member it seeds is a **copy of the
 *  agent's identity**, not of its configuration: name and description are what
 *  the author needs to recognise the member on the canvas, and `agent_id` is
 *  what makes the rest of it (instructions, model, skills, tools) resolve at
 *  run time — the same reference the member panel's "Based on" control sets. */
function agentItem(agent: Agent, disabledReason: string | null): CatalogueItem<CrewPick> {
  return {
    key: `agent:${agent.id}`,
    title: agent.name,
    description: agent.description ?? 'No description yet.',
    keywords: agent.id,
    tile: MEMBER_TILE,
    icon: <UserRound className="size-[22px]" aria-hidden />,
    disabledReason,
    value: {
      kind: 'member',
      seed: {
        name: agent.name,
        description: agent.description ?? '',
        agentId: agent.id,
      },
    },
  };
}

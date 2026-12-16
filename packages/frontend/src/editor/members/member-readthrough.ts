/**
 * member-readthrough — "what can THIS member do?", as the same tile row the
 * crew lead gets (/DoD-4). Until now selecting a member showed two
 * count chips while the lead got a seven-tile strip; once members carry real
 * capabilities (1.3) and may reference a published agent (2.2), the same
 * at-a-glance answer belongs on member selection.
 *
 * Pure and React-free. Shares every count/label derivation with the lead
 * strip through `readthrough-facets.ts` — most importantly the side-effecting
 * ("needs approval") count, which must read identically on both surfaces.
 *
 * ## Five facets, not seven — and why
 *
 * A member's tiles are `model · tools · skills · persona · guardrails`.
 * **Knowledge** and **memory** are deliberately absent, because a member has
 * neither:
 *
 * - *memory* — `_AGENT_INHERITED_FIELDS` (harness.py) excludes `memory_mode` on
 *   purpose: members are depth-1 and own no memory identity. A member
 *   memory tile could only ever say "none".
 * - *knowledge* — nothing delivers knowledge-base content to any agent runtime
 *   today (`PromptAssemblyInput.knowledge_chunks` is populated by nothing), so
 *   the facet was deferred for members at batch 3. Rendering a tile for it
 *   would promise a capability that does not exist.
 *
 * Both should gain tiles here if and when they gain behavior. Rendering the
 * lead's seven for symmetry would be symmetry bought with a lie.
 *
 * ## Inheritance — mirrors `_resolve_member_agents`, key-presence and all
 *
 * For a member with `agent_id`, the referenced agent supplies every facet the
 * member does not set **itself**, decided by *explicitly set keys*
 * (`model_fields_set`) rather than truthiness — a deliberately blanked field
 * must not silently re-inherit. The client-side equivalent of "in
 * `model_fields_set`" is "the key is present in the member's JSON", which is
 * what `authoredKeys` below tests. A member with `model_profile: ''` therefore
 * reads as *its own* "Default model", not as the agent's model, exactly as it
 * will run.
 *
 * Guardrails are the one non-exclusive facet: a member's own policies are
 * merged with the crew's, the agent's and the workspace's mandatory ones
 * (`_merge_policies`), never replaced — so its tile says "plus the crew's"
 * instead of claiming an override.
 */

import type { Agent } from '../../lib/api/agents';
import { collectionLabel } from '../../lib/api/model-collections';
import {
  memberPersonaId,
  memberPolicyIds,
  memberSkillCount,
  memberToolCount,
  memberToolIds,
} from './member-capabilities';
import type { MemberRecord } from './members-projection';
import { AGENT_SECTION_ANCHORS } from '../../components/attachments/agent-anchors';
import {
  agentFacetHref,
  countDetail,
  FACET_META,
  plural,
  toolsDetail,
  type FacetDetail,
  type ReadthroughCatalogs,
  type ReadthroughTile,
} from './readthrough-facets';

/** The facets a crew member actually has (see the module note on the two the
 *  lead has and a member does not). */
export type MemberFacet = 'model' | 'tools' | 'skills' | 'persona' | 'guardrails';

export const MEMBER_READTHROUGH_ORDER: readonly MemberFacet[] = [
  'model',
  'tools',
  'skills',
  'persona',
  'guardrails',
];

export interface MemberReadthroughTile extends ReadthroughTile {
  kind: MemberFacet;
  /** `inline` — the member sets this itself, and the tile leads to that control
   *  in the member inspector. `inherited` — a referenced agent supplies it, and
   *  the tile leads to that agent's config (drawer, or `href` for a real link). */
  source: 'inline' | 'inherited';
}

/** The referenced agent's fields a member's strip can read, plus its name —
 *  inherited tiles say where the value came from. */
export type MemberBaseAgent = Pick<
  Agent,
  'id' | 'name' | 'model_profile_name' | 'model_tier' | 'persona_name' | 'tool_ids' | 'skill_version_ids' | 'policy_ids'
>;

export interface MemberReadthroughCatalogs extends ReadthroughCatalogs {
  /** Persona id → name, so the persona tile can say "Support voice" rather than
   *  a uuid. Absent (still loading) falls back to plain-language "A persona". */
  personas?: readonly { id: string; name: string }[];
}

/** True when the member's JSON carries this key at all — the client-side twin of
 *  pydantic's `model_fields_set`, which is what decides inheritance at runtime.
 *  Presence, never truthiness: a blanked field is a decision, not an absence. */
function authored(member: MemberRecord, ...keys: string[]): boolean {
  return keys.some((key) => key in member);
}

function text(value: unknown): string {
  return typeof value === 'string' ? value.trim() : '';
}

/** The member's own model, phrased like the agent's.
 *
 *  The tier used to be checked against a fixed three-entry label table, and a
 *  value outside it fell through to "Default model" — which was right then and
 *  is wrong now: any slug the workspace has is a real collection, and one it no
 *  longer has still routes (to the workspace default) rather than being unset.
 *  `collectionLabel` names what it can and shows the slug for the rest. */
function ownModel(member: MemberRecord, catalogs: MemberReadthroughCatalogs): FacetDetail {
  const profile = text(member.model_profile);
  if (profile) return { detail: profile, empty: false };
  const tier = text(member.model_tier);
  if (tier) return { detail: collectionLabel(tier, catalogs.collections), empty: false };
  return { detail: 'Default model', empty: false };
}

function agentModel(agent: MemberBaseAgent, catalogs: MemberReadthroughCatalogs): FacetDetail {
  if (agent.model_profile_name) return { detail: agent.model_profile_name, empty: false };
  if (agent.model_tier)
    return { detail: collectionLabel(agent.model_tier, catalogs.collections), empty: false };
  return { detail: 'Default model', empty: false };
}

function personaName(
  personaId: string | null,
  catalogs: MemberReadthroughCatalogs,
): FacetDetail {
  if (!personaId) return { detail: 'No persona', empty: true };
  const name = catalogs.personas?.find((persona) => persona.id === personaId)?.name;
  return { detail: name ?? 'A persona', empty: false };
}

/** Guardrails never replace one another — see the module note. `own` is what
 *  this member adds; the crew's (and the workspace's mandatory ones) always
 *  apply on top, which is what the suffix promises. */
function guardrails(own: number, agent: MemberBaseAgent | null): FacetDetail & { inherited: boolean } {
  const fromAgent = agent?.policy_ids.length ?? 0;
  if (own === 0 && fromAgent === 0)
    return { detail: "The crew's guardrails", empty: true, inherited: false };
  if (own === 0)
    return {
      detail: `${plural(fromAgent, 'guardrail')} · from ${agent!.name}`,
      empty: false,
      inherited: true,
    };
  const extra = fromAgent > 0 ? ` · plus ${agent!.name}'s` : " · plus the crew's";
  return { detail: `${plural(own, 'guardrail')}${extra}`, empty: false, inherited: false };
}

/** One facet: what it says, and whether the referenced agent is what said it. */
function facet(
  kind: MemberFacet,
  member: MemberRecord,
  catalogs: MemberReadthroughCatalogs,
  agent: MemberBaseAgent | null,
): FacetDetail & { inherited: boolean } {
  const inherit = (detail: FacetDetail) => ({ ...detail, inherited: true });
  const own = (detail: FacetDetail) => ({ ...detail, inherited: false });

  switch (kind) {
    case 'model':
      if (agent && !authored(member, 'model_profile', 'model_tier'))
        return inherit(agentModel(agent, catalogs));
      return own(ownModel(member, catalogs));
    case 'tools': {
      /* A NON-EMPTY `tool_ids` wins outright — `_resolve_member_tool_ids` runs
         after the agent baseline and replaces whatever it inherited. An EMPTY
         one does not: it leaves `needs` and the inherited specs stand, so what
         blocks inheritance here is the `tools` key (the field the agent
         actually supplies), never `tool_ids`. Unchecking a based-on member's
         last tool therefore falls back to the agent's tools — verified against
         the runtime, and the reason this facet cannot simply test
         `authored(member, 'tools', 'tool_ids')` the way `skills` tests its own
         key.

         Legacy `tools` dicts count but get no approval enrichment: their stored
         `side_effecting` flag is the stale copy CW-MC 1.2 exists to retire, so
         reporting from it is exactly the drift we removed. */
      const ids = memberToolIds(member);
      if (ids.length > 0) return own(toolsDetail(ids, catalogs));
      if (authored(member, 'tools'))
        return own(countDetail(memberToolCount(member), 'tool', 'No tools yet'));
      if (agent) return inherit(toolsDetail(agent.tool_ids, catalogs));
      return own(countDetail(0, 'tool', 'No tools yet'));
    }
    case 'skills':
      if (agent && !authored(member, 'skills'))
        return inherit(countDetail(agent.skill_version_ids.length, 'skill', 'No skills yet'));
      return own(countDetail(memberSkillCount(member), 'skill', 'No skills yet'));
    case 'persona': {
      /* A member's `persona_id` overwrites the inherited persona content, but
         only when it is actually set — blanking it falls back to the agent's. */
      const personaId = memberPersonaId(member);
      if (personaId) return own(personaName(personaId, catalogs));
      if (agent)
        return inherit(
          agent.persona_name
            ? { detail: agent.persona_name, empty: false }
            : { detail: 'No persona', empty: true },
        );
      return own(personaName(null, catalogs));
    }
    case 'guardrails':
      return guardrails(memberPolicyIds(member).length, agent);
  }
}

/**
 * Derive a crew member's capability tiles, in canvas order. Deterministic in
 * `(member, catalogs, agent)`. Pass `agent` — the published agent this member is
 * based on (`agent_id`) — to get the inherited facets it supplies; omit it for
 * a self-contained member and every tile is `inline`.
 */
export function memberReadthrough(
  member: MemberRecord,
  catalogs: MemberReadthroughCatalogs = {},
  agent: MemberBaseAgent | null = null,
): MemberReadthroughTile[] {
  return MEMBER_READTHROUGH_ORDER.map((kind) => {
    const { detail, empty, inherited } = facet(kind, member, catalogs, agent);
    /* Mark the facets this member sets INSTEAD of the agent it is based on.
       Without it "Skills: 1 skill" and "Tools: 1 tool" look alike whether the
       agent supplied them or the crew overrode them, and only one of those is
       safe to change here. Nothing to mark on a self-contained member (every
       tile would carry it), nor on guardrails, which add rather than replace —
       their detail already says so. */
    const overridden = Boolean(agent) && !inherited && kind !== 'guardrails';
    return {
      kind,
      label: FACET_META[kind].label,
      glyph: FACET_META[kind].glyph,
      ink: FACET_META[kind].ink,
      detail,
      empty,
      ...(overridden ? { badge: 'only here' } : {}),
      source: inherited ? ('inherited' as const) : ('inline' as const),
      // An inherited facet is edited on its agent, so its tile stays a real
      // link (⌘-click still opens the page). An inline one has no page behind
      // it — activation focuses the inspector control instead.
      href: inherited && agent ? agentFacetHref(agent.id, AGENT_SECTION_ANCHORS[kind]) : null,
    };
  });
}

/** Shown under a member that has nothing of its own yet. */
export const MEMBER_READTHROUGH_EMPTY_MESSAGE =
  'This member has no tools yet — add some in the panel.';

/**
 * True for a member that has been added but not yet configured — the strip
 * shows the teaching sentence rather than five muted tiles, which would read as
 * an accusation instead of an invitation.
 *
 * The model is deliberately not counted: every member resolves to *some* model
 * (the workspace default), so a "Default model" tile is not evidence that
 * anyone configured anything. A member based on an agent is never bare — the
 * agent is the configuration.
 */
export function memberIsBare(member: MemberRecord, agent: MemberBaseAgent | null = null): boolean {
  if (agent) return false;
  return (
    memberToolCount(member) === 0 &&
    memberSkillCount(member) === 0 &&
    memberPersonaId(member) === null &&
    memberPolicyIds(member).length === 0
  );
}

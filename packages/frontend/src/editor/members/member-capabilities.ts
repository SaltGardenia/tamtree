/**
 * member-capabilities — the derivation + edit rules for a crew member's
 * capabilities: tools and skills (CW-MC 1.3), and the agent reference plus
 * persona/policy slots (CW-MC 2.2/2.3). Shared by the member inspector, the
 * member node chips and the editor lint so all three agree on one answer.
 *
 * Pure and React-free: member records in, ids / counts / patches out.
 *
 * ## Why patches rather than a second mutation surface
 *
 * The plan named these `toggleMemberTool(members, idx, toolId)`. They instead
 * take ONE member and return a `Partial<MemberRecord>` patch, which the caller
 * commits through `applyMemberEdit` (`members-projection.ts`). That keeps the
 *  one-member-changed law where it already lives and is already
 * property-tested, instead of splicing the members array in a second place that
 * could drift from it. The law the plan asked for holds by construction.
 *
 * ## Precedence — mirrors the runtime, byte for byte
 *
 * `harness.py::_resolve_member_tool_ids` treats a **non-empty** `tool_ids` as
 * authoritative and ignores that member's legacy `tools` dicts; a member whose
 * `tool_ids` is absent or EMPTY falls back to its `tools` dicts. Everything here
 * follows that same rule — a count the canvas shows is the count the run binds.
 *
 * That fallback is also why `switchToPickerTools` clears `tools` in the same
 * patch: without it, a picker-managed member who unchecks their last tool would
 * land on `tool_ids: []` and silently resurrect the legacy dicts underneath.
 */

import type { MemberRecord } from './members-projection';
import { OVERRIDE_KEYS } from '../params/override-sections';

/** Ids stored on a member key, keeping only strings — member JSON is
 *  hand-editable, so a stray non-string must not become a picker row or crash a
 *  render (the runtime skips it too). */
function stringIds(value: unknown): string[] {
  return Array.isArray(value) ? value.filter((item): item is string => typeof item === 'string') : [];
}

function isNonEmptyArray(value: unknown): boolean {
  return Array.isArray(value) && value.length > 0;
}

/** The member's picker-managed tool ids (empty when it is legacy-managed). */
export function memberToolIds(member: MemberRecord): string[] {
  return stringIds(member.tool_ids);
}

/** The member's skill_version_ids. */
export function memberSkillIds(member: MemberRecord): string[] {
  return stringIds(member.skills);
}

/**
 * True when this member's tools are still the old inline `ToolSpec` dicts — it
 * has `tools` entries and no `tool_ids` to override them. The inspector disables
 * the tools picker for these and offers the one-click switch instead: silently
 * rewriting hand-authored JSON is exactly the surprise IC7 forbids.
 */
export function hasLegacyTools(member: MemberRecord): boolean {
  return !isNonEmptyArray(member.tool_ids) && isNonEmptyArray(member.tools);
}

/** True when `skills` holds anything other than skill_version_id strings — the
 *  same "don't touch what you don't understand" guard as `hasLegacyTools`, so a
 *  toggle can never drop an entry this editor failed to model. */
export function hasUnreadableSkills(member: MemberRecord): boolean {
  return (
    Array.isArray(member.skills) && member.skills.some((item) => typeof item !== 'string')
  );
}

/** Tools bound at run time: `tool_ids` when non-empty, else the legacy dicts —
 *  the runtime's precedence rule, so the chip never overstates the crew. */
export function memberToolCount(member: MemberRecord): number {
  const ids = member.tool_ids;
  if (isNonEmptyArray(ids)) return (ids as unknown[]).length;
  return Array.isArray(member.tools) ? member.tools.length : 0;
}

export function memberSkillCount(member: MemberRecord): number {
  return Array.isArray(member.skills) ? member.skills.length : 0;
}

function toggle(ids: string[], id: string): string[] {
  return ids.includes(id) ? ids.filter((item) => item !== id) : [...ids, id];
}

/** Patch that adds/removes one tool id. Attach order is authoring order (the
 *  resolver preserves the given order), so a newly checked tool appends. */
export function toggleToolPatch(member: MemberRecord, toolId: string): Partial<MemberRecord> {
  return { tool_ids: toggle(memberToolIds(member), toolId) };
}

export function toggleSkillPatch(member: MemberRecord, skillId: string): Partial<MemberRecord> {
  return { skills: toggle(memberSkillIds(member), skillId) };
}

/** Patch that appends several tool ids at once — what the picker commits when a
 *  user stages a few and hits "Add". Toggling them one at a time would compute
 *  every patch from the same pre-commit member and keep only the last. Ids
 *  already attached are skipped rather than duplicated. */
export function attachToolsPatch(
  member: MemberRecord,
  toolIds: readonly string[],
): Partial<MemberRecord> {
  const current = memberToolIds(member);
  return { tool_ids: [...current, ...toolIds.filter((id) => !current.includes(id))] };
}

/**
 * The same one-patch commit for skills and policies. Both lists moved
 * from a checkbox column to `PickerDialog`, which stages several picks and
 * hands them over together — and the per-id toggles above would each compute
 * their patch from the same pre-commit member, so only the last would survive.
 * Already-attached ids are skipped rather than duplicated.
 */
export function attachSkillsPatch(
  member: MemberRecord,
  skillIds: readonly string[],
): Partial<MemberRecord> {
  const current = memberSkillIds(member);
  return { skills: [...current, ...skillIds.filter((id) => !current.includes(id))] };
}

export function attachPoliciesPatch(
  member: MemberRecord,
  policyIds: readonly string[],
): Partial<MemberRecord> {
  const current = memberPolicyIds(member);
  return { policy_ids: [...current, ...policyIds.filter((id) => !current.includes(id))] };
}

/** The catalog ids behind a legacy member's `tools` dicts — what the switch
 *  below can carry over. A dict with no `id`, or an id the workspace catalog no
 *  longer has, is dropped: the switch may only produce ids that resolve. */
export function legacyToolIdsInCatalog(member: MemberRecord, catalogToolIds: Iterable<string>): string[] {
  const known = new Map<string, string>();
  for (const id of catalogToolIds) known.set(id.toLowerCase(), id);
  const carried: string[] = [];
  for (const entry of Array.isArray(member.tools) ? member.tools : []) {
    const raw = (entry as { id?: unknown } | null)?.id;
    if (typeof raw !== 'string') continue;
    const canonical = known.get(raw.toLowerCase());
    if (canonical && !carried.includes(canonical)) carried.push(canonical);
  }
  return carried;
}

/**
 * Patch for "Switch to picker-managed tools": the legacy dicts become catalog
 * ids and the dicts are cleared, so the catalog is authoritative from here on
 * (a tool later flagged side-effecting starts parking on approval with no flow
 * edit — the DoD-2 promise). Dropping a dict whose tool is gone from the catalog
 * is the point: it could not have run anyway.
 */
export function switchToPickerTools(
  member: MemberRecord,
  catalogToolIds: Iterable<string>,
): Partial<MemberRecord> {
  return { tool_ids: legacyToolIdsInCatalog(member, catalogToolIds), tools: [] };
}

/** How many of a legacy member's tools the switch would NOT carry over — the
 *  number the confirm dialog has to be honest about. */
export function legacyToolsLostOnSwitch(
  member: MemberRecord,
  catalogToolIds: Iterable<string>,
): number {
  const total = Array.isArray(member.tools) ? member.tools.length : 0;
  return Math.max(0, total - legacyToolIdsInCatalog(member, catalogToolIds).length);
}

// -- CW-MC 2.2/2.3: agent reference + prompt-slot facets ----------------------

/** The published agent this member is based on, if any (CW-MC 2.2). */
export function memberAgentId(member: MemberRecord): string | null {
  return typeof member.agent_id === 'string' && member.agent_id.trim() ? member.agent_id : null;
}

/** The member's own policy attachments (slot ②). */
export function memberPolicyIds(member: MemberRecord): string[] {
  return stringIds(member.policy_ids);
}

/** The member's own persona (slot ①), or null. */
export function memberPersonaId(member: MemberRecord): string | null {
  return typeof member.persona_id === 'string' && member.persona_id.trim()
    ? member.persona_id
    : null;
}

export function togglePolicyPatch(member: MemberRecord, policyId: string): Partial<MemberRecord> {
  return { policy_ids: toggle(memberPolicyIds(member), policyId) };
}

/**
 * Give this member a persona of its own — slot ①, and an override of whatever
 * the base agent supplied.
 *
 * It clears `persona` in the same patch, because that key is the *resolved
 * content* and a member carrying one blocks `_resolve_member_agents` from
 * inheriting the agent's. Setting an id while leaving a stale content string
 * behind would work by luck (`_resolve_member_prompt_parts` overwrites
 * `persona` from the id afterwards) and break the moment the id stops
 * resolving — the warning path leaves `persona` exactly as it found it.
 */
export function setPersonaPatch(personaId: string): Partial<MemberRecord> {
  return { persona_id: personaId, persona: undefined };
}

/**
 * "Its own voice" — no persona at all, and *don't* fall back to the base
 * agent's.
 *
 * This needs both keys and the reason is the runtime's, not the editor's. A
 * blank `persona_id` alone only means "this member names no persona"; inherit-
 * ance already ran by then and `persona` still holds the agent's content, so
 * the member would speak in the agent's voice while the panel showed none. The
 * explicit `persona: ''` is what `model_fields_set` reads as a deliberate
 * blank. For a member with no base agent the second key is harmless and kept
 * anyway, so one patch means one thing everywhere.
 */
export function clearPersonaPatch(): Partial<MemberRecord> {
  return { persona_id: '', persona: '' };
}

/** Set or clear the member's agent reference (same blanking rule). */
export function setAgentPatch(agentId: string | null): Partial<MemberRecord> {
  /* The stamps are version numbers of the agent the overrides started
     from. Another agent's versions are another sequence, so they go with it. */
  return { agent_id: agentId ?? '', [OVERRIDE_BASE_VERSIONS]: undefined };
}

/** The lead's counterpart (its `agent_id` is a param of its own): its
 *  `overrides` record without the old agent's stamps. */
export function withoutBaseVersions(record: MemberRecord): MemberRecord {
  return patchRecord(record, { [OVERRIDE_BASE_VERSIONS]: undefined });
}

// -- What comes from the base agent, and what this crew overrides --------

/**
 * Where a facet's value comes from, as the panel has to say it out loud.
 *
 * - `standalone` — this member references no agent, so there is nothing to
 *   inherit and nothing to override. No chip: a state with one possible value
 *   is noise.
 * - `base` — the member leaves the field alone and the referenced agent
 *   supplies it at build time.
 * - `own` — the member sets it itself, and the agent's value does not apply.
 */
export type MemberFacetOrigin = 'standalone' | 'base' | 'own';

/** The facets `_AGENT_INHERITED_FIELDS` can supply, grouped the way the panel
 *  groups them. `policies` is deliberately absent — see `POLICIES_ARE_ADDITIVE`. */
export type InheritableFacet = 'instructions' | 'model' | 'tools' | 'skills' | 'persona';

/**
 * Policies do not belong in the type above and this is the note that says why,
 * so nobody adds them later "for symmetry".
 *
 * `_resolve_member_prompt_parts` ends with
 * `_merge_policies(crew, member.policies, own, mandatory)`: the crew's policies,
 * whatever the member inherited from its agent, the member's own `policy_ids`,
 * and every workspace-mandatory policy — concatenated, de-duplicated by
 * content. A member's policies are therefore **added to** what already binds
 * it, never instead of. An "Overridden here" chip over that list would be a
 * lie in the one section where a lie is a governance bug.
 */
export const POLICIES_ARE_ADDITIVE = true;

/**
 * Which facet a member sets for itself, and which it takes from its base agent.
 *
 * Every rule below is `_resolve_member_agents` read back: it copies a field
 * from the agent only when the key is **absent** from the member (precedence is
 * `model_fields_set`, not truthiness), so presence — not value — is the whole
 * question. `'instructions' in member` is the literal test, and a member whose
 * instructions are `''` is overriding with a blank, which is a thing an author
 * may legitimately mean.
 *
 * Two facets are not a plain key check, because two later passes run over the
 * inherited value:
 *
 * - **tools.** The UI authors `tool_ids` and never writes `tools`, so `tools`
 *   is essentially always absent and always inherited. `_resolve_member_tool_ids`
 *   then REPLACES it — but only for a member whose `tool_ids` is *non-empty*
 *   (`if member.tool_ids` is falsy for `[]`). So removing a member's last tool
 *   does not leave it with none: it hands the field back to the agent. That is
 *   the runtime's behaviour, and the panel's job is to say so rather than
 *   report "Nothing attached".
 * - **persona.** `persona` holds resolved content and is what inherits;
 *   `persona_id` is what the author picks, and it only wins when non-empty.
 */
export function memberFacetOrigin(
  member: MemberRecord,
  facet: InheritableFacet,
): MemberFacetOrigin {
  return facetOrigin(member, facet, memberAgentId(member) !== null);
}

/**
 * `memberFacetOrigin` for a record whose base agent is named elsewhere — the
 * crew lead's `overrides`, whose base is the lead node's own
 * `agent_id`. `_apply_lead_overrides` reads the record by the member's rules,
 * so the answer is the same function of the same keys.
 */
export function facetOrigin(
  record: MemberRecord,
  facet: InheritableFacet,
  hasBase: boolean,
): MemberFacetOrigin {
  if (!hasBase) return 'standalone';
  return facetIsOwn(record, facet) ? 'own' : 'base';
}

/** Built-ins inherit like the other `_AGENT_INHERITED_FIELDS`: the key's
 *  presence is the whole question. */
export function builtinsOrigin(record: MemberRecord, hasBase: boolean): MemberFacetOrigin {
  if (!hasBase) return 'standalone';
  return 'builtin_tools' in record ? 'own' : 'base';
}

/**
 * Remove one tool from the list a record is *using* — its own, or the base
 * agent's it inherits — as the record's own list. Ending at none must
 * say none: an empty `tool_ids` alone hands the field back to the agent.
 */
export function withoutToolPatch(using: readonly string[], toolId: string): Partial<MemberRecord> {
  const next = using.filter((id) => id !== toolId);
  return next.length ? { tool_ids: next, tools: undefined } : noToolsPatch();
}

/** Add tools to the list a record is using, so adding one under a base agent
 *  keeps the agent's and adds to them rather than replacing them. */
export function withToolsPatch(
  using: readonly string[],
  toolIds: readonly string[],
): Partial<MemberRecord> {
  return { tool_ids: [...using, ...toolIds.filter((id) => !using.includes(id))], tools: undefined };
}

/** The skills counterparts. `skills: []` is already an explicit "none". */
export function withoutSkillPatch(using: readonly string[], skillId: string): Partial<MemberRecord> {
  return { skills: using.filter((id) => id !== skillId) };
}

export function withSkillsPatch(
  using: readonly string[],
  skillIds: readonly string[],
): Partial<MemberRecord> {
  return { skills: [...using, ...skillIds.filter((id) => !using.includes(id))] };
}

/** Apply a member-shaped patch to a record: an `undefined` value deletes the
 *  key, which is what hands a field back to the base agent. The rule
 *  `applyMemberEdit` applies to a member, for the lead's `overrides`. */
export function patchRecord(record: MemberRecord, patch: Partial<MemberRecord>): MemberRecord {
  const next: MemberRecord = { ...record, ...patch };
  for (const key of Object.keys(patch)) {
    if (patch[key] === undefined) delete next[key];
  }
  return next;
}

function facetIsOwn(member: MemberRecord, facet: InheritableFacet): boolean {
  switch (facet) {
    case 'instructions':
      return 'instructions' in member;
    case 'model':
      return 'model_profile' in member || 'model_tier' in member;
    case 'tools':
      return 'tools' in member || memberToolIds(member).length > 0;
    case 'skills':
      return 'skills' in member;
    case 'persona':
      return 'persona' in member || memberPersonaId(member) !== null;
  }
}

/**
 * Hand a facet back to the base agent — the patch behind "Reset to base".
 *
 * Every value is `undefined`, i.e. delete the key (see `applyMemberEdit`).
 * `tools` and `persona` clear the pair, not just the id: leaving the content
 * key behind would go on blocking inheritance and the reset would appear to do
 * nothing.
 */
export function resetFacetPatch(facet: InheritableFacet): Partial<MemberRecord> {
  switch (facet) {
    case 'instructions':
      return { instructions: undefined };
    case 'model':
      return { model_profile: undefined, model_tier: undefined };
    case 'tools':
      return { tool_ids: undefined, tools: undefined };
    case 'skills':
      return { skills: undefined };
    case 'persona':
      return { persona_id: undefined, persona: undefined };
  }
}

/**
 * "No tools at all" — the counterpart to the trap in `memberFacetOrigin`'s
 * note. `tool_ids: []` alone means "nothing to replace the inherited set
 * with"; the explicit empty `tools` is what stops the agent's set arriving in
 * the first place. Offered only where there is a base agent to refuse.
 */
export function noToolsPatch(): Partial<MemberRecord> {
  return { tool_ids: [], tools: [] };
}

/** Likewise for skills — but `skills` is the authored key itself, so an empty
 *  array is already the explicit refusal and this is just its name. */
export function noSkillsPatch(): Partial<MemberRecord> {
  return { skills: [] };
}

/** Every section a crew record can override, as the panel's switches name
 *  them: the inheritable facets plus built-in tools (whose key is the whole
 *  question — see `builtinsOrigin`). */
export type CrewFacet = InheritableFacet | 'builtin_tools';

export const CREW_FACETS: readonly CrewFacet[] = [
  'instructions',
  'model',
  'builtin_tools',
  'tools',
  'skills',
  'persona',
];

/**
 * Which version of the base agent each overridden section started from,
 * so the panel can say when the agent has changed that section since. An
 * editor-only key: `MemberConfig` ignores keys it does not declare, so the
 * harness never reads it (pinned by `test_harness`).
 */
export const OVERRIDE_BASE_VERSIONS = 'override_base_versions';

export function overrideBaseVersions(record: MemberRecord): Partial<Record<CrewFacet, number>> {
  const raw = record[OVERRIDE_BASE_VERSIONS];
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return {};
  const out: Partial<Record<CrewFacet, number>> = {};
  for (const facet of CREW_FACETS) {
    const value = (raw as Record<string, unknown>)[facet];
    if (typeof value === 'number') out[facet] = value;
  }
  return out;
}

/** Record that `facet` was overridden starting from base version `version`.
 *  No version (the agent has not loaded) records nothing: no note, never a
 *  wrong one. */
export function stampBaseVersionPatch(
  record: MemberRecord,
  facet: CrewFacet,
  version: number | undefined,
): Partial<MemberRecord> {
  if (version === undefined) return {};
  return { [OVERRIDE_BASE_VERSIONS]: { ...overrideBaseVersions(record), [facet]: version } };
}

/** Forget `facet`'s starting version — with its reset. The key goes once
 *  nothing is left in it, so a record with no overrides carries no residue. */
export function clearBaseVersionPatch(
  record: MemberRecord,
  facet: CrewFacet,
): Partial<MemberRecord> {
  const rest = overrideBaseVersions(record);
  delete rest[facet];
  return { [OVERRIDE_BASE_VERSIONS]: Object.keys(rest).length ? rest : undefined };
}

/** Hand one section back to the base agent, starting version and all. */
export function followBasePatch(record: MemberRecord, facet: CrewFacet): Partial<MemberRecord> {
  const reset = facet === 'builtin_tools' ? { builtin_tools: undefined } : resetFacetPatch(facet);
  return { ...reset, ...clearBaseVersionPatch(record, facet) };
}

/** *Use base* for the whole agent: every section back at once, as one patch
 *  so it is one undo step. Policies are untouched — they only add. */
/**
 *  Save as new agent, for a member: point it at the agent that now holds
 * its changes and drop every override key (policies included, since the new
 * agent carries them), so each section reads **Use base**. One patch, so one
 * undo step; undo leaves the new agent in place.
 */
export function savedAsAgentPatch(agentId: string): Partial<MemberRecord> {
  return {
    ...Object.fromEntries(OVERRIDE_KEYS.map((key) => [key, undefined])),
    [OVERRIDE_BASE_VERSIONS]: undefined,
    ...setAgentPatch(agentId),
  };
}

export function followBaseForAllPatch(): Partial<MemberRecord> {
  return {
    ...resetFacetPatch('instructions'),
    ...resetFacetPatch('model'),
    ...resetFacetPatch('tools'),
    ...resetFacetPatch('skills'),
    ...resetFacetPatch('persona'),
    builtin_tools: undefined,
    [OVERRIDE_BASE_VERSIONS]: undefined,
  };
}

/** The fields of an agent version a section reads, enough to tell whether the
 *  agent changed *that section* between two versions. */
export interface AgentFacetSource {
  instructions: string;
  model_profile_name: string | null;
  model_tier: string | null;
  persona_id: string | null;
  skill_version_ids: string[];
  tool_ids: string[];
  builtin_tools?: { id: string; allow_autonomous?: boolean }[];
}

/** One section's value in an agent version, as a comparable string. Lists are
 *  sorted: reordering is not a change anyone needs telling about. */
export function agentFacetValue(agent: AgentFacetSource, facet: CrewFacet): string {
  switch (facet) {
    case 'instructions':
      return agent.instructions;
    case 'model':
      return JSON.stringify([agent.model_profile_name, agent.model_tier]);
    case 'tools':
      return JSON.stringify([...agent.tool_ids].sort());
    case 'skills':
      return JSON.stringify([...agent.skill_version_ids].sort());
    case 'persona':
      return agent.persona_id ?? '';
    case 'builtin_tools':
      return JSON.stringify(
        [...(agent.builtin_tools ?? [])]
          .map((entry) => [entry.id, entry.allow_autonomous ?? false])
          .sort(),
      );
  }
}

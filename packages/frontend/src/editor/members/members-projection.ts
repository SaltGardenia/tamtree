/**
 * members-projection — crew members ⇄ canvas nodes, as an editor-side
 * projection only (`params.members` on the Agent root node stays the
 * single source of truth; nothing here becomes a real flow node).
 *
 * This is the Phase-2 keystone, modeled on `expression-pills.ts`: a pure,
 * React-free correctness core with a round-trip LAW that everything else
 * renders around.
 *
 *   projectMembers(agent)     — "parse":   members JSON → synthetic nodes/edges
 *   membersFromNodes(nodes)   — "serialize": synthetic nodes → members JSON
 *
 * ⛔ round-trip law: `membersFromNodes(projectMembers(agent).memberNodes)`
 * with zero edits is byte-identical to `agent.params.members`. It holds by
 * construction — each member object is carried **by reference**, never cloned
 * or normalized — so key order and unknown keys (a future `MemberConfig` may
 * gain fields like the `tools`/`skills` without this editor knowing) survive
 * untouched. The mutation helpers (`applyMemberEdit`/`addMember`/`removeMember`)
 * each return a new Agent node with **only** the touched member replaced; every
 * other member keeps its reference, so an edit changes exactly one entry.
 *
 * Members carry no canvas layout: positions are a deterministic auto-layout
 * derived from the Agent node's position (a `ui` key inside member JSON would
 * leak into the runtime `MemberConfig`, so it is forbidden — see 02-phase2).
 */

import { memberSkillCount, memberToolCount } from './member-capabilities';
import type { NodeInstance } from '../types';

/** A single crew member, treated as OPAQUE: this module only reads a few known
 *  keys to render the node chip and never rewrites the object, so unknown keys
 *  round-trip untouched. Mirrors the harness `MemberConfig`, but intentionally
 *  permissive (`[key: string]: unknown`) for forward-compatibility. */
export interface MemberRecord {
  name?: unknown;
  description?: unknown;
  instructions?: unknown;
  model_profile?: unknown;
  model_tier?: unknown;
  tools?: unknown;
  skills?: unknown;
  [key: string]: unknown;
}

/** One member as the canvas sees it. `member` is the ORIGINAL member object,
 *  carried by reference — the source of truth. The other fields are derived,
 *  read-only views for the node chip; editing goes back through the mutation
 *  helpers, never by writing these. */
export interface SyntheticMemberNode {
  /** Deterministic synthetic id: `member:{agentNodeId}:{index}`. */
  id: string;
  agentNodeId: string;
  index: number;
  position: { x: number; y: number };
  // -- derived display (never a source of truth) --
  name: string;
  description: string;
  toolCount: number;
  skillCount: number;
  /** The opaque, reference-preserved member object from `params.members`. */
  member: MemberRecord;
}

/** The lead → member "delegates to" edge (demo style). Not hand-connectable —
 *  that constraint is applied when these are adapted to React Flow edges. */
export interface SyntheticDelegateEdge {
  /** `delegate:{agentNodeId}:{index}`. */
  id: string;
  source: string; // the Agent (lead) node id
  target: string; // the member node id
  label: 'delegates to';
}

export interface MembersProjection {
  memberNodes: SyntheticMemberNode[];
  delegateEdges: SyntheticDelegateEdge[];
}

export const MEMBERS_PARAM = 'members';
/** The lead's member-shaped record of what this crew changes about its
 *  agent (`_apply_lead_overrides`). */
export const LEAD_OVERRIDES_PARAM = 'overrides';
/** The agent version Publish pins beside an `agent_id`, on a node's
 *  params or a member entry. Only published versions carry it. */
export const AGENT_PIN_PARAM = 'agent_version_id';
/** The Composer's "create this agent" record, on the lead's params or a
 *  member entry. Applying the turn's change swaps it for an `agent_id`
 *  (`createComposerAgents`), so the document never holds one. */
export const NEW_AGENT_PARAM = 'new_agent';
export const DELEGATE_EDGE_LABEL = 'delegates to' as const;

/**
 * Auto-layout: members fan out to the right of the lead, vertically centred on
 * it. Re-pitched, because a member stopped being a 180px card and
 * became a `TILE_SIZE` tile with a two-line label under it.
 *
 * **320 → 220 across.** The old gap had to clear a 180px-wide card. What has to
 * clear now is the *label*, which is the widest thing either node draws:
 * `NODE_LABEL_MAX_CLASS` is 150px, centred on a 60px tile, so a name reaches
 * 45px past each edge. The lead's label ends at `+105` and a member's begins at
 * `offset − 45`, which puts the collision at 150 — 220 leaves 70px of clear
 * ground and still enough edge for the "delegates to" chip to sit on.
 *
 * **140 → 120 down.** A member's drawn height is the tile plus its label stack:
 * 60 + 10 + a name and one meta line ≈ 100px. 120 is that plus a gap; 140 was
 * pitched against a card whose height varied with its description.
 */
const MEMBER_OFFSET_X = 220;
const MEMBER_SPACING_Y = 120;

/**
 * Where the member at `index` of `total` sits, given the lead's position.
 *
 * Exported because two callers need the same answer and neither can be the
 * other's: `projectMembers` places the real members, and `crewMemberGraph`
 * places the ghost at the slot the *first* member will take — the whole
 * point of the ghost being that the member then appears exactly where it stood.
 * Two copies of this arithmetic is two chances for it to be one pitch out.
 */
export function memberSlot(
  [ax, ay]: readonly [number, number],
  index: number,
  total: number,
): { x: number; y: number } {
  return {
    x: ax + MEMBER_OFFSET_X,
    y: ay + (index - (total - 1) / 2) * MEMBER_SPACING_Y,
  };
}

export function memberNodeId(agentNodeId: string, index: number): string {
  return `member:${agentNodeId}:${index}`;
}

export function delegateEdgeId(agentNodeId: string, index: number): string {
  return `delegate:${agentNodeId}:${index}`;
}

/** True for a synthetic member node / delegate edge id — re-exported from
 *  `projection-ids`, which owns every prefix `graphToFlow` strips and
 *  imports nothing, so the strip can reach it without a cycle. */
export { isSyntheticMemberId } from '../projection-ids';

/** The members array from an Agent node's params, or `[]` when the param is
 *  absent or not an array (a mid-edit raw-JSON string, say — the JSON editor
 *  owns that state; the canvas simply shows no member nodes until it parses). */
function readMembers(agentNode: NodeInstance): MemberRecord[] {
  const raw = agentNode.params[MEMBERS_PARAM];
  return Array.isArray(raw) ? (raw as MemberRecord[]) : [];
}

function asString(value: unknown): string {
  return typeof value === 'string' ? value : '';
}

/** A non-object member (the law is total over malformed JSON) has no
 *  capabilities to count; anything else defers to the shared derivation, which
 *  mirrors the runtime's `tool_ids`-wins precedence. */
function asRecord(member: MemberRecord): MemberRecord {
  return member !== null && typeof member === 'object' ? member : {};
}

/**
 * Project the Agent node's members into synthetic canvas nodes + "delegates to"
 * edges. Deterministic in the Agent node alone: same input → same ids and
 * positions. Non-object entries are still projected (opaque) so the round-trip
 * law is total — display fields just fall back to empty.
 */
export function projectMembers(agentNode: NodeInstance): MembersProjection {
  const members = readMembers(agentNode);
  const [ax, ay] = agentNode.position;
  const memberNodes: SyntheticMemberNode[] = members.map((member, index) => ({
    id: memberNodeId(agentNode.id, index),
    agentNodeId: agentNode.id,
    index,
    position: memberSlot([ax, ay], index, members.length),
    name: asString(member?.name),
    description: asString(member?.description),
    toolCount: memberToolCount(asRecord(member)),
    skillCount: memberSkillCount(asRecord(member)),
    member,
  }));
  const delegateEdges: SyntheticDelegateEdge[] = memberNodes.map((node) => ({
    id: delegateEdgeId(agentNode.id, node.index),
    source: agentNode.id,
    target: node.id,
    label: DELEGATE_EDGE_LABEL,
  }));
  return { memberNodes, delegateEdges };
}

/** The inverse of `projectMembers`: collect the opaque member objects back out
 *  of the synthetic nodes, in node order. The `project → serialize` composition
 *  is identity for untouched members. */
export function membersFromNodes(nodes: readonly SyntheticMemberNode[]): MemberRecord[] {
  return nodes.map((node) => node.member);
}

/** Index encoded in a member id that belongs to `agentNodeId`. Throws on a
 *  foreign or malformed id — passing one is a programming error, not a state
 *  the UI can reach, so we surface it rather than silently no-op. */
function indexFromMemberId(memberId: string, agentNodeId: string): number {
  const prefix = `member:${agentNodeId}:`;
  if (!memberId.startsWith(prefix)) {
    throw new Error(`member id ${JSON.stringify(memberId)} does not belong to ${agentNodeId}`);
  }
  const rest = memberId.slice(prefix.length);
  const index = Number(rest);
  if (!Number.isInteger(index) || index < 0 || String(index) !== rest) {
    throw new Error(`member id ${JSON.stringify(memberId)} has no valid index`);
  }
  return index;
}

/** Return `agentNode` with its `members` param replaced. New params object and
 *  new members array; callers commit this like any other param change so it
 *  flows through the existing undo/redo history as one entry. */
function withMembers(agentNode: NodeInstance, members: MemberRecord[]): NodeInstance {
  return { ...agentNode, params: { ...agentNode.params, [MEMBERS_PARAM]: members } };
}

/** Only a plain object can be spread safely — spreading a string or array
 *  copies its INDICES as keys (`{...'ab'}` → `{"0":"a","1":"b"}`), which would
 *  corrupt a malformed member on edit. Projection keeps such entries opaque
 *  (law totality); an edit REPLACES them with just the patch — a repair, since
 *  the runtime rejects non-object members anyway. */
function asEditableBase(entry: MemberRecord): MemberRecord {
  return entry !== null && typeof entry === 'object' && !Array.isArray(entry) ? entry : {};
}

/**
 * Edit one member: spread the existing entry and overlay `patch`, so untouched
 * keys keep their value AND position, an existing key updates in place, and a
 * new key appends (standard object-spread order — the same rule the raw-JSON
 * editor would follow by hand). Every OTHER member keeps its reference, so only
 * this entry's JSON changes. Throws on an out-of-range or foreign id.
 *
 * ## A patch value of `undefined` DELETES the key
 *
 * Overlaying was the only thing this could do, and that made one edit
 * inexpressible: putting a field back under the base agent's control. The
 * runtime decides inheritance on **key presence** (`model_fields_set`, see
 * `_resolve_member_agents`), so a member that has ever been given its own
 * instructions could never go back to reading the agent's — the closest the
 * panel could get was writing `''`, which the runtime reads as "the author
 * deliberately blanked this" and is the opposite of what was asked for. The
 * same trap is why `addMember` may not seed `instructions: ''`; the warning on
 * that function is the same fact from the other side.
 *
 * So `undefined` means *unset*, not "write undefined": the key is removed and
 * the field inherits again. It is spelled this way rather than as a second
 * `unset: string[]` argument because a patch is already the vocabulary every
 * caller speaks, and one call must be able to both set and unset (picking a
 * persona sets `persona_id` and unsets the inherited-blocking `persona` in the
 * same commit, which is one undo step).
 *
 * `JSON.stringify` would have dropped an `undefined` value anyway; deleting it
 * here means the *in-memory* record agrees with what will be serialized, so
 * `'instructions' in member` — which is what every inheritance read asks — is
 * true only when the key really is there.
 */
export function applyMemberEdit(
  agentNode: NodeInstance,
  memberId: string,
  patch: Partial<MemberRecord>,
): NodeInstance {
  const index = indexFromMemberId(memberId, agentNode.id);
  const members = readMembers(agentNode);
  if (index >= members.length) {
    throw new Error(`member index ${index} out of range (${members.length} members)`);
  }
  const next = members.slice();
  const edited: MemberRecord = { ...asEditableBase(members[index]), ...patch };
  for (const key of Object.keys(patch)) {
    if (patch[key] === undefined) delete edited[key];
  }
  next[index] = edited;
  return withMembers(agentNode, next);
}

/**
 * Append a blank member with the given name. The other members keep their
 * references. The harness fills every other `MemberConfig` field from its
 * defaults.
 *
 * ⚠️ A new member carries ONLY the fields that are its own and are never
 * inherited — `name` and `description` (the lead addresses members by member
 * name). It must NOT seed `instructions`, even blank. `_resolve_member_agents`
 * decides inheritance on *key presence* (`model_fields_set`), so a seeded
 * `instructions: ''` reads as "the author deliberately blanked this" and
 * silently suppresses the referenced agent's instructions — while model,
 * persona, skills, tools and policies all inherit. Picking "Based on: Billing
 * Specialist" would give you a member with everything of that agent except the
 * one thing it mostly IS. Confirmed against the runtime before the fix;
 * `test_ui_shaped_member_inherits_the_agents_instructions` guards it there,
 * and clearing the textarea by hand still writes the key, so a *deliberate*
 * blank keeps working exactly as designed.
 */
export function addMember(
  agentNode: NodeInstance,
  name: string,
  /** What the card carries over — the member's description, and the
   *  agent reference itself (required since: every member is based on an
   *  agent). `agent_id` is the one *extra* key a seeded
   *  member may hold, and it is safe for the reason the warning above is a
   *  warning: presence of `agent_id` is what turns inheritance **on**, where
   *  presence of `instructions` is what turns part of it off. A seeded member
   *  is therefore "this agent, in this crew", never a copy of it. */
  seed: { description?: string; agentId: string },
): NodeInstance {
  // Every member is based on an agent — there is no agent-less entry to
  // write.
  const member: MemberRecord = {
    name,
    description: seed.description ?? '',
    agent_id: seed.agentId,
  };
  return withMembers(agentNode, [...readMembers(agentNode), member]);
}

/** Drop one member. Remaining members keep their references (their synthetic
 *  ids shift on re-projection, which is expected). Throws on a bad id. */
export function removeMember(agentNode: NodeInstance, memberId: string): NodeInstance {
  const index = indexFromMemberId(memberId, agentNode.id);
  const members = readMembers(agentNode);
  if (index >= members.length) {
    throw new Error(`member index ${index} out of range (${members.length} members)`);
  }
  return withMembers(
    agentNode,
    members.filter((_, i) => i !== index),
  );
}

/**
 * What an attached capability looks like as a row, and how each catalog kind
 * maps into one. Pure and React-free so the badge mapping —
 * the part that decides whether a user sees "Read-only" or "Suspended — won't
 * run" — is unit-testable without mounting anything.
 *
 * Rows are built from **form state ids**, not from the loaded agent: a tool the
 * user just picked has no server summary yet, and one they just removed must
 * disappear before Save. `buildAttachmentItems` therefore resolves ids through a
 * lookup and falls back to an "Unavailable" row for anything it cannot name —
 * which is also what a reference to a since-deleted item would look like.
 */

import type { AgentKnowledgeSummary, AgentSkillSummary, AgentToolSummary } from '../../lib/api/agents';
import type { KnowledgeBase } from '../../lib/api/knowledge';
import type { Policy } from '../../lib/api/policies';
import type { Skill } from '../../lib/api/skills';
import type { Tool } from '../../lib/api/tools';

/** Badge tones map onto the product's soft/ink token pairs. */
export type AttachmentBadgeTone = 'neutral' | 'warn' | 'danger';

export interface AttachmentBadge {
  label: string;
  tone: AttachmentBadgeTone;
}

export interface AttachmentItem {
  /** The id held in form state — tool id, skill *version* id, or KB id. */
  id: string;
  name: string;
  /** Plain-language second line: what it does, or where it comes from. */
  detail?: string;
  /** Where it came from: "via GitHub", "Built-in", "Workflow". */
  source?: string;
  badge?: AttachmentBadge;
  /** Read-only key/value rows for the detail popover. */
  facts?: { label: string; value: string }[];
  /**
   * The attached-rows list's own grouping key (issue 8 follow-up — the
   * attached list reads as one cluster per MCP server, the same taxonomy the
   * picker's browse mode already uses). Omit for kinds with no natural group
   * (skills, knowledge, policies) — `AttachmentSection` renders a flat list
   * when nothing in it carries a `groupId`.
   */
  groupId?: string;
  /** Label for `groupId`'s cluster heading, e.g. a server's name or "Built-in". */
  groupLabel?: string;
  /** Gate-bearing (hil-gate-triage phase 3): true for a side-effecting tool,
   *  which is the only kind that can carry an autonomy switch. A read-only
   *  row leaves this unset so its `AttachmentSection` renders no switch at
   *  all — see `withAutonomy` and `AgentConfigSections`' `rowControl`. */
  gated?: boolean;
}

/**
 * The attached-rows list's own "no server behind it" bucket. Deliberately the
 * same literal as `tool-picker.ts`'s `BUILT_IN_GROUP_ID` (both ultimately
 * mirror the server's own `?mcp_server_id=none` filter sentinel) rather than
 * importing it — that file already imports from this one, and a real MCP
 * server's id is a uuid, so it can never collide with the literal `'none'`.
 * Keeping the two in sync matters: `AttachmentSection`'s "Add" shortcut on
 * the Built-in group passes this id straight to `PickerDialog`'s
 * `autoExpandGroupId`, which only matches a group whose `PickerGroup.id` is
 * the picker's own sentinel.
 */
export const BUILT_IN_ITEM_GROUP = 'none';

const KIND_SOURCE: Record<string, string> = {
  native: 'Built-in',
  mcp_external: 'Connected app',
  community: 'Community',
  workflow: 'Workflow',
};

/** Where a tool comes from, in the user's words rather than the enum's. */
export function toolSource(tool: {
  kind: string;
  mcp_server_name?: string | null;
}): string {
  if (tool.mcp_server_name) return `via ${tool.mcp_server_name}`;
  return KIND_SOURCE[tool.kind] ?? tool.kind;
}

/** The badge a granted side-effecting tool shows. One constant, because
 *  `toolBadge` and `withAutonomy` both reach for it and the two must never
 *  say different things about the same state. */
const AUTONOMOUS_BADGE: AttachmentBadge = { label: 'Runs without asking', tone: 'warn' };

/**
 * The single badge a tool row shows. Status decay outranks risk: a suspended
 * tool will not run at all, so saying "asks for approval" would be a lie —
 * which is also why the `allow_autonomous` grant (hil-gate-triage phase 3) is
 * checked only after both decay branches: a grant on a suspended or
 * needs-review tool still won't run, so the decay copy must keep winning.
 */
export function toolBadge(tool: {
  side_effecting: boolean;
  review_status: string;
  /** The per-attachment opt-out — only meaningful when `side_effecting`. */
  allow_autonomous?: boolean;
}): AttachmentBadge {
  if (tool.review_status === 'suspended') {
    return { label: 'Suspended — won’t run', tone: 'danger' };
  }
  if (tool.review_status === 'pending_review') {
    return { label: 'Changed — needs review', tone: 'danger' };
  }
  if (tool.side_effecting && tool.allow_autonomous) return AUTONOMOUS_BADGE;
  if (tool.side_effecting) return { label: '✋ Approval required', tone: 'warn' };
  return { label: 'Read-only', tone: 'neutral' };
}

export function skillBadge(skill: { scan_status: string }): AttachmentBadge | undefined {
  if (skill.scan_status === 'pending') return { label: 'Still being checked', tone: 'warn' };
  if (skill.scan_status === 'quarantined') return { label: 'Quarantined', tone: 'danger' };
  return undefined; // clean — the row's "safety-checked" detail line says it
}

export function toolItem(tool: AgentToolSummary | Tool): AttachmentItem {
  return {
    id: tool.id,
    name: tool.name,
    detail: tool.description || (tool.side_effecting ? 'Acts on your systems' : 'Reads only'),
    source: toolSource(tool),
    // Deliberately built from `side_effecting`/`review_status` only, never a
    // loaded `allow_autonomous` — the badge must track the *form's* live
    // grant, not the summary from before the last save. `withAutonomy` below
    // is what layers that on; see `AgentConfigSections`' `toolRows` mapping.
    badge: toolBadge(tool),
    gated: tool.side_effecting,
    groupId: tool.mcp_server_id ?? BUILT_IN_ITEM_GROUP,
    groupLabel: tool.mcp_server_name ?? 'Built-in',
    facts: [
      { label: 'Source', value: toolSource(tool) },
      {
        label: 'Risk',
        value: tool.side_effecting
          ? 'Performs a real action — pauses for your approval'
          : 'Read-only — runs without asking',
      },
      { label: 'Status', value: tool.review_status.replace('_', ' ') },
    ],
  };
}

/**
 * Layer the agent form's *live* `allow_autonomous` state onto an already-built
 * tool row (hil-gate-triage phase 3) — the badge and the popover's "Risk" fact
 * must reflect what the user just toggled, not the summary from the last
 * load, or the badge would stay stale until Save.
 *
 * A row whose badge already reads as status decay (`critical` tone: suspended
 * or needs-review) is returned unchanged — decay keeps outranking a grant,
 * same order `toolBadge` itself uses. A read-only row (`gated` unset) is also
 * returned unchanged: it was never gated, so a grant means nothing on it.
 */
export function withAutonomy(item: AttachmentItem, allowAutonomous: boolean): AttachmentItem {
  if (!item.gated || !allowAutonomous || item.badge?.tone === 'danger') return item;
  return {
    ...item,
    badge: AUTONOMOUS_BADGE,
    facts: item.facts?.map((fact) =>
      fact.label === 'Risk'
        ? {
            ...fact,
            value: 'Performs a real action — you have allowed this agent to run it without asking',
          }
        : fact,
    ),
  };
}

export function skillItem(skill: AgentSkillSummary | Skill): AttachmentItem {
  const status =
    skill.scan_status === 'clean'
      ? '✓ safety-checked'
      : skill.scan_status === 'pending'
        ? '🔍 still being checked'
        : 'quarantined — won’t be used';
  return {
    id: skill.skill_version_id,
    name: skill.name,
    detail: `v${skill.version} · ${status}`,
    badge: skillBadge(skill),
    facts: [
      { label: 'Pinned version', value: `v${skill.version}` },
      { label: 'Safety scan', value: skill.scan_status },
    ],
  };
}

export function knowledgeItem(kb: AgentKnowledgeSummary | KnowledgeBase): AttachmentItem {
  const documents = 'document_count' in kb ? kb.document_count : undefined;
  return {
    id: kb.id,
    name: kb.name,
    detail:
      documents === undefined
        ? 'Consulted when the agent needs facts'
        : `${documents} ${documents === 1 ? 'document' : 'documents'}`,
  };
}

/** Advisory policies dropped the always-visible checkbox list for
 *  the same attached-rows + picker pattern tools/skills/knowledge use.
 *  Mandatory policies stay a separate render-only list — this mapper
 *  is only ever called on the advisory subset. */
export function policyItem(policy: Policy): AttachmentItem {
  return {
    id: policy.id,
    name: policy.name,
    detail: `v${policy.version}`,
  };
}

/** A row for an id whose details are still on their way. Distinct from
 *  `unavailableItem` on purpose: "no longer exists — remove it" is a claim, and
 *  making it because a request has not landed yet would be a lie. */
export function pendingItem(id: string): AttachmentItem {
  return { id, name: '…', detail: 'Loading' };
}

/** A row for an id nothing can name — a deleted or no-longer-visible item. */
export function unavailableItem(id: string): AttachmentItem {
  return {
    id,
    name: 'Unavailable',
    detail: 'This item no longer exists — remove it.',
    badge: { label: 'Unavailable', tone: 'danger' },
  };
}

/**
 * Resolve the ids held in form state into rows, in form order. Anything the
 * lookup cannot name becomes an `unavailableItem` rather than vanishing —
 * silently dropping an id the agent still carries would hide a real problem.
 */
export function buildAttachmentItems(
  ids: string[],
  lookup: ReadonlyMap<string, AttachmentItem>,
): AttachmentItem[] {
  return ids.map((id) => lookup.get(id) ?? unavailableItem(id));
}

/** Index items by id, for `buildAttachmentItems`. */
export function itemLookup(items: AttachmentItem[]): Map<string, AttachmentItem> {
  return new Map(items.map((item) => [item.id, item]));
}

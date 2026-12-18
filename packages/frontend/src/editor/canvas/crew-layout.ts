/**
 * crew-layout — where a crew member sits once somebody has moved it.
 *
 * A member's position has always been derived: `memberSlot` fans the members
 * out to the right of the lead and centres them on it, and that is the *only*
 * answer the projection can give, because a member has nowhere to record one.
 * `members-projection.ts`'s header says why, and the reason has not changed —
 * a `ui` key inside a member object would leak straight into the runtime's
 * `MemberConfig`, and `FlowDefinition` is `extra="forbid"` all the way down, so
 * there is no top-level `ui` either. The document cannot hold this.
 *
 * So the *editor* holds it, per user per flow, the same scope and the same
 * storage `useFocusMode` uses. The trade is stated plainly: a member you drag
 * stays where you put it in your browser, and a teammate opening the same crew
 * sees the auto-layout. That is the honest cost of the constraint above, and it
 * is a canvas arrangement rather than part of the workflow — nothing about what
 * the crew *does* is recorded here.
 *
 * **Offsets from the lead, never absolute positions.** A member is drawn as
 * something the lead delegates to, and dragging one must not cut that tie: move
 * the lead and its whole crew comes with it, placed members included, exactly as
 * they did before anyone dragged anything. Storing absolutes would leave a
 * dragged member standing in the field the lead used to be in.
 *
 * Pure and React-free apart from the one hook at the foot, so the arithmetic is
 * unit-testable without a canvas — `member-dims.ts`'s rule.
 */

import { useCallback, useState } from 'react';

import { readCrewLayout, writeCrewLayout } from '../editor-prefs';

/** Where a member was dropped, relative to its lead's position. */
export interface MemberOffset {
  dx: number;
  dy: number;
}

/** Placed members, keyed by synthetic member id (`member:{lead}:{index}`).
 *  A member with no entry is at its auto-layout slot, which is most of them. */
export type CrewLayout = Record<string, MemberOffset>;

export const EMPTY_CREW_LAYOUT: CrewLayout = {};

/** Where a member is actually drawn: its dropped offset from the lead if it has
 *  one, else the slot the projection gave it. */
export function memberPosition(
  slot: { x: number; y: number },
  leadPosition: readonly [number, number],
  offset: MemberOffset | undefined,
): { x: number; y: number } {
  return offset ? { x: leadPosition[0] + offset.dx, y: leadPosition[1] + offset.dy } : slot;
}

/** Record a drop. Returns the SAME reference when the offset is unchanged —
 *  this feeds the display graph, and a fresh object per mouse-move frame would
 *  re-project the whole crew for a position that did not move. */
export function withMemberPlaced(
  layout: CrewLayout,
  memberId: string,
  leadPosition: readonly [number, number],
  position: { x: number; y: number },
): CrewLayout {
  const dx = position.x - leadPosition[0];
  const dy = position.y - leadPosition[1];
  const current = layout[memberId];
  if (current && current.dx === dx && current.dy === dy) return layout;
  return { ...layout, [memberId]: { dx, dy } };
}

/**
 * Forget a placed member, and **shift its higher siblings down one**.
 *
 * Member ids carry the member's index (`member:agent_1:2`), so removing the
 * member at index 1 renumbers everything after it — and a layout keyed on the
 * old numbering would silently hand member 2's position to what used to be
 * member 3. Called from the one place a member is removed, which is the only
 * place that knows a removal happened at all.
 */
export function withMemberRemoved(layout: CrewLayout, memberId: string): CrewLayout {
  const parsed = parseMemberId(memberId);
  if (!parsed) return layout;
  const next: CrewLayout = {};
  let changed = false;
  for (const [id, offset] of Object.entries(layout)) {
    const entry = parseMemberId(id);
    if (!entry || entry.agentNodeId !== parsed.agentNodeId) {
      next[id] = offset; // another lead's member (or a malformed key): untouched
      continue;
    }
    if (entry.index === parsed.index) {
      changed = true; // the removed member: dropped
      continue;
    }
    if (entry.index > parsed.index) {
      next[`member:${entry.agentNodeId}:${entry.index - 1}`] = offset;
      changed = true;
      continue;
    }
    next[id] = offset;
  }
  return changed ? next : layout;
}

/** `member:{agentNodeId}:{index}` split back up, or null for anything else —
 *  the ghost (`member:{agentNodeId}:ghost`) included, which has no index and
 *  can never be dragged anyway. */
function parseMemberId(id: string): { agentNodeId: string; index: number } | null {
  if (!id.startsWith('member:')) return null;
  const cut = id.lastIndexOf(':');
  if (cut <= 'member:'.length - 1) return null;
  const rest = id.slice(cut + 1);
  const index = Number(rest);
  if (!Number.isInteger(index) || index < 0 || String(index) !== rest) return null;
  return { agentNodeId: id.slice('member:'.length, cut), index };
}

/**
 * The crew's layout for one flow, remembered.
 *
 * Keyed on `flowId` through a stored id as well as the lazy initialiser, for
 * the reason `useFocusMode` spells out: the editor does not remount between
 * workflows, so a `useState` initialiser alone would leave the second crew
 * wearing the first one's arrangement.
 *
 * `place` takes `settled` because a drag is one gesture and a hundred frames:
 * state moves on every frame so the tile follows the cursor, storage is written
 * once, when the mouse comes up.
 */
export function useCrewLayout(flowId: string): {
  layout: CrewLayout;
  place: (
    memberId: string,
    leadPosition: readonly [number, number],
    position: { x: number; y: number },
    settled: boolean,
  ) => void;
  forget: (memberId: string) => void;
} {
  const [state, setState] = useState<{ flowId: string; layout: CrewLayout }>(() => ({
    flowId,
    layout: readCrewLayout(flowId),
  }));
  if (state.flowId !== flowId) {
    setState({ flowId, layout: readCrewLayout(flowId) });
  }
  const current = state.flowId === flowId ? state.layout : readCrewLayout(flowId);

  const place = useCallback(
    (
      memberId: string,
      leadPosition: readonly [number, number],
      position: { x: number; y: number },
      settled: boolean,
    ) => {
      setState((previous) => {
        const base = previous.flowId === flowId ? previous.layout : readCrewLayout(flowId);
        const layout = withMemberPlaced(base, memberId, leadPosition, position);
        if (settled) writeCrewLayout(flowId, layout);
        if (layout === base && previous.flowId === flowId) return previous;
        return { flowId, layout };
      });
    },
    [flowId],
  );

  const forget = useCallback(
    (memberId: string) => {
      setState((previous) => {
        const base = previous.flowId === flowId ? previous.layout : readCrewLayout(flowId);
        const layout = withMemberRemoved(base, memberId);
        if (layout === base && previous.flowId === flowId) return previous;
        writeCrewLayout(flowId, layout);
        return { flowId, layout };
      });
    },
    [flowId],
  );

  return { layout: current, place, forget };
}

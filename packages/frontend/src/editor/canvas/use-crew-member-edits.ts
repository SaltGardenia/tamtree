import {
  useCallback,
  useEffect,
  useMemo,
  useState,
  type Dispatch,
  type MutableRefObject,
  type SetStateAction,
} from 'react';

import {
  MEMBER_NODE_TYPE,
  type CanvasNode,
  type crewMemberGraph,
  type MemberCanvasNode,
} from '../convert';
import { CREW_LEAD_TYPES } from '../flow-lint';
import type { MemberSeed } from '../members/AddMemberDialog';
import {
  addMember,
  applyMemberEdit,
  removeMember,
  type MemberRecord,
} from '../members/members-projection';

/** What the canvas hands the crew member edits. */
export interface CrewMemberEditsInput {
  memberGraph: ReturnType<typeof crewMemberGraph>;
  selectedId: string | null;
  setSelectedId: (id: string | null) => void;
  setNodes: Dispatch<SetStateAction<CanvasNode[]>>;
  /** Set when an edit should land as one history entry after the render. */
  pendingCommit: MutableRefObject<boolean>;
  /** Soft freeze: a Composer turn is running, or the canvas is read-only. */
  frozen: boolean;
  forgetMemberLayout: (memberId: string) => void;
  onTestChat?: () => void;
}

/** The selected crew member and every edit to a crew's members: field and
 *  model edits, removal, adding one from the catalogue, and the name the test
 *  chat was opened for. A member is a projection of its lead Agent node's
 *  `params.members`, so every edit here rewrites that node. */
export function useCrewMemberEdits({
  memberGraph,
  selectedId,
  setSelectedId,
  setNodes,
  pendingCommit,
  frozen,
  forgetMemberLayout,
  onTestChat,
}: CrewMemberEditsInput) {
  /* The ghost is in `memberGraph.nodes` too and is `selectable: false`, so it
     can never be `selectedId` — but the narrowing has to be written down
     anyway: everything downstream reads `data.member`, which a ghost does not
     have. Narrowed on the node *type* rather than on the shape, because that is
     the thing that is actually true. */
  const selectedMember = useMemo(
    () =>
      memberGraph.nodes.find(
        (node): node is MemberCanvasNode =>
          node.type === MEMBER_NODE_TYPE && node.id === selectedId,
      ) ?? null,
    [memberGraph, selectedId],
  );

  /* Who the test chat was last opened *for*. The chat itself is not
     scoped: a crew runs as one conversation, and there is no server route that
     exercises a single member (deferred #3). So this is exactly what it says —
     the name the composer's placeholder puts in front of you, so a message
     typed straight after pressing the button is written to the crew *about*
     the member you were reading. It clears with the selection, because a name
     left in the placeholder after you have moved on is a claim about a member
     nothing on the screen still names. */
  const [testMember, setTestMember] = useState<string | null>(null);
  const selectedMemberId = selectedMember?.id ?? null;
  useEffect(() => {
    setTestMember(null);
  }, [selectedMemberId]);
  const onMemberTest = useCallback(() => {
    if (!selectedMember) return;
    setTestMember(selectedMember.data.member.name || 'this member');
    onTestChat?.();
  }, [selectedMember, onTestChat]);

  /* Commit an edit to the selected member back onto its lead Agent node's
     `params.members` (the single source of truth). Text edits pass
     `commit:false` and record one history entry on blur; discrete edits (model
     pick, called twice by ModelPickerControl) pass `commit:true` and coalesce
     into one entry after the batched render. */
  const editSelectedMember = useCallback(
    (patch: Partial<MemberRecord>, commit: boolean) => {
      // Soft freeze. A member edit is an edit to the lead's
      // `params.members`, so a Build turn on a crew canvas would overwrite it —
      // and its commit would sit between the pre-turn canvas and the turn's,
      // costing the single-⌘Z guarantee. The three member callbacks below all
      // funnel through here.
      if (frozen || !selectedMember) return;
      const { agentNodeId, id: memberId } = selectedMember.data.member;
      setNodes((current) =>
        current.map((node) =>
          node.id === agentNodeId
            ? {
                ...node,
                data: {
                  ...node.data,
                  instance: applyMemberEdit(node.data.instance, memberId, patch),
                },
              }
            : node,
        ),
      );
      if (commit) pendingCommit.current = true;
    },
    [selectedMember, setNodes, frozen],
  );

  const onMemberInput = useCallback(
    (patch: Partial<MemberRecord>) => editSelectedMember(patch, false),
    [editSelectedMember],
  );
  const onMemberModelChange = useCallback(
    (name: 'model_profile' | 'model_tier', value: string) =>
      editSelectedMember({ [name]: value }, true),
    [editSelectedMember],
  );
  /* CW-MC 1.3: a picker toggle (or the legacy-tools switch) is a discrete edit —
     one history entry each, like the model pick. */
  const onMemberCommitPatch = useCallback(
    (patch: Partial<MemberRecord>) => editSelectedMember(patch, true),
    [editSelectedMember],
  );
  const onMemberRemove = useCallback(() => {
    if (frozen || !selectedMember) return;
    const { agentNodeId, id: memberId } = selectedMember.data.member;
    setNodes((current) =>
      current.map((node) =>
        node.id === agentNodeId
          ? {
              ...node,
              data: { ...node.data, instance: removeMember(node.data.instance, memberId) },
            }
          : node,
      ),
    );
    /* The ids of every member after this one shift down by one, so the layout
       has to shift with them or a dropped position lands on the wrong member.
       `withMemberRemoved` does both halves. */
    forgetMemberLayout(memberId);
    pendingCommit.current = true;
    setSelectedId(null); // the member node is gone
  }, [selectedMember, setNodes, frozen, forgetMemberLayout]);

  /* Append a member to the crew lead — the one place a member is created, from
     any card in the crew catalogue. The seed is the card's whole contribution:
     the member's name, its description and the agent reference that makes the
     rest of it resolve at run time (`addMember`'s own doc explains why seeding
     the reference is safe where seeding `instructions` would not be). An agent
     card brings an existing agent; New agent brings the one it just created.
     Every member is based on an agent. */
  const addCrewMember = useCallback(
    (seed: MemberSeed) => {
      if (frozen) return; // soft freeze, as for the catalogue's steps
      setNodes((current) => {
        const lead = current.find((node) => CREW_LEAD_TYPES.has(node.data.instance.type));
        if (!lead) return current;
        const existing = Array.isArray(lead.data.instance.params.members)
          ? (lead.data.instance.params.members as unknown[]).length
          : 0;
        return current.map((node) =>
          node.id === lead.id
            ? {
                ...node,
                data: {
                  ...node.data,
                  instance: addMember(
                    node.data.instance,
                    /* Minted here rather than in the dialog: the catalogue can
                       sit open while the Composer adds members, and a number
                       chosen when the dialog rendered would collide. */
                    seed.name.trim() || `Member ${existing + 1}`,
                    { description: seed.description, agentId: seed.agentId },
                  ),
                },
              }
            : node,
        );
      });
      pendingCommit.current = true;
    },
    [setNodes, frozen],
  );

  return {
    selectedMember,
    testMember,
    onMemberTest,
    onMemberInput,
    onMemberModelChange,
    onMemberCommitPatch,
    onMemberRemove,
    addCrewMember,
  };
}

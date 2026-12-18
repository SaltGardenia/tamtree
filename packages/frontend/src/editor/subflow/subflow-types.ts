/**
 * subflow-types — the display-graph node type for an expanded sub-workflow.
 *
 * Its own module so `SubflowGroupNode` and `FlowCanvas` can both name it
 * without either importing the other: the component needs the type to render,
 * the canvas needs it to build the node it renders from.
 */

import type { Node } from '@xyflow/react';

import type { TamtreeNodeData } from '../convert';

/** What the frame's header needs, on top of everything the collapsed tile
 *  already carries. Callbacks rather than ids, because the state that owns
 *  expansion lives in `FlowCanvas` and never in the graph. */
export interface SubflowGroupData extends TamtreeNodeData {
  subflow: {
    readonly childFlowId: string;
    readonly childName: string;
    readonly steps: number;
    /** The child has a draft ahead of its published version, so this preview
     *  and what a run would actually execute are not the same thing. */
    readonly unpublishedChanges: boolean;
    /** Edited in this canvas and not yet sent to the server. A different
     *  claim from `unpublishedChanges`, which is about the server's draft being
     *  ahead of its published version — this is the browser being ahead of the
     *  server, and only Save clears it. */
    readonly dirty: boolean;
    /** Someone else holds the child's edit lock (their name) — the frame
     *  is read-only here; edits into it are refused. */
    readonly lockedBy?: string | null;
    /** The frame is shutting: its box is already animating down to a tile's
     *  size and its contents should get out of the way, but it has not been
     *  swapped back into a tile yet. Collapsing used to do all of that in one
     *  frame, which is why it landed so much harder than expanding — an unmount
     *  is the one thing no transition can carry. */
    readonly closing: boolean;
    readonly onCollapse: () => void;
  };
}

/** The node type React Flow renders through `SubflowGroupNode`. It carries the
 *  *step's* id — an expanded step is the same node as a collapsed one, which
 *  is what lets its edges survive the change of shape. */
export type SubflowGroupNodeType = Node<SubflowGroupData, 'subflowGroup'>;

/**
 * Workflow Composer panel: describe a change in prose, watch the
 * agent edit the flow, get the result applied to the canvas as **one** undo
 * step.
 *
 * Two rules shape everything below:
 *
 * - **Nothing touches the canvas before `composer_done`.** The `flow_edit`
 *   chips streaming in are advisory UI; `composerResult.definition` is the
 *   authoritative product of the turn. So stopping mid-turn is always safe —
 *   there is nothing half-applied to roll back.
 * - **One apply per turn, keyed by `turnId + revision`.** `onApplyEdit` commits
 *   a single history entry, which is what makes ⌘Z restore the pre-turn canvas
 *   instead of unwinding the agent's edits one at a time.
 *
 * ## Nothing touches the canvas after `composer_done` either
 *
 * A turn now **proposes**. `composer_done`'s definition goes to `onPropose`,
 * which puts it on the canvas as ghosts and leaves the document alone; the user
 * decides on the proposal card and `onApplyProposal` is what finally commits.
 * Undo stops being the only way back from a turn nobody asked for.
 *
 * The one exception is a turn whose derived change list is **empty** — the
 * worker re-ran its auto-layout and moved every node, say, but changed nothing
 * a person would call an edit. There is no decision there, so it applies
 * straight through as before: an Apply button whose only effect is invisible
 * teaches people to press Apply without reading.
 *
 * The transcript is local and unpersisted — a composer turn is an
 * editing session, not a conversation, and writes no rows anywhere.
 */

import { useQuery } from '@tanstack/react-query';
import { Plus, Route, Sparkles } from 'lucide-react';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Link } from 'react-router';

import { useRunStream } from '../hooks/useRunStream';
import {
  composerErrorMessage,
  composerStreamUrl,
  createComposerAgents,
  hasNewAgents,
  postComposerMessage,
  type ComposerChatTurn,
} from '../lib/api/composer';
import { listModelProfiles } from '../lib/api/models';
import { builtinHead, listModelCollections } from '../lib/api/model-collections';
import { cn } from '../lib/ui/utils';
import { changesBetween } from './composer/proposal';
import { ComposerInputBar } from './composer/ComposerInputBar';
import { ComposerMessageList } from './composer/ComposerMessages';
import { ContextChips } from './composer/ContextChips';
import {
  addContext,
  removeContext,
  resolveContextIds,
  resolveContextSteps,
  WHOLE_FLOW,
  type ContextSelection,
  type ContextStep,
} from './composer/context';
import { starterGroups } from './composer/starters';
import {
  applyRunEvent,
  continueRunProgress,
  idleChatProgress,
  newRunProgress,
  nextChatSeq,
  type ChatItem,
  type ComposerResult,
  type RunProgress,
} from './run/run';
import type { FlowDefinition } from './types';

/** Caps the transcript at 20 turns; trim client-side so a long session
 *  never trips the server's 422 instead of just forgetting its oldest turns. */
const MAX_TRANSCRIPT_TURNS = 20;

/** How long a turn may stay silent before the panel stops believing in it.
 *
 *  Every *other* way a turn can die already closes the stream itself:
 *  `fail_composer_turn` is the workflow's backstop for a runner that crashed
 *  before it could narrate anything, including a worker lost mid-turn. The one
 *  case it cannot cover is a workflow that was never scheduled at all — no
 *  worker polling `tamtree-system`/`tq-crew` means no workflow code runs, so
 *  nothing publishes a terminal event and the panel tails an open connection
 *  indefinitely.
 *
 *  Only the *first* event is guarded. Once a turn is streaming it has a worker
 *  by definition, and a long silence mid-turn is a model thinking, not a
 *  failure — that case belongs to the activity's heartbeat timeout. Two
 *  minutes is well past a slow provider's first token and well inside the
 *  server's 12-minute execution timeout. */
const FIRST_EVENT_TIMEOUT_MS = 120_000;

export interface ComposerChatPanelProps {
  flowId: string;
  flowType: 'pipeline' | 'crew';
  /** The canvas draft as it stands *right now* — read at send time, not
   *  captured in a closure, so a turn always composes against what the user
   *  can currently see. */
  getDraft: () => FlowDefinition | null;
  selectedId: string | null;
  /** Every step on the canvas, in execution order — the context chips'
   *  labels and the picker's list. Empty (or absent) hides the chip row
   *  entirely rather than drawing a `Whole flow` chip over an empty canvas,
   *  where there is no other flow for it to be the whole of. */
  steps?: readonly ContextStep[];
  /** Apply the composed definition and commit exactly one history entry.
   *  leaves this for the empty-change-list case only (see the header); every
   *  turn a person would call an edit goes through `onPropose` first. */
  onApplyEdit: (definition: FlowDefinition) => void;
  /** Hold this definition as the pending proposal — draw it on the canvas
   *  as ghosts, change nothing. Called at most once per turn. */
  onPropose?: (definition: FlowDefinition) => void;
  /** Commit the pending proposal (`Apply to canvas`, or `Apply after all`
   *  on one that was discarded — which is why the definition travels with the
   *  call rather than being read from canvas state). */
  onApplyProposal?: (definition: FlowDefinition) => void;
  /** Drop the pending proposal's overlay. The document was never touched,
   *  so there is nothing to roll back. */
  onDiscardProposal?: () => void;
  /** Light the steps a change row names, or clear the highlight. */
  onHighlightNodes?: (nodeIds: readonly string[] | null) => void;
  /** Go to what a change row names — select an existing step, frame a
   *  ghost. The canvas decides which, because only it knows what is on it. */
  onGoToNodes?: (nodeIds: readonly string[], ghost: boolean) => void;
  /** A node type's display name, from the canvas's manifests. Falls back to a
   *  de-slugged type when a manifest has not loaded. */
  typeName?: (type: string) => string | undefined;
  /** Drives the canvas soft freeze while a turn is in flight. The turn's own
   *  abort rides along so the canvas overlay can offer ⏹ Stop too — the user
   *  is watching the graph, not the panel footer, while a turn runs. */
  onTurnActive?: (active: boolean, stop?: () => void) => void;
  /** Select a step on the canvas — an open item that names one is a link to
   *  the place the user finishes the job. */
  onSelectNode?: (nodeId: string) => void;
  /** Undo the canvas's most recent history entry — the same stack ⌘Z drives.
   *  Offered on the last build card only, and only while it is still the top
   *  of that stack (`canUndo`). */
  onUndo?: () => void;
  canUndo?: boolean;
}

/** The assistant's closing word on a turn — synthesized here rather than sent
 *  over the wire: `composer_done` carries a status and open items, not prose,
 *  and inventing prose worker-side would cost a second model call.
 *
 *   changes the tense of the `applied` case and nothing else. "Made 3
 *  changes" was true when the turn had already rewritten the document; now the
 *  card below this line is asking a question, and a summary claiming the work
 *  is done would be answering it. `changes` is the *derived* count, not the
 *  worker's `revision` — the two disagree whenever the model edits the same
 *  node twice, and the number in the sentence has to be the number of rows. */
function summaryMessage(result: ComposerResult, changes: number | null): string {
  if (result.status === 'applied') {
    if (changes === null) {
      return result.revision === 1
        ? 'Made 1 change to your flow.'
        : `Made ${result.revision} changes to your flow.`;
    }
    return changes === 1
      ? 'Here is the 1 change I would make.'
      : `Here are the ${changes} changes I would make.`;
  }
  if (result.status === 'no_changes') return 'I did not change anything.';
  return 'I could not finish this turn.';
}

/** Has the model already answered in its own words this turn?
 *
 *  The composer streams `token` deltas like any other agent, so an explanation
 *  turn — the third group — arrives as a real assistant bubble and then ends
 *  `no_changes`, because explaining is not editing. Appending "I did not change
 *  anything." under that answer reads as a failure report on a turn that did
 *  exactly what was asked. Anything after the last user message belongs to this
 *  turn; the synthesized line is the fallback for a turn that said nothing. */
function modelSpoke(messages: ChatItem[]): boolean {
  const lastUser = messages.map((item) => item.type).lastIndexOf('user');
  return messages.slice(lastUser + 1).some((item) => item.type === 'assistant');
}

/** Attach each open item to the step it is about, so it can be clicked.
 *
 *  Every item the worker writes leads with the node id — "slack_1 needs a
 *  slack_api credential", "code_1 was not test-run: …". Matching that first
 *  token against the definition's own ids (rather than pattern-matching the
 *  prose) is what keeps a sentence that merely starts with a word from
 *  pretending to be a link to a step that does not exist. */
function locateOpenItems(
  openItems: string[],
  definition: FlowDefinition | null,
): { text: string; nodeId: string | null }[] {
  const ids = new Set((definition?.nodes ?? []).map((node) => node.id));
  return openItems.map((text) => {
    const head = text.split(/[\s:]/, 1)[0] ?? '';
    return { text, nodeId: ids.has(head) ? head : null };
  });
}

/** The prior turns sent back as context, newest-last and capped. Only real
 *  conversation carries over — the edit chips are UI, and the worker already
 *  has the definition they describe. */
function transcriptFor(messages: ChatItem[]): ComposerChatTurn[] {
  const turns: ComposerChatTurn[] = [];
  for (const item of messages) {
    if (item.type === 'user' || item.type === 'assistant') {
      turns.push({ role: item.type, content: item.content });
    }
  }
  return turns.slice(-MAX_TRANSCRIPT_TURNS);
}

export function ComposerChatPanel({
  flowId,
  flowType,
  getDraft,
  selectedId,
  steps,
  onApplyEdit,
  onPropose,
  onApplyProposal,
  onDiscardProposal,
  onHighlightNodes,
  onGoToNodes,
  typeName,
  onTurnActive,
  onSelectNode,
  onUndo,
  canUndo,
}: ComposerChatPanelProps) {
  const [progress, setProgress] = useState<RunProgress | null>(null);
  const [turnId, setTurnId] = useState<string | null>(null);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [profileId, setProfileId] = useState<string | null>(null);
  const [prefill, setPrefill] = useState<{ text: string; nonce: number }>({ text: '', nonce: 0 });
  /* Mirrors the canvas selection until the user edits it — see
     `composer/context.ts` for why that is one rule and not two. */
  const [context, setContext] = useState<ContextSelection>(WHOLE_FLOW);
  /* The canvas's **most recent** selection, which outlives the selection
     itself. Not an optimization — without it the feature is invisible.
     Selecting a step gives the dock's cell to the step inspector
     (`sidePanelOccupant` → `'node'`), so this panel and a selected step are
     never on screen at the same time: a chip mirroring the *live* selection
     could only ever be drawn in the frames where nobody could see it, and the
     `selected_node_id` this replaces was, for the same reason, almost always
     null by the time the user could reach the input to send anything.

     Remembering the last one instead is also what keeps browsing the canvas
     from piling chips up: each selection *replaces* the mirrored one rather
     than adding to it, and only while the context is still untouched. */
  const [lastSelectedId, setLastSelectedId] = useState<string | null>(null);
  useEffect(() => {
    if (selectedId) setLastSelectedId(selectedId);
  }, [selectedId]);
  const scrollRef = useRef<HTMLDivElement>(null);

  const turnIdRef = useRef<string | null>(null);
  turnIdRef.current = turnId;
  const onApplyEditRef = useRef(onApplyEdit);
  onApplyEditRef.current = onApplyEdit;
  const onProposeRef = useRef(onPropose);
  onProposeRef.current = onPropose;
  const onApplyProposalRef = useRef(onApplyProposal);
  onApplyProposalRef.current = onApplyProposal;
  const onDiscardProposalRef = useRef(onDiscardProposal);
  onDiscardProposalRef.current = onDiscardProposal;
  const typeNameRef = useRef(typeName);
  typeNameRef.current = typeName;
  /* The definitions behind the proposal cards, by item id. Kept out of the
     transcript because a whole `FlowDefinition` per turn is not something a
     render should carry — and out of the canvas because "Apply after all"
     reaches for a proposal the canvas stopped holding the moment it was
     discarded. A ref, not state: nothing renders from it. */
  const proposalDefs = useRef(new Map<string, FlowDefinition>());
  /* Proposals whose Apply is waiting on `withAgents`, so a second click
     doesn't create the agents twice. */
  const applying = useRef(new Set<string>());

  /* A turn that asked for new agents (`new_agent` records) gets them
     created as its change is applied, never before, so a discarded proposal
     leaves nothing behind. `apply` gets the definition pointing at the
     agents. A turn that asked for none applies synchronously, as before; a
     failed request applies nothing: the error line says why and the
     proposal stays open. */
  const withAgents = useCallback(
    (
      definition: FlowDefinition,
      apply: (definition: FlowDefinition) => void,
    ): Promise<void> | undefined => {
      if (!hasNewAgents(definition)) {
        apply(definition);
        return undefined;
      }
      return createComposerAgents(flowId, definition).then(
        (created) => apply(created.definition),
        (cause: unknown) => setError(composerErrorMessage(cause)),
      );
    },
    [flowId],
  );
  const withAgentsRef = useRef(withAgents);
  withAgentsRef.current = withAgents;
  const onTurnActiveRef = useRef(onTurnActive);
  onTurnActiveRef.current = onTurnActive;
  const selectedIdRef = useRef(selectedId);
  selectedIdRef.current = selectedId;
  const getDraftRef = useRef(getDraft);
  getDraftRef.current = getDraft;

  /* What the chips say, resolved once per render and read at send time.
     A ref for the same reason `getDraft` is a function — a turn is aimed at
     the context as it stands when Send is pressed, not at whatever was true
     when the callback was last rebuilt. */
  const contextSteps = useMemo(
    () => resolveContextSteps(context, lastSelectedId, steps ?? []),
    [context, lastSelectedId, steps],
  );
  const contextIdsRef = useRef<string[]>([]);
  contextIdsRef.current = useMemo(
    () => resolveContextIds(context, lastSelectedId, steps ?? []),
    [context, lastSelectedId, steps],
  );

  const profiles = useQuery({ queryKey: ['model-profiles'], queryFn: listModelProfiles });
  const items = useMemo(() => profiles.data?.items ?? [], [profiles.data]);
  const collections = useQuery({
    queryKey: ['model-collections'],
    queryFn: listModelCollections,
  });
  /* What the server will pick when this panel sends no id — the Composer
     collection's head, which is the workspace's stated answer to "which model
     composes". Named in the picker rather than left implicit, because until now
     the panel always sent a concrete id and that collection was unreachable
     from here: it existed, the user could order it, and nothing on this screen
     ever consulted it. */
  const composerHead = builtinHead(collections.data?.items, 'composer');
  /* `null` is the default *and* a choice a user can return to — it is what
     makes `_resolve_profile_name` consult the Composer collection. It is no
     longer quietly replaced by the first profile in the list. */
  const activeProfileId = profileId;
  const hasProfiles = items.length > 0;

  const streamUrl = useMemo(
    () => (turnId ? composerStreamUrl(flowId, turnId) : undefined),
    [flowId, turnId],
  );

  const endTurn = useCallback(() => {
    setTurnId(null);
    onTurnActiveRef.current?.(false);
  }, []);

  /** Abandon the turn: close the stream and drop any result that had landed but
   *  not yet been applied. The canvas is untouched by construction — nothing is
   *  applied before `composer_done` — so there is nothing to roll back. */
  const stop = useCallback(() => {
    setProgress((current) =>
      current ? { ...current, chatStatus: 'idle', composerResult: undefined } : current,
    );
    endTurn();
  }, [endTurn]);

  const sawEventRef = useRef(false);

  useRunStream(turnId, {
    streamUrl,
    onEvent: (data) => {
      sawEventRef.current = true;
      setProgress((current) => {
        // A late frame from a turn the user stopped must not resurrect it.
        if (!current || current.runId !== turnIdRef.current) return current;
        return applyRunEvent(current, data);
      });
    },
    onTerminal: endTurn,
  });

  // A turn that never says anything at all is a turn nobody picked up — end it
  // rather than spinning on "Composer is editing…" forever.
  useEffect(() => {
    if (!turnId) return;
    sawEventRef.current = false;
    const timer = setTimeout(() => {
      if (sawEventRef.current) return;
      setError(composerErrorMessage({ code: 'unavailable' }));
      setProgress((current) => (current ? { ...current, chatStatus: 'idle' } : current));
      endTurn();
    }, FIRST_EVENT_TIMEOUT_MS);
    return () => clearTimeout(timer);
  }, [turnId, endTurn]);

  // One decision per (turn, revision). The reducer records `composerResult`;
  // this is where it reaches the canvas, exactly once, even if the effect
  // re-runs.: what reaches it is a *proposal* — see the header.
  const appliedKeyRef = useRef<string | null>(null);
  const result = progress?.composerResult;
  const resultRunId = progress?.runId;
  useEffect(() => {
    if (!result || !resultRunId) return;
    const key = `${resultRunId}:${result.revision}`;
    if (appliedKeyRef.current === key) return;
    appliedKeyRef.current = key;

    /* The change list, derived against the draft as it stands right now. Null
       when there is nothing to derive it from (a failed turn, no draft) — the
       summary line keeps its old wording in that case rather than claiming a
       count nobody computed. */
    const base = getDraftRef.current();
    const proposed = result.status === 'applied' ? result.definition : null;
    const changes =
      proposed && base ? changesBetween(base, proposed, typeNameRef.current) : null;

    /* Non-empty *and* somewhere to send it. A caller that wires no `onPropose`
       (the crew editor's Build tab, a test) keeps the earlier behaviour rather
       than showing an Apply button attached to nothing. */
    const offered =
      proposed && changes && changes.length > 0 && onProposeRef.current ? changes : null;
    const proposalId = `composer-proposal-${key}`;

    if (proposed) {
      if (offered) {
        proposalDefs.current.set(proposalId, proposed);
        onProposeRef.current?.(proposed);
      } else {
        // Nothing to decide (or nowhere to propose to): the old path, once
        // any agents the turn asked for exist.
        void withAgentsRef.current(proposed, (definition) => onApplyEditRef.current(definition));
      }
    }

    setProgress((current) => {
      if (!current) return current;
      /* An explanation turn has already said its piece in prose and made no
         edits on purpose. The synthesized line is skipped only there — a turn
         that changed something still gets its sentence, because that one frames
         the card underneath it. */
      const quiet = result.status === 'no_changes' && modelSpoke(current.messages);
      const closing: ChatItem[] = quiet
        ? []
        : [
            {
              id: `composer-summary-${key}`,
              seq: nextChatSeq(current.messages),
              type: 'assistant',
              content: summaryMessage(result, offered ? offered.length : null),
            },
          ];
      if (offered) {
        closing.push({
          id: proposalId,
          seq: nextChatSeq([...current.messages, ...closing]),
          type: 'proposal',
          changes: offered,
          status: 'pending',
          addedNodes: offered.filter((change) => change.kind === 'add_node').length,
          /* Frozen here rather than derived at render: this is how long the
             turn took, and a card that recomputed it every paint would show
             how long ago the turn was instead. */
          elapsedMs: current.startedAt ? Date.now() - current.startedAt : null,
        });
      }
      if (result.openItems.length > 0) {
        closing.push({
          id: `composer-open-items-${key}`,
          seq: nextChatSeq([...current.messages, ...closing]),
          type: 'open_items',
          // Resolved against the definition this turn produced, falling back to
          // the canvas draft when the turn changed nothing.
          items: locateOpenItems(result.openItems, result.definition ?? getDraftRef.current()),
        });
      }
      return { ...current, messages: [...current.messages, ...closing] };
    });
  }, [result, resultRunId]);

  /* The three transitions, all of them one status field on one transcript
     item. Stamped here rather than derived from canvas state because the
     record has to outlive the decision: a discarded proposal stays in the log
     saying it was discarded, and the canvas has already forgotten it. */
  const setProposalStatus = useCallback(
    (id: string, status: 'pending' | 'applied' | 'discarded') => {
      setProgress((current) =>
        current
          ? {
              ...current,
              messages: current.messages.map((item) =>
                item.id === id && item.type === 'proposal' ? { ...item, status } : item,
              ),
            }
          : current,
      );
    },
    [],
  );

  const applyProposal = useCallback(
    (id: string) => {
      const proposed = proposalDefs.current.get(id);
      if (!proposed || applying.current.has(id)) return;
      applying.current.add(id);
      void Promise.resolve(
        withAgents(proposed, (definition) => {
          // Applying again after an undo reuses the agents just created.
          proposalDefs.current.set(id, definition);
          onApplyProposalRef.current?.(definition);
          setProposalStatus(id, 'applied');
        }),
      ).finally(() => applying.current.delete(id));
    },
    [setProposalStatus, withAgents],
  );

  const discardProposal = useCallback(
    (id: string) => {
      onDiscardProposalRef.current?.();
      setProposalStatus(id, 'discarded');
    },
    [setProposalStatus],
  );

  useEffect(() => {
    const el = scrollRef.current;
    if (!el) return;
    if (typeof el.scrollTo === 'function') {
      el.scrollTo({ top: el.scrollHeight, behavior: 'smooth' });
    } else {
      el.scrollTop = el.scrollHeight;
    }
  }, [progress?.messages.length]);

  const send = useCallback(
    async (content: string) => {
      const definition = getDraftRef.current();
      if (!definition) return;
      setPending(true);
      setError(null);

      /* A new turn supersedes an undecided one. The next turn composes
         against the *canvas*, not against the proposal, so leaving ghosts up
         would draw one turn's suggestion over another turn's answer — and the
         count in the bar would be describing a question nobody is being asked
         any more. The card stays in the log as discarded, which is what it is:
         a proposal that was overtaken. */
      const priorMessages = (progress?.messages ?? []).map((item) =>
        item.type === 'proposal' && item.status === 'pending'
          ? { ...item, status: 'discarded' as const }
          : item,
      );
      if (priorMessages.some((item, index) => item !== progress?.messages[index])) {
        onDiscardProposalRef.current?.();
      }
      const userItem: ChatItem = {
        id: `optimistic-${Date.now()}`,
        seq: nextChatSeq(priorMessages),
        type: 'user',
        content,
      };
      setProgress((current) => ({
        ...(current ?? idleChatProgress()),
        chatStatus: 'running',
        messages: [...priorMessages, userItem],
      }));

      try {
        const accepted = await postComposerMessage(flowId, {
          content,
          definition,
          messages: transcriptFor(priorMessages),
          context_node_ids: contextIdsRef.current,
          model_profile_id: activeProfileId,
        });
        setProgress((current) =>
          current
            ? continueRunProgress(accepted.turn_id, current)
            : { ...newRunProgress(accepted.turn_id), messages: [userItem] },
        );
        setTurnId(accepted.turn_id);
        onTurnActiveRef.current?.(true, stop);
      } catch (cause: unknown) {
        setError(composerErrorMessage(cause));
        setProgress((current) => (current ? { ...current, chatStatus: 'idle' } : current));
      } finally {
        setPending(false);
      }
    },
    [flowId, activeProfileId, progress?.messages, stop],
  );

  const busy = turnId !== null;
  const messages = progress?.messages ?? [];
  /* How many changes the panel is holding a decision on, for the header's
     status line. Only the *latest* proposal can be acted on (an older one's
     Apply would silently revert everything decided since — the rule
     `ComposerProposalCard`'s `isLast` already enforces), so an earlier pending
     card is not something the user is being asked about. */
  const pendingChanges = useMemo(() => {
    for (let i = messages.length - 1; i >= 0; i -= 1) {
      const item = messages[i]!;
      if (item.type !== 'proposal') continue;
      return item.status === 'pending' ? item.changes.length : 0;
    }
    return 0;
  }, [messages]);
  /* Read off the graph rather than hard-coded, so the opening screen says
     something about *this* flow. `steps` is the dependency because it changes
     identity on every node and every edge the canvas gains or loses — the two
     things `starterGroups` reads the draft for. */
  const groups = useMemo(() => starterGroups(flowType, getDraftRef.current()), [flowType, steps]);

  // Local and unpersisted by design (see file banner) — "new chat" is
  // just clearing what is in memory, never a server call.
  const resetConversation = useCallback(() => {
    setProgress(null);
    setError(null);
  }, []);

  return (
    /* `border-r`. This is the editor's left column now, so its edge faces
       the canvas — a `border-l` here drew a hairline against the window frame
       and left the seam that matters undrawn. */
    /* `h-full`, not content height: the dock's cell is a stretched grid item
       but this panel is a block child inside it, so without it the panel ended
       where its foot ended and the page's grey showed through the rest of the
       column — a white panel that looked half-painted below the model row. */
    <aside className="flex h-full min-h-0 flex-col border-r border-line bg-surface">
      {/* The header wears the Composer's own wash rather than plain surface: a
          gradient from `compose-soft` to nothing, so the violet is strongest at
          the mark and has faded out by the first message. It says whose panel
          this is without a second border or a filled bar, and it is the only
          tinted chrome in the editor — which is what makes it read as identity
          rather than as state. */}
      <div className="flex items-center gap-2 border-b border-line bg-gradient-to-b from-compose-soft to-transparent px-3 py-2.5">
        <span className="grid h-8 w-8 shrink-0 place-items-center rounded-lg bg-gradient-to-br from-compose to-compose-hover shadow-sm">
          <Sparkles className="h-[17px] w-[17px] text-white" strokeWidth={2.25} />
        </span>
        <div className="flex min-w-0 flex-1 flex-col justify-center overflow-hidden leading-tight">
          <span className="truncate text-sm font-extrabold text-ink">Composer</span>
          {/* The subtitle is the panel's status line, in priority order: a turn
              in flight, then a decision the panel is holding, then what it is
              for. The middle one is the reason this is not a static tagline —
              a proposal waiting behind a collapsed dock or a scrolled-away card
              is the one state where the panel has something to say and the
              header is the only part of it guaranteed to be on screen. */}
          {busy ? (
            <span className="flex min-w-0 items-center gap-1.5 truncate text-xs font-bold text-compose-ink">
              <span className="h-[5px] w-[5px] shrink-0 animate-pulse rounded-full bg-compose" />
              Working…
            </span>
          ) : pendingChanges > 0 ? (
            <span className="truncate text-xs font-bold text-compose-ink">
              {pendingChanges === 1 ? '1 change' : `${pendingChanges} changes`} waiting for you
            </span>
          ) : (
            <span className="truncate text-xs font-semibold text-ink-3">
              Builds &amp; edits this flow for you
            </span>
          )}
        </div>
        <div className="flex shrink-0 items-center gap-0.5">
          {messages.length > 0 && (
            <button
              type="button"
              title="New conversation"
              aria-label="New conversation"
              disabled={busy}
              onClick={resetConversation}
              className="grid h-[30px] w-[30px] shrink-0 place-items-center rounded-lg text-ink-3 hover:bg-ink/[.07] hover:text-ink disabled:pointer-events-none disabled:opacity-45"
            >
              <Plus className="h-[17px] w-[17px]" strokeWidth={2} />
            </button>
          )}
        </div>
      </div>

      <div ref={scrollRef} className="min-h-0 flex-1 overflow-y-auto px-3.5 py-4">
        {!hasProfiles && !profiles.isLoading ? (
          <div className="flex flex-col items-center justify-center rounded border border-dashed border-line-2 bg-surface px-6 py-12 text-center">
            <p className="text-sm text-ink-2">No models yet.</p>
            <p className="mt-1 text-xs text-ink-3">
              The Composer runs on your own model profiles.
            </p>
            <Link className="mt-4 text-sm font-medium text-compose-ink underline" to="/models">
              Add a model →
            </Link>
          </div>
        ) : messages.length === 0 ? (
          <div className="flex flex-col gap-4">
            {/* No mark above the lede: the header already carries the
                Composer's badge two rows up, and a second violet tile on the
                same screen read as a logo for the sentence under it rather
                than as identity. */}
            <div className="flex flex-col gap-2 pt-1">
              <p className="text-lg font-extrabold tracking-tight text-ink">
                Describe the flow you want.
              </p>
              <p className="text-sm leading-relaxed text-ink-3">
                Tell the Composer what this flow should do and it builds it on the canvas —
                nodes, wiring and settings. Every turn is{' '}
                <b className="text-ink-2">one undo away</b>, so it&apos;s safe to iterate.
              </p>
            </div>
            {groups.map((group) => (
              <div key={group.title} className="flex flex-col gap-2">
                <p className="text-xs font-extrabold uppercase tracking-wide text-ink-3">
                  {group.title}
                </p>
                {group.items.map((starter, index) => {
                  const Icon = starter.icon;
                  return (
                    <button
                      key={starter.text}
                      type="button"
                      /* Hover is the Composer's violet, not another step of
                         grey. A starter *is* a turn — pressing it loads the
                         prompt — so the thing it lights up in should be the
                         colour that panel speaks. */
                      className="group flex items-start gap-2.5 rounded-lg border border-line bg-nested px-3 py-2.5 text-left transition-colors hover:border-compose-ring hover:bg-compose-soft"
                      onClick={() =>
                        setPrefill({ text: starter.text, nonce: index + prefill.nonce + 1 })
                      }
                    >
                      <span
                        className={cn(
                          /* A neutral tile carrying a coloured glyph: the tile
                             belongs to the list, the colour belongs to the
                             starter. */
                          'mt-px grid h-[22px] w-[22px] shrink-0 place-items-center rounded-md border border-line bg-surface',
                          starter.tint,
                        )}
                      >
                        <Icon className="h-3.5 w-3.5" strokeWidth={2} />
                      </span>
                      <span className="min-w-0 flex-1 text-sm font-medium leading-snug text-ink-2 group-hover:text-ink">
                        {starter.text}
                      </span>
                    </button>
                  );
                })}
              </div>
            ))}
          </div>
        ) : (
          <ComposerMessageList
            items={messages}
            busy={busy}
            onSelectNode={onSelectNode}
            onUndo={onUndo}
            canUndo={canUndo}
            onApplyProposal={applyProposal}
            onDiscardProposal={discardProposal}
            onHoverChange={
              onHighlightNodes
                ? (change) => onHighlightNodes(change ? change.nodeIds : null)
                : undefined
            }
            onGoToChange={
              onGoToNodes ? (change) => onGoToNodes(change.nodeIds, change.ghost) : undefined
            }
          />
        )}
        {error && <p className="mt-2 text-sm text-danger-ink">{error}</p>}
      </div>

      <div className="border-t border-line px-3.5 py-3">
        {hasProfiles && steps && steps.length > 0 && (
          <ContextChips
            chips={contextSteps}
            steps={steps}
            disabled={busy}
            onAdd={(id) => setContext((current) => addContext(current, lastSelectedId, steps, id))}
            onRemove={(id) =>
              setContext((current) => removeContext(current, lastSelectedId, steps, id))
            }
            onHover={onHighlightNodes}
          />
        )}
        <ComposerInputBar
          enabled={hasProfiles && !busy}
          pending={pending}
          busy={busy}
          onStop={stop}
          prefill={prefill}
          placeholder={
            !hasProfiles ? 'Add a model profile to use the Composer' : 'Describe a change…'
          }
          onSend={(content) => void send(content)}
        />
        {/* The foot: which model is composing, and what a turn costs you.
            The model picker sits here rather than in the header (where it was)
            because it is a property of the *next* turn — it belongs beside the
            button that sends one, in the reading order of the thing you are
            about to do. In the header it was a control with no relationship to
            anything around it, competing with the panel's own name for the one
            row that should say whose panel this is.

            The right side answers "what does pressing Send cost me", once a
            turn has run. Before that it used to say "Every turn is one undo
            away", but the empty state above says that same sentence at the
            same moment, and in a 320px panel the line ran past the panel's
            edge beside the model chip. So the slot
            stays empty until there are real figures, and the figures shrink
            rather than overflow. */}
        <div className="mt-2.5 flex items-center gap-2 border-t border-line pt-2 text-xs text-ink-3">
          {hasProfiles && (
            <>
              <span className="shrink-0">Model</span>
              {/* A floor, not `min-w-0`: the cost slot on the right used to
                  squeeze the chip to "Compo…", which names nothing. The full
                  name rides in the tooltip for anything longer. */}
              <span className="flex h-6 min-w-[9rem] items-center gap-1.5 overflow-hidden rounded-md border border-line bg-surface px-1.5">
                <Route className="h-3 w-3 shrink-0 text-ink-3" />
                <select
                  className="min-w-0 flex-1 truncate border-0 bg-transparent text-xs font-bold text-ink-2 outline-none"
                  aria-label="Model"
                  title={
                    items.find((item) => item.id === activeProfileId)?.name ??
                    (composerHead ? `Composer collection · ${composerHead.name}` : 'Composer collection')
                  }
                  value={activeProfileId ?? ''}
                  disabled={busy}
                  onChange={(event) => setProfileId(event.target.value || null)}
                >
                  <option value="">
                    {composerHead ? `Composer collection · ${composerHead.name}` : 'Composer collection'}
                  </option>
                  {items.map((item) => (
                    <option key={item.id} value={item.id}>
                      {item.name}
                    </option>
                  ))}
                </select>
              </span>
            </>
          )}
          {/* Spelled out rather than reusing `UsageFooter`: that component
              carries its own rule and top margin, which is exactly the row this
              already is — nesting it drew the hairline twice. */}
          {progress?.usage && (
            <span className="ml-auto flex min-w-0 gap-3.5 overflow-hidden whitespace-nowrap">
              <span>
                Tokens:{' '}
                <b className="text-ink-2">
                  {progress.usage.tokensIn + progress.usage.tokensOut}
                </b>
              </span>
              <span>
                Cost: <b className="text-ink-2">${progress.usage.costUsd.toFixed(4)}</b>
              </span>
            </span>
          )}
        </div>
      </div>
    </aside>
  );
}

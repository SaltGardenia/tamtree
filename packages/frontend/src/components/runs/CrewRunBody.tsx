/**
 * reshaped: a crew run in the
 * editor's run panel: **the turn's step tree left, the picked step right**, in
 * an inspector with Input / Output / Prompt / Raw / Metadata tabs.
 * Before, the left pane listed parts (the whole
 * conversation, then one per delegation) and the right pane was that part's
 * whole story; the tree lists every step, so the cause of a bad reply is one
 * click away rather than one scroll through the story.
 *
 * The history below is kept for why a crew run has a panel at all.
 *
 * A crew run records no steps, so the drawer's tree had nothing to list: it said
 * "No steps have been recorded yet" over a run that had plainly done a great
 * deal, and the pane beside it asked the reader to pick a row from a tree with
 * none. The story was on `/runs/:id` and nowhere in the editor.
 *
 * The answer, kept: the panel keeps its shape and
 * changes its content. The left pane lists what a crew's work divides into —
 * the whole conversation, then each delegation under the member it asked,
 * which is also what the canvas beside it draws — and the right pane is that
 * part's story, in `AgentTracePanel`'s own rows. One renderer, so the editor
 * and the run page cannot tell a crew's story two ways.
 *
 * A failed run opens on the delegation that never came back, because that is
 * where it stopped; anything else opens on the turn.
 *
 * The whole conversation ends on the lead's answer. The trace is events only,
 * and the answer is not an event: it is the run's output, so it is read from
 * there once the run has succeeded. A turn the lead answered without
 * delegating (a "hello") otherwise showed the question and nothing after it.
 */

import { useQuery, useQueryClient } from '@tanstack/react-query';
import { Download } from 'lucide-react';
import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react';

import { Button } from '../ui/button';
import { Skeleton } from '../ui/skeleton';

import { RunStepsProvider, type CrewPart } from './AgentTracePanel';
import { StepList, TurnSection, useConversationTurns, useTurnEvents } from './CrewTranscript';
import { StepInspector } from './StepInspector';
import { PaneStrip } from './StepRow';
import { conversationMarkdown, type TranscriptTurn } from './transcript';
import {
  SPLIT_CONVERSATION_DOCKED_W,
  SPLIT_TREE_DOCKED_PX,
  SPLIT_TREE_EXPANDED_W,
} from './runtree/workspace-layout';
import { numberedTree, openingStep, turnTree, type StepNode } from './step-tree';
import { isRunInFlight } from '../../editor/run/use-editor-run';
import { downloadText } from '../../lib/ui/download';
import { parseRunFailure } from '../../lib/run-errors';
import {
  getRunEvents,
  getRunOutput,
  type RunEventOut,
  type RunOutput,
  type StepOut,
} from '../../lib/api/flows';

export interface CrewRunBodyProps {
  runId: string;
  events: readonly RunEventOut[] | undefined;
  loading: boolean;
  runStatus: string;
  expanded?: boolean;
  /** The run's step rows: its `crew.usage` rows name the model each agent ran
   *  on, which a model call's own event does not. */
  steps?: readonly StepOut[];
  /** The conversation this run is a turn of. With one, the left pane is
   *  the whole conversation; without (an older run), this turn alone. */
  conversationId?: string | null;
  /** Which turns the left pane lists. `'own'` is this run's steps alone, for a
   *  host that shows the conversation somewhere else (the editor's
   *  conversation panel) and moves between turns there. */
  turns?: 'all' | 'own';
  /** Told which turn and step is picked, so the canvas can show that
   *  turn's tiles and light the agent that did the step. */
  onFocus?: (focus: CrewFocus) => void;
  /** What the host can do with the picked step, drawn under the inspector:
   *  the run page's "Suggest a fix". The drawer passes none. */
  actions?: (picked: CrewPicked) => ReactNode;
  /** A step the host wants picked, from the run map or the timing view.
   *  A new object each request, so asking for the same step twice re-picks it
   *  after the reader has moved off it. */
  openStep?: { runId: string; stepId: string } | null;
}

/** The picked step as a host's `actions` sees it. */
export interface CrewPicked {
  runId: string;
  status: string;
  node: StepNode;
}

/** What the canvas follows: a turn, its trace, and who did the picked
 *  step: a member's name, `null` for the lead, or `undefined` for a step that
 *  is the whole turn's. */
export interface CrewFocus {
  runId: string;
  status: string;
  events: readonly RunEventOut[] | undefined;
  agent: string | null | undefined;
}

const NO_STEPS: readonly StepOut[] = [];

/** A part's status, read off the run's: a delegation that never came back is
 *  still working while the run is, and did not finish once it is over. */
export function crewPartStatus(part: CrewPart, runStatus: string): string {
  if (part.member === null) return runStatus;
  if (!part.open) return 'succeeded';
  if (isRunInFlight(runStatus)) return 'running';
  return runStatus === 'cancelled' ? 'cancelled' : 'failed';
}

/** What a member's work came to, in the words a reader scans for: how many
 *  tools it used and how many of those went wrong. A member that used none
 *  answered from what it was given. */
export function workSummary(part: CrewPart): string {
  if (part.toolCalls > 0) {
    const calls = `${part.toolCalls} tool ${part.toolCalls === 1 ? 'call' : 'calls'}`;
    return part.troubledCalls > 0 ? `${calls} · ${part.troubledCalls} failed or blocked` : calls;
  }
  if (part.stepCount > 0) return `${part.stepCount} ${part.stepCount === 1 ? 'step' : 'steps'}`;
  return 'Answered without tools';
}

/** The lead's answer from a crew run's output, as markdown: its text, or a
 *  structured answer (an `output_schema` crew) laid out as JSON. Null when the
 *  run produced none. */
export function crewAnswer(output: RunOutput | undefined): string | null {
  // `ports` too: a body without it (an error page, an older server) is no answer,
  // not a crash that blanks the editor.
  const first = output?.ports?.main?.[0]?.json;
  if (!first) return null;
  const answer = 'answer' in first ? first.answer : first;
  if (answer === null || answer === undefined || answer === '') return null;
  if (typeof answer === 'string') return answer;
  return `\`\`\`json\n${JSON.stringify(answer, null, 2)}\n\`\`\``;
}

/** The picked step: which turn, and which step of it. */
interface Picked {
  runId: string;
  stepId: string;
}

/** The step a copied link (`?run=<turn>&step=<id>`) opens on. The page's
 *  own turn, or, where the pane reads a whole conversation, another turn of it
 *  (the run page's URL names its own run in the path, so `?run=` can differ).
 *  A `step` without its turn is ignored: step ids are seqs, so it would land on
 *  an unrelated step of whichever turn is open. */
export function linkedStep(
  runId: string,
  conversationId: string | null,
  search: string = window.location.search,
): Picked | null {
  const params = new URLSearchParams(search);
  const step = params.get('step');
  const run = params.get('run');
  if (!step || !run) return null;
  if (run !== runId && conversationId === null) return null;
  return { runId: run, stepId: step };
}

export function CrewRunBody({
  runId,
  events,
  loading,
  runStatus,
  expanded,
  steps = NO_STEPS,
  conversationId = null,
  turns: shows = 'all',
  onFocus,
  actions,
  openStep = null,
}: CrewRunBodyProps) {
  const { rows, listed } = useConversationTurns(conversationId, runId, runStatus);
  const transcript = conversationId !== null;
  /** The pane lists the conversation's turns, rather than this run's steps. */
  const lists = transcript && shows === 'all';
  // The pane holds the whole conversation, not only the run it was opened on,
  // and the header above it names one run: the caption says which turn that is.
  const ownIndex = rows.findIndex((row) => row.id === runId);
  const ownTurn = rows[ownIndex]?.turn ?? (listed ? ownIndex + 1 : null);
  const caption = !transcript
    ? 'This run worked as one conversation, not as steps.'
    : !lists
      ? ownTurn !== null && rows.length > 1
        ? `Turn ${ownTurn} of ${rows.length} · its steps`
        : 'This turn’s steps'
      : rows.length === 1
        ? 'Whole conversation · 1 turn'
        : `Whole conversation · ${rows.length} turns` +
          (ownTurn !== null ? ` · this run is turn ${ownTurn}` : '');

  const ownTree = useMemo(
    () => numberedTree(turnTree(events ?? []), transcript ? ownTurn : null),
    [events, transcript, ownTurn],
  );
  // A copied step link (`?run=<turn>&step=<id>`) opens on that step. Read
  // once: picking another step afterwards doesn't rewrite the URL.
  const [picked, setPicked] = useState<Picked | null>(() => linkedStep(runId, conversationId));
  const [opened, setOpened] = useState<ReadonlySet<string>>(
    () => new Set([runId, ...(picked ? [picked.runId] : [])]),
  );
  // A link naming a turn this conversation doesn't have (or no longer lists)
  // opens on the default step rather than on nothing.
  // So does one naming another turn when the pane lists this run alone.
  const lost =
    picked !== null &&
    picked.runId !== runId &&
    (!lists || (listed && !rows.some((row) => row.id === picked.runId)));
  const chosen =
    picked && !lost ? picked : { runId, stepId: openingStep(ownTree.nodes, runStatus) };

  // The inspector's turn: the open one, or another the reader picked a step of
  // (its events are in the cache already: its tree was drawn from them). A
  // linked turn read before the list arrives is fetched on its own and taken
  // as in flight until the list says otherwise.
  const chosenRow = rows.find((row) => row.id === chosen.runId) ?? {
    id: chosen.runId,
    status: chosen.runId === runId ? runStatus : 'queued',
  };
  const other = useTurnEvents(
    chosenRow,
    chosen.runId === runId ? events : undefined,
    chosen.runId !== runId,
  );
  const chosenIndex = rows.findIndex((row) => row.id === chosen.runId);
  const chosenTurn = rows[chosenIndex]?.turn ?? (listed && chosenIndex >= 0 ? chosenIndex + 1 : null);
  const tree = useMemo(
    () =>
      chosen.runId === runId ? ownTree : numberedTree(turnTree(other.events ?? []), chosenTurn),
    [chosen.runId, runId, ownTree, other.events, chosenTurn],
  );
  const status = chosen.runId === runId ? runStatus : chosenRow.status;
  // `runs.output_ref` is written on success only. The run page's own query
  // key, so the two share one fetch.
  const output = useQuery({
    queryKey: ['run-output', chosen.runId],
    queryFn: () => getRunOutput(chosen.runId),
    enabled: status === 'succeeded',
  });
  const answer = crewAnswer(output.data);
  const node = tree.nodes.find((each) => each.id === chosen.stepId) ?? tree.nodes[0];
  const focusEvents = chosen.runId === runId ? events : other.events;
  const agent = node.kind === 'turn' ? undefined : node.member;
  // Reported when the focus changes, not when the callback does: the canvas's
  // handler is remade whenever its nodes are, and selecting a tile remakes them.
  const report = useRef(onFocus);
  report.current = onFocus;
  useEffect(() => {
    report.current?.({ runId: chosen.runId, status, events: focusEvents, agent });
  }, [chosen.runId, status, focusEvents, agent]);

  useEffect(() => {
    if (!openStep) return;
    setPicked({ runId: openStep.runId, stepId: openStep.stepId });
    setOpened((was) => (was.has(openStep.runId) ? was : new Set([...was, openStep.runId])));
  }, [openStep]);

  const toggle = (id: string) =>
    setOpened((was) => {
      const next = new Set(was);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  const pick = (turn: string) => (stepId: string) => setPicked({ runId: turn, stepId });

  // Every turn's events (and, for a turn whose trace has no reply, its
  // output), through the keys the transcript reads them under, so a turn
  // already on screen costs nothing.
  const client = useQueryClient();
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);
  const download = async () => {
    if (conversationId === null) return;
    setSaving(true);
    setSaveError(null);
    try {
      const built: TranscriptTurn[] = [];
      for (const [index, row] of rows.entries()) {
        const turnEvents =
          row.id === runId && events
            ? events
            : (
                await client.fetchQuery({
                  queryKey: ['run-events', row.id],
                  queryFn: () => getRunEvents(row.id),
                })
              ).items;
        const turn = turnTree(turnEvents);
        const output =
          row.status === 'succeeded'
            ? await client.fetchQuery({
                queryKey: ['run-output', row.id],
                queryFn: () => getRunOutput(row.id),
              })
            : undefined;
        built.push({
          id: row.id,
          number: row.turn ?? index + 1,
          status: row.status,
          createdAt: row.created_at,
          tree: turn,
          answer: crewAnswer(output),
          failure:
            row.status === 'failed' ? (parseRunFailure(row.error)?.message ?? 'This turn failed.') : null,
          tookMs:
            row.started_at && row.completed_at
              ? Date.parse(row.completed_at) - Date.parse(row.started_at)
              : null,
          tokens: (row.tokens_in ?? 0) + (row.tokens_out ?? 0),
        });
      }
      downloadText(
        `conversation-${conversationId.slice(-8)}.md`,
        conversationMarkdown(conversationId, built),
      );
    } catch (error) {
      setSaveError(error instanceof Error ? error.message : String(error));
    } finally {
      setSaving(false);
    }
  };

  return (
    <RunStepsProvider value={steps}>
      <div className="flex h-full min-h-0" data-testid="crew-run-body">
        <div
          className="flex min-h-0 shrink-0 flex-col border-r border-line bg-surface"
          style={{
            width: expanded
              ? SPLIT_TREE_EXPANDED_W
              : lists
                ? SPLIT_CONVERSATION_DOCKED_W
                : SPLIT_TREE_DOCKED_PX,
          }}
        >
          <PaneStrip
            caption={caption}
          >
            {transcript && (
              <Button
                variant="ghost"
                size="sm"
                title="Download this conversation as Markdown"
                icon={<Download className="h-4 w-4" aria-hidden />}
                disabled={saving || !listed}
                onClick={() => void download()}
                data-testid="download-transcript"
              >
                Download
              </Button>
            )}
          </PaneStrip>
          {saveError && (
            <p role="alert" className="shrink-0 border-b border-line px-3 py-1.5 text-xs text-danger-ink">
              Couldn’t download the conversation: {saveError}
            </p>
          )}
          <div className="min-h-0 flex-1 overflow-auto" data-testid="crew-run-steps">
            {lists ? (
              rows.map((row, index) => (
                <TurnSection
                  key={row.id}
                  run={row}
                  // Unknown until the list says: the open turn alone is not turn 1.
                  number={row.turn ?? (listed ? index + 1 : null)}
                  events={row.id === runId ? events : undefined}
                  current={row.id === runId}
                  open={opened.has(row.id)}
                  onToggle={() => toggle(row.id)}
                  selectedId={chosen.runId === row.id ? chosen.stepId : null}
                  onSelect={pick(row.id)}
                />
              ))
            ) : (
              <div className="py-1">
                {loading && ownTree.nodes.length === 1 && (
                  <div className="space-y-2 px-3 py-2" aria-busy="true">
                    <Skeleton className="h-4 w-3/4" />
                    <Skeleton className="h-4 w-1/2" />
                  </div>
                )}
                <StepList
                  nodes={ownTree.nodes}
                  selectedId={chosen.stepId}
                  onSelect={pick(runId)}
                  runStatus={runStatus}
                  label="Steps of this turn"
                />
                {!loading && ownTree.nodes.length === 1 && (
                  <p className="px-3 py-2 text-sm text-ink-3">
                    No agent trace was recorded for this run.
                  </p>
                )}
              </div>
            )}
          </div>
        </div>
        <div className="min-h-0 min-w-0 flex-1" data-testid="crew-run-part">
          <StepInspector
            key={chosen.runId}
            runId={chosen.runId}
            runStatus={status}
            node={node}
            tree={tree}
            answer={answer}
            onSelect={pick(chosen.runId)}
            canTry={transcript}
            footer={
              actions ? (
                <div className="shrink-0 px-3 pb-3">
                  {actions({ runId: chosen.runId, status, node })}
                </div>
              ) : undefined
            }
          />
        </div>
      </div>
    </RunStepsProvider>
  );
}

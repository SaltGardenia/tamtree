/**
 * The crew asking a person: the live question or approval banner, the
 * question kept in the transcript once answered, and the approval card for a
 * parked tool call.
 */

import { useState } from 'react';

import { Markdown } from '../../components/templates/ReadmeMarkdown';
import { Button, Input } from '../../components/ui';
import { cn } from '../../lib/ui/utils';
import { CodeEditor } from '../code/CodeEditor';
import type { AwaitingHumanState, ChatItem, PendingTool } from '../run/run';

export function AwaitingBanner({
  state,
  disabled = false,
  onChoose,
  answered,
}: {
  state: AwaitingHumanState;
  disabled?: boolean;
  /** Reply with one of the offered answers. Without it (a transcript read
   *  back later) the choices aren't shown: there is nothing left to answer. */
  onChoose?: (choice: string) => void;
  /** The question was answered: shown in place, quietly, so the person can
   *  see what their reply answered. `answer` ticks the choice it matches. */
  answered?: { answer?: string };
}) {
  if (answered) return <AnsweredQuestion state={state} answer={answered.answer} />;
  const title =
    state.kind === 'approval' && state.pendingTool
      ? `Waiting for approval: ${state.pendingTool.name}`
      : 'Waiting for you';
  const choices = onChoose ? (state.choices ?? []) : [];
  return (
    <div className="rounded-md border-[1.5px] border-warn bg-warn-soft px-4 py-3 text-sm text-warn-ink">
      <b className="mb-0.5 block">✋ {title}</b>
      {/* A model writes its question in markdown (bold, a numbered list of
          things to answer). As plain text that ran into one unreadable block. */}
      <Markdown source={state.prompt} />
      {choices.length > 0 && (
        <div className="mt-2.5 flex flex-wrap gap-2">
          {choices.map((choice) => (
            <Button
              key={choice}
              variant="secondary"
              size="sm"
              disabled={disabled}
              onClick={() => onChoose?.(choice)}
              /* A choice can be a whole sentence ("Enterprise - large orgs,
                 regulated industries, long sales cycles"): let it wrap inside
                 the bubble instead of running past it. */
              className="h-auto min-h-7 max-w-full whitespace-normal py-1 text-left"
            >
              {choice}
            </Button>
          ))}
        </div>
      )}
    </div>
  );
}

function AnsweredQuestion({ state, answer }: { state: AwaitingHumanState; answer?: string }) {
  const choices = state.choices ?? [];
  /* The card is where the reply is read: the transcript drops the reply's own
     bubble (see `answerBubbleIds`). A picked choice is ticked in the list; a
     reply of the person's own words is quoted under it. */
  const ownWords = answer !== undefined && answer !== '' && !choices.includes(answer);
  return (
    <div className="rounded-md border border-line bg-surface-2 px-4 py-3 text-sm text-ink-2">
      <b className="mb-0.5 block text-ink">
        {state.kind === 'approval' ? 'Approval' : 'Question'}{' '}
        <span className="font-normal text-ink-3">· Answered</span>
      </b>
      <Markdown source={state.prompt} />
      {choices.length > 0 && (
        <ul className="mt-2 flex flex-col gap-1">
          {choices.map((choice) => {
            const picked = choice === answer;
            return (
              <li
                key={choice}
                className={cn(
                  'flex items-baseline gap-2 rounded-btn px-2 py-1',
                  picked ? 'bg-surface font-medium text-ink' : 'text-ink-3',
                )}
              >
                <span aria-hidden className={cn('shrink-0', picked ? 'text-good-ink' : 'invisible')}>
                  ✓
                </span>
                <span className="min-w-0">{choice}</span>
                {picked && <span className="sr-only">(your answer)</span>}
              </li>
            );
          })}
        </ul>
      )}
      {ownWords && (
        <p className="mt-2 rounded-btn bg-surface px-2 py-1 font-medium whitespace-pre-wrap text-ink">
          <span className="mr-1.5 text-good-ink" aria-hidden>
            ✓
          </span>
          <span className="sr-only">Your answer: </span>
          {answer}
        </p>
      )}
    </div>
  );
}

/**
 * The user items that only repeat an answered question's reply. The question
 * card already shows the reply — ticked among its choices, or quoted — so
 * printing it again as a bubble right under the card said everything twice.
 * A reply is the first user item after its question; only that one is
 * dropped, and only when its text is the recorded answer.
 */
export function answerBubbleIds(items: readonly ChatItem[]): Set<string> {
  const ids = new Set<string>();
  items.forEach((item, index) => {
    if (item.type !== 'question' || item.answer === undefined) return;
    const reply = items.slice(index + 1).find((later) => later.type === 'user');
    if (reply?.type === 'user' && reply.content === item.answer) ids.add(reply.id);
  });
  return ids;
}

function formatToolArgs(tool: PendingTool): string {
  try {
    return JSON.stringify(tool.args, null, 2);
  } catch {
    return '{}';
  }
}

export interface ApprovalCardProps {
  pendingTool: PendingTool;
  onApprove: () => void;
  onReject: (message: string) => void;
  onEdit: (editedArgs: Record<string, unknown>) => void;
  disabled?: boolean;
}

export function ApprovalCard({
  pendingTool,
  onApprove,
  onReject,
  onEdit,
  disabled,
}: ApprovalCardProps) {
  const [argsText, setArgsText] = useState(formatToolArgs(pendingTool));
  const [rejectNote, setRejectNote] = useState('');
  // `code_run` is approved by reading the program, not a JSON string of it.
  const code =
    pendingTool.name === 'code_run' && typeof pendingTool.args?.code === 'string'
      ? pendingTool.args.code
      : null;

  return (
    <div className="rounded-md border border-line bg-surface-2 p-3 text-sm">
      <p className="font-semibold text-ink">
        Approve <span className="font-mono text-sm">{pendingTool.name}</span>?
      </p>
      {code !== null ? (
        <CodeEditor
          className="mt-2 h-48"
          language="python"
          value={code}
          onChange={() => {}}
          readOnly
          wrap
        />
      ) : (
        <pre className="mt-2 max-h-28 overflow-auto rounded bg-surface p-2 font-mono text-xs text-ink-2">
          {argsText}
        </pre>
      )}
      <label className="mt-2 block text-sm font-medium text-ink-3">Edit arguments</label>
      <textarea
        className="mt-1 w-full rounded-btn border border-line-2 bg-surface px-2 py-1.5 font-mono text-xs text-ink"
        rows={4}
        value={argsText}
        onChange={(event) => setArgsText(event.target.value)}
        disabled={disabled}
      />
      <div className="mt-2 flex flex-wrap gap-2">
        <Button size="sm" onClick={onApprove} disabled={disabled}>
          Approve
        </Button>
        <Button
          size="sm"
          variant="ghost"
          onClick={() => {
            try {
              onEdit(JSON.parse(argsText) as Record<string, unknown>);
            } catch {
              /* keep editing */
            }
          }}
          disabled={disabled}
        >
          Approve with edits
        </Button>
        <Button
          size="sm"
          variant="danger"
          onClick={() => onReject(rejectNote)}
          disabled={disabled}
        >
          Reject
        </Button>
      </div>
      <Input
        className="mt-2"
        placeholder="Optional note when rejecting…"
        value={rejectNote}
        onChange={(event) => setRejectNote(event.target.value)}
        disabled={disabled}
      />
    </div>
  );
}

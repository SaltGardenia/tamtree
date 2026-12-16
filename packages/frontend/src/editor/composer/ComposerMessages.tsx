/**
 * Composer-only transcript rendering (workflow-composer-redesign). Every other
 * chat surface (`CrewChatPanel`, `SkillRefinePanel`) keeps using
 * `chat/ChatBubbles.tsx` unchanged — these pieces exist so that redesigning
 * the Composer's look never touches a bubble another panel renders.
 *
 * The one piece of real transformation here is `groupComposerMessages`: the
 * wire still streams `flow_edit` as individual chips (one per node/connection
 * touched), but the redesign reads them as a single reviewable **build
 * card** per burst — the visual unit the "one undo away" promise is made
 * about. Everything else in a turn (user text, the synthesized closing
 * summary, open items, guardrails) renders as before.
 */

import {
  Check,
  GitBranch,
  Link2,
  Minus,
  Pencil,
  Plus,
  Settings,
  Sparkles,
  Undo2,
  Unlink,
  User,
} from 'lucide-react';
import { type ReactNode } from 'react';

import { cn } from '../../lib/ui/utils';
import { GuardrailBadge, OpenItemsList, RetractedBubble, RunBanner } from '../chat/ChatBubbles';
import type { ChatItem } from '../run/run';
import type { ProposedChange } from './proposal';

type FlowEditItem = Extract<ChatItem, { type: 'flow_edit' }>;
type ProposalItem = Extract<ChatItem, { type: 'proposal' }>;

type ComposerRenderItem = ChatItem | { type: 'build_card'; id: string; items: FlowEditItem[] };

/** Collapse consecutive `flow_edit` items into one `build_card` — the streamed
 *  chips that belong to a single turn's burst of edits. Anything else in the
 *  transcript passes through untouched. */
export function groupComposerMessages(items: ChatItem[]): ComposerRenderItem[] {
  const grouped: ComposerRenderItem[] = [];
  let run: FlowEditItem[] = [];
  const flushRun = () => {
    if (run.length === 0) return;
    grouped.push({ type: 'build_card', id: `build-${run[0]!.id}`, items: run });
    run = [];
  };
  for (const item of items) {
    if (item.type === 'flow_edit') {
      run.push(item);
      continue;
    }
    flushRun();
    grouped.push(item);
  }
  flushRun();
  return grouped;
}

/** Keyed by the wire's own op names *and*'s `ChangeKind`, which is why
 *  the two vocabularies were made to agree: a streamed `add_node` chip and a
 *  derived `add_node` row are the same event seen twice, and drawing them with
 *  two different icons would be the panel disagreeing with itself. `settings`
 *  is the one name that differs (the wire says `set_flow_settings`). */
const OP_ICON: Record<string, typeof Plus> = {
  add_node: Plus,
  update_node: Pencil,
  remove_node: Minus,
  add_connection: Link2,
  remove_connection: Unlink,
  set_flow_settings: Settings,
  settings: Settings,
};

/** What *kind* of change each row is — add, alter, connect, remove.
 *
 *  Deliberately not `compose`. Every row in one of these cards is proposed by
 *  definition, so spending the violet here would repeat the card's own frame
 *  and leave the four ops distinguishable only by glyph. `add_node` used to
 *  carry it and now reads green with the rest of the additive vocabulary; the
 *  three states keep the meanings they have everywhere else in the editor —
 *  green appears, amber alters, blue routes, red removes. */
const OP_TINT: Record<string, string> = {
  add_node: 'bg-good-soft text-good-ink',
  update_node: 'bg-warn-soft text-warn-ink',
  remove_node: 'bg-danger-soft text-danger-ink',
  add_connection: 'bg-running-soft text-running-ink',
  remove_connection: 'bg-danger-soft text-danger-ink',
  set_flow_settings: 'bg-neutral-soft text-neutral-ink',
  settings: 'bg-neutral-soft text-neutral-ink',
};

function EditRowIcon({ op }: { op: string }) {
  const Icon = OP_ICON[op] ?? GitBranch;
  const tint = OP_TINT[op] ?? 'bg-neutral-soft text-neutral-ink';
  return (
    <span className={cn('grid h-7 w-7 shrink-0 place-items-center rounded-md', tint)}>
      <Icon className="h-[15px] w-[15px]" strokeWidth={2.25} />
    </span>
  );
}

/** The line above a bubble that says who is talking.
 *
 *  A transcript of two speakers needs to name them somewhere, and doing it in
 *  the bubble's own styling alone (dark = you, light = model) asks the reader to
 *  learn a convention before they can read the first exchange. The label is the
 *  convention written down; the bubble is the shorthand it teaches. */
function Speaker({ who, avatar, meta }: { who: string; avatar: ReactNode; meta?: string }) {
  return (
    <div
      className={cn(
        'flex items-center gap-1.5 text-xs font-extrabold text-ink-3',
        who === 'You' && 'flex-row-reverse',
      )}
    >
      {avatar}
      <span>{who}</span>
      {meta && <span className="font-semibold text-line-strong">· {meta}</span>}
    </div>
  );
}

/** The Composer's mark, at bubble scale. */
function ComposerAvatar() {
  return (
    <span className="grid h-[19px] w-[19px] shrink-0 place-items-center rounded-sm bg-compose">
      <Sparkles className="h-[11px] w-[11px] text-white" strokeWidth={2.5} aria-hidden />
    </span>
  );
}

/** What *you* said: solid ink, right-aligned, no violet anywhere on it.
 *
 *  It was a violet wash, which broke the one rule this panel's colour buys —
 *  violet means the Composer wrote it and you have not accepted it. Your own
 *  message is the single thing in the transcript that is neither. Ink against
 *  the model's bordered light bubble also separates the two speakers by
 *  *weight* rather than by hue, so the alternation stays readable to a reader
 *  who cannot tell the two colours apart. */
export function ComposerUserBubble({ content }: { content: string }) {
  return (
    <div className="flex flex-col items-end gap-1.5">
      <Speaker
        who="You"
        avatar={
          <span
            aria-hidden
            className="grid h-[19px] w-[19px] shrink-0 place-items-center rounded-sm bg-line-strong font-extrabold text-white"
          >
            <User className="h-[11px] w-[11px]" strokeWidth={2.5} />
          </span>
        }
      />
      <div className="max-w-[92%] rounded-md rounded-br-sm bg-ink px-3 py-2.5 text-sm font-medium leading-relaxed text-ink-inv">
        {content}
      </div>
    </div>
  );
}

/** The model's prose — its streamed commentary and the synthesized closing
 *  summary alike — as a bubble under its own name, mirroring the user's.
 *
 *  It used to be an unboxed line beside a small mark, on the argument that prose
 *  narrating a card should sit flush above it. That reads fine on the summary
 *  line and badly on everything else: an explanation turn answers a
 *  question in three sentences and produces *no* card, and unboxed those
 *  sentences had no left edge, no surface of their own, and nothing to
 *  distinguish them from panel chrome. Both speakers get a bubble; the card
 *  below simply follows it. */
export function ComposerLine({
  content,
  streaming,
  muted,
}: {
  content: string;
  streaming?: boolean;
  muted?: boolean;
}) {
  return (
    <div className="flex flex-col items-start gap-1.5">
      <Speaker who="Composer" avatar={<ComposerAvatar />} meta={streaming ? undefined : 'just now'} />
      <div
        className={cn(
          'max-w-[92%] rounded-md rounded-bl-sm border border-line bg-nested px-3 py-2.5 text-sm leading-relaxed',
          muted ? 'text-ink-3' : 'text-ink-2',
        )}
      >
        <p className="whitespace-pre-line">
          {content}
          {streaming && (
            <span
              aria-hidden
              className="ml-0.5 inline-block h-3.5 w-[2px] translate-y-[2px] animate-pulse bg-compose-ink"
            />
          )}
        </p>
      </div>
    </div>
  );
}

/** The header every card in the transcript wears: what it is, how much of it
 *  there is, and what it cost. One component so the streamed build card and the
 *  derived proposal card cannot drift into two different headers for what is,
 *  from the reader's side, the same object seen at two moments. */
function CardHeader({ count, elapsedMs }: { count: number; elapsedMs?: number | null }) {
  return (
    <div className="flex items-center gap-2 border-b border-line bg-nested px-3 py-2">
      <span className="text-xs font-extrabold text-ink">Plan</span>
      <span className="rounded-full bg-compose-soft px-2 py-px text-xs font-bold text-compose-ink">
        {count === 1 ? '1 change' : `${count} changes`}
      </span>
      {elapsedMs != null && (
        <span className="ml-auto text-xs font-semibold tabular-nums text-ink-3">
          {elapsedMs < 950 ? `${Math.round(elapsedMs)} ms` : `${(elapsedMs / 1000).toFixed(1)} s`}
        </span>
      )}
    </div>
  );
}

export function ComposerBuildCard({
  items,
  streaming,
  applied,
  onUndo,
  canUndo,
}: {
  items: FlowEditItem[];
  /** The last row in this card is still being written — a spinner replaces
   *  its checkmark while the turn is in flight. */
  streaming: boolean;
  /** `composer_done` landed and the definition was applied to the canvas. */
  applied: boolean;
  onUndo?: () => void;
  canUndo?: boolean;
}) {
  const addedNodes = items.filter((item) => item.op === 'add_node').length;
  const changeLabel =
    addedNodes > 0
      ? `Applied to canvas · +${addedNodes} node${addedNodes === 1 ? '' : 's'}`
      : `Applied to canvas · ${items.length} change${items.length === 1 ? '' : 's'}`;

  return (
    <div
      className={cn(
        'overflow-hidden rounded-lg border bg-surface',
        streaming ? 'border-compose-soft-2' : 'border-line',
      )}
    >
      <CardHeader count={items.length} />
      {items.map((item, index) => {
        const isLastRow = index === items.length - 1;
        const rowStreaming = streaming && isLastRow;
        return (
          <div key={item.id}>
            {index > 0 && <div className="mx-3.5 h-px bg-line" />}
            <div
              className={cn(
                'flex items-center gap-2.5 px-3.5 py-2.5',
                rowStreaming && 'animate-pulse',
              )}
            >
              <EditRowIcon op={item.op} />
              <span className="min-w-0 flex-1 text-sm font-medium leading-snug text-ink-2">
                {item.summary}
              </span>
              {rowStreaming ? (
                <span
                  aria-hidden
                  className="h-[15px] w-[15px] shrink-0 animate-spin rounded-full border-2 border-compose-soft-2 border-t-compose"
                />
              ) : (
                <Check className="h-[15px] w-[15px] shrink-0 text-good-ink" strokeWidth={2.5} />
              )}
            </div>
          </div>
        );
      })}
      {applied && (
        <div className="flex items-center justify-between gap-2.5 border-t border-line bg-surface-2 px-3 py-2">
          <span className="flex items-center gap-1.5 text-xs font-semibold text-good-ink">
            <span className="grid h-4 w-4 place-items-center rounded-full bg-good-soft">
              <Check className="h-2.5 w-2.5" strokeWidth={3} />
            </span>
            {changeLabel}
          </span>
          {onUndo && canUndo && (
            <button
              type="button"
              onClick={onUndo}
              className="ml-auto flex h-7 items-center gap-1.5 rounded-btn border border-line-2 bg-surface px-2.5 text-xs font-semibold text-ink-2 hover:bg-surface-2"
            >
              <Undo2 className="h-3.5 w-3.5" />
              Undo
            </button>
          )}
        </div>
      )}
    </div>
  );
}

/** The card: the same rows, one decision, and the three states a proposal can
 *  be in. It replaces the build card for the turn that produced it (see
 *  `groupComposerMessages`) rather than sitting beside it — the streamed chips
 *  and the derived list describe the same edits, and a panel that shows both
 *  asks the user to read the turn twice and then work out which one Apply is
 *  about.
 *
 *  The rows are buttons even before there is anything to decide, which is:
 *  hovering one lights the steps it names on the canvas, clicking one goes
 *  there. That is what turns a receipt into a way of navigating the flow, and
 *  it stays true after the decision — "which step did it add?" is a question
 *  people ask *after* applying. */
export function ComposerProposalCard({
  item,
  isLast,
  onApply,
  onDiscard,
  onUndo,
  canUndo,
  onHoverChange,
  onGoToChange,
}: {
  item: ProposalItem;
  /** The most recent proposal in the transcript. An older one's Apply would
   *  silently revert everything decided since, so only the last is offered a
   *  way back — the same rule the build card's Undo already follows. */
  isLast: boolean;
  onApply?: () => void;
  onDiscard?: () => void;
  onUndo?: () => void;
  canUndo?: boolean;
  onHoverChange?: (change: ProposedChange | null) => void;
  onGoToChange?: (change: ProposedChange) => void;
}) {
  const { changes, status, addedNodes } = item;
  const count = changes.length;
  const pending = status === 'pending';

  return (
    <div
      data-testid="composer-proposal"
      data-status={status}
      className={cn(
        'overflow-hidden rounded-lg border bg-surface',
        pending ? 'border-compose-soft-2' : 'border-line',
        status === 'discarded' && 'opacity-70',
      )}
    >
      <CardHeader count={count} elapsedMs={item.elapsedMs} />
      {changes.map((change, index) => (
        <div key={change.id}>
          {index > 0 && <div className="mx-3.5 h-px bg-line" />}
          <button
            type="button"
            data-testid="change-row"
            data-change={change.id}
            onMouseEnter={() => onHoverChange?.(change)}
            onMouseLeave={() => onHoverChange?.(null)}
            onFocus={() => onHoverChange?.(change)}
            onBlur={() => onHoverChange?.(null)}
            onClick={() => onGoToChange?.(change)}
            className="flex w-full items-center gap-2.5 px-3.5 py-2.5 text-left hover:bg-surface-2"
          >
            <EditRowIcon op={change.kind} />
            <span className="min-w-0 flex-1">
              <span className="block truncate text-sm font-medium leading-snug text-ink-2">
                {change.title}
              </span>
              {change.detail && (
                <span className="block truncate text-xs font-medium leading-snug text-ink-3">
                  {change.detail}
                </span>
              )}
            </span>
          </button>
        </div>
      ))}

      <div className="flex flex-wrap items-center gap-2 border-t border-line bg-nested px-3 py-2.5">
        {pending ? (
          <>
            {/* Apply first and filled, Discard second and outlined. The pair
                used to run the other way, which put the destructive half of a
                two-button choice where the eye lands and dressed the one the
                user came here for as the alternative. */}
            <button
              type="button"
              onClick={onApply}
              className="flex h-8 items-center gap-1.5 rounded-btn bg-compose px-3 text-xs font-bold text-ink-inv hover:bg-compose-hover"
            >
              <Check className="h-3.5 w-3.5" strokeWidth={3} />
              Apply to canvas
            </button>
            <button
              type="button"
              onClick={onDiscard}
              className="flex h-8 items-center rounded-btn border border-line-2 bg-surface px-3 text-xs font-bold text-ink-2 hover:border-line-strong"
            >
              Discard
            </button>
            {/* The reassurance goes under the buttons, on its own line: it is
                the answer to "what happens if I get this wrong", and it has to
                be readable *before* either is pressed rather than tucked
                alongside them competing for the same row. */}
            <span className="basis-full text-xs font-medium text-ink-3">
              Shown dashed on the canvas — nothing is saved until you apply
            </span>
          </>
        ) : status === 'applied' ? (
          <>
            <span className="flex items-center gap-1.5 text-xs font-semibold text-good-ink">
              <span className="grid h-4 w-4 place-items-center rounded-full bg-good-soft">
                <Check className="h-2.5 w-2.5" strokeWidth={3} />
              </span>
              {addedNodes > 0
                ? `Applied to canvas · +${addedNodes} node${addedNodes === 1 ? '' : 's'}`
                : `Applied to canvas · ${count} change${count === 1 ? '' : 's'}`}
            </span>
            {isLast && onUndo && canUndo && (
              <button
                type="button"
                onClick={onUndo}
                className="ml-auto flex h-7 items-center gap-1.5 rounded-btn border border-line-2 bg-surface px-2.5 text-xs font-semibold text-ink-2 hover:bg-surface-2"
              >
                <Undo2 className="h-3.5 w-3.5" />
                Undo
              </button>
            )}
          </>
        ) : (
          <>
            <span className="text-xs font-semibold text-ink-3">
              Discarded · the canvas was not touched
            </span>
            {/* Discarding is a decision, not a delete: the proposal stays
                readable and, while it is still the latest one, re-appliable. */}
            {isLast && onApply && (
              <button
                type="button"
                onClick={onApply}
                className="ml-auto flex h-7 items-center rounded-btn border border-line-2 bg-surface px-2.5 text-xs font-semibold text-ink-2 hover:bg-surface-2"
              >
                Apply after all
              </button>
            )}
          </>
        )}
      </div>
    </div>
  );
}

const TRACE_ITEM_TYPES: ReadonlySet<ChatItem['type']> = new Set(['think', 'act', 'observe']);

/** Whether the turn that produced the build card at `buildCardIndex` has
 *  landed its closing summary yet. Scans past whatever sits between them
 *  rather than checking the very next item: `run_complete`'s banner and the
 *  synthesized assistant summary come from two different `setProgress`
 *  calls (one from the SSE handler, one from the apply effect a tick later),
 *  so after `sortChatItems` the banner can land between the build card and
 *  the summary that actually signals "applied". A `user` item means a new
 *  turn started without ever closing this one (mid-stream reconnect edge
 *  case) — stop there rather than crediting the wrong turn's summary. */
function turnWasApplied(grouped: ComposerRenderItem[], buildCardIndex: number): boolean {
  for (let i = buildCardIndex + 1; i < grouped.length; i += 1) {
    const type = grouped[i]!.type;
    if (type === 'assistant' || type === 'open_items') return true;
    if (type === 'user' || type === 'build_card') return false;
  }
  return false;
}

/** Whether this build card's turn went on to produce a proposal. Scanned
 *  the same way and stopped by the same boundaries as `turnWasApplied` — the
 *  proposal item is appended in the same `setProgress` as the closing summary,
 *  so it lands after the card and before the next turn's user message.
 *
 *  When it did, the card is dropped: its streamed chips and the proposal's
 *  derived rows are two renderings of one set of edits, and the derived one is
 *  the one with the decision on it. The chips still did their job — they were
 *  the live progress while the turn ran. */
function turnProducedProposal(grouped: ComposerRenderItem[], buildCardIndex: number): boolean {
  for (let i = buildCardIndex + 1; i < grouped.length; i += 1) {
    const type = grouped[i]!.type;
    if (type === 'proposal') return true;
    if (type === 'user' || type === 'build_card') return false;
  }
  return false;
}

export function ComposerMessageList({
  items,
  busy,
  onSelectNode,
  onUndo,
  canUndo,
  onApplyProposal,
  onDiscardProposal,
  onHoverChange,
  onGoToChange,
}: {
  items: ChatItem[];
  /** A turn is currently streaming — drives the spinner on the last row of
   *  the last build card, and which card (if any) is still "in progress". */
  busy: boolean;
  onSelectNode?: (nodeId: string) => void;
  /** Wired to the canvas's own history stack; offered only on the most
   *  recently applied build card, and only while it is still the top of that
   *  stack — an older card's Undo would silently do the wrong thing. */
  onUndo?: () => void;
  canUndo?: boolean;
  /** The decision, taken on the proposal card and carried out by the
   *  canvas — `id` names which proposal, so a stale card can never apply the
   *  wrong turn. */
  onApplyProposal?: (id: string) => void;
  onDiscardProposal?: (id: string) => void;
  /** A change row is hovered (or focused), or the pointer left it. */
  onHoverChange?: (change: ProposedChange | null) => void;
  /** A change row was clicked — go to what it names. */
  onGoToChange?: (change: ProposedChange) => void;
}) {
  const grouped = groupComposerMessages(items);
  const lastBuildCardIndex = grouped.map((item) => item.type).lastIndexOf('build_card');
  const lastProposalIndex = grouped.map((item) => item.type).lastIndexOf('proposal');

  const rendered: ReactNode[] = [];
  grouped.forEach((item, index) => {
    if (item.type === 'user') {
      rendered.push(<ComposerUserBubble key={item.id} content={item.content} />);
      return;
    }
    if (item.type === 'assistant') {
      rendered.push(
        <ComposerLine key={item.id} content={item.content} streaming={item.streaming} />,
      );
      return;
    }
    if (item.type === 'proposal') {
      rendered.push(
        <ComposerProposalCard
          key={item.id}
          item={item}
          isLast={index === lastProposalIndex}
          onApply={onApplyProposal ? () => onApplyProposal(item.id) : undefined}
          onDiscard={onDiscardProposal ? () => onDiscardProposal(item.id) : undefined}
          onUndo={onUndo}
          canUndo={canUndo}
          onHoverChange={onHoverChange}
          onGoToChange={onGoToChange}
        />,
      );
      return;
    }
    if (item.type === 'build_card') {
      // Dropped once its turn produced a proposal — the same edits, with
      // the decision on them, are rendered by the card above.
      if (turnProducedProposal(grouped, index)) return;
      const isLast = index === lastBuildCardIndex;
      // A card is "applied" once its turn's closing summary landed — the
      // panel appends that synthesized assistant line the moment
      // `composer_done` is recorded (see `ComposerChatPanel`'s apply effect).
      // A stopped turn never gets that line, so it stays un-applied forever —
      // exactly right, since Stop discards whatever had streamed in.
      const applied = turnWasApplied(grouped, index);
      rendered.push(
        <ComposerBuildCard
          key={item.id}
          items={item.items}
          streaming={busy && isLast && !applied}
          applied={applied}
          onUndo={isLast ? onUndo : undefined}
          canUndo={canUndo}
        />,
      );
      return;
    }
    if (item.type === 'open_items') {
      rendered.push(
        <OpenItemsList key={item.id} items={item.items} onSelectNode={onSelectNode} />,
      );
      return;
    }
    if (item.type === 'guardrail') {
      rendered.push(
        <GuardrailBadge
          key={item.id}
          rule={item.rule}
          action={item.action}
          detail={item.detail}
        />,
      );
      return;
    }
    if (item.type === 'retracted') {
      rendered.push(<RetractedBubble key={item.id} />);
      return;
    }
    if (item.type === 'banner') {
      // A successful turn already reads through its build card + closing
      // line; the generic run banner would only repeat that. Failure and
      // cancellation still need their own word — those carry the reason.
      if (item.status === 'succeeded') return;
      rendered.push(<RunBanner key={item.id} status={item.status} message={item.message} />);
      return;
    }
    if (TRACE_ITEM_TYPES.has(item.type)) return;
  });

  return <div className="flex flex-col gap-3">{rendered}</div>;
}

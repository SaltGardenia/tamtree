/**
 * The step panel's card and strip system.
 *
 * The panel body used to be a flat run of fields separated by `<hr>`, with
 * loose grey prose doing the work of a callout. This card turns the body into **one
 * scroll of cards**, and a scroll of cards only reads as structure if the cards
 * agree on their type scale, their header, and their spacing. That agreement
 * lives here rather than in each caller.
 *
 * **Why not `components/ui`'s `Disclosure`.** It exists and it is the right
 * component — on a detail *page*. Its header is `text-base` with 16px padding
 * and a 32px icon chip, sized for a page's reading column. The inspector is a
 * 360–560px dock, and the panel fixes its scale at 13px section titles with a 22px
 * icon tile. Passing that in as overrides would leave two components claiming
 * one job with the panel's scale reachable only through a className, which is
 * how the page and the panel drift a pixel apart per change. So: same idea,
 * the panel's own scale, and `<details>` underneath for the same reason the
 * page component uses it — keyboard operation, `aria-expanded`, and
 * find-in-page all come free and correct.
 */

import { ChevronDown, type LucideIcon } from 'lucide-react';
import { createContext, useContext, type ReactNode } from 'react';

import { cn } from '../../lib/ui/utils';
import type { CardSummary } from './card-inventory';
import { usePanelScale } from './panel-scale';

/** The panel's advisory tones.
 *
 *  `ai` is **compose**, the Composer's violet, so a model-authored suggestion
 *  reads as coming from the same place the Composer does — and so does every
 *  other AI control in the panel (Ask AI, Generate). It used to borrow brand,
 *  back when brand *was* the Composer's tint; once the Composer went violet,
 *  that left AI in two colours and orange meaning both "act" and "a model". */
export type StripTone = 'info' | 'warn' | 'error' | 'ai';

const STRIP_CLASS: Record<StripTone, string> = {
  info: 'border-line-2 bg-surface-2 text-ink-2',
  warn: 'border-warn/40 bg-warn-soft text-warn-ink',
  error: 'border-danger/40 bg-danger-soft text-danger-ink',
  ai: 'border-compose/40 bg-compose-soft text-compose-ink',
};

export interface AdvisoryStripProps {
  tone?: StripTone;
  icon?: LucideIcon;
  children: ReactNode;
  /** Trailing action — a button, never a second paragraph. */
  action?: ReactNode;
  className?: string;
}

/**
 * One line of advice with a tone, replacing the loose grey helper prose the
 * panel scattered between fields. A strip says one thing and optionally offers
 * one way to act on it; anything longer belongs in a card.
 *
 * Tone is never carried by colour alone — every caller passes an icon, and the
 * text says what the colour means.
 */
export function AdvisoryStrip({
  tone = 'info',
  icon: Icon,
  children,
  action,
  className,
}: AdvisoryStripProps) {
  return (
    <div
      className={cn(
        'flex items-start gap-2 rounded-btn border px-2.5 py-2 text-xs leading-snug',
        STRIP_CLASS[tone],
        className,
      )}
    >
      {Icon && <Icon className="mt-px size-3.5 shrink-0" aria-hidden />}
      <span className="min-w-0 flex-1">{children}</span>
      {action && <span className="shrink-0">{action}</span>}
    </div>
  );
}

export interface StepCardProps {
  title: string;
  icon?: LucideIcon;
  /** One line under the title. Say when this matters, not what it is. */
  description?: ReactNode;
  /** Right-hand slot in the header — a count, a chip, a small control. */
  accessory?: ReactNode;
  /** Render as a `<details>` disclosure. The Advanced card is the reason this
   *  exists; a card that is always open should not pay for a twisty. */
  collapsible?: boolean;
  defaultOpen?: boolean;
  /** Cards sharing a `group` behave as an accordion: opening one closes the
   *  others (the native `<details name>` behaviour). */
  group?: string;
  /** Draw no header at all — the body's own first row is the title (the Code
   *  step, whose field row already reads `CODE * · language · Run code`). */
  headless?: boolean;
  /** Draw as one row of a joined list inside a card, not a card of its own:
   *  title, its one-line `description` and a twisty, so closed it costs one
   *  line (an agent's six sections, inside its agent card). */
  row?: boolean;
  className?: string;
  /** Padding-free body, for a card whose content is its own frame (a table). */
  flush?: boolean;
  /** An anchor the canvas can scroll to (a capability tile's facet). */
  id?: string;
  children: ReactNode;
}

/** The card header, shared by both the static and the collapsible shape so the
 *  two cannot drift. */
function CardHead({
  title,
  icon: Icon,
  description,
  accessory,
  twisty,
}: Pick<StepCardProps, 'title' | 'icon' | 'description' | 'accessory'> & { twisty?: boolean }) {
  const workbench = usePanelScale() === 'workbench';
  return (
    <>
      {Icon && (
        <span
          className="flex size-[22px] shrink-0 items-center justify-center rounded-sm bg-surface-2 text-ink-2"
          aria-hidden
        >
          <Icon className="size-[13px]" />
        </span>
      )}
      <span className="min-w-0 flex-1">
        {/* `text-sm` is this scale's 13px — the section size, sentence case.
            Written as the token rather than an arbitrary pixel value: the
            page-conformance gate refuses those outright, and it is right to,
            since the two drift the moment the scale moves. (That gate greps the
            file, so naming the offending class here — even in prose — trips it.
            Learned the direct way.) Not a heading element by
            default: the panel is a form, and a card title that announces itself
            as an `<h3>` in a list of eight is noise in a screen reader's
            outline. `title` carries the meaning; the fields carry the labels. */}
        <span
          className={cn('block truncate font-[650] text-ink', workbench ? 'text-base' : 'text-sm')}
        >
          {title}
        </span>
        {description && (
          <span
            className={cn('mt-0.5 block leading-snug text-ink-3', workbench ? 'text-sm' : 'text-xs')}
          >
            {description}
          </span>
        )}
      </span>
      {accessory && <span className="shrink-0">{accessory}</span>}
      {twisty && (
        <ChevronDown
          aria-hidden
          className="size-4 shrink-0 text-ink-3 transition-transform duration-fast ease-standard group-open:rotate-180"
        />
      )}
    </>
  );
}

/** True inside a framed card's body. A field group there (`CompactSettingsList`)
 *  draws no frame of its own: a box inside a box, one hairline lighter, is
 *  what made two borders read as two kinds of section. */
const InCardContext = createContext(false);

export function useInCard(): boolean {
  return useContext(InCardContext);
}

const HEAD_CLASS = 'flex items-center gap-2 px-3 py-2.5';
const BODY_CLASS = 'flex flex-col gap-3.5';

export function StepCard({
  title,
  icon,
  description,
  accessory,
  collapsible,
  defaultOpen = false,
  group,
  headless,
  row,
  className,
  flush,
  id,
  children,
}: StepCardProps) {
  const scale = usePanelScale();
  if (headless) {
    return <section className={cn(BODY_CLASS, className)}>{children}</section>;
  }
  if (row || (group && collapsible)) {
    return (
      <SettingsRow
        title={title}
        description={description}
        accessory={accessory}
        defaultOpen={defaultOpen}
        group={group}
        id={id}
        className={className}
      >
        {children}
      </SettingsRow>
    );
  }
  /* Both scales draw the same framed card. The workbench used to draw flat
     sections — a 16px heading over a divider — and a scroll of those read as
     one long page with nothing standing out; a frame per card is what lets
     the eye find a card. The workbench keeps its larger type and gutter. */
  const frame = 'rounded-md border border-line-2 bg-surface';

  if (collapsible) {
    return (
      <details open={defaultOpen} className={cn('group', frame, className)}>
        <summary
          className={cn(
            HEAD_CLASS,
            'cursor-pointer list-none rounded-md hover:bg-hover',
            '[&::-webkit-details-marker]:hidden',
          )}
        >
          <CardHead
            title={title}
            icon={icon}
            description={description}
            accessory={accessory}
            twisty
          />
        </summary>
        <div
          className={cn(
            'border-t border-line',
            BODY_CLASS,
            !flush && (scale === 'workbench' ? 'p-4' : 'px-3 py-3'),
          )}
        >
          <InCardContext.Provider value={!flush}>{children}</InCardContext.Provider>
        </div>
      </details>
    );
  }

  return (
    <section id={id} className={cn(frame, className)}>
      <div className={cn(HEAD_CLASS, 'border-b border-line')}>
        <CardHead title={title} icon={icon} description={description} accessory={accessory} />
      </div>
      <div className={cn(BODY_CLASS, !flush && (scale === 'workbench' ? 'p-4' : 'px-3 py-3'))}>
        <InCardContext.Provider value={!flush}>{children}</InCardContext.Provider>
      </div>
    </section>
  );
}

/**
 * One row of a joined settings list (the Code step's Output shape, Packages,
 * Limits & access; an agent's six sections). The parent draws the frame and
 * the dividers; the row is only a title, its one-line summary and a twisty,
 * so closed it costs one quiet line. `group` makes sibling rows an accordion
 * (`<details name>`).
 */
function SettingsRow({
  title,
  description,
  accessory,
  defaultOpen,
  group,
  id,
  className,
  children,
}: Pick<
  StepCardProps,
  'title' | 'description' | 'accessory' | 'defaultOpen' | 'group' | 'id' | 'className' | 'children'
>) {
  return (
    <details
      open={defaultOpen}
      name={group}
      id={id}
      className={cn('group border-t border-line first:border-t-0', className)}
    >
      <summary className="flex cursor-pointer list-none items-center gap-3 px-3.5 py-3 hover:bg-hover [&::-webkit-details-marker]:hidden">
        <span className="min-w-0 flex-1">
          <span className="block text-sm font-[650] text-ink">{title}</span>
          {description && (
            <span className="mt-0.5 block text-xs leading-snug text-ink-3">{description}</span>
          )}
        </span>
        {accessory && (
          // A control in the summary (a mode switch) acts, it does not toggle
          // the row: the click stops here before the `<summary>` sees it.
          <span className="shrink-0" onClick={(event) => event.preventDefault()}>
            {accessory}
          </span>
        )}
        <ChevronDown
          aria-hidden
          className="size-4 shrink-0 text-ink-3 transition-transform duration-fast ease-standard group-open:rotate-180"
        />
      </summary>
      <div className={cn(BODY_CLASS, 'px-3.5 pb-4')}>{children}</div>
    </details>
  );
}

/**
 * C-B4 — what a collapsed card says about itself: how much is in it, and
 * whether it is owed anything.
 *
 * Rendered into `StepCard`'s `accessory` slot, which is why it is here rather
 * than in the panel: the header is this file's, and a badge sized somewhere
 * else would drift from it the first time the scale moves.
 *
 * The dot is never the only carrier of its meaning — it has a `title` and an
 * accessible label, because "there is a small orange circle here" is not
 * information a screen reader or a colour-blind reader can act on.
 */
export function CardBadge({ count, needsAttention }: CardSummary) {
  if (count == null && !needsAttention) return null;
  return (
    <span className="flex items-center gap-1.5">
      {count != null && <span className="text-xs tabular-nums text-ink-3">{count}</span>}
      {needsAttention && (
        <span
          title="Something required is still empty in here"
          className="size-1.5 rounded-full bg-warn"
        >
          <span className="sr-only">Something required is still empty in here</span>
        </span>
      )}
    </span>
  );
}

export interface InlineDisclosureProps {
  title: string;
  /** One line under the title, visible while shut — the part that has to earn
   *  the click. */
  description?: ReactNode;
  /** Right-hand slot in the summary: a count, a chip. */
  accessory?: ReactNode;
  defaultOpen?: boolean;
  /** Controlled mode, for a caller that owns open-state — the Inputs card is
   *  shut by default, and a picker that creates a row must *not* open it
   *  (the caret is in the editor; the closed summary is the visible consent).
   *  Omitted, the disclosure stays uncontrolled and `defaultOpen` applies. */
  open?: boolean;
  onOpenChange?: (open: boolean) => void;
  children: ReactNode;
}

/**
 * A disclosure *inside* a card, at the card's own scale.
 *
 * `StepCard collapsible` is the card-level twisty and is too heavy here: it
 * draws a frame, a 22px icon tile and a header border, and nesting one inside
 * another card gives you two boxes with two borders one pixel apart. This is
 * the same `<details>` mechanics — keyboard operation, `aria-expanded`,
 * find-in-page — with a hairline and a label instead of a frame.
 *
 * Built for the `output_schema`: a field that belongs *under the editor that
 * produces it* and should not be the second thing you see when you open the
 * step.
 */
export function InlineDisclosure({
  title,
  description,
  accessory,
  defaultOpen = false,
  open,
  onOpenChange,
  children,
}: InlineDisclosureProps) {
  const controlled = open !== undefined;
  return (
    <details
      // `open` is the same attribute either way; what differs is whether the
      // element or the caller owns it. `onToggle` fires for the native twisty
      // too, so a controlled caller hears the author's own clicks and does not
      // fight them.
      {...(controlled ? { open } : { open: defaultOpen })}
      onToggle={
        onOpenChange
          ? (event) => onOpenChange((event.currentTarget as HTMLDetailsElement).open)
          : undefined
      }
      className="group rounded-md border border-line-2 px-3 py-2.5"
    >
      <summary className="flex cursor-pointer list-none items-center gap-2 [&::-webkit-details-marker]:hidden">
        <ChevronDown
          aria-hidden
          className="size-3.5 shrink-0 text-ink-3 transition-transform duration-fast ease-standard group-open:rotate-180"
        />
        <span className="min-w-0 flex-1">
          <span className="block truncate text-xs font-[650] text-ink-2">{title}</span>
          {description && (
            <span className="mt-0.5 block text-xs leading-snug text-ink-3">{description}</span>
          )}
        </span>
        {accessory && <span className="shrink-0">{accessory}</span>}
      </summary>
      <div className="pt-2.5">{children}</div>
    </details>
  );
}

export interface CompactEmptyProps {
  icon?: LucideIcon;
  children: ReactNode;
  action?: ReactNode;
}

/**
 * The empty state: a filled row — icon tile, one line, an action — not a
 * paragraph and not a large dashed box. An empty state is a fact plus a way
 * out of it; a dashed rectangle the size of the content it lacks just prints
 * the absence bigger.
 */
export function CompactEmpty({ icon: Icon, children, action }: CompactEmptyProps) {
  return (
    <div className="flex items-center gap-2.5 rounded-btn bg-surface-2 px-2.5 py-2.5">
      {Icon && (
        <span
          className="flex size-[22px] shrink-0 items-center justify-center rounded-sm bg-surface text-ink-3"
          aria-hidden
        >
          <Icon className="size-[13px]" />
        </span>
      )}
      <span className="min-w-0 flex-1 text-xs leading-snug text-ink-2">{children}</span>
      {action && <span className="shrink-0">{action}</span>}
    </div>
  );
}

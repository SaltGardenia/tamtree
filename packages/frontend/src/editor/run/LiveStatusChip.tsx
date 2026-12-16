/**
 * LiveStatusChip — what is live, and whether it is on.
 *
 * The Active switch used to sit in the Draft ▾ menu of `PublishControls`,
 * beside Version history and Discard draft. It has nothing to do with the
 * draft: it decides whether the *live version's* triggers fire. People
 * published, saw nothing happen, and never found out the workflow was off.
 *
 * So live status is its own chip, separate from the draft (design rule 4):
 *
 * - **Never published** — `Not published yet`, grey dot, no menu: there is
 *   nothing live to switch on yet.
 * - **Active** — `vN live · Active ▾` with a green dot.
 * - **Inactive, with triggers** — amber, with an inline **Activate**. This is
 *   the state people got stuck in, so it is the one that asks to be fixed.
 * - **Nothing fires by itself** — `vN live ▾`, grey, and no Active/Inactive
 *   word: the live version has only a manual or sub-workflow trigger, which
 *   `is_active` does not gate, so either word would claim something untrue.
 *   While off, the menu shows a "Runs by hand" row instead of the switch;
 *   while on (switched on before the last trigger was removed) the switch
 *   stays, so it can be turned off.
 * - **Inactive, no warning** — `vN live · Inactive ▾`, grey: while the live
 *   version loads, or when the draft has removed every self-firing trigger
 *   (the amber Activate would switch on a trigger you deleted).
 *
 * Its menu holds the Active row with a line naming the triggers it runs or
 * pauses (rule 5, `live-triggers.ts`), then Version history and Discard draft.
 * Draft changes show only as the count on Publish.
 */

import { AlertTriangle, ChevronDown, Hand, History, RotateCcw } from 'lucide-react';

import { Button, Menu, MenuContent, MenuItem, MenuSeparator, MenuTrigger, Switch, Timestamp, Tooltip } from '../../components/ui';
import { cn } from '../../lib/ui/utils';
import { activeLine, pausedTriggersTitle } from '../live-triggers';
import { liveStatus } from '../canvas/toolbar-layout';

export interface LiveStatusChipProps {
  publishedVersion: number;
  isActive: boolean;
  /** Self-firing triggers in the live version (`liveTriggerNames`); `null`
   *  while the live version loads. */
  triggerNames: readonly string[] | null;
  /** The draft still has a self-firing trigger. When it has removed them all,
   *  an inactive chip stays grey: Activate would arm a trigger you deleted. */
  draftHasTriggers?: boolean;
  /** When the live version was published; `null` while unknown. */
  publishedAt?: string | null;
  /** Changed steps + connections since the live version; `null` while unknown. */
  changeCount?: number | null;
  togglePending: boolean;
  /** A promotion gate is running: neither the switch nor a discard may race it. */
  gating?: boolean;
  onToggleActive: (next: boolean) => void;
  onOpenHistory?: () => void;
  /** Reset the draft to the live version. Offered only while they differ. */
  onDiscardDraft?: () => void;
}

export function LiveStatusChip({
  publishedVersion,
  isActive,
  triggerNames,
  draftHasTriggers = true,
  publishedAt = null,
  changeCount = null,
  togglePending,
  gating = false,
  onToggleActive,
  onOpenHistory,
  onDiscardDraft,
}: LiveStatusChipProps) {
  const status = liveStatus(
    publishedVersion,
    isActive,
    triggerNames === null ? null : triggerNames.length > 0,
    draftHasTriggers,
  );

  if (status === 'unpublished') {
    return (
      <span
        data-testid="live-status-chip"
        className="inline-flex h-7 shrink-0 items-center gap-1.5 whitespace-nowrap rounded-full border border-line bg-nested px-2.5 text-sm font-medium text-ink-2"
      >
        <span aria-hidden className="size-1.5 rounded-full bg-ink-3" />
        Not published yet
      </span>
    );
  }

  const live = `v${publishedVersion} live`;
  const manual = status === 'manual';
  const word = isActive ? 'Active' : 'Inactive';
  /* The chip's name: no on/off word when nothing would be switched. */
  const title = manual ? live : `${live} · ${word}`;
  const amber = status === 'inactive-triggers';
  /* Nothing to switch on, so the menu shows how it runs instead of a switch;
     while on, the switch stays, so the flag can be turned off. */
  const switchLocked = manual && !isActive;
  /* Nothing to discard when the draft is the live version; an unknown count
     (still loading) still offers it — the confirm says what it does. */
  const canDiscard = Boolean(onDiscardDraft) && changeCount !== 0;
  const changes =
    changeCount && changeCount > 0
      ? ` · the draft has ${changeCount} ${changeCount === 1 ? 'change' : 'changes'} since`
      : '';

  return (
    <div className="flex shrink-0 items-center gap-1" data-testid="live-status-chip" data-status={status}>
      <Menu>
        <Tooltip
          content={amber ? pausedTriggersTitle(triggerNames ?? []) : manual ? `${live} · runs by hand` : title}
        >
          <MenuTrigger asChild>
            <Button
              variant="secondary"
              size="sm"
              aria-label={`${title}. Open live status`}
              className={cn(
                'rounded-full px-2.5 font-semibold',
                amber && 'border-warn bg-warn-soft text-warn-ink hover:border-warn hover:bg-warn-soft',
              )}
            >
              {amber ? (
                <AlertTriangle className="h-3.5 w-3.5" aria-hidden />
              ) : (
                <span
                  aria-hidden
                  className={cn('size-1.5 rounded-full', isActive && !manual ? 'bg-good' : 'bg-ink-3')}
                />
              )}
              <span className="whitespace-nowrap">{title}</span>
              <ChevronDown className={cn('h-3.5 w-3.5', amber ? 'text-warn-ink' : 'text-ink-3')} aria-hidden />
            </Button>
          </MenuTrigger>
        </Tooltip>
        <MenuContent className="min-w-[260px]">
          <div className="px-4 py-2">
            <div className="text-sm font-semibold text-ink">{live}</div>
            {(publishedAt || changes) && (
              <p className="mt-0.5 text-xs leading-snug text-ink-3">
                {publishedAt ? (
                  <>
                    Published <Timestamp iso={publishedAt} />
                  </>
                ) : (
                  'Published'
                )}
                {changes}
              </p>
            )}
          </div>
          <MenuSeparator />
          {switchLocked ? (
            /* Nothing to switch on, so no switch: a greyed-out one reads as
               broken. The row says how the workflow runs, laid out like the
               menu items under it. */
            <div className="flex items-start gap-3 px-4 py-2" data-testid="runs-by-hand">
              <Hand className="mt-0.5 h-4 w-4 shrink-0 text-ink-3" aria-hidden />
              <span className="text-sm font-medium text-ink">
                Runs by hand
                <span className="block text-xs font-normal leading-snug text-ink-3">
                  {activeLine(publishedVersion, isActive, triggerNames)}
                </span>
              </span>
            </div>
          ) : (
            /* Not a MenuItem: selecting a menu item closes the menu, and a
               toggle that dismisses its own container gives you no chance to
               see what it did. The row is a label wrapping the switch instead. */
            <label className="flex cursor-pointer items-center justify-between gap-3 px-4 py-2 text-sm font-medium text-ink hover:bg-hover">
              <span>
                Active
                <span className="block text-xs font-normal text-ink-3">
                  {activeLine(publishedVersion, isActive, triggerNames)}
                </span>
              </span>
              <Switch
                checked={isActive}
                disabled={togglePending || gating}
                onCheckedChange={onToggleActive}
                aria-label="Active"
              />
            </label>
          )}
          {(onOpenHistory || canDiscard) && <MenuSeparator />}
          {onOpenHistory && (
            <MenuItem icon={<History className="h-4 w-4" />} onSelect={() => onOpenHistory()}>
              Version history…
            </MenuItem>
          )}
          {canDiscard && (
            <MenuItem
              icon={<RotateCcw className="h-4 w-4" />}
              disabled={gating}
              onSelect={() => onDiscardDraft?.()}
            >
              Discard draft (reset to v{publishedVersion})…
            </MenuItem>
          )}
        </MenuContent>
      </Menu>
      {/* The fix, one click from the warning: the state people got stuck in
          is the one that carries its own way out. */}
      {amber && (
        <Button
          size="sm"
          variant="secondary"
          className="rounded-full border-warn bg-warn font-semibold text-ink hover:border-warn hover:bg-warn"
          disabled={togglePending || gating}
          onClick={() => onToggleActive(true)}
        >
          Activate
        </Button>
      )}
    </div>
  );
}

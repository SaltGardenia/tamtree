/**
 * /budgets — workspace spend controls: month-to-date usage from
 * `usage_ledger`, set or clear a monthly USD cap, and see spend against the
 * limit in plain language.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';

import { Button, Input, Label, LIST_PAGE_FRAME, PageHeader, Switch, TableSkeleton } from '../components/ui';
import {
  deleteBudget,
  getUsageSummary,
  putBudget,
  type Budget,
  type UsageSummary,
} from '../lib/api/budgets';
import { cn } from '../lib/ui/utils';
import { formatWith } from '../lib/ui/format';

const EMPTY_LIMIT = '';

/** What a brand-new budget starts at — mirrors migrations 0094 and 0097. */
const DEFAULT_WARN_PCT = 80;
const DEFAULT_UNPRICED_ALLOWANCE = 0;

function parseUsd(value: string): number {
  const parsed = Number.parseFloat(value);
  return Number.isFinite(parsed) ? parsed : 0;
}

function formatUsd(value: string | number): string {
  const amount = typeof value === 'number' ? value : parseUsd(value);
  return new Intl.NumberFormat(undefined, {
    style: 'currency',
    currency: 'USD',
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  }).format(amount);
}

function formatMonth(month: string): string {
  const [year, monthPart] = month.split('-').map(Number);
  if (!year || !monthPart) return month;
  // A calendar month, not a moment: named in UTC so no timezone can shift
  // the first of the month into the month before.
  return formatWith(
    Date.UTC(year, monthPart - 1, 1),
    { month: 'long', year: 'numeric' },
    { timeZone: 'UTC' },
  );
}

function formatTokens(count: number): string {
  return new Intl.NumberFormat().format(count);
}

/**
 * What the month's spend figure is worth. Part of it may be a public rate
 * card rather than a bill, and some calls may be in the figure at all — a
 * budget checked against a total that silently omits spend is the pricing bug
 * relocated somewhere it costs money.
 *
 * `null` when everything priced exactly, which is the case worth saying
 * nothing about.
 */
function spendCaveat(summary: UsageSummary): string | null {
  const estimated = parseUsd(summary.cost_estimated);
  const unpriced = summary.unpriced_calls;
  const parts: string[] = [];
  if (estimated > 0) parts.push(`${formatUsd(estimated)} estimated`);
  if (unpriced > 0) parts.push(`${unpriced} ${unpriced === 1 ? 'call' : 'calls'} not priced`);
  return parts.length > 0 ? `Includes ${parts.join(' · ')}` : null;
}

/**
 * The budget's second refusal, decision 1: unpriced calls have no cost, so they
 * sum to nothing and a model with no price would otherwise run free against the
 * cap. `unpriced_block_count` is the allowance; `0` means the gate is off.
 */
function unpricedBlocked(summary: UsageSummary): boolean {
  const allowance = summary.budget?.unpriced_block_count ?? 0;
  return allowance > 0 && summary.unpriced_calls >= allowance;
}

function usageMeter(summary: UsageSummary) {
  const budget = summary.budget;
  if (!budget?.enabled) return null;
  const spent = parseUsd(summary.cost_usd);
  const limit = parseUsd(budget.monthly_limit_usd);
  if (limit <= 0) return null;
  const ratio = Math.min(spent / limit, 1);
  const over = spent > limit;
  // Decision 2: the warn tier, which until now was a column nothing read and a
  // hardcoded 0.85 in this file. Both are gone; the workspace's own threshold
  // colours the bar and says why, before the hard stop rather than at it.
  const warnAt = (limit * budget.warn_threshold_pct) / 100;
  const warning = !over && spent >= warnAt;
  const blocked = unpricedBlocked(summary);
  return (
    <div className="mt-4">
      <div className="flex items-baseline justify-between text-sm">
        <span className="text-ink-2">Budget usage</span>
        <span
          className={cn(
            'font-semibold',
            over ? 'text-danger-ink' : warning ? 'text-running-ink' : 'text-ink',
          )}
        >
          {formatUsd(spent)} of {formatUsd(limit)}
        </span>
      </div>
      <div
        className="mt-2 h-2 overflow-hidden rounded-full bg-surface-2"
        role="meter"
        aria-valuemin={0}
        aria-valuemax={limit}
        aria-valuenow={spent}
        aria-label="Monthly spend versus budget"
      >
        <div
          className={cn(
            'h-full rounded-full transition-[width]',
            over ? 'bg-danger-ink' : warning ? 'bg-running-ink' : 'bg-brand',
          )}
          style={{ width: `${Math.max(ratio * 100, spent > 0 ? 2 : 0)}%` }}
        />
      </div>
      {over && (
        <p className="mt-2 text-sm text-danger-ink">
          You&apos;ve reached your monthly budget — new runs are paused until you raise the limit or
          the month resets.
        </p>
      )}
      {warning && (
        <p className="mt-2 text-sm text-running-ink">
          You&apos;re past {budget.warn_threshold_pct}% of the monthly budget — {formatUsd(limit - spent)}{' '}
          left before new runs are paused.
        </p>
      )}
      {blocked && (
        <p className="mt-2 text-sm text-danger-ink">
          {summary.unpriced_calls} calls this month couldn&apos;t be priced, which is at or over
          this workspace&apos;s allowance of {budget.unpriced_block_count} — new runs are paused.
          Spend nobody can measure can&apos;t be capped, so add the missing prices or raise the
          allowance.
        </p>
      )}
    </div>
  );
}

function UsageCard({ summary }: { summary: UsageSummary }) {
  return (
    <section className="rounded border border-line bg-surface p-5">
      <h2 className="text-lg font-semibold text-ink">Spent this month</h2>
      <p className="mt-1 text-sm text-ink-3">{formatMonth(summary.month)} usage for this workspace.</p>
      <dl className="mt-4 grid gap-3 sm:grid-cols-3">
        <div>
          <dt className="text-xs font-semibold tracking-wide text-ink-3 uppercase">Tokens in</dt>
          <dd className="mt-1 text-lg font-semibold text-ink">{formatTokens(summary.tokens_in)}</dd>
        </div>
        <div>
          <dt className="text-xs font-semibold tracking-wide text-ink-3 uppercase">Tokens out</dt>
          <dd className="mt-1 text-lg font-semibold text-ink">{formatTokens(summary.tokens_out)}</dd>
        </div>
        <div>
          <dt className="text-xs font-semibold tracking-wide text-ink-3 uppercase">Spend</dt>
          <dd className="mt-1 text-lg font-semibold text-ink">{formatUsd(summary.cost_usd)}</dd>
          {spendCaveat(summary) && <dd className="mt-1 text-xs text-ink-3">{spendCaveat(summary)}</dd>}
        </div>
      </dl>
      {usageMeter(summary)}
    </section>
  );
}

function BudgetForm({
  initialLimit,
  initialEnabled,
  initialWarnPct,
  initialUnpricedAllowance,
  onCancel,
  onSaved,
}: {
  initialLimit: string;
  initialEnabled: boolean;
  initialWarnPct: number;
  initialUnpricedAllowance: number;
  onCancel: () => void;
  onSaved: () => void;
}) {
  const [limit, setLimit] = useState(initialLimit);
  const [enabled, setEnabled] = useState(initialEnabled);
  const [warnPct, setWarnPct] = useState(String(initialWarnPct));
  const [unpricedAllowance, setUnpricedAllowance] = useState(String(initialUnpricedAllowance));

  const warnValue = Number.parseInt(warnPct, 10);
  const allowanceValue = Number.parseInt(unpricedAllowance, 10);
  const warnValid = Number.isInteger(warnValue) && warnValue >= 1 && warnValue <= 100;
  const allowanceValid = Number.isInteger(allowanceValue) && allowanceValue >= 0;

  const save = useMutation({
    mutationFn: () =>
      putBudget({
        monthly_limit_usd: limit.trim(),
        enabled,
        warn_threshold_pct: warnValue,
        unpriced_block_count: allowanceValue,
      }),
    onSuccess: onSaved,
  });

  const canSave =
    limit.trim() !== '' && Number.parseFloat(limit) > 0 && warnValid && allowanceValid;

  return (
    <form
      className="mt-4 grid gap-4"
      onSubmit={(event) => {
        event.preventDefault();
        save.mutate();
      }}
    >
      <div className="flex flex-col gap-1.5">
        <Label htmlFor="monthly-limit">Monthly budget (USD)</Label>
        <Input
          id="monthly-limit"
          type="number"
          min="0.01"
          step="0.01"
          inputMode="decimal"
          placeholder="500"
          value={limit}
          onChange={(event) => setLimit(event.target.value)}
        />
        <p className="text-sm text-ink-3">
          New runs are blocked once spend this month reaches this amount.
        </p>
      </div>
      <div className="flex flex-col gap-1.5">
        <Label htmlFor="warn-threshold">Warn at (% of budget)</Label>
        <Input
          id="warn-threshold"
          type="number"
          min="1"
          max="100"
          step="1"
          inputMode="numeric"
          value={warnPct}
          onChange={(event) => setWarnPct(event.target.value)}
        />
        <p className="text-sm text-ink-3">
          Where the meter turns amber and this page tells you the cut-off is coming. Nothing is
          blocked here.
        </p>
        {!warnValid && <p className="text-sm text-danger-ink">Enter a whole number from 1 to 100.</p>}
      </div>
      <div className="flex flex-col gap-1.5">
        <Label htmlFor="unpriced-allowance">Unpriced calls allowed</Label>
        <Input
          id="unpriced-allowance"
          type="number"
          min="0"
          step="1"
          inputMode="numeric"
          value={unpricedAllowance}
          onChange={(event) => setUnpricedAllowance(event.target.value)}
        />
        <p className="text-sm text-ink-3">
          A call no price list covers costs $0 as far as the budget can tell, so it runs free
          against the cap. Above this many in a month, new runs stop. <strong>0 turns this
          off</strong>, which is the default.
        </p>
        {!allowanceValid && (
          <p className="text-sm text-danger-ink">Enter 0 or a positive whole number.</p>
        )}
      </div>
      <div className="flex items-center justify-between gap-3 rounded border border-line bg-surface-2 px-3 py-2.5">
        <div>
          <p className="text-sm font-medium text-ink">Enforce budget</p>
          <p className="text-sm text-ink-3">When off, usage is tracked but runs are not blocked.</p>
        </div>
        <Switch checked={enabled} onCheckedChange={setEnabled} aria-label="Enforce budget" />
      </div>
      {save.isError && (
        <p className="text-sm text-danger-ink">
          {save.error instanceof Error ? save.error.message : 'Could not save the budget.'}
        </p>
      )}
      <div className="flex justify-end gap-2">
        <Button type="button" variant="ghost" onClick={onCancel}>
          Cancel
        </Button>
        <Button type="submit" disabled={!canSave || save.isPending}>
          Save budget
        </Button>
      </div>
    </form>
  );
}

function BudgetSummary({ budget, onEdit }: { budget: Budget; onEdit: () => void }) {
  return (
    <div className="mt-4 flex flex-wrap items-center justify-between gap-3">
      <div>
        <p className="text-sm text-ink-3">Monthly budget</p>
        <p className="text-lg font-semibold text-ink">{formatUsd(budget.monthly_limit_usd)}</p>
        <p className="mt-1 text-sm text-ink-3">
          {budget.enabled ? 'Enforced — new runs stop at the limit.' : 'Tracking only — not enforced.'}
        </p>
        <p className="mt-1 text-sm text-ink-3">
          Warns at {budget.warn_threshold_pct}% ·{' '}
          {budget.unpriced_block_count > 0
            ? `stops after ${budget.unpriced_block_count} unpriced calls`
            : 'unpriced calls do not block runs'}
        </p>
      </div>
      <Button variant="secondary" size="sm" onClick={onEdit}>
        Edit budget
      </Button>
    </div>
  );
}

export function BudgetsPage() {
  const queryClient = useQueryClient();
  const summary = useQuery({ queryKey: ['usage-summary'], queryFn: getUsageSummary });
  const [editing, setEditing] = useState(false);

  const invalidate = () => {
    void queryClient.invalidateQueries({ queryKey: ['usage-summary'] });
    void queryClient.invalidateQueries({ queryKey: ['budget'] });
  };

  const remove = useMutation({
    mutationFn: () => deleteBudget(),
    onSuccess: () => {
      setEditing(false);
      invalidate();
    },
  });

  const toggleEnabled = useMutation({
    mutationFn: (next: boolean) => {
      const budget = summary.data?.budget;
      if (!budget) throw new Error('No budget to update.');
      return putBudget({ monthly_limit_usd: budget.monthly_limit_usd, enabled: next });
    },
    onSuccess: invalidate,
  });

  const budget = summary.data?.budget ?? null;
  const showForm = editing || budget === null;

  return (
    <div className={LIST_PAGE_FRAME}>
      <PageHeader
        sticky
        back={{ to: '/settings', label: 'Settings' }}
        title="Budgets"
        lede="What this workspace spends on AI, and the monthly cap that pauses it."
        docs="user-guide/runs/budgets"
      />

      {summary.isLoading && <TableSkeleton className="mt-6" rows={4} columns={3} />}
      {summary.isError && (
        <p className="mt-6 text-sm text-danger-ink">
          Couldn&apos;t load usage — refresh to try again.
        </p>
      )}

      {summary.data && (
        <div className="mt-6 max-w-3xl space-y-6">
          <UsageCard summary={summary.data} />

          <section className="rounded border border-line bg-surface p-5">
            <div className="flex items-start justify-between gap-3">
              <div>
                <h2 className="text-lg font-semibold text-ink">Monthly budget</h2>
                <p className="mt-1 text-sm text-ink-3">
                  Set a USD limit for this workspace. You can change or remove it any time.
                </p>
              </div>
              {budget && !editing && (
                <Button
                  variant="ghost"
                  size="sm"
                  disabled={remove.isPending}
                  onClick={() => remove.mutate()}
                >
                  Clear budget
                </Button>
              )}
            </div>

            {budget && !editing && (
              <div className="mt-3 flex items-center justify-between gap-3 rounded border border-line bg-surface-2 px-3 py-2.5">
                <div>
                  <p className="text-sm font-medium text-ink">Enforce budget</p>
                  <p className="text-sm text-ink-3">
                    {budget.enabled ? 'New runs are blocked at the limit.' : 'Runs are not blocked.'}
                  </p>
                </div>
                <Switch
                  checked={budget.enabled}
                  disabled={toggleEnabled.isPending}
                  onCheckedChange={(next) => toggleEnabled.mutate(next)}
                  aria-label="Enforce budget"
                />
              </div>
            )}

            {showForm ? (
              <BudgetForm
                initialLimit={budget?.monthly_limit_usd ?? EMPTY_LIMIT}
                initialEnabled={budget?.enabled ?? true}
                initialWarnPct={budget?.warn_threshold_pct ?? DEFAULT_WARN_PCT}
                initialUnpricedAllowance={budget?.unpriced_block_count ?? DEFAULT_UNPRICED_ALLOWANCE}
                onCancel={() => setEditing(false)}
                onSaved={() => {
                  setEditing(false);
                  invalidate();
                }}
              />
            ) : (
              budget && <BudgetSummary budget={budget} onEdit={() => setEditing(true)} />
            )}

            {!budget && !editing && (
              <p className="mt-3 text-sm text-ink-3">
                No budget yet — set one above to cap monthly spend.
              </p>
            )}
          </section>
        </div>
      )}
    </div>
  );
}

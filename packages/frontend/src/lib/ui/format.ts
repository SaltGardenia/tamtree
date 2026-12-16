/**
 * Shared display formatting (plain-language copy per the design
 * conventions — "Today 6:42 PM", "1.8 s", "2 m 04 s", "just now").
 * `now` parameters exist so tests stay deterministic.
 *
 * **Every date and time on screen is formatted here** (user-profile). The
 * signed-in user picks a timezone and a 12/24-hour clock on their account;
 * `setDisplayPreferences` records them and every helper below applies them.
 * Formatting a date anywhere else (`toLocaleDateString`, a private
 * `Intl.DateTimeFormat`) silently ignores that choice, so an ESLint rule bans
 * it outside this file.
 */

export type ClockFormat = 'auto' | '12h' | '24h';
export type DateInput = string | number | Date;

let activeZone: string | undefined; // undefined follows the device
let activeClock: ClockFormat = 'auto';
const formatters = new Map<string, Intl.DateTimeFormat>();

/** The device's own IANA timezone. */
export function deviceTimeZone(): string {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC';
  } catch {
    return 'UTC';
  }
}

export function isValidTimeZone(zone: string): boolean {
  try {
    new Intl.DateTimeFormat('en-US', { timeZone: zone });
    return true;
  } catch {
    return false;
  }
}

/** Record the account's timezone and clock (called by the shell whenever the
 *  session loads or changes). A missing or unknown zone follows the device. */
export function setDisplayPreferences(preferences: {
  timezone?: string | null;
  timeFormat?: ClockFormat | null;
}): void {
  const zone = preferences.timezone || undefined;
  activeZone = zone && isValidTimeZone(zone) ? zone : undefined;
  activeClock = preferences.timeFormat ?? 'auto';
}

/** Whether this device's own locale reads the time on a 12 or 24-hour clock:
 *  what an account that has never chosen one is shown. */
export function deviceClock(): '12h' | '24h' {
  try {
    return new Intl.DateTimeFormat(undefined, { hour: 'numeric' }).resolvedOptions().hour12
      ? '12h'
      : '24h';
  } catch {
    return '24h';
  }
}

/** The timezone times are shown in right now. */
export function displayTimeZone(): string {
  return activeZone ?? deviceTimeZone();
}

function toDate(input: DateInput): Date {
  return input instanceof Date ? input : new Date(input);
}

/**
 * The one formatter. `options` is what to show; the timezone and the clock
 * come from the account unless `override` names its own — which is only for
 * something that belongs to a different zone by nature, like a schedule's
 * next fire time in the schedule's zone.
 */
export function formatWith(
  input: DateInput,
  options: Intl.DateTimeFormatOptions,
  override: { timeZone?: string; clock?: ClockFormat; locale?: string } = {},
): string {
  const timeZone = override.timeZone ?? activeZone;
  const clock = override.clock ?? activeClock;
  const key = `${override.locale ?? ''}|${timeZone ?? ''}|${clock}|${JSON.stringify(options)}`;
  let formatter = formatters.get(key);
  if (!formatter) {
    const showsHour = options.hour !== undefined || options.timeStyle !== undefined;
    formatter = new Intl.DateTimeFormat(override.locale, {
      ...options,
      ...(timeZone ? { timeZone } : {}),
      ...(showsHour && clock !== 'auto' ? { hour12: clock === '12h' } : {}),
    });
    formatters.set(key, formatter);
  }
  return formatter.format(toDate(input));
}

/** "11/16/2026" — the locale's short date. */
export function formatDate(input: DateInput): string {
  return formatWith(input, { year: 'numeric', month: 'numeric', day: 'numeric' });
}

/** "6:42 PM" / "18:42". */
export function formatTime(input: DateInput): string {
  return formatWith(input, { hour: 'numeric', minute: '2-digit' });
}

/** "11/16/2026, 6:42 PM" — a full moment where "Today" would be wrong or vague. */
export function formatDateTime(input: DateInput): string {
  return formatWith(input, {
    year: 'numeric',
    month: 'numeric',
    day: 'numeric',
    hour: 'numeric',
    minute: '2-digit',
  });
}

/** "16 Nov". */
export function formatDayMonth(input: DateInput): string {
  return formatWith(input, { day: 'numeric', month: 'short' });
}

/** "Mon, 16 Nov". */
export function formatWeekdayDate(input: DateInput): string {
  return formatWith(input, { weekday: 'short', day: 'numeric', month: 'short' });
}

/** "Mon, 16 Nov, 6:42 PM GMT+5:30" — for a tooltip: the whole moment, with
 *  the zone named so a shared screenshot is unambiguous. */
export function formatFullMoment(input: DateInput): string {
  return formatWith(input, {
    weekday: 'short',
    day: 'numeric',
    month: 'short',
    year: 'numeric',
    hour: 'numeric',
    minute: '2-digit',
    timeZoneName: 'short',
  });
}

/** The calendar day a moment falls on **in the display timezone**, as
 *  year / month (1–12) / day. What "Today" has to be measured against. */
export function zoneDay(input: DateInput): { year: number; month: number; day: number } {
  const parts = formatWith(
    input,
    { year: 'numeric', month: 'numeric', day: 'numeric' },
    { locale: 'en-US-u-nu-latn-ca-gregory' },
  ).split('/');
  return { month: Number(parts[0]), day: Number(parts[1]), year: Number(parts[2]) };
}

/** Whole calendar days from `input` to `now`, in the display timezone: 0 is
 *  today, 1 yesterday. Counted on the calendar, so a 23- or 25-hour day at a
 *  daylight-saving change is still one day. */
export function daysAgo(input: DateInput, now: DateInput = new Date()): number {
  const a = zoneDay(input);
  const b = zoneDay(now);
  return Math.round(
    (Date.UTC(b.year, b.month - 1, b.day) - Date.UTC(a.year, a.month - 1, a.day)) / 86_400_000,
  );
}

export function relativeTime(iso: string, now = Date.now()): string {
  const seconds = Math.max(0, (now - new Date(iso).getTime()) / 1000);
  if (seconds < 60) return 'just now';
  if (seconds < 3600) return `${Math.floor(seconds / 60)} min ago`;
  if (seconds < 86_400) return `${Math.floor(seconds / 3600)} h ago`;
  return formatDate(iso);
}

/**
 * A table date cell's text (`TdDate`): "5 min
 * ago" / "3 h ago" within a day, then "16 Nov" (the locale's order), with the
 * year only when it is not this year. Never the numeric "11/16/2026", which is
 * a different day in half the world and reads oddly beside "48 min ago" in one
 * column. The exact moment is the cell's tooltip.
 */
export function tableAge(iso: string, now = Date.now()): string {
  const seconds = Math.max(0, (now - new Date(iso).getTime()) / 1000);
  if (seconds < 86_400) return relativeTime(iso, now);
  const year = { year: 'numeric' } as const;
  return formatWith(iso, year) === formatWith(new Date(now), year)
    ? formatDayMonth(iso)
    : formatWith(iso, { day: 'numeric', month: 'short', year: 'numeric' });
}

/** A list row's age, as short as it can be read: `now`, `5m`, `3h`, `2d`,
 *  `6w`, then the date. For narrow right-hand columns (the chat history). */
export function compactAge(iso: string, now = Date.now()): string {
  const minutes = Math.max(0, (now - new Date(iso).getTime()) / 60_000);
  if (minutes < 1) return 'now';
  if (minutes < 60) return `${Math.floor(minutes)}m`;
  if (minutes < 24 * 60) return `${Math.floor(minutes / 60)}h`;
  if (minutes < 7 * 24 * 60) return `${Math.floor(minutes / (24 * 60))}d`;
  if (minutes < 365 * 24 * 60) return `${Math.floor(minutes / (7 * 24 * 60))}w`;
  return formatDate(iso);
}

export function formatTimestamp(iso: string, now = new Date()): string {
  const time = formatTime(iso);
  // Today and Yesterday are calendar days in the display timezone, not in the
  // browser's: someone reading in Colombo on a laptop set to London would
  // otherwise get the wrong "Today" for five and a half hours a day.
  const days = daysAgo(iso, now);
  if (days === 0) return `Today ${time}`;
  if (days === 1) return `Yesterday ${time}`;
  return `${formatDate(iso)} ${time}`;
}

/** Which definition a run executed, as a run list labels it: `v3` for a
 *  published version, `Draft` for a test run of the draft (stored as version 0). */
export function formatRunVersion(flowVersion: number): string {
  return flowVersion > 0 ? `v${flowVersion}` : 'Draft';
}

export function formatDuration(ms: number | null | undefined): string {
  if (ms == null) return '—';
  if (ms < 10_000) return `${(ms / 1000).toFixed(1)} s`;
  const totalSeconds = Math.round(ms / 1000);
  if (totalSeconds < 60) return `${totalSeconds} s`;
  const pad = (n: number) => String(n).padStart(2, '0');
  if (totalSeconds < 3600) {
    return `${Math.floor(totalSeconds / 60)} m ${pad(totalSeconds % 60)} s`;
  }
  // Past an hour the seconds are noise and are dropped, past a day the minutes.
  // The scale is picked from the rounded seconds, so 59 m 59.6 s reads
  // `1 h 00 m`, never `60 m 00 s`.
  const totalMinutes = Math.floor(totalSeconds / 60);
  if (totalMinutes < 24 * 60) {
    return `${Math.floor(totalMinutes / 60)} h ${pad(totalMinutes % 60)} m`;
  }
  const totalHours = Math.floor(totalMinutes / 60);
  return `${Math.floor(totalHours / 24)} d ${totalHours % 24} h`;
}

/** Token counts, abbreviated once they stop being worth reading digit by digit. */
export function formatTokens(tokens: number | null | undefined): string {
  if (tokens == null) return '—';
  if (tokens < 1000) return String(tokens);
  const thousands = tokens / 1000;
  return `${thousands < 10 ? thousands.toFixed(1) : Math.round(thousands)}k`;
}

/**
 * Which rung of the pricing ladder produced a figure (`tamtree_kernel.pricing`).
 * `null` is a row written before cost sourcing existed.
 */
export type CostSource = 'billed' | 'listed' | 'free' | 'catalog' | 'unpriced' | null;

/** How much a source is to be trusted, most first — the server's `_WEAKNESS`
 *  order, not the ladder's. `free` is an exact zero, so it belongs beside
 *  `billed` even though `listed` outranks it when both could price a call. */
const TRUST: readonly Exclude<CostSource, null>[] = [
  'billed',
  'free',
  'listed',
  'catalog',
  'unpriced',
];

/**
 * The weakest source in a set — what a rolled-up figure is worth. A total that
 * mixes four exact prices and one it could not resolve is not an exact total,
 * and saying so is the whole point.
 *
 * `null` members are ignored (history that predates sourcing); an all-`null`
 * or empty set is itself `null` — unknown, not exact.
 */
export function weakestCostSource(sources: readonly CostSource[]): CostSource {
  let worst = -1;
  for (const source of sources) {
    if (source == null) continue;
    worst = Math.max(worst, TRUST.indexOf(source));
  }
  return worst < 0 ? null : TRUST[worst];
}

/**
 * Money, at the precision the number deserves, and honest about where the
 * number came from.
 *
 * Model calls routinely cost a fraction of a cent, and rounding those to
 * `$0.00` would tell the user their run was free — so small amounts keep four
 * decimals, and a genuine zero says so in words.
 *
 * The `source` is what stops the three different zeros reading alike:
 * `free` is a provider that never bills, `unpriced` is spend nobody could put a
 * number on (`—`, never `$0.00`), and `catalog` is a public rate card rather
 * than the provider's bill, so it is prefixed `~`. Pass it wherever it is
 * known; omitting it keeps the earlier behaviour, which is right for a figure
 * that has no single source (a run row's stored total).
 */
export function formatUsd(cost: number | null | undefined, source?: CostSource): string {
  if (source === 'unpriced' || cost == null) return '—';
  // Deliberately keyed on the amount, not on `source === 'free'`: a rolled-up
  // figure can carry `free` as its weakest source (a free call is an exact
  // zero, so it never drags a total down) while still totalling real money.
  if (cost === 0) return 'Free';
  const tilde = source === 'catalog' ? '~' : '';
  /* Four decimals is the floor, and the money columns hold ten — so a
     sub-tenth-of-a-cent call would print `$0.0000`, which is the "free" this
     whole change exists to stop. Say it is small instead of saying it is nil. */
  if (cost < 0.0001) return `<${tilde}$0.0001`;
  const amount = cost < 0.01 ? cost.toFixed(4) : cost.toFixed(2);
  return `${tilde}$${amount}`;
}

/** Why a run's total is what it is — the counts behind a zero. */
export interface RunCostBasis {
  /** Steps that reported usage at all (any `cost_source`). */
  meteredSteps: number;
  /** Steps that replayed pinned data and never ran. */
  pinnedSteps: number;
  /** Steps whose calls nothing could price. */
  unpricedSteps: number;
  /** The run's tokens, when known. A run written before its usage rows
   *  carried a `cost_source` has no metered step and still spent these. */
  tokens?: number;
}

/**
 * A run's total, worded for why it is what it is.
 *
 * `formatUsd` alone says `free` at exactly zero, and a run's zero has three
 * causes that must not read alike: nothing metered ran (`No spend` — a pinned
 * replay included, whose work was paid for by the run it was pinned from), a
 * call nobody could price (`—`), or a provider that genuinely charged nothing
 * (`free`). A known total with unpriced calls beside it is a floor, not the
 * bill, and carries a `+`.
 */
export function formatRunCost(cost: number, basis: RunCostBasis, source?: CostSource): string {
  if (basis.meteredSteps === 0) return 'No spend';
  if (basis.unpricedSteps > 0) return cost > 0 ? `${formatUsd(cost)}+` : '—';
  return formatUsd(cost, source);
}

/** The one-line reason beside `formatRunCost`, or `undefined` for a plain total. */
export function runCostNote(basis: RunCostBasis): string | undefined {
  const notes: string[] = [];
  if (basis.pinnedSteps > 0) {
    const steps = basis.pinnedSteps === 1 ? '1 step' : `${basis.pinnedSteps} steps`;
    notes.push(`${steps} replayed pinned data and did not re-run`);
  }
  if (basis.unpricedSteps > 0) {
    const steps = basis.unpricedSteps === 1 ? '1 step' : `${basis.unpricedSteps} steps`;
    notes.push(`${steps} made calls that could not be priced`);
  }
  if (basis.meteredSteps === 0 && basis.pinnedSteps === 0) {
    notes.push(
      (basis.tokens ?? 0) > 0
        ? 'This run used tokens, but what they cost was not recorded'
        : 'Nothing in this run reports usage',
    );
  }
  return notes.length ? notes.join(' · ') : undefined;
}

/** Plain-language caption for a cost's provenance — a `title` tooltip beside
 *  the figure. `undefined` where there is nothing worth saying. */
export function costSourceNote(source: CostSource): string | undefined {
  switch (source) {
    case 'billed':
      return "The provider's own charge for this call.";
    case 'listed':
      return "Priced from this workspace's model price list.";
    case 'free':
      return 'This provider does not charge for calls.';
    case 'catalog':
      return "Estimated from a public price list, not the provider's bill. Add a price for this model to make it exact.";
    case 'unpriced':
      return 'No price for this model, so this spend is not counted. Add one to see the cost.';
    default:
      return undefined;
  }
}

/** Wall-clock duration of a run: start → finish, or start → now while live. */
export function runDurationMs(
  run: { started_at: string | null; completed_at: string | null },
  now = Date.now(),
): number | null {
  if (!run.started_at) return null;
  const end = run.completed_at ? new Date(run.completed_at).getTime() : now;
  return Math.max(0, end - new Date(run.started_at).getTime());
}

/** A moment as a given account setting would show it: in `timeZone` (an IANA
 *  name; undefined follows the device) with the chosen clock. Used by the
 *  account page's live preview, which shows the form's values, not the saved
 *  ones. Empty for an unknown zone name. */
export function formatInZone(
  when: Date,
  timeZone: string | undefined,
  timeFormat: ClockFormat = 'auto',
): string {
  if (timeZone && !isValidTimeZone(timeZone)) return '';
  return formatWith(
    when,
    {
      weekday: 'short',
      day: 'numeric',
      month: 'short',
      hour: 'numeric',
      minute: '2-digit',
      timeZoneName: 'short',
    },
    { timeZone: timeZone ?? deviceTimeZone(), clock: timeFormat },
  );
}

/** A count column's cell: the number, or `—` for zero. A table of "0"s reads
 *  as a measurement of nothing; the cards drop a zero chip for the same reason. */
export function countOrDash(count: number | null | undefined): number | string {
  return count ? count : '—';
}

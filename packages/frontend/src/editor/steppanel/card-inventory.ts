/**
 * Which cards a step's fields go in, by step type.
 *
 * ## The rule this appears to break, and does not
 *
 * `param-groups.ts` refuses per-node knowledge on purpose: "a hand-maintained
 * list of important fields for `tamtree.http_request` would be wrong the day
 * someone adds a param". That argument is right, and it is about a *split* —
 * setup vs advanced — where being wrong means a field lands in the wrong half
 * and is hard to find.
 *
 * This is a different job. Grouping the Code step's params into
 * Code / Packages / Limits & access is knowledge about *this*
 * step that nothing in the manifest carries, and the fallback for a step with
 * no entry is not "sorted badly" but "exactly what it renders today". Two
 * properties keep the earlier argument satisfied:
 *
 * - **Total.** A field no card names still renders — in the trailing group,
 *   never dropped. A param added to a node tomorrow appears tomorrow, in the
 *   same place it appears now, without anyone touching this file.
 * - **Opt-in.** A type with no entry is untouched. Every plugin node, and every
 *   node nobody thought about, keeps today's layout exactly.
 *
 * The setup/advanced split still runs first and is untouched; this only decides
 * how what survives it is *grouped*, and grouping never moves a field across
 * that boundary.
 */

import {
  Bot,
  Braces,
  Gauge,
  Hourglass,
  Clock,
  Cloud,
  Eye,
  FileSpreadsheet,
  Filter,
  KeyRound,
  Lock,
  PencilLine,
  Code2,
  FileText,
  GitBranch,
  Inbox,
  Mail,
  Package,
  Shapes,
  ShieldCheck,
  Shuffle,
  SlidersHorizontal,
  Timer,
  CalendarClock,
  Users,
  type LucideIcon,
} from 'lucide-react';

import { rowsFromSchema } from '../params/schema-rows';
import type { ParamField } from '../types';

/** A data card the panel renders itself, rather than a group of fields. Named
 *  here so the inventory decides the *order* of everything on screen — a card
 *  the panel drops in afterwards would always be last, whether or not that is
 *  where it belongs. */
export type CardExtra =
  | 'branches'
  | 'merge-inputs'
  | 'records-preview'
  | 'next-runs'
  // The crew lead's agent card (its `fields`, then the six sections)
  // and its members.
  | 'agent-facets'
  | 'crew-members';

export interface CardSpec {
  title: string;
  icon: LucideIcon;
  /** One line under the title. Say when this matters, not what it is. */
  description?: string;
  /** Param names this card claims, in render order. An `extra` may claim
   *  some too, drawn above what the panel supplies (the lead's Based on). */
  fields?: string[];
  /** A card whose content the panel supplies (a run's real numbers, not
   *  fields). */
  extra?: CardExtra;
  /** Closed until asked for — for a card that is real but rarely the reason
   *  you opened the step. */
  collapsible?: boolean;
  /** C-B4: collapsible, but **open once it holds something**.
   *
   *  Packages and Limits stay shut either way — they are reference material,
   *  set once, not why you opened the step again. */
  openWhenFilled?: boolean;
  /** Design spec: what this card is holding right now — `math (stdlib)`,
   *  `10s · no network`, `Not defined yet` — replacing the static
   *  `description` line when it returns non-null. Per-card because "what's
   *  in here, in one line" is step-specific knowledge, the same argument this
   *  file already makes for grouping at all. A card with no `summary`, or
   *  one that returns `null`, keeps today's behaviour: `description` (or
   *  nothing) plus `CardBadge`'s count. */
  summary?: (values: Record<string, unknown>) => string | null;
  /** Draw the card's compact settings rows above its full-width fields, for a
   *  card whose wide field reads as the follow-on to a setting ("Wait up to",
   *  then what to tell the agent when that runs out). */
  settingsFirst?: boolean;
}

/** A package row, as `PackagesControl` (`ParamPanel.tsx`) itself normalizes
 *  it — a name, and an optional version. Reimplemented rather than imported:
 *  `normalizePackageRows` is that component's own private helper, and the
 *  shape it reads (a string, or `{name, version}`) is simple enough that a
 *  second three-line reader here is cheaper than exporting a param-control
 *  internal across the module boundary for one field. */
function packageNames(value: unknown): string[] {
  if (!Array.isArray(value)) return [];
  return value
    .map((entry) => (typeof entry === 'string' ? entry : (entry as { name?: unknown })?.name))
    .filter((name): name is string => typeof name === 'string' && name.trim() !== '');
}

/** "Videos tab" once a sheet is chosen; what to do first until then. */
function listSummary(values: Record<string, unknown>): string {
  const location =
    values.location && typeof values.location === 'object' && !Array.isArray(values.location)
      ? (values.location as Record<string, unknown>)
      : {};
  if (!location.spreadsheet) return 'No spreadsheet chosen';
  return typeof location.sheet === 'string' && location.sheet ? `${location.sheet} tab` : 'First tab';
}

/** "2 conditions · oldest first" — what the step will pick, in a line. */
function conditionsSummary(values: Record<string, unknown>): string {
  const count = Array.isArray(values.filters) ? values.filters.length : 0;
  const which = count ? `${count} condition${count === 1 ? '' : 's'}` : 'Every record';
  const sort = Array.isArray(values.sort) && values.sort.length ? ' · in your order' : '';
  return `${which}${sort}`;
}

/** sheet-records: how a record is taken and given back — the same card on Take
 *  next record and on the record trigger, which takes the same way. */
const TAKING_CARD: CardSpec = {
  title: 'Taking and giving back',
  icon: Lock,
  fields: [
    'claim_column',
    'claim_value',
    'if_run_fails',
    'failed_value',
    'error_column',
    'run_link_column',
    'lease_minutes',
    'key_column',
  ],
  collapsible: true,
  summary: (values) => {
    const column = typeof values.claim_column === 'string' ? values.claim_column.trim() : '';
    const marks = column ? `${column} → ${String(values.claim_value || 'In progress')}` : 'Tracked by Tamtree';
    const fails =
      values.if_run_fails === 'mark'
        ? 'marked failed if the run fails'
        : values.if_run_fails === 'keep'
          ? 'kept if the run fails'
          : 'put back if the run fails';
    return `${marks} · ${fails}`;
  },
};

/**
 * The inventory. Order here is the order on screen.
 *
 * Every entry answers "what is this step *for*", in that step's own words —
 * an If step is a condition and two branches, not "one string param".
 */
export const CARD_INVENTORY: Record<string, CardSpec[]> = {
  /* The pin comes first because it is what the step *is* — a Code
     step is its code, an App step is which App, which version, which
     entrypoint. `Limits & access` is the Code node's card, with the same
     summary, because it is the same boundary. */
  'tamtree.app': [
    {
      title: 'App',
      icon: Package,
      fields: ['app_id', 'app_version', 'entrypoint'],
      summary: (values) => {
        const version = values.app_version;
        const entrypoint = values.entrypoint;
        if (!values.app_id) return 'No App chosen yet';
        if (version == null || version === '') return 'No version pinned yet';
        const named = typeof entrypoint === 'string' && entrypoint ? ` · ${entrypoint}` : '';
        return `v${version}${named}`;
      },
    },
    {
      title: 'Inputs',
      icon: Braces,
      description: 'Named values this step works out before the App runs.',
      fields: ['input_data'],
    },
    {
      title: 'Limits & access',
      icon: ShieldCheck,
      description: 'How long it may run, and what it may reach.',
      fields: ['timeout_s', 'network', 'network_hosts'],
      collapsible: true,
      summary: (values) => {
        const timeout = values.timeout_s;
        const timeoutPart = timeout == null || timeout === '' ? 'no limit' : `${timeout}s`;
        const network = typeof values.network === 'string' ? values.network : 'off';
        const networkPart =
          network === 'off' ? 'no network' : network === 'full' ? 'full network' : 'allowlist';
        return `${timeoutPart} · ${networkPart}`;
      },
    },
  ],
  // sheet-records: which list, which records, and — before anything runs —
  // what the step would read or take right now. Claiming and identity are
  // set once and rarely why the step is opened again, so they fold away.
  'tamtree.records_claim': [
    { title: 'List', icon: FileSpreadsheet, fields: ['source', 'location'], summary: listSummary },
    {
      title: 'Which record',
      icon: Filter,
      fields: ['filters', 'match', 'sort', 'count'],
      summary: conditionsSummary,
    },
    { title: 'What it would take', icon: Eye, extra: 'records-preview' },
    TAKING_CARD,
  ],
  'tamtree.records_trigger': [
    { title: 'List', icon: FileSpreadsheet, fields: ['source', 'location'], summary: listSummary },
    {
      title: 'Which records',
      icon: Filter,
      fields: ['filters', 'match', 'sort'],
      summary: conditionsSummary,
    },
    { title: 'What it would take', icon: Eye, extra: 'records-preview' },
    {
      title: 'When it checks',
      icon: Clock,
      fields: ['interval_minutes', 'existing', 'fire_mode', 'max_per_check', 'jitter_seconds'],
      summary: (values) => {
        const every = Number(values.interval_minutes) || 5;
        const runs = values.fire_mode === 'batch' ? 'one run for all' : 'a run per record';
        return `Every ${every} min · ${runs}`;
      },
    },
    TAKING_CARD,
  ],
  'tamtree.records_find': [
    { title: 'List', icon: FileSpreadsheet, fields: ['source', 'location'], summary: listSummary },
    {
      title: 'Which records',
      icon: Filter,
      fields: ['filters', 'match', 'sort', 'limit'],
      summary: conditionsSummary,
    },
    { title: 'What it would read', icon: Eye, extra: 'records-preview' },
    { title: 'Identity', icon: KeyRound, fields: ['key_column'], collapsible: true, openWhenFilled: true },
  ],
  'tamtree.records_update': [
    { title: 'List', icon: FileSpreadsheet, fields: ['source', 'location'], summary: listSummary },
    {
      title: 'Which record',
      icon: Filter,
      fields: ['target', 'record', 'match_column', 'match_value', 'add_if_missing', 'key_column'],
      summary: (values) =>
        values.target === 'item'
          ? 'The record each item came from'
          : values.target === 'match'
            ? `Where ${String(values.match_column || '…')} is ${String(values.match_value || '…')}`
            : 'The record this run took',
    },
    {
      title: 'What it writes',
      icon: PencilLine,
      fields: ['fields', 'processed_at_column', 'release'],
    },
  ],
  'tamtree.records_add': [
    { title: 'List', icon: FileSpreadsheet, fields: ['source', 'location'], summary: listSummary },
    { title: 'What it writes', icon: PencilLine, fields: ['fields'] },
    { title: 'Identity', icon: KeyRound, fields: ['key_column'], collapsible: true, openWhenFilled: true },
  ],
  // Where the function runs (its Function field lists what the
  // connection can see), what is sent, and the waits and limits that land on
  // the user's bill. The panel draws the Connection list inside this card,
  // right under `provider`, because the provider decides what it lists.
  'tamtree.cloud_function': [
    {
      title: 'Function',
      icon: Cloud,
      fields: ['provider', 'region', 'function'],
      summary: (values) => {
        const where = values.provider === 'aws_lambda' ? 'AWS Lambda' : 'HTTPS endpoint';
        const name = typeof values.function === 'string' ? values.function.trim() : '';
        if (values.provider === 'aws_lambda' && !name) return `${where} · no function chosen`;
        return name ? `${where} · ${name}` : where;
      },
    },
    {
      title: 'What it sends',
      icon: Braces,
      fields: ['mode', 'input_data', 'body', 'check_first'],
      summary: (values) => {
        if (values.mode === 'raw') return 'A body you build';
        const check =
          values.check_first === 'before'
            ? ' · checked first'
            : values.check_first === 'only'
              ? ' · check only'
              : '';
        return `Items, inputs and variables${check}`;
      },
    },
    {
      /* What the function takes and returns — filled from its describe
         answer, or typed. The returned shape is what later steps offer. */
      title: 'Shapes',
      icon: Shapes,
      description: 'What the function takes and returns, so later steps can offer its fields.',
      fields: ['input_schema', 'output_schema'],
      collapsible: true,
      summary: (values) => {
        const takes = rowsFromSchema(values.input_schema).length;
        const returns = rowsFromSchema(values.output_schema).length;
        if (!takes && !returns) return 'Not described yet';
        return `takes ${takes} · returns ${returns} field${returns === 1 ? '' : 's'}`;
      },
    },
    {
      title: 'Waiting & limits',
      icon: Timer,
      description: 'Retries and fan-out land on your cloud bill.',
      fields: ['wait_for', 'timeout_s', 'batch', 'max_concurrency', 'max_invocations'],
      collapsible: true,
      summary: (values) => {
        const waits =
          values.wait_for === 'nothing'
            ? 'start and move on'
            : `waits ${values.timeout_s == null || values.timeout_s === '' ? 60 : values.timeout_s}s`;
        const calls = values.batch === 'per_item' ? 'one call per item' : 'one call';
        return `${waits} · ${calls}`;
      },
    },
  ],
  'tamtree.code': [
    /* `input_data` lives on this card, not a sibling Inputs surface. Empty it
       is added from Insert; when it holds a row the panel renders the editor
       under the code, like a function signature, rather than a second card. */
    { title: 'Code', icon: Code2, fields: ['language', 'code', 'input_data'] },
    /* Re-homed out of the Code card's own `InlineDisclosure`
       (in `ParamPanel.tsx`) into its own row, matching the mock.
       The field itself is untouched — `SCHEMA_PARAMS` already routes
       `output_schema` through `SchemaBuilder` for any card that claims it —
       so this is a placement change, not a rendering one. `onAdoptShape`
       (`CodeRunSection`) writes the same param either way. */
    {
      title: 'Output shape',
      icon: Shapes,
      description: 'What later steps can offer from this one, before it has run.',
      fields: ['output_schema'],
      collapsible: true,
      summary: (values) => {
        const count = rowsFromSchema(values.output_schema).length;
        return count === 0 ? 'Not defined yet' : `${count} field${count === 1 ? '' : 's'}`;
      },
    },
    {
      title: 'Packages',
      icon: Package,
      fields: ['packages'],
      collapsible: true,
      summary: (values) => {
        const names = packageNames(values.packages);
        return names.length === 0 ? 'Standard library only' : names.join(', ');
      },
    },
    {
      title: 'Limits & access',
      icon: ShieldCheck,
      description: 'How long it may run, and what it may reach.',
      fields: ['timeout_s', 'network', 'network_hosts', 'materialize_binaries'],
      collapsible: true,
      summary: (values) => {
        const timeout = values.timeout_s;
        const timeoutPart = timeout == null || timeout === '' ? 'no limit' : `${timeout}s`;
        const network = typeof values.network === 'string' ? values.network : 'off';
        const networkPart =
          network === 'off' ? 'no network' : network === 'full' ? 'full network' : 'allowlist';
        return `${timeoutPart} · ${networkPart}`;
      },
    },
  ],
  /* The schedule, then when it would fire — on the draft, before
     anything is activated, so a wrong cron is caught by reading it. */
  'tamtree.schedule_trigger': [
    { title: 'Schedule', icon: Timer, fields: ['cron', 'timezone', 'overlap'] },
    { title: 'Next runs', icon: CalendarClock, extra: 'next-runs' },
  ],
  'tamtree.if': [
    {
      title: 'Condition',
      icon: GitBranch,
      description: 'True sends the item down the true branch, false down the other.',
      fields: ['condition'],
    },
    { title: 'Branches', icon: Shuffle, extra: 'branches' },
  ],
  'tamtree.switch': [
    { title: 'Condition', icon: GitBranch, fields: ['value', 'cases'] },
    { title: 'Branches', icon: Shuffle, extra: 'branches' },
  ],
  'tamtree.filter': [
    {
      title: 'Condition',
      icon: GitBranch,
      description: 'Items whose condition is true are kept; the rest stop here.',
      fields: ['condition'],
    },
  ],
  'tamtree.set': [
    { title: 'Fields to set', icon: Braces, fields: ['fields'] },
    { title: 'Everything else', icon: SlidersHorizontal, fields: ['keep_only_set'] },
  ],
  'tamtree.merge': [
    { title: 'How to merge', icon: Shuffle, fields: ['mode'] },
    { title: 'Inputs', icon: Inbox, extra: 'merge-inputs' },
  ],
  'tamtree.gmail_send': [
    { title: 'Config', icon: Mail, fields: ['to', 'subject'] },
    { title: 'Body', icon: FileText, fields: ['body'] },
  ],
  /* Crew lead, in three groups. The crew first — who is in it and what it
     answers with, the cards people come to the lead to change. Then the lead
     agent, one card: Based on, then its six sections a line each (the
     member panel's, over the lead's `overrides` param). Then the run rules,
     shut, each saying what it holds. `on_max_iterations` and
     `on_human_timeout` are named ahead of the engine params they render, so
     each lands in its card the day the manifest grows it. */
  'tamtree.agent': [
    { title: 'Members', icon: Users, extra: 'crew-members' },
    { title: 'Answer', icon: Braces, fields: ['output_schema'] },
    { title: 'Lead agent', icon: Bot, fields: ['agent_id'], extra: 'agent-facets' },
    {
      title: 'Limits',
      icon: Gauge,
      fields: ['max_iterations', 'on_max_iterations', 'max_cost_usd'],
      collapsible: true,
      summary: (values) => {
        const turns = positive(values.max_iterations);
        const cost = positive(values.max_cost_usd);
        const parts = [
          turns != null ? `${turns} ${turns === 1 ? 'turn' : 'turns'}` : null,
          cost != null ? `$${cost} a run` : null,
        ].filter(Boolean);
        return parts.length ? parts.join(' · ') : null;
      },
    },
    {
      title: 'When waiting for a person',
      icon: Hourglass,
      fields: ['human_input_timeout_s', 'on_human_timeout', 'timeout_default'],
      settingsFirst: true,
      collapsible: true,
      summary: (values) => {
        const seconds = positive(values.human_input_timeout_s);
        return seconds != null ? `Up to ${waitInWords(seconds)}` : null;
      },
    },
  ],
};

/** A positive number held by a param, or null for unset. */
function positive(value: unknown): number | null {
  const number = typeof value === 'string' && value.trim() !== '' ? Number(value) : value;
  return typeof number === 'number' && Number.isFinite(number) && number > 0 ? number : null;
}

/** 7200 → "2 hours": the largest unit that divides evenly, as the field's
 *  own unit picker shows it. */
function waitInWords(seconds: number): string {
  for (const [unit, size] of [
    ['day', 86_400],
    ['hour', 3600],
    ['minute', 60],
  ] as const) {
    if (seconds % size === 0) {
      const count = seconds / size;
      return `${count} ${count === 1 ? unit : `${unit}s`}`;
    }
  }
  return `${seconds} seconds`;
}

export interface PlannedCard {
  spec: CardSpec;
  /** The fields this card holds, in the inventory's order. Empty for an
   *  `extra` that claims none. */
  fields: ParamField[];
}

export interface CardPlan {
  cards: PlannedCard[];
  /** Fields no card claimed, in their original order — rendered exactly the
   *  way the panel renders them today. */
  rest: ParamField[];
}

/**
 * Group one step's setup fields into its cards.
 *
 * Three rules, and each is a way of refusing to lose a field:
 *
 * - A type with no entry gets no cards, and everything is `rest`.
 * - A card naming a field that is not here (hidden by `display_options`, or
 *   removed from the manifest since) is not rendered at all. An empty card is
 *   a heading over nothing, which reads as a section that failed to load.
 * - A field no card names is `rest`, never dropped.
 */
export function planCards(manifestName: string, fields: ParamField[]): CardPlan {
  const specs = CARD_INVENTORY[manifestName];
  if (!specs) return { cards: [], rest: fields };

  const byName = new Map(fields.map((field) => [field.name, field]));
  const claimed = new Set<string>();
  const cards: PlannedCard[] = [];

  for (const spec of specs) {
    const held = (spec.fields ?? []).flatMap((name) => {
      const field = byName.get(name);
      return field ? [field] : [];
    });
    if (spec.extra) {
      held.forEach((field) => claimed.add(field.name));
      cards.push({ spec, fields: held });
      continue;
    }
    if (held.length === 0) continue;
    held.forEach((field) => claimed.add(field.name));
    cards.push({ spec, fields: held });
  }

  return { cards, rest: fields.filter((field) => !claimed.has(field.name)) };
}

/**
 * Hand the fields this step's cards name back to Setup, out of Advanced.
 *
 * `param-groups.ts` sends a `display_options`-gated field to Advanced, because
 * without a card it is a refinement of a choice made elsewhere. A card that
 * names the field says where it belongs — Cloud Function's Inputs on "What it
 * sends", its Region on "Function" — and planning cards over Setup alone would
 * bury it under Error handling & retries instead. An explicit `group` on the
 * field still wins, as it does in `paramGroup`.
 */
export function claimCardFields(
  manifestName: string,
  grouped: { setup: ParamField[]; advanced: ParamField[] },
): { setup: ParamField[]; advanced: ParamField[] } {
  const named = new Set(
    (CARD_INVENTORY[manifestName] ?? []).flatMap((spec) => spec.fields ?? []),
  );
  const claims = (field: ParamField) => named.has(field.name) && !field.group;
  return {
    setup: [...grouped.setup, ...grouped.advanced.filter(claims)],
    advanced: grouped.advanced.filter((field) => !claims(field)),
  };
}

/**
 * C-B4 — what a card's header says about itself while it is shut.
 *
 * **The whole mechanism of "shorten the panel without tabs".** A collapsed card
 * costs one line instead of a section, and that trade is only honest if you can
 * see what is behind it without opening it. Otherwise the panel is not shorter,
 * it is the same panel with the information moved somewhere you have to click
 * for — which is the charge that removed the tab bar (`ParamPanel.tsx`),
 * and reintroducing it under a twisty would be the same mistake wearing a
 * different control.
 *
 * Two facts, because they answer two different questions:
 *
 * - **A count** answers "is there anything in there" — the reason you would
 *   open a Packages card at all.
 * - **An attention dot** answers "do I owe this step something", which a count
 *   cannot: a required field left empty reads as `0` exactly like a card you
 *   have not needed yet.
 */
export interface CardSummary {
  /** Entries across this card's list-valued params. `null` when the card holds
   *  no list, because "0 of nothing" is a number that means nothing. */
  count: number | null;
  /** A required field in this card with no value. */
  needsAttention: boolean;
}

/** True for a value the author has not supplied. `0` and `false` are supplied —
 *  a timeout of 0 and a switch turned off are both decisions, and marking them
 *  as gaps would put an attention dot on a step nobody has to touch. */
function isBlank(value: unknown): boolean {
  if (value == null || value === '') return true;
  if (Array.isArray(value)) return value.length === 0;
  if (typeof value === 'object') return Object.keys(value as object).length === 0;
  return false;
}

export function summarizeCard(
  fields: readonly ParamField[],
  values: Record<string, unknown>,
): CardSummary {
  let count: number | null = null;
  let needsAttention = false;
  for (const field of fields) {
    const value = values[field.name] ?? field.default ?? null;
    if (Array.isArray(value)) count = (count ?? 0) + value.length;
    else if (field.type === 'collection' || field.type === 'json') count ??= 0;
    if (field.required && isBlank(value)) needsAttention = true;
  }
  return { count, needsAttention };
}

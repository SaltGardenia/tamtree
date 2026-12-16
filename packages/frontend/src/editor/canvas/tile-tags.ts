/**
 * Tile tags — the one or two facts about a *configured* step that are worth
 * seeing without opening it.
 *
 * A canvas of icons tells you what each step is; it doesn't tell you that this
 * Loop batches 50 at a time or that this HTTP Request is a DELETE. Tags close
 * that gap, and only that gap.
 *
 * Three rules, all of them load-bearing:
 *
 * 1. **Derived from real params only.** Every reader below names a param that
 *    exists on that node's manifest today (checked against the Python node
 *    definitions, not the mock — the mock's `agent_step` "model tier" tag, for
 *    instance, is *not* a node param at all; `model_tier` is agent config, so
 *    there is no such tag here). No invented strings, ever: a tag that isn't
 *    backed by a field is a lie the canvas tells at a glance.
 * 2. **Plain values only.** A param holding a `{{ … }}` reference renders no
 *    tag. The value isn't known until the run, and showing the template turns
 *    a legible chip into noise.
 * 3. **Capped at `MAX_TAGS`.** A node may derive any number; two render and the
 *    rest collapse into a `+N` chip that lists them in its tooltip. Uncapped,
 *    one busy node outgrows its neighbours and the layered layout stops
 *    reading as columns.
 *
 * A type with no reader gets `[]`. That is the correct answer, not a gap to
 * fill — most steps have nothing worth saying on the tile.
 */

import type { NodeInstance } from '../types';

/** How many tags render before the rest collapse into `+N`. Two is what fits
 *  under a 72px tile without the node outgrowing its column. */
export const MAX_TAGS = 2;

/** Longest tag text before it is ellipsised by CSS; also the cut applied to
 *  free-text values (a channel name, a cron string) so one param can't produce
 *  a 200-character chip. */
const MAX_TAG_CHARS = 18;

/** A param value safe to print: a non-blank string, number or boolean, with no
 *  expression in it. Returns null for everything else — objects, arrays, null,
 *  and any string carrying a `{{ … }}` reference. */
function plain(value: unknown): string | null {
  if (typeof value === 'boolean') return value ? 'true' : 'false';
  if (typeof value === 'number') return Number.isFinite(value) ? String(value) : null;
  if (typeof value !== 'string') return null;
  const text = value.trim();
  if (!text) return null;
  if (text.includes('{{')) return null; // an expression: unknown until it runs
  return text.length > MAX_TAG_CHARS ? `${text.slice(0, MAX_TAG_CHARS - 1)}…` : text;
}

/** A number param, when it really is one (or a numeric string). */
function num(value: unknown): number | null {
  if (typeof value === 'number') return Number.isFinite(value) ? value : null;
  if (typeof value === 'string' && /^\d+$/.test(value.trim())) return Number(value.trim());
  return null;
}

type Params = Record<string, unknown>;
type Reader = (params: Params) => (string | null)[];

/** Per-type readers. Each returns candidate tags in priority order; nulls and
 *  blanks are dropped by `tileTags`, so a reader can stay declarative. */
const READERS: Record<string, Reader> = {
  // Flow ---------------------------------------------------------------
  'tamtree.loop': (p) => {
    const size = num(p.batch_size);
    const max = num(p.max_iterations);
    return [
      plain(p.mode),
      p.mode === 'batch' && size ? `batch ${size}` : null,
      max ? `max ${max}` : null,
    ];
  },
  'tamtree.http_request': (p) => [
    typeof p.method === 'string' ? p.method.toUpperCase().slice(0, 7) : null,
    plain(p.response_format),
  ],
  'tamtree.code': (p) => [plain(p.language), p.network === true ? 'network' : null],
  // The pin, on the tile: which App and which version, because "it changed
  // because someone merged to main" is the failure the pin exists to make
  // impossible and the tile is where a reviewer would notice it.
  'tamtree.app': (p) => {
    const version = plain(p.app_version);
    return [version ? `v${version}` : null, plain(p.entrypoint)];
  },
  'tamtree.respond_to_webhook': (p) => {
    const code = num(p.status_code);
    return [code ? String(code) : null];
  },

  // Logic --------------------------------------------------------------
  'tamtree.switch': (p) => [plain(p.mode)],
  'tamtree.if': (p) => [plain(p.mode)],
  'tamtree.wait': (p) => {
    const seconds = num(p.seconds);
    return [plain(p.mode), p.mode === 'duration' && seconds ? `${seconds}s` : null];
  },

  // Data ---------------------------------------------------------------
  'tamtree.aggregate': (p) => [plain(p.mode), plain(p.group_field)],
  'tamtree.split_out': (p) => [plain(p.field)],
  'tamtree.digest_add': (p) => [plain(p.digest)],

  // AI / knowledge ------------------------------------------------------
  'tamtree.agent_step': (p) => {
    const calls = num(p.max_tool_calls);
    return [p.dry_run === true ? 'dry run' : null, calls ? `≤${calls} tools` : null];
  },
  'tamtree.retrieve': (p) => {
    const topK = num(p.top_k);
    return [plain(p.mode), topK ? `top ${topK}` : null];
  },

  // Human ---------------------------------------------------------------
  'tamtree.check': (p) => [plain(p.detector), plain(p.on_fail)],

  // Connectors ----------------------------------------------------------
  'tamtree.slack_post_message': (p) => {
    const channel = plain(p.channel);
    return [channel ? (channel.startsWith('#') ? channel : `#${channel}`) : null];
  },

  // Triggers -------------------------------------------------------------
  'tamtree.schedule_trigger': (p) => [plain(p.cron), plain(p.timezone)],
  // The digest's name is what Add to Digest steps pick, so it leads; then the
  // quiet period, which is the number an author tunes.
  'tamtree.digest_trigger': (p) => {
    const quiet = num(p.quiet_seconds);
    return [plain(p.digest_name), quiet ? `quiet ${duration(quiet)}` : null];
  },
};

/** Seconds as the short unit an author would say: 900 → "15m", 3600 → "1h". */
function duration(seconds: number): string {
  if (seconds >= 3600 && seconds % 3600 === 0) return `${seconds / 3600}h`;
  if (seconds >= 60 && seconds % 60 === 0) return `${seconds / 60}m`;
  return `${seconds}s`;
}

/**
 * Every tag this node has earned, uncapped and in priority order. Callers
 * render the first `MAX_TAGS` and collapse the rest (see `splitTags`).
 */
export function tileTags(instance: Pick<NodeInstance, 'type' | 'params'>): string[] {
  const reader = READERS[instance.type];
  if (!reader) return [];
  const seen = new Set<string>();
  const tags: string[] = [];
  for (const candidate of reader(instance.params ?? {})) {
    if (!candidate) continue;
    const text = candidate.trim();
    if (!text || seen.has(text)) continue;
    seen.add(text);
    tags.push(text);
  }
  return tags;
}

/** The render split: what shows, and what the `+N` chip stands for. */
export function splitTags(tags: string[]): { shown: string[]; overflow: string[] } {
  return { shown: tags.slice(0, MAX_TAGS), overflow: tags.slice(MAX_TAGS) };
}

/** Node types this module derives tags for. Exported for the test, which
 *  reports coverage rather than pinning a count. */
export const TAGGED_TYPES: readonly string[] = Object.keys(READERS);

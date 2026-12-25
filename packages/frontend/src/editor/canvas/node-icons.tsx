/**
 * Node icons — one drawing per registered node type.
 *
 * A later change replaced the 41-glyph hand-drawn set this module used to
 * carry with lucide, which the app already depends on for its chrome (see
 * `https://docs.tamtree.io/contributing/deep-dives/adding-a-node/`). Why:
 * the tile shrink to 60px gave every category its own ink border and wash,
 * so colour now carries the differentiation the drawings used to carry
 * alone, and two near-identical 24-grid/2px-stroke icon systems side by side
 * — canvas vs chrome — is exactly the kind of drift `tokens.css` warns
 * against). It also fixes two drawings nobody liked: the broken `merge`
 * glyph (a two-unit gap plus a detached arrowhead) and the dated
 * outlined-circle `play`.
 *
 * Eight connector types (Slack, Gmail, GitHub, Telegram, Notion, Google
 * Sheets, PostgreSQL, S3/AWS) get their *own* multicolour brand mark instead
 * of a generic lucide glyph — `./brand-marks`, vendored via `@thesvg/cli`,
 * checked first. Four of those eight also keep a lucide fallback in
 * `TYPE_ICON` (mail/sheet/db/bucket in the spec's mapping table); the other
 * four (Slack, GitHub, Notion — explicitly grouped as brand-only in the
 * spec — and Telegram, folded in the same way here since nothing else
 * claims its old `send` glyph) resolve through the brand map alone.
 *
 * Resolution, in order:
 *   1. the node type's own brand mark, if it has one,
 *   2. else the node type's own lucide icon,
 *   3. else its category's lucide icon — a plugin node in a known category
 *      still gets something meaningful,
 *   4. else `tileFor().glyph`, a text character, for anything else.
 * Nothing throws and nothing renders blank.
 *
 * Adding a node type: add its lucide component here (`TYPE_ICON`), or its
 * brand slug to `BRAND_ICON_TYPE` if it has a real-world brand mark. A
 * missing entry degrades to the category icon rather than breaking, so the
 * map is allowed to lag the manifests — but `node-icons.test.tsx` lists the
 * types that are covered, so the gap is at least visible.
 */

import { type ReactElement, useState } from 'react';

import {
  ArrowDownUp,
  Binary,
  Bot,
  BookOpen,
  CircleMinus,
  CirclePlay,
  Clock,
  Code,
  Combine,
  Crosshair,
  Database,
  DatabaseZap,
  Download,
  Files,
  Filter,
  Film,
  GitBranch,
  GitMerge,
  Globe,
  HardDrive,
  Hourglass,
  Inbox,
  Layers,
  ListChecks,
  ListPlus,
  type LucideIcon,
  Mail,
  MessageSquare,
  Package,
  RefreshCw,
  Repeat2,
  Reply,
  Save,
  ScanText,
  Send,
  ShieldCheck,
  Sparkles,
  Split,
  SplitSquareHorizontal,
  Table2,
  Tags,
  TriangleAlert,
  UserCheck,
  Users,
  Variable,
  Workflow,
  Zap,
} from 'lucide-react';

import { BRAND_ICON, type BrandSlug } from '../brand-marks';
import { tileFor } from './tiles';
import type { NodeManifest } from '../types';

/** Registered node type → lucide icon. Keyed on the manifest `name`. Slack,
 *  GitHub and Notion have no entry here — `BRAND_ICON_TYPE` resolves them
 *  completely and this map is never consulted for them (see `iconFor`). */
const TYPE_ICON: Record<string, LucideIcon> = {
  // Triggers — per-type icons rather than one shared play metaphor, per the
  // mock: the trigger that fired *is* the information, not just "a trigger".
  'tamtree.manual_trigger': CirclePlay,
  'tamtree.webhook_trigger': Zap,
  'tamtree.schedule_trigger': Clock,
  'tamtree.poll_trigger': RefreshCw,
  'tamtree.records_trigger': Table2,
  'tamtree.digest_trigger': Inbox,
  'tamtree.subworkflow_trigger': Workflow,
  'tamtree.error_trigger': TriangleAlert,
  // AI. `agent` is the crew *lead* (a group), `agent_step` is one agent
  // called once (the spark) — the icons are the other way round from the
  // names on purpose, because what you see should be what the step does.
  'tamtree.agent': Users,
  'tamtree.agent_step': Sparkles,
  'tamtree.llm_chat': MessageSquare,
  'tamtree.classify': Tags,
  'tamtree.extract': ScanText,
  'tamtree.embed': Binary,
  // Knowledge
  'tamtree.retrieve': BookOpen,
  'tamtree.knowledge_search': BookOpen,
  'tamtree.knowledge_upsert': DatabaseZap,
  'tamtree.knowledge_chunk': Layers,
  // Logic
  'tamtree.if': GitBranch,
  'tamtree.switch': Split,
  'tamtree.merge': GitMerge, // fixes the broken hand-drawn glyph
  'tamtree.filter': Filter,
  'tamtree.wait': Hourglass,
  'tamtree.noop': CircleMinus,
  // Data
  'tamtree.set': ListChecks,
  'tamtree.set_variable': Variable,
  'tamtree.split_out': SplitSquareHorizontal,
  'tamtree.aggregate': Combine,
  'tamtree.sort': ArrowDownUp,
  'tamtree.digest_add': ListPlus,
  // Human
  'tamtree.approval': UserCheck,
  'tamtree.check': ShieldCheck,
  // Connectors — the four with a brand mark also keep this as the lucide
  // fallback `BRAND_ICON_TYPE` prefers over; Slack/GitHub/Notion have none
  // (see the module header).
  'tamtree.gmail_send': Mail,
  'tamtree.telegram_send_message': Send,
  'tamtree.google_sheets_append': Table2,
  // sheet-records: the Records steps read and write a Google Sheet by default,
  // so they wear its mark like Append row does.
  'tamtree.records_find': Table2,
  'tamtree.records_claim': Table2,
  'tamtree.records_update': Table2,
  'tamtree.records_add': Table2,
  'tamtree.postgres_query': Database,
  'tamtree.s3_put_object': HardDrive,
  'tamtree.s3_get_object': HardDrive,
  'tamtree.s3_list_objects': HardDrive,
  'tamtree.s3_create_signed_url': HardDrive,
  // Files & media
  'tamtree.media': Film,
  'tamtree.save_asset': Save,
  'tamtree.load_asset': Download,
  'tamtree.list_assets': Files,
  // Flow
  'tamtree.crew': Users,
  'tamtree.loop': Repeat2, // same icon FlowCanvas already uses for "Collapse/Expand sub-workflow"
  'tamtree.subworkflow': Workflow,
  'tamtree.code': Code,
  // The App node's own drawing: a reviewer scanning a canvas can
  // tell a ten-line snippet from a call into the workspace's deployed App
  // without opening a panel, which is the entire reason it is a second node
  // type rather than a checkbox on the first.
  'tamtree.app': Package,
  // Run tool: the Targets page's mark, because a Toolbox step only ever
  // reaches the workspace's verified Targets.
  'tamtree.toolbox': Crosshair,
  'tamtree.http_request': Globe,
  'tamtree.respond_to_webhook': Reply,
};

/** Node type → brand slug, checked *before* `TYPE_ICON` (see `iconFor`). Only
 *  the types with a real vendored mark (`./brand-marks`) are here: the eight
 *  connectors, plus the Records steps, which work on a Google Sheet — everything
 *  else resolves through `TYPE_ICON`/`CATEGORY_ICON`. */
const BRAND_ICON_TYPE: Record<string, BrandSlug> = {
  'tamtree.slack_post_message': 'slack',
  'tamtree.gmail_send': 'gmail',
  'tamtree.github_create_issue': 'github',
  'tamtree.telegram_send_message': 'telegram',
  'tamtree.notion_create_page': 'notion',
  'tamtree.google_sheets_append': 'google-sheets',
  'tamtree.records_find': 'google-sheets',
  'tamtree.records_claim': 'google-sheets',
  'tamtree.records_update': 'google-sheets',
  'tamtree.records_add': 'google-sheets',
  'tamtree.records_trigger': 'google-sheets',
  'tamtree.postgres_query': 'postgresql',
  'tamtree.s3_put_object': 'aws',
  'tamtree.s3_get_object': 'aws',
  'tamtree.s3_list_objects': 'aws',
  'tamtree.s3_create_signed_url': 'aws',
};

/** Category → lucide icon, for a node type this module has never heard of.
 *  Keyed on the `CATEGORY_ORDER` strings; a plugin category falls through to
 *  the text glyph, which is the honest answer. Reuses the same icon its
 *  best-known type already uses, so a plugin in a known category rhymes with
 *  the first-party steps around it rather than introducing a new metaphor. */
const CATEGORY_ICON: Record<string, LucideIcon> = {
  Triggers: Zap,
  AI: Sparkles,
  Knowledge: BookOpen,
  Logic: GitBranch,
  Data: ListChecks,
  Human: UserCheck,
  Connectors: Globe,
  'Files & media': Film,
  Flow: Repeat2,
};

/** True when this type has a drawing of its own — a brand mark or a lucide
 *  icon — not a category stand-in. Exported so a test can report coverage
 *  rather than assert a fixed count. */
export function hasOwnIcon(type: string): boolean {
  return type in BRAND_ICON_TYPE || type in TYPE_ICON;
}

export interface IconProps {
  /** Edge length in px. Lucide and the brand marks both scale cleanly from
   *  16 (the palette row) to 26 (the tile). */
  size?: number;
  className?: string;
  /** Stroke weight, lucide icons only — a brand mark is a fixed drawing. */
  strokeWidth?: number;
}

export interface NodeIconProps extends IconProps {
  /** The instance's `type` — the manifest may be missing, the type never is. */
  type: string;
  /** The manifest, when it resolved. Supplies the category/kind fallbacks. */
  manifest?: Pick<NodeManifest, 'category' | 'kind'> & Partial<Pick<NodeManifest, 'icon'>>;
}

/** Where the server serves a plugin's bundled brand icon. Always the
 *  `nodes` family here — this component draws nodes, and nothing else. */
export function nodeIconUrl(type: string): string {
  return `/api/extensions/nodes/${encodeURIComponent(type)}/icon`;
}

/** A plugin's own brand icon, falling back to the built-in chain if it does
 *  not load. Rendered as `<img>` rather than inlined markup on purpose: a
 *  replaced element cannot execute script whatever the SVG contains, which is
 *  what lets a third party ship a drawing at all. */
function PluginIcon({
  type,
  size,
  className,
  fallback,
}: {
  type: string;
  size: number;
  className?: string;
  fallback: ReactElement;
}) {
  const [failed, setFailed] = useState(false);
  if (failed) return fallback;
  return (
    <img
      src={nodeIconUrl(type)}
      width={size}
      height={size}
      className={className}
      alt=""
      aria-hidden
      loading="lazy"
      onError={() => setFailed(true)}
    />
  );
}

/**
 * A crew member — one delegate the lead can hand work to.
 *
 * `Bot` against the lead's `Users`, and the pair is the point: the lead is a
 * group, a member is one worker in it, and you can tell which is which at the
 * zoom where the names have already collapsed. It is not `Sparkles`
 * (`tamtree.agent_step`, one agent called once as a *step*) — a member is not a
 * step, and the canvas should not say it is.
 *
 * A component of its own rather than an entry in `TYPE_ICON`: a member has no
 * node type to key on, and inventing one so this map could hold it would put a
 * type that cannot be added to a flow in the table of types that can.
 */
export function MemberIcon({ size = 24, className, strokeWidth }: IconProps) {
  return <Bot size={size} className={className} strokeWidth={strokeWidth} aria-hidden />;
}

/** The icon for a node: its own brand mark, else its own lucide icon, else
 *  its category's lucide icon, else the text glyph from `tileFor`. Colour is
 *  inherited (`currentColor`) for everything except the AWS mark, which is
 *  CC BY-ND and must render exactly as vendored — see `./brand-marks`'s
 *  header. */
export function NodeIcon({ type, manifest, size = 24, className, strokeWidth }: NodeIconProps) {
  // A plugin that bundled its own mark wins: it is the only party that knows
  // what its product looks like, and a first-party guess would be wrong.
  if (manifest?.icon) {
    return (
      <PluginIcon
        type={type}
        size={size}
        className={className}
        fallback={
          <NodeIcon
            type={type}
            manifest={{ category: manifest.category, kind: manifest.kind }}
            size={size}
            className={className}
            strokeWidth={strokeWidth}
          />
        }
      />
    );
  }

  const brandSlug = BRAND_ICON_TYPE[type];
  if (brandSlug) {
    const Brand = BRAND_ICON[brandSlug];
    return <Brand width={size} height={size} className={className} aria-hidden />;
  }

  const Icon = TYPE_ICON[type] ?? (manifest?.category ? CATEGORY_ICON[manifest.category] : undefined);
  if (Icon) {
    return <Icon size={size} className={className} strokeWidth={strokeWidth} aria-hidden />;
  }

  return (
    <span
      aria-hidden
      className={className}
      // Matched to the icon's own box so an icon-less node keeps the tile's geometry.
      style={{ fontSize: size * 0.62, lineHeight: 1, width: size, textAlign: 'center' }}
    >
      {manifest ? tileFor(manifest).glyph : '◇'}
    </span>
  );
}

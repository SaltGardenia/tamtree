import { fireEvent, render } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import { NodeIcon, hasOwnIcon } from './node-icons';
import { CATEGORY_TILE } from './tiles';

/* The registered first-party node types, as of this branch. Not imported from
   anywhere — the manifests live in Python — so this list is the frontend's
   record of what it has an icon for. A type added to the product without an
   icon still renders (its category's icon), and this test says so out loud
   rather than failing mysteriously. */
const REGISTERED_TYPES = [
  'tamtree.manual_trigger',
  'tamtree.webhook_trigger',
  'tamtree.schedule_trigger',
  'tamtree.poll_trigger',
  'tamtree.subworkflow_trigger',
  'tamtree.error_trigger',
  'tamtree.agent',
  'tamtree.agent_step',
  'tamtree.llm_chat',
  'tamtree.classify',
  'tamtree.extract',
  'tamtree.embed',
  'tamtree.retrieve',
  'tamtree.knowledge_search',
  'tamtree.knowledge_upsert',
  'tamtree.knowledge_chunk',
  'tamtree.if',
  'tamtree.switch',
  'tamtree.merge',
  'tamtree.filter',
  'tamtree.wait',
  'tamtree.noop',
  'tamtree.set',
  'tamtree.set_variable',
  'tamtree.split_out',
  'tamtree.aggregate',
  'tamtree.sort',
  'tamtree.approval',
  'tamtree.check',
  'tamtree.slack_post_message',
  'tamtree.gmail_send',
  'tamtree.github_create_issue',
  'tamtree.telegram_send_message',
  'tamtree.notion_create_page',
  'tamtree.google_sheets_append',
  'tamtree.postgres_query',
  'tamtree.s3_put_object',
  'tamtree.s3_get_object',
  'tamtree.s3_list_objects',
  'tamtree.media',
  'tamtree.save_asset',
  'tamtree.load_asset',
  'tamtree.list_assets',
  'tamtree.crew',
  'tamtree.loop',
  'tamtree.subworkflow',
  'tamtree.code',
  'tamtree.app',
  'tamtree.toolbox',
  'tamtree.http_request',
  'tamtree.respond_to_webhook',
];

/* The eight connector types with a real vendored brand mark — Slack, GitHub
   and Notion resolve through the brand map alone (no lucide fallback), so
   `hasOwnIcon` covering them is what proves the brand-only path is wired,
   not just the lucide one. */
const BRAND_TYPES = [
  'tamtree.slack_post_message',
  'tamtree.gmail_send',
  'tamtree.github_create_issue',
  'tamtree.telegram_send_message',
  'tamtree.notion_create_page',
  'tamtree.google_sheets_append',
  'tamtree.postgres_query',
  'tamtree.s3_put_object',
  'tamtree.records_find',
  'tamtree.records_claim',
  'tamtree.records_update',
  'tamtree.records_add',
  'tamtree.records_trigger',
];

describe('hasOwnIcon', () => {
  it('has its own drawing for every registered node type', () => {
    const missing = REGISTERED_TYPES.filter((type) => !hasOwnIcon(type));
    expect(missing).toEqual([]);
  });

  it('is false for a type this module has never heard of', () => {
    expect(hasOwnIcon('acme.crm.sync')).toBe(false);
  });
});

describe('<NodeIcon>', () => {
  it('renders a lucide svg at the requested size', () => {
    const { container } = render(<NodeIcon type="tamtree.loop" size={44} />);
    const svg = container.querySelector('svg')!;
    expect(svg.getAttribute('width')).toBe('44');
    expect(svg.getAttribute('height')).toBe('44');
    // Colour is inherited, so one tile can tint icon and background together.
    expect(svg.getAttribute('stroke')).toBe('currentColor');
  });

  it.each(BRAND_TYPES)('renders the vendored brand mark for %s, sized via width/height', (type) => {
    const { container } = render(<NodeIcon type={type} size={26} />);
    const svg = container.querySelector('svg')!;
    expect(svg.getAttribute('width'), type).toBe('26');
    expect(svg.getAttribute('height'), type).toBe('26');
  });

  it('prefers the brand mark over the lucide fallback when both exist', () => {
    // tamtree.gmail_send has both a brand slug (gmail) and a lucide fallback
    // (Mail) in TYPE_ICON — the brand mark must win.
    const { container } = render(<NodeIcon type="tamtree.gmail_send" size={26} />);
    // The vendored Gmail mark has no `stroke="currentColor"` (it's a fixed
    // multicolour drawing) — a lucide Mail icon would.
    expect(container.querySelector('svg')!.getAttribute('stroke')).not.toBe('currentColor');
  });

  it('never renders blank, even with no manifest and no drawing', () => {
    const { container } = render(<NodeIcon type="acme.crm.sync" size={44} />);
    expect(container.textContent).not.toBe('');
  });

  it('falls back to the category icon for an unknown type in a known category', () => {
    for (const category of Object.keys(CATEGORY_TILE)) {
      const { container } = render(<NodeIcon type="acme.crm.sync" manifest={{ category, kind: 'action' }} />);
      expect(container.querySelector('svg'), category).not.toBeNull();
    }
  });

  it('uses the kind glyph when the category is unknown', () => {
    const { container } = render(
      <NodeIcon type="acme.crm.sync" manifest={{ category: 'Acme CRM', kind: 'trigger' }} />,
    );
    expect(container.textContent).toBe('⚡');
  });
});

describe('NodeIcon — a plugin’s own brand icon', () => {
  const pluginManifest = { category: 'Connectors', kind: 'action' as const, icon: 'icons/mark.svg' };

  it('renders the bundled icon as an <img>, never as inlined markup', () => {
    // Load-bearing: a replaced element cannot execute script whatever the SVG
    // contains, which is what lets a third party ship a drawing at all.
    const { container } = render(
      <NodeIcon type="acme.linkedin_post" manifest={pluginManifest} size={26} />,
    );
    const img = container.querySelector('img')!;
    expect(img).not.toBeNull();
    expect(img.getAttribute('src')).toBe('/api/extensions/nodes/acme.linkedin_post/icon');
    expect(img.getAttribute('width')).toBe('26');
    expect(container.querySelector('svg')).toBeNull();
  });

  it('percent-encodes the type so a name with a slash cannot escape the route', () => {
    const { container } = render(
      <NodeIcon type="acme/evil" manifest={pluginManifest} />,
    );
    expect(container.querySelector('img')!.getAttribute('src')).toBe(
      '/api/extensions/nodes/acme%2Fevil/icon',
    );
  });

  it('falls through to the built-in chain when the icon fails to load', () => {
    const { container } = render(
      <NodeIcon type="acme.linkedin_post" manifest={pluginManifest} />,
    );
    fireEvent.error(container.querySelector('img')!);
    // The category icon takes over rather than leaving a broken-image box.
    expect(container.querySelector('img')).toBeNull();
    expect(container.querySelector('svg')).not.toBeNull();
  });

  it('prefers a first-party brand mark when the plugin declares no icon', () => {
    const { container } = render(
      <NodeIcon type="tamtree.slack_post_message" manifest={{ category: 'Connectors', kind: 'action' }} />,
    );
    expect(container.querySelector('img')).toBeNull();
    expect(container.querySelector('svg')).not.toBeNull();
  });
});

import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { describe, expect, it, vi } from 'vitest';

import { ParamPanel } from './params/ParamPanel';
import { DEFAULT_NODE_SETTINGS, type NodeInstance, type NodeManifest, type ParamField } from './types';

/**
 * The App node's step panel (batch 6).
 *
 * What is worth pinning here is not that three dropdowns render — it is the
 * things the panel says *instead of* letting a pin drift: a newer version is
 * offered and never applied, a version that failed to build is called out where
 * the author is choosing it, and a plan without the App Runtime says so before
 * ten steps have been wired rather than at publish.
 */

const PARAMS: ParamField[] = [
  { name: 'app_id', label: 'App', type: 'options', load_options_method: 'apps', required: true },
  { name: 'app_version', label: 'Version', type: 'string', required: true },
  { name: 'entrypoint', label: 'Entrypoint', type: 'string', required: true },
];

const APP = {
  id: 'app-1',
  slug: 'pricing-engine',
  name: 'Pricing engine',
  description: null,
  language: 'python',
  source_kind: 'cli',
  latest_version: 4,
};

function version(n: number, extra: Record<string, unknown> = {}) {
  return {
    id: `v-${n}`,
    version: n,
    label: null,
    entrypoints: ['price_order'],
    status: 'ready',
    status_reason: null,
    created_at: null,
    built_at: null,
    ...extra,
  };
}

function panel(
  values: Record<string, unknown>,
  options: { versions?: unknown[]; entitled?: boolean } = {},
) {
  const manifest: NodeManifest = {
    name: 'tamtree.app',
    display_name: 'App',
    description: '',
    category: 'Flow',
    kind: 'action',
    inputs: [],
    outputs: [],
    params: PARAMS,
  };
  const instance: NodeInstance = {
    id: 'app_1',
    type: 'tamtree.app',
    type_version: 1,
    params: values,
    position: [0, 0],
    settings: { ...DEFAULT_NODE_SETTINGS },
    credentials: {},
    note: null,
  };
  const onChange = vi.fn();
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const json = (body: unknown) =>
    Promise.resolve(
      new Response(JSON.stringify(body), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }),
    );
  vi.stubGlobal(
    'fetch',
    vi.fn().mockImplementation((input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes('/versions')) return json(options.versions ?? []);
      if (url.endsWith('/api/apps')) return json([APP]);
      if (url.endsWith('/api/app-runtime')) {
        return json({ tier: 'app_runtime', entitled: options.entitled ?? true });
      }
      return json({ items: [] });
    }),
  );
  const result = render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <ParamPanel
          instance={instance}
          manifest={manifest}
          upstreamNames={[]}
          onChange={onChange}
        />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return { ...result, onChange };
}

describe('the App node panel', () => {
  it('renders the pin as three pickers rather than three ids', async () => {
    panel({}, {});
    expect(await screen.findByRole('combobox', { name: 'App' })).toBeInTheDocument();
    expect(screen.getByRole('combobox', { name: 'Version' })).toBeInTheDocument();
    expect(screen.getByRole('combobox', { name: 'Entrypoint' })).toBeInTheDocument();
  });

  it('offers a newer version without applying it', async () => {
    const { onChange } = panel(
      { app_id: 'app-1', app_version: '2', entrypoint: 'price_order' },
      { versions: [version(4), version(2)] },
    );
    // The prompt is a sentence about a pin that has *not* moved — which is the
    // whole point of pinning.
    expect(await screen.findByText(/v4 is available/)).toBeInTheDocument();
    expect(onChange).not.toHaveBeenCalledWith('app_version', '4');

    fireEvent.click(screen.getByRole('button', { name: 'Move to v4' }));
    expect(onChange).toHaveBeenCalledWith('app_version', '4');
  });

  it('says when the pinned version failed to build', async () => {
    panel(
      { app_id: 'app-1', app_version: '2', entrypoint: 'price_order' },
      { versions: [version(2, { status: 'failed' })] },
    );
    expect(await screen.findByText(/failed to build/)).toBeInTheDocument();
  });

  it('says a still-building version can be saved against', async () => {
    panel(
      { app_id: 'app-1', app_version: '2', entrypoint: 'price_order' },
      { versions: [version(2, { status: 'building' })] },
    );
    expect(await screen.findByText(/still building/)).toBeInTheDocument();
  });

  it('names what the version does offer when the entrypoint is gone', async () => {
    panel(
      { app_id: 'app-1', app_version: '2', entrypoint: 'reprice' },
      { versions: [version(2, { entrypoints: ['price_order', 'quote'] })] },
    );
    expect(await screen.findByText(/it offers/)).toBeInTheDocument();
    expect(screen.getByText(/price_order, quote/)).toBeInTheDocument();
  });

  it('says a pinned version that is no longer in the App is gone', async () => {
    panel(
      { app_id: 'app-1', app_version: '9', entrypoint: 'price_order' },
      { versions: [version(2)] },
    );
    expect(await screen.findByText(/Version 9 is not in this App any more/)).toBeInTheDocument();
  });

  it('shows the tier prompt on a workspace without the App Runtime', async () => {
    panel({ app_id: 'app-1', app_version: '2' }, { versions: [version(2)], entitled: false });
    expect(await screen.findByText(/this plan doesn’t include/)).toBeInTheDocument();
  });

  it('says nothing about the tier on an entitled workspace', async () => {
    panel({ app_id: 'app-1', app_version: '2' }, { versions: [version(2)], entitled: true });
    expect(await screen.findByRole('combobox', { name: 'App' })).toBeInTheDocument();
    expect(screen.queryByText(/this plan doesn’t include/)).not.toBeInTheDocument();
  });
});

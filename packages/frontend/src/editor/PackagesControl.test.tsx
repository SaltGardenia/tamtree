/** The Packages panel — declared rows, resolution status, copy-import. */

import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { importSnippet } from '../lib/api/packages';
import { ParamPanel } from './params/ParamPanel';
import type { NodeInstance, NodeManifest } from './types';

const manifest = {
  name: 'tamtree.code',
  display_name: 'Code',
  description: 'Runs your code',
  category: 'core',
  kind: 'action',
  inputs: [{ name: 'main' }],
  outputs: [{ name: 'main' }],
  params: [
    { name: 'packages', label: 'Packages', type: 'collection', default: [] },
    { name: 'code', label: 'Code', type: 'code', required: true },
  ],
} as unknown as NodeManifest;

function renderPanel(params: Record<string, unknown>, sets: unknown[] = []) {
  const onChange = vi.fn();
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  vi.stubGlobal(
    'fetch',
    vi.fn().mockImplementation((input: RequestInfo | URL) => {
      const body = String(input).includes('/packages') ? { items: sets } : { items: [] };
      return Promise.resolve(
        new Response(JSON.stringify(body), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
      );
    }),
  );
  const instance = {
    id: 'transform',
    type: 'tamtree.code',
    position: [0, 0],
    params,
  } as unknown as NodeInstance;
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <ParamPanel
          instance={instance}
          manifest={manifest}
          flowId="flow-1"
          upstreamNames={[]}
          onChange={onChange}
        />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return onChange;
}

afterEach(() => vi.unstubAllGlobals());

describe('PackagesControl', () => {
  it('invites a first package when none are declared', () => {
    renderPanel({ code: '', packages: [] });
    expect(screen.getByText(/No packages yet/)).toBeInTheDocument();
  });

  it('records a blank version as null, not an empty string', () => {
    // A blank version means "resolve latest once"; the server distinguishes
    // that from a version someone actually typed.
    const onChange = renderPanel({ code: '', packages: [{ name: '', version: '' }] });
    fireEvent.change(screen.getByLabelText('Package name 1'), {
      target: { value: 'requests' },
    });
    const rows = onChange.mock.calls.at(-1)?.[1] as { name: string; version: string | null }[];
    expect(rows[0]).toEqual({ name: 'requests', version: null });
  });

  it('shows the locked version once the set is ready', async () => {
    renderPanel({ code: '', packages: [{ name: 'requests' }] }, [
      {
        node_id: 'transform',
        language: 'python',
        status: 'ready',
        packages: [{ name: 'requests', version: null, resolved_version: '2.32.3' }],
      },
    ]);
    expect(await screen.findByText('Ready')).toBeInTheDocument();
    expect(await screen.findByText(/locked to 2\.32\.3/)).toBeInTheDocument();
  });

  it('surfaces the reason a set failed', async () => {
    renderPanel({ code: '', packages: [{ name: 'nosuchpkg' }] }, [
      {
        node_id: 'transform',
        language: 'python',
        status: 'failed',
        error: 'nosuchpkg: no such package (or no such version)',
        packages: [{ name: 'nosuchpkg' }],
      },
    ]);
    expect(await screen.findByText(/no such package/)).toBeInTheDocument();
  });

  it('removes a row', () => {
    const onChange = renderPanel({ code: '', packages: [{ name: 'requests' }] });
    fireEvent.click(screen.getByLabelText('Remove package 1'));
    expect(onChange.mock.calls.at(-1)?.[1]).toEqual([]);
  });
});

describe('importSnippet', () => {
  it('makes a usable identifier out of a hyphenated package', () => {
    // `import python-slugify` would not parse; the snippet has to be pasteable.
    expect(importSnippet('python-slugify', 'python')).toBe('import python_slugify');
  });

  it('uses a dynamic import for JavaScript, which is what actually runs', () => {
    // A top-level `import` statement is illegal in a code step (it is evaluated
    // as a function body, not a module) and fails with a message that explains
    // nothing. Found by running a real npm package end to end.
    expect(importSnippet('@scope/thing', 'javascript')).toBe(
      'const thing = (await import("npm:@scope/thing")).default;',
    );
  });
});

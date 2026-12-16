import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, describe, expect, it, vi } from 'vitest';

import type { Extension, ExtensionManifest } from '../lib/api/extensions';
import type { Plugin } from '../lib/api/plugins';
import type { ComponentState, PluginSet, PluginSetRevision, Rollout } from '../lib/api/plugin-set';
import type { ScaffoldFamilyPage, ScaffoldTier } from '../lib/api/scaffolds';
import { ExtensionsPage } from './ExtensionsPage';
import { withPermissions } from '../test/permissions';

// Radix Tabs switches on mousedown, not click — a bare fireEvent.click never
// dispatches mousedown (precedent: `components/ui/tabs.test.tsx`).
function selectTab(tab: HTMLElement) {
  fireEvent.mouseDown(tab, { button: 0 });
  fireEvent.click(tab);
}

function json(body: unknown, status = 200) {
  return Promise.resolve(
    new Response(JSON.stringify(body), {
      status,
      headers: { 'Content-Type': 'application/json' },
    }),
  );
}

const plugin = (overrides: Partial<Plugin> = {}): Plugin => ({
  name: 'tamtree-nodes-community',
  version: '1.2.0',
  kinds: ['action'],
  enabled: true,
  node_count: 4,
  updated_at: '2026-07-07T10:00:00',
  ...overrides,
});

function manifest(overrides: Partial<ExtensionManifest> = {}): ExtensionManifest {
  return {
    name: 'acmevector',
    display_name: 'AcmeVector',
    description: "Acme's hosted vector store.",
    icon: null,
    version: 1,
    tier: 'code',
    group_label: 'Bring your own',
    badges: [],
    params: [],
    credentials: [],
    supports_probe: false,
    docs_url: null,
    ...overrides,
  };
}

function extension(overrides: Partial<Extension> = {}): Extension {
  return {
    name: 'acmevector',
    family: 'vector_stores',
    tier: 'code',
    manifest: manifest(),
    declared: true,
    capabilities: { native_hybrid: true, native_keyword: false },
    plugin: 'tamtree-acme',
    enabled: true,
    ...overrides,
  };
}

function stubApi(plugins: Plugin[], extensions: Extension[]) {
  const fetchMock = vi.fn().mockImplementation((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (init?.method === 'PATCH') {
      const name = decodeURIComponent(url.split('/').pop() ?? '');
      const body = JSON.parse(String(init.body)) as { enabled: boolean };
      const found = plugins.find((entry) => entry.name === name) ?? plugin();
      return Promise.resolve(
        new Response(JSON.stringify({ ...found, enabled: body.enabled }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
      );
    }
    if (url.includes('/api/plugins')) {
      return Promise.resolve(
        new Response(JSON.stringify({ items: plugins }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
      );
    }
    if (url.includes('/api/extensions')) {
      return Promise.resolve(
        new Response(JSON.stringify({ items: extensions }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
      );
    }
    return Promise.resolve(new Response('not found', { status: 404 }));
  });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

afterEach(() => vi.unstubAllGlobals());

function mount() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={['/extensions']}>
        <ExtensionsPage />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe('ExtensionsPage', () => {
  /* The header flip, at runtime. The source rule in `page-conformance.test.ts`
     says this page renders its own `PageHeader` and never calls `usePageHeader`;
     this says what that buys — the shell bar is left showing a breadcrumb, so
     there is exactly one `<h1>` on screen rather than two saying the same thing. */
  it('renders exactly one <h1> — the shell bar keeps its breadcrumb', async () => {
    stubApi([plugin({ kinds: ['action'] })], []);
    mount();
    await screen.findByText('tamtree-nodes-community');
    expect(screen.getAllByRole('heading', { level: 1 })).toHaveLength(1);
  });


  it('lists discovered node plugins with version, kinds, and step count', async () => {
    stubApi([plugin({ kinds: ['action', 'trigger'] })], []);
    mount();
    expect(await screen.findByText('tamtree-nodes-community')).toBeInTheDocument();
    expect(screen.getByText('v1.2.0')).toBeInTheDocument();
    expect(screen.getByText('action, trigger')).toBeInTheDocument();
    expect(screen.getByText('4')).toBeInTheDocument();
  });

  it('shows the nodes empty state when none are installed', async () => {
    stubApi([], []);
    mount();
    expect(await screen.findByText('No plugins installed.')).toBeInTheDocument();
  });

  it('toggles a plugin off via the switch', async () => {
    const fetchMock = stubApi([plugin({ enabled: true })], []);
    mount();
    const toggle = await screen.findByRole('switch', {
      name: 'Disable tamtree-nodes-community',
    });
    fireEvent.click(toggle);
    await waitFor(() => {
      const patched = fetchMock.mock.calls.find(([, init]) => init?.method === 'PATCH');
      expect(patched).toBeDefined();
      expect(String(patched?.[0])).toContain('/api/plugins/tamtree-nodes-community');
      expect(JSON.parse(String(patched?.[1]?.body))).toEqual({ enabled: false });
    });
  });

  it('hides built-in extensions until "Show built-in" is switched on', async () => {
    stubApi(
      [],
      [
        extension(),
        extension({
          name: 'corevec',
          manifest: manifest({
            name: 'corevec',
            display_name: 'CoreVector',
            group_label: 'Built-in',
          }),
        }),
      ],
    );
    mount();
    expect(await screen.findByText('AcmeVector')).toBeInTheDocument();
    expect(screen.queryByText('CoreVector')).toBeNull();
    fireEvent.click(screen.getByRole('switch', { name: 'Show built-in' }));
    expect(await screen.findByText('CoreVector')).toBeInTheDocument();
  });

  it('groups other-family extensions into sections with tier badges and family detail', async () => {
    stubApi(
      [],
      [
        extension(),
        extension({
          name: 'acme-tickets',
          family: 'knowledge_sources',
          tier: 'declarative',
          manifest: manifest({
            name: 'acme-tickets',
            display_name: 'Acme Tickets',
            description: 'Tickets from the Acme API.',
            tier: 'declarative',
          }),
          capabilities: null,
          plugin: null,
        }),
        extension({
          name: 'slack-notify',
          family: 'tools',
          tier: 'code',
          manifest: manifest({
            name: 'slack-notify',
            display_name: 'Slack notify',
            description: 'Posts a message to a Slack channel.',
            tier: 'code',
          }),
          capabilities: null,
          plugin: 'tamtree-slack',
        }),
      ],
    );
    mount();

    // A capability list, when the server populates one, is the detail column.
    expect(await screen.findByText('Vector stores')).toBeInTheDocument();
    expect(screen.getByText('AcmeVector')).toBeInTheDocument();
    expect(screen.getAllByText('Code')).toHaveLength(2); // acmevector + slack-notify
    expect(screen.getByText('native hybrid')).toBeInTheDocument();

    // No capabilities on this code extension: the distribution name is "all
    // an operator can act on" (the spec's own words) and fills the detail
    // column instead.
    expect(screen.getByText('Tools')).toBeInTheDocument();
    expect(screen.getByText('Slack notify')).toBeInTheDocument();
    expect(screen.getByText('tamtree-slack')).toBeInTheDocument();

    // Declarative, with neither capabilities nor a distribution — an em dash.
    expect(screen.getByText('Knowledge sources')).toBeInTheDocument();
    expect(screen.getByText('Acme Tickets')).toBeInTheDocument();
    expect(screen.getByText('Declarative')).toBeInTheDocument();
    expect(screen.getAllByText('—')).toHaveLength(1);

    // A family with nothing in the response gets no section at all.
    expect(screen.queryByText('Guardrails')).not.toBeInTheDocument();
  });

  it('excludes code nodes from family grouping but gives declarative nodes their own section', async () => {
    stubApi(
      [],
      [
        extension({
          name: 'community-action',
          family: 'nodes',
          tier: 'code',
          manifest: manifest({
            name: 'community-action',
            display_name: 'Community action',
            tier: 'code',
          }),
          capabilities: null,
          plugin: 'tamtree-nodes-community',
        }),
        extension({
          name: 'approval-gate',
          family: 'nodes',
          tier: 'declarative',
          manifest: manifest({
            name: 'approval-gate',
            display_name: 'Approval gate',
            tier: 'declarative',
          }),
          capabilities: null,
          plugin: null,
        }),
      ],
    );
    mount();

    // The declarative node has no `workspace_plugins` record, so it needs a
    // home outside the plugin table — its own, differently-labelled section.
    expect(await screen.findByText('Nodes (declarative)')).toBeInTheDocument();
    expect(screen.getByText('Approval gate')).toBeInTheDocument();

    // The code node is not duplicated into a family section — the (empty)
    // plugin table above is its only home.
    expect(screen.queryByText('Community action')).not.toBeInTheDocument();
    expect(screen.getByText('No plugins installed.')).toBeInTheDocument();
  });

  it('shows an em dash instead of a fabricated version for an undeclared extension', async () => {
    stubApi([], [extension({ declared: false, capabilities: null, plugin: 'tamtree-legacy' })]);
    mount();

    // The whole manifest is synthesized when nothing was declared — showing
    // "v1" next to it would read as a real, author-set number.
    expect(await screen.findByText('AcmeVector')).toBeInTheDocument();
    expect(screen.getByText('—')).toBeInTheDocument();
  });

  it('shows "dense only" rather than a distribution name for a vector store with no native capabilities', async () => {
    stubApi([], [extension({ capabilities: { native_hybrid: false, native_keyword: false } })]);
    mount();
    expect(await screen.findByText('dense only')).toBeInTheDocument();
  });

  it("invalidates the extensions query after a plugin toggle, since one distribution's rows can span families", async () => {
    const fetchMock = stubApi([plugin({ enabled: true })], [extension()]);
    mount();
    await screen.findByText('AcmeVector');
    const before = fetchMock.mock.calls.filter(([u]) => String(u).includes('/api/extensions')).length;

    const toggle = await screen.findByRole('switch', { name: 'Disable tamtree-nodes-community' });
    fireEvent.click(toggle);

    await waitFor(() => {
      const after = fetchMock.mock.calls.filter(([u]) => String(u).includes('/api/extensions')).length;
      expect(after).toBeGreaterThan(before);
    });
  });

  it('shows an error line when the extensions fetch fails without blanking the nodes section', async () => {
    const fetchMock = vi.fn().mockImplementation((input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes('/api/plugins')) {
        return Promise.resolve(
          new Response(JSON.stringify({ items: [plugin()] }), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          }),
        );
      }
      return Promise.resolve(new Response('boom', { status: 500 }));
    });
    vi.stubGlobal('fetch', fetchMock);
    mount();

    expect(await screen.findByText('tamtree-nodes-community')).toBeInTheDocument();
    expect(
      await screen.findByText("Couldn't load your extensions — refresh to try again."),
    ).toBeInTheDocument();
  });
});

/* ------------------------------------------------------- Declared tab */

const CONFLUENCE = 'acme-tamtree-confluence==1.2.0';
const EMPTY_HASH = 'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855';
const SET_HASH = '1a2b3c4d5e6f7788990011223344556677889900aabbccddeeff001122334455';

function revision(overrides: Partial<PluginSetRevision> = {}): PluginSetRevision {
  return {
    revision: 7,
    requirements: [CONFLUENCE],
    set_hash: SET_HASH,
    note: 'Adds the Confluence knowledge source.',
    created_by: 'user:11111111-1111-1111-1111-111111111111',
    created_at: '2026-08-12T09:00:00Z',
    ...overrides,
  };
}

function componentState(overrides: Partial<ComponentState> = {}): ComponentState {
  return {
    component: 'api',
    booted_at: '2026-08-12T09:05:00Z',
    set_hash: SET_HASH,
    requirements: [CONFLUENCE],
    converged: true,
    ...overrides,
  };
}

interface DeclaredStub {
  pluginSet?: PluginSet;
  /** An `{ error: { code, message } }` envelope at this status instead of a body. */
  refusal?: { status: number; code: string; message: string };
  rollout?: Rollout;
  role?: string;
  posted?: PluginSetRevision;
}

function stubDeclared(stub: DeclaredStub = {}) {
  const fetchMock = vi.fn().mockImplementation((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (url.includes('/api/auth/me')) {
      return json(withPermissions({
        id: 'u1',
        email: 'owner@example.com',
        name: 'Owner',
        workspace_id: 'w1',
        workspace_name: 'Acme',
        role: stub.role ?? 'owner',
      }));
    }
    if (url.includes('/api/plugins')) return json({ items: [] });
    if (url.includes('/api/extensions')) return json({ items: [] });
    if (url.includes('/api/admin/plugin-set/rollout')) {
      return json(
        stub.rollout ?? {
          desired: null,
          desired_set_hash: EMPTY_HASH,
          components: [],
          converged: false,
        },
      );
    }
    if (url.includes('/api/admin/plugin-set')) {
      if (init?.method === 'POST') {
        return json(stub.posted ?? revision({ revision: 8, note: '' }));
      }
      if (stub.refusal) {
        const { status, ...error } = stub.refusal;
        return json({ error }, status);
      }
      return json(stub.pluginSet ?? { current: null, set_hash: EMPTY_HASH, history: [] });
    }
    return Promise.resolve(new Response('not found', { status: 404 }));
  });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

async function openDeclared() {
  selectTab(await screen.findByRole('tab', { name: /Declared/ }));
}

describe('ExtensionsPage — Declared tab', () => {
  it('renders the current revision, its history and the rollout', async () => {
    stubDeclared({
      pluginSet: {
        current: revision(),
        set_hash: SET_HASH,
        history: [
          revision({
            revision: 6,
            requirements: [],
            set_hash: EMPTY_HASH,
            note: 'Back to a stock image.',
          }),
        ],
      },
      rollout: {
        desired: revision(),
        desired_set_hash: SET_HASH,
        components: [
          componentState(),
          componentState({ component: 'worker', set_hash: EMPTY_HASH, converged: false }),
        ],
        converged: false,
      },
    });
    mount();
    await openDeclared();

    // Three tabs: Installed, Declared and the always-visible Develop.
    expect(screen.getAllByRole('tab')).toHaveLength(3);

    // The current revision: its pinned lines, note and provenance. Scoped to
    // the list, because the append form below is prefilled with the same line.
    const pinned = (await screen.findAllByText(CONFLUENCE)).filter((el) => el.tagName === 'LI');
    expect(pinned).toHaveLength(1);
    expect(screen.getByText('Adds the Confluence knowledge source.')).toBeInTheDocument();
    expect(screen.getAllByText(/Revision 7/).length).toBeGreaterThan(0);
    expect(
      screen.getAllByText('user:11111111-1111-1111-1111-111111111111').length,
    ).toBeGreaterThan(0);

    // The rollout: per-component convergence, and the instance-wide answer.
    expect(screen.getByText('api')).toBeInTheDocument();
    expect(screen.getByText('worker')).toBeInTheDocument();
    expect(screen.getByText('Declared set')).toBeInTheDocument();
    expect(screen.getByText('An older set')).toBeInTheDocument();
    expect(screen.getByText('Not converged')).toBeInTheDocument();
    expect(screen.queryByText('Every component converged')).not.toBeInTheDocument();

    // History, excluding the current revision.
    expect(screen.getByText('History')).toBeInTheDocument();
    expect(screen.getByText('Back to a stock image.')).toBeInTheDocument();
    expect(screen.getByText(/Revision 6/)).toBeInTheDocument();
  });

  it('states plainly that a revision changes nothing until an image is built from it', async () => {
    stubDeclared({ pluginSet: { current: revision(), set_hash: SET_HASH, history: [] } });
    mount();
    await openDeclared();

    // The one thing this task exists to get right: the exact
    // sentence, on the form, not in a tooltip. A UI that implies
    // "saved = installed" misrepresents the property that makes exposing this
    // API safe at all — and every other assertion in this file passes either way.
    expect(
      await screen.findByText(
        'Writing a revision changes nothing until an operator builds an image from it.',
      ),
    ).toBeInTheDocument();
    expect(screen.getByText('Declaring is not installing')).toBeInTheDocument();
    expect(screen.getByText('tamtree plugins export-requirements')).toBeInTheDocument();
    expect(screen.queryByText(/plugins are installed/i)).not.toBeInTheDocument();

    // …and the form it belongs to is really there.
    expect(screen.getByLabelText('Pinned requirements')).toBeInTheDocument();
    expect(screen.getByLabelText('Note')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Record revision' })).toBeEnabled();
  });

  it('hides the Declared tab entirely when the hosted profile refuses the surface', async () => {
    const fetchMock = stubDeclared({
      refusal: {
        status: 403,
        code: 'not_available',
        message:
          'The plugin set is a self-host operator surface. On the hosted multi-tenant profile, '
          + 'code plugins are Tamtree’s own image contents.',
      },
    });
    mount();

    await screen.findByText('No plugins installed.');
    await waitFor(() =>
      expect(fetchMock).toHaveBeenCalledWith('/api/admin/plugin-set', expect.anything()),
    );
    // Let react-query settle the rejection before asserting on an absence —
    // otherwise this would pass on the still-pending state too, which is the
    // one thing that would make the assertion meaningless.
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 0));
    });

    expect(screen.queryByRole('tab', { name: /Declared/ })).not.toBeInTheDocument();
    // Installed and Develop remain: only the plugin-set surface is profile-gated.
    expect(screen.getAllByRole('tab')).toHaveLength(2);
    expect(screen.getByRole('tab', { name: 'Develop' })).toBeInTheDocument();
    // Hidden, not rendered-then-errored: the refusal text never reaches the page.
    expect(screen.queryByText(/self-host operator surface/)).not.toBeInTheDocument();
    // And nothing else on the surface is called once it is known to be refused.
    expect(fetchMock.mock.calls.some(([url]) => String(url).includes('/rollout'))).toBe(false);
  });

  it('hides the tab entirely for a below-admin account — a role refusal on GET happens before the hosted check, so it looks identical on hosted and self-host', async () => {
    stubDeclared({
      role: 'member',
      refusal: {
        status: 403,
        code: 'forbidden',
        message: 'This action requires the admin role',
      },
    });
    mount();

    await screen.findByRole('tab', { name: /Installed/ });
    expect(screen.queryByRole('tab', { name: /Declared/ })).not.toBeInTheDocument();
  });

  it('keeps the tab and explains itself if an admin/owner session still gets a role refusal (e.g. a stale role in cache)', async () => {
    stubDeclared({
      role: 'admin',
      refusal: {
        status: 403,
        code: 'forbidden',
        message: 'This action requires the admin role',
      },
    });
    mount();
    await openDeclared();

    expect(
      await screen.findByText(
        'Only an admin or owner can see the declared plugin set for this instance.',
      ),
    ).toBeInTheDocument();
  });

  it('reports an instance with no boot reports as not converged, rather than converged', async () => {
    stubDeclared({
      pluginSet: { current: revision(), set_hash: SET_HASH, history: [] },
      rollout: {
        desired: revision(),
        desired_set_hash: SET_HASH,
        components: [],
        converged: false,
      },
    });
    mount();
    await openDeclared();

    // The server sets `converged: false` here deliberately — nothing has
    // confirmed anything. Showing an empty table under a green heading would
    // turn that into "no evidence of divergence".
    expect(
      await screen.findByText('No component has reported its plugin set.'),
    ).toBeInTheDocument();
    expect(screen.getByText('Not converged')).toBeInTheDocument();
    expect(screen.queryByText('Every component converged')).not.toBeInTheDocument();
  });

  it('posts the whole declared set and says the revision is recorded, not installed', async () => {
    const fetchMock = stubDeclared({
      pluginSet: { current: revision(), set_hash: SET_HASH, history: [] },
      posted: revision({ revision: 8, requirements: [CONFLUENCE, 'acme-tamtree-jira==0.4.1'] }),
    });
    mount();
    await openDeclared();

    // A revision replaces the whole set, so the box starts from the current
    // lines — an operator typing only the new one would silently un-declare
    // everything else.
    const requirements = await screen.findByLabelText('Pinned requirements');
    expect(requirements).toHaveValue(CONFLUENCE);

    fireEvent.change(requirements, {
      target: { value: `${CONFLUENCE}\n  acme-tamtree-jira==0.4.1  \n\n` },
    });
    fireEvent.change(screen.getByLabelText('Note'), { target: { value: 'Adds Jira.' } });
    fireEvent.click(screen.getByRole('button', { name: 'Record revision' }));

    await waitFor(() => {
      const posted = fetchMock.mock.calls.find(([, init]) => init?.method === 'POST');
      expect(posted).toBeDefined();
      expect(String(posted?.[0])).toBe('/api/admin/plugin-set');
      expect(JSON.parse(String(posted?.[1]?.body))).toEqual({
        requirements: [CONFLUENCE, 'acme-tamtree-jira==0.4.1'],
        note: 'Adds Jira.',
      });
    });

    // The success copy is as load-bearing as the form's: "recorded" is the
    // whole claim, and it must not read as "installed".
    expect(
      await screen.findByText('Revision 8 recorded — nothing is installed yet'),
    ).toBeInTheDocument();
  });

  it('disables the form for an admin, since appending a revision is owner-only', async () => {
    stubDeclared({
      role: 'admin',
      pluginSet: { current: revision(), set_hash: SET_HASH, history: [] },
    });
    mount();
    await openDeclared();

    expect(await screen.findByRole('button', { name: 'Record revision' })).toBeDisabled();
    expect(screen.getByLabelText('Pinned requirements')).toBeDisabled();
    expect(
      screen.getByText(
        'Only a workspace owner can declare a revision. You can read the set and its rollout here.',
      ),
    ).toBeInTheDocument();
  });
});

/* -------------------------------------------------------- Develop tab */
//
// The matrix and the commands are the tab's entire value, and a wrong one is
// invisible to a render test — so every assertion below reads a value out of the
// mocked response rather than a constant typed here. Nothing in this block would
// pass if the component ignored the API and rendered its own idea of the matrix:
// the fixture is deliberately *not* the real matrix.

function scaffoldTier(overrides: Partial<ScaffoldTier> = {}): ScaffoldTier {
  return { tier: 'code', supported: true, command: null, unavailable: null, ...overrides };
}

const SCAFFOLDS: ScaffoldFamilyPage = {
  items: [
    {
      // Both tiers, both scaffoldable.
      family: 'knowledge_sources',
      group: 'tamtree.knowledge_sources',
      tiers: [
        scaffoldTier({
          tier: 'code',
          command: 'tamtree new plugin <name> --family knowledge_sources',
        }),
        scaffoldTier({
          tier: 'declarative',
          command: 'tamtree new extension <name> --declarative --family knowledge_sources',
        }),
      ],
    },
    {
      // Accepts the declarative tier, with no template shipped for it yet.
      family: 'nodes',
      group: 'tamtree.nodes',
      tiers: [
        scaffoldTier({ tier: 'code', command: 'tamtree new plugin <name> --family nodes' }),
        scaffoldTier({
          tier: 'declarative',
          unavailable: 'no resource schema ships for it yet.',
        }),
      ],
    },
    {
      // Code-only: the matrix does not grant the declarative tier at all.
      family: 'vector_stores',
      group: 'tamtree.vector_stores',
      tiers: [
        scaffoldTier({ tier: 'code', command: 'tamtree new plugin <name> --family vector_stores' }),
        scaffoldTier({
          tier: 'declarative',
          supported: false,
          unavailable: "family 'vector_stores' does not support the declarative tier",
        }),
      ],
    },
  ],
};

function stubDevelop(scaffolds: ScaffoldFamilyPage | { status: number } = SCAFFOLDS) {
  const fetchMock = vi.fn().mockImplementation((input: RequestInfo | URL) => {
    const url = String(input);
    if (url.includes('/api/extensions/scaffolds')) {
      return 'status' in scaffolds
        ? json({ error: { code: 'boom', message: 'nope' } }, scaffolds.status)
        : json(scaffolds);
    }
    if (url.includes('/api/plugins')) return json({ items: [] });
    if (url.includes('/api/extensions')) return json({ items: [] });
    // The hosted refusal keeps the Declared tab out of the way of these tests.
    if (url.includes('/api/admin/plugin-set')) {
      return json({ error: { code: 'not_available', message: 'hosted' } }, 403);
    }
    return json({ id: 'u1', role: 'owner', workspace_id: 'w1' });
  });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

async function openDevelop() {
  selectTab(await screen.findByRole('tab', { name: 'Develop' }));
}

describe('ExtensionsPage — Develop tab', () => {
  it('renders one row per family with the tiers the response says each accepts', async () => {
    stubDevelop();
    mount();
    await openDevelop();

    // Sourced from the response, in the response's own order — no family list
    // lives in the frontend, so a family missing here means the API omitted it.
    expect(await screen.findByText('Knowledge sources')).toBeInTheDocument();
    expect(screen.getByText('knowledge_sources')).toBeInTheDocument();
    expect(screen.getByText('Nodes')).toBeInTheDocument();
    expect(screen.getByText('Vector stores')).toBeInTheDocument();

    // The badge set is the matrix row, so count them exactly — scoped to the
    // list, since the tier explainer above it carries one of each too. Three
    // families accept `code`; only two accept `declarative`, and the one that
    // does not must show no badge for it rather than a disabled-looking one.
    const list = within(screen.getByRole('list', { name: 'Families and tiers' }));
    const expected = (tier: string) =>
      SCAFFOLDS.items.filter((item) =>
        item.tiers.some((row) => row.tier === tier && row.supported),
      ).length;
    // Each supported tier appears twice per row: once as the badge, once as the
    // label above its command. Both are driven by `supported`.
    expect(list.getAllByText('Code')).toHaveLength(expected('code') * 2);
    expect(list.getAllByText('Declarative')).toHaveLength(expected('declarative') * 2);
    expect(expected('declarative')).toBe(2); // the fixture is not all-permissive
  });

  it('shows the exact commands the response carried, not commands of its own', async () => {
    stubDevelop();
    mount();
    await openDevelop();

    // Every command in the fixture, verbatim. Reading these out of the same
    // object the mock returned is what makes this test fail if the component
    // ever composes a command string itself.
    for (const item of SCAFFOLDS.items) {
      for (const tier of item.tiers) {
        if (tier.command) {
          expect(await screen.findByText(tier.command)).toBeInTheDocument();
        }
      }
    }

    // And nothing beyond them: a command for a pair the API withheld would be
    // exactly the drift this endpoint exists to prevent.
    const commands = SCAFFOLDS.items.flatMap((item) =>
      item.tiers.map((tier) => tier.command).filter((command): command is string => !!command),
    );
    expect(screen.getAllByRole('button', { name: /^Copy: tamtree new/ })).toHaveLength(
      commands.length,
    );
  });

  it('copies a command to the clipboard', async () => {
    stubDevelop();
    const writeText = vi.fn().mockResolvedValue(undefined);
    vi.stubGlobal('navigator', { ...navigator, clipboard: { writeText } });
    mount();
    await openDevelop();

    const command = 'tamtree new extension <name> --declarative --family knowledge_sources';
    fireEvent.click(await screen.findByRole('button', { name: `Copy: ${command}` }));
    await waitFor(() => expect(writeText).toHaveBeenCalledWith(command));
  });

  it('states why a supported tier has no command instead of dropping it', async () => {
    stubDevelop();
    mount();
    await openDevelop();

    // `nodes` accepts the declarative tier and cannot be scaffolded at it. Both
    // are shown: the badge, and the API's own reason where a command would be.
    expect(
      await screen.findByText('no resource schema ships for it yet.'),
    ).toBeInTheDocument();
    expect(
      screen.queryByText('tamtree new extension <name> --declarative --family nodes'),
    ).not.toBeInTheDocument();

    // A tier the matrix refuses outright carries no badge and no reason — the
    // absent badge *is* the answer, and the CLI's refusal text would only be
    // noise beside the code command already sitting next to it.
    expect(
      screen.queryByText("family 'vector_stores' does not support the declarative tier"),
    ).not.toBeInTheDocument();
  });

  it('names both authoring documents by their path in the repo, not a live link', async () => {
    stubDevelop();
    mount();
    await openDevelop();

    expect(await screen.findByText('Authoring nodes & tools')).toBeInTheDocument();
    expect(screen.getByText('tamtree-docs/docs/developer-guide/add-capabilities/nodes-and-tools.md')).toBeInTheDocument();

    expect(screen.getByText('Declarative extensions (YAML)')).toBeInTheDocument();
    expect(screen.getByText('tamtree-docs/docs/developer-guide/package/declarative-extensions.md')).toBeInTheDocument();

    expect(screen.queryByRole('link', { name: 'Authoring nodes & tools' })).not.toBeInTheDocument();
    expect(
      screen.queryByRole('link', { name: 'Declarative extensions (YAML)' }),
    ).not.toBeInTheDocument();
  });

  it('says so when the matrix cannot be loaded, rather than falling back to one', async () => {
    stubDevelop({ status: 500 });
    mount();
    await openDevelop();

    expect(await screen.findByText(/Couldn't load the scaffold matrix/)).toBeInTheDocument();
    expect(screen.queryByText(/tamtree new plugin/)).not.toBeInTheDocument();
  });

  it('is offered on every profile, including one that refuses the plugin set', async () => {
    // The Declared tab is hidden under a hosted refusal. Develop is not:
    // what the CLI can author is true everywhere, and the response says which
    // tier needs a self-host image.
    const fetchMock = stubDevelop();
    mount();

    expect(await screen.findByRole('tab', { name: 'Develop' })).toBeInTheDocument();
    // Reference content, so it is not fetched until someone opens the tab.
    expect(
      fetchMock.mock.calls.some(([url]) => String(url).includes('/api/extensions/scaffolds')),
    ).toBe(false);

    await openDevelop();
    await waitFor(() =>
      expect(fetchMock).toHaveBeenCalledWith('/api/extensions/scaffolds', expect.anything()),
    );
  });
});

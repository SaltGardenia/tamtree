import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, describe, expect, it, vi } from 'vitest';

import type { CatalogEntry } from '../lib/api/templates';
import { withPermissions } from '../test/permissions';
import { TemplatesPage } from './TemplatesPage';

function entry(overrides: Partial<CatalogEntry> = {}): CatalogEntry {
  return {
    id: 'official/support-crew',
    name: 'support-crew',
    version: '0.1.0',
    title: 'Support crew',
    description: 'A friendly support crew.',
    summary: '',
    category: 'customer-support',
    integrations: ['slack'],
    primitives: ['crew'],
    tags: [],
    author: { name: 'Tamtree', url: null },
    license: null,
    homepage: null,
    trust: 'official',
    requires: { credentials: [], models: [], plugins: [], mcp: [], knowledge: [] },
    readiness: 'ready',
    missing: [],
    shape: null,
    setup_minutes: 5,
    package_url: 'support-crew',
    stats: null,
    ...overrides,
  };
}

const CATALOG = {
  items: [
    entry(),
    entry({
      id: 'official/data-stamper',
      name: 'data-stamper',
      title: 'Data stamper',
      description: 'Stamps documents.',
      category: 'operations',
      integrations: ['s3'],
      readiness: 'needs-setup',
      missing: [{ kind: 'credentials', detail: "needs an 'aws_s3' credential" }],
      setup_minutes: 8,
    }),
  ],
};

const INSPECTION = {
  name: 'support-crew',
  version: '0.1.0',
  description: 'A friendly support crew.',
  resources: [
    { kind: 'Flow', name: 'support-crew', display_name: 'Support crew' },
    { kind: 'Skill', name: 'escalation-basics', display_name: 'Escalation basics' },
  ],
  credentials: [{ slot: 'support_inbox', type: 'slack' }],
  models: [{ slot: 'chat_default', capability: 'chat' }],
  plugins: [],
  security: {
    skills_scanned_async: ['escalation-basics'],
    code_nodes: ['support-crew/code-1'],
    tools_expected: ['send_slack_message'],
    policies_installed_as_advisory: [],
  },
};

const IMPORT_RESULT = {
  install_id: 'install-1',
  flows: { 'support-crew': 'flow-9' },
  agents: { 'support-agent': 'agent-1' },
  skills: { 'escalation-basics': 'skill-1' },
  personas: {},
  knowledge_bases: {},
  policies: {},
};

const INSTALLS = {
  items: [
    {
      id: 'install-1',
      package_name: 'support-crew',
      package_version: '0.1.0',
      source_kind: 'gallery',
      source_ref: 'support-crew',
      imported_by_name: 'Ada Lovelace',
      created_at: '2026-08-01T10:00:00Z',
      resource_count: 2,
    },
  ],
};

const INSTALL_DETAIL = {
  ...INSTALLS.items[0],
  resources: [
    {
      kind: 'Flow',
      slug: 'support-crew',
      resource_id: 'flow-9',
      display_name: 'Support crew',
      exists: true,
    },
    {
      kind: 'Skill',
      slug: 'escalation-basics',
      resource_id: 'skill-1',
      display_name: null,
      exists: false,
    },
  ],
};

const CREDENTIALS = {
  items: [
    {
      id: 'cred-slack',
      name: 'Team Slack',
      type: 'slack',
      has_secret: true,
      created_at: '2026-07-01T10:00:00',
      updated_at: '2026-07-01T10:00:00',
    },
    {
      id: 'cred-http',
      name: 'Internal API',
      type: 'http_header',
      has_secret: true,
      created_at: '2026-07-01T10:00:00',
      updated_at: '2026-07-01T10:00:00',
    },
  ],
};

const PROFILES = {
  items: [
    {
      id: 'prof-1',
      name: 'Default chat model',
      provider: 'openai',
      model: 'gpt-x',
      params: {},
      is_default: true,
      modality: 'chat',
      has_credential: true,
      created_at: '2026-07-01T10:00:00',
      updated_at: '2026-07-01T10:00:00',
    },
  ],
};

function stubTemplatesApi(
  overrides: Partial<
    Record<'catalog' | 'inspect' | 'import' | 'installs' | 'installDetail', () => Response>
  > = {},
) {
  const json = (body: unknown, status = 200) =>
    new Response(JSON.stringify(body), {
      status,
      headers: { 'Content-Type': 'application/json' },
    });
  const fetchMock = vi.fn().mockImplementation((input: RequestInfo | URL, init?: RequestInit) => {
    const path = String(input).split('?')[0];
    if (path.endsWith('/api/templates/catalog'))
      return Promise.resolve(overrides.catalog ? overrides.catalog() : json(CATALOG));
    if (path.endsWith('/api/templates/inspect') && init?.method === 'POST')
      return Promise.resolve(overrides.inspect ? overrides.inspect() : json(INSPECTION));
    if (path.endsWith('/api/templates/import') && init?.method === 'POST')
      return Promise.resolve(overrides.import ? overrides.import() : json(IMPORT_RESULT, 201));
    if (path.endsWith('/api/templates/installs'))
      return Promise.resolve(overrides.installs ? overrides.installs() : json({ items: [] }));
    if (/\/api\/templates\/installs\/[^/]+$/.test(path))
      return Promise.resolve(
        overrides.installDetail ? overrides.installDetail() : json(INSTALL_DETAIL),
      );
    if (path.endsWith('/api/credentials')) return Promise.resolve(json(CREDENTIALS));
    if (path.endsWith('/api/models')) return Promise.resolve(json(PROFILES));
    return Promise.resolve(json({ items: [] }));
  });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

afterEach(() => vi.unstubAllGlobals());

function renderPage() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={['/templates']}>
        <TemplatesPage />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe('TemplatesPage catalog', () => {
  /* The header flip, at runtime. The source rule in `page-conformance.test.ts`
     says this page renders its own `PageHeader` and never calls `usePageHeader`;
     this says what that buys — the shell bar is left showing a breadcrumb, so
     there is exactly one `<h1>` on screen rather than two saying the same thing. */
  it('renders exactly one <h1> — the shell bar keeps its breadcrumb', async () => {
    stubTemplatesApi();
    renderPage();
    await screen.findByText('Support crew');
    expect(screen.getAllByRole('heading', { level: 1 })).toHaveLength(1);
  });

  it('lists catalog entries by their human title, never the slug, with an Install action each', async () => {
    stubTemplatesApi();
    renderPage();

    expect(await screen.findByText('Support crew')).toBeTruthy();
    expect(screen.getByText('Data stamper')).toBeTruthy();
    expect(screen.getByText('A friendly support crew.')).toBeTruthy();
    expect(screen.getAllByRole('button', { name: 'Install' })).toHaveLength(2);
  });

  it('shows the readiness line in words, not colour alone', async () => {
    stubTemplatesApi();
    renderPage();

    await screen.findByText('Support crew');
    // "Ready to install" also names the stat tile — the card's own footer
    // line is the second occurrence.
    expect(screen.getAllByText('Ready to install')).toHaveLength(2);
    expect(screen.getByText(/Needs setup — needs an 'aws_s3' credential/)).toBeTruthy();
  });

  it('shows the empty-workspace state when the instance ships no templates', async () => {
    stubTemplatesApi({ catalog: () => new Response(JSON.stringify({ items: [] }), { status: 200 }) });
    renderPage();

    expect(await screen.findByText('No templates on this instance yet.')).toBeTruthy();
  });

  it('shows a distinct empty-filter state, with Clear filters, when search matches nothing', async () => {
    stubTemplatesApi();
    renderPage();
    await screen.findByText('Support crew');

    fireEvent.change(screen.getByLabelText('Search templates'), {
      target: { value: 'nothing matches this' },
    });

    expect(
      await screen.findByText('No templates match “nothing matches this” in All.'),
    ).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Clear filters' }));
    expect(await screen.findByText('Support crew')).toBeTruthy();
  });

  it('narrows the grid by the readiness filter', async () => {
    stubTemplatesApi();
    renderPage();
    await screen.findByText('Support crew');

    fireEvent.pointerDown(screen.getByRole('button', { name: 'Readiness' }), {
      button: 0,
      pointerType: 'mouse',
    });
    fireEvent.click(await screen.findByRole('menuitem', { name: 'Needs setup' }));

    await waitFor(() => expect(screen.queryByText('Support crew')).not.toBeInTheDocument());
    expect(screen.getByText('Data stamper')).toBeTruthy();
  });
});

describe('TemplatesPage import wizard', () => {
  it('gates install on slot bindings, filters credentials by type, and posts the mappings', async () => {
    const fetchMock = stubTemplatesApi();
    renderPage();

    fireEvent.click((await screen.findAllByRole('button', { name: 'Install' }))[0]!);

    // inspect result: contents + plain-language security notes
    expect(await screen.findByText('Flow: Support crew')).toBeTruthy();
    expect(screen.getByText(/security-scanned after install/)).toBeTruthy();
    expect(screen.getByText(/code steps \(support-crew\/code-1\)/)).toBeTruthy();
    expect(screen.getByText(/used tools \(send_slack_message\)/)).toBeTruthy();

    // install stays disabled until every credential + model slot is bound
    const install = screen.getByRole('button', { name: 'Install as drafts' });
    expect(install.hasAttribute('disabled')).toBe(true);

    // the credential select only offers credentials of the slot's type
    const credentialSelect = screen.getByLabelText(/support_inbox/);
    expect(screen.getByRole('option', { name: 'Team Slack' })).toBeTruthy();
    expect(screen.queryByRole('option', { name: 'Internal API' })).toBeNull();

    fireEvent.change(credentialSelect, { target: { value: 'cred-slack' } });
    expect(install.hasAttribute('disabled')).toBe(true);
    fireEvent.change(screen.getByLabelText(/chat_default/), { target: { value: 'prof-1' } });
    expect(install.hasAttribute('disabled')).toBe(false);

    fireEvent.click(install);

    // the import body carries the source and both slot maps
    await waitFor(() => {
      const post = fetchMock.mock.calls.find(
        ([url, init]) =>
          String(url).endsWith('/api/templates/import') &&
          (init as RequestInit | undefined)?.method === 'POST',
      );
      expect(post).toBeTruthy();
      expect(JSON.parse(String((post![1] as RequestInit).body))).toEqual({
        gallery: 'support-crew',
        credentials: { support_inbox: 'cred-slack' },
        models: { chat_default: 'prof-1' },
        // This fixture's package reaches nothing, so no confirmation was
        // asked for — and the flag says so honestly rather than being omitted.
        acknowledged_grants: false,
      });
    });

    // success screen links to the installed draft on the canvas
    expect(await screen.findByText('Template installed')).toBeTruthy();
    const link = screen.getByRole('link', { name: /Open “support-crew” on the canvas/ });
    expect(link.getAttribute('href')).toBe('/flows/flow-9/edit');
    expect(screen.getByRole('button', { name: 'View package' })).toBeTruthy();
  });

  it('surfaces an inspect refusal in plain language', async () => {
    stubTemplatesApi({
      inspect: () =>
        new Response(
          JSON.stringify({
            error: {
              code: 'plugin_missing',
              message: 'the template needs plugins this instance does not have',
              detail: ['tamtree-guardrails'],
            },
          }),
          { status: 422, headers: { 'Content-Type': 'application/json' } },
        ),
    });
    renderPage();

    fireEvent.click((await screen.findAllByRole('button', { name: 'Install' }))[0]!);

    expect(
      await screen.findByText(/the template needs plugins this instance does not have/),
    ).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Install as drafts' })?.hasAttribute('disabled')).toBe(
      true,
    );
  });

  it('imports from a URL through the source dialog', async () => {
    const fetchMock = stubTemplatesApi();
    renderPage();

    fireEvent.click(await screen.findByRole('button', { name: 'Import from file or URL' }));
    fireEvent.change(screen.getByLabelText('Or import from a URL'), {
      target: { value: 'https://example.com/pack.zip' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Fetch' }));

    await waitFor(() => {
      const post = fetchMock.mock.calls.find(
        ([url, init]) =>
          String(url).endsWith('/api/templates/inspect') &&
          (init as RequestInit | undefined)?.method === 'POST',
      );
      expect(post).toBeTruthy();
      expect(JSON.parse(String((post![1] as RequestInit).body))).toEqual({
        url: 'https://example.com/pack.zip',
      });
    });
  });
});

describe('TemplatesPage install-time consent', () => {
  const REACHING = {
    ...INSPECTION,
    credentials: [],
    models: [],
    grants: {
      endpoints: [
        { host: 'api.acme.example', resources: ['custom.acme-send'], user_supplied: false },
        { host: '{param.host}', resources: ['custom.zeta-send'], user_supplied: true },
      ],
      credentials: [{ type: 'api_key', resources: ['custom.acme-send'] }],
      adds: [{ kind: 'Node', name: 'custom.acme-send', version: 1 }],
      settings: [],
    },
  };

  async function openWizard() {
    renderPage();
    fireEvent.click((await screen.findAllByRole('button', { name: 'Install' }))[0]);
  }

  it('shows where the package will send data before it can be installed', async () => {
    stubTemplatesApi({
      inspect: () =>
        new Response(JSON.stringify(REACHING), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
    });
    await openWizard();

    expect(await screen.findByText(/Send data to api\.acme\.example/)).toBeInTheDocument();
    // A host the installer supplies is shown *and* flagged — "somewhere you
    // type in later" is a trust fact, not an unknown to hide.
    expect(screen.getByText(/an address you supply during setup/)).toBeInTheDocument();
    expect(screen.getByText(/Use your api_key credential/)).toBeInTheDocument();
  });

  it('keeps install disabled until the grants are acknowledged, then sends the flag', async () => {
    const fetchMock = stubTemplatesApi({
      inspect: () =>
        new Response(JSON.stringify(REACHING), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
    });
    await openWizard();
    await screen.findByText(/Send data to api\.acme\.example/);

    const install = screen.getByRole('button', { name: 'Install as drafts' });
    expect(install).toBeDisabled();

    fireEvent.click(screen.getByRole('checkbox', { name: /I understand what this package can do/ }));
    expect(install).toBeEnabled();

    fireEvent.click(install);
    await waitFor(() => {
      const call = fetchMock.mock.calls.find(
        ([url, init]) =>
          String(url).endsWith('/api/templates/import') && (init as RequestInit)?.method === 'POST',
      );
      expect(call).toBeDefined();
      expect(JSON.parse(String((call![1] as RequestInit).body))).toMatchObject({
        acknowledged_grants: true,
      });
    });
  });

  it('adds no confirmation step to a package that reaches nothing', async () => {
    stubTemplatesApi({
      inspect: () =>
        new Response(
          JSON.stringify({
            ...INSPECTION,
            credentials: [],
            models: [],
            grants: { endpoints: [], credentials: [], adds: [], settings: [] },
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        ),
    });
    await openWizard();

    // Wait for the wizard's own report content, not the catalog card behind
    // it — the card's title is "Support crew" too, and would resolve this
    // `findByText` before the inspect query does.
    await screen.findByText('Flow: Support crew');
    expect(screen.queryByRole('checkbox', { name: /I understand/ })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Install as drafts' })).toBeEnabled();
  });
});

/** The Installed tab: imports are a view of the page, not a block above the catalog. */
async function openInstalledTab() {
  const tab = await screen.findByRole('tab', { name: /^Installed/ });
  fireEvent.mouseDown(tab, { button: 0 });
  fireEvent.click(tab);
}

describe('TemplatesPage installed packages', () => {
  it('keeps the install history out of the catalog view', async () => {
    stubTemplatesApi({ installs: () => new Response(JSON.stringify(INSTALLS), { status: 200 }) });
    renderPage();

    await screen.findByText('Support crew'); // wait for the page to settle
    expect(screen.queryByText('Gallery')).not.toBeInTheDocument();
    expect(screen.queryByText('Ada Lovelace')).not.toBeInTheDocument();
  });

  it('says so when the workspace has no installs', async () => {
    stubTemplatesApi();
    renderPage();

    await screen.findByText('Support crew');
    await openInstalledTab();
    expect(await screen.findByText('Nothing installed yet.')).toBeTruthy();
  });

  it('shows an error line rather than reading a failed fetch as "no installs"', async () => {
    stubTemplatesApi({
      installs: () => new Response('boom', { status: 500 }),
    });
    renderPage();

    await screen.findByText('Support crew');
    await openInstalledTab();
    expect(await screen.findByText('Couldn’t load your installed packages.')).toBeTruthy();
  });

  it('lists installs with their source badge, importer and resource count', async () => {
    stubTemplatesApi({ installs: () => new Response(JSON.stringify(INSTALLS), { status: 200 }) });
    renderPage();

    await screen.findByText('Support crew');
    await openInstalledTab();
    expect(await screen.findByText('Gallery')).toBeTruthy();
    expect(screen.getByText('Ada Lovelace')).toBeTruthy();
    expect(screen.getByText('2 resources')).toBeTruthy();
  });

  it('counts distinct packages in the stat tile, not import events', async () => {
    const one = INSTALLS.items[0]!;
    stubTemplatesApi({
      installs: () =>
        new Response(
          JSON.stringify({ items: [one, { ...one, id: 'again' }, { ...one, id: 'thrice' }] }),
          { status: 200 },
        ),
    });
    renderPage();

    await screen.findByText('Support crew');
    expect(await screen.findByText('Different packages, from 3 imports')).toBeTruthy();
  });

  it('expands a row into its resources, linking live ones and tombstoning deleted ones', async () => {
    stubTemplatesApi({
      installs: () => new Response(JSON.stringify(INSTALLS), { status: 200 }),
      installDetail: () => new Response(JSON.stringify(INSTALL_DETAIL), { status: 200 }),
    });
    renderPage();

    await screen.findByText('Support crew');
    await openInstalledTab();
    const row = await screen.findByRole('button', { expanded: false, name: /Gallery/ });
    fireEvent.click(row);

    const installedSection = row.closest('ul')!;
    const flowLink = await within(installedSection).findByRole('link', { name: 'Support crew' });
    expect(flowLink.getAttribute('href')).toBe('/flows/flow-9/edit');

    const deleted = within(installedSection).getByText('escalation-basics');
    expect(deleted.className).toContain('line-through');
    expect(screen.getByText('deleted')).toBeTruthy();
  });

  it('lands on the new install, pre-expanded, from the wizard’s "View package" action', async () => {
    // the list starts empty; a successful import is what "populates" it, the
    // same way the real API would once the wizard's invalidate() refires it
    let hasInstalled = false;
    stubTemplatesApi({
      installs: () =>
        new Response(JSON.stringify(hasInstalled ? INSTALLS : { items: [] }), { status: 200 }),
      installDetail: () => new Response(JSON.stringify(INSTALL_DETAIL), { status: 200 }),
      import: () => {
        hasInstalled = true;
        return new Response(JSON.stringify(IMPORT_RESULT), { status: 201 });
      },
    });
    renderPage();

    fireEvent.click((await screen.findAllByRole('button', { name: 'Install' }))[0]!);
    await screen.findByText('Flow: Support crew');
    fireEvent.change(screen.getByLabelText(/support_inbox/), {
      target: { value: 'cred-slack' },
    });
    fireEvent.change(screen.getByLabelText(/chat_default/), { target: { value: 'prof-1' } });
    fireEvent.click(screen.getByRole('button', { name: 'Install as drafts' }));
    await screen.findByText('Template installed');

    fireEvent.click(screen.getByRole('button', { name: 'View package' }));

    // the wizard is gone, the Installed tab is open and the install is expanded
    expect(screen.queryByText('Template installed')).not.toBeInTheDocument();
    expect(await screen.findByRole('link', { name: 'Support crew' })).toBeTruthy();
    expect(screen.getByRole('tab', { name: /^Installed/ })).toHaveAttribute('aria-selected', 'true');
  });
});

/* The workspace tier. The tab and its count came with; what is
   new here is that an entry in it is installable (its package is in the object
   store, not in `examples/templates/`), that `Manage` reaches exactly its
   publisher and admins, and that an empty tab says where to publish rather
   than offering to clear filters that are not set. */

const WORKSPACE_ENTRY = entry({
  id: 'workspace/front-line-support',
  name: 'front-line-support',
  title: 'Front-line support',
  description: 'Published from this workspace.',
  trust: 'workspace',
  package_url: 'front-line-support',
  published_by: 'user-me',
  template_id: 'tpl-1',
});

const ME = { id: 'user-me', email: 'me@example.com', name: 'Me', workspace_id: 'ws-1', workspace_name: 'Acme', role: 'editor' };

function stubWorkspaceTier({
  items = [entry(), WORKSPACE_ENTRY],
  me = ME,
  unpublish,
}: {
  items?: CatalogEntry[];
  me?: Record<string, unknown>;
  unpublish?: () => Response;
} = {}) {
  const json = (body: unknown, status = 200) =>
    new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
  const fetchMock = vi.fn().mockImplementation((input: RequestInfo | URL, init?: RequestInit) => {
    const path = String(input).split('?')[0];
    if (path.endsWith('/api/auth/me')) return Promise.resolve(json(withPermissions(me)));
    if (path.endsWith('/api/templates/catalog')) return Promise.resolve(json({ items }));
    if (/\/api\/templates\/workspace\/[^/]+$/.test(path) && init?.method === 'DELETE')
      return Promise.resolve(unpublish ? unpublish() : json({ ...WORKSPACE_ENTRY, id: 'tpl-1' }));
    if (path.endsWith('/api/templates/inspect') && init?.method === 'POST')
      return Promise.resolve(json(INSPECTION));
    return Promise.resolve(json({ items: [] }));
  });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

/** Radix's `TabsTrigger` switches on `mousedown`, not on `click` — a plain
 *  `fireEvent.click` leaves the Official tab selected and the assertions
 *  looking at the wrong grid. */
async function openWorkspaceTab() {
  fireEvent.mouseDown(await screen.findByRole('tab', { name: /your workspace/i }));
}

describe('TemplatesPage workspace tier', () => {
  it('installs a workspace entry through its published slug, not the gallery', async () => {
    const fetchMock = stubWorkspaceTier();
    renderPage();
    await openWorkspaceTab();

    fireEvent.click(await screen.findByRole('button', { name: 'Install' }));

    await waitFor(() => {
      const call = fetchMock.mock.calls.find(
        ([input, init]) =>
          String(input).endsWith('/api/templates/inspect') &&
          (init as RequestInit | undefined)?.method === 'POST',
      );
      expect(call).toBeTruthy();
      const body = JSON.parse(String((call![1] as RequestInit).body)) as Record<string, unknown>;
      expect(body.workspace).toBe('front-line-support');
      expect(body.gallery).toBeUndefined();
    });
  });

  it('offers Manage to the publisher, and unpublish says installed copies are unaffected', async () => {
    const fetchMock = stubWorkspaceTier();
    renderPage();
    await openWorkspaceTab();

    fireEvent.click(await screen.findByRole('button', { name: 'Manage' }));

    await screen.findByText('Unpublish Front-line support?');
    expect(screen.getByText('Anything already installed from it keeps working.')).toBeTruthy();
    expect(screen.getByText(/An install is a copy, not a link/)).toBeTruthy();
    // v1 is unpublish-only: no bump-version control, not even a disabled one.
    expect(screen.queryByText(/bump version/i)).toBeNull();

    fireEvent.click(screen.getByRole('button', { name: 'Unpublish' }));
    await waitFor(() => {
      const call = fetchMock.mock.calls.find(
        ([, init]) => (init as RequestInit | undefined)?.method === 'DELETE',
      );
      expect(String(call?.[0])).toContain('/api/templates/workspace/tpl-1');
    });
  });

  it('hides Manage from an editor who did not publish it', async () => {
    stubWorkspaceTier({ me: { ...ME, id: 'user-someone-else' } });
    renderPage();
    await openWorkspaceTab();

    await screen.findByText('Front-line support');
    expect(screen.queryByRole('button', { name: 'Manage' })).toBeNull();
  });

  it('offers Manage to an admin who did not publish it', async () => {
    stubWorkspaceTier({ me: { ...ME, id: 'user-someone-else', role: 'admin' } });
    renderPage();
    await openWorkspaceTab();

    expect(await screen.findByRole('button', { name: 'Manage' })).toBeTruthy();
  });

  /* Sharpened this one. It used to lean on the page opening on the bundled
     tab, so "no Manage anywhere" and "no Manage on a bundled card" were the
     same assertion; the All tab puts both tiers on screen at once and pulls
     them apart. The bundled card is the claim — and an owner is the hardest
     case, since role alone would be enough to offer Manage if `trust` were not
     also checked. */
  it('never offers Manage on the bundled tier, even beside a workspace card', async () => {
    stubWorkspaceTier({ me: { ...ME, role: 'owner' } });
    renderPage();

    const bundled = (await screen.findByText('Support crew')).closest<HTMLElement>('div.group')!;
    const published = screen.getByText('Front-line support').closest<HTMLElement>('div.group')!;
    expect(within(bundled).queryByRole('button', { name: 'Manage' })).toBeNull();
    expect(within(published).getByRole('button', { name: 'Manage' })).toBeTruthy();
  });

  /* A later change moved this state. The page disables a structurally empty tab and gives
     it a one-line reason, so the "go and publish one" sentence now sits under
     the tab strip rather than inside a panel nobody can open. The information
     is the same; what changed is that it is readable without first clicking a
     tab that has nothing behind it. */
  it('disables an empty workspace tab and says where to publish instead', async () => {
    stubWorkspaceTier({ items: [entry()] });
    renderPage();

    await screen.findByText('Support crew');
    expect(await screen.findByRole('tab', { name: /your workspace/i })).toHaveProperty(
      'disabled',
      true,
    );
    expect(
      screen.getByText(/Nobody here has published a template yet/),
    ).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Clear filters' })).toBeNull();
  });
});

/* The federated tiers. What is new here is that the tab strip is
   the five tabs with live counts, that every degraded state is a
   value the page switches on rather than something it infers from an empty
   list, and that a vendor or community entry installs by its index id with the
   server checking the digest — never by URL. */

const VENDOR_ENTRY = entry({
  id: 'acme/invoice-chaser',
  name: 'invoice-chaser',
  title: 'Invoice chaser',
  description: 'Finds overdue invoices.',
  category: 'finance',
  integrations: ['stripe'],
  trust: 'vendor',
  author: { name: 'Acme Automations', url: 'https://acme.com', verified_domain: 'acme.com' },
  package_url: 'https://registry.tamtree.dev/p/acme/invoice-chaser/1.2.0.zip',
  stats: {
    downloads: 4210,
    downloads_90d: 890,
    votes: 63,
    vote_score: 0.87,
    measured_at: new Date(Date.now() - 2 * 3600_000).toISOString(),
  },
  published_at: '2026-03-02T00:00:00Z',
});

const COMMUNITY_ENTRY = entry({
  id: 'jan/tiny-helper',
  name: 'tiny-helper',
  title: 'Tiny helper',
  description: 'A small thing someone published.',
  trust: 'community',
  author: { name: 'Jan', url: null, verified_domain: null },
  package_url: 'https://registry.tamtree.dev/p/jan/tiny-helper/0.1.0.zip',
  stats: { downloads: 3, downloads_90d: 3, votes: 0, vote_score: 0, measured_at: null },
  published_at: '2020-01-01T00:00:00Z',
});

const FEDERATION_ON = {
  enabled: true,
  state: 'ok' as const,
  age_seconds: null,
  generated_at: '2026-09-16T09:00:00Z',
};

const FEDERATION_OFF = {
  enabled: false,
  state: 'disabled' as const,
  age_seconds: null,
  generated_at: null,
};

function stubFederated({
  items = [entry(), VENDOR_ENTRY, COMMUNITY_ENTRY],
  federation = FEDERATION_ON,
  me = { ...ME, role: 'admin' },
}: {
  items?: CatalogEntry[];
  federation?: Record<string, unknown>;
  me?: Record<string, unknown>;
} = {}) {
  const json = (body: unknown, status = 200) =>
    new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
  const fetchMock = vi.fn().mockImplementation((input: RequestInfo | URL, init?: RequestInit) => {
    const path = String(input).split('?')[0];
    if (path.endsWith('/api/auth/me')) return Promise.resolve(json(withPermissions(me)));
    if (path.endsWith('/api/templates/catalog'))
      return Promise.resolve(json({ items, federation }));
    if (path.endsWith('/api/templates/inspect') && init?.method === 'POST')
      return Promise.resolve(json(INSPECTION));
    return Promise.resolve(json({ items: [] }));
  });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

async function openTab(name: RegExp) {
  fireEvent.mouseDown(await screen.findByRole('tab', { name }));
}

describe('TemplatesPage federated tiers', () => {
  it('renders the five tabs in order, with counts live against the search', async () => {
    stubFederated();
    renderPage();
    await screen.findByText('Invoice chaser');

    const tabs = screen.getAllByRole('tab').map((tab) => tab.textContent);
    expect(tabs).toEqual([
      'All 3',
      'By Tamtree 1',
      'From your workspace 0',
      'Verified vendors 1',
      'Community 1',
      'Installed 0',
    ]);

    // The counts move with the query — a zero tab is visibly zero rather than
    // a dead end, which is the whole point of counting after the filter.
    fireEvent.change(screen.getByLabelText('Search templates'), { target: { value: 'invoice' } });
    await waitFor(() =>
      expect(screen.getAllByRole('tab').map((tab) => tab.textContent)).toEqual([
        'All 1',
        'By Tamtree 0',
        'From your workspace 0',
        'Verified vendors 1',
        'Community 0',
        'Installed 0',
      ]),
    );
  });

  it('finds an entry by its publisher, not just its title', async () => {
    stubFederated();
    renderPage();
    await screen.findByText('Invoice chaser');

    fireEvent.change(screen.getByLabelText('Search templates'), { target: { value: 'acme' } });
    await waitFor(() => expect(screen.queryByText('Tiny helper')).not.toBeInTheDocument());
    expect(screen.getByText('Invoice chaser')).toBeTruthy();
  });

  it('shows downloads with their age, and suppresses a number under 50', async () => {
    stubFederated();
    renderPage();
    await screen.findByText('Invoice chaser');

    // The label is "Downloads", never "installs" or "used by".
    expect(screen.getByText(/Acme Automations · 4,210 downloads/)).toBeTruthy();
    expect(screen.getByText('(as of 2 hours ago)')).toBeTruthy();
    // 3 downloads is noise. Published in 2020, so not "New" either — the line
    // carries the publisher alone rather than inviting a comparison.
    expect(screen.getByText('Jan')).toBeTruthy();
    expect(screen.queryByText(/3 downloads/)).toBeNull();
    expect(screen.queryByText(/installs|used by/i)).toBeNull();
  });

  it('installs a vendor entry by its index id — never by its package URL', async () => {
    const fetchMock = stubFederated();
    renderPage();
    await openTab(/Verified vendors/);

    fireEvent.click(await screen.findByRole('button', { name: 'Install' }));

    await waitFor(() => {
      const call = fetchMock.mock.calls.find(
        ([input, init]) =>
          String(input).endsWith('/api/templates/inspect') &&
          (init as RequestInit | undefined)?.method === 'POST',
      );
      expect(call).toBeTruthy();
      const body = JSON.parse(String((call![1] as RequestInit).body)) as Record<string, unknown>;
      // The id is what lets the server resolve the entry in the index it
      // verified itself and check the bytes against that index's digest. A
      // URL would be an unattested fetch wearing a catalog badge.
      expect(body.registry).toBe('acme/invoice-chaser');
      expect(body.url).toBeUndefined();
      expect(body.gallery).toBeUndefined();
    });
  });

  it('tells an admin how to turn federation on, and disables both tabs meanwhile', async () => {
    stubFederated({ items: [entry()], federation: FEDERATION_OFF });
    renderPage();
    await screen.findByText('Support crew');

    expect(screen.getByRole('tab', { name: /Verified vendors/ })).toHaveProperty('disabled', true);
    expect(screen.getByRole('tab', { name: /Community/ })).toHaveProperty('disabled', true);
    expect(
      screen.getByText(/Turn on the community catalog in Settings to browse templates/),
    ).toBeTruthy();
    expect(screen.getByRole('link', { name: 'Open Settings' }).getAttribute('href')).toBe(
      '/settings/catalog',
    );
  });

  it('tells a non-admin who to ask, and offers them no link', async () => {
    stubFederated({
      items: [entry()],
      federation: FEDERATION_OFF,
      me: { ...ME, role: 'editor' },
    });
    renderPage();
    await screen.findByText('Support crew');

    expect(
      screen.getByText(/Ask an owner or admin to turn on the community catalog in Settings/),
    ).toBeTruthy();
    expect(screen.queryByRole('link', { name: 'Open Settings' })).toBeNull();
  });

  it('keeps the local tiers working when the registry is unreachable', async () => {
    stubFederated({
      items: [entry()],
      federation: { enabled: true, state: 'unreachable', age_seconds: null, generated_at: null },
    });
    renderPage();

    // Inline, never a full-page error: the bundled wall is still right there.
    expect(await screen.findByText('Support crew')).toBeTruthy();
    expect(screen.getByText('Can’t reach the community catalog right now.')).toBeTruthy();
    expect(screen.getByText('Showing the templates on this instance.')).toBeTruthy();
  });

  it('says a failed signature showed nothing and installed nothing', async () => {
    stubFederated({
      items: [entry()],
      federation: { enabled: true, state: 'unverified', age_seconds: null, generated_at: null },
    });
    renderPage();

    await screen.findByText('Support crew');
    expect(
      screen.getByText(/didn’t pass its signature check, so we’re not showing it/),
    ).toBeTruthy();
    // The sentence a reader needs second, and needs to be true: the spec forbids
    // falling back to unverified content, so no entry from that index rendered.
    expect(screen.getByText('Nothing was installed.')).toBeTruthy();
    expect(screen.queryByText('Invoice chaser')).toBeNull();
  });

  it('stamps the tab strip with the cache’s age when the index is stale', async () => {
    stubFederated({
      federation: {
        enabled: true,
        state: 'stale',
        age_seconds: 2 * 86_400,
        generated_at: '2026-09-14T09:00:00Z',
      },
    });
    renderPage();

    await screen.findByText('Invoice chaser');
    expect(screen.getByText('Community catalog as of 2 days ago')).toBeTruthy();
  });

  it('offers "Search all tiers" from a tier that matched nothing, keeping the query', async () => {
    stubFederated();
    renderPage();
    await openTab(/Verified vendors/);
    await screen.findByText('Invoice chaser');

    fireEvent.change(screen.getByLabelText('Search templates'), { target: { value: 'tiny' } });
    expect(await screen.findByText('No templates match “tiny” in Verified vendors.')).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: 'Search all tiers' }));
    // Same query, different tab — the answer to "is it anywhere?".
    expect(await screen.findByText('Tiny helper')).toBeTruthy();
    expect(screen.getByLabelText('Search templates')).toHaveProperty('value', 'tiny');
  });

  it('offers only integrations some entry actually carries', async () => {
    stubFederated();
    renderPage();
    await screen.findByText('Invoice chaser');

    // Integration is a third dimension, so it waits behind `+ Filter`.
    fireEvent.pointerDown(screen.getByRole('button', { name: /^\+ Filter/ }), {
      button: 0,
      pointerType: 'mouse',
    });
    fireEvent.click(await screen.findByRole('menuitem', { name: 'Integration' }));
    fireEvent.pointerDown(screen.getByRole('button', { name: 'Integration' }), {
      button: 0,
      pointerType: 'mouse',
    });

    const options = (await screen.findAllByRole('menuitem')).map((item) => item.textContent);
    expect(options).toEqual(['Any integration', 'slack', 'stripe']);
    // Lists many more; the ones nothing declares stay out of the rail
    // rather than sitting there as selectable dead ends.
    expect(options).not.toContain('gmail');
  });
});

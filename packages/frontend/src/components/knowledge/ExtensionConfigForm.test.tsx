import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, describe, expect, it, vi } from 'vitest';

import type { Credential } from '../../lib/api/credentials';
import type {
  Extension,
  ExtensionManifest,
  OptionsResult,
  ProbeResult,
} from '../../lib/api/extensions';
import type { ParamField } from '../../editor/types';
import { ExtensionConfigForm, type ExtensionConfigValue } from './ExtensionConfigForm';
import { LOAD_OPTIONS_METHODS } from '../fields/param-fields';
import acmeTickets from '../__fixtures__/acme-tickets.extension.json';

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

function extension(overrides: Partial<ExtensionManifest> = {}): Extension {
  return {
    name: 'acmevector',
    family: 'vector_stores',
    tier: overrides.tier ?? 'code',
    manifest: manifest(overrides),
    declared: true,
    capabilities: null,
    plugin: 'tamtree-acme',
    enabled: true,
  };
}

interface FormOptions {
  credentials?: Credential[];
  value?: ExtensionConfigValue;
  /** A partial `ProbeResult` — the server always sends every key, but a test
   *  naming only the ones it cares about reads better. */
  probe?: Partial<ProbeResult> & { ok: boolean; detail: string };
  /** What `POST .../options/{param}` returns. */
  options?: OptionsResult;
  /** Make that endpoint fail, with this message. */
  optionsFail?: string;
}

function form(ext: Extension, options: FormOptions = {}) {
  const json = (body: unknown, status = 200) =>
    Promise.resolve(
      new Response(JSON.stringify(body), {
        status,
        headers: { 'Content-Type': 'application/json' },
      }),
    );
  const fetchMock = vi.fn().mockImplementation((input: RequestInfo | URL) => {
    const url = String(input);
    if (url.includes('/probe')) {
      return json(options.probe ?? { ok: true, detail: 'connected', capabilities: null });
    }
    if (url.includes('/options/')) {
      if (options.optionsFail) {
        return json(
          { error: { code: 'validation_error', message: options.optionsFail } },
          422,
        );
      }
      return json(options.options ?? { options: [], skipped: 0, truncated: false });
    }
    if (url.endsWith('/api/credentials')) return json({ items: options.credentials ?? [] });
    return json({ items: [] });
  });
  vi.stubGlobal('fetch', fetchMock);

  const onChange = vi.fn();
  const value = options.value ?? { config: {}, credentials: {} };
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const tree = (next: ExtensionConfigValue) => (
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <ExtensionConfigForm extension={ext} value={next} onChange={onChange} />
      </MemoryRouter>
    </QueryClientProvider>
  );
  const result = render(tree(value));
  return {
    ...result,
    onChange,
    fetchMock,
    /** Re-render with new form values — what the parent does on every edit, and
     *  what a `load_options` query has to react to. */
    rerender: (next: ExtensionConfigValue) => result.rerender(tree(next)),
  };
}

afterEach(() => {
  vi.unstubAllGlobals();
  for (const key of Object.keys(LOAD_OPTIONS_METHODS)) delete LOAD_OPTIONS_METHODS[key];
});

const FIELDS: Record<string, ParamField> = {
  string: { name: 'endpoint', label: 'Endpoint', type: 'string' },
  secret: { name: 'api_key', label: 'API key', type: 'string' },
  number: { name: 'timeout', label: 'Timeout', type: 'number', default: 30 },
  boolean: { name: 'tls', label: 'Use TLS', type: 'boolean', default: true },
  options: {
    name: 'mode',
    label: 'Mode',
    type: 'options',
    options: [
      { value: 'fast', label: 'Fast' },
      { value: 'exact', label: 'Exact' },
    ],
  },
  multi: {
    name: 'regions',
    label: 'Regions',
    type: 'multi_options',
    options: [{ value: 'eu', label: 'EU' }],
  },
  json: { name: 'headers', label: 'Headers', type: 'json' },
};

describe('ExtensionConfigForm', () => {
  it('renders a control for every ParamField type the manifest declares', () => {
    form(extension({ params: Object.values(FIELDS) }));
    expect(screen.getByLabelText('Endpoint')).toBeInTheDocument();
    expect(screen.getByLabelText('Timeout')).toHaveAttribute('type', 'number');
    expect(screen.getByLabelText('Use TLS')).toBeInTheDocument();
    expect(screen.getByLabelText('Mode')).toBeInTheDocument();
    expect(screen.getByLabelText('EU')).toBeInTheDocument();  // multi_options checkbox
    expect(screen.getByText('Headers')).toBeInTheDocument();
  });

  it('masks a secret-shaped field', () => {
    form(extension({ params: [FIELDS.secret] }));
    expect(screen.getByLabelText('API key')).toHaveAttribute('type', 'password');
  });

  it('honours display_options.show', () => {
    const params: ParamField[] = [
      FIELDS.options,
      {
        name: 'ef_search',
        label: 'ef_search',
        type: 'number',
        display_options: { show: { mode: ['exact'] } },
      },
    ];
    const hidden = form(extension({ params }));
    expect(screen.queryByLabelText('ef_search')).not.toBeInTheDocument();
    hidden.unmount();

    form(extension({ params }), { value: { config: { mode: 'exact' }, credentials: {} } });
    expect(screen.getByLabelText('ef_search')).toBeInTheDocument();
  });

  it('resolves a load_options_method through the shared registry', async () => {
    LOAD_OPTIONS_METHODS.listIndexes = () =>
      Promise.resolve([{ value: 'prod', label: 'prod-index' }]);
    form(
      extension({
        params: [{ name: 'index', label: 'Index', type: 'options', load_options_method: 'listIndexes' }],
      }),
    );
    // Radix keeps the list unmounted until opened; the trigger dropping its
    // "Loading choices…" placeholder is what says the fetch resolved.
    await waitFor(() =>
      expect(screen.queryByText(/loading choices/i)).not.toBeInTheDocument(),
    );
  });

  // -- Dynamic options as a spec ------------------------------------

  const DROPDOWN: ParamField = {
    name: 'project',
    label: 'Project',
    type: 'options',
    load_options: {
      operation: { url: 'https://api.acme.example/projects' },
      value_key: 'key',
      label_key: 'title',
    },
  };

  it('resolves load_options through the server, not a compiled-in loader', async () => {
    const { fetchMock } = form(extension({ params: [DROPDOWN] }), {
      options: { options: [{ value: 'SUP', label: 'Support' }], skipped: 0, truncated: false },
    });
    await waitFor(() =>
      expect(screen.queryByText(/loading choices/i)).not.toBeInTheDocument(),
    );
    const call = fetchMock.mock.calls.find((c) => String(c[0]).includes('/options/'));
    expect(call?.[0]).toBe('/api/extensions/vector_stores/acmevector/options/project');
  });

  it('prefers static options over a spec, and a spec over the registry', async () => {
    // The precedence, asserted in one place because it is the rule most
    // likely to be "simplified" later by someone who sees three sources.
    LOAD_OPTIONS_METHODS.listProjects = () =>
      Promise.resolve([{ value: 'registry', label: 'From registry' }]);
    const both: ParamField = {
      ...DROPDOWN,
      options: [{ value: 'static', label: 'From static' }],
      load_options_method: 'listProjects',
    };
    const { fetchMock, unmount } = form(extension({ params: [both] }));
    // Static wins outright: no server call, no registry call.
    expect(fetchMock.mock.calls.find((c) => String(c[0]).includes('/options/'))).toBeUndefined();
    unmount();

    const specWins = form(
      extension({ params: [{ ...DROPDOWN, load_options_method: 'listProjects' }] }),
      { options: { options: [{ value: 'spec', label: 'From spec' }], skipped: 0, truncated: false } },
    );
    await waitFor(() =>
      expect(
        specWins.fetchMock.mock.calls.find((c) => String(c[0]).includes('/options/')),
      ).toBeDefined(),
    );
  });

  it('re-fetches when a param the operation references changes', async () => {
    const dependent: ParamField = {
      name: 'board',
      label: 'Board',
      type: 'options',
      load_options: {
        operation: { url: 'https://api.acme.example/{param.project}/boards' },
        value_key: 'key',
        label_key: 'title',
      },
    };
    const { fetchMock, rerender } = form(
      extension({ params: [FIELDS.string, dependent] }),
      { value: { config: { project: 'SUP' }, credentials: {} } },
    );
    const optionCalls = () =>
      fetchMock.mock.calls.filter((c) => String(c[0]).includes('/options/')).length;
    await waitFor(() => expect(optionCalls()).toBe(1));

    // An unrelated field changing must not re-hit the vendor's API...
    rerender({ config: { project: 'SUP', endpoint: 'https://x' }, credentials: {} });
    await waitFor(() => expect(optionCalls()).toBe(1));
    // ...but the one the operation names must.
    rerender({ config: { project: 'OPS', endpoint: 'https://x' }, credentials: {} });
    await waitFor(() => expect(optionCalls()).toBe(2));
  });

  it('shows a failed options fetch as an error, never as an empty dropdown', async () => {
    // An empty list reads as "the vendor has none" and sends the author looking
    // in entirely the wrong place.
    form(extension({ params: [DROPDOWN] }), { optionsFail: 'credential expired' });
    await waitFor(() => expect(screen.getByRole('alert')).toBeInTheDocument());
    expect(screen.getByText(/could not load choices/i)).toBeInTheDocument();
  });

  it('reports records the vendor returned without the declared keys', async () => {
    form(extension({ params: [DROPDOWN] }), {
      options: { options: [{ value: 'SUP', label: 'Support' }], skipped: 2, truncated: false },
    });
    await waitFor(() =>
      expect(screen.getByText(/2 results skipped — no key\/title/i)).toBeInTheDocument(),
    );
  });

  it('renders a credential slot per manifest requirement', async () => {
    form(extension({ credentials: [{ type: 'api_key' }] }), {
      credentials: [
        {
          id: 'cred-1',
          name: 'Acme prod',
          type: 'api_key',
          created_at: '2026-01-01T00:00:00Z',
          updated_at: '2026-01-01T00:00:00Z',
        } as Credential,
      ],
    });
    await waitFor(() => expect(screen.getAllByLabelText('api_key').length).toBeGreaterThan(0));
  });

  it('offers Test connection only when the manifest declares supports_probe', () => {
    const without = form(extension({ params: [FIELDS.string] }));
    expect(screen.queryByRole('button', { name: /test connection/i })).not.toBeInTheDocument();
    without.unmount();

    form(extension({ params: [FIELDS.string], supports_probe: true }));
    expect(screen.getByRole('button', { name: /test connection/i })).toBeInTheDocument();
  });

  it('probes with the candidate config before anything is saved', async () => {
    const { fetchMock } = form(extension({ params: [FIELDS.string], supports_probe: true }), {
      value: { config: { endpoint: 'https://acme.example' }, credentials: {} },
    });
    fireEvent.click(screen.getByRole('button', { name: /test connection/i }));
    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent(/connected/i));
    const probeCall = fetchMock.mock.calls.find((call) => String(call[0]).includes('/probe'));
    expect(probeCall?.[0]).toBe('/api/extensions/vector_stores/acmevector/probe');
    expect(JSON.parse(String((probeCall?.[1] as RequestInit).body))).toEqual({
      config: { endpoint: 'https://acme.example' },
      credential_id: null,
    });
  });

  it('reports a failed probe rather than a silent green tick', async () => {
    form(extension({ supports_probe: true }), {
      probe: { ok: false, detail: 'name or service not known' },
    });
    fireEvent.click(screen.getByRole('button', { name: /test connection/i }));
    await waitFor(() =>
      expect(screen.getByRole('status')).toHaveTextContent(/could not connect/i),
    );
  });

  it('labels the tier as provenance for both tiers', () => {
    const code = form(extension());
    expect(screen.getByText('Plugin')).toBeInTheDocument();
    code.unmount();

    form(extension({ tier: 'declarative' }));
    expect(screen.getByText('No-code')).toBeInTheDocument();
  });

  it('reports edits up without holding its own copy of the config', () => {
    const { onChange } = form(extension({ params: [FIELDS.string] }));
    fireEvent.change(screen.getByLabelText('Endpoint'), {
      target: { value: 'https://acme.example' },
    });
    expect(onChange).toHaveBeenCalledWith({
      config: { endpoint: 'https://acme.example' },
      credentials: {},
    });
  });

  // The visible payoff, against the shipped declarative reference.
  //
  // `acme-tickets` is a YAML file in examples/packages with no Python and no
  // frontend code of its own. Its add-source form renders here purely from the
  // manifest the server materializes, which is the whole claim of the
  // declarative tier: a third party ships a source and the studio can configure
  // it without a release.
  //
  // The fixture is generated from that YAML, not hand-written;
  // `test_declarative_example_reference.py::test_the_frontend_fixture_matches_the_shipped_resource`
  // fails if the two drift. Regenerate it rather than editing it.
  describe('the shipped declarative reference', () => {
    it('renders its whole form with no source-specific code', () => {
      form(acmeTickets as unknown as Extension);
      expect(screen.getByLabelText('API host')).toBeInTheDocument();
      expect(screen.getByLabelText('Project key')).toBeInTheDocument();
      // Declared in YAML, bound at install — the picker, not a typed-in secret.
      expect(screen.getByText(/api_key/i)).toBeInTheDocument();
      expect(screen.getByText('No-code')).toBeInTheDocument();
    });

    it('carries its declared defaults into the config it reports up', () => {
      const { onChange } = form(acmeTickets as unknown as Extension);
      fireEvent.change(screen.getByLabelText('Project key'), { target: { value: 'OPS' } });
      expect(onChange).toHaveBeenCalledWith({
        config: { project: 'OPS' },
        credentials: {},
      });
    });

    it('offers a probe — the runtime is the prober for a declarative source', () => {
      // Punted on this and the assertion here recorded the punt. The declarative probe reverses
      // it: the shipped resource's manifest declares `supports_probe`, and the
      // button appears through the same manifest-driven path a code extension
      // uses. No declarative branch in this component.
      form(acmeTickets as unknown as Extension);
      expect(screen.getByRole('button', { name: /test connection/i })).toBeInTheDocument();
    });

    it('shows the records a declarative probe came back with', async () => {
      // "Connected." cannot tell an author whether `record_path` found the right
      // thing. The records can, which is the point of the declarative probe.
      form(acmeTickets as unknown as Extension, {
        probe: {
          ok: true,
          detail: '',
          capabilities: null,
          status: 200,
          record_count_on_page: 2,
          sample_records: [{ id: 1, subject: 'Printer on fire' }, { id: 2 }],
        },
      });
      fireEvent.click(screen.getByRole('button', { name: /test connection/i }));
      await waitFor(() =>
        expect(screen.getByText(/2 records on the first page/i)).toBeInTheDocument(),
      );
      expect(screen.getByText(/Printer on fire/)).toBeInTheDocument();
    });

    it('shows no record panel for a code-tier probe, which returns none', async () => {
      form(extension({ supports_probe: true }), {
        probe: { ok: true, detail: 'connected', capabilities: null },
      });
      fireEvent.click(screen.getByRole('button', { name: /test connection/i }));
      await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent(/connected/i));
      expect(screen.queryByText(/on the first page/i)).toBeNull();
    });
  });
});

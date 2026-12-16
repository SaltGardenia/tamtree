/**
 * The publish modal (the "done when" list).
 *
 * The cases are the five that task names: the strip list renders from the
 * preview, the derived pre-fills appear and are editable, the cover preview
 * reacts to a category change, a server refusal surfaces in the words the
 * server chose, and "Publish to the public catalog" is visibly disabled with
 * "Coming soon". Plus the one the plan does not name and the code does: an
 * untouched field is not sent back, because doing so would re-assert the
 * derivation as if a person had written it.
 */

import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { PublishTemplateModal } from './PublishTemplateModal';
import type { PublishPreview } from '../../lib/api/templates';

const PREVIEW: PublishPreview = {
  flow_id: 'flow-1',
  name: 'support-crew',
  slug: 'support-crew',
  version: '1.0.0',
  resources: [
    { kind: 'Flow', name: 'support-crew', display_name: 'Support crew' },
    { kind: 'Agent', name: 'support-agent', display_name: 'Support agent' },
  ],
  stripped: [
    {
      kind: 'credentials',
      detail: "The slack_api credential travels as an empty slot named 'slack-api'.",
    },
    {
      kind: 'knowledge',
      detail: "Knowledge base 'Product docs' travels as its settings only.",
    },
  ],
  catalog: {
    title: 'Support crew',
    category: 'uncategorised',
    summary: 'A crew that answers the front line.',
    integrations: ['slack'],
    primitives: ['crew'],
    tags: [],
    setup_minutes: 5,
  },
  shape: {
    kind: 'crew',
    nodes: [{ i: 0, k: 'agent', g: null }],
    edges: [],
    truncated: false,
  },
  published: null,
};

const PUBLISHED = {
  id: 'tpl-1',
  name: 'support-crew',
  slug: 'support-crew',
  version: '1.0.0',
  published_by: 'user-1',
  published_at: '2026-09-16T10:00:00Z',
  updated_at: '2026-09-16T10:00:00Z',
};

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });

/** `publishResponse` stands in for whatever `POST /api/templates/publish`
 *  answers — a created row, or one's refusals. */
function stubApi(
  publishResponse: Response = json(PUBLISHED, 201),
  preview: PublishPreview = PREVIEW,
) {
  const fetchMock = vi.fn().mockImplementation((input: RequestInfo | URL) => {
    const path = String(input).split('?')[0];
    if (path.endsWith('/publish-preview')) return Promise.resolve(json(preview));
    if (path.endsWith('/api/templates/publish')) return Promise.resolve(publishResponse);
    return Promise.resolve(json({ items: [] }));
  });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

afterEach(() => vi.unstubAllGlobals());

function renderModal(onClose = () => {}) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <PublishTemplateModal flowId="flow-1" onClose={onClose} />
    </QueryClientProvider>,
  );
}

/** The body the modal POSTed to `/api/templates/publish`. */
function publishBody(fetchMock: ReturnType<typeof vi.fn>): Record<string, unknown> {
  const call = fetchMock.mock.calls.find(
    ([input, init]) =>
      String(input).endsWith('/api/templates/publish') &&
      (init as RequestInit | undefined)?.method === 'POST',
  );
  expect(call).toBeTruthy();
  return JSON.parse(String((call![1] as RequestInit).body)) as Record<string, unknown>;
}

describe('PublishTemplateModal', () => {
  it('renders the strip list from the preview, grouped by what it is', async () => {
    stubApi();
    renderModal();

    await screen.findByText('What gets stripped');
    expect(screen.getByText('Credentials')).toBeTruthy();
    expect(screen.getByText('Knowledge bases')).toBeTruthy();
    // A flow with no triggers gets no trigger heading rather than an empty one.
    expect(screen.queryByText('Triggers')).toBeNull();
    expect(screen.getByText(/slack_api credential travels as an empty slot/)).toBeTruthy();
  });

  it('pre-fills the derived values and lets them be edited', async () => {
    const fetchMock = stubApi();
    renderModal();

    const title = (await screen.findByLabelText('Title')) as HTMLInputElement;
    expect(title.value).toBe('Support crew');
    const summary = screen.getByLabelText('Summary') as HTMLTextAreaElement;
    expect(summary.value).toBe('A crew that answers the front line.');

    fireEvent.change(title, { target: { value: 'Front-line support' } });
    expect((screen.getByLabelText('Title') as HTMLInputElement).value).toBe('Front-line support');

    fireEvent.click(screen.getByRole('button', { name: 'Publish to workspace' }));
    await waitFor(() => expect(publishBody(fetchMock).catalog).toBeTruthy());
    const catalog = publishBody(fetchMock).catalog as Record<string, unknown>;
    expect(catalog.title).toBe('Front-line support');
    // Untouched fields are not sent: the server's derivation still owns them.
    expect(catalog.summary).toBeUndefined();
    expect(catalog.category).toBeUndefined();
  });

  it('sends no catalog block at all when nothing was edited', async () => {
    const fetchMock = stubApi();
    renderModal();

    await screen.findByLabelText('Title');
    fireEvent.click(screen.getByRole('button', { name: 'Publish to workspace' }));
    await waitFor(() => expect(publishBody(fetchMock).flow_id).toBe('flow-1'));
    expect(publishBody(fetchMock).catalog).toBeUndefined();
  });

  it('recolours the live cover when the category changes', async () => {
    stubApi();
    const { container } = renderModal();

    await screen.findByLabelText('Title');
    const washBefore = container.querySelector('svg linearGradient stop')?.getAttribute('stop-color');
    expect(washBefore).toBeTruthy();

    // The Select is a listbox, not a native <select>: open it, then choose.
    fireEvent.click(screen.getByLabelText('Category'));
    fireEvent.click(await screen.findByRole('option', { name: 'Customer support' }));

    await waitFor(() => {
      const washAfter = container
        .querySelector('svg linearGradient stop')
        ?.getAttribute('stop-color');
      expect(washAfter).not.toBe(washBefore);
    });
  });

  it("shows the public-catalog option disabled, with 'Coming soon'", async () => {
    stubApi();
    renderModal();

    const checkbox = (await screen.findByLabelText(
      /Publish to the public catalog/,
    )) as HTMLInputElement;
    expect(checkbox.disabled).toBe(true);
    expect(screen.getByText('Coming soon')).toBeTruthy();
  });

  it("surfaces a refusal in the server's own words", async () => {
    stubApi(
      json(
        {
          error: {
            code: 'resource_exists',
            message: "another editor published 'support-crew'; ask them to unpublish it first",
          },
        },
        409,
      ),
    );
    renderModal();

    await screen.findByLabelText('Title');
    fireEvent.click(screen.getByRole('button', { name: 'Publish to workspace' }));

    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toBe(
      "another editor published 'support-crew'; ask them to unpublish it first",
    );
  });

  it('warns before the form is filled in when the name is already published', async () => {
    stubApi(json(PUBLISHED, 200), {
      ...PREVIEW,
      published: {
        id: 'tpl-1',
        name: 'support-crew',
        version: '1.0.0',
        published_by: 'user-1',
        published_at: '2026-09-16T10:00:00Z',
      },
    });
    renderModal();

    await screen.findByText('This name is already published');
    expect(screen.getByText(/an install is a copy, not a link/)).toBeTruthy();
  });

  it('reports the refusal when the flow itself cannot be prepared', async () => {
    const fetchMock = vi.fn().mockImplementation((input: RequestInfo | URL) => {
      if (String(input).endsWith('/publish-preview')) {
        return Promise.resolve(
          json(
            {
              error: {
                code: 'secret_material_found',
                message: 'agent "Leaky agent": instructions contain an AWS access key id',
              },
            },
            422,
          ),
        );
      }
      return Promise.resolve(json({ items: [] }));
    });
    vi.stubGlobal('fetch', fetchMock);
    renderModal();

    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain('AWS access key id');
    // The form never opened: there is nothing to publish.
    expect(screen.queryByLabelText('Title')).toBeNull();
  });

  it('confirms the publish and stops offering to do it again', async () => {
    stubApi();
    renderModal();

    await screen.findByLabelText('Title');
    fireEvent.click(screen.getByRole('button', { name: 'Publish to workspace' }));

    await screen.findByText('support-crew is published');
    expect(screen.queryByRole('button', { name: 'Publish to workspace' })).toBeNull();
    expect(screen.getByRole('button', { name: 'Done' })).toBeTruthy();
  });
});

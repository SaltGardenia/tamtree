import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { beforeAll, describe, expect, it, vi } from 'vitest';

// Radix Select scrolls the highlighted item into view on open; jsdom has no
// layout, so stub it (standard Radix-in-jsdom shim).
beforeAll(() => {
  window.HTMLElement.prototype.scrollIntoView = vi.fn();
});

/** Open the closed select via keyboard — pointer events need real layout.
 *  The trigger is disabled until the profile query resolves, so wait for it. */
async function openMenu() {
  const trigger = await screen.findByRole('combobox', { name: 'Model' });
  await waitFor(() => expect(trigger).toBeEnabled());
  fireEvent.keyDown(trigger, { key: 'ArrowDown' });
  return trigger;
}

import type { ModelCollection } from '../../lib/api/model-collections';
import type { ModelProfile } from '../../lib/api/models';
import { applySelection, ModelPickerControl } from './ModelPickerControl';

const profile = (name: string, overrides: Partial<ModelProfile> = {}): ModelProfile => ({
  id: `id-${name}`,
  name,
  provider: 'openai',
  model: 'gpt-4o-mini',
  params: {},
  is_default: false,
  has_credential: true,
  modality: 'chat',
  collection_ids: [],
  created_at: '2026-07-14T10:00:00',
  updated_at: '2026-07-14T10:00:00',
  ...overrides,
});

const PROFILES: ModelProfile[] = [
  profile('workspace-default', { is_default: true, model: 'gpt-4o-mini' }),
  profile('gpt-4o', { model: 'gpt-4o' }),
  profile('claude-sonnet', { provider: 'anthropic', model: 'claude-sonnet-5' }),
];

const collection = (
  slug: string,
  name: string,
  memberNames: string[],
  overrides: Partial<ModelCollection> = {},
): ModelCollection => ({
  id: `c-${slug}`,
  slug,
  name,
  description: '',
  builtin: null,
  modality: 'chat',
  members: memberNames.map((memberName, position) => ({
    profile_id: `id-${memberName}`,
    name: memberName,
    provider: 'openai',
    model: 'gpt-4o-mini',
    modality: 'chat',
    position,
  })),
  used_by_agents: 0,
  created_at: '2026-07-14T10:00:00',
  updated_at: '2026-07-14T10:00:00',
  ...overrides,
});

/** One usable collection, one empty one, and an embedding one the chat picker
 *  must never offer — the three states the fixed three-tier enum could not
 *  express. */
const COLLECTIONS: ModelCollection[] = [
  collection('fast', 'Fast', ['workspace-default']),
  collection('deep', 'Deep', []),
  collection('embedding', 'Embedding', ['workspace-default'], {
    builtin: 'embedding',
    modality: 'embedding',
  }),
];

interface SetupOptions {
  profileValue?: unknown;
  tierValue?: unknown;
  hasTier?: boolean;
  profiles?: ModelProfile[];
  collections?: ModelCollection[];
  failProfiles?: boolean;
}

function setup(options: SetupOptions = {}) {
  const onChange = vi.fn();
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const json = (body: unknown, status = 200) =>
    Promise.resolve(
      new Response(JSON.stringify(body), {
        status,
        headers: { 'Content-Type': 'application/json' },
      }),
    );
  vi.stubGlobal(
    'fetch',
    vi.fn().mockImplementation((input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith('/api/models')) {
        if (options.failProfiles) return json({ error: 'boom' }, 500);
        return json({ items: options.profiles ?? PROFILES });
      }
      if (url.endsWith('/api/model-collections'))
        return json({ items: options.collections ?? COLLECTIONS });
      return json({ items: [] });
    }),
  );
  const result = render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <ModelPickerControl
          profileValue={options.profileValue ?? ''}
          tierValue={options.tierValue ?? ''}
          hasTier={options.hasTier ?? true}
          onChange={onChange}
        />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return { ...result, onChange };
}

describe('ModelPickerControl rendering', () => {
  it('shows Workspace default when both params are blank', async () => {
    setup();
    const trigger = await screen.findByRole('combobox', { name: 'Model' });
    expect(trigger).toHaveTextContent('Workspace default');
  });

  it('shows the collection name once the list lands, and its slug until then', async () => {
    setup({ tierValue: 'fast' });
    const trigger = await screen.findByRole('combobox', { name: 'Model' });
    // Never blank: a Select whose value matches no item draws an empty trigger,
    // so the raw slug stands in while the collections are still loading.
    expect(trigger).toHaveTextContent('fast');
    await waitFor(() => expect(trigger).toHaveTextContent('Fast'));
  });

  it('keeps a slug the workspace no longer holds, and says it is gone', async () => {
    setup({ tierValue: 'retired' });
    const trigger = await screen.findByRole('combobox', { name: 'Model' });
    expect(trigger).toHaveTextContent('retired');
    await openMenu();
    expect(
      await screen.findByText(/collection no longer exists — uses the workspace default/i),
    ).toBeInTheDocument();
  });

  it('shows the profile name when model_profile pins a known profile', async () => {
    setup({ profileValue: 'gpt-4o' });
    const trigger = await screen.findByRole('combobox', { name: 'Model' });
    expect(trigger).toHaveTextContent('gpt-4o');
  });

  it('renders an unknown stored profile as a warning, value intact', async () => {
    setup({ profileValue: 'deleted-profile' });
    const trigger = await screen.findByRole('combobox', { name: 'Model' });
    expect(trigger).toHaveTextContent('deleted-profile');
    expect(
      await screen.findByText(/unknown model profile — pick another/i),
    ).toBeInTheDocument();
  });

  it('omits the Collections group when the node has no tier param (Embed)', async () => {
    setup({ hasTier: false });
    await openMenu();
    expect(await screen.findByText('Your models')).toBeInTheDocument();
    expect(screen.queryByText('Collections')).not.toBeInTheDocument();
  });

  it('groups collections and profiles when the node has both params', async () => {
    setup();
    await openMenu();
    expect(await screen.findByText('Collections')).toBeInTheDocument();
    expect(screen.getByText('Your models')).toBeInTheDocument();
    for (const name of ['Fast', 'Deep', 'gpt-4o', 'claude-sonnet']) {
      expect(screen.getByText(name)).toBeInTheDocument();
    }
  });

  it('never offers a non-chat collection — a step routes a chat call', async () => {
    setup();
    await openMenu();
    await screen.findByText('Collections');
    expect(screen.queryByText('Embedding')).not.toBeInTheDocument();
  });

  it('renders an {{ }} value as a raw expression input and edits model_profile', async () => {
    const { onChange } = setup({ profileValue: '{{ $json["m"] }}' });
    const input = await screen.findByRole('textbox', { name: 'Model expression' });
    expect(input).toHaveValue('{{ $json["m"] }}');
    fireEvent.change(input, { target: { value: '{{ $json["model"] }}' } });
    expect(onChange).toHaveBeenCalledWith('model_profile', '{{ $json["model"] }}');
  });

  it('leaving the expression mode clears both params', async () => {
    const { onChange } = setup({ profileValue: '{{ $json["m"] }}' });
    fireEvent.click(await screen.findByRole('button', { name: /choose from the list/i }));
    expect(onChange).toHaveBeenCalledWith('model_profile', '');
    expect(onChange).toHaveBeenCalledWith('model_tier', '');
  });

  it('falls back to a plain text input when the profile fetch fails', async () => {
    const { onChange } = setup({ failProfiles: true, profileValue: 'gpt-4o' });
    const input = await screen.findByRole('textbox', { name: 'Model' });
    expect(input).toHaveValue('gpt-4o');
    fireEvent.change(input, { target: { value: 'other' } });
    expect(onChange).toHaveBeenCalledWith('model_profile', 'other');
  });

  it('links to the Models page when no profiles exist', async () => {
    setup({ profiles: [] });
    const link = await screen.findByRole('link', { name: /add a model profile/i });
    expect(link).toHaveAttribute('href', '/models');
  });

  it('offers an empty collection disabled, with the reason', async () => {
    setup(); // `Deep` has no members
    await openMenu();
    const empty = await screen.findByRole('option', { name: /Deep/ });
    expect(empty).toHaveAttribute('aria-disabled', 'true');
    expect(await screen.findByText(/no models in it yet/i)).toBeInTheDocument();
  });

  it('says so when the workspace has no collections at all', async () => {
    setup({ collections: [] });
    await openMenu();
    expect(await screen.findByText('No collections yet')).toBeInTheDocument();
  });

  /* The other half, and new here: "Workspace default" resolves to nothing
     when no profile is flagged, so it is disabled with the reason rather than
     silently selectable. The row stays visible because it is the only thing on
     screen that explains why an unconfigured step does nothing. */
  it('disables Workspace default when no profile is flagged, with the reason', async () => {
    setup({ profiles: [profile('gpt-4o'), profile('claude-sonnet')] });
    await openMenu();
    const option = await screen.findByRole('option', { name: /Workspace default/ });
    expect(option).toHaveAttribute('aria-disabled', 'true');
    expect(await screen.findByText(/no workspace default set/i)).toBeInTheDocument();
  });

  /* An Embed step's profile list has never been modality-filtered, and
     narrowing it here would drop a profile a live step is pinned to. The
     collections group is what gets restricted, and it is off for Embed anyway. */
  it('does not narrow the profile list by modality unless asked', async () => {
    setup({
      hasTier: false,
      profiles: [profile('gpt-4o'), profile('vectors', { modality: 'embedding' })],
    });
    await openMenu();
    expect(await screen.findByText('vectors')).toBeInTheDocument();
  });
});

/* Every assertion below is unchanged. The one edit is the value string a
   collection encodes as — `tier:` became `collection:` when the vocabulary
   moved to `lib/model-choices.ts`. That string is this component's own
   encoding, held by nothing outside it and persisted nowhere, so renaming it
   changes the input to the contract and not the contract: what `onChange`
   receives, and how many times, is identical. */
describe('applySelection write contract (invariant)', () => {
  it('a collection writes model_tier and clears model_profile', () => {
    const onChange = vi.fn();
    expect(applySelection('collection:fast', true, onChange)).toBe(false);
    expect(onChange).toHaveBeenCalledWith('model_tier', 'fast');
    expect(onChange).toHaveBeenCalledWith('model_profile', '');
    expect(onChange).toHaveBeenCalledTimes(2);
  });

  it('a profile pins model_profile and clears model_tier', () => {
    const onChange = vi.fn();
    expect(applySelection('profile:gpt-4o', true, onChange)).toBe(false);
    expect(onChange).toHaveBeenCalledWith('model_profile', 'gpt-4o');
    expect(onChange).toHaveBeenCalledWith('model_tier', '');
    expect(onChange).toHaveBeenCalledTimes(2);
  });

  it('Workspace default clears both', () => {
    const onChange = vi.fn();
    expect(applySelection('default', true, onChange)).toBe(false);
    expect(onChange).toHaveBeenCalledWith('model_profile', '');
    expect(onChange).toHaveBeenCalledWith('model_tier', '');
  });

  it('never touches model_tier when the manifest has no tier param', () => {
    const onChange = vi.fn();
    applySelection('profile:gpt-4o', false, onChange);
    applySelection('default', false, onChange);
    expect(onChange.mock.calls.every(([name]) => name === 'model_profile')).toBe(true);
  });

  it('the fx escape clears the tier and reports fx mode', () => {
    const onChange = vi.fn();
    expect(applySelection('fx', true, onChange)).toBe(true);
    expect(onChange).toHaveBeenCalledWith('model_tier', '');
    expect(onChange).toHaveBeenCalledTimes(1); // model_profile kept until the user types
  });
});

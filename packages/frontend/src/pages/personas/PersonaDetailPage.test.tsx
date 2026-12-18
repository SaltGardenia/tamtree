import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { ToastProvider } from '../../components/ui';
import type { Persona } from '../../lib/api/personas';
import { HeaderHarness } from '../../test/header-harness';
import { PersonaDetailPage } from './PersonaDetailPage';

const persona = (overrides: Partial<Persona> = {}): Persona => ({
  id: 'p1',
  name: 'Support voice',
  content_md: 'Be warm and concise.',
  version: 2,
  created_at: '2026-07-07T10:00:00',
  updated_at: '2026-07-08T10:00:00',
  ...overrides,
});

function body(payload: unknown, status = 200) {
  return new Response(JSON.stringify(payload), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

function stubApi(items: Persona[] = [persona()], agents: unknown[] = []) {
  const fetchMock = vi.fn().mockImplementation((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (init?.method === 'PATCH') {
      return Promise.resolve(body(persona({ name: 'Support tone', version: 3 })));
    }
    if (init?.method === 'DELETE') return Promise.resolve(new Response(null, { status: 204 }));
    if (url.startsWith('/api/agents')) return Promise.resolve(body({ items: agents }));
    return Promise.resolve(body({ items }));
  });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

function LocationProbe() {
  return <span data-testid="location">{useLocation().pathname}</span>;
}

function mount(at = '/personas/p1') {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <ToastProvider>
        <MemoryRouter initialEntries={[at]}>
          <HeaderHarness>
            <LocationProbe />
            <Routes>
              <Route path="/personas" element={<p>Listing</p>} />
              <Route path="/personas/:id" element={<PersonaDetailPage />} />
            </Routes>
          </HeaderHarness>
        </MemoryRouter>
      </ToastProvider>
    </QueryClientProvider>,
  );
}

const saveButton = () => screen.getByRole('button', { name: /Save changes|Saving/ });

afterEach(() => vi.unstubAllGlobals());

describe('PersonaDetailPage', () => {
  it('renders the record name as the only <h1>, with its version in the eyebrow', async () => {
    stubApi();
    mount();
    const heading = await screen.findByRole('heading', { level: 1 });
    expect(heading.textContent).toContain('Support voice');
    expect(screen.getAllByRole('heading', { level: 1 })).toHaveLength(1);
    // Both the eyebrow and the rail's Version widget report it.
    expect(screen.getAllByText('v2').length).toBeGreaterThan(0);
  });

  it('seeds the form from the record', async () => {
    stubApi();
    mount();
    expect(((await screen.findByLabelText('Name')) as HTMLInputElement).value).toBe(
      'Support voice',
    );
    expect((screen.getByLabelText('Persona text') as HTMLTextAreaElement).value).toBe(
      'Be warm and concise.',
    );
  });

  /* The primary is disabled rather than absent while there is nothing to save —
     a button that materialises when you type is a button you cannot find before
     you type. */
  it('enables Save only once something differs, and PATCHes the change', async () => {
    const fetchMock = stubApi();
    mount();
    await screen.findByLabelText('Name');
    expect((saveButton() as HTMLButtonElement).disabled).toBe(true);

    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Support tone' } });
    expect((saveButton() as HTMLButtonElement).disabled).toBe(false);
    fireEvent.click(saveButton());

    const patch = await vi.waitFor(() => {
      const found = fetchMock.mock.calls.find(
        ([, init]) => (init as RequestInit)?.method === 'PATCH',
      );
      expect(found).toBeTruthy();
      return found!;
    });
    expect(String(patch[0])).toBe('/api/personas/p1');
    expect(JSON.parse(String((patch[1] as RequestInit).body))).toEqual({
      name: 'Support tone',
      content_md: 'Be warm and concise.',
    });
  });

  /* The bar is the warning plus Discard — never a second Save. */
  it('shows the unsaved-changes bar only while dirty, and Discard restores', async () => {
    stubApi();
    mount();
    await screen.findByLabelText('Name');
    expect(screen.queryByText(/You have unsaved changes/)).toBeNull();

    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Support tone' } });
    expect(screen.getByText(/You have unsaved changes/)).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: 'Discard' }));
    expect((screen.getByLabelText('Name') as HTMLInputElement).value).toBe('Support voice');
    expect(screen.queryByText(/You have unsaved changes/)).toBeNull();
  });

  /* Every YAML-imported persona stores its markdown with a trailing newline —
     `content_md: |` keeps one — and the form trims on save. Comparing the
     trimmed form against the untrimmed record made the page dirty on arrival,
     so leaving it always asked to discard changes nobody had made. */
  it('is not dirty on arrival when the stored record carries stray whitespace', async () => {
    stubApi([persona({ name: 'Support voice ', content_md: 'Be warm and concise.\n' })]);
    mount();
    await screen.findByLabelText('Name');
    expect(screen.queryByText(/You have unsaved changes/)).toBeNull();
    expect((saveButton() as HTMLButtonElement).disabled).toBe(true);
  });

  it('names the agents speaking in this voice', async () => {
    stubApi(
      [persona()],
      [{ id: 'a1', name: 'Returns Helper', version: 4, persona_id: 'p1' }, { id: 'a2', name: 'Other', version: 1, persona_id: null }],
    );
    mount();
    expect(await screen.findByText('Returns Helper')).toBeTruthy();
    expect(screen.queryByText('Other')).toBeNull();
  });

  it('says so plainly when the record is gone rather than rendering a blank form', async () => {
    stubApi([]);
    mount('/personas/missing');
    expect(await screen.findByText('This persona no longer exists.')).toBeTruthy();
  });

  it('deletes behind a confirm and returns to the listing', async () => {
    // Radix drives its menu with pointer capture + scrollIntoView, neither of
    // which jsdom implements — stub them so the dropdown can open.
    Element.prototype.hasPointerCapture = () => false;
    Element.prototype.releasePointerCapture = () => {};
    Element.prototype.scrollIntoView = () => {};

    const fetchMock = stubApi();
    mount();
    fireEvent.pointerDown(
      await screen.findByRole('button', { name: 'More actions for Support voice' }),
      { button: 0, pointerType: 'mouse' },
    );
    fireEvent.click(await screen.findByRole('menuitem', { name: 'Delete persona' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Delete persona' }));

    expect(await screen.findByText('Listing')).toBeTruthy();
    expect(
      fetchMock.mock.calls.some(([, init]) => (init as RequestInit)?.method === 'DELETE'),
    ).toBe(true);
  });
});

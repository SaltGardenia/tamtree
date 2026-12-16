import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, useLocation } from 'react-router';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { RegisterPage, authErrorMessage } from './RegisterPage';
import { ApiError } from '../lib/api/api';

function stubRegister(response: { status: number; body: unknown }) {
  const fetchMock = vi.fn<(input: RequestInfo | URL, init?: RequestInit) => Promise<Response>>(
    async () =>
      new Response(JSON.stringify(response.body), {
        status: response.status,
        headers: { 'Content-Type': 'application/json' },
      }),
  );
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

function mount(initialEntry: string) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[initialEntry]}>
        <RegisterPage />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

function fillAndSubmit() {
  fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'New Person' } });
  fireEvent.change(screen.getByLabelText('Email'), { target: { value: 'new@acme.com' } });
  fireEvent.change(screen.getByLabelText('Password'), { target: { value: 'hunter2hunter2' } });
  fireEvent.click(screen.getByRole('button', { name: /create/i }));
}

afterEach(() => vi.unstubAllGlobals());

describe('RegisterPage invite flow', () => {
  it('shows the join-workspace copy when an invite token is present', () => {
    stubRegister({ status: 201, body: {} });
    mount('/register?invite=tti_tok');
    expect(screen.getByText('Accept your invite')).toBeTruthy();
    expect(screen.getByText(/joining an existing workspace/i)).toBeTruthy();
  });

  it('keeps the create-workspace copy without a token', () => {
    stubRegister({ status: 201, body: {} });
    mount('/register');
    expect(screen.getByText('Create your workspace')).toBeTruthy();
    expect(screen.queryByText(/joining an existing workspace/i)).toBeNull();
  });

  it('takes the invite token out of the address bar once read', async () => {
    function Probe() {
      const location = useLocation();
      return <output data-testid="location">{location.pathname + location.search}</output>;
    }
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={['/register?invite=tti_tok&ref=mail']}>
          <RegisterPage />
          <Probe />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    await waitFor(() =>
      expect(screen.getByTestId('location').textContent).toBe('/register?ref=mail'),
    );
    expect(screen.getByText('Accept your invite')).toBeTruthy(); // still an invite signup
  });

  it('sends invite_token with the registration', async () => {
    const fetchMock = stubRegister({ status: 201, body: {} });
    mount('/register?invite=tti_tok');
    fillAndSubmit();
    await waitFor(() => {
      const post = fetchMock.mock.calls.find(([, init]) => init?.method === 'POST');
      expect(post).toBeTruthy();
      expect(JSON.parse(String((post![1] as RequestInit).body)).invite_token).toBe('tti_tok');
    });
  });

  it('explains a spent invite when the server answers 410 invite_invalid', async () => {
    stubRegister({
      status: 410,
      body: {
        error: {
          code: 'invite_invalid',
          message: 'This invite is invalid, expired, or already used',
        },
      },
    });
    mount('/register?invite=tti_spent');
    fillAndSubmit();
    expect(
      await screen.findByText(/invalid, expired, or already used — ask whoever invited you/i),
    ).toBeTruthy();
  });
});

describe('authErrorMessage', () => {
  it('maps invite_invalid to the plain-language line', () => {
    const cause = new ApiError(410, { code: 'invite_invalid', message: 'raw server text' });
    expect(authErrorMessage(cause)).toMatch(/ask whoever invited you/);
  });

  it('passes through other 4xx messages and hides 500s', () => {
    expect(
      authErrorMessage(new ApiError(401, { code: 'invalid_credentials', message: 'Wrong email' })),
    ).toBe('Wrong email');
    expect(authErrorMessage(new ApiError(500, { code: 'internal', message: 'boom' }))).toBe(
      'Something went wrong — please try again.',
    );
  });
});

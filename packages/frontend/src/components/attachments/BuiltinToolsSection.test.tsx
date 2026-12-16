import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { describe, expect, it, vi } from 'vitest';

import type { BuiltinToolStatus } from '../../lib/api/agents';
import {
  builtinEntries,
  codeRunApprovalOf,
  memberBuiltinEntries,
  setBuiltinAutonomy,
  setCodeRunApproval,
  toggleBuiltinEntry,
} from '../../lib/builtin-tools';
import { BuiltinToolsSection } from './BuiltinToolsSection';

const status: BuiltinToolStatus[] = [
  { id: 'current_datetime', available: true, hint: null },
  { id: 'http_request', available: true, hint: null },
  {
    id: 'web_search',
    available: false,
    hint: 'Set up web search: add a Tavily API key under Credentials.',
  },
  { id: 'web_fetch', available: true, hint: null },
  {
    id: 'code_run',
    available: false,
    hint: 'Running code is switched off for this workspace.',
  },
];

vi.mock('../../lib/api/agents', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../lib/api/agents')>()),
  listBuiltinToolStatus: () => Promise.resolve(status),
}));

function renderSection(enabled: string[], allowAutonomous: Record<string, boolean> = {}) {
  const onToggle = vi.fn();
  const onAllowAutonomous = vi.fn();
  render(
    <QueryClientProvider client={new QueryClient()}>
      <MemoryRouter initialEntries={['/agents/a1']}>
        <BuiltinToolsSection
          enabled={enabled}
          allowAutonomous={allowAutonomous}
          onToggle={onToggle}
          onAllowAutonomous={onAllowAutonomous}
        />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return { onToggle, onAllowAutonomous };
}

describe('BuiltinToolsSection', () => {
  it('lists the four built-ins with their state', () => {
    renderSection(['web_fetch']);
    expect(screen.getByRole('switch', { name: /Read web pages/ })).toBeChecked();
    expect(screen.getByRole('switch', { name: /Check the date and time/ })).not.toBeChecked();
    expect(screen.getByText('Send HTTP requests')).toBeInTheDocument();
  });

  it('holds web search off until a key exists, with a link that sets one up', async () => {
    renderSection([]);
    const link = await screen.findByRole('link', { name: 'Set up web search' });
    expect(link).toHaveAttribute(
      'href',
      '/credentials/new?type=tavily&name=Tavily&return_to=%2Fagents%2Fa1',
    );
    expect(screen.getByRole('switch', { name: /Search the web/ })).toBeDisabled();
    expect(screen.getByText(/add a Tavily API key under Credentials/)).toBeInTheDocument();
  });

  it('lets an already-on web search be switched off even without a key', async () => {
    const { onToggle } = renderSection(['web_search']);
    await screen.findByRole('switch', { name: /Search the web/ });
    const toggle = screen.getByRole('switch', { name: /Search the web/ });
    expect(toggle).not.toBeDisabled();
    fireEvent.click(toggle);
    expect(onToggle).toHaveBeenCalledWith('web_search');
  });

  it('shows the without-asking switch only once HTTP requests are on', () => {
    renderSection([]);
    expect(screen.queryByRole('switch', { name: /http_request without asking/ })).toBeNull();
  });

  it('flips the without-asking opt-out for HTTP requests', () => {
    const { onAllowAutonomous } = renderSection(['http_request']);
    fireEvent.click(screen.getByRole('switch', { name: /http_request without asking/ }));
    expect(onAllowAutonomous).toHaveBeenCalledWith('http_request', true);
  });
});

describe('member built-in entries', () => {
  it('reads a member param defensively', () => {
    expect(memberBuiltinEntries(undefined)).toEqual([]);
    expect(
      memberBuiltinEntries([
        { id: 'web_fetch' },
        { id: 'web_scrape' },
        'web_search',
        { id: 'http_request', allow_autonomous: true },
      ]),
    ).toEqual([
      { id: 'web_fetch', allow_autonomous: false },
      { id: 'http_request', allow_autonomous: true },
    ]);
  });

  it('toggles and sets the opt-out without touching other entries', () => {
    const on = toggleBuiltinEntry([{ id: 'web_fetch', allow_autonomous: false }], 'http_request');
    expect(on.map((entry) => entry.id)).toEqual(['web_fetch', 'http_request']);
    const allowed = setBuiltinAutonomy(on, 'http_request', true);
    expect(allowed[1]).toEqual({ id: 'http_request', allow_autonomous: true });
    expect(allowed[0]).toBe(on[0]);
    expect(toggleBuiltinEntry(allowed, 'http_request')).toEqual([
      { id: 'web_fetch', allow_autonomous: false },
    ]);
  });

  it('holds Run code off until an admin allows it, with a link to the setting', async () => {
    renderSection([]);
    const link = await screen.findByRole('link', { name: 'Open settings' });
    expect(link).toHaveAttribute('href', '/settings/code');
    expect(screen.getByRole('switch', { name: /Run code/ })).toBeDisabled();
  });

  it('shows Run code’s approval mode once it is on', async () => {
    renderSection(['code_run']);
    expect(await screen.findByRole('combobox', { name: 'When code_run asks first' })).toHaveTextContent(
      'After it reads the web',
    );
    expect(screen.queryByRole('switch', { name: /code_run without asking/ })).toBeNull();
  });
});

describe('code_run entries', () => {
  it('carries the approval mode on the code_run entry only', () => {
    expect(builtinEntries(['web_fetch', 'code_run'], {}, 'always')).toEqual([
      { id: 'web_fetch', allow_autonomous: false },
      { id: 'code_run', allow_autonomous: false, approval: 'always' },
    ]);
  });

  it('reads and sets the mode, defaulting when absent', () => {
    const entries = memberBuiltinEntries([{ id: 'code_run' }, { id: 'web_fetch', approval: 'x' }]);
    expect(entries).toEqual([
      { id: 'code_run', allow_autonomous: false },
      { id: 'web_fetch', allow_autonomous: false },
    ]);
    expect(codeRunApprovalOf(entries)).toBe('after_untrusted_content');
    const set = setCodeRunApproval(entries, 'never');
    expect(codeRunApprovalOf(set)).toBe('never');
    expect(memberBuiltinEntries(set)[0]).toEqual({
      id: 'code_run',
      allow_autonomous: false,
      approval: 'never',
    });
  });
});

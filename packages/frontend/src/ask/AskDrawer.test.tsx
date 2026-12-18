import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen } from '@testing-library/react';
import { useState, type ReactElement } from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { AskDrawer } from './AskDrawer';

// The chat inside reads the assistant and its topics; nothing here is about it.
vi.mock('../lib/api/assistant', async (importActual) => ({
  ...(await importActual<typeof import('../lib/api/assistant')>()),
  getAssistant: vi.fn(() => new Promise(() => {})),
  listAssistantSessions: vi.fn(() => new Promise(() => {})),
}));

beforeEach(() => {
  vi.stubGlobal('EventSource', class {} as unknown as typeof EventSource);
});

function renderDrawer(ui: ReactElement) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>);
}

describe('AskDrawer', () => {
  it('renders nothing when closed', () => {
    renderDrawer(<AskDrawer isOpen={false} onClose={vi.fn()} />);
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('opens non-modal, with the chat and the question it was opened with', async () => {
    renderDrawer(
      <AskDrawer
        isOpen
        onClose={vi.fn()}
        request={{ question: 'Go through my policies', context: 'Trust summary, last 7 days' }}
      />,
    );

    const dialog = screen.getByRole('dialog', { name: 'Ask about Tamtree' });
    expect(dialog.getAttribute('aria-modal')).toBe('false'); // non-modal's contract
    const box = (await screen.findByRole('textbox', { name: 'Your question' })) as HTMLElement & {
      editor: { getText: () => string };
    };
    expect(screen.getByText('About: Trust summary, last 7 days')).toBeTruthy();
    expect(box.editor.getText()).toBe('Go through my policies');
  });

  it('closes on Escape', () => {
    const onClose = vi.fn();
    renderDrawer(<AskDrawer isOpen onClose={onClose} />);

    fireEvent.keyDown(window, { key: 'Escape' });
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it('closes on a scrim click, not on a click inside the panel', () => {
    const onClose = vi.fn();
    renderDrawer(<AskDrawer isOpen onClose={onClose} />);

    fireEvent.click(screen.getByRole('dialog'));
    expect(onClose).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole('presentation'));
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it('closes on the Close button', () => {
    const onClose = vi.fn();
    renderDrawer(<AskDrawer isOpen onClose={onClose} />);

    fireEvent.click(screen.getByRole('button', { name: 'Close' }));
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it('moves focus into the panel on open and restores it on close', () => {
    renderDrawer(<AskDrawerHarness />);

    const opener = screen.getByRole('button', { name: 'Open' });
    opener.focus();
    expect(document.activeElement).toBe(opener);

    fireEvent.click(opener);
    expect(
      screen.getByRole('dialog', { name: 'Ask about Tamtree' }).contains(document.activeElement),
    ).toBe(true);

    fireEvent.click(screen.getByRole('button', { name: 'Close' }));
    expect(document.activeElement).toBe(opener);
  });
});

// Exercises the real open→close focus-restore cycle, which needs the opener
// itself to be the focused element when the drawer mounts (AskDrawer is
// stateless — the open/close state has to live above it, same as any real
// caller like AiSummary's chips).
function AskDrawerHarness() {
  const [open, setOpen] = useState(false);
  return (
    <>
      <button onClick={() => setOpen(true)}>Open</button>
      <AskDrawer isOpen={open} onClose={() => setOpen(false)} />
    </>
  );
}

import { fireEvent, render, screen } from '@testing-library/react';
import { useState } from 'react';
import { describe, expect, it, vi } from 'vitest';

import { AskDrawer } from './AskDrawer';

describe('AskDrawer', () => {
  it('renders nothing when closed', () => {
    render(<AskDrawer isOpen={false} onClose={vi.fn()} />);
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('opens with the coming-soon line and a composer whose Send stays off', () => {
    render(<AskDrawer isOpen onClose={vi.fn()} />);

    const dialog = screen.getByRole('dialog', { name: 'Ask about Tamtree' });
    expect(dialog.getAttribute('aria-modal')).toBe('false'); // non-modal's contract
    expect(screen.getByText('Ask is coming soon.')).toBeTruthy();
    expect((screen.getByRole('textbox', { name: 'Your question' }) as HTMLTextAreaElement).value).toBe('');
    // No assistant behind it yet, so it must not look like it answers.
    expect((screen.getByRole('button', { name: 'Send' }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("puts the opener's question in the composer and shows what it is about", () => {
    render(
      <AskDrawer
        isOpen
        onClose={vi.fn()}
        request={{ question: 'Go through my policies', context: 'Trust summary, last 7 days' }}
      />,
    );

    expect((screen.getByRole('textbox', { name: 'Your question' }) as HTMLTextAreaElement).value).toBe(
      'Go through my policies',
    );
    expect(screen.getByText('About: Trust summary, last 7 days')).toBeTruthy();
  });

  it('replaces a leftover draft with the new question on the next open', () => {
    const { rerender } = render(<AskDrawer isOpen onClose={vi.fn()} request={{ question: 'First' }} />);
    fireEvent.change(screen.getByRole('textbox', { name: 'Your question' }), { target: { value: 'edited' } });

    rerender(<AskDrawer isOpen={false} onClose={vi.fn()} request={{ question: 'First' }} />);
    rerender(<AskDrawer isOpen onClose={vi.fn()} request={{ question: 'Second' }} />);
    expect((screen.getByRole('textbox', { name: 'Your question' }) as HTMLTextAreaElement).value).toBe('Second');
  });

  it('closes on Escape', () => {
    const onClose = vi.fn();
    render(<AskDrawer isOpen onClose={onClose} />);

    fireEvent.keyDown(window, { key: 'Escape' });
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it('closes on a scrim click, not on a click inside the panel', () => {
    const onClose = vi.fn();
    render(<AskDrawer isOpen onClose={onClose} />);

    fireEvent.click(screen.getByRole('dialog'));
    expect(onClose).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole('presentation'));
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it('closes on the Close button', () => {
    const onClose = vi.fn();
    render(<AskDrawer isOpen onClose={onClose} />);

    fireEvent.click(screen.getByRole('button', { name: 'Close' }));
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it('moves focus into the panel on open and restores it on close', () => {
    render(<AskDrawerHarness />);

    const opener = screen.getByRole('button', { name: 'Open' });
    opener.focus();
    expect(document.activeElement).toBe(opener);

    fireEvent.click(opener);
    expect(document.activeElement).toBe(screen.getByRole('button', { name: 'Close' }));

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

import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { LiveStatusChip, type LiveStatusChipProps } from './LiveStatusChip';

/** Matches the innermost element whose whole text (across the `<time>` it
 *  holds) matches `pattern`. */
function fullText(pattern: RegExp | string) {
  const test = (text: string) =>
    typeof pattern === 'string' ? text === pattern : pattern.test(text);
  return (_: string, element: Element | null) =>
    element !== null &&
    test(element.textContent ?? '') &&
    !Array.from(element.children).some((child) => test(child.textContent ?? ''));
}

function mount(overrides: Partial<LiveStatusChipProps> = {}) {
  const props: LiveStatusChipProps = {
    publishedVersion: 3,
    isActive: true,
    triggerNames: ['Schedule', 'Webhook'],
    togglePending: false,
    onToggleActive: vi.fn(),
    ...overrides,
  };
  render(<LiveStatusChip {...props} />);
  return props;
}

/** Radix opens a DropdownMenu on pointerdown, not click — the same helper the
 *  page tests use (`FlowsPage.test.tsx`). */
function openMenu() {
  fireEvent.pointerDown(screen.getByRole('button', { name: /Open live status/ }), {
    button: 0,
    pointerType: 'mouse',
  });
}

describe('LiveStatusChip', () => {
  it('never published: Not published yet, and no menu to open', () => {
    mount({ publishedVersion: 0, isActive: false });
    expect(screen.getByTestId('live-status-chip')).toHaveTextContent('Not published yet');
    expect(screen.queryByRole('button')).toBeNull();
  });

  it('active: vN live · Active, with the triggers it runs under the switch', () => {
    mount();
    expect(screen.getByTestId('live-status-chip')).toHaveAttribute('data-status', 'active');
    expect(screen.getByRole('button', { name: /v3 live · Active/ })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Activate' })).toBeNull();
    openMenu();
    expect(screen.getByRole('switch', { name: 'Active' })).toBeChecked();
    expect(screen.getByText('Triggers run v3 · Schedule, Webhook')).toBeInTheDocument();
  });

  it('inactive with triggers: amber, with an inline Activate', () => {
    const props = mount({ isActive: false });
    expect(screen.getByTestId('live-status-chip')).toHaveAttribute('data-status', 'inactive-triggers');
    expect(screen.getByRole('button', { name: /v3 live · Inactive/ })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Activate' }));
    expect(props.onToggleActive).toHaveBeenCalledWith(true);
  });

  it('nothing fires by itself: vN live with no on/off word, and Runs by hand instead of a switch', () => {
    mount({ isActive: false, triggerNames: [] });
    expect(screen.getByTestId('live-status-chip')).toHaveAttribute('data-status', 'manual');
    expect(screen.getByRole('button', { name: 'v3 live. Open live status' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Activate' })).toBeNull();
    openMenu();
    expect(screen.queryByRole('switch', { name: 'Active' })).toBeNull();
    expect(screen.getByTestId('runs-by-hand')).toHaveTextContent(
      'Runs by handAdd a Schedule or Webhook trigger to run it on its own',
    );
  });

  it('nothing fires by itself but switched on: no Active claim, and it can still be turned off', () => {
    const props = mount({ triggerNames: [] });
    expect(screen.getByTestId('live-status-chip')).toHaveAttribute('data-status', 'manual');
    expect(screen.queryByRole('button', { name: /Active/ })).toBeNull();
    openMenu();
    const toggle = screen.getByRole('switch', { name: 'Active' });
    expect(toggle).toBeEnabled();
    fireEvent.click(toggle);
    expect(props.onToggleActive).toHaveBeenCalledWith(false);
  });

  it('inactive, but the draft removed its triggers: grey, no Activate for a trigger you deleted', () => {
    mount({ isActive: false, draftHasTriggers: false });
    expect(screen.getByTestId('live-status-chip')).toHaveAttribute('data-status', 'inactive');
    expect(screen.getByRole('button', { name: /v3 live · Inactive/ })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Activate' })).toBeNull();
  });

  it('while the live version loads: grey Inactive, switch usable — not knowing is not having none', () => {
    mount({ isActive: false, triggerNames: null });
    expect(screen.getByTestId('live-status-chip')).toHaveAttribute('data-status', 'inactive');
    expect(screen.queryByRole('button', { name: 'Activate' })).toBeNull();
    openMenu();
    expect(screen.getByRole('switch', { name: 'Active' })).toBeEnabled();
  });

  it('toggles from the menu and the menu stays open', () => {
    const props = mount({ isActive: false });
    openMenu();
    expect(screen.getByText('Triggers are paused: Schedule, Webhook won’t fire')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('switch', { name: 'Active' }));
    expect(props.onToggleActive).toHaveBeenCalledWith(true);
    // The row is a label, not a menu item, so the menu is still there.
    expect(screen.getByRole('switch', { name: 'Active' })).toBeInTheDocument();
  });

  it('disables the switch and Activate while a toggle is pending or a gate runs', () => {
    mount({ isActive: false, gating: true });
    expect(screen.getByRole('button', { name: 'Activate' })).toBeDisabled();
    openMenu();
    expect(screen.getByRole('switch', { name: 'Active' })).toBeDisabled();
  });

  it('heads the menu with what is live and how far the draft has moved', () => {
    mount({ changeCount: 2, publishedAt: '2026-10-30T09:00:00Z' });
    openMenu();
    expect(
      screen.getByText(fullText(/^Published .* · the draft has 2 changes since$/)),
    ).toBeInTheDocument();
  });

  it('offers Version history, and Discard draft only while the draft differs', () => {
    const onOpenHistory = vi.fn();
    const onDiscardDraft = vi.fn();
    mount({ changeCount: 1, onOpenHistory, onDiscardDraft });
    openMenu();
    fireEvent.click(screen.getByRole('menuitem', { name: 'Discard draft (reset to v3)…' }));
    expect(onDiscardDraft).toHaveBeenCalledTimes(1);
    openMenu();
    fireEvent.click(screen.getByRole('menuitem', { name: 'Version history…' }));
    expect(onOpenHistory).toHaveBeenCalledTimes(1);
  });

  it('offers no Discard draft with nothing to discard', () => {
    mount({ changeCount: 0, onDiscardDraft: vi.fn() });
    openMenu();
    expect(screen.queryByRole('menuitem', { name: /Discard draft/ })).toBeNull();
  });
});

import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { agoLabel, DraftSaveContext, DraftSaveLine, SaveStatus, saveStatusLabel } from './SaveStatus';

const NOW = 1_700_000_000_000;

describe('agoLabel', () => {
  it('reads as seconds, then minutes, then stops counting', () => {
    expect(agoLabel(NOW, NOW)).toBe('just now');
    expect(agoLabel(NOW - 3_000, NOW)).toBe('just now');
    expect(agoLabel(NOW - 12_000, NOW)).toBe('12s ago');
    expect(agoLabel(NOW - 90_000, NOW)).toBe('2m ago');
    expect(agoLabel(NOW - 20 * 60_000, NOW)).toBe('20m ago');
    expect(agoLabel(NOW - 3 * 3_600_000, NOW)).toBe('a while ago');
  });

  it('never reads as the future when the clocks disagree', () => {
    expect(agoLabel(NOW + 5_000, NOW)).toBe('just now');
  });
});

describe('saveStatusLabel', () => {
  it('says nothing about a settled save until autosave owns the slot', () => {
    // Pre-autosave the author pressed Save and watched it; the button beside
    // this is the receipt, and a second one is noise.
    expect(saveStatusLabel('saved', NOW - 2_000, NOW, false)).toBeNull();
    expect(saveStatusLabel('idle', null, NOW, false)).toBeNull();
  });

  it('still reports work in flight and failure without autosave', () => {
    // These are the two states the Save button cannot express on its own once
    // it is disabled, and a failure must never be silent.
    expect(saveStatusLabel('saving', null, NOW, false)).toBe('Saving…');
    expect(saveStatusLabel('error', NOW - 2_000, NOW, false)).toBe('Not saved');
  });

  it('becomes a standing receipt once autosave is on', () => {
    expect(saveStatusLabel('saved', NOW - 12_000, NOW, true)).toBe('Saved · 12s ago');
    expect(saveStatusLabel('idle', null, NOW, true)).toBe('Saved');
    expect(saveStatusLabel('saving', null, NOW, true)).toBe('Saving…');
  });

  it('lets a failure outrank a past success', () => {
    // The label answers "is what I am looking at safe?", not "did anything ever
    // save?" — the most recent answer is the only one that matters.
    expect(saveStatusLabel('error', NOW - 1_000, NOW, true)).toBe('Not saved');
  });
});

describe('SaveStatus', () => {
  it('renders nothing in the states that have nothing to say', () => {
    const { container } = render(<SaveStatus state="idle" savedAt={null} autosave={false} />);
    expect(container).toBeEmptyDOMElement();
  });

  it('announces a save in flight politely', () => {
    render(<SaveStatus state="saving" savedAt={null} autosave={false} />);
    const status = screen.getByTestId('save-status');
    expect(status).toHaveTextContent('Saving…');
    expect(status).toHaveAttribute('aria-live', 'polite');
  });

  it('marks a failure in the danger tone and carries the state as data', () => {
    render(<SaveStatus state="error" savedAt={null} autosave={false} />);
    const status = screen.getByTestId('save-status');
    expect(status).toHaveTextContent('Not saved');
    expect(status).toHaveAttribute('data-state', 'error');
    expect(status.className).toContain('text-danger-ink');
  });

  it('shows the receipt with autosave on', () => {
    render(<SaveStatus state="saved" savedAt={Date.now()} autosave />);
    expect(screen.getByTestId('save-status')).toHaveTextContent(/^Saved · just now$/);
  });

  it('shows its word beside the icon, never the bare icon', () => {
    render(<SaveStatus state="saved" savedAt={Date.now()} autosave onOpenHistory={() => {}} />);
    expect(screen.getByText('Saved', { exact: true })).not.toHaveClass('sr-only');
    expect(screen.getByText('· just now', { exact: false })).toHaveClass('sr-only');
  });

  it('shows Saving… in words while a save is in flight', () => {
    render(<SaveStatus state="saving" savedAt={null} autosave />);
    expect(screen.getByText('Saving…')).not.toHaveClass('sr-only');
  });
});

/* One Save press now covers several documents, so the status has to say
   how many are waiting. Said *before* the press: the point is that Save is
   about to write somewhere the author cannot see. */
describe('the pending-children count', () => {
  it('names how many sub-workflows are waiting', () => {
    expect(saveStatusLabel('saved', NOW, NOW, false, 1)).toBe('1 sub-workflow to save');
    expect(saveStatusLabel('saved', NOW, NOW, false, 3)).toBe('3 sub-workflows to save');
  });

  it('says nothing on the ordinary canvas, where no frame was edited', () => {
    // Zero is the common case, and this must not become permanent chrome.
    expect(saveStatusLabel('saved', NOW, NOW, false, 0)).toBeNull();
  });

  it('never outranks what is happening right now', () => {
    /* "Saving…" and "Not saved" are about the press in flight; a count of what
       is still dirty would be answering a question nobody asked yet. */
    expect(saveStatusLabel('saving', null, NOW, false, 2)).toBe('Saving…');
    expect(saveStatusLabel('error', null, NOW, false, 2)).toBe('Not saved');
  });

  it('renders the count in the status slot', () => {
    render(<SaveStatus state="saved" savedAt={NOW} pendingChildren={2} />);
    expect(screen.getByText('2 sub-workflows to save')).toBeInTheDocument();
  });
});

describe('the receipt opens Draft history', () => {
  it('is a button when history is available, and calls it', () => {
    const onOpenHistory = vi.fn();
    render(<SaveStatus state="saved" savedAt={Date.now()} onOpenHistory={onOpenHistory} />);
    fireEvent.click(screen.getByRole('button', { name: /Saved/ }));
    expect(onOpenHistory).toHaveBeenCalledOnce();
  });

  it('stays plain text on a failure, where Retry is the action', () => {
    render(<SaveStatus state="error" savedAt={null} onSave={() => {}} onOpenHistory={() => {}} />);
    expect(screen.getByTestId('save-status').tagName).toBe('SPAN');
  });
});

/* Workbench redesign: the step drawer footer's receipt. */
describe('DraftSaveLine', () => {
  const line = (value: import('./SaveStatus').DraftSaveState | null) =>
    render(
      <DraftSaveContext.Provider value={value}>
        <DraftSaveLine />
      </DraftSaveContext.Provider>,
    );

  it('says the edit is saved, saving, or not', () => {
    const { unmount } = line({ state: 'saved', dirty: false, needsPress: false });
    expect(screen.getByTestId('draft-save')).toHaveTextContent('Changes saved');
    unmount();
    const second = line({ state: 'saved', dirty: true, needsPress: false });
    expect(screen.getByTestId('draft-save')).toHaveTextContent('Saving…');
    second.unmount();
    const onRetry = vi.fn();
    line({ state: 'error', dirty: true, needsPress: false, onRetry });
    expect(screen.getByTestId('draft-save')).toHaveTextContent('Couldn’t save');
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    expect(onRetry).toHaveBeenCalled();
  });

  it('stays out of a flow that saves only on a press, and outside the editor', () => {
    line({ state: 'idle', dirty: true, needsPress: true });
    expect(screen.queryByTestId('draft-save')).toBeNull();
  });
});

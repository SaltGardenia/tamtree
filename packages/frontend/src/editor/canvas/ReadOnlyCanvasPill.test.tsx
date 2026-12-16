import { act, fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { ReadOnlyCanvasPill } from './ReadOnlyCanvasPill';
import { announceReadOnlyRefusal } from '../steppanel/read-only';

const content = (onSelect = vi.fn()) => ({
  reason: 'this is a past run, as it ran',
  action: { label: 'Edit with this data', onSelect },
});

describe('ReadOnlyCanvasPill', () => {
  it('rests as one word and a lock, and opens to the reason when an edit is refused', () => {
    const onSelect = vi.fn();
    render(<ReadOnlyCanvasPill content={content(onSelect)} />);
    const pill = screen.getByTestId('read-only-pill');
    expect(pill).toHaveTextContent(/^Read-only$/);
    expect(pill).not.toHaveAttribute('data-open');

    act(() => announceReadOnlyRefusal());
    expect(screen.getByTestId('read-only-pill')).toHaveAttribute('data-open', 'true');
    expect(screen.getByTestId('read-only-pill')).toHaveTextContent('this is a past run, as it ran');
    fireEvent.click(screen.getByRole('button', { name: 'Edit with this data' }));
    expect(onSelect).toHaveBeenCalledOnce();

    fireEvent.click(screen.getByRole('button', { name: 'Close' }));
    expect(screen.getByTestId('read-only-pill')).not.toHaveAttribute('data-open');
  });

  it('answers Delete on the canvas, but not typing into a field', () => {
    render(
      <>
        <input aria-label="search" />
        <ReadOnlyCanvasPill content={content()} />
      </>,
    );
    fireEvent.keyDown(screen.getByLabelText('search'), { key: 'Backspace' });
    expect(screen.getByTestId('read-only-pill')).not.toHaveAttribute('data-open');
    fireEvent.keyDown(document.body, { key: 'Delete' });
    expect(screen.getByTestId('read-only-pill')).toHaveAttribute('data-open', 'true');
  });

  it('answers dragging a step, never panning the canvas', () => {
    render(
      <>
        <div className="react-flow__node" data-testid="node" />
        <div data-testid="pane" />
        <ReadOnlyCanvasPill content={content()} />
      </>,
    );
    const drag = (el: HTMLElement) => {
      fireEvent.pointerDown(el, { clientX: 0, clientY: 0 });
      fireEvent.pointerMove(el, { clientX: 40, clientY: 0, buttons: 1 });
      fireEvent.pointerUp(el);
    };
    drag(screen.getByTestId('pane'));
    expect(screen.getByTestId('read-only-pill')).not.toHaveAttribute('data-open');
    drag(screen.getByTestId('node'));
    expect(screen.getByTestId('read-only-pill')).toHaveAttribute('data-open', 'true');
  });
});

import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { EmptyCanvasState } from './EmptyCanvasState';

describe('EmptyCanvasState', () => {
  it('asks the question and offers the one action that answers it', () => {
    const onAddStep = vi.fn();
    render(<EmptyCanvasState onAddStep={onAddStep} />);
    expect(screen.getByRole('heading', { name: /What are you trying to build/ })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /Add the first step/ }));
    expect(onAddStep).toHaveBeenCalled();
  });

  it('names the shortcut, so the palette is discoverable at all', () => {
    render(<EmptyCanvasState onAddStep={vi.fn()} />);
    expect(screen.getByText('⌘K')).toBeInTheDocument();
  });

  /* It was pipeline-only, because a crew editor carried its own "Build
     your crew" empty state in the sidebar palette. The canvas rework deleted that palette,
     so without this an empty crew canvas has nothing on it at all. */
  it('asks a crew the question a crew is answering', () => {
    const onAddStep = vi.fn();
    render(<EmptyCanvasState flowType="crew" onAddStep={onAddStep} />);
    expect(screen.getByRole('heading', { name: /Who is on this crew/ })).toBeInTheDocument();
    // An empty crew canvas is a crew with no lead — a lead with no members is
    // not empty, and the dashed ghost speaks for that state instead.
    fireEvent.click(screen.getByRole('button', { name: /Add the lead agent/ }));
    expect(onAddStep).toHaveBeenCalled();
    expect(screen.queryByText(/Add the first step/)).toBeNull();
  });

  it('keeps the same frame and the same shortcut on both flow types', () => {
    const pipeline = render(<EmptyCanvasState onAddStep={vi.fn()} />);
    expect(screen.getByText('⌘K')).toBeInTheDocument();
    const frame = pipeline.container.firstElementChild?.firstElementChild?.className;
    pipeline.unmount();

    const crew = render(<EmptyCanvasState flowType="crew" onAddStep={vi.fn()} />);
    expect(screen.getByText('⌘K')).toBeInTheDocument();
    expect(crew.container.firstElementChild?.firstElementChild?.className).toBe(frame);
  });

  /* It is a prompt, not a modal: the canvas underneath still pans and zooms,
     because a canvas you cannot move feels broken rather than empty. */
  it('lets the pointer through to the canvas behind it', () => {
    const { container } = render(<EmptyCanvasState onAddStep={vi.fn()} />);
    expect(container.firstElementChild).toHaveClass('pointer-events-none');
    expect(screen.getByRole('button', { name: /Add the first step/ }).closest('div')).toHaveClass(
      'pointer-events-auto',
    );
  });
});

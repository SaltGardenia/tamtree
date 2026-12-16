import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { StaleDraftBand } from './StaleDraftBand';

describe('StaleDraftBand', () => {
  it('says who changed the draft and offers the three ways on', () => {
    const onReview = vi.fn();
    const onLoadLatest = vi.fn();
    const onOverwrite = vi.fn();
    render(
      <StaleDraftBand
        changedBy="Alice"
        changedAt="2026-10-25T10:00:00Z"
        source="api"
        overwriting={false}
        onReview={onReview}
        onLoadLatest={onLoadLatest}
        onOverwrite={onOverwrite}
      />,
    );
    const band = screen.getByTestId('stale-draft-band');
    expect(band).toHaveTextContent('Changed by Alice');
    expect(band).toHaveTextContent('Saved over the API');
    fireEvent.click(screen.getByRole('button', { name: 'Review changes' }));
    fireEvent.click(screen.getByRole('button', { name: 'Load latest' }));
    fireEvent.click(screen.getByRole('button', { name: 'Overwrite' }));
    expect([onReview, onLoadLatest, onOverwrite].map((fn) => fn.mock.calls.length)).toEqual([1, 1, 1]);
  });
});

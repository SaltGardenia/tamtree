import { render, screen, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import type { SearchChunk } from '../../lib/knowledge';
import { CompareResults } from './CompareResults';

const chunk = (id: string, title: string, score: number): SearchChunk => ({
  id,
  document_id: `d-${id}`,
  document_title: title,
  ord: 0,
  text: `text of ${id}`,
  score,
  metadata: {},
  dense_rank: null,
  keyword_rank: null,
  is_context: false,
});

describe('CompareResults (4.8)', () => {
  it('lists both searches side by side and marks what moved', () => {
    render(
      <CompareResults
        a={[chunk('a', 'Refunds', 0.9), chunk('b', 'Shipping', 0.5)]}
        b={[chunk('b', 'Shipping', 0.03), chunk('a', 'Refunds', 0.02), chunk('c', 'Returns', 0.01)]}
        labelA="As set"
        labelB="Keyword only"
      />,
    );
    expect(screen.getByText(/2 of the passages are in both/)).toBeTruthy();
    const keyword = screen.getByRole('region', { name: 'Keyword only' });
    expect(within(keyword).getByText('Up from 2')).toBeTruthy();
    expect(within(keyword).getByText('Only here')).toBeTruthy();
    const asSet = screen.getByRole('region', { name: 'As set' });
    expect(within(asSet).getByText('Up from 2')).toBeTruthy();
  });
});

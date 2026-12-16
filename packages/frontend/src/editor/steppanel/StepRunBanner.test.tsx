import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import type { NodeRunState } from '../run/run';
import { StepRunBanner } from './StepRunBanner';

const failed: NodeRunState = {
  status: 'failed',
  outputRef: null,
  durationMs: 4,
  stepStatus: 'failed',
  error: "Code node failed: KeyError: 'k'",
  startedAt: null,
};

describe('StepRunBanner — a Code step’s failing line', () => {
  it('takes you to the line while the code is still the code that ran', () => {
    const onRevealFailingLine = vi.fn();
    render(
      <StepRunBanner state={failed} failingLine={12} onRevealFailingLine={onRevealFailingLine} />,
    );
    fireEvent.click(screen.getByRole('button', { name: 'Go to line 12' }));
    expect(onRevealFailingLine).toHaveBeenCalled();
  });

  it('only says the number once the code has changed, and says why', () => {
    render(<StepRunBanner state={failed} failingLine={12} />);
    expect(screen.queryByRole('button', { name: /line 12/i })).toBeNull();
    expect(
      screen.getByText('On line 12 of the code as it ran — it has changed since.'),
    ).toBeInTheDocument();
  });

  it('says nothing about a line it does not know', () => {
    render(<StepRunBanner state={failed} />);
    expect(screen.queryByText(/line/i)).toBeNull();
  });
});

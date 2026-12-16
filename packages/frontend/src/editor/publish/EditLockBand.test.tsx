import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { EditLockBand } from './EditLockBand';

const lock = {
  held: false,
  holder: { user_id: 'u2', name: 'Alice' },
  acquired_at: null,
  renewed_at: '2026-10-25T10:00:00Z',
  stale: true,
};

describe('EditLockBand', () => {
  it('names the editor and takes over when allowed', () => {
    const onTakeOver = vi.fn();
    render(<EditLockBand lock={lock} canTakeOver takingOver={false} error={null} onTakeOver={onTakeOver} />);
    expect(screen.getByTestId('edit-lock-band')).toHaveTextContent('Alice is editing · read-only');
    expect(screen.getByTestId('edit-lock-band')).toHaveTextContent('last active');
    fireEvent.click(screen.getByRole('button', { name: 'Take over editing' }));
    expect(onTakeOver).toHaveBeenCalledOnce();
  });

  it('holds Take over back until the holder stops, and shows why it failed', () => {
    render(
      <EditLockBand
        lock={{ ...lock, stale: false, holder: null }}
        canTakeOver={false}
        takingOver={false}
        error="They are still editing"
        onTakeOver={vi.fn()}
      />,
    );
    expect(screen.getByTestId('edit-lock-band')).toHaveTextContent('Someone is editing');
    expect(screen.getByRole('button', { name: 'Take over editing' })).toBeDisabled();
    expect(screen.getByText('They are still editing')).toBeInTheDocument();
  });
});

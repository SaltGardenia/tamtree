import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { AskBubble } from './AskBubble';

describe('AskBubble', () => {
  it('opens Ask with no question when clicked', () => {
    const onOpen = vi.fn();
    render(<AskBubble onOpen={onOpen} />);

    fireEvent.click(screen.getByRole('button', { name: 'Open Ask' }));
    expect(onOpen).toHaveBeenCalledTimes(1);
    expect(onOpen).toHaveBeenCalledWith();
  });
});

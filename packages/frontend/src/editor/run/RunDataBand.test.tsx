import { fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { RunDataBand } from './RunDataBand';

const RUN = '01a18286-9cb5-7ebf-a0bc-44521cce5241';

describe('RunDataBand', () => {
  afterEach(() => sessionStorage.clear());

  it('says the draft is edited, not the run, and how to try a change on its data', () => {
    render(<RunDataBand runId={RUN} />);
    const band = screen.getByTestId('run-data-band');
    expect(band).toHaveTextContent('You’re editing the draft, not Run #ce5241');
    expect(band).toHaveTextContent('already ran and stays as it was');
    expect(band).toHaveTextContent('Test step or Continue from here');
  });

  it('switches back to the run as it ran', () => {
    const onViewAsRan = vi.fn();
    render(<RunDataBand runId={RUN} onViewAsRan={onViewAsRan} />);
    fireEvent.click(screen.getByRole('button', { name: 'View as it ran' }));
    expect(onViewAsRan).toHaveBeenCalledOnce();
  });

  it('hides for this run until the tab is closed, and shows again for another run', () => {
    const { unmount } = render(<RunDataBand runId={RUN} />);
    fireEvent.click(screen.getByRole('button', { name: 'Hide this' }));
    expect(screen.queryByTestId('run-data-band')).toBeNull();
    unmount();
    const again = render(<RunDataBand runId={RUN} />);
    expect(screen.queryByTestId('run-data-band')).toBeNull();
    again.unmount();
    render(<RunDataBand runId="01a18286-0000-7000-8000-000000aaaaaa" />);
    expect(screen.getByTestId('run-data-band')).toBeInTheDocument();
  });
});

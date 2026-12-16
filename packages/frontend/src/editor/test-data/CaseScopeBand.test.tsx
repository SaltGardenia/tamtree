import { fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, describe, expect, it } from 'vitest';

import { CaseScopeBand } from './CaseScopeBand';

function mount() {
  return render(
    <MemoryRouter>
      <CaseScopeBand caseName="rerere" caseId="c1" editHref="/evals/s1?case=c1" />
    </MemoryRouter>,
  );
}

describe('CaseScopeBand', () => {
  afterEach(() => sessionStorage.clear());

  it('says the test runs with its own settings, and links to edit them in Evals', () => {
    mount();
    const band = screen.getByTestId('case-scope-band');
    expect(band).toHaveTextContent('rerere');
    expect(band).toHaveTextContent('Test-only settings');
    expect(screen.getByRole('link', { name: 'Edit the test’s settings in Evals' })).toHaveAttribute(
      'href',
      '/evals/s1?case=c1',
    );
    // Read-only (evals-only test data): no switch edits the case from here.
    expect(screen.queryByRole('switch')).toBeNull();
  });

  it('hides for this case until the tab is closed', () => {
    const { unmount } = mount();
    fireEvent.click(screen.getByRole('button', { name: 'Hide this' }));
    expect(screen.queryByTestId('case-scope-band')).toBeNull();
    unmount();
    mount();
    expect(screen.queryByTestId('case-scope-band')).toBeNull();
  });
});

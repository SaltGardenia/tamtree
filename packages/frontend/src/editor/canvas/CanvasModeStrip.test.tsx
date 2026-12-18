import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { CanvasModeFrame, CanvasModeStrip } from './CanvasModeStrip';

describe('CanvasModeStrip', () => {
  it('says nothing on the plain draft — the normal state is not framed', () => {
    const { container } = render(
      <>
        <CanvasModeStrip mode={{ kind: 'draft' }} />
        <CanvasModeFrame mode={{ kind: 'draft' }} />
      </>,
    );
    expect(container).toBeEmptyDOMElement();
  });

  it('names a viewed run as read-only and switches to the draft on its data', () => {
    const onEditWithData = vi.fn();
    const onDraft = vi.fn();
    render(
      <>
        <CanvasModeStrip
          mode={{ kind: 'run-view', runLabel: 'Run #99c43e', version: 'draft' }}
          onEditWithData={onEditWithData}
          onDraft={onDraft}
        />
        <CanvasModeFrame mode={{ kind: 'run-view', runLabel: 'Run #99c43e', version: 'draft' }} />
      </>,
    );
    // What you can do leads, what you are on follows.
    expect(screen.getByText('Read-only')).toBeInTheDocument();
    expect(screen.getByTestId('canvas-mode-detail')).toHaveTextContent('Run #99c43e, as it ran on the draft');
    expect(screen.getByTestId('canvas-mode-frame')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'As it ran' })).toHaveAttribute('aria-pressed', 'true');
    fireEvent.click(screen.getByRole('button', { name: 'Edit with this data' }));
    expect(onEditWithData).toHaveBeenCalledOnce();
    fireEvent.click(screen.getByRole('button', { name: 'Exit to the draft' }));
    expect(onDraft).toHaveBeenCalledOnce();
  });

  it('says the draft is being edited, and which definition the run used', () => {
    const { rerender } = render(
      <CanvasModeStrip mode={{ kind: 'run-data', runLabel: 'Run #99c43e', version: 'v2' }} />,
    );
    expect(screen.getByText('Editing the draft')).toBeInTheDocument();
    expect(screen.queryByText('Live edits')).toBeNull();
    // A run's data is not a test.
    const detail = () => screen.getByTestId('canvas-mode-detail');
    expect(detail()).toHaveTextContent('with data from Run #99c43e (which ran v2)');

    rerender(<CanvasModeStrip mode={{ kind: 'run-data', runLabel: 'Run #99c43e', version: 'draft' }} />);
    expect(detail()).toHaveTextContent('with data from Run #99c43e (which ran the draft)');

    // Before the run's record loads, nothing is claimed about what it used.
    rerender(<CanvasModeStrip mode={{ kind: 'run-data', runLabel: 'Run #99c43e', version: '' }} />);
    expect(detail()).toHaveTextContent(/^· with data from Run #99c43e$/);
  });

  it('says how many steps differ from the run, and offers its version', () => {
    const onShowDifferences = vi.fn();
    const onStartFromVersion = vi.fn();
    render(
      <CanvasModeStrip
        mode={{ kind: 'run-data', runLabel: 'Run #99c43e', version: 'v2', stepsDiffer: 3 }}
        onShowDifferences={onShowDifferences}
        onStartFromVersion={onStartFromVersion}
      />,
    );
    expect(screen.getByText('3 steps differ')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Show differences' }));
    expect(onShowDifferences).toHaveBeenCalledOnce();
    fireEvent.click(screen.getByRole('button', { name: 'Start from v2 instead' }));
    expect(onStartFromVersion).toHaveBeenCalledOnce();
  });

  it('gives a crew run one face, and says what changed since it ran', () => {
    const onShowDifferences = vi.fn();
    const onStartFromVersion = vi.fn();
    render(
      <CanvasModeStrip
        mode={{ kind: 'run-view', runLabel: 'Run #71916a', version: 'v3', crew: true, stepsDiffer: 2 }}
        onShowDifferences={onShowDifferences}
        onStartFromVersion={onStartFromVersion}
        onDraft={vi.fn()}
      />,
    );
    expect(screen.queryByRole('group', { name: 'Canvas mode' })).toBeNull();
    expect(screen.getByText('2 changes since this run')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Show differences' }));
    expect(onShowDifferences).toHaveBeenCalledOnce();
    fireEvent.click(screen.getByRole('button', { name: 'Restore this crew' }));
    expect(onStartFromVersion).toHaveBeenCalledOnce();
    expect(screen.getByRole('button', { name: 'Exit to the draft' })).toBeInTheDocument();
  });

  it('says nothing about differences when the draft matches the run', () => {
    render(
      <CanvasModeStrip mode={{ kind: 'run-data', runLabel: 'Run #99c43e', version: 'v2', stepsDiffer: 0 }} />,
    );
    expect(screen.queryByText(/differ/)).toBeNull();
    expect(screen.queryByRole('button', { name: /Start from/ })).toBeNull();
  });

  it('names the test case the draft is tested with', () => {
    const onDraft = vi.fn();
    render(<CanvasModeStrip mode={{ kind: 'case', caseName: 'Ada, as it ran' }} onDraft={onDraft} />);
    expect(screen.getByText('Testing with “Ada, as it ran”')).toBeInTheDocument();
    // One face, so no switch — only the way out.
    expect(screen.queryByRole('group', { name: 'Canvas mode' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Exit to the draft' }));
    expect(onDraft).toHaveBeenCalledOnce();
  });

  /* A published version, read-only, with its three ways on. */
  it('names a viewed version, who published it, and offers restore, tests and back', () => {
    const onDraft = vi.fn();
    render(
      <CanvasModeStrip
        mode={{
          kind: 'version-view',
          version: 3,
          publishedAt: '2026-10-12T09:00:00Z',
          publishedBy: 'Alice',
        }}
        onDraft={onDraft}
      />,
    );
    const strip = screen.getByTestId('canvas-mode-strip');
    expect(strip).toHaveAttribute('data-mode', 'version-view');
    expect(strip).toHaveTextContent('v3, published');
    expect(strip).toHaveTextContent(/published .*12.* by Alice/);
    expect(strip).toHaveTextContent('Read-only');
    // Run tests on vN and Restore to draft are the
    // toolbar's now; the band keeps only the way back.
    expect(screen.queryByRole('button', { name: /Run tests on v3/ })).toBeNull();
    expect(screen.queryByRole('button', { name: /Restore to draft/ })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Back to draft' }));
    expect(onDraft).toHaveBeenCalledOnce();
  });

  it('offers Resume from the step a failed run ended at', () => {
    const onResume = vi.fn();
    render(
      <CanvasModeStrip
        mode={{ kind: 'run-data', runLabel: 'Run #e8f61d', version: 'draft' }}
        resumeFrom="render"
        onResume={onResume}
      />,
    );
    fireEvent.click(screen.getByTestId('canvas-mode-resume'));
    expect(onResume).toHaveBeenCalledOnce();
    expect(screen.getByTestId('canvas-mode-resume')).toHaveTextContent('Resume from render');
  });
});

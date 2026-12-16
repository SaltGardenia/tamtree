import { fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { NewWorkflowDialog } from './NewWorkflowDialog';

function setup(overrides: Partial<Parameters<typeof NewWorkflowDialog>[0]> = {}) {
  const props = {
    kind: 'pipeline' as const,
    onKindChange: vi.fn(),
    onCreate: vi.fn(),
    onClose: vi.fn(),
    creating: false,
    ...overrides,
  };
  const { container, rerender } = render(<NewWorkflowDialog {...props} />);
  return { props, container, rerender };
}

afterEach(() => vi.clearAllMocks());

describe('NewWorkflowDialog', () => {
  it('renders the pipeline selection', () => {
    const { container } = setup({ kind: 'pipeline' });
    expect(container.firstChild).toMatchSnapshot();
  });

  it('renders the crew selection', () => {
    const { container } = setup({ kind: 'crew' });
    expect(container.firstChild).toMatchSnapshot();
  });

  it('marks the selected card and previews both kinds', () => {
    setup({ kind: 'crew' });
    expect(screen.getByRole('button', { name: /AI crew/ })).toHaveAttribute(
      'aria-pressed',
      'true',
    );
    expect(screen.getByRole('button', { name: /Step by step/ })).toHaveAttribute(
      'aria-pressed',
      'false',
    );
    // Each card carries a mini-canvas thumbnail (inline SVG, no images).
    expect(document.querySelectorAll('svg')).toHaveLength(2);
    // The composition hint rides on the cards, so the choice reads as non-final.
    expect(screen.getByRole('button', { name: /AI crew/ })).toHaveAttribute('title', expect.stringMatching(/combine both later/i));
  });

  it('keeps the journey.spec button names and drives the callbacks', () => {
    const { props } = setup();
    fireEvent.click(screen.getByRole('button', { name: 'Create & open canvas' }));
    expect(props.onCreate).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByRole('button', { name: /Step by step/ }));
    expect(props.onKindChange).toHaveBeenCalledWith('pipeline');
  });

  it('offers the Templates page only when the caller wires it', () => {
    setup();
    expect(screen.queryByRole('button', { name: /start from a template/i })).toBeNull();
    const onBrowseTemplates = vi.fn();
    setup({ onBrowseTemplates });
    // A card with its own thumbnail and an explanation, not a bare link.
    const card = screen.getByRole('button', { name: /start from a template/i });
    expect(card).toHaveTextContent(/ready-made/i);
    expect(card.querySelector('svg')).not.toBeNull();
    fireEvent.click(card);
    expect(onBrowseTemplates).toHaveBeenCalledTimes(1);
  });

  // Every workflow used to be created as "Untitled
  // workflow" with no way to name it up front.
  describe('naming', () => {
    it('prefills a type-based default name', () => {
      setup({ kind: 'pipeline' });
      expect(screen.getByLabelText('Name')).toHaveValue('New pipeline');
    });

    it('creates with the typed name, not the default', () => {
      const { props } = setup({ kind: 'crew' });
      fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Support triage' } });
      fireEvent.click(screen.getByRole('button', { name: 'Create & open canvas' }));
      expect(props.onCreate).toHaveBeenCalledWith('Support triage', false, null);
    });

    it('selects the name on focus, so typing replaces it in one gesture', () => {
      setup();
      const input = screen.getByLabelText('Name') as HTMLInputElement;
      const select = vi.spyOn(input, 'select');
      fireEvent.focus(input);
      expect(select).toHaveBeenCalled();
    });

    it('submits on Enter without a separate click', () => {
      const { props, container } = setup();
      fireEvent.submit(container.querySelector('form')!);
      expect(props.onCreate).toHaveBeenCalledWith('New pipeline', true, null);
    });

    it('does not create with a blank name', () => {
      const { props } = setup();
      fireEvent.change(screen.getByLabelText('Name'), { target: { value: '   ' } });
      expect(screen.getByRole('button', { name: 'Create & open canvas' })).toBeDisabled();
      fireEvent.submit(screen.getByLabelText('Name').closest('form')!);
      expect(props.onCreate).not.toHaveBeenCalled();
    });

    it('swaps the default when the kind changes an untouched name', () => {
      const { rerender } = setup({ kind: 'pipeline' });
      expect(screen.getByLabelText('Name')).toHaveValue('New pipeline');
      rerender(
        <NewWorkflowDialog
          kind="crew"
          onKindChange={vi.fn()}
          onCreate={vi.fn()}
          onClose={vi.fn()}
          creating={false}
        />,
      );
      expect(screen.getByLabelText('Name')).toHaveValue('New crew');
    });

    it('keeps a hand-typed name when the kind changes', () => {
      const { rerender } = setup({ kind: 'pipeline' });
      fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Support triage' } });
      rerender(
        <NewWorkflowDialog
          kind="crew"
          onKindChange={vi.fn()}
          onCreate={vi.fn()}
          onClose={vi.fn()}
          creating={false}
        />,
      );
      expect(screen.getByLabelText('Name')).toHaveValue('Support triage');
    });
  });
});

describe('NewWorkflowDialog folder (authz)', () => {
  const folders = [
    { id: 'ops', name: 'Operations', parent_id: null, project_id: 'p1', created_at: '', updated_at: '' },
  ];
  const projects = [{ id: 'p1', name: 'Support', description: null, created_at: '', updated_at: '' }];

  it('offers no folder picker in a workspace without folders', () => {
    setup();
    expect(screen.queryByRole('combobox', { name: 'Folder' })).toBeNull();
  });

  it('creates unfiled by default', () => {
    const { props } = setup({ folders, projects });
    fireEvent.click(screen.getByRole('button', { name: 'Create & open canvas' }));
    expect(props.onCreate).toHaveBeenCalledWith('New pipeline', true, null);
  });

  it('files the workflow in the chosen folder, naming its project', async () => {
    const { props } = setup({ folders, projects });
    fireEvent.click(screen.getByRole('combobox', { name: 'Folder' }));
    fireEvent.click(await screen.findByRole('option', { name: 'Operations · Support' }));
    fireEvent.click(screen.getByRole('button', { name: 'Create & open canvas' }));
    expect(props.onCreate).toHaveBeenCalledWith('New pipeline', true, 'ops');
  });
});

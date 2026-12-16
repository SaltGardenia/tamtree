import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import {
  activateAfterPublish,
  activationOnGateSettled,
  publishDialogTitle,
  PublishNoteDialog,
  type PublishNoteDialogProps,
} from './PublishNoteDialog';

function mount(overrides: Partial<PublishNoteDialogProps> = {}) {
  const props: PublishNoteDialogProps = {
    isOpen: true,
    onClose: vi.fn(),
    note: '',
    onNoteChange: vi.fn(),
    publishedVersion: 12,
    isActive: true,
    changeCount: 5,
    triggerNames: ['Schedule', 'Webhook'],
    onPublish: vi.fn(),
    ...overrides,
  };
  render(<PublishNoteDialog {...props} />);
  return props;
}

const activateBox = () => screen.getByRole('checkbox', { name: /Activate after publishing/ });

describe('PublishNoteDialog', () => {
  it('names the changes and the version it publishes as', () => {
    mount();
    expect(screen.getByText('Publish 5 changes as v13')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Publish v13' })).toBeInTheDocument();
  });

  it('first publish: ticked by default, and publishing activates', () => {
    const props = mount({ publishedVersion: 0, isActive: false, changeCount: null });
    expect(screen.getByText('Publish as v1')).toBeInTheDocument();
    expect(activateBox()).toBeChecked();
    expect(screen.getByText('Schedule and Webhook will run v1.')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Publish v1' }));
    expect(props.onPublish).toHaveBeenCalledWith(true);
  });

  it('a later publish while inactive starts unticked, and can be ticked', () => {
    const props = mount({ isActive: false });
    expect(activateBox()).not.toBeChecked();
    expect(screen.getByText('Schedule and Webhook won’t fire until you activate.')).toBeInTheDocument();
    fireEvent.click(activateBox());
    fireEvent.click(screen.getByRole('button', { name: 'Publish v13' }));
    expect(props.onPublish).toHaveBeenCalledWith(true);
  });

  it('a later publish while active starts ticked', () => {
    mount({ isActive: true });
    expect(activateBox()).toBeChecked();
  });

  it('asks nothing when the version has no trigger that fires by itself', () => {
    const props = mount({ triggerNames: [] });
    expect(screen.queryByRole('checkbox')).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Publish v13' }));
    expect(props.onPublish).toHaveBeenCalledWith(null);
  });
});

describe('publishDialogTitle', () => {
  it('counts one change in the singular, and drops an unknown count', () => {
    expect(publishDialogTitle(4, 1)).toBe('Publish 1 change as v4');
    expect(publishDialogTitle(4, 0)).toBe('Publish as v4');
    expect(publishDialogTitle(1, null)).toBe('Publish as v1');
  });
});

describe('activateAfterPublish', () => {
  it('calls only to change the current state', () => {
    expect(activateAfterPublish(true, false)).toBe(true);
    expect(activateAfterPublish(false, true)).toBe(false);
    expect(activateAfterPublish(true, true)).toBeNull();
    expect(activateAfterPublish(false, false)).toBeNull();
    expect(activateAfterPublish(null, false)).toBeNull();
  });
});

describe('activationOnGateSettled (gated publish)', () => {
  it('activates once the gate reports published', () => {
    expect(activationOnGateSettled(true, 'published')).toEqual({ next: true, notActivated: false });
  });

  it('does not activate a blocked version, and says so', () => {
    expect(activationOnGateSettled(true, 'blocked')).toEqual({ next: null, notActivated: true });
  });

  it('a held deactivation is dropped quietly when the gate blocks', () => {
    expect(activationOnGateSettled(false, 'blocked')).toEqual({ next: null, notActivated: false });
  });

  it('does nothing when no answer was held', () => {
    expect(activationOnGateSettled(null, 'published')).toEqual({ next: null, notActivated: false });
  });
});

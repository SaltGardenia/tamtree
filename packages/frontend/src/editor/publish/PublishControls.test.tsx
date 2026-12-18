import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { diffDefinitions, type FlowGraph } from '../history/diff';
import { draftChangeCount, PublishControls, type PublishControlsProps } from './PublishControls';

function mount(overrides: Partial<PublishControlsProps> = {}) {
  const props: PublishControlsProps = {
    publishedVersion: 0,
    publishPending: false,
    onPublish: vi.fn(),
    ...overrides,
  };
  render(<PublishControls {...props} />);
  return props;
}

/** Publish is the verb alone; live status and Active are
 *  `LiveStatusChip`'s. */
describe('PublishControls', () => {
  it('reads Publish… before the first publish, and publishes on click', () => {
    const props = mount();
    const button = screen.getByRole('button', { name: 'Publish' });
    expect(button).toHaveTextContent('Publish…');
    fireEvent.click(button);
    expect(props.onPublish).toHaveBeenCalledTimes(1);
  });

  it('counts the draft’s changes as a badge once published', () => {
    mount({ publishedVersion: 2, changeCount: 3 });
    // The accessible name stays "Publish"; the count is the badge's and the title's.
    const button = screen.getByRole('button', { name: 'Publish' });
    expect(button).not.toHaveTextContent('Publish…');
    expect(screen.getByTestId('publish-change-count')).toHaveTextContent('3');
    expect(button.parentElement).toHaveAttribute('title', '3 changes since v2, which is live');
  });

  it('draws no badge while the count is unknown, or before the first publish', () => {
    mount({ publishedVersion: 2, changeCount: null });
    expect(screen.queryByTestId('publish-change-count')).toBeNull();
  });

  it('disables Publish while a gate runs, and says why', () => {
    mount({ publishedVersion: 1, publishStatus: 'pending_gate', changeCount: 2 });
    const button = screen.getByRole('button', { name: /Gating…/ });
    expect(button).toBeDisabled();
    expect(button.parentElement?.getAttribute('title')).toMatch(/promotion gate is running/);
  });

  it('keeps Publish enabled after a blocked gate, and says what happened', () => {
    mount({ publishedVersion: 1, publishStatus: 'blocked', changeCount: 1 });
    const button = screen.getByRole('button', { name: 'Publish' });
    expect(button).toBeEnabled();
    expect(button.parentElement?.getAttribute('title')).toMatch(/did not meet its eval-gate threshold/);
  });

  it('disables Publish with the lint reason as its title', () => {
    mount({ publishBlockedReason: 'The crew has no lead' });
    const button = screen.getByRole('button', { name: 'Publish' });
    expect(button).toBeDisabled();
    expect(button.parentElement).toHaveAttribute('title', 'The crew has no lead');
  });
});

describe('draftChangeCount', () => {
  const live: FlowGraph = {
    nodes: [
      { id: 'start', type: 'tamtree.manual_trigger', params: {} },
      { id: 'greet', type: 'tamtree.set', params: { fields: { greeting: 'hello' } } },
      { id: 'bye', type: 'tamtree.set', params: {} },
    ],
    connections: [
      { from_node: 'start', from_port: 'main', to_node: 'greet', to_port: 'main' },
      { from_node: 'greet', from_port: 'main', to_node: 'bye', to_port: 'main' },
    ],
  } as FlowGraph;

  it('is zero for an untouched draft', () => {
    expect(draftChangeCount(diffDefinitions(live, live))).toBe(0);
  });

  it('counts changed steps plus changed connections', () => {
    const draft = {
      // `greet` edited, `bye` removed, `shout` added …
      nodes: [
        live.nodes[0],
        { ...live.nodes[1], params: { fields: { greeting: 'hi' } } },
        { id: 'shout', type: 'tamtree.set', params: {} },
      ],
      // … one connection gone with `bye`, one added to `shout`.
      connections: [
        live.connections[0],
        { from_node: 'greet', from_port: 'main', to_node: 'shout', to_port: 'main' },
      ],
    } as FlowGraph;
    expect(draftChangeCount(diffDefinitions(live, draft))).toBe(5);
  });
});

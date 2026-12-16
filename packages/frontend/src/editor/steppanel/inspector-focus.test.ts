import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import {
  FACET_FLASH_CLASS,
  FACET_FLASH_MS,
  MEMBER_FACET_ANCHORS,
  focusMemberFacet,
  scrollParent,
  scrollWithin,
} from './inspector-focus';

/** A stand-in inspector: the scrolling panel body `MemberInspector` renders,
 *  with one element per facet anchor inside it. The `overflow-y-auto` class is
 *  load-bearing — it is what `scrollParent` looks for. */
function mountInspector(): HTMLElement {
  const root = document.createElement('div');
  const body = document.createElement('div');
  body.className = 'flex min-h-0 min-w-0 flex-col overflow-y-auto p-4';
  for (const id of Object.values(MEMBER_FACET_ANCHORS)) {
    const field = document.createElement('div');
    field.id = id;
    // Nothing may call this: reaching a control must move the panel and only
    // the panel, and `scrollIntoView` scrolls every scrollable ancestor —
    // including the `overflow-hidden` editor grid. Spied so the test fails if
    // it comes back.
    field.scrollIntoView = vi.fn();
    body.append(field);
  }
  root.append(body);
  document.body.append(root);
  return root;
}

beforeEach(() => vi.useFakeTimers());
afterEach(() => {
  vi.useRealTimers();
  document.body.replaceChildren();
});

describe('focusMemberFacet', () => {
  it('scrolls the facet’s control into view and flashes it', () => {
    const root = mountInspector();
    const element = focusMemberFacet('tools', root);

    expect(element?.id).toBe(MEMBER_FACET_ANCHORS.tools);
    expect(element?.classList.contains(FACET_FLASH_CLASS)).toBe(true);
    // The panel's own container was scrolled — jsdom has no layout, so every
    // offset is 0 and the assertion that carries weight is the negative one
    // below: the element itself was never asked to scroll its ancestors.
    expect(scrollParent(element!)?.className).toContain('overflow-y-auto');
    expect(element?.scrollIntoView).not.toHaveBeenCalled();
  });

  it('never scrolls the element’s ancestors at large', () => {
    // The bug: `scrollIntoView`'s default `inline: 'nearest'` walks up and
    // scrolls the `overflow-hidden` editor grid, which slid the whole editor
    // sideways and took the left column off-screen. A facet tile is a reveal
    // inside a panel; it is not allowed to move the workflow.
    const root = mountInspector();
    for (const facet of Object.keys(MEMBER_FACET_ANCHORS) as (keyof typeof MEMBER_FACET_ANCHORS)[]) {
      const element = focusMemberFacet(facet, root);
      expect(element?.scrollIntoView).not.toHaveBeenCalled();
    }
  });

  it('flashes without a scroll when the control is not inside a scrolling panel', () => {
    // A caller with no panel around it is a no-op scroll, never a throw.
    const bare = document.createElement('div');
    const field = document.createElement('div');
    field.id = MEMBER_FACET_ANCHORS.model;
    bare.append(field);
    document.body.append(bare);

    const element = focusMemberFacet('model', bare);
    expect(element).toBe(field);
    expect(element?.classList.contains(FACET_FLASH_CLASS)).toBe(true);
  });

  it('drops the flash again once it has been seen', () => {
    const root = mountInspector();
    const element = focusMemberFacet('skills', root)!;

    vi.advanceTimersByTime(FACET_FLASH_MS);
    expect(element.classList.contains(FACET_FLASH_CLASS)).toBe(false);
  });

  it('restarts the flash when the same tile is clicked again mid-flash', () => {
    // Without a per-element timer the first activation's timeout would strip the
    // class part-way through the second flash.
    const root = mountInspector();
    const element = focusMemberFacet('persona', root)!;

    vi.advanceTimersByTime(FACET_FLASH_MS - 100);
    focusMemberFacet('persona', root);
    vi.advanceTimersByTime(200);
    expect(element.classList.contains(FACET_FLASH_CLASS)).toBe(true);

    vi.advanceTimersByTime(FACET_FLASH_MS);
    expect(element.classList.contains(FACET_FLASH_CLASS)).toBe(false);
  });

  it('is a no-op when the inspector is not mounted', () => {
    expect(focusMemberFacet('model', document.createElement('div'))).toBeNull();
    expect(focusMemberFacet('model', null)).toBeNull();
  });

  it('has an anchor for every member facet', () => {
    // The Record's key type enforces this at compile time; the assertion keeps
    // it true for anyone reading the ids as data.
    expect(Object.keys(MEMBER_FACET_ANCHORS)).toEqual([
      'model',
      'tools',
      'skills',
      'persona',
      'guardrails',
    ]);
  });
});

describe('scrollWithin', () => {
  it('scrolls the container it was handed, and never below zero', () => {
    const container = document.createElement('div');
    const target = document.createElement('div');
    container.append(target);
    // jsdom reports 0 for every offset, so this is the clamp under test — a
    // target above its container must not produce a negative scrollTop.
    scrollWithin(container, target);
    expect(container.scrollTop).toBe(0);
  });
});

import '@testing-library/jest-dom/vitest';

import { cleanup } from '@testing-library/react';
import { afterEach } from 'vitest';

// vitest globals are off, so testing-library's automatic cleanup never
// registers itself — unmount between tests here instead.
afterEach(cleanup);

// jsdom implements no layout, so `scrollIntoView` is simply absent. Components
// that scroll a section into view (the agent config drawer) would throw on
// mount without this no-op; tests that care spy on it.
if (!Element.prototype.scrollIntoView) Element.prototype.scrollIntoView = () => {};

// jsdom has no IntersectionObserver at all (no layout, so "is this on
// screen" is meaningless to it). The lazy sections (`useInView`) need one to
// even mount, so default every test to "already in view" — same spirit as
// the scrollIntoView shim above: jsdom has no real viewport, so pretend
// everything is already positioned in it. A test that specifically wants to
// exercise the not-yet-in-view state stubs its own controllable mock instead
// (see ActivityFeed.test.tsx's "" describe block).
if (!('IntersectionObserver' in globalThis)) {
  class ImmediateIntersectionObserver implements IntersectionObserver {
    readonly root = null;
    readonly rootMargin = '';
    readonly scrollMargin = '';
    readonly thresholds: ReadonlyArray<number> = [];
    constructor(private readonly callback: IntersectionObserverCallback) {}
    observe(target: Element) {
      this.callback(
        [{ isIntersecting: true, target } as IntersectionObserverEntry],
        this,
      );
    }
    unobserve() {}
    disconnect() {}
    takeRecords(): IntersectionObserverEntry[] {
      return [];
    }
  }
  globalThis.IntersectionObserver = ImmediateIntersectionObserver as unknown as typeof IntersectionObserver;
}

// Same story again for ResizeObserver, which jsdom also lacks: with no layout
// there is nothing whose size could change. Radix's Slider (the
// "Keywords <-> Meaning" control) measures its own thumb through
// `react-use-size` and throws on mount without one. A no-op is the honest shim
// — never firing means "nothing ever resized", which is exactly true in jsdom.
// A test needing real dimensions has to assert on props rather than geometry.
if (!('ResizeObserver' in globalThis)) {
  class NoopResizeObserver implements ResizeObserver {
    observe() {}
    unobserve() {}
    disconnect() {}
  }
  globalThis.ResizeObserver = NoopResizeObserver as unknown as typeof ResizeObserver;
}

// And once more for `DOMMatrixReadOnly`, which jsdom also lacks. React Flow
// reads the viewport's zoom out of its computed `transform` when it measures a
// node that has just appeared — which is exactly what expanding a sub-workflow
// frame does, so without this any test that expands one dies inside
// `updateNodeInternals` rather than in anything it was written to check.
//
// Only `m22` is read, and jsdom computes no styles, so the transform string is
// always empty and the honest answer is the identity matrix. A test that needs
// a real zoom asserts on React Flow's own state, not on this.
if (!('DOMMatrixReadOnly' in globalThis)) {
  class IdentityDOMMatrixReadOnly {
    readonly m11 = 1;
    readonly m22 = 1;
    readonly a = 1;
    readonly d = 1;
  }
  globalThis.DOMMatrixReadOnly =
    IdentityDOMMatrixReadOnly as unknown as typeof DOMMatrixReadOnly;
}

// jsdom's `Range` has no layout methods either. The rich-text editor (Tiptap /
// ProseMirror) measures a text range when it scrolls the cursor into view, so
// focusing it with content (Ask's drawer opening on a question) throws an
// uncaught error without these. With no layout, an empty rect list and a zero
// rect are the honest answer.
if (typeof Range !== 'undefined') {
  if (!Range.prototype.getClientRects) {
    Range.prototype.getClientRects = () =>
      Object.assign([], { item: () => null }) as unknown as DOMRectList;
  }
  if (!Range.prototype.getBoundingClientRect) {
    Range.prototype.getBoundingClientRect = () => new DOMRect();
  }
}

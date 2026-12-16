/**
 * inspector-focus — where a member read-through tile lands when the facet is
 * the member's own. An inherited facet opens the agent config
 * drawer; an inline one has no page behind it, so the tile instead scrolls the
 * member inspector to the control that edits it and flashes it, which is the
 * in-canvas equivalent of the drawer's scroll-to-anchor.
 *
 * Pure DOM, React-free: the mapping and the scroll/flash are unit-tested
 * here so `MemberInspector` only has to render the ids and fire the effect.
 *
 * It also owns `scrollWithin`, the scroll primitive both this and the agent
 * config drawer reach a control by — see that function for why neither of them
 * may use `scrollIntoView`.
 */

import type { MemberFacet } from '../members/member-readthrough';

/** The DOM id `MemberInspector` renders on each facet's control group. Sibling
 *  of `AGENT_SECTION_ANCHORS` — same "a tile can never point at a control that
 *  isn't there" guarantee, enforced by the record's key type. */
export const MEMBER_FACET_ANCHORS: Record<MemberFacet, string> = {
  model: 'member-model',
  tools: 'member-tools',
  skills: 'member-skills',
  persona: 'member-persona',
  guardrails: 'member-guardrails',
};

/** How long the flash lingers. Long enough to catch the eye after the scroll
 *  settles, short enough not to read as a selected state. */
export const FACET_FLASH_MS = 1200;

/** The class that draws the flash ring (`tamtree.css` utility set). */
export const FACET_FLASH_CLASS = 'ring-[3px]';
const FACET_FLASH_CLASSES = [FACET_FLASH_CLASS, 'ring-brand-soft-2', 'rounded-md'];

/**
 * Scroll `container` so `target` sits at its top — and scroll **nothing else**.
 *
 * `scrollIntoView` cannot be used here, and the reason is its default
 * `inline: 'nearest'`: it walks up from the element and scrolls every
 * scrollable ancestor it finds until the element is in view. The editor grid
 * two levels above these panels is `overflow-hidden`, which is scrollable to
 * script even though nothing can drag it — so the instant a panel overflowed
 * its track by a pixel, revealing a facet scrolled the *editor* sideways and
 * carried the left column off-screen. The panel had moved the workflow.
 *
 * Writing `scrollTop` names the one element that owns the scrollbar, so the
 * reveal can only ever move the panel. Offsets rather than rects because they
 * are already relative to the offset parent and need no viewport arithmetic;
 * in jsdom every one of them is 0, which lands on `scrollTop = 0` — a no-op,
 * not a throw.
 */
export function scrollWithin(container: HTMLElement, target: HTMLElement): void {
  container.scrollTop = Math.max(0, target.offsetTop - container.offsetTop);
}

/** The nearest ancestor that scrolls its own overflow — the panel body a facet
 *  control is rendered inside. `null` when the control is not in one, which is
 *  a caller with no panel around it rather than an error. */
export function scrollParent(element: HTMLElement): HTMLElement | null {
  for (let node = element.parentElement; node; node = node.parentElement) {
    if (node.classList.contains('overflow-y-auto') || node.classList.contains('overflow-auto')) {
      return node;
    }
  }
  return null;
}

/** Per-element flash timers, so re-activating a facet restarts its flash rather
 *  than letting the first activation's timeout strip the class mid-flash. */
const flashTimers = new WeakMap<HTMLElement, ReturnType<typeof setTimeout>>();

/**
 * Scroll the member inspector to `facet` and flash it. Returns the element it
 * acted on, or `null` when the control is not mounted — a caller that hasn't
 * rendered the inspector yet is a no-op, never a throw.
 */
export function focusMemberFacet(
  facet: MemberFacet,
  root: ParentNode | null = typeof document === 'undefined' ? null : document,
): HTMLElement | null {
  return flashAnchor(MEMBER_FACET_ANCHORS[facet], root);
}

/** The member panel's *Based on* field, which ⋯ → Change agent… brings into
 *  view (canvas-replace-step item 1, crews). */
export const MEMBER_AGENT_ANCHOR = 'member-agent';

/** Scroll the inspector to the element with DOM id `anchor` and flash it.
 *  `focusMemberFacet` for any anchor. */
export function flashAnchor(
  anchor: string,
  root: ParentNode | null = typeof document === 'undefined' ? null : document,
): HTMLElement | null {
  const element = root?.querySelector<HTMLElement>(`#${anchor}`) ?? null;
  if (!element) return null;
  /* The inspector's own scroll container, never the element's ancestors at
     large — `scrollWithin` above says why. No container (the control is not
     inside a scrolling panel) means there is nothing to scroll, and the flash
     alone still does its job. */
  const container = scrollParent(element);
  if (container) scrollWithin(container, element);
  element.classList.add(...FACET_FLASH_CLASSES);
  const previous = flashTimers.get(element);
  if (previous !== undefined) clearTimeout(previous);
  flashTimers.set(
    element,
    setTimeout(() => {
      element.classList.remove(...FACET_FLASH_CLASSES);
      flashTimers.delete(element);
    }, FACET_FLASH_MS),
  );
  return element;
}

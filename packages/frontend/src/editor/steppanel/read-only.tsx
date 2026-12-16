/**
 * A step panel you can read but not change — a past run viewed as it ran, or
 * the flow while a composer turn is editing it.
 *
 * **Why not `inert`.** The panel used to take its whole body out of reach with
 * `inert` and dim it. That held edits, but it also held *reading*: a collapsed
 * group (Error handling & retries) could not be opened, a key/value card could
 * not be flipped to its JSON, a long value could not be selected and copied.
 * The settings were on screen and still unknowable. Read-only has to mean
 * "look, don't touch", not "don't look".
 *
 * **The two halves.**
 * 1. `ReadOnlyProvider` / `useReadOnly` — the editing surfaces that are not
 *    form fields opt out of editing themselves: the CodeMirror views go
 *    `readOnly`, the pill inputs stop being `contentEditable`, and a focused
 *    field no longer claims the insert target (or the Input pane would write
 *    into it).
 * 2. `useReadOnlyGuard` — one guard on the body for everything else, rather
 *    than a `disabled` threaded into every control of every node type's panel.
 *    Text inputs become `readonly` (still focusable, selectable, copyable);
 *    every other control is refused at the capture phase, *except* the ones
 *    that only change what you are looking at (`isViewControl`).
 */

import { Lock } from 'lucide-react';
import { createContext, useContext, useEffect, type ReactNode, type RefObject } from 'react';

import { noticeBox, noticeInk } from '../../components/ui';
import { cn } from '../../lib/ui/utils';

const ReadOnlyContext = createContext(false);

export function ReadOnlyProvider({ readOnly, children }: { readOnly: boolean; children: ReactNode }) {
  return <ReadOnlyContext.Provider value={readOnly}>{children}</ReadOnlyContext.Provider>;
}

/** True inside a read-only step panel. Context, not DOM, so it reaches the
 *  surfaces portalled out of the body (the ⌘E code workspace). */
export function useReadOnly(): boolean {
  return useContext(ReadOnlyContext);
}

/** The band above a read-only panel's fields, shaped like the test-case band
 *  (`CaseScopeBand`) beside it: what the panel is, in its heading, so nobody
 *  types into a field before learning it will not take; then why. */
export function ReadOnlyBand({ note }: { note: ReactNode }) {
  return (
    <div
      // Info on the `Notice` scale: it explains, and there is nothing to act on.
      className={cn('flex flex-col gap-1.5 rounded border px-3 py-2 text-sm', noticeBox('info'))}
      role="note"
      data-testid="read-only-band"
    >
      <p className={cn('flex items-center gap-2 font-semibold', noticeInk('info'))}>
        <Lock size={14} aria-hidden />
        Read-only view
      </p>
      <p className="text-xs text-ink-2">Values are shown as they are set and can’t be changed here.</p>
      <p className="text-xs text-ink-2">{note}</p>
    </div>
  );
}

/** Fired on `window` when the guard holds back an edit, so the canvas's
 *  read-only pill (ReadOnlyCanvasPill) can say why where the person is looking.
 *  Only a read-only *view* mounts a listener; during a Composer turn the same
 *  refusal stays silent, as before. */
export const READ_ONLY_REFUSED = 'tamtree:read-only-refused';

export function announceReadOnlyRefusal() {
  window.dispatchEvent(new Event(READ_ONLY_REFUSED));
}

/** Opt a control in as a view switch the heuristics below would not catch. */
export const READ_ONLY_OK = { 'data-readonly-ok': '' } as const;

const CONTROL_SELECTOR = [
  'button',
  'select',
  'a[href]',
  'input[type="checkbox"]',
  'input[type="radio"]',
  'input[type="range"]',
  'input[type="file"]',
  'input[type="color"]',
  '[role="button"]',
  '[role="switch"]',
  '[role="checkbox"]',
  '[role="radio"]',
  '[role="combobox"]',
  '[role="menuitem"]',
  '[role="option"]',
  '[role="slider"]',
  '[role="tab"]',
  'summary',
].join(',');

const TEXT_FIELD_SELECTOR = 'input:not([type]),input[type="text"],input[type="number"],input[type="search"],input[type="url"],input[type="email"],input[type="password"],input[type="tel"],textarea';

/** Controls that change what is shown, never what is saved: a `<details>`
 *  summary, a tab, a link, a plain disclosure (expanded state but no popup —
 *  a menu or select trigger carries `aria-haspopup`), or one opted in. */
function isViewControl(el: Element): boolean {
  if (el.closest('[data-readonly-ok]')) return true;
  const tag = el.tagName;
  if (tag === 'SUMMARY' || tag === 'A') return true;
  if (el.getAttribute('role') === 'tab') return true;
  return el.hasAttribute('aria-expanded') && !el.hasAttribute('aria-haspopup');
}

/** The control an event landed on, if the guard should refuse it. */
function blockedControl(target: EventTarget | null, root: HTMLElement): Element | null {
  if (!(target instanceof Element)) return null;
  const control = target.closest(CONTROL_SELECTOR);
  if (!control || !root.contains(control)) return null;
  return isViewControl(control) ? null : control;
}

const ACTIVATING_KEYS = new Set([' ', 'Enter', 'ArrowUp', 'ArrowDown', 'ArrowLeft', 'ArrowRight', 'Home', 'End', 'PageUp', 'PageDown']);

export function useReadOnlyGuard(ref: RefObject<HTMLElement | null>, readOnly: boolean) {
  useEffect(() => {
    const root = ref.current;
    if (!readOnly || !root) return;

    /* Text fields: `readonly` rather than a refused keystroke, so the caret,
       selection and copy all still work. Marked, so lifting the guard removes
       only what it added; re-applied as the body re-renders. */
    const lock = () => {
      root.querySelectorAll<HTMLInputElement | HTMLTextAreaElement>(TEXT_FIELD_SELECTOR).forEach((field) => {
        if (field.readOnly) return;
        field.readOnly = true;
        field.dataset.readonlyGuard = '';
      });
    };
    lock();
    const observer = new MutationObserver(lock);
    observer.observe(root, { childList: true, subtree: true });

    const refuse = (event: Event) => {
      event.preventDefault();
      event.stopPropagation();
      announceReadOnlyRefusal();
    };
    const onPointer = (event: Event) => {
      if (blockedControl(event.target, root)) refuse(event);
    };
    const onKey = (event: KeyboardEvent) => {
      if (ACTIVATING_KEYS.has(event.key) && blockedControl(event.target, root)) {
        refuse(event);
        return;
      }
      /* Typing into a field the guard made `readonly`: the browser already
         drops the keystroke, so it is not refused here — only answered. */
      const typed = event.key.length === 1 || event.key === 'Backspace' || event.key === 'Delete';
      if (
        typed &&
        !event.metaKey &&
        !event.ctrlKey &&
        event.target instanceof HTMLElement &&
        'readonlyGuard' in event.target.dataset
      ) {
        announceReadOnlyRefusal();
      }
    };
    /* Whatever still reaches an editable surface — a contentEditable this
       module was not told about, a drop, a paste. */
    const onEdit = (event: Event) => {
      if (event.target instanceof Element && event.target.closest('[contenteditable="true"],input,textarea')) {
        refuse(event);
      }
    };
    const onDragStart = (event: Event) => refuse(event);

    const listeners: [string, EventListener][] = [
      ['pointerdown', onPointer],
      ['mousedown', onPointer],
      ['click', onPointer],
      ['keydown', onKey as EventListener],
      ['beforeinput', onEdit],
      ['paste', onEdit],
      ['cut', onEdit],
      ['drop', onEdit],
      ['dragstart', onDragStart],
    ];
    for (const [type, listener] of listeners) root.addEventListener(type, listener, true);

    return () => {
      observer.disconnect();
      for (const [type, listener] of listeners) root.removeEventListener(type, listener, true);
      root.querySelectorAll<HTMLInputElement | HTMLTextAreaElement>('[data-readonly-guard]').forEach((field) => {
        field.readOnly = false;
        delete field.dataset.readonlyGuard;
      });
    };
  }, [ref, readOnly]);
}

/**
 * ⌘K on the canvas — the keyboard route to everything the editor can do.
 *
 * The canvas accumulated a lot of controls across this redesign: a library
 * rail, a minimap, zoom furniture, Fit, Focus, a step picker, a test run. All
 * of them are somewhere on screen, and none of them are anywhere near your
 * hands while you are building. This is the one surface that reaches all of
 * them without moving the mouse, plus the thing the mouse is genuinely bad at:
 * jumping to a step by name in a flow of forty.
 *
 * ## What it is not
 *
 * It is **not** a second step picker. "Add a step" here opens the picker, the
 * same one the rail's "More" tile and an edge's "+" open — three doors, one
 * room. And typing something that matches no command hands the query straight
 * to the picker rather than dead-ending, because "I typed a word and pressed
 * Enter" should never mean nothing.
 *
 * ## Ownership of ⌘K
 *
 * Scoped to the editor by construction — this only mounts inside the canvas,
 * so the listener cannot exist anywhere else. The topbar's ⌘K chip is
 * decorative (it labels a search that was never wired) and drops its shortcut
 * hint on editor routes rather than claiming a key it does not handle.
 *
 * Commands are supplied, never derived here: `FlowCanvas` knows what is
 * possible right now — whether a run is in flight, whether a step is selected —
 * and this renders and filters what it is given.
 */

import { useEffect, useMemo, useRef, useState } from 'react';

import { useBodyScrollLock } from '../lib/ui/scroll-lock';
import { useDialogStack } from '../lib/ui/dialog-stack';
import { useFocusTrap } from '../lib/ui/focus-trap';
import { cn } from '../lib/ui/utils';

export interface Command {
  id: string;
  /** Section heading it appears under. Sections render in first-seen order. */
  group: string;
  label: string;
  /** Secondary text on the right — a step's type, a shortcut. */
  hint?: string;
  /** Why it can't be run right now. Shown, and Enter refuses it. */
  disabledReason?: string | null;
  run: () => void;
}

export interface CommandPaletteProps {
  open: boolean;
  onClose: () => void;
  commands: Command[];
  /** Hands an unmatched query to the step picker. Without it, no-match is a
   *  dead end and Enter does nothing. */
  onSearchSteps?: (query: string) => void;
  /** Hands the query to the app's global search (the canvas
   *  keeps ⌘K, and this row is the way out to everything else). Shown as the
   *  last row once something is typed; `⌘↵` takes it from anywhere. With no
   *  matching command, plain Enter still goes to the step picker. */
  onSearchEverywhere?: (query: string) => void;
}

const SEARCH_EVERYWHERE = 'search-everywhere';

/** Case-insensitive substring over the label and its section — "lib" finds
 *  "Toggle node library", "step" finds everything under "Steps". Nothing
 *  fuzzier: a fuzzy match that reorders results under the cursor is how you
 *  press Enter on the wrong thing. */
function matches(command: Command, query: string): boolean {
  const needle = query.trim().toLowerCase();
  if (!needle) return true;
  return (
    command.label.toLowerCase().includes(needle) ||
    command.group.toLowerCase().includes(needle) ||
    (command.hint?.toLowerCase().includes(needle) ?? false)
  );
}

export function CommandPalette({
  open,
  onClose,
  commands,
  onSearchSteps,
  onSearchEverywhere,
}: CommandPaletteProps) {
  const [query, setQuery] = useState('');
  const [cursor, setCursor] = useState(0);
  const panel = useRef<HTMLDivElement>(null);
  const search = useRef<HTMLInputElement>(null);
  const list = useRef<HTMLDivElement>(null);
  /* What had focus when this opened. `useFocusTrap` moves focus in but does
     not put it back, and a palette that leaves you focused on nothing has
     quietly cost you your place on the canvas. */
  const restoreTo = useRef<HTMLElement | null>(null);

  /* Declared *before* `useFocusTrap`, and that is load-bearing: effects run in
     declaration order, and the trap moves focus into the panel the moment it
     runs. Capturing after it would record the palette's own search box as the
     thing to go back to. */
  useEffect(() => {
    if (open) {
      restoreTo.current = document.activeElement as HTMLElement | null;
      search.current?.focus();
    } else {
      setQuery('');
      restoreTo.current?.focus?.();
      restoreTo.current = null;
    }
  }, [open]);

  useBodyScrollLock(open);
  useFocusTrap(open, panel);
  const depth = useDialogStack(open, onClose);

  const matched = useMemo(
    () => commands.filter((command) => matches(command, query)),
    [commands, query],
  );
  const words = query.trim();
  const visible = useMemo(
    () =>
      words && onSearchEverywhere
        ? [
            ...matched,
            {
              id: SEARCH_EVERYWHERE,
              group: 'Search',
              label: `Search everywhere for “${words}”`,
              hint: '⌘⏎',
              run: () => onSearchEverywhere(words),
            },
          ]
        : matched,
    [matched, words, onSearchEverywhere],
  );

  /** Section headings in the order their first command appears. */
  const sections = useMemo(() => {
    const groups: [string, Command[]][] = [];
    for (const command of visible) {
      const existing = groups.find(([name]) => name === command.group);
      if (existing) existing[1].push(command);
      else groups.push([command.group, [command]]);
    }
    return groups;
  }, [visible]);

  // The set under the cursor changes as you type; leaving the index alone
  // means Enter fires whatever slid into that position.
  useEffect(() => setCursor(0), [query]);

  // Keep the cursor on screen: arrowing past the fold with no scroll is the
  // same as the list ending there.
  useEffect(() => {
    list.current?.querySelector('[data-active="true"]')?.scrollIntoView({ block: 'nearest' });
  }, [cursor, visible]);

  if (!open) return null;

  function commit(command: Command | undefined) {
    if (!command) {
      // No match: hand the words over rather than swallowing them.
      if (words && onSearchSteps) {
        onSearchSteps(words);
        onClose();
      }
      return;
    }
    if (command.disabledReason) return;
    command.run();
    onClose();
  }

  function onKeyDown(event: React.KeyboardEvent) {
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault();
      const delta = event.key === 'ArrowDown' ? 1 : -1;
      setCursor((current) => Math.min(visible.length - 1, Math.max(0, current + delta)));
    } else if (event.key === 'Enter') {
      event.preventDefault();
      if ((event.metaKey || event.ctrlKey) && words && onSearchEverywhere) {
        commit(visible[visible.length - 1]);
      } else if (matched.length === 0) {
        // Nothing matched: Enter keeps its old meaning, the step picker.
        commit(undefined);
      } else {
        commit(visible[cursor]);
      }
    }
  }

  let index = -1;
  return (
    <div
      style={{ zIndex: 50 + depth }}
      role="presentation"
      onClick={onClose}
      className="fixed inset-0 flex items-start justify-center bg-black/35 p-4 pt-[14vh] backdrop-blur-[4px] animate-[fadeIn_150ms_ease_forwards]"
    >
      <div
        ref={panel}
        role="dialog"
        aria-modal
        aria-label="Command palette"
        onClick={(event) => event.stopPropagation()}
        onKeyDown={onKeyDown}
        className="flex max-h-[64vh] w-full max-w-[600px] flex-col overflow-hidden rounded border border-line bg-surface shadow-pop animate-[slideUp_200ms_cubic-bezier(0.16,1,0.3,1)_forwards]"
      >
        {/* `flex-none` on the bands, `min-h-0` on the scroller — flex children
            shrink by default, and under `max-height` this row would otherwise
            collapse and clip its own input. */}
        <div className="flex flex-none items-center gap-2 border-b border-line px-4 py-3">
          <span aria-hidden className="text-sm text-ink-3">
            ⌘
          </span>
          <input
            ref={search}
            type="search"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder="Type a command, or a step to jump to…"
            aria-label="Search commands"
            className="min-w-0 flex-1 bg-transparent text-base text-ink outline-none placeholder:text-ink-3"
          />
        </div>

        <div ref={list} className="min-h-0 flex-1 overflow-y-auto p-2">
          {matched.length === 0 ? (
            <div className="px-2 py-8 text-center text-sm text-ink-3">
            <p>
              No command matches “{query.trim()}”.
              {onSearchSteps && (
                <>
                  <br />
                  Press <kbd className="rounded border border-line-2 px-1">⏎</kbd> to look for a
                  step by that name instead.
                </>
              )}
            </p>
            {words && onSearchEverywhere && (
              <button
                type="button"
                className="mt-3 text-brand-ink underline-offset-2 hover:underline"
                onClick={() => commit(visible[visible.length - 1])}
              >
                Search everywhere for “{words}” <span className="text-ink-3">⌘⏎</span>
              </button>
            )}
            </div>
          ) : (
            sections.map(([name, items]) => (
              <section key={name} className="mb-1">
                <h3 className="px-2 pb-1 pt-2 text-xs font-semibold uppercase tracking-[.08em] text-ink-3">
                  {name}
                </h3>
                {items.map((command) => {
                  index += 1;
                  const active = index === cursor;
                  const position = index;
                  return (
                    <button
                      key={command.id}
                      type="button"
                      data-active={active}
                      disabled={Boolean(command.disabledReason)}
                      title={command.disabledReason ?? undefined}
                      onMouseEnter={() => setCursor(position)}
                      onClick={() => commit(command)}
                      className={cn(
                        'flex w-full items-center gap-3 rounded-btn px-2.5 py-2 text-left text-sm',
                        'transition-colors duration-micro ease-standard',
                        command.disabledReason
                          ? 'cursor-not-allowed text-ink-3'
                          : active
                            ? 'bg-brand-soft font-semibold text-brand-ink'
                            : 'text-ink-2 hover:bg-surface-2',
                      )}
                    >
                      <span className="min-w-0 flex-1 truncate">{command.label}</span>
                      <span className="shrink-0 text-xs text-ink-3">
                        {command.disabledReason ?? command.hint}
                      </span>
                    </button>
                  );
                })}
              </section>
            ))
          )}
        </div>

        <div className="flex flex-none items-center gap-4 border-t border-line bg-surface-2 px-4 py-2 text-xs text-ink-3">
          <span>↑↓ move</span>
          <span>⏎ run</span>
          <span>esc close</span>
        </div>
      </div>
    </div>
  );
}

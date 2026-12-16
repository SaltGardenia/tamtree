/**
 * Which field does the Input card write into?
 *
 * **The problem.** "Insert data" works today because the menu is rendered
 * *inside* the field it writes to: `ExpressionModeField` owns an `insertRef`
 * that knows the caret position, the pill-vs-ƒx mode, and the value to splice
 * into. The Input card sits at the top of the panel body, above every field, so
 * clicking a field name in it has no answer to "into which one?".
 *
 * **The rule: last-focused wins, and it is always named.** The panel remembers
 * the expression field you most recently put the caret in, and the card writes
 * there. Clicking the card moves focus off that field, which is exactly why the
 * memory has to outlive the blur.
 *
 * The failure mode this design is built around is *silent insertion* — text
 * appearing in a field you were not looking at. Two rules prevent it, and both
 * are load-bearing rather than polish:
 *
 * 1. **The target is printed on the card** ("inserts into: URL"). An insertion
 *    that names its destination before you commit to it is a choice; one that
 *    does not is a surprise.
 * 2. **No target means no affordance.** Before you have focused anything the
 *    card's fields are not buttons at all, and the card says what to do about
 *    it. A control that silently does nothing is worse than one that is absent.
 *
 * The target also clears when the field that claimed it unmounts — a step
 * change, or a `display_options` rule hiding it — because inserting into a
 * field that is no longer on screen is the same surprise by another route.
 */

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from 'react';

import type { RefSource } from '../params/pill-types';
import { useReadOnly } from './read-only';

/** Writes a canonical `{{ … }}` reference into one specific field. Takes a
 *  `RefSource` rather than a node id: what an author clicks to insert is not
 *  always a step's field. */
export type InsertRef = (source: RefSource, expression: string) => void;

export interface InsertTarget {
  /** A stable id for the claiming field, so it can release its own claim
   *  without stomping a later one. */
  id: string;
  /** What the field is called, printed on the card. */
  label: string;
  insert: InsertRef;
  /** Writes text the picker has already spelled. The workbench's Input pane
   *  is the insert picker laid flat, and its rows hand over text, not a
   *  `RefSource`. */
  insertText?: (raw: string) => void;
  /** Insert a picked field by its `stepId::fieldId` key, spelled by this
   *  field's own catalogue (Code writes code, an expression field `{{ }}`).
   *  False when the key is not in it; the caller then falls back to text. */
  insertKey?: (key: string) => boolean;
}

interface InsertTargetValue {
  target: InsertTarget | null;
  claim: (target: InsertTarget) => void;
  release: (id: string) => void;
}

const InsertTargetContext = createContext<InsertTargetValue | null>(null);

export interface InsertTargetProviderProps {
  /** Reset when this changes — the selected step. A target belonging to the
   *  previous step's fields would be a live reference into an unmounted tree. */
  resetKey?: string;
  children: ReactNode;
}

export function InsertTargetProvider({ resetKey, children }: InsertTargetProviderProps) {
  /* Step Workbench: the drawer's Input pane sits beside Settings, not inside
     it, so the drawer owns the provider and ParamPanel's own one defers to it.
     Two providers would give the pane a target the fields never claim. */
  const outer = useContext(InsertTargetContext);
  if (outer) return <>{children}</>;
  return <OwnInsertTargetProvider resetKey={resetKey}>{children}</OwnInsertTargetProvider>;
}

function OwnInsertTargetProvider({ resetKey, children }: InsertTargetProviderProps) {
  const [target, setTarget] = useState<InsertTarget | null>(null);

  const claim = useCallback((next: InsertTarget) => setTarget(next), []);
  /* Release is **conditional on still holding the claim.** Focus moves as
     `blur(a) → focus(b)` or `focus(b) → blur(a)` depending on the browser and
     the control; an unconditional release would let the trailing blur of the
     *old* field wipe the claim the new one just made. */
  const release = useCallback(
    (id: string) => setTarget((current) => (current?.id === id ? null : current)),
    [],
  );

  /* Only on a real change of step. An effect re-run with the same key (React
     re-running effects on a tree it keeps, as it does after a rail move)
     would otherwise wipe the claim the field just made on focus. */
  const lastKey = useRef(resetKey);
  useEffect(() => {
    if (lastKey.current === resetKey) return;
    lastKey.current = resetKey;
    setTarget(null);
  }, [resetKey]);

  const value = useMemo(() => ({ target, claim, release }), [target, claim, release]);
  return <InsertTargetContext.Provider value={value}>{children}</InsertTargetContext.Provider>;
}

/** What the Input card reads. `null` outside a provider — the field controls
 *  render in other surfaces (the crew member inspector, the extension config
 *  form) where there is no card to serve. */
export function useInsertTarget(): InsertTarget | null {
  return useContext(InsertTargetContext)?.target ?? null;
}

/**
 * Claim the insert target while this field has focus.
 *
 * Returns the focus handlers to spread onto the field's focus container. A hook
 * rather than a wrapper component so it can attach to the element that already
 * owns `focus-within`, instead of adding a div that would break the field's
 * layout to catch an event that element already sees.
 */
export function useInsertTargetClaim(
  id: string,
  label: string,
  insert: InsertRef,
  insertText?: (raw: string) => void,
  insertKey?: (key: string) => boolean,
) {
  const context = useContext(InsertTargetContext);
  /* The claim carries the *current* insert closure, but the identity handed to
     `claim` must not change on every keystroke — `insertRef` closes over the
     field's text. So the ref holds the live function and the claimed `insert`
     is a stable shim over it. Without this the provider re-renders the whole
     body on each character typed. */
  const live = useRef(insert);
  live.current = insert;
  const liveText = useRef(insertText);
  liveText.current = insertText;
  const liveKey = useRef(insertKey);
  liveKey.current = insertKey;

  const stableInsert = useRef<InsertRef>((nodeId, expression) =>
    live.current(nodeId, expression),
  ).current;
  const stableInsertText = useRef((raw: string) => liveText.current?.(raw)).current;
  const stableInsertKey = useRef((key: string) => liveKey.current?.(key) ?? false).current;

  // A read-only panel's fields are not somewhere the Input pane may write.
  const claim = useReadOnly() ? undefined : context?.claim;
  const release = context?.release;

  const onFocus = useCallback(() => {
    claim?.({ id, label, insert: stableInsert, insertText: stableInsertText, insertKey: stableInsertKey });
  }, [claim, id, label, stableInsert, stableInsertText, stableInsertKey]);

  // Deliberately **not** released on blur — that is the whole point. Clicking
  // the card blurs the field, and a target that died on blur would be gone by
  // the time the click landed.
  useEffect(() => () => release?.(id), [release, id]);

  return { onFocus };
}

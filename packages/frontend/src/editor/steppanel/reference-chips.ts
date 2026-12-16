/**
 * Reference chips in the editor (design spec) — the one genuinely new
 * editor mechanism this module adds.
 *
 * A CodeMirror `ViewPlugin` that replaces every range of code spelling one of
 * `code-accessors.ts`'s four forms with a small widget: a category dot, the
 * field name, and a `×`. The **document text is never touched** — chips are a
 * `Decoration.replace({ widget })` over ranges the plugin computes fresh on
 * every doc change, never a rewrite of `value`. That is what makes `Ln, Col`,
 * copy/paste, codegen, and the sandbox's own read of the field all see plain
 * `items[0]["json"]["email"]` regardless of whether a chip is drawn over it.
 *
 * Double-click on a chip is a short edit, not a second mode: that one range is
 * left undecorated until blur, the caret leaving it, or Escape. **As code**
 * still drops every chip; the two do not replace each other.
 *
 * Two layers, kept separate because one is trivially testable without
 * CodeMirror and the other cannot be tested any other way:
 *
 * - `scanAccessors` is a hand-written scanner, not a regex, because a regex
 *   cannot correctly consume a `JSON.stringify`-quoted field name (escaped
 *   quotes, escaped backslashes) without either being wrong on some names or
 *   growing unreadable. It knows nothing about CodeMirror and is exercised
 *   directly in `reference-chips.test.ts` against every awkward name
 *   `code-accessors.test.ts` already covers.
 * - `findReferenceMatches` adds the one thing a scanner cannot know on its
 *   own: whether a match sits inside a string or a comment (rule 3). That
 *   needs the language's parse tree, so it needs an `EditorState`.
 *
 * `Uses` (design spec, `UsesLine.tsx`) is computed from the same matches
 * this file produces — chips and the `Uses` line are two renderings of one
 * parse, so they cannot disagree about what a step's code depends on.
 */

import { syntaxTree } from '@codemirror/language';
import type { EditorState, Extension } from '@codemirror/state';
import { Compartment, StateEffect, StateField } from '@codemirror/state';
import {
  Decoration,
  EditorView,
  ViewPlugin,
  WidgetType,
  keymap,
  type DecorationSet,
  type ViewUpdate,
} from '@codemirror/view';

import type { CatalogStep } from '../insertpicker/catalog';
import { tileFor, type Tile } from '../canvas/tiles';
import { KIND_TILE } from '../canvas/tiles';

/** One accessor found in the document — the scanner's own output, with no
 *  opinion yet about whose step it names or whether it sits in a string. */
export interface AccessorMatch {
  from: number;
  to: number;
  kind: 'item' | 'input' | 'variable';
  /** `items[N]` — absent for the bare `item` loop form, `inputs`, `variables`. */
  index?: number;
  /** The field path after `"json"` (`item`/`items`), split at each subscript —
   *  e.g. `["json"]["customer"]["email"]` → `['customer', 'email']`. Exactly
   *  one entry, the name itself, for `input`/`variable`. */
  segments: string[];
}

/** A `[STRING]` bracket, JSON-quoted the way `subscriptKey` writes it. Parsed
 *  by hand rather than matched with `"(?:[^"\\]|\\.)*"` and decoded with
 *  `JSON.parse` on the slice, so escaping is exactly JSON's own rules —
 *  `subscriptKey`'s own argument for why `JSON.stringify` was the right
 *  quoting to begin with. */
function parseBracketString(text: string, pos: number): { value: string; end: number } | null {
  if (text[pos] !== '[') return null;
  let i = pos + 1;
  while (text[i] === ' ') i++;
  if (text[i] !== '"') return null;
  const start = i;
  i++;
  while (i < text.length) {
    const ch = text[i];
    if (ch === '\\') {
      i += 2;
      continue;
    }
    if (ch === '"') {
      i++;
      break;
    }
    if (ch === '\n') return null; // a JSON string never spans a literal newline
    i++;
  }
  if (text[i - 1] !== '"') return null; // ran off the end unterminated
  let value: string;
  try {
    value = JSON.parse(text.slice(start, i)) as string;
  } catch {
    return null;
  }
  let end = i;
  while (text[end] === ' ') end++;
  if (text[end] !== ']') return null;
  return { value, end: end + 1 };
}

/** A `[N]` bracket — `items`' own index. */
function parseBracketNumber(text: string, pos: number): { value: number; end: number } | null {
  if (text[pos] !== '[') return null;
  const start = pos + 1;
  let i = start;
  while (i < text.length && text[i] >= '0' && text[i] <= '9') i++;
  if (i === start) return null;
  if (text[i] !== ']') return null;
  return { value: Number(text.slice(start, i)), end: i + 1 };
}

const ROOT_RE = /\b(items|item|inputs|variables)\b/g;

/**
 * Every range of `text` that is one of `code-accessors.ts`'s four spellings —
 * `items[N]["json"]...`, `item["json"]...` (the loop form), `inputs["name"]`,
 * `variables["name"]`. Pure and CodeMirror-free by design, so the awkward
 * names (`code-accessors.test.ts`'s own four: a space, a quote, a backslash,
 * a leading digit) are exercised here directly rather than through a mounted
 * editor.
 *
 * Deliberately shape-matching, not provenance-tracking: this cannot tell a
 * picker-inserted read from an author who happened to type the same shape,
 * and the design spec does not ask it to — "match only what `code-accessors`
 * spells" is a statement about syntax, not history.
 */
export function scanAccessors(text: string): AccessorMatch[] {
  const out: AccessorMatch[] = [];
  ROOT_RE.lastIndex = 0;
  let m: RegExpExecArray | null;
  while ((m = ROOT_RE.exec(text))) {
    const root = m[1];
    const start = m.index;
    // `\b` alone would still fire after `foo.items` — `.` is a non-word char
    // butting against a word char is a boundary too, and that is a property
    // read, not the global this file means.
    if (text[start - 1] === '.') continue;
    let i = start + root.length;

    if (root === 'items' || root === 'item') {
      let index: number | undefined;
      if (root === 'items') {
        const idx = parseBracketNumber(text, i);
        if (!idx) continue;
        index = idx.value;
        i = idx.end;
      }
      const json = parseBracketString(text, i);
      if (!json || json.value !== 'json') continue;
      i = json.end;
      const segments: string[] = [];
      for (;;) {
        const seg = parseBracketString(text, i);
        if (!seg) break;
        segments.push(seg.value);
        i = seg.end;
      }
      out.push({ from: start, to: i, kind: 'item', index, segments });
    } else {
      const seg = parseBracketString(text, i);
      if (!seg) continue;
      i = seg.end;
      out.push({ from: start, to: i, kind: root === 'inputs' ? 'input' : 'variable', segments: [seg.value] });
    }
    ROOT_RE.lastIndex = i;
  }
  return out;
}

/** Rule 3's other half: a match the syntax tree says is inside a string or a
 *  comment is text *about* code, not code, and must not be chipped — the
 *  spec's own example is a chipped accessor sitting inside a docstring. Both
 *  ends of the range are checked (not just one) so a match that starts in
 *  code and is swallowed by an unterminated string later on the same line
 *  still gets caught. Node-name matching rather than a fixed list of Python
 *  and JavaScript grammar names, because the two lezer grammars do not share
 *  one vocabulary (`String` in both, but `TemplateString`, `FormatString` and
 *  friends are not the same set) and "the tree calls it a string or a
 *  comment" is the actual rule — not a token list that silently stops
 *  covering a grammar's next release. */
function isCodeRange(state: EditorState, from: number, to: number): boolean {
  const tree = syntaxTree(state);
  const insideStringOrComment = (pos: number) => {
    let node = tree.resolveInner(pos, 1);
    for (;;) {
      if (/string|comment/i.test(node.type.name)) return true;
      const parent = node.parent;
      if (!parent) return false;
      node = parent;
    }
  };
  return !insideStringOrComment(from) && !insideStringOrComment(Math.max(from, to - 1));
}

/** `scanAccessors` plus rule 3's string/comment guard — what the plugin
 *  actually decorates. Exported for the round-trip test, which mounts a real
 *  `EditorState` and needs exactly this to build its expectation. */
export function findReferenceMatches(state: EditorState): AccessorMatch[] {
  return scanAccessors(state.doc.toString()).filter((match) => isCodeRange(state, match.from, match.to));
}

/** A step, as far as a chip or the `Uses` line needs to know it: enough to
 *  paint a dot the same hue as its canvas tile and to select it. */
export interface ChipStepRef {
  id: string;
  name: string;
  manifest?: CatalogStep['manifest'];
}

/** What a match resolves against — built once per render from data the panel
 *  already holds (`Catalog`, the Input rows' own values), not threaded in as
 *  new plumbing. See `chipContextFromCatalog` below. */
export interface ChipContext {
  /** The step whose items arrive at `items`/`item` — `catalog.steps.find(s
   *  => s.direct)`. Undefined only where the catalogue itself is (no
   *  upstream step at all). */
  directStep?: ChipStepRef;
  /** Input Data row name → the step an indirect pick (option 2)
   *  sourced it from, when the row's own value is still the
   *  `{{ $node("id").json... }}` expression `spellIndirect` wrote. A row
   *  typed by hand, or one whose expression has since been edited, resolves
   *  to nothing — the chip still renders, just with no step to attribute or
   *  select, exactly like an unresolved upstream reference does. */
  inputSteps?: Record<string, ChipStepRef>;
}

const NODE_EXPRESSION_RE = /^\{\{\s*\$node\(\s*("(?:[^"\\]|\\.)*")\s*\)\.json/;

/** Recovers the step id `spellIndirect` wrote into an Input row's value, if
 *  the row still carries that exact expression. Best-effort by design (see
 *  `ChipContext.inputSteps`) — a `null` return is not an error, it is "this
 *  row's provenance is not visible from its current value". */
function stepIdFromNodeExpression(value: string): string | null {
  const match = NODE_EXPRESSION_RE.exec(value);
  if (!match) return null;
  try {
    return JSON.parse(match[1]) as string;
  } catch {
    return null;
  }
}

/** Builds `ChipContext` from a `Catalog` (already computed for the insert
 *  picker) and the Input rows' own values (already computed for `CodeArgs`'s
 *  chips) — no data this needs is new. */
export function chipContextFromCatalog(
  catalog: { steps: readonly CatalogStep[] } | undefined,
  inputArgs: readonly { name: string; sample: string }[] | undefined,
): ChipContext {
  const steps = catalog?.steps ?? [];
  const directStep = steps.find((step) => step.direct);
  const byId = new Map(steps.map((step) => [step.id, step]));
  const inputSteps: Record<string, ChipStepRef> = {};
  for (const arg of inputArgs ?? []) {
    const stepId = stepIdFromNodeExpression(arg.sample);
    const step = stepId ? byId.get(stepId) : undefined;
    if (step) inputSteps[arg.name] = step;
  }
  return { directStep, inputSteps };
}

/** A match, resolved against `ChipContext` — what the widget and the `Uses`
 *  line each need. */
export interface ReferenceChip extends AccessorMatch {
  step?: ChipStepRef;
  /** What the chip prints — the field path (`customer.email`) for an item
   *  read, the bare name for an input or a variable. */
  label: string;
}

export function resolveChips(matches: readonly AccessorMatch[], context: ChipContext): ReferenceChip[] {
  return matches.map((match) => {
    if (match.kind === 'item') {
      return { ...match, step: context.directStep, label: match.segments.join('.') || 'json' };
    }
    if (match.kind === 'input') {
      const name = match.segments[0];
      return { ...match, step: context.inputSteps?.[name], label: name };
    }
    return { ...match, label: match.segments[0] }; // variables are flow-scoped, never a step
  });
}

/** Distinct steps a chipped set of matches names, in first-appearance order —
 *  `UsesLine`'s own data, and the answer to "which step" when two share a
 *  hue: order and name, never colour alone. */
export function computeUses(chips: readonly ReferenceChip[]): ChipStepRef[] {
  const seen = new Set<string>();
  const out: ChipStepRef[] = [];
  for (const chip of chips) {
    if (!chip.step || seen.has(chip.step.id)) continue;
    seen.add(chip.step.id);
    out.push(chip.step);
  }
  return out;
}

function tileForStep(step: ChipStepRef | undefined): Tile {
  return step?.manifest ? tileFor(step.manifest) : KIND_TILE.action;
}

/** One chip temporarily drawn as the accessor it hides, so a short edit does
 *  not need **As code** (which drops every chip). `null` is the resting state.
 *  Positions map through ordinary edits; the caret leaving the range, blur, or
 *  Escape clears it — the document is never rewritten to "expand" or "collapse". */
const expandChipEffect = StateEffect.define<{ from: number; to: number } | null>();

const expandedChipField = StateField.define<{ from: number; to: number } | null>({
  create: () => null,
  update(value, tr) {
    let next = value;
    let fromEffect = false;
    for (const effect of tr.effects) {
      if (effect.is(expandChipEffect)) {
        next = effect.value;
        fromEffect = true;
      }
    }
    if (next && tr.docChanged) {
      const from = tr.changes.mapPos(next.from, -1);
      const to = tr.changes.mapPos(next.to, 1);
      next = from < to ? { from, to } : null;
    }
    // Caret leaving the range ends the short edit — same meaning as blur, but
    // without leaving the editor. Skip this on the expand transaction itself,
    // which places the caret at `to`.
    if (next && tr.selection && !fromEffect) {
      const head = tr.selection.main.head;
      if (head < next.from || head > next.to) next = null;
    }
    return next;
  },
});

function collapseExpanded(view: EditorView): boolean {
  if (!view.state.field(expandedChipField)) return false;
  view.dispatch({ effects: expandChipEffect.of(null) });
  return true;
}

/** The widget itself — plain DOM, not React, because `Decoration.replace`
 *  widgets are CodeMirror's own render surface and mounting a React tree
 *  inside one buys nothing here. `eq` keyed on the fields that change what is
 *  drawn, so a doc edit elsewhere in the file does not tear down and rebuild
 *  every chip already on screen. */
class ChipWidget extends WidgetType {
  constructor(
    private readonly chip: ReferenceChip,
    private readonly accessorText: string,
  ) {
    super();
  }

  override eq(other: ChipWidget): boolean {
    return (
      this.chip.label === other.chip.label &&
      this.chip.step?.id === other.chip.step?.id &&
      this.accessorText === other.accessorText
    );
  }

  toDOM(view: EditorView): HTMLElement {
    const tile = tileForStep(this.chip.step);
    const el = document.createElement('span');
    el.className =
      'tamtree-insert-pop mx-px inline-flex max-w-[12rem] items-center gap-1 rounded-sm border px-1 align-middle font-mono text-xs';
    el.dataset.testid = 'reference-chip';
    el.style.background = tile.soft;
    el.style.borderColor = tile.line;
    el.style.color = 'var(--ink)';
    const base = this.chip.step
      ? `${this.accessorText} · ${this.chip.step.name}`
      : this.accessorText;
    el.title = `${base}\nDouble-click to edit`;

    const dot = document.createElement('span');
    dot.className = 'size-1.5 shrink-0 rounded-full';
    dot.style.background = tile.ink;
    dot.setAttribute('aria-hidden', 'true');
    el.append(dot);

    const label = document.createElement('span');
    label.className = 'truncate';
    label.textContent = this.chip.label;
    el.append(label);

    const remove = document.createElement('button');
    remove.type = 'button';
    remove.textContent = '×';
    remove.title = `Remove ${this.accessorText}`;
    remove.className = 'shrink-0 leading-none text-ink-3 hover:text-danger-ink';
    remove.setAttribute('aria-label', `Remove ${this.accessorText}`);
    // Rule 4: a normal `dispatch`, so it undoes with `⌘Z` like any other
    // edit — because it *is* any other edit, not a special path around one.
    remove.addEventListener('mousedown', (event) => {
      event.preventDefault(); // keep focus/selection in the editor, not the button
      event.stopPropagation();
      view.dispatch({ changes: { from: this.chip.from, to: this.chip.to, insert: '' } });
    });
    el.append(remove);

    // Short edit: reveal this one accessor without **As code** dropping every
    // other chip. Collapse is blur / caret-leave / Escape, not a second click.
    el.addEventListener('dblclick', (event) => {
      const target = event.target as Node | null;
      const from = target instanceof Element ? target : target?.parentElement;
      if (from?.closest('button')) return;
      event.preventDefault();
      event.stopPropagation();
      view.dispatch({
        effects: expandChipEffect.of({ from: this.chip.from, to: this.chip.to }),
        selection: { anchor: this.chip.to },
      });
      view.focus();
    });

    return el;
  }

  override ignoreEvent(event: Event): boolean {
    return event.type === 'dblclick';
  }
}

/** Rebuilds the decoration set from the current doc and `ChipContext`, and
 *  tells `onReferences` (`UsesLine`'s data source — see `CodeEditor`'s own
 *  `onReferences` prop) what it found. `onReferences` fires whether or not
 *  `showChips` draws anything — the status bar's `Uses` line names what the
 *  code depends on regardless of the author's own chips-visible toggle
 *  (design spec rule 5 is about the *decoration*, not this fact), so it
 *  cannot be a side effect of a plugin that sometimes isn't drawing. */
function buildDecorations(
  view: EditorView,
  context: ChipContext,
  showChips: boolean,
  onReferences: ((chips: readonly ReferenceChip[]) => void) | undefined,
): DecorationSet {
  const chips = resolveChips(findReferenceMatches(view.state), context);
  onReferences?.(chips);
  if (!showChips) return Decoration.none;
  const expanded = view.state.field(expandedChipField);
  const ranges = [];
  for (const chip of chips) {
    if (expanded && chip.from < expanded.to && expanded.from < chip.to) continue;
    const text = view.state.doc.sliceString(chip.from, chip.to);
    ranges.push(Decoration.replace({ widget: new ChipWidget(chip, text) }).range(chip.from, chip.to));
  }
  return Decoration.set(ranges, true);
}

/** The extension itself. Its arguments are captured at construction, matching
 *  `CodeEditor`'s existing pattern for `completion`: rebuilt through the
 *  chips compartment on identity change rather than read through a ref,
 *  because `ViewPlugin.fromClass` closes over its constructor argument once —
 *  so toggling `chips` (design spec rule 5's status-bar control)
 *  reconfigures the compartment rather than flipping a live flag. */
function referenceChipsPlugin(
  context: ChipContext,
  showChips: boolean,
  onReferences: ((chips: readonly ReferenceChip[]) => void) | undefined,
) {
  return ViewPlugin.fromClass(
    class {
      decorations: DecorationSet;
      constructor(view: EditorView) {
        this.decorations = buildDecorations(view, context, showChips, onReferences);
      }
      update(update: ViewUpdate) {
        if (
          update.docChanged ||
          update.startState.field(expandedChipField) !== update.state.field(expandedChipField)
        ) {
          this.decorations = buildDecorations(update.view, context, showChips, onReferences);
        }
      }
    },
    { decorations: (instance) => instance.decorations },
  );
}

/** Always mounted (matches are always found and reported to `onReferences`,
 *  which is what feeds `Uses`); `chips` only gates whether a match is also
 *  drawn as a replace decoration in the document. */
export function chipsExtension(
  chips: boolean,
  context: ChipContext,
  onReferences?: (chips: readonly ReferenceChip[]) => void,
): Extension {
  return [
    expandedChipField,
    keymap.of([
      {
        key: 'Escape',
        run: collapseExpanded,
      },
    ]),
    EditorView.domEventHandlers({
      blur: (_event, view) => {
        collapseExpanded(view);
        return false;
      },
    }),
    referenceChipsPlugin(context, chips, onReferences),
  ];
}

/** Exported so `CodeEditor` can hold one compartment for its lifetime rather
 *  than constructing a fresh one on every render — the same shape as its
 *  `wrapCompartment`/`completionCompartment`. */
export function createChipsCompartment(): Compartment {
  return new Compartment();
}

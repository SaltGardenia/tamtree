/**
 * How a Code step's four bindings are spelled — the one place any surface in
 * the panel is allowed to write them.
 *
 * **Why a module and not four string literals at four call sites.** The first version shipped
 * `variableAccessor` for exactly one binding and gave the reason: a declared
 * name is author-supplied text, so `order id`, `class` and `2fa` are all legal
 * and none of them survive as a property accessor. That reason was never about
 * variables. It is about every name in this node — an Input row's key and an
 * upstream field name are author-supplied in precisely the same way, and a
 * field called `Order ID` is not exotic, it is what a spreadsheet trigger
 * emits. So the bracket form is the house form for all four, and it is spelled
 * once.
 *
 * The rule that follows, and the one worth enforcing in review: **no accessor
 * is ever written as a literal in JSX.** Three surfaces (the `@` popup, the
 * data picker, the Input pane) insert the same reads; three spellings of one
 * read is the bug this file exists to make impossible.
 *
 * **`items` is the collision this node has and no UI states.** The sandbox
 * binds one name to two jobs: code reads `items` to see what arrived and
 * assigns `items` to say what it hands on (`code.py:311`, `:823`). Both forms
 * are named here, together, so any surface that teaches one can teach the other
 * in the same breath.
 */

import type { CodeLanguage } from '../code/CodeEditor';

/**
 * One subscript, quoted the only way that is always correct.
 *
 * Exported as well as used here, for the caller that holds a **key** rather
 * than a path: `ItemRecords` draws the item's own top-level keys, and a key
 * that happens to contain a dot is one key, not two. Running it through
 * `subscriptPath` would split it and emit a read of a field that does not
 * exist.
 *
 *  `JSON.stringify` rather than hand-rolled quoting because it escapes the
 *  quote character too — a field literally called `say "hi"` emits source that
 *  parses rather than source that ends the string early. Verified against both
 *  `python3` and `node`; JSON string syntax is a subset of both languages'. */
export function subscriptKey(name: string): string {
  return `[${JSON.stringify(name)}]`;
}

/**
 * A subscript chain from a dotted path: `customer.name` → `["customer"]["name"]`.
 *
 * Live sampled items arrive as dotted paths (`flattenItem`), while a step
 * contract already carries the chain on `ContractField.expression`. Both end up
 * in the same shape, so a field read off a run and the same field read off a
 * declaration insert identical text — which is the property that lets a step
 * change from "never run" to "run once" without the code the panel taught you
 * becoming a different string.
 */
export function subscriptPath(path: string): string {
  return path
    .split('.')
    .filter((segment) => segment !== '')
    .map(subscriptKey)
    .join('');
}

/**
 * How a variable is read in code.
 *
 * **Bracket form in both languages, including where dot access would work.**
 * `variables.retries` is valid JavaScript and reads more naturally, but a
 * declared name is author-supplied text: `order id`, `2fa`, and `class` are all
 * legal in Flow settings and none of them survive as a property accessor. One
 * form that is always correct beats two forms that are usually correct, and it
 * matches the `$vars['name']` an expression field inserts — so an author moving
 * between the two surfaces reads the same shape twice.
 */
export function variableAccessor(name: string): string {
  return `variables${subscriptKey(name)}`;
}

/** How an Input Data row is read in code. Same argument, same form — and an
 *  Input key is *more* likely to have a space in it than a variable name,
 *  because it is usually named after the upstream field it carries. */
export function inputAccessor(name: string): string {
  return `inputs${subscriptKey(name)}`;
}

/** The envelope key that holds the payload. Every field read goes
 *  through here: `items[0]["json"]["email"]`, never `items[0]["email"]`.
 *  Writing a sibling of `json` is dropped by `Item.model_validate`. */
export const ITEM_JSON_KEY = 'json';

function jsonChain(chain: string): string {
  return `${subscriptKey(ITEM_JSON_KEY)}${chain}`;
}

/**
 * How one field of one incoming item is read: `items[0]["json"]["email"]`.
 *
 * `chain` is a subscript chain *inside the payload*, not a dotted path and not
 * including `json` — pass `subscriptPath(path)` for a sampled field or
 * `ContractField.expression` for a declared one. The envelope key is added
 * here, once, so a picker click and an `@` accept cannot disagree about it.
 *
 * **Index 0 by default, and stated rather than hidden.** A step usually
 * receives several items and correct code loops over them; `items[0]` is the
 * shape you reach for while *writing*, when you want the value on screen in
 * front of you. `itemLoopSnippet` is the other half, and both are offered
 * together everywhere this appears — teaching only the subscript form is how
 * you end up with a flow that silently processes one item of fifty.
 */
export function itemAccessor(chain: string, index = 0): string {
  return `items[${index}]${jsonChain(chain)}`;
}

/** The same field, inside the loop body: `item["json"]["email"]`. */
export function loopItemAccessor(chain: string): string {
  return `item${jsonChain(chain)}`;
}

/**
 * The loop scaffold, in the step's own language.
 *
 * Two languages, because this is the one accessor in the file whose text is not
 * shared: `for item in items:` and `for (const item of items) {` are the same
 * idea and not the same string. Everything else here is deliberately
 * language-neutral, which is why this is the only function taking a language.
 */
export function itemLoopSnippet(language: CodeLanguage, chain = ''): string {
  const read = loopItemAccessor(chain);
  return language === 'javascript'
    ? `for (const item of items) {\n  ${read}\n}`
    : `for item in items:\n    ${read}`;
}

/**
 * What the step hands on: `items = [...]`.
 *
 * Rendered as a chip beside the three read forms rather than buried in a
 * manifest description, because it is the half of the contract an author cannot
 * discover by experiment — code that reads `items` and never assigns it runs
 * clean and passes the input straight through, which looks like success.
 */
export const ITEMS_ASSIGN = 'items = [...]';

/**
 * The two halves of an accessor with the name taken out — `inputs["` and `"]`.
 *
 * For a surface that draws the accessor **around an editable name**: the Inputs
 * card frames its name field in the accessor the row produces, so the row's
 * identity is the exact text the author types in the editor rather than a bare
 * key they have to reassemble. The frame has to come from the speller like
 * every other read in this file — a hand-written `inputs["` in JSX is the fifth
 * spelling this module exists to prevent, and it would not follow if the house
 * bracket form ever changed.
 *
 * **The frame is display, and for one class of name it is approximate.** A name
 * needing JSON escaping (`say "hi"`) spells as `inputs["say \"hi\""]`, which is
 * not `prefix + name + suffix` — the frame would show the unescaped name
 * between correct brackets. That is why every surface using this also offers
 * the real `spell(name)` for copy: the frame teaches the shape, the copy hands
 * over the text. Ordinary names — the overwhelming majority — are exact.
 */
export function accessorAffix(spell: (name: string) => string): {
  prefix: string;
  suffix: string;
} {
  // A sentinel JSON.stringify passes through untouched, so the split is exact.
  const sentinel = 'NAME';
  const [prefix, suffix] = spell(sentinel).split(sentinel);
  return { prefix: prefix ?? '', suffix: suffix ?? '' };
}

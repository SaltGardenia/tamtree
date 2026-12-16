/**
 * The pluggable speller (design spec).
 *
 * `InsertPicker` never formats a read itself — every string it can put in a
 * target field comes from one of these, so "what does inserting a field
 * write" is a one-file question no matter how many surfaces adopt the picker.
 */

import type { CodeLanguage } from '../code/CodeEditor';
import { makePathRef } from '../params/expression-pills';
import { segmentFor, stepSource } from '../params/pill-types';
import { inputAccessor, itemAccessor, itemLoopSnippet } from '../steppanel/code-accessors';
import type { InputArg } from '../steppanel/code-data';
import { resolveInputName } from '../steppanel/code-input-rows';
import type { CatalogField, CatalogStep } from './catalog';

/** What an indirect pick (option 2) does besides inserting text: an
 *  Input Data row appears, visibly, carrying an expression that reaches the
 *  step the picker cannot read directly.
 *
 *  Absent when the pick lands on a row that already exists — see
 *  `codeInsertStrategy` below. "No side effect" is the whole of "reuse": the
 *  text points at the row that is there and no param is touched. */
export interface InsertSideEffect {
  kind: 'add-input-row';
  /** The new row's key — also the name the inserted text reads via
   *  `inputs[name]`. */
  name: string;
  /** The row's `{{ }}` value: a flow expression, not a code read. Resolved
   *  before the sandbox ever runs, which is *why* an indirect step can be
   *  reached at all without a `steps` binding (option 3, rejected). */
  expression: string;
}

/** What committing to one field produces — text, and the side effect an
 *  indirect pick may carry. The one place that branch (`step.direct` vs
 *  `spellIndirect`) is decided, so every insert path (tap, `⏎`,
 *  drop) reads it off the same function rather than three copies that could
 *  drift. `null` when the field is not reachable at all (a disabled indirect
 *  pick) — the caller no-ops, the same as a click on it always has. */
export interface CommitResult {
  text: string;
  sideEffect?: InsertSideEffect;
}

export function commitField(
  step: CatalogStep,
  field: CatalogField,
  strategy: InsertStrategy,
): CommitResult | null {
  if (step.direct || !strategy.spellIndirect) {
    return { text: strategy.spell(field, step) };
  }
  const result = strategy.spellIndirect(field, step);
  return result ? { text: result.text, sideEffect: result.sideEffect } : null;
}

export interface InsertStrategy {
  /** What lands in the target for this field of this step. */
  spell(field: CatalogField, step: CatalogStep): string;
  /** Offered when a step is not directly readable (option 2). Returning
   *  null means the row is shown disabled with `reason`; returning a result
   *  with no `sideEffect` means the read it spells already has an Input Data
   *  row and nothing needs creating. */
  spellIndirect?(
    field: CatalogField,
    step: CatalogStep,
  ): { text: string; sideEffect?: InsertSideEffect } | null;
  /** Header microcopy — "Tap, drag, or press ⏎ to drop a field into your code". */
  verb: string;
}

/** `$node("id").json` plus the field's own subscript chain — the flow
 *  expression mini-language, not a code read.
 *
 *  It used to spell the reference itself, on the argument that nothing in the
 *  product wrote a cross-step `$node()` from a picker yet, and so
 *  there was no shared speller to compose. `makePathRef` is now that speller:
 *  it is where the *port* rule lives ("written only when it is not `main`"),
 *  and a second copy of that rule here is how an Input Data row would end up
 *  bridging to the wrong output of an If. The string is unchanged for an
 *  ordinary step — `JSON.stringify` and `escapeLiteral` agree on every id. */
function nodeFieldExpression(stepId: string, chain: string, port?: string): string {
  return makePathRef(stepId, chain, port).raw;
}

/** Which step, and which of its outputs, a catalogue group reads from. A
 *  group with no explicit `source` is the step with its own id on `main` —
 *  what Code's catalogue has always meant. When there *is* one, it is read
 *  rather than `step.id`, because a step that declares several outputs
 *  contributes one group per port and those groups need distinct ids while
 *  naming the same node. */
function stepAddress(step: CatalogStep): { nodeId: string; port?: string } {
  if (step.source?.kind === 'step') {
    return { nodeId: step.source.nodeId, port: step.source.port };
  }
  return { nodeId: step.id };
}

/**
 * Composes `code-accessors.ts` and nothing else — every string this can
 * return is one of that module's own outputs, verified by
 * `insert-strategy.test.ts`'s spelling-parity test. That is the
 * non-negotiable rule carried into the reusable picker: a second place that
 * spells `items[0]["json"][...]` is the bug the module exists to prevent,
 * and `codeInsertStrategy` staying a thin composition is what keeps it true.
 */
// Takes no `language` — every spelling below is language-neutral
// (`itemAccessor`/`inputAccessor` return the same bracket form in Python and
// JS). `loopSnippet`, just below, is the one thing in this module that *is*
// language-specific, and it stays its own function for exactly that reason.
// `existing` is the Input Data rows already on the step, and it is what stops
// the picker writing a flow that cannot run. An indirect pick used to spell
// both halves from `field.label` with nothing consulting the card, so picking
// one field twice, or picking `text` on two different steps, produced two rows
// sharing a name — which `build_inputs` refuses outright, one run later, inside
// a node that never executed. `resolveInputName` decides the name once and both
// halves read it off that decision; the caller defaults it to `[]` only in the
// sense that a step with no rows yet has none.
export function codeInsertStrategy(existing: readonly InputArg[] = []): InsertStrategy {
  return {
    verb: 'Tap, drag, or press ⏎ to drop a field into your code',
    spell(field) {
      return itemAccessor(field.path);
    },
    spellIndirect(field, step) {
      const { nodeId, port } = stepAddress(step);
      const expression = nodeFieldExpression(nodeId, field.path, port);
      const { name, reused } = resolveInputName(existing, field.label, expression);
      return {
        text: inputAccessor(name),
        // A reused row needs nothing created, so the pick carries no side
        // effect at all — the one state that must not append.
        sideEffect: reused ? undefined : { kind: 'add-input-row', name, expression },
      };
    },
  };
}

/**
 * The expression speller — what an ordinary param field gets when you pick a
 * field (`{{ $node("fetch_user").json["email"] }}`, `{{ $vars.API_KEY }}`,
 * `{{ $json["body"]["email"] }}`).
 *
 * **Composition only, exactly as `codeInsertStrategy` is.** Every string this
 * can return is one of `segmentFor`'s own outputs — that function is the one
 * place a `RefSource` becomes a written reference, and its own header says why
 * ("there were two insert paths each building the reference themselves, so a
 * source with no form had to be refused twice"). A third would be the same bug
 * a third time, and `insert-strategy.test.ts` pins the parity.
 *
 * No `spellIndirect`. The direct/indirect split exists because a *sandbox*
 * binds exactly one step's items and cannot see past it; an expression is
 * resolved by the flow engine, which can see every step that has run. There is
 * nothing here for an Input Data row to bridge, so every group is `direct` and
 * no pick carries a side effect.
 */
export function expressionInsertStrategy(): InsertStrategy {
  return {
    verb: 'Tap, drag, or press ⏎ to drop a field into this value',
    spell(field, step) {
      return segmentFor(step.source ?? stepSource(step.id), field.path).raw;
    },
  };
}

/** The footer snippet every Code catalogue carries: the picker's one CTA,
 *  offered "kept exactly as argued it" (design spec) — `items[0]` is
 *  right while you write and wrong on the second item, and showing only the
 *  convenient half is how a product teaches a bug. */
export function loopSnippet(language: CodeLanguage): { id: string; label: string; text: string } {
  return {
    id: 'loop-over-items',
    label: 'Loop over every item instead of just the first',
    text: itemLoopSnippet(language),
  };
}

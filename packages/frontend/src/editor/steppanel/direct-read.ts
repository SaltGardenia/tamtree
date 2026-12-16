/**
 * The Input row that did not need to exist.
 *
 * The reported screen had three spellings of one value on it: a row reading
 * `{{ $node("webhook_trigger_12").json["number1"] }}`, code reading
 * `inputs["number1"]`, and one line below it code reading
 * `items[0]["json"]["number1"]`. The third is the tell. `webhook_trigger_12` is
 * the step immediately upstream, so its fields already arrive as `items` — the
 * row is a second route to a value the sandbox can already read, and nothing in
 * the product said so. An author who cannot see that is left to conclude the
 * two spellings are arbitrary rather than that one of them is unnecessary here.
 *
 * **This names the redundancy; it does not act on it.** No auto-removal, no
 * gesture that edits the code body and deletes a row at once — spent a
 * decision table refusing exactly that kind of concealment, and it does not
 * become acceptable when the hidden edit is a tidy-up. The author deletes the
 * row from its own menu if they agree.
 *
 * Pure, so the interesting part — which values count as "a lone reference to
 * the direct step" — is testable without a panel.
 */

import { parseSegments } from '../params/expression-pills';
import { itemAccessor } from './code-accessors';

export interface DirectRead {
  /** The step whose items arrive here, in the author's own words. */
  stepName: string;
  /** The same field, read straight off `items`. Spelled by `code-accessors`. */
  accessor: string;
}

/**
 * A row's value, and the step whose items arrive at this one, to the direct
 * read that makes the row redundant — or `null`, which is every other case.
 *
 * Deliberately strict: **a lone reference and nothing else.** A value that
 * mixes a reference with text (`Hi {{ … }}`), points at an earlier step, or is
 * any other expression is doing something `items` cannot do on its own, and a
 * hint that fires there would be wrong rather than merely noisy. `parseSegments`
 * is the same tokenizer the pills and the engine use, so "is this one
 * reference" is answered once in the product, not approximated here.
 */
export function directReadHint(
  value: unknown,
  directStep: { id: string; name: string } | undefined,
): DirectRead | null {
  if (typeof value !== 'string' || directStep === undefined) return null;
  const segments = parseSegments(value);
  if (segments.length !== 1) return null;
  const [segment] = segments;
  if (segment.kind !== 'ref' || segment.nodeId !== directStep.id) return null;
  // `expression` is the subscript chain inside the payload — exactly what
  // `itemAccessor` wants, and it adds the `json` envelope itself.
  return { stepName: directStep.name, accessor: itemAccessor(segment.expression) };
}

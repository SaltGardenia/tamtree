import { describe, expect, it } from 'vitest';

import {
  ITEMS_ASSIGN,
  accessorAffix,
  inputAccessor,
  itemAccessor,
  itemLoopSnippet,
  loopItemAccessor,
  subscriptPath,
  variableAccessor,
} from './code-accessors';

/** Names that are legal wherever an author types them and illegal as a property
 *  accessor. This list is the whole argument for the bracket form, so it is the
 *  fixture every speller is checked against rather than a nicety in one test. */
const AWKWARD = ['order id', 'class', '2fa', 'say "hi"'];

describe('the bracket form', () => {
  it('survives names an identifier could not', () => {
    expect(variableAccessor('retries')).toBe('variables["retries"]');
    expect(inputAccessor('api key')).toBe('inputs["api key"]');
    expect(itemAccessor(subscriptPath('email'))).toBe('items[0]["json"]["email"]');
  });

  it('escapes rather than emitting broken source, for all three bindings', () => {
    for (const name of AWKWARD) {
      // JSON string syntax is a subset of both Python's and JavaScript's, which
      // is why one quoting rule serves two languages. An earlier check verified the emitted
      // text through `python3` and `node`; this pins the shape that was verified.
      expect(variableAccessor(name)).toBe(`variables[${JSON.stringify(name)}]`);
      expect(inputAccessor(name)).toBe(`inputs[${JSON.stringify(name)}]`);
      expect(itemAccessor(subscriptPath(name))).toBe(
        `items[0]["json"][${JSON.stringify(name)}]`,
      );
    }
    expect(variableAccessor('say "hi"')).toBe('variables["say \\"hi\\""]');
  });
});

describe('subscriptPath', () => {
  it('turns a dotted path into the chain the sandbox needs', () => {
    expect(subscriptPath('customer.address.city')).toBe('["customer"]["address"]["city"]');
  });

  it('matches what a contract already carries, so both sources insert one string', () => {
    // `ContractField.expression` is this exact shape (`lib/api/flows.ts`). The
    // property that matters: a step going from never-run to run-once must not
    // start teaching a different string for the same field.
    expect(subscriptPath('customer.name')).toBe('["customer"]["name"]');
  });

  it('drops empty segments rather than emitting an empty subscript', () => {
    expect(subscriptPath('')).toBe('');
    expect(subscriptPath('a..b')).toBe('["a"]["b"]');
  });
});

describe('itemAccessor', () => {
  it('takes the index, for a picker that offers a second item', () => {
    expect(itemAccessor('["sku"]', 2)).toBe('items[2]["json"]["sku"]');
  });
});

describe('the loop form', () => {
  it('is the language it will be pasted into', () => {
    expect(itemLoopSnippet('python', '["email"]')).toBe(
      'for item in items:\n    item["json"]["email"]',
    );
    expect(itemLoopSnippet('javascript', '["email"]')).toBe(
      'for (const item of items) {\n  item["json"]["email"]\n}',
    );
  });

  it('reads the item, not the list — the difference the whole affordance exists for', () => {
    expect(loopItemAccessor('["email"]')).toBe('item["json"]["email"]');
  });

  it('still scaffolds with no field to read', () => {
    expect(itemLoopSnippet('python')).toBe('for item in items:\n    item["json"]');
  });
});

describe('ITEMS_ASSIGN', () => {
  it('names the half an author cannot discover by running the step', () => {
    // Code that reads `items` and never assigns it runs clean and passes its
    // input straight through, which looks like success rather than a bug.
    expect(ITEMS_ASSIGN).toBe('items = [...]');
  });
});

describe('accessorAffix', () => {
  it('is the speller with the name taken out, not a hand-written frame', () => {
    expect(accessorAffix(inputAccessor)).toEqual({ prefix: 'inputs["', suffix: '"]' });
    expect(accessorAffix(variableAccessor)).toEqual({ prefix: 'variables["', suffix: '"]' });
  });

  it('reassembles into the accessor itself for every name that needs no escaping', () => {
    // The property the Inputs card's framed name field relies on: what the
    // author reads on the row is character-for-character what they type in the
    // editor.
    const { prefix, suffix } = accessorAffix(inputAccessor);
    for (const name of ['number1', 'order id', '2fa', 'class', 'Order ID']) {
      expect(prefix + name + suffix).toBe(inputAccessor(name));
    }
  });

  it('is approximate for a name that needs escaping — which is why copy uses the speller', () => {
    const { prefix, suffix } = accessorAffix(inputAccessor);
    for (const name of ['say "hi"', 'back\\slash']) {
      expect(prefix + name + suffix).not.toBe(inputAccessor(name));
    }
    expect(inputAccessor('say "hi"')).toBe('inputs["say \\"hi\\""]');
  });
});

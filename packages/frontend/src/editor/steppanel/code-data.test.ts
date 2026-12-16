import { describe, expect, it } from 'vitest';

import type { ContractField, StepContract } from '../../lib/api/flows';
import { inputNames, itemFieldsFromContract, itemFieldsFromSample } from './code-data';

function field(partial: Partial<ContractField> & { path: string }): ContractField {
  return {
    name: partial.path.split('.').pop()!,
    expression: `["${partial.path.split('.').join('"]["')}"]`,
    type: 'string',
    required: false,
    sample: null,
    children: [],
    ...partial,
  };
}

describe('itemFieldsFromSample', () => {
  it('reads nested fields as the chain the sandbox needs, with what they held', () => {
    const [email, customer, city] = itemFieldsFromSample({
      json: { email: 'ada@example.com', customer: { city: 'Bath' } },
    });
    expect(email).toMatchObject({
      path: 'email',
      chain: '["email"]',
      type: 'string',
      sample: 'ada@example.com',
    });
    // A field with children is itself readable — `items[0]["customer"]` is a
    // dict — so the parent is offered as well as the leaf. A parent you cannot
    // insert is a path you cannot take.
    expect(customer).toMatchObject({ path: 'customer', chain: '["customer"]', type: 'object' });
    expect(city).toMatchObject({ path: 'customer.city', chain: '["customer"]["city"]' });
  });

  it('says nothing about an item that is not there', () => {
    expect(itemFieldsFromSample(undefined)).toEqual([]);
  });
});

describe('itemFieldsFromContract', () => {
  it('offers a never-run step its declared fields, in the same shape', () => {
    const contract = {
      fields: [
        field({ path: 'email', type: 'string', sample: 'ada@example.com' }),
        field({
          path: 'customer',
          type: 'object',
          children: [field({ path: 'customer.city' })],
        }),
      ],
    } as StepContract;
    expect(itemFieldsFromContract(contract).map((f) => [f.path, f.chain])).toEqual([
      ['email', '["email"]'],
      ['customer', '["customer"]'],
      ['customer.city', '["customer"]["city"]'],
    ]);
  });

  it('is empty rather than throwing when nothing is known yet', () => {
    expect(itemFieldsFromContract(undefined)).toEqual([]);
  });
});

describe('inputNames', () => {
  it('reads the keys of the collection rows, in the author’s order', () => {
    expect(
      inputNames([
        { key: 'api key', value: '{{ $vars["k"] }}' },
        { key: 'limit', value: '10' },
      ]),
    ).toEqual(['api key', 'limit']);
  });

  it('drops a half-typed row rather than offering `inputs[""]`', () => {
    // The author is mid-edit, not asking for an accessor to a key that does
    // not exist yet.
    expect(inputNames([{ key: '', value: 'x' }, { key: '  ', value: 'y' }])).toEqual([]);
  });

  it('survives the shapes a hand-written flow can leave behind', () => {
    expect(inputNames(undefined)).toEqual([]);
    expect(inputNames('{{ $json }}')).toEqual([]);
    expect(inputNames([null, 3, { value: 'no key' }])).toEqual([]);
  });
});

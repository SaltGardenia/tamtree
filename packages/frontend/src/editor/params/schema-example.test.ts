import { describe, expect, it } from 'vitest';

import { exampleFromSchema } from './schema-example';

describe('exampleFromSchema', () => {
  it('builds an example payload from a trigger schema', () => {
    expect(
      exampleFromSchema({
        type: 'object',
        properties: { email: { type: 'string' }, total: { type: 'number' }, tags: { type: 'array', items: { type: 'string' } } },
      }),
    ).toEqual({ email: 'ada@example.com', total: 12.5, tags: ['example tags'] });
  });
});

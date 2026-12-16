import { describe, expect, it } from 'vitest';

import { modeOf, overridesFor, selectionFor, toggle } from './case-config';

const ALL = {
  greet: { fields: { greeting: 'hello' }, keep_only_set: false },
  post: { method: 'POST', url: 'https://x.invalid/a' },
};
const DIFF = { greet: ['fields'] };

describe('case-config', () => {
  it('keeps everything, only what differs, or nothing', () => {
    expect(selectionFor('all', ALL, DIFF)).toEqual({ greet: ['fields', 'keep_only_set'], post: ['method', 'url'] });
    expect(selectionFor('differences', ALL, DIFF)).toEqual({ greet: ['fields'] });
    expect(selectionFor('none', ALL, DIFF)).toEqual({});
  });

  it('names the mode a selection matches, or none for a mix', () => {
    expect(modeOf(selectionFor('differences', ALL, DIFF), ALL, DIFF)).toBe('differences');
    expect(modeOf({ post: ['url'] }, ALL, DIFF)).toBeNull();
  });

  it('toggles a whole step or one setting, and writes only what is kept', () => {
    let selection = toggle({}, ALL, 'post', true);
    expect(selection).toEqual({ post: ['method', 'url'] });
    selection = toggle(selection, ALL, 'post', false, 'method');
    selection = toggle(selection, ALL, 'greet', true, 'fields');
    expect(overridesFor(selection, ALL)).toEqual({
      post: { url: 'https://x.invalid/a' },
      greet: { fields: { greeting: 'hello' } },
    });
    expect(toggle(selection, ALL, 'post', false)).toEqual({ greet: ['fields'] });
  });
});

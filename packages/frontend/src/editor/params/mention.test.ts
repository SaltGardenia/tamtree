import { describe, expect, it } from 'vitest';

import { mentionRange, mentionStillAt, replaceMention } from './mention';

describe('mentionRange', () => {
  it('fires on a lone @ at the start of the value', () => {
    expect(mentionRange('@', 1)).toEqual({ from: 0, to: 1, query: '' });
  });

  it('fires after whitespace, and carries the partial name', () => {
    expect(mentionRange('hello @em', 9)).toEqual({ from: 6, to: 9, query: 'em' });
  });

  it('fires after a newline', () => {
    expect(mentionRange('a\n@', 3)).toEqual({ from: 2, to: 3, query: '' });
  });

  it('fires after punctuation, including the } a pill serializes to', () => {
    expect(mentionRange('hi,@', 4)).toEqual({ from: 3, to: 4, query: '' });
    const serialized = '{{ $node("n1").json["x"] }}@';
    expect(mentionRange(serialized, serialized.length)).toEqual({
      from: serialized.length - 1,
      to: serialized.length,
      query: '',
    });
  });

  it('does not fire in the middle of an email', () => {
    expect(mentionRange('ada@', 4)).toBeNull();
    expect(mentionRange('ada@example', 11)).toBeNull();
  });

  it('closes once the caret is past a space — the name is no longer being typed', () => {
    expect(mentionRange('hello @ ', 8)).toBeNull();
  });

  it('is null when there is no @ before the caret', () => {
    expect(mentionRange('hello', 5)).toBeNull();
    expect(mentionRange('', 0)).toBeNull();
  });
});

describe('replaceMention', () => {
  const mention = { from: 6, to: 9, query: 'em' };
  const spelled = '{{ $node("n1").json["email"] }}';

  it('consumes @ and the partial name, and leaves the surrounding text', () => {
    expect(replaceMention('hello @em!', mention, spelled)).toBe(`hello ${spelled}!`);
  });

  it('mentionStillAt is true only while the slice is still the stored mention', () => {
    expect(mentionStillAt('hello @em!', mention)).toBe(true);
    expect(mentionStillAt('hello @em!', { ...mention, query: 'email' })).toBe(false);
    expect(mentionStillAt('hello !', mention)).toBe(false);
  });
});

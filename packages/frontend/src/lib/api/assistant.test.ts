import { describe, expect, it } from 'vitest';

import { completeMention, mentionAtCaret, stripAskContext } from './assistant';

describe('stripAskContext', () => {
  it('drops the lines the server adds and keeps what the person wrote', () => {
    const sent =
      '@research find it\n\n<ask-context>\nRouting: hand this to member `research`.\n</ask-context>';
    expect(stripAskContext(sent)).toBe('@research find it');
    expect(stripAskContext('plain question')).toBe('plain question');
  });
});

describe('mentions', () => {
  it('finds the handle being typed at the caret, and nothing in an email', () => {
    expect(mentionAtCaret('ask @res', 8)).toBe('res');
    expect(mentionAtCaret('@', 1)).toBe('');
    expect(mentionAtCaret('me@res', 6)).toBeNull();
    expect(mentionAtCaret('@research done', 14)).toBeNull();
  });

  it('completes the handle and puts the caret after it', () => {
    expect(completeMention('ask @res now', 8, 'research')).toEqual({
      text: 'ask @research  now',
      caret: 14,
    });
  });
});

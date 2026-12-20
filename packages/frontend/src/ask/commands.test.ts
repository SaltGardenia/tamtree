import { describe, expect, it } from 'vitest';

import { SLASH_COMMANDS, exactCommand, matchCommands, typedCommand } from './commands';

describe('slash commands', () => {
  it('reads a command only when it is the whole field', () => {
    expect(typedCommand('/')).toBe('');
    expect(typedCommand('/to')).toBe('to');
    expect(typedCommand(' /New ')).toBe('new');
    expect(typedCommand('/new chat')).toBeNull();
    expect(typedCommand('see /new')).toBeNull();
  });

  it('narrows the menu by prefix', () => {
    expect(matchCommands('', SLASH_COMMANDS).map((c) => c.name)).toEqual([
      'new',
      'resume',
      'topics',
      'stop',
      'reset',
    ]);
    expect(matchCommands('t', SLASH_COMMANDS).map((c) => c.name)).toEqual(['topics']);
    expect(matchCommands('re', SLASH_COMMANDS).map((c) => c.name)).toEqual(['resume', 'reset']);
    expect(matchCommands('x', SLASH_COMMANDS)).toEqual([]);
  });

  it('knows an exact command and nothing else', () => {
    expect(exactCommand('/resume')).toBe('resume');
    expect(exactCommand('/res')).toBeNull();
    expect(exactCommand('/agents')).toBeNull();
  });
});

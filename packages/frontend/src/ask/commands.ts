/**
 * Ask's `/` commands: typed alone in the composer, they act on Ask itself
 * instead of being sent. The menu opens on `/` and narrows as you type.
 */

export type SlashCommandName = 'new' | 'resume' | 'topics' | 'stop' | 'reset';

export interface SlashCommand {
  name: SlashCommandName;
  help: string;
}

export const SLASH_COMMANDS: readonly SlashCommand[] = [
  { name: 'new', help: 'Start a new chat' },
  { name: 'resume', help: 'Go back to your previous topic' },
  { name: 'topics', help: 'Find an earlier topic' },
  { name: 'stop', help: 'Stop the answer in progress' },
  { name: 'reset', help: 'Start Ask over' },
];

/** The partial command name when the whole field is `/word`, else null. */
export function typedCommand(text: string): string | null {
  const match = /^\/([a-z]*)$/i.exec(text.trim());
  return match ? match[1].toLowerCase() : null;
}

/** The commands a partial name could mean, in menu order. */
export function matchCommands(partial: string, available: readonly SlashCommand[]): SlashCommand[] {
  return available.filter((command) => command.name.startsWith(partial));
}

/** `text` names one command exactly (`/new`, with or without spaces around it). */
export function exactCommand(text: string): SlashCommandName | null {
  const partial = typedCommand(text);
  return SLASH_COMMANDS.find((command) => command.name === partial)?.name ?? null;
}

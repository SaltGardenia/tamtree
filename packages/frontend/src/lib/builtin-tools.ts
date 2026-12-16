/**
 * The editor's copy for the built-in tools. The server
 * owns what each tool does and whether it is available here
 * (`GET /api/agents/builtin-tools`); this is only how the picker names them.
 */

import { Clock, Code2, Globe, Search, Send, type LucideIcon } from 'lucide-react';

import type { BuiltinToolEntry, BuiltinToolId, CodeRunApproval } from './api/agents';

export interface BuiltinToolCopy {
  id: BuiltinToolId;
  label: string;
  description: string;
  icon: LucideIcon;
  /** Can change things outside Tamtree, so it asks first unless allowed. */
  sideEffecting: boolean;
}

/** In the order the picker lists them: reading first, acting last. */
export const BUILTIN_TOOLS: BuiltinToolCopy[] = [
  {
    id: 'web_fetch',
    label: 'Read web pages',
    description: 'Opens a page by its address and reads its text.',
    icon: Globe,
    sideEffecting: false,
  },
  {
    id: 'web_search',
    label: 'Search the web',
    description: 'Finds pages for a question, then reads them with Read web pages.',
    icon: Search,
    sideEffecting: false,
  },
  {
    id: 'current_datetime',
    label: 'Check the date and time',
    description: 'Knows today’s date and the time in any timezone.',
    icon: Clock,
    sideEffecting: false,
  },
  {
    id: 'http_request',
    label: 'Send HTTP requests',
    description: 'Calls any web API. It can change things, so it asks first unless you allow it.',
    icon: Send,
    sideEffecting: true,
  },
  {
    id: 'code_run',
    label: 'Run code',
    description:
      'Writes and runs short Python programs for exact sums and reshaping data. No internet access.',
    icon: Code2,
    // Asks per its own approval mode, not the "Without asking" switch.
    sideEffecting: false,
  },
];

/** `code_run`'s approval modes, as the picker offers them. */
export const CODE_RUN_APPROVALS: { value: CodeRunApproval; label: string }[] = [
  { value: 'after_untrusted_content', label: 'After it reads the web' },
  { value: 'always', label: 'Every time' },
  { value: 'never', label: 'Never' },
];

export const DEFAULT_CODE_RUN_APPROVAL: CodeRunApproval = 'after_untrusted_content';

const APPROVALS = new Set<string>(CODE_RUN_APPROVALS.map((option) => option.value));

/** What a new agent starts with — the read-only pair and, since
 *  crew economy, `code_run` on its default approval mode. Matches the
 *  server's `AgentCreate` default. */
export const DEFAULT_BUILTIN_TOOLS: BuiltinToolId[] = ['web_fetch', 'current_datetime', 'code_run'];

/** The wire entries off the form's enabled ids and sparse-truthy opt-outs. */
export function builtinEntries(
  ids: string[],
  allowAutonomous: Record<string, boolean>,
  codeRunApproval: CodeRunApproval = DEFAULT_CODE_RUN_APPROVAL,
): BuiltinToolEntry[] {
  return ids.map((id) =>
    id === 'code_run'
      ? { id, allow_autonomous: false, approval: codeRunApproval }
      : { id: id as BuiltinToolId, allow_autonomous: allowAutonomous[id] ?? false },
  );
}

/** The `code_run` entry's approval mode, or the default. */
export function codeRunApprovalOf(entries: BuiltinToolEntry[]): CodeRunApproval {
  return entries.find((entry) => entry.id === 'code_run')?.approval ?? DEFAULT_CODE_RUN_APPROVAL;
}

const KNOWN = new Set<string>(BUILTIN_TOOLS.map((tool) => tool.id));

/** A crew member's `builtin_tools` param, read defensively: the flow JSON is
 *  hand-editable, so anything that is not a known `{id}` entry is dropped. */
export function memberBuiltinEntries(value: unknown): BuiltinToolEntry[] {
  if (!Array.isArray(value)) return [];
  return value.flatMap((entry) =>
    entry && typeof entry === 'object' && KNOWN.has(String((entry as { id?: unknown }).id))
      ? [
          {
            id: String((entry as { id: unknown }).id) as BuiltinToolId,
            allow_autonomous: Boolean((entry as { allow_autonomous?: unknown }).allow_autonomous),
            ...(APPROVALS.has(String((entry as { approval?: unknown }).approval))
              ? { approval: (entry as { approval: CodeRunApproval }).approval }
              : {}),
          },
        ]
      : [],
  );
}

/** Switch one built-in on or off in an entry list; switching off drops its
 *  opt-out with it, so switching back on starts gated again. */
export function toggleBuiltinEntry(entries: BuiltinToolEntry[], id: string): BuiltinToolEntry[] {
  return entries.some((entry) => entry.id === id)
    ? entries.filter((entry) => entry.id !== id)
    : [...entries, { id: id as BuiltinToolId, allow_autonomous: false }];
}

export function setBuiltinAutonomy(
  entries: BuiltinToolEntry[],
  id: string,
  allowed: boolean,
): BuiltinToolEntry[] {
  return entries.map((entry) => (entry.id === id ? { ...entry, allow_autonomous: allowed } : entry));
}

/** Set `code_run`'s approval mode in an entry list. */
export function setCodeRunApproval(
  entries: BuiltinToolEntry[],
  approval: CodeRunApproval,
): BuiltinToolEntry[] {
  return entries.map((entry) => (entry.id === 'code_run' ? { ...entry, approval } : entry));
}

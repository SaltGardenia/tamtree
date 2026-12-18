/**
 * Ask's typing bar: a small WYSIWYG over markdown, in one rounded field that
 * grows with the text, with Send (or Stop) inside it.
 *
 * TipTap with the same markdown pipeline as the instructions editor, minus
 * headings and rules: markdown shortcuts (`**bold**`, `` `code` ``, `- `)
 * format as you type, and what is sent is markdown. Controlled like
 * `InstructionsEditor`: the parent owns `value`.
 *
 * Keys: Enter sends (in a list or code block it starts a new line, and
 * ⌘/Ctrl+Enter sends from anywhere); Shift+Enter breaks the line; ↑ in an
 * empty field edits the last question; `@` opens the agent list, and `/` at
 * the start of an empty field opens the command menu.
 */

import { EditorContent, useEditor, type Editor } from '@tiptap/react';
import StarterKit from '@tiptap/starter-kit';
import { ArrowUp, AtSign, Bold, Code, Italic, List, Square } from 'lucide-react';
import { useEffect, useMemo, useReducer, useRef, useState, type ReactNode } from 'react';
import { Markdown } from 'tiptap-markdown';

import { markdownFromEditor, normalizeMarkdown } from '../components/instructions/instructions-markdown';
import { mentionAtCaret, type RosterAgent } from '../lib/api/assistant';
import { cn } from '../lib/ui/utils';
import { matchCommands, typedCommand, type SlashCommand, type SlashCommandName } from './commands';

export interface AskComposerProps {
  value: string;
  onChange: (markdown: string) => void;
  onSend: () => void;
  onStop: () => void;
  /** ↑ in an empty field: bring back the last question. */
  onEditLast?: () => void;
  roster: RosterAgent[];
  /** What the `/` menu offers right now. */
  commands: readonly SlashCommand[];
  onCommand: (name: SlashCommandName) => void;
  placeholder: string;
  /** A turn is running: an empty field offers Stop instead of Send. */
  running: boolean;
  pending: boolean;
  stopping: boolean;
  /** Bumped to move the caret into the field (starter chips, Edit). */
  focusSignal?: number;
}

function composerExtensions() {
  return [
    StarterKit.configure({
      heading: false,
      horizontalRule: false,
      link: { openOnClick: false, autolink: false },
    }),
    Markdown.configure({ html: false, linkify: false, breaks: true }),
  ];
}

/** The `@partial` before the caret, in the paragraph it is typed in. */
function typingMention(editor: Editor): string | null {
  const { $from, empty } = editor.state.selection;
  if (!empty) return null;
  const before = $from.parent.textBetween(0, $from.parentOffset, undefined, ' ');
  return mentionAtCaret(before, before.length);
}

function inBlockThatTakesEnter(editor: Editor): boolean {
  return editor.isActive('codeBlock') || editor.isActive('listItem');
}

export function AskComposer({
  value,
  onChange,
  onSend,
  onStop,
  onEditLast,
  roster,
  commands,
  onCommand,
  placeholder,
  running,
  pending,
  stopping,
  focusSignal,
}: AskComposerProps) {
  const [typing, setTyping] = useState<string | null>(null);
  const [slash, setSlash] = useState<string | null>(null);
  const [pick, setPick] = useState(0);
  const [showFormat, setShowFormat] = useState(false);

  const matches = useMemo(() => matchAgents(roster, typing), [roster, typing]);

  const commandMatches = useMemo(
    () => (slash === null ? [] : matchCommands(slash, commands)),
    [commands, slash],
  );

  // Handlers registered once with the editor read the live state through refs.
  const live = useRef({ matches, commandMatches, pick, onSend, onEditLast, onChange, onCommand, value });
  live.current = { matches, commandMatches, pick, onSend, onEditLast, onChange, onCommand, value };

  const runCommand = (name: SlashCommandName) => {
    setSlash(null);
    setPick(0);
    live.current.onChange('');
    live.current.onCommand(name);
  };

  const insertMention = (editor: Editor, handle: string) => {
    const partial = typingMention(editor) ?? '';
    const to = editor.state.selection.from;
    editor
      .chain()
      .focus()
      .deleteRange({ from: to - partial.length - 1, to })
      .insertContent(`@${handle} `)
      .run();
    setTyping(null);
    setPick(0);
  };

  const editor = useEditor({
    extensions: composerExtensions(),
    content: value,
    editorProps: {
      attributes: {
        role: 'textbox',
        'aria-multiline': 'true',
        'aria-label': 'Your question',
        class: 'tiptap-instructions min-h-6 w-full focus-visible:outline-none',
      },
      handleKeyDown: (_view, event) => {
        const ed = editorRef.current;
        if (!ed) return false;
        const { matches: list, commandMatches: offered, pick: at } = live.current;
        if (offered.length > 0) {
          if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
            event.preventDefault();
            const step = event.key === 'ArrowDown' ? 1 : -1;
            setPick((index) => (index + step + offered.length) % offered.length);
            return true;
          }
          if ((event.key === 'Enter' && !event.shiftKey) || event.key === 'Tab') {
            event.preventDefault();
            runCommand(offered[Math.min(at, offered.length - 1)].name);
            return true;
          }
          if (event.key === 'Escape') {
            event.stopPropagation();
            setSlash(null);
            return true;
          }
        }
        if (list.length > 0) {
          if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
            event.preventDefault();
            const step = event.key === 'ArrowDown' ? 1 : -1;
            setPick((index) => (index + step + list.length) % list.length);
            return true;
          }
          if (event.key === 'Enter' || event.key === 'Tab') {
            event.preventDefault();
            insertMention(ed, list[Math.min(at, list.length - 1)].handle);
            return true;
          }
          if (event.key === 'Escape') {
            event.stopPropagation();
            setTyping(null);
            return true;
          }
        }
        if (event.key === 'Enter' && (event.metaKey || event.ctrlKey)) {
          event.preventDefault();
          live.current.onSend();
          return true;
        }
        if (event.key === 'Enter' && !event.shiftKey && !inBlockThatTakesEnter(ed)) {
          event.preventDefault();
          live.current.onSend();
          return true;
        }
        if (event.key === 'ArrowUp' && ed.isEmpty && live.current.onEditLast) {
          event.preventDefault();
          live.current.onEditLast();
          return true;
        }
        return false;
      },
    },
    onUpdate: ({ editor: ed }) => {
      const markdown = markdownFromEditor(ed);
      if (markdown !== normalizeMarkdown(live.current.value)) live.current.onChange(markdown);
      setTyping(typingMention(ed));
      setSlash(typedCommand(ed.getText()));
      setPick(0);
    },
    onSelectionUpdate: ({ editor: ed }) => setTyping(typingMention(ed)),
  });
  const editorRef = useRef<Editor | null>(null);
  editorRef.current = editor;

  // Toolbar state follows the caret, which ProseMirror moves without React.
  const [, bump] = useReducer((n: number) => n + 1, 0);
  useEffect(() => {
    if (!editor || editor.isDestroyed) return;
    editor.on('transaction', bump);
    return () => {
      editor.off('transaction', bump);
    };
  }, [editor]);

  // Take outside changes (sent and cleared, a starter chip, Edit).
  useEffect(() => {
    if (!editor || editor.isDestroyed) return;
    if (markdownFromEditor(editor) !== normalizeMarkdown(value)) {
      editor.commands.setContent(value, { emitUpdate: false });
    }
  }, [editor, value]);

  useEffect(() => {
    if (!editor || editor.isDestroyed || !focusSignal) return;
    editor.commands.focus('end');
  }, [editor, focusSignal]);

  const empty = !value.trim();
  const showStop = running && empty;

  return (
    <div className="relative">
      {commandMatches.length > 0 && (
        <CommandList commands={commandMatches} pick={pick} onHover={setPick} onPick={runCommand} />
      )}
      {commandMatches.length === 0 && matches.length > 0 && editor && (
        <AgentList
          agents={matches}
          pick={pick}
          onHover={setPick}
          onPick={(handle) => insertMention(editor, handle)}
        />
      )}

      <div className="ask-composer rounded-[22px] border border-line-2 bg-surface px-4 pt-3 pb-2 shadow-sm transition-shadow focus-within:border-brand/50 focus-within:shadow-[0_0_0_3px_var(--brand-soft)]">
        <div className="relative">
          {editor?.isEmpty && (
            <p aria-hidden className="pointer-events-none absolute text-[15px] leading-normal text-ink-3">
              {placeholder}
            </p>
          )}
          <EditorContent editor={editor} />
        </div>
        <div className="mt-2 flex items-center gap-0.5">
          <ToolButton
            label="Mention an agent"
            onClick={() => editor?.chain().focus().insertContent(editor.isEmpty ? '@' : ' @').run()}
          >
            <AtSign className="size-4" aria-hidden />
          </ToolButton>
          <ToolButton label="Formatting" pressed={showFormat} onClick={() => setShowFormat((was) => !was)}>
            <span aria-hidden className="text-[13px] font-semibold">
              Aa
            </span>
          </ToolButton>
          {showFormat && editor && <FormatButtons editor={editor} />}
          <span className="flex-1" />
          <SendOrStop
            stop={showStop}
            disabled={showStop ? stopping : pending || empty}
            onSend={onSend}
            onStop={onStop}
          />
        </div>
      </div>
    </div>
  );
}

/** Roster agents for the `@partial` being typed, best first: handle, then
 *  name, prefix matches before ones that only contain it. */
function matchAgents(roster: RosterAgent[], typing: string | null): RosterAgent[] {
  if (typing === null) return [];
  const q = typing.toLowerCase();
  const scored = roster
    .map((agent) => {
      const handle = agent.handle.toLowerCase();
      const name = agent.name.toLowerCase();
      const rank = handle.startsWith(q) ? 0 : name.startsWith(q) ? 1 : handle.includes(q) || name.includes(q) ? 2 : 3;
      return { agent, rank };
    })
    .filter((row) => row.rank < 3)
    .sort((a, b) => a.rank - b.rank);
  return scored.slice(0, 8).map((row) => row.agent);
}

function CommandList({
  commands,
  pick,
  onHover,
  onPick,
}: {
  commands: readonly SlashCommand[];
  pick: number;
  onHover: (index: number) => void;
  onPick: (name: SlashCommandName) => void;
}) {
  return (
    <ul
      role="listbox"
      aria-label="Commands"
      className="absolute right-0 bottom-full left-0 mb-2 max-h-72 overflow-y-auto rounded-xl border border-line bg-surface p-1 shadow-pop"
    >
      {commands.map((command, index) => (
        <li
          key={command.name}
          role="option"
          aria-selected={index === pick}
          className={cn(
            'flex cursor-pointer items-baseline gap-3 rounded-lg px-2.5 py-2 text-sm',
            index === pick ? 'bg-hover' : 'hover:bg-hover',
          )}
          onMouseEnter={() => onHover(index)}
          onMouseDown={(event) => {
            event.preventDefault();
            onPick(command.name);
          }}
        >
          <span className="w-16 shrink-0 font-mono font-medium text-ink">/{command.name}</span>
          <span className="truncate text-ink-3">{command.help}</span>
        </li>
      ))}
    </ul>
  );
}

function AgentList({
  agents,
  pick,
  onHover,
  onPick,
}: {
  agents: RosterAgent[];
  pick: number;
  onHover: (index: number) => void;
  onPick: (handle: string) => void;
}) {
  return (
    <ul
      role="listbox"
      aria-label="Agents"
      className="absolute right-0 bottom-full left-0 mb-2 max-h-72 overflow-y-auto rounded-xl border border-line bg-surface p-1 shadow-pop"
    >
      {agents.map((agent, index) => (
        <li
          key={agent.id}
          role="option"
          aria-selected={index === pick}
          className={cn(
            'flex cursor-pointer items-center gap-2.5 rounded-lg px-2.5 py-2 text-sm',
            index === pick ? 'bg-hover' : 'hover:bg-hover',
          )}
          onMouseEnter={() => onHover(index)}
          onMouseDown={(event) => {
            event.preventDefault();
            onPick(agent.handle);
          }}
        >
          <span
            aria-hidden
            className="flex size-7 shrink-0 items-center justify-center rounded-full bg-brand-soft text-xs font-semibold text-brand-ink uppercase"
          >
            {(agent.name || agent.handle).slice(0, 1)}
          </span>
          <span className="flex min-w-0 flex-col">
            <span className="truncate font-medium text-ink">
              {agent.name && agent.name !== agent.handle ? agent.name : `@${agent.handle}`}
              {agent.name && agent.name !== agent.handle && (
                <span className="ml-1.5 font-mono text-xs font-normal text-ink-3">@{agent.handle}</span>
              )}
            </span>
            {agent.description && <span className="truncate text-xs text-ink-3">{agent.description}</span>}
          </span>
        </li>
      ))}
    </ul>
  );
}

/** Bold, italic, code and a list, shown under **Aa**. */
function FormatButtons({ editor }: { editor: Editor }) {
  return (
    <>
      <span aria-hidden className="mx-1 h-4 w-px bg-line" />
      <ToolButton label="Bold" pressed={editor.isActive('bold')} onClick={() => editor.chain().focus().toggleBold().run()}>
        <Bold className="size-4" aria-hidden />
      </ToolButton>
      <ToolButton label="Italic" pressed={editor.isActive('italic')} onClick={() => editor.chain().focus().toggleItalic().run()}>
        <Italic className="size-4" aria-hidden />
      </ToolButton>
      <ToolButton label="Code" pressed={editor.isActive('code')} onClick={() => editor.chain().focus().toggleCode().run()}>
        <Code className="size-4" aria-hidden />
      </ToolButton>
      <ToolButton
        label="Bulleted list"
        pressed={editor.isActive('bulletList')}
        onClick={() => editor.chain().focus().toggleBulletList().run()}
      >
        <List className="size-4" aria-hidden />
      </ToolButton>
    </>
  );
}

/** Send, or Stop while a turn runs and the field is empty. */
function SendOrStop({
  stop,
  disabled,
  onSend,
  onStop,
}: {
  stop: boolean;
  disabled: boolean;
  onSend: () => void;
  onStop: () => void;
}) {
  return stop ? (
    <button
      type="button"
      aria-label="Stop"
      title="Stop this answer"
      disabled={disabled}
      onClick={onStop}
      className="flex size-9 items-center justify-center rounded-full bg-ink text-surface transition hover:opacity-90 disabled:opacity-50"
    >
      <Square className="size-3.5 fill-current" aria-hidden />
    </button>
  ) : (
    <button
      type="button"
      aria-label="Send"
      title="Send (Enter)"
      disabled={disabled}
      onClick={onSend}
      className="flex size-9 items-center justify-center rounded-full bg-brand text-white transition hover:bg-brand-hover disabled:bg-surface-2 disabled:text-ink-3"
    >
      <ArrowUp className="size-[18px]" aria-hidden />
    </button>
  );
}

function ToolButton({
  label,
  pressed,
  onClick,
  children,
}: {
  label: string;
  pressed?: boolean;
  onClick: () => void;
  children: ReactNode;
}) {
  return (
    <button
      type="button"
      aria-label={label}
      title={label}
      aria-pressed={pressed}
      onMouseDown={(event) => event.preventDefault()}
      onClick={onClick}
      className={cn(
        'flex size-8 items-center justify-center rounded-lg text-ink-3 transition hover:bg-hover hover:text-ink',
        pressed && 'bg-hover text-ink',
      )}
    >
      {children}
    </button>
  );
}

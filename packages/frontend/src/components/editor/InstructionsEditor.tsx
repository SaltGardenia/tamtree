/**
 * The agent's instructions field — a TipTap WYSIWYG over
 * a plain markdown string, with a raw-markdown escape hatch.
 *
 * Controlled: the parent form owns `value` and this never stores anything of its
 * own, so IA1 holds (instructions stay one opaque markdown string) and the
 * dirty-save bar keeps working unchanged. Which of the two editors is showing is
 * transient render state, never persisted — the `ExpressionModeField`
 * precedent, down to the label-row toggle.
 *
 * The round-trip guard decides **which editor opens** from the value this
 * mounted with: if TipTap's markdown of that string would not come back
 * identical, the field opens raw rather than rewriting instructions the user did
 * not touch. The *notice* tracks the live string instead, so it clears itself as
 * soon as the user has edited the text it is complaining about — and it can only
 * ever appear in raw mode, since anything the WYSIWYG emits is lossless by
 * construction. See `instructions-markdown.ts` for the law itself and why the
 * pipeline is configured the way it is.
 */

import { EditorContent, useEditor, type Editor } from '@tiptap/react';
import {
  Bold,
  Code,
  Heading2,
  Heading3,
  Italic,
  List,
  ListOrdered,
  Minus,
  Quote,
  SquareCode,
} from 'lucide-react';
import { useEffect, useMemo, useReducer, useRef, useState, type ReactNode } from 'react';

import {
  INSTRUCTIONS_PLACEHOLDER,
  instructionsExtensions,
  isLosslessMarkdown,
  markdownFromEditor,
  normalizeMarkdown,
  roundTripMarkdown,
} from './instructions-markdown';
import { Label } from '../ui';
import { cn } from '../../lib/ui/utils';

export interface InstructionsEditorProps {
  value: string;
  onChange: (markdown: string) => void;
  /** Names both editors, so a test or a screen reader finds one control either
   *  side of the toggle. */
  label?: string;
  /** Rows the field shows before it grows — 16 on the page, 8 in the drawer. */
  minRows?: number;
  /** Shown while the document is empty. Defaults to the agent-instructions
   *  wording; the skills editor (reuses this component rather than
   *  standing up a second TipTap) passes its own, because a SKILL.md body is
   *  briefing a *skill*, not an agent. */
  placeholder?: string;
}

/** ~21px of line box per row, matching the 13px/relaxed type below. */
const ROW_PX = 21;

export function InstructionsEditor({
  value,
  onChange,
  label = 'Instructions',
  minRows = 16,
  placeholder = INSTRUCTIONS_PLACEHOLDER,
}: InstructionsEditorProps) {
  /* Whether the *current* string survives the visual editor. Memoized on the
     string, so it costs one throwaway parse per distinct value — and it can
     only ever be true in raw mode, because anything the WYSIWYG emits is
     lossless by construction. Keeping it live is what stops the notice going
     stale under someone editing the very text it is complaining about. */
  const lossy = useMemo(() => !isLosslessMarkdown(value), [value]);
  /* Which editor *opens* is the mount-time judgement, and only that: re-judging
     would yank the user into raw mode the moment they typed a lone `*`. */
  const [raw, setRaw] = useState(lossy);
  const minHeight = minRows * ROW_PX;

  // `onUpdate` is registered once, so it reads the live value through a ref.
  const valueRef = useRef(value);
  valueRef.current = value;

  const editor = useEditor({
    extensions: instructionsExtensions(),
    content: value,
    editorProps: {
      attributes: {
        /* ProseMirror gives a contenteditable div no role of its own, so
           assistive tech — and `getByRole('textbox')` — would not see a text
           field here at all. Naming it makes the same query find whichever of
           the two editors is showing. */
        role: 'textbox',
        'aria-multiline': 'true',
        'aria-label': label,
        class: cn(
          'tiptap-instructions w-full px-[11px] py-[7px] text-sm leading-relaxed text-ink',
          'focus-visible:outline-none',
        ),
        style: `min-height:${minHeight}px`,
      },
    },
    onUpdate: ({ editor }) => {
      /* Only report an actual change. ProseMirror emits document transactions
         the user did not make — StarterKit's `trailingNode` appends a paragraph
         after a list, for one — and forwarding those would light up the dirty
         bar on a page nobody edited. */
      const markdown = markdownFromEditor(editor);
      if (markdown !== normalizeMarkdown(valueRef.current)) onChange(markdown);
    },
  });

  /* The toolbar reflects the cursor, which ProseMirror moves without telling
     React. One bump per transaction is cheaper than a selector subscription and
     needs no equality function to get right. */
  const [, bump] = useReducer((n: number) => n + 1, 0);
  useEffect(() => {
    if (!editor) return;
    editor.on('transaction', bump);
    return () => {
      editor.off('transaction', bump);
    };
  }, [editor]);

  /* Pull an outside change in — a fresh load, or Discard on the dirty bar.
     `onUpdate` already told the parent about our own edits, so by the time that
     value comes back the comparison holds and the caret is left alone. */
  useEffect(() => {
    if (!editor || raw) return;
    if (markdownFromEditor(editor) !== normalizeMarkdown(value)) {
      editor.commands.setContent(value, { emitUpdate: false });
    }
  }, [editor, value, raw]);

  const rawRef = useRef<HTMLTextAreaElement>(null);
  /* On a toggle (not on mount) put the caret in whichever editor just appeared.
     Keyed on the previous `raw` rather than on "have we rendered yet": `useEditor`
     returns `null` on the first render and the instance on the next, so a
     first-render flag is already spent by the time this effect can do anything,
     and it focused the body **on mount** on every page carrying an editor. The
     browser then scrolled that editor into view, which on a long create page
     means landing part-scrolled with the sticky hero over the first heading. */
  const prevRaw = useRef(raw);
  useEffect(() => {
    if (!editor) return;
    const toggled = prevRaw.current !== raw;
    prevRaw.current = raw;
    if (!toggled) return;
    if (raw) rawRef.current?.focus();
    else editor.commands.focus('end');
  }, [raw, editor]);

  /** Convert: the WYSIWYG normalization applied as an explicit user
   *  edit, so the dirty bar shows it and Discard undoes it. */
  const convert = () => {
    onChange(roundTripMarkdown(value));
    setRaw(false); // `lossy` follows the new value on its own
  };

  return (
    <div className="flex flex-col gap-1.5">
      <div className="flex items-center justify-between gap-3">
        <Label>{label}</Label>
        {/* A control restyle only — same `raw` state, same
            caret-restore effect above, same lossy behaviour. Kept as a
            `button`/`aria-pressed` pair (not `role="switch"`) so this stays
            the same accessible control existing callers already query by
            name; the two-position look is decoration on top of it. Both
            segment labels stay visible so the active one reads from its own
            weight and wash, never colour alone. */}
        <button
          type="button"
          aria-pressed={raw}
          aria-label="Raw markdown"
          onClick={() => setRaw((m) => !m)}
          className="flex items-center gap-0.5 rounded-sm border border-line-2 bg-surface-2 p-0.5"
        >
          <span
            aria-hidden
            className={cn(
              'rounded-sm px-2 py-[3px] text-xs',
              raw ? 'text-ink-3' : 'bg-surface font-semibold text-ink',
            )}
          >
            WYSIWYG
          </span>
          <span
            aria-hidden
            className={cn(
              'rounded-sm px-2 py-[3px] text-xs',
              raw ? 'bg-brand-soft font-semibold text-brand-ink' : 'text-ink-3',
            )}
          >
            Markdown
          </span>
        </button>
      </div>

      {lossy && (
        <div className="rounded-btn border border-line bg-surface-2 px-3 py-2.5 text-sm text-ink-2">
          This text uses formatting the visual editor would change — edit it as markdown, or{' '}
          <button
            type="button"
            onClick={convert}
            className="font-semibold text-brand-ink hover:underline"
          >
            Convert
          </button>
          .
        </div>
      )}

      <div className="rounded-btn border border-line-2 bg-surface focus-within:outline-2 focus-within:outline-offset-1 focus-within:outline-brand">
        {raw && (
          <textarea
            ref={rawRef}
            aria-label={label}
            spellCheck={false}
            value={value}
            onChange={(event) => onChange(event.target.value)}
            style={{ minHeight }}
            className="w-full resize-y bg-transparent px-[11px] py-[7px] font-mono text-sm leading-relaxed text-ink focus-visible:outline-none"
          />
        )}
        {/* Hidden rather than unmounted: tearing the ProseMirror view down and
            rebuilding it on every toggle throws away the undo history and
            re-runs the schema's appending plugins. `hidden` keeps it out of the
            accessibility tree, so only one control answers to the label. */}
        <div hidden={raw}>
          <Toolbar editor={editor} />
          <div className="relative">
            {editor?.isEmpty && (
              <p
                aria-hidden
                className="pointer-events-none absolute px-[11px] py-[7px] text-sm leading-relaxed text-ink-3"
              >
                {placeholder}
              </p>
            )}
            <EditorContent editor={editor} />
          </div>
        </div>
      </div>
    </div>
  );
}

/** The subset. Every one of these has a keyboard shortcut of its own
 *  (⌘B, `## `, `- `, ``` ``` ```); the buttons are the discoverable half. */
function Toolbar({ editor }: { editor: Editor | null }) {
  if (!editor) return null;
  return (
    <div className="flex flex-wrap items-center gap-0.5 border-b border-line px-1.5 py-1">
      <ToolbarButton
        label="Bold"
        icon={<Bold size={14} />}
        active={editor.isActive('bold')}
        onClick={() => editor.chain().focus().toggleBold().run()}
      />
      <ToolbarButton
        label="Italic"
        icon={<Italic size={14} />}
        active={editor.isActive('italic')}
        onClick={() => editor.chain().focus().toggleItalic().run()}
      />
      <ToolbarSeparator />
      <ToolbarButton
        label="Heading"
        icon={<Heading2 size={14} />}
        active={editor.isActive('heading', { level: 2 })}
        onClick={() => editor.chain().focus().toggleHeading({ level: 2 }).run()}
      />
      <ToolbarButton
        label="Subheading"
        icon={<Heading3 size={14} />}
        active={editor.isActive('heading', { level: 3 })}
        onClick={() => editor.chain().focus().toggleHeading({ level: 3 }).run()}
      />
      <ToolbarSeparator />
      <ToolbarButton
        label="Bulleted list"
        icon={<List size={14} />}
        active={editor.isActive('bulletList')}
        onClick={() => editor.chain().focus().toggleBulletList().run()}
      />
      <ToolbarButton
        label="Numbered list"
        icon={<ListOrdered size={14} />}
        active={editor.isActive('orderedList')}
        onClick={() => editor.chain().focus().toggleOrderedList().run()}
      />
      <ToolbarButton
        label="Quote"
        icon={<Quote size={14} />}
        active={editor.isActive('blockquote')}
        onClick={() => editor.chain().focus().toggleBlockquote().run()}
      />
      <ToolbarSeparator />
      <ToolbarButton
        label="Code"
        icon={<Code size={14} />}
        active={editor.isActive('code')}
        onClick={() => editor.chain().focus().toggleCode().run()}
      />
      <ToolbarButton
        label="Code block"
        icon={<SquareCode size={14} />}
        active={editor.isActive('codeBlock')}
        onClick={() => editor.chain().focus().toggleCodeBlock().run()}
      />
      <ToolbarButton
        label="Divider"
        icon={<Minus size={14} />}
        active={false}
        onClick={() => editor.chain().focus().setHorizontalRule().run()}
      />
    </div>
  );
}

function ToolbarButton({
  label,
  icon,
  active,
  onClick,
}: {
  label: string;
  icon: ReactNode;
  active: boolean;
  onClick: () => void;
}) {
  return (
    <button
      type="button"
      aria-label={label}
      aria-pressed={active}
      title={label}
      onClick={onClick}
      className={cn(
        'flex size-7 items-center justify-center rounded-sm',
        active ? 'bg-brand-soft text-brand-ink' : 'text-ink-3 hover:bg-hover hover:text-ink',
      )}
    >
      {icon}
    </button>
  );
}

function ToolbarSeparator() {
  return <span aria-hidden className="mx-1 h-4 w-px bg-line-2" />;
}

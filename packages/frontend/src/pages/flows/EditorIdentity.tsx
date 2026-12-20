import { useEffect, useState } from 'react';
import { ArrowLeft, FileCode2 } from 'lucide-react';
import { Link } from 'react-router';

import { TemplateOriginChip } from '../../components/TemplateOriginChip';
import { TemplateUpdateChip } from '../../components/TemplateUpdateChip';
import { Popover, PopoverContent, PopoverTrigger } from '../../components/ui';
import type { FlowLintIssue } from '../../editor/flow-lint';

/** What the editor toolbar hands its identity cluster. */
export interface EditorIdentityProps {
  flowId: string;
  name: string;
  flowType: string;
  /** Unsaved changes: leaving by the back link asks first. */
  dirty: boolean;
  isManagedByCode: boolean;
  /** Lint about the flow as a whole rather than one step. */
  flowLevelLint: readonly FlowLintIssue[];
  onRename: (name: string) => void;
}

/** The toolbar's left cluster: the way back to the list, the flow's name
 *  (click to rename), its kind, where it came from, and flow-level warnings. */
export function EditorIdentity({
  flowId,
  name,
  flowType,
  dirty,
  isManagedByCode,
  flowLevelLint,
  onRename,
}: EditorIdentityProps) {
  return (
  <>
    {/* The app-shell header row is gone on this route, so the way out
        comes back here. It is the crumb that header used to carry, not a new
        control — the shell's own `pageHeader.back` link in the same words. */}
    <Link
      to="/flows"
      title="Back to workflows"
      className="flex shrink-0 items-center gap-1.5 rounded-sm px-1.5 py-1 text-sm font-medium text-ink-2 hover:bg-surface-2 hover:text-ink"
      onClick={(event) => {
        if (dirty && !window.confirm('Leave without saving your changes?')) event.preventDefault();
      }}
    >
      <ArrowLeft className="h-4 w-4 shrink-0 text-ink-3" aria-hidden />
      <span className="max-md:sr-only">Workflows</span>
    </Link>
    <span className="h-5 w-px shrink-0 bg-line" aria-hidden />
    <EditableFlowName name={name} onRename={onRename} />
    <span
      className={
        flowType === 'crew'
          ? 'shrink-0 rounded-full bg-brand-soft px-2 py-0.5 text-sm font-semibold text-brand-ink'
          : 'shrink-0 rounded-full bg-running-soft px-2 py-0.5 text-sm font-semibold text-running-ink'
      }
    >
      {flowType === 'crew' ? 'AI crew' : 'Step-by-step'}
    </span>
    <TemplateOriginChip kind="Flow" resourceId={flowId} />
    <TemplateUpdateChip flowId={flowId} />
    {isManagedByCode && <CodeManagedChip />}
    {/* No crew hint sentence: the chip to its left already says "AI crew". */}
    {flowLevelLint.map((issue) => (
      <span key={issue.message} className="truncate text-sm font-medium text-warn-ink">
        ⚠ {issue.message}
      </span>
    ))}
  </>
  );
}

/** The editor title was read-only, so the only way to
 *  rename a flow was the settings-error-handler dialog or an out-of-band API
 *  call. Click to edit; Enter/blur commits a real change, Escape reverts. */
function EditableFlowName({
  name,
  onRename,
}: {
  name: string;
  onRename: (name: string) => void;
}) {
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(name);

  useEffect(() => {
    if (!editing) setDraft(name);
  }, [name, editing]);

  if (!editing) {
    return (
      <button
        type="button"
        aria-label="Rename workflow"
        title="Rename"
        className="max-w-[280px] truncate rounded px-1 text-base font-[650] text-ink hover:bg-surface-2"
        onClick={() => setEditing(true)}
      >
        {name}
      </button>
    );
  }

  const commit = () => {
    setEditing(false);
    const trimmed = draft.trim();
    if (trimmed && trimmed !== name) onRename(trimmed);
  };

  return (
    <input
      autoFocus
      aria-label="Workflow name"
      value={draft}
      onFocus={(event) => event.target.select()}
      onChange={(event) => setDraft(event.target.value)}
      onBlur={commit}
      onKeyDown={(event) => {
        if (event.key === 'Enter') {
          event.preventDefault();
          commit();
        } else if (event.key === 'Escape') {
          /* Claim the press, the same way Enter does. This field commits on
             blur, and the editor's Escape chain (`editor/canvas/keyboard.ts`) blurs a
             focused field as its first layer — so without this, an Escape
             pressed to *revert* the name blurred the input, `onBlur` ran
             `commit` on the closure's still-unreverted draft, and the revert
             saved the very edit it was cancelling. */
          event.preventDefault();
          setDraft(name);
          setEditing(false);
        }
      }}
      className="max-w-[280px] rounded border border-line-2 bg-surface px-1.5 py-0.5 text-base font-[650] text-ink focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-brand"
    />
  );
}

/**
 * "this workflow is managed by code", as a chip rather than a banner.
 *
 * It used to be a full-width warning strip, permanently on, above the canvas.
 * Two things were wrong with that. It is not an event — nothing just happened,
 * the flow has been code-managed since it was compiled — and a permanent alert
 * is one the reader stops seeing, which is the opposite of what a guard rail is
 * for. And it cost ~40px of canvas to shout a fact at the one person who
 * already knows it, forever.
 *
 * So: a chip beside the flow name (glanceable, permanent, cheap) with the
 * banner's full sentence one click away. Nothing is lost — the sentence that
 * actually matters, the one about `tamtree push` overwriting your edit, is also
 * repeated verbatim in the override-confirm dialog you must pass to save.
 */
function CodeManagedChip() {
  const [open, setOpen] = useState(false);
  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger asChild>
        <button
          type="button"
          aria-label="This workflow is managed by code — what that means"
          className="flex shrink-0 items-center gap-1 rounded-full bg-warn-soft px-2 py-0.5 text-sm font-semibold text-warn-ink hover:opacity-80"
        >
          <FileCode2 className="h-3.5 w-3.5" aria-hidden />
          Code-managed
        </button>
      </PopoverTrigger>
      <PopoverContent align="start" className="w-[340px] p-3">
        <p className="text-sm leading-snug text-ink-2">
          This workflow is managed by code — the repository is its source of truth. Edit it in
          code and run <code className="font-mono text-ink">tamtree push</code>. Saving here
          overrides that, and the next push will overwrite your change.
        </p>
      </PopoverContent>
    </Popover>
  );
}

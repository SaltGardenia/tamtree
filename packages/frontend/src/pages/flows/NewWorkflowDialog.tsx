/**
 * The "New workflow" choice (first-run, crew-canvas). Two cards —
 * a step-by-step pipeline or an AI crew — each now carrying a mini-canvas
 * thumbnail so a first-time user can predict what the choice opens, plus a line
 * noting the two compose later. Extracted from FlowsPage so the choice is
 * snapshot-testable in both selection states; the button accessible names
 * ("New workflow" / "Create & open canvas") are load-bearing for journey.spec.
 */

import { useEffect, useRef, useState } from 'react';

import {
  Button,
  Field,
  Input,
  Label,
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '../../components/ui';
import type { Folder, Project } from '../../lib/api/organization';
import { TemplateThumbnail, WorkflowKindThumbnail } from '../../editor/WorkflowKindThumbnail';
import type { WorkflowKind } from './FlowsPage';

const CARDS: { kind: WorkflowKind; title: string; blurb: string }[] = [
  {
    kind: 'pipeline',
    title: 'Step by step',
    blurb: 'Fixed steps in order. For data, alerts and syncs.',
  },
  {
    kind: 'crew',
    title: 'AI crew',
    blurb: 'An agent picks the steps. For chat and research.',
  },
];

/** Every workflow used to start life as a hardcoded
 *  "Untitled workflow", which is what filled the listing with indistinguishable
 *  rows. A type-based default at least says what it is until the author
 *  renames it — and renaming is now possible. */
/** The folder picker's "No folder" value — Radix Select refuses `''`. */
const UNFILED = 'unfiled';

function defaultNameFor(kind: WorkflowKind): string {
  return kind === 'crew' ? 'New crew' : 'New pipeline';
}

export function NewWorkflowDialog({
  kind,
  onKindChange,
  onCreate,
  onClose,
  creating,
  error,
  folders = [],
  projects = [],
  onBrowseTemplates,
}: {
  kind: WorkflowKind;
  onKindChange: (kind: WorkflowKind) => void;
  /** `isDefault`: the name is the type's default, untouched — the caller may
   *  number it ("New pipeline 2") when that name is taken. `folderId`: where
   *  to file it, `null` for unfiled. */
  onCreate: (name: string, isDefault: boolean, folderId: string | null) => void;
  onClose: () => void;
  creating: boolean;
  error?: string | null;
  /** authz: offered only when the workspace has folders. A project
   *  member must choose one in their project; the server says so if not. */
  folders?: readonly Folder[];
  projects?: readonly Project[];
  /** Leaves the dialog for the Templates page — a template implies its own
   *  kind and name, so nothing typed here carries over. Omitted: no row. */
  onBrowseTemplates?: () => void;
}) {
  const [name, setName] = useState(() => defaultNameFor(kind));
  const [folderId, setFolderId] = useState<string>(UNFILED);
  const projectName = new Map(projects.map((project) => [project.id, project.name]));
  // Tracks whether the author has typed a name of their own — once they have,
  // switching cards must not clobber it with the other kind's default.
  const nameTouched = useRef(false);
  useEffect(() => {
    if (!nameTouched.current) setName(defaultNameFor(kind));
  }, [kind]);
  const trimmedName = name.trim();
  return (
    <div
      className="fixed inset-0 z-50 flex items-end justify-center bg-ink/40 p-0 sm:items-center sm:p-4"
      role="presentation"
      onClick={onClose}
    >
      <form
        role="dialog"
        aria-labelledby="new-workflow-title"
        className="flex max-h-[100dvh] w-full max-w-xl flex-col rounded-t border border-line bg-surface sm:max-h-[calc(100dvh-2rem)] sm:rounded"
        onClick={(event) => event.stopPropagation()}
        onSubmit={(event) => {
          event.preventDefault();
          if (!trimmedName || creating) return;
          onCreate(trimmedName, !nameTouched.current, folderId === UNFILED ? null : folderId);
        }}
      >
        <div className="flex items-center justify-between border-b border-line px-5 py-3">
          <h2 id="new-workflow-title" className="text-lg font-semibold text-ink">
            New workflow
          </h2>
          <button
            type="button"
            className="text-ink-3 hover:text-ink"
            aria-label="Close"
            onClick={onClose}
          >
            ✕
          </button>
        </div>
        <div className="min-h-0 flex-1 space-y-4 overflow-y-auto px-5 py-4">
          {onBrowseTemplates && (
            <>
              {/* The quick path leads: most people want a working start, not a
                  blank canvas. It leaves the dialog, so it comes before the
                  fields that only apply to building from scratch. */}
              <button
                type="button"
                className="group flex w-full items-center gap-3 rounded border border-brand/40 bg-brand-soft/30 px-3 py-2.5 text-left transition-colors hover:border-brand hover:bg-brand-soft/60"
                onClick={onBrowseTemplates}
              >
                <span className="hidden w-[84px] shrink-0 sm:block" aria-hidden>
                  <TemplateThumbnail />
                </span>
                <span className="min-w-0 flex-1">
                  <span className="block text-sm font-semibold text-ink">
                    Start from a template
                  </span>
                  <span className="block text-sm leading-snug text-ink-3">
                    Ready-made and wired up. Connect your accounts and run.
                  </span>
                </span>
                <span
                  className="shrink-0 text-sm font-medium text-brand-ink transition-transform group-hover:translate-x-0.5"
                  aria-hidden
                >
                  Browse →
                </span>
              </button>
              {/* The two paths are alternatives, not steps: a hairline rule
                  with a centred "or" says so without adding another box. The
                  word stays readable to screen readers; only the rules hide. */}
              <div className="flex items-center gap-3 px-1">
                <span className="h-px flex-1 bg-line" aria-hidden />
                <span className="text-xs font-bold uppercase tracking-wider text-ink-2">or</span>
                <span className="h-px flex-1 bg-line" aria-hidden />
              </div>
            </>
          )}
          <section
            aria-labelledby="new-workflow-scratch"
            className="space-y-4 rounded border border-line bg-surface-2/40 p-4"
          >
            <div>
              <h3 id="new-workflow-scratch" className="text-base font-semibold text-ink">
                Build from scratch
              </h3>
              <p className="text-sm text-ink-3">Name it, then pick the kind you are building.</p>
            </div>
          <Field htmlFor="new-workflow-name" label="Name" error={error}>
            {(field) => (
              <Input
                {...field}
                autoFocus
                value={name}
                onFocus={(event) => event.target.select()}
                onChange={(event) => {
                  nameTouched.current = true;
                  setName(event.target.value);
                }}
              />
            )}
          </Field>
          {folders.length > 0 && (
            <Field
              htmlFor="new-workflow-folder"
              label="Folder"
              hint="A workflow in a project’s folder belongs to that project."
            >
              <Select value={folderId} onValueChange={setFolderId}>
                <SelectTrigger id="new-workflow-folder" aria-describedby="new-workflow-folder-hint">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value={UNFILED}>No folder</SelectItem>
                  {folders.map((folder) => {
                    const project = folder.project_id ? projectName.get(folder.project_id) : undefined;
                    return (
                      <SelectItem key={folder.id} value={folder.id}>
                        {project ? `${folder.name} · ${project}` : folder.name}
                      </SelectItem>
                    );
                  })}
                </SelectContent>
              </Select>
            </Field>
          )}
          <div>
            {/* Not a `Field`: a group of buttons, not one focusable input. */}
            <Label as="span" className="mb-2 block">
              Kind of workflow
            </Label>
            <div className="grid grid-cols-2 gap-2">
              {CARDS.map((card) => (
                <button
                  key={card.kind}
                  type="button"
                  aria-pressed={kind === card.kind}
                  title="You can combine both later — a crew can run as a pipeline step."
                  className={`flex flex-col gap-2 rounded border px-3 py-2.5 text-left transition-colors ${
                    kind === card.kind
                      ? 'border-brand bg-brand-soft/40'
                      : 'border-line hover:bg-surface-2'
                  }`}
                  onClick={() => onKindChange(card.kind)}
                >
                  <span className="block" aria-hidden>
                    <WorkflowKindThumbnail kind={card.kind} />
                  </span>
                  <span className="min-w-0">
                    <span className="block text-sm font-semibold text-ink">{card.title}</span>
                    <span className="block text-sm leading-snug text-ink-3">{card.blurb}</span>
                  </span>
                </button>
              ))}
            </div>
          </div>
          </section>
        </div>
        <div className="flex items-center gap-2 border-t border-line px-5 py-3">
          {/* Starts as a draft: publish gates triggers and production chat, not
              test runs. Kept to one short line. */}
          <p className="hidden text-sm text-ink-3 sm:block">Starts as a draft you can test now.</p>
          <span className="ml-auto" />
          <Button variant="ghost" size="sm" type="button" onClick={onClose}>
            Cancel
          </Button>
          <Button size="sm" type="submit" disabled={creating || !trimmedName}>
            {creating ? 'Creating…' : 'Create & open canvas'}
          </Button>
        </div>
      </form>
    </div>
  );
}

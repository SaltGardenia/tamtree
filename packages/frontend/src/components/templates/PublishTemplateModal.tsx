/**
 * Publish a flow into the workspace catalog.
 *
 * Opened from the flow editor's overflow menu. Three things happen in it, in
 * the order puts them: it shows what the package will carry and **what
 * will be stripped** (the part people are surprised by, in a good way), it
 * collects the catalog metadata with the derived values pre-filled, and it
 * previews the cover as those values change — seeing the cover assemble is the
 * moment the feature feels finished.
 *
 * Everything shown before the form comes from `GET /flows/:id/publish-preview`,
 * which runs the real export closure and the real secret scan. So the strip
 * list is a reading of the package that would actually be published rather
 * than a description of what the exporter is believed to do, and a flow
 * carrying credential material is refused here — before the form is filled in
 * — with the same message publishing would have given after.
 *
 * Refusals are rendered as the server wrote them. The publish contract
 * already answers in plain language, naming the conflicting row ("another
 * editor published 'x'; ask them to unpublish it first"), and the catalog
 * block's own validators write the sentence for a too-long title. Re-deriving
 * that copy from error codes here would only produce a vaguer second version
 * of it.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';

import { TemplateCover } from '../TemplateCover';
import {
  Button,
  Checkbox,
  Field,
  Input,
  Modal,
  Notice,
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
  TagInput,
  Textarea,
} from '../ui';
import { ApiError } from '../../lib/api/api';
import { CATEGORY_LABEL } from '../../lib/templates/template-card';
import {
  getPublishPreview,
  publishTemplate,
  type PublishCatalogPrefill,
  type PublishPreview,
  type PublishStripped,
  type PublishedTemplate,
} from '../../lib/api/templates';

/** The server's sentence, or a fallback for the errors that have none worth
 *  showing (a 500 says nothing a person can act on). */
function errorMessage(cause: unknown, fallback: string): string {
  if (cause instanceof ApiError && cause.status !== 500) return cause.message;
  return fallback;
}

const STRIP_HEADING: Record<PublishStripped['kind'], string> = {
  credentials: 'Credentials',
  knowledge: 'Knowledge bases',
  triggers: 'Triggers',
};

const STRIP_KINDS = ['credentials', 'knowledge', 'triggers'] as const;

/** The first step. Grouped by kind so the three rules read as three
 *  rules, however many lines each turns out to have. */
function StripList({ stripped }: { stripped: PublishStripped[] }) {
  const kinds = STRIP_KINDS.filter((kind) => stripped.some((item) => item.kind === kind));
  if (kinds.length === 0) {
    return (
      <p className="text-sm text-ink-3">
        Nothing has to be stripped — this flow carries no credentials, knowledge bases or
        triggers.
      </p>
    );
  }
  return (
    <div className="space-y-2.5">
      {kinds.map((kind) => (
        <div key={kind}>
          <p className="text-sm font-semibold text-ink">{STRIP_HEADING[kind]}</p>
          <ul className="mt-1 list-disc space-y-1 pl-5 text-sm text-ink-2">
            {stripped
              .filter((item) => item.kind === kind)
              .map((item) => (
                <li key={item.detail}>{item.detail}</li>
              ))}
          </ul>
        </div>
      ))}
    </div>
  );
}

/** The form's own state. Every field starts at the preview's derived value and
 *  is sent back only if it was changed — the server merges edits over its
 *  derivation, so sending an untouched field would just re-assert what it
 *  already computed. */
interface Draft {
  title: string;
  category: string;
  summary: string;
  tags: string[];
}

function draftFrom(prefill: PublishCatalogPrefill): Draft {
  return {
    title: prefill.title,
    category: prefill.category,
    summary: prefill.summary,
    tags: prefill.tags,
  };
}

function editsFrom(draft: Draft, prefill: PublishCatalogPrefill): Partial<PublishCatalogPrefill> {
  const edits: Partial<PublishCatalogPrefill> = {};
  if (draft.title.trim() !== prefill.title) edits.title = draft.title.trim();
  if (draft.category !== prefill.category) edits.category = draft.category;
  if (draft.summary.trim() !== prefill.summary) edits.summary = draft.summary.trim();
  if (draft.tags.join(' ') !== prefill.tags.join(' ')) edits.tags = draft.tags;
  return edits;
}

function PublishForm({
  preview,
  onClose,
  onPublished,
}: {
  preview: PublishPreview;
  onClose: () => void;
  onPublished: (published: PublishedTemplate) => void;
}) {
  const queryClient = useQueryClient();
  const [draft, setDraft] = useState<Draft>(() => draftFrom(preview.catalog));

  const publish = useMutation({
    mutationFn: () => publishTemplate(preview.flow_id, editsFrom(draft, preview.catalog)),
    onSuccess: (published) => {
      void queryClient.invalidateQueries({ queryKey: ['templates', 'catalog'] });
      onPublished(published);
    },
  });

  /* The live cover. It is the same component the catalog wall draws, handed
     the draft's values rather than a stored entry's — which is why changing
     the category recolours it here exactly as it will there. `shape` comes
     from the preview and does not change: it is the flow's structure, and the
     form cannot edit that. */
  const coverEntry = {
    id: `workspace/${preview.slug}`,
    name: preview.name,
    title: draft.title || preview.catalog.title,
    category: draft.category,
    integrations: preview.catalog.integrations,
    shape: preview.shape,
  };

  return (
    <>
      <div className="max-h-[60vh] space-y-5 overflow-y-auto">
        {preview.published && (
          <Notice tone="warn" title="This name is already published">
            Publishing again replaces the catalog entry for {preview.published.name} (v
            {preview.published.version}). Workspaces that already installed it keep their copy —
            an install is a copy, not a link.
          </Notice>
        )}

        <section aria-labelledby="publish-includes">
          <h3 id="publish-includes" className="text-sm font-semibold text-ink">
            What travels
          </h3>
          <div className="mt-1.5 flex flex-wrap gap-1.5">
            {preview.resources.map((resource) => (
              <span
                key={`${resource.kind}/${resource.name}`}
                className="rounded-full bg-surface-2 px-2 py-0.5 text-sm text-ink-2"
              >
                {resource.kind}: {resource.display_name}
              </span>
            ))}
          </div>
        </section>

        <section aria-labelledby="publish-stripped">
          <h3 id="publish-stripped" className="text-sm font-semibold text-ink">
            What gets stripped
          </h3>
          <div className="mt-1.5">
            <StripList stripped={preview.stripped} />
          </div>
        </section>

        <section aria-labelledby="publish-metadata" className="space-y-3">
          <h3 id="publish-metadata" className="text-sm font-semibold text-ink">
            How it appears in the catalog
          </h3>

          {/* The cover sits above the fields it reacts to, so the change and
              its effect are on screen together. */}
          <div className="flex justify-center rounded border border-line bg-surface-2 p-3">
            <TemplateCover entry={coverEntry} />
          </div>

          <Field htmlFor="publish-title" label="Title" hint="Up to 60 characters.">
            {(field) => (
              <Input
                {...field}
                value={draft.title}
                maxLength={60}
                onChange={(event) =>
                  setDraft((current) => ({ ...current, title: event.target.value }))
                }
              />
            )}
          </Field>

          <Field htmlFor="publish-category" label="Category">
            {() => (
              <Select
                value={draft.category}
                onValueChange={(value) => setDraft((current) => ({ ...current, category: value }))}
              >
                <SelectTrigger id="publish-category">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {Object.entries(CATEGORY_LABEL).map(([value, label]) => (
                    <SelectItem key={value} value={value}>
                      {label}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            )}
          </Field>

          <Field
            htmlFor="publish-summary"
            label="Summary"
            hint="Two or three sentences for the detail page."
          >
            {(field) => (
              <Textarea
                {...field}
                rows={3}
                value={draft.summary}
                maxLength={400}
                onChange={(event) =>
                  setDraft((current) => ({ ...current, summary: event.target.value }))
                }
              />
            )}
          </Field>

          <Field htmlFor="publish-tags" label="Tags" hint="Up to 8, for display only.">
            {() => (
              <TagInput
                id="publish-tags"
                aria-label="Tags"
                value={draft.tags}
                onChange={(tags) => setDraft((current) => ({ ...current, tags }))}
              />
            )}
          </Field>

          {/* A designed surface whose backend is a scheduled project,
              shown disabled so the path is legible. Deliberately unlike the
              version-bump control this does *not* render — that one is neither
              designed nor scheduled, and advertising it would be a promise. */}
          <Checkbox
            disabled
            checked={false}
            onChange={() => {}}
            label="Publish to the public catalog"
            description="Coming soon"
          />
        </section>

        {publish.isError && (
          <p className="text-sm text-danger-ink" role="alert">
            {errorMessage(publish.error, 'This template could not be published.')}
          </p>
        )}
      </div>

      <div className="mt-5 flex items-center justify-end gap-2">
        <Button variant="ghost" size="sm" onClick={onClose}>
          Cancel
        </Button>
        <Button size="sm" disabled={publish.isPending} onClick={() => publish.mutate()}>
          {publish.isPending ? 'Publishing…' : 'Publish to workspace'}
        </Button>
      </div>
    </>
  );
}

export function PublishTemplateModal({ flowId, onClose }: { flowId: string; onClose: () => void }) {
  const [published, setPublished] = useState<PublishedTemplate | null>(null);
  const preview = useQuery({
    queryKey: ['templates', 'publish-preview', flowId],
    queryFn: () => getPublishPreview(flowId),
    // The export closure runs on every call; re-running it because a window
    // regained focus would be work nobody asked for.
    refetchOnWindowFocus: false,
  });

  return (
    <Modal
      isOpen
      onClose={onClose}
      maxWidth={640}
      title="Publish as template"
      description="Anyone in this workspace can install it from the catalog."
    >
      {published ? (
        <div className="space-y-4">
          <Notice tone="success" title={`${published.name} is published`}>
            It is in the catalog under your workspace, at version {published.version}. To change
            it, publish again — or unpublish it from the catalog's workspace tab.
          </Notice>
          <div className="flex justify-end">
            <Button size="sm" onClick={onClose}>
              Done
            </Button>
          </div>
        </div>
      ) : (
        <>
          {preview.isLoading && (
            <p className="text-sm text-ink-3">Working out what this flow would carry…</p>
          )}
          {preview.isError && (
            <p className="text-sm text-danger-ink" role="alert">
              {errorMessage(preview.error, 'This flow could not be prepared for publishing.')}
            </p>
          )}
          {preview.data && (
            <PublishForm preview={preview.data} onClose={onClose} onPublished={setPublished} />
          )}
        </>
      )}
    </Modal>
  );
}

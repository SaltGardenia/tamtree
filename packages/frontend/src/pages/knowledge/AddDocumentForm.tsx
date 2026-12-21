/** Adding a document to a knowledge base: upload, link, crawl, a server
 *  folder or an extension source, with the structured-file field picker.
 *  Moved out of `KnowledgeDetailPage`. */

import { useMutation, useQuery } from '@tanstack/react-query';
import { useState } from 'react';
import { Link } from 'react-router';
import {
  Button,
  Input,
  Label,
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
  Table,
  Td,
  Th,
  Tr,
  useToast,
} from '../../components/ui';
import {
  ExtensionConfigForm,
  type ExtensionConfigValue,
} from '../../components/knowledge/ExtensionConfigForm';
import { listExtensions } from '../../lib/api/extensions';
import {
  createDocument,
  DEFAULT_CRAWL_PAGES,
  DOCUMENT_UPLOAD_ACCEPT,
  DOCUMENT_UPLOAD_ACCEPT_HINT,
  type DocumentCreate,
  type DocumentPreview,
  MAX_CRAWL_PAGES,
  MAX_DOCUMENT_UPLOAD_BYTES,
  previewDocument,
  type PreviewField,
  STRUCTURED_FORMAT_LABEL,
  structuredFormat,
  uploadToKnowledge,
} from '../../lib/api/knowledge';
import { cn } from '../../lib/ui/utils';
import { Dropzone, type StagedFile } from '../../components/upload/Dropzone';

const EMPTY_DOC = {
  url: '',
  text: '',
  filename: '',
  // Crawl and its DOM scoping. Kept as form strings rather than parsed
  // values so a half-typed selector or page count round-trips unchanged — the
  // same reason the FilterBuilder owns its rows.
  crawl: false,
  contentSelector: '',
  excludeSelectors: '',
  maxPages: String(DEFAULT_CRAWL_PAGES),
  useSitemap: true,
  // A folder on the server. Only reachable where the deployment
  // configured volume roots — see `serverFolderEnabled` below.
  path: '',
  glob: '',
  // The extension source chosen, by kind. Empty means none — the built-in
  // link/paste/folder inputs then behave exactly as they did.
  sourceKind: '',
};

/** The kinds this page builds a form for itself. Everything else in the
 *  inventory is an extension source and renders from its own manifest. */
const BUILTIN_SOURCE_KINDS = ['upload', 'url', 'crawl', 'local_volume'];

/** Comma-separated selectors as the API's list, blanks dropped. */
function splitSelectors(value: string): string[] {
  return value
    .split(',')
    .map((entry) => entry.trim())
    .filter((entry) => entry !== '');
}

/**
 * Add a document — a link or pasted text, plus the field picker for the
 * ones that are records rather than prose.
 *
 * The picker is offered rather than imposed: a CSV *can* be indexed as prose
 * (that is what happened before, and still happens if the user just
 * presses Add), but doing so buries every row in a wall of commas and gives the
 * filter machinery nothing to filter on. Naming which fields are searched and
 * which are kept as filters is the whole difference.
 */
export function AddDocumentForm({ kbId, onAdded }: { kbId: string; onAdded: () => void }) {
  const { toast } = useToast();
  const [form, setForm] = useState(EMPTY_DOC);
  const [preview, setPreview] = useState<DocumentPreview | null>(null);
  const [picks, setPicks] = useState<Record<string, FieldPick>>({});
  const [extensionConfig, setExtensionConfig] = useState<ExtensionConfigValue>({
    config: {},
    credentials: {},
  });
  // Landed here, right after creating the base, with no way to actually put a
  // file into it (the wizard's own Dropzone doesn't cover this page) — see
  // issues-manual #3. Mirrors the wizard's staged-files-then-batch-create path.
  const [files, setFiles] = useState<StagedFile[]>([]);
  const pendingFiles = files.filter((entry) => entry.status === 'pending');

  // The source registers only where an operator allowed a folder,
  // so its presence in the inventory *is* the capability check — there is no
  // second flag to keep in step, and a deployment that adds a root gets the
  // option without a release. A failed query reads as "not offered", which is
  // the safe way round: an option that 422s is worse than one that is absent.
  const sources = useQuery({
    queryKey: ['extensions', 'knowledge_sources'],
    queryFn: () => listExtensions('knowledge_sources'),
  });
  const serverFolderEnabled = (sources.data?.items ?? []).some(
    (item) => item.name === 'local_volume',
  );
  // Every source that is neither built in nor a folder — a
  // declarative API source, or a plugin's. Listed from the inventory and
  // configured from its own manifest, so installing one adds an option here
  // with no frontend change at all. That is the whole payoff of the two-tier
  // model, and it is why this is a filter rather than a list of names.
  const extensionSources = (sources.data?.items ?? []).filter(
    (item) => !BUILTIN_SOURCE_KINDS.includes(item.name),
  );
  const selectedSource = extensionSources.find((item) => item.name === form.sourceKind) ?? null;

  const payload = (): DocumentCreate => {
    if (selectedSource !== null) {
      return {
        source_kind: selectedSource.name,
        config: extensionConfig.config,
        // One credential per source today, which is what the manifest's
        // `credentials` list means in practice; the first bound one is the one
        // the operation's `auth` block resolves.
        ...(Object.values(extensionConfig.credentials)[0]
          ? { credential_id: Object.values(extensionConfig.credentials)[0] }
          : {}),
      };
    }
    const path = form.path.trim();
    // First, because it is the most specific thing the form can hold: a person
    // who typed a server path has said what they want more precisely than the
    // empty link box says anything.
    if (serverFolderEnabled && path !== '') {
      const glob = form.glob.trim();
      return { source_kind: 'local_volume', path, ...(glob !== '' ? { glob } : {}) };
    }
    const url = form.url.trim();
    if (url !== '') {
      const selector = form.contentSelector.trim();
      const excludes = splitSelectors(form.excludeSelectors);
      // Omitted when blank, never sent as '' or []: the server hashes this
      // config into the fingerprint, and "no selector" is a different claim
      // from "an empty selector".
      const scoping = {
        ...(selector !== '' ? { content_selector: selector } : {}),
        ...(excludes.length > 0 ? { exclude_selectors: excludes } : {}),
      };
      if (!form.crawl) return { source_kind: 'url', url, ...scoping };
      const pages = Number(form.maxPages);
      return {
        source_kind: 'crawl',
        url,
        ...scoping,
        max_pages: Number.isFinite(pages)
          ? Math.max(1, Math.min(MAX_CRAWL_PAGES, Math.trunc(pages)))
          : DEFAULT_CRAWL_PAGES,
        use_sitemap: form.useSitemap,
      };
    }
    return {
      source_kind: 'upload',
      text: form.text,
      filename: form.filename.trim() || 'pasted.txt',
      // Left as text/plain: the server reads the *name* when the mime type is
      // this generic, so `products.csv` still routes as records without the
      // client having to keep its own mime table in step with the server's.
      mime_type: 'text/plain',
    };
  };

  // Any edit to what is being added invalidates a preview taken of something
  // else — mapping field names from the previous file onto this one would
  // silently index the wrong columns.
  const edit = (patch: Partial<typeof EMPTY_DOC>) => {
    setForm({ ...form, ...patch });
    setPreview(null);
    setPicks({});
  };

  // A crawl indexes pages, never rows — offering the field picker because the
  // seed URL happens to end in .json would be a dead end. A server folder is
  // the same case for the same reason: its members are not known until the walk
  // runs, and the server refuses the preview outright.
  const format =
    form.crawl || form.path.trim() !== ''
      ? null
      : structuredFormat(form.url.trim() || form.filename.trim());

  const loadPreview = useMutation({
    mutationFn: () => previewDocument(kbId, payload()),
    onSuccess: (data) => {
      setPreview(data);
      setPicks(defaultPicks(data.fields));
    },
  });

  const chosen = (kind: keyof FieldPick) =>
    (preview?.fields ?? []).filter((field) => picks[field.name]?.[kind]).map((f) => f.name);
  const embedKeys = chosen('embed');

  const addDoc = useMutation({
    mutationFn: async () => {
      // Uploaded files take a batch path — each staged file is its own
      // document, same as the create-knowledge-base wizard — while every
      // other source still resolves to the single document `payload()` builds.
      if (pendingFiles.length > 0) {
        // Through Assets › knowledge, so Re-ingest can read them again.
        const docs = await Promise.all(pendingFiles.map((entry) => uploadToKnowledge(entry.file)));
        let failed = 0;
        for (const document of docs) {
          try {
            await createDocument(kbId, document);
          } catch {
            failed += 1;
          }
        }
        return { queued: docs.length - failed, failed };
      }
      const body = payload();
      await createDocument(
        kbId,
        embedKeys.length > 0
          ? { ...body, field_map: { embed: embedKeys, metadata: chosen('metadata') } }
          : body,
      );
      return { queued: 1, failed: 0 };
    },
    onSuccess: ({ queued, failed }) => {
      setForm(EMPTY_DOC);
      setPreview(null);
      setPicks({});
      setExtensionConfig({ config: {}, credentials: {} });
      setFiles([]);
      if (failed > 0) {
        toast(`Added ${queued} document${queued === 1 ? '' : 's'}, but ${failed} failed.`, 'error');
      }
      onAdded();
    },
  });

  const canAdd =
    pendingFiles.length > 0 ||
    selectedSource !== null ||
    form.url.trim() !== '' ||
    form.text.trim() !== '' ||
    (serverFolderEnabled && form.path.trim() !== '');
  // Once the picker is open, adding with nothing to search on would quietly
  // fall back to prose and look like the picker did nothing.
  const mappingIncomplete = preview !== null && embedKeys.length === 0;

  return (
    <form
      className="mt-5 grid gap-3 rounded border border-line-2 bg-nested p-4"
      onSubmit={(event) => {
        event.preventDefault();
        addDoc.mutate();
      }}
    >
      <div className="flex flex-col gap-1.5">
        <Label>Upload files</Label>
        <Dropzone
          staged={files}
          onAdd={(next) => setFiles((prev) => [...prev, ...next])}
          accept={DOCUMENT_UPLOAD_ACCEPT}
          maxBytes={MAX_DOCUMENT_UPLOAD_BYTES}
          hint={DOCUMENT_UPLOAD_ACCEPT_HINT}
          label="Choose documents"
        />
        <p className="text-xs text-ink-3">
          Files go to <Link to="/assets?folder=knowledge" className="underline">Assets › knowledge</Link>{' '}
          and are deleted 24 hours after upload. Until then, Re-ingest reads them from there; after
          that, re-upload the file.
        </p>
      </div>

      {extensionSources.length > 0 && (
        // The declarative tier's payoff, visible. The picker lists
        // whatever is installed and the form below is rendered from that
        // source's own manifest — there is no per-source React here, and adding
        // a source ships none.
        <div className="flex flex-col gap-1.5">
          <Label htmlFor="doc-source-kind">Add from a service</Label>
          <Select
            value={form.sourceKind || 'none'}
            onValueChange={(value) => {
              edit({ sourceKind: value === 'none' ? '' : value });
              setExtensionConfig({ config: {}, credentials: {} });
            }}
          >
            <SelectTrigger id="doc-source-kind" aria-label="Add from a service">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="none">None</SelectItem>
              {extensionSources.map((item) => (
                <SelectItem key={item.name} value={item.name}>
                  {item.manifest.display_name || item.name}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          {selectedSource !== null && (
            <div className="mt-1 rounded border border-line-2 bg-surface p-3">
              <ExtensionConfigForm
                extension={selectedSource}
                value={extensionConfig}
                onChange={setExtensionConfig}
              />
            </div>
          )}
        </div>
      )}

      <div className="flex flex-col gap-1.5">
        <Label htmlFor="doc-url">Add from a link</Label>
        <Input
          id="doc-url"
          placeholder="https://example.com/handbook.md"
          value={form.url}
          onChange={(event) => edit({ url: event.target.value })}
        />
      </div>

      {form.url.trim() !== '' && (
        // Only once there is a link to apply them to. Shown inline rather
        // than behind the disclosure because "one page or the whole site" is the
        // choice that changes what gets created, and it is not an advanced one.
        <div className="flex flex-col gap-2 rounded border border-line-2 bg-surface p-3">
          <label className="flex items-center gap-2 text-sm text-ink">
            <input
              type="checkbox"
              checked={form.crawl}
              onChange={(event) => edit({ crawl: event.target.checked })}
              aria-label="Index the whole site"
            />
            Index the whole site, not just this page
          </label>
          {form.crawl && (
            <div className="grid gap-3 sm:grid-cols-2">
              <div className="flex flex-col gap-1.5">
                <Label htmlFor="doc-max-pages">Most pages to index</Label>
                <Input
                  id="doc-max-pages"
                  type="number"
                  min={1}
                  max={MAX_CRAWL_PAGES}
                  value={form.maxPages}
                  onChange={(event) => edit({ maxPages: event.target.value })}
                />
                <p className="text-xs text-ink-3">
                  Each page becomes its own document, so you can see which ones worked.
                </p>
              </div>
              <label className="flex items-start gap-2 text-sm text-ink">
                <input
                  type="checkbox"
                  className="mt-1"
                  checked={form.useSitemap}
                  onChange={(event) => edit({ useSitemap: event.target.checked })}
                  aria-label="Use the site’s sitemap"
                />
                <span>
                  Use the site’s sitemap
                  <span className="block text-xs text-ink-3">
                    Falls back to following links when there isn’t one.
                  </span>
                </span>
              </label>
            </div>
          )}
          <details className="text-sm">
            <summary className="cursor-pointer text-ink-2">Advanced</summary>
            <div className="mt-2 grid gap-3">
              <div className="flex flex-col gap-1.5">
                <Label htmlFor="doc-content-selector">Only read content inside</Label>
                <Input
                  id="doc-content-selector"
                  placeholder="main"
                  value={form.contentSelector}
                  onChange={(event) => edit({ contentSelector: event.target.value })}
                />
                <p className="text-xs text-ink-3">
                  A CSS selector, e.g. <code>main</code> or <code>#docs-content</code>. Leave
                  blank to read the whole page.
                </p>
              </div>
              <div className="flex flex-col gap-1.5">
                <Label htmlFor="doc-exclude-selectors">Ignore these parts</Label>
                <Input
                  id="doc-exclude-selectors"
                  placeholder="nav, .sidebar, footer"
                  value={form.excludeSelectors}
                  onChange={(event) => edit({ excludeSelectors: event.target.value })}
                />
                <p className="text-xs text-ink-3">
                  Keeps navigation and footers out of every chunk. Separate with commas.
                </p>
              </div>
            </div>
          </details>
        </div>
      )}

      {serverFolderEnabled && (
        // Shown only where the source registered. An operator who never
        // set TAMTREE_KB_VOLUME_ROOTS has no folder source, so there is nothing
        // here to explain or to disable.
        <div className="flex flex-col gap-1.5">
          <Label htmlFor="doc-path">…or a folder on this server</Label>
          <Input
            id="doc-path"
            placeholder="/srv/knowledge/handbook"
            value={form.path}
            onChange={(event) => edit({ path: event.target.value })}
          />
          <p className="text-xs text-ink-3">
            Every file in the folder becomes its own document, so you can see which ones worked.
          </p>
          {form.path.trim() !== '' && (
            <div className="mt-1 flex flex-col gap-1.5">
              <Label htmlFor="doc-glob">Files to include (optional)</Label>
              <Input
                id="doc-glob"
                placeholder="**/*.md"
                value={form.glob}
                onChange={(event) => edit({ glob: event.target.value })}
              />
              <p className="text-xs text-ink-3">
                Leave blank to index every text and PDF file in the folder.
              </p>
            </div>
          )}
        </div>
      )}

      <div className="flex flex-col gap-1.5">
        <Label htmlFor="doc-text">…or paste text</Label>
        <textarea
          id="doc-text"
          rows={4}
          placeholder="Paste content to index…"
          value={form.text}
          onChange={(event) => edit({ text: event.target.value })}
          className={cn(
            'w-full rounded-btn border border-line-2 bg-surface px-[11px] py-[7px] text-sm text-ink',
            'placeholder:text-ink-3 focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-brand',
          )}
        />
      </div>
      <div className="flex flex-col gap-1.5">
        <Label htmlFor="doc-filename">File name (optional)</Label>
        <Input
          id="doc-filename"
          placeholder="pasted.txt"
          value={form.filename}
          onChange={(event) => edit({ filename: event.target.value })}
        />
        <p className="text-xs text-ink-3">
          Ending it <code>.csv</code> or <code>.json</code> lets you choose which fields to search
          on.
        </p>
      </div>

      {format !== null && preview === null && (
        <div className="rounded border border-line-2 bg-surface p-3">
          <p className="text-xs text-ink-2">
            This looks like a {STRUCTURED_FORMAT_LABEL[format] ?? format} file. Choose which fields
            to search on, or add it as-is to index the whole file as text.
          </p>
          <div className="mt-2">
            <Button
              type="button"
              variant="secondary"
              size="sm"
              disabled={!canAdd || loadPreview.isPending}
              onClick={() => loadPreview.mutate()}
            >
              {loadPreview.isPending ? 'Reading…' : 'Choose fields'}
            </Button>
          </div>
          {loadPreview.isError && (
            <p className="mt-2 text-xs text-danger-ink">
              {loadPreview.error instanceof Error
                ? loadPreview.error.message
                : 'Could not read that file.'}
            </p>
          )}
        </div>
      )}

      {preview !== null && <FieldPicker preview={preview} picks={picks} onChange={setPicks} />}

      {addDoc.isError && (
        <p className="text-sm text-danger-ink">
          {addDoc.error instanceof Error ? addDoc.error.message : 'Something went wrong.'}
        </p>
      )}
      <div className="flex justify-end">
        <Button type="submit" size="sm" disabled={!canAdd || mappingIncomplete || addDoc.isPending}>
          Add document
        </Button>
      </div>
    </form>
  );
}

interface FieldPick {
  embed: boolean;
  metadata: boolean;
}

/**
 * A first guess at what each field is for. Text is what a question is asked
 * against; numbers and flags are what a result is narrowed by. Wrong often
 * enough to be worth changing, right often enough to beat an empty form —
 * and every box is one click either way.
 */
function defaultPicks(fields: PreviewField[]): Record<string, FieldPick> {
  const picks: Record<string, FieldPick> = {};
  for (const field of fields) {
    const scalar = field.type_guess === 'number' || field.type_guess === 'boolean';
    picks[field.name] = { embed: field.type_guess === 'string', metadata: scalar };
  }
  return picks;
}

function FieldPicker({
  preview,
  picks,
  onChange,
}: {
  preview: DocumentPreview;
  picks: Record<string, FieldPick>;
  onChange: (picks: Record<string, FieldPick>) => void;
}) {
  const toggle = (name: string, kind: keyof FieldPick) =>
    onChange({
      ...picks,
      [name]: {
        embed: picks[name]?.embed ?? false,
        metadata: picks[name]?.metadata ?? false,
        [kind]: !picks[name]?.[kind],
      },
    });
  const searchable = preview.fields.filter((field) => picks[field.name]?.embed).length;

  return (
    <div className="rounded border border-line-2 bg-surface p-3">
      <p className="text-sm font-semibold text-ink">Fields</p>
      <p className="mt-0.5 text-xs text-ink-3">
        About {preview.record_count_estimate.toLocaleString()} records. “Search on” fields are what
        questions are matched against; “Filter by” fields are kept so results can be narrowed.
      </p>
      <Table>
        <thead>
          <Tr>
            <Th className="py-1.5 pr-3">Field</Th>
            <Th className="py-1.5 pr-3">Search on</Th>
            <Th className="py-1.5">Filter by</Th>
          </Tr>
        </thead>
        <tbody>
          {preview.fields.map((field) => (
            <Tr key={field.name}>
              <Td className="max-w-[14rem] pr-3">
                <span className="block truncate text-ink">{field.name}</span>
                {field.sample_values.length > 0 && (
                  <span className="block truncate text-xs text-ink-3">
                    {field.sample_values.join(' · ')}
                  </span>
                )}
              </Td>
              <Td className="pr-3">
                <input
                  type="checkbox"
                  aria-label={`Search on ${field.name}`}
                  checked={picks[field.name]?.embed ?? false}
                  onChange={() => toggle(field.name, 'embed')}
                />
              </Td>
              <Td>
                <input
                  type="checkbox"
                  aria-label={`Filter by ${field.name}`}
                  checked={picks[field.name]?.metadata ?? false}
                  onChange={() => toggle(field.name, 'metadata')}
                />
              </Td>
            </Tr>
          ))}
        </tbody>
      </Table>
      {searchable === 0 && (
        <p className="mt-2 text-xs text-danger-ink">
          Choose at least one field to search on.
        </p>
      )}
    </div>
  );
}

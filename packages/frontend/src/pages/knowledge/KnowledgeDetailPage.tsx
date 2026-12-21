/**
 * /knowledge/:id — a single knowledge base. Manage its documents
 * (add a link or pasted text, watch ingestion, re-ingest/remove), tune the
 * default retrieval settings, and re-index after an embedding change. Promoted
 * out of the /knowledge master-detail split so a KB is deep-linkable and its
 * own editing surface can grow.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import {
  BookOpen,
  Database,
  FileText,
  MoreHorizontal,
  Plus,
  RefreshCw,
  Scissors,
  Search,
  Trash2,
  Upload,
  Wand2,
  Workflow,
} from 'lucide-react';
import { useEffect, useRef, useState } from 'react';
import { Navigate, useNavigate, useParams } from 'react-router';
import { SearchPlayground } from '../../components/knowledge/SearchPlayground';
import {
  Button,
  ConfirmDialog,
  DETAIL_COLUMN,
  DETAIL_GRID,
  DETAIL_PAGE_FRAME_STICKY,
  DETAIL_PAGE_WRAPPER,
  DETAIL_RAIL_SCROLLING,
  Disclosure,
  EmptyState,
  IdentityTile,
  Menu,
  MenuContent,
  MenuItem,
  MenuSeparator,
  MenuTrigger,
  MetaBar,
  noticeBox,
  noticeInk,
  PageHeader,
  Section,
  Skeleton,
  StickyActionBar,
  Table,
  Td,
  Th,
  Tooltip,
  Tr,
  useToast,
} from '../../components/ui';
import { useLeaveGuard, usePageHeader } from '../../layouts/AppShell';
import { KnowledgeIndexedWith } from './KnowledgeRail';
import { TemplateOriginChip } from '../../components/TemplateOriginChip';
import { PipelineSettings } from '../../components/knowledge/PipelineSettings';
import {
  createDocument,
  deleteDocument,
  deleteKnowledgeBase,
  documentLabel,
  documentsRefetchInterval,
  ingestActivityLabel,
  type KbDocument,
  type KnowledgeBase,
  lastSyncedLabel,
  listDocuments,
  listIndexingRuns,
  listKnowledgeBases,
  reindexKnowledgeBase,
  reingestDocument,
  syncKnowledgeBase,
  updateDocument,
  updateKnowledgeBase,
  uploadToKnowledge,
} from '../../lib/api/knowledge';
import { cn } from '../../lib/ui/utils';
import {
  DocumentProvenance,
  DocumentStatusCell,
  IndexingRunsPanel,
  orderDocuments,
  statusClass,
  TagsCell,
} from './KnowledgeDocuments';
import {
  dirtySections,
  draftFromKb,
  draftIsValid,
  patchFromDraft,
  type SettingsDraft,
} from './knowledge-draft';
import { AddDocumentForm } from './AddDocumentForm';
import {
  EmbeddingSettings,
  PrepSettings,
  RetrievalSettings,
  SplitSettings,
  StorageName,
  SyncSettings,
} from './KnowledgeSettings';

/* The frame, wrapper and grid were private constants here — the same three
   measurements as the exports, hoisted for the same good reason (the skeleton
   branch and the loaded branch cannot drift apart) and then maintained
   separately from the other four detail pages, which is the drift that reason
   was meant to prevent one level up. The exports carry the mandatory
   `minmax(0, …)` this page needs for its `truncate` cells, and one thing the
   fork could not: `DETAIL_GRID` is a class, so it stacks under a container
   query below 880px of wrapper. */

export function KnowledgeDetailPage() {
  const { id } = useParams<{ id: string }>();
  const kbs = useQuery({ queryKey: ['knowledge-bases'], queryFn: listKnowledgeBases });
  const kb = kbs.data?.items.find((entry) => entry.id === id) ?? null;
  usePageHeader({ title: kb?.name || 'Knowledge Base', icon: BookOpen, back: '/knowledge' });

  if (kbs.isLoading) {
    // Shaped like the real layout, so the page's proportions do not jump when
    // content swaps in.
    return (
      <div className={DETAIL_PAGE_FRAME_STICKY}>
        <div className={DETAIL_PAGE_WRAPPER}>
          <Skeleton className="h-9 w-64" />
          <div className={DETAIL_GRID}>
            <div className={DETAIL_COLUMN}>
              <Skeleton className="h-48 w-full" />
              <Skeleton className="h-64 w-full" />
            </div>
            <div className="flex flex-col gap-4">
              <Skeleton className="h-64 w-full" />
            </div>
          </div>
        </div>
      </div>
    );
  }

  if (!kb) {
    return (
      <div className={DETAIL_PAGE_FRAME_STICKY}>
        <p className="text-sm text-ink-3">This knowledge base doesn’t exist, or it was removed.</p>
      </div>
    );
  }

  // A draft has no page of its own yet — it is finished in its wizard,
  // which flags it as a draft and picks up where it was left.
  if (kb.status === 'draft') {
    return <Navigate to={`/knowledge/new?draft=${kb.id}`} replace />;
  }

  return <KnowledgeBaseDetail kb={kb} />;
}

function KnowledgeBaseDetail({ kb }: { kb: KnowledgeBase }) {
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  const documents = useQuery({
    queryKey: ['kb-documents', kb.id],
    queryFn: () => listDocuments(kb.id),
    // Poll only while something is actually running, and stop the
    // moment it settles. An always-on interval would keep a settled KB talking
    // to the server forever for a list that cannot change on its own.
    refetchInterval: (query) => documentsRefetchInterval(query.state.data?.items),
  });

  const invalidate = () => {
    void queryClient.invalidateQueries({ queryKey: ['kb-documents', kb.id] });
    void queryClient.invalidateQueries({ queryKey: ['knowledge-bases'] });
  };

  const [adding, setAdding] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const [confirmingDoc, setConfirmingDoc] = useState<KbDocument | null>(null);
  const { toast } = useToast();

  // One draft for every setting on the page, replacing six independent
  // cards each with its own Save. Re-seeded whenever the stored record changes
  // — after a save, and after a poll brings back a base someone else edited —
  // but never while there are unsaved edits to lose.
  const [draft, setDraft] = useState<SettingsDraft>(() => draftFromKb(kb));
  const storedSignature = JSON.stringify(draftFromKb(kb));
  const [seededFrom, setSeededFrom] = useState(storedSignature);
  if (storedSignature !== seededFrom && dirtySections(kb, draft).length === 0) {
    setSeededFrom(storedSignature);
    setDraft(draftFromKb(kb));
  }
  const edit = (patch: Partial<SettingsDraft>) => setDraft((prev) => ({ ...prev, ...patch }));

  const reingest = useMutation({
    mutationFn: (docId: string) => reingestDocument(kb.id, docId),
    onSuccess: invalidate,
  });
  const retag = useMutation({
    mutationFn: ({ docId, tags }: { docId: string; tags: string[] }) =>
      updateDocument(kb.id, docId, { tags }),
    onSuccess: invalidate,
  });
  const removeDoc = useMutation({
    mutationFn: (docId: string) => deleteDocument(kb.id, docId),
    onSuccess: invalidate,
  });
  // An uploaded document whose original was deleted after indexing
  // cannot be re-read after a model or pipeline change. Re-uploading adds
  // the file again, with the same tags, and removes the stale row.
  const reuploadInput = useRef<HTMLInputElement>(null);
  const [reuploading, setReuploading] = useState<KbDocument | null>(null);
  const reupload = useMutation({
    mutationFn: async ({ doc, file }: { doc: KbDocument; file: File }) => {
      const body = await uploadToKnowledge(file);
      await createDocument(kb.id, { ...body, tags: doc.tags });
      await deleteDocument(kb.id, doc.id);
    },
    onSettled: () => {
      setReuploading(null);
      invalidate();
    },
  });
  const reindex = useMutation({
    mutationFn: () => reindexKnowledgeBase(kb.id),
    onSuccess: invalidate,
  });
  const syncNow = useMutation({
    mutationFn: () => syncKnowledgeBase(kb.id),
    onSuccess: invalidate,
  });
  const removeKb = useMutation({
    mutationFn: () => deleteKnowledgeBase(kb.id),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ['knowledge-bases'] });
      navigate('/knowledge');
    },
  });

  const docs = documents.data?.items ?? [];
  // Only ask when something in this base actually came from a pipeline.
  // A KB filled by uploads would otherwise pay for a join on every visit to
  // render nothing, and "no workflows feed this" is already visible from the
  // absence of the panel.
  const fedByWorkflow = docs.some((doc) => doc.source_kind === 'workflow');
  const indexingRuns = useQuery({
    queryKey: ['kb-indexing-runs', kb.id],
    queryFn: () => listIndexingRuns(kb.id),
    enabled: fedByWorkflow,
  });
  const runs = indexingRuns.data?.items ?? [];
  const runById = new Map(runs.map((run) => [run.run_id, run]));

  const draftDirty = dirtySections(kb, draft);
  const dirty = draftDirty.length > 0;
  const valid = draftIsValid(draft);

  const save = useMutation({
    mutationFn: () => updateKnowledgeBase(kb.id, patchFromDraft(kb, draft)),
    onSuccess: () => {
      invalidate();
      toast('Saved.', 'success');
    },
    onError: () => toast('Couldn’t save these settings.', 'error'),
  });

  // The shell reads this at click time; the listener covers reload and close.
  const guardLeave = dirty
    ? () => window.confirm('You have unsaved changes. Leave anyway?')
    : null;

  useLeaveGuard(guardLeave);
  useEffect(() => {
    if (!dirty) return;
    const warn = (event: BeforeUnloadEvent) => event.preventDefault();
    window.addEventListener('beforeunload', warn);
    return () => window.removeEventListener('beforeunload', warn);
  }, [dirty]);

  return (
    <div className={DETAIL_PAGE_FRAME_STICKY}>
      <div className={DETAIL_PAGE_WRAPPER}>
        <PageHeader
          back={{ to: '/knowledge', label: 'Knowledge', onClick: guardLeave ?? undefined }}
          sticky
          eyebrow={
            <div className="flex flex-wrap items-center gap-2">
              <MetaBar
                items={[
                  `${docs.length} ${docs.length === 1 ? 'document' : 'documents'} · ${kb.chunk_count} indexed`,
                  <span key="storage">
                    Storage: <StorageName kb={kb} />
                  </span>,
                  lastSyncedLabel(kb.last_synced_at),
                ]}
              />
              <TemplateOriginChip kind="KnowledgeBase" resourceId={kb.id} />
            </div>
          }
          title={
            <span className="flex items-center gap-3">
              <IdentityTile id={kb.id} label={kb.name} />
              {kb.name}
            </span>
          }
          lede={kb.description || undefined}
          actions={
            <>
              {/* Ordered by how often they are wanted and how much they
                  cost. Sync is the everyday one and is nearly free when nothing
                  changed; re-index rebuilds every vector, so it sits in the
                  overflow beside the destructive one. */}
              <Button
                variant="ghost"
                disabled={syncNow.isPending || docs.length === 0}
                onClick={() => syncNow.mutate()}
                icon={<RefreshCw className="h-4 w-4" aria-hidden />}
              >
                {syncNow.isPending ? 'Checking…' : 'Sync now'}
              </Button>
              <Button
                variant="ghost"
                onClick={() => setAdding((open) => !open)}
                icon={<Plus className="h-4 w-4" aria-hidden />}
              >
                Add documents
              </Button>
              <Menu>
                <Tooltip content={`More actions for ${kb.name}`}>
                  <MenuTrigger aria-label={`More actions for ${kb.name}`}>
                    <MoreHorizontal size={15} aria-hidden />
                  </MenuTrigger>
                </Tooltip>
                <MenuContent>
                  <MenuItem
                    icon={<RefreshCw className="h-4 w-4" aria-hidden />}
                    disabled={reindex.isPending || docs.length === 0}
                    onSelect={() => reindex.mutate()}
                  >
                    Re-index everything
                  </MenuItem>
                  <MenuSeparator />
                  <MenuItem
                    danger
                    icon={<Trash2 className="h-4 w-4" aria-hidden />}
                    disabled={removeKb.isPending}
                    onSelect={() => setConfirming(true)}
                  >
                    Delete
                  </MenuItem>
                </MenuContent>
              </Menu>
              {/* Last in the cluster, and `disabled` rather than absent while
                  the form is clean — a save button that appears when you touch
                  a field is one you cannot find before you touch one. */}
              <Button disabled={!dirty || save.isPending || !valid} onClick={() => save.mutate()}>
                {save.isPending ? 'Saving…' : 'Save'}
              </Button>
            </>
          }
        />

        <input
          ref={reuploadInput}
          type="file"
          className="hidden"
          aria-label="Choose the file to re-upload"
          onChange={(event) => {
            const file = event.target.files?.[0];
            event.target.value = '';
            if (file && reuploading) reupload.mutate({ doc: reuploading, file });
          }}
        />

        {kb.backing === null && (
          // A knowledge base from a template never decides where
          // a customer's data goes. Until someone does, it takes no documents
          // and answers no searches — say so before they try either.
          <div
            role="status"
            className={cn('mb-4 rounded border p-4', noticeBox('warn'))}
            data-testid="unbound-banner"
          >
            <p className={cn('text-sm font-semibold', noticeInk('warn'))}>
              Choose where this knowledge lives
            </p>
            <p className="mt-1 text-sm text-ink-2">
              This knowledge base came from a template, which never picks a store for you. Until
              you choose a vector store connection or a provider, it can&apos;t take documents or
              answer searches.
            </p>
            <a href="#kb-storage" className="mt-2 inline-block text-sm text-brand-ink hover:underline">
              Choose storage
            </a>
          </div>
        )}

        <div className={DETAIL_GRID}>
          <div className={DETAIL_COLUMN}>
            {/* Content first: the documents are what this page is about, and
                they used to sit below the playground in a half-width column. */}
            <Section
              density="page"
              icon={FileText}
              title="Documents"
              description="What this knowledge base can answer from. Each one is split into pieces and indexed."
              count={ingestActivityLabel(docs) ? <>· {ingestActivityLabel(docs)}</> : undefined}
            >
              {adding && (
                <div className="border-b border-line-2 p-5">
                  <AddDocumentForm
                    kbId={kb.id}
                    onAdded={() => {
                      invalidate();
                      setAdding(false);
                    }}
                  />
                </div>
              )}
              {documents.isLoading && <p className="p-5 text-sm text-ink-3">Loading documents…</p>}
              {docs.length === 0 && !documents.isLoading && !adding && (
                <div className="p-5">
                  <EmptyState
                    title="No documents yet."
                    detail="Add a file, a web page or anything else this deployment can read, and it will be indexed for retrieval."
                    action={
                      <Button variant="secondary" onClick={() => setAdding(true)}>
                        Add documents
                      </Button>
                    }
                  />
                </div>
              )}
              {docs.length > 0 && (
                <div className="overflow-x-auto">
                  <Table>
                    <thead>
                      <Tr>
                        <Th>Document</Th>
                        <Th>Tags</Th>
                        <Th fit>Status</Th>
                        <Th fit>Chunks</Th>
                        <Th fit />
                      </Tr>
                    </thead>
                    <tbody>
                      {orderDocuments(docs).map(({ doc, isChild }) => (
                        <Tr key={doc.id}>
                          <Td
                            className={cn('max-w-[16rem] text-ink', isChild && 'pl-9')}
                            title={doc.uri}
                          >
                            <span className="block truncate">
                              {/* A crawled page sits under the crawl that found
                                  it. Indented rather than in a collapsible
                                  group: 25 rows is a list worth reading, and a
                                  group that has to be opened hides exactly the
                                  per-page status the crawl exists to give. */}
                              {isChild && <span className="text-ink-3">↳ </span>}
                              {documentLabel(doc)}
                            </span>
                            {/* The uri stays visible under a real title: the
                                title says what the document is, the uri says
                                which file it came from. */}
                            {doc.title && doc.uri && doc.title !== doc.uri && (
                              <span className="block truncate text-xs text-ink-3">
                                {doc.uri}
                              </span>
                            )}
                            <DocumentProvenance
                              doc={doc}
                              run={doc.run_id ? runById.get(doc.run_id) : undefined}
                            />
                          </Td>
                          <Td className="max-w-[12rem]">
                            <TagsCell
                              tags={doc.tags}
                              disabled={retag.isPending}
                              onChange={(tags) => retag.mutate({ docId: doc.id, tags })}
                            />
                          </Td>
                          <Td fit className={cn('font-medium', statusClass(doc.status))}>
                            <DocumentStatusCell doc={doc} />
                          </Td>
                          <Td fit className="text-ink-2 tabular-nums">{doc.chunk_count}</Td>
                          <Td fit numeric>
                            <Menu>
                              <Tooltip content={`Actions for ${documentLabel(doc)}`}>
                                <MenuTrigger
                                  aria-label={`Actions for ${documentLabel(doc)}`}
                                  className="rounded-btn p-1.5 text-ink-3 hover:bg-hover hover:text-ink"
                                >
                                  <MoreHorizontal size={15} aria-hidden />
                                </MenuTrigger>
                              </Tooltip>
                              <MenuContent>
                                {/* An upload with its file still in Assets
                                    re-ingests from there, even after it was
                                    flagged — the file may have been restored. */}
                                {(doc.status !== 'needs_reupload' || doc.asset_id) && (
                                  <MenuItem
                                    icon={<RefreshCw className="h-4 w-4" aria-hidden />}
                                    disabled={reingest.isPending}
                                    onSelect={() => reingest.mutate(doc.id)}
                                  >
                                    Re-ingest
                                  </MenuItem>
                                )}
                                {doc.status === 'needs_reupload' && (
                                  <MenuItem
                                    icon={<Upload className="h-4 w-4" aria-hidden />}
                                    disabled={reupload.isPending}
                                    onSelect={() => {
                                      setReuploading(doc);
                                      reuploadInput.current?.click();
                                    }}
                                  >
                                    Re-upload…
                                  </MenuItem>
                                )}
                                <MenuSeparator />
                                <MenuItem
                                  danger
                                  icon={<Trash2 className="h-4 w-4" aria-hidden />}
                                  disabled={removeDoc.isPending}
                                  onSelect={() => setConfirmingDoc(doc)}
                                >
                                  Remove
                                </MenuItem>
                              </MenuContent>
                            </Menu>
                          </Td>
                        </Tr>
                      ))}
                    </tbody>
                  </Table>
                </div>
              )}
            </Section>

            <Section
              density="page"
              icon={Workflow}
              title="Pipeline"
              description="What happens to each document on its way in, and to each question before it is searched. Ingest changes apply the next time a document is read — use Re-index for everything already here."
            >
              <div className="p-5">
                <PipelineSettings
                  kb={kb}
                  value={{
                    pipeline: draft.pipeline,
                    query: draft.query_pipeline,
                    restricted: draft.restricted,
                  }}
                  onChange={(next) =>
                    edit({
                      pipeline: next.pipeline,
                      query_pipeline: next.query,
                      restricted: Boolean(next.restricted),
                    })
                  }
                />
              </div>
            </Section>

            <Section
              density="page"
              icon={Search}
              title="Retrieval"
              description="How agents search this knowledge base by default. Takes effect on the next search — they can still override it per call."
            >
              <RetrievalSettings kb={kb} draft={draft} onChange={edit} />
            </Section>

            <Section
              density="page"
              icon={Scissors}
              title="Splitting"
              description="How documents are cut into pieces before indexing. Applies the next time each document is re-read — use Re-index to apply it to everything already here."
            >
              <SplitSettings kb={kb} draft={draft} onChange={edit} />
            </Section>

            <Section
              density="page"
              icon={Database}
              title="Storage & embedding"
              description="What turns text into vectors, and where those vectors live. Both are identity: changing either means the existing vectors no longer match, so re-index after saving."
            >
              <EmbeddingSettings kb={kb} draft={draft} onChange={edit} />
            </Section>

            <Section
              density="page"
              icon={RefreshCw}
              title="Sync"
              description="Documents that came from a web page or another system can be fetched again on a schedule. Uploaded files are left alone — there is nowhere to re-read them from."
            >
              <SyncSettings kb={kb} draft={draft} onChange={edit} />
            </Section>

            {/* Advanced last and collapsed: preparation rewrites content before
                it is indexed, which most bases never need, and it must not
                compete for attention with the settings that do. */}
            <Disclosure
              icon={Wand2}
              title="Advanced settings"
              description="You usually don’t need to touch these."
            >
              <Section
                density="compact"
                icon={Wand2}
                title="Prepare content"
                description="Applied when a document is read, before it is split. Takes effect the next time each document is re-read."
              >
                <PrepSettings kb={kb} draft={draft} onChange={edit} />
              </Section>
            </Disclosure>
          </div>

          <div className={DETAIL_RAIL_SCROLLING}>
            <SearchPlayground kb={kb} />

            {/* Lives in `KnowledgeRail` beside the empty state `/knowledge/new`
                renders in its place, so the two cannot drift. */}
            <KnowledgeIndexedWith kb={kb} />

            {fedByWorkflow && <IndexingRunsPanel runs={runs} loading={indexingRuns.isLoading} />}
          </div>
        </div>
      </div>

      <StickyActionBar
        visible={dirty}
        left={
          save.isError ? (
            <span className="text-danger-ink">Couldn’t save these settings.</span>
          ) : (
            <span>Unsaved changes in {draftDirty.join(', ')}.</span>
          )
        }
        actions={
          <Button
            variant="ghost"
            disabled={save.isPending}
            onClick={() => setDraft(draftFromKb(kb))}
          >
            Discard
          </Button>
        }
      />

      <ConfirmDialog
        isOpen={confirming}
        title={`Delete “${kb.name}”?`}
        description="Its documents and everything indexed from them are removed. Agents attached to it lose access immediately."
        confirmLabel="Delete"
        danger
        isConfirming={removeKb.isPending}
        onClose={() => setConfirming(false)}
        onConfirm={() => {
          setConfirming(false);
          removeKb.mutate();
        }}
      />

      <ConfirmDialog
        isOpen={confirmingDoc !== null}
        title={`Remove “${confirmingDoc ? documentLabel(confirmingDoc) : ''}”?`}
        description="Everything indexed from it is removed too. The original file or page is untouched."
        confirmLabel="Remove"
        danger
        isConfirming={removeDoc.isPending}
        onClose={() => setConfirmingDoc(null)}
        onConfirm={() => {
          if (confirmingDoc) removeDoc.mutate(confirmingDoc.id);
          setConfirmingDoc(null);
        }}
      />
    </div>
  );
}

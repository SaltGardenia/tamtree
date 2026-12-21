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
  FileText,
  MoreHorizontal,
  Plus,
  RefreshCw,
  Trash2,
} from 'lucide-react';
import { useState } from 'react';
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
  Tooltip,
} from '../../components/ui';
import { usePageHeader } from '../../layouts/AppShell';
import { KnowledgeIndexedWith } from './KnowledgeRail';
import { TemplateOriginChip } from '../../components/TemplateOriginChip';
import {
  deleteKnowledgeBase,
  documentsRefetchInterval,
  ingestActivityLabel,
  type KnowledgeBase,
  lastSyncedLabel,
  listDocuments,
  listIndexingRuns,
  listKnowledgeBases,
  reindexKnowledgeBase,
  syncKnowledgeBase,
} from '../../lib/api/knowledge';
import { cn } from '../../lib/ui/utils';
import { IndexingRunsPanel } from './KnowledgeDocuments';
import { AddDocumentForm } from './AddDocumentForm';
import { KnowledgeDocumentsTable } from './KnowledgeDocumentsTable';
import { useKbSettingsDraft } from './use-kb-settings-draft';
import { KnowledgeSettingsSections, StorageName } from './KnowledgeSettings';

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

  const { draft, edit, discard, draftDirty, dirty, valid, save, guardLeave } = useKbSettingsDraft(
    kb,
    invalidate,
  );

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
            <KbHeaderActions
              kb={kb}
              docCount={docs.length}
              invalidate={invalidate}
              onAdd={() => setAdding((open) => !open)}
              canSave={dirty && valid}
              save={save}
            />
          }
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
              <KnowledgeDocumentsTable kbId={kb.id} docs={docs} runById={runById} invalidate={invalidate} />
            </Section>

            <KnowledgeSettingsSections kb={kb} draft={draft} edit={edit} />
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
            onClick={discard}
          >
            Discard
          </Button>
        }
      />
    </div>
  );
}

/** The page header's actions: Sync now, Add documents, the overflow menu
 *  (Re-index, Delete with its confirm) and Save. Moved out of
 *  `KnowledgeBaseDetail`. */
function KbHeaderActions({
  kb,
  docCount,
  invalidate,
  onAdd,
  canSave,
  save,
}: {
  kb: KnowledgeBase;
  docCount: number;
  invalidate: () => void;
  onAdd: () => void;
  /** Edited, and every edit in range. */
  canSave: boolean;
  save: { isPending: boolean; mutate: () => void };
}) {
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  const [confirming, setConfirming] = useState(false);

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

  return (
    <>
      {/* Ordered by how often they are wanted and how much they
          cost. Sync is the everyday one and is nearly free when nothing
          changed; re-index rebuilds every vector, so it sits in the
          overflow beside the destructive one. */}
      <Button
        variant="ghost"
        disabled={syncNow.isPending || docCount === 0}
        onClick={() => syncNow.mutate()}
        icon={<RefreshCw className="h-4 w-4" aria-hidden />}
      >
        {syncNow.isPending ? 'Checking…' : 'Sync now'}
      </Button>
      <Button
        variant="ghost"
        onClick={onAdd}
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
            disabled={reindex.isPending || docCount === 0}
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
      <Button disabled={!canSave || save.isPending} onClick={() => save.mutate()}>
        {save.isPending ? 'Saving…' : 'Save'}
      </Button>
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
    </>
  );
}

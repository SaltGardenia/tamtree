import { useMutation } from '@tanstack/react-query';
import { MoreHorizontal, RefreshCw, Trash2, Upload } from 'lucide-react';
import { useRef, useState } from 'react';

import {
  ConfirmDialog,
  Menu,
  MenuContent,
  MenuItem,
  MenuSeparator,
  MenuTrigger,
  Table,
  Td,
  Th,
  Tooltip,
  Tr,
} from '../../components/ui';
import {
  createDocument,
  deleteDocument,
  documentLabel,
  type IndexingRun,
  type KbDocument,
  reingestDocument,
  updateDocument,
  uploadToKnowledge,
} from '../../lib/api/knowledge';
import { cn } from '../../lib/ui/utils';
import {
  DocumentProvenance,
  DocumentStatusCell,
  orderDocuments,
  statusClass,
  TagsCell,
} from './KnowledgeDocuments';

/** The knowledge base's documents, one row each, with their own actions:
 *  re-ingest, re-upload, retag and remove. Moved out of `KnowledgeDetailPage`. */
export function KnowledgeDocumentsTable({
  kbId,
  docs,
  runById,
  invalidate,
}: {
  kbId: string;
  docs: KbDocument[];
  runById: Map<string, IndexingRun>;
  invalidate: () => void;
}) {
  const [confirmingDoc, setConfirmingDoc] = useState<KbDocument | null>(null);
  const reingest = useMutation({
    mutationFn: (docId: string) => reingestDocument(kbId, docId),
    onSuccess: invalidate,
  });
  const retag = useMutation({
    mutationFn: ({ docId, tags }: { docId: string; tags: string[] }) =>
      updateDocument(kbId, docId, { tags }),
    onSuccess: invalidate,
  });
  const removeDoc = useMutation({
    mutationFn: (docId: string) => deleteDocument(kbId, docId),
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
      await createDocument(kbId, { ...body, tags: doc.tags });
      await deleteDocument(kbId, doc.id);
    },
    onSettled: () => {
      setReuploading(null);
      invalidate();
    },
  });

  return (
    <>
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
    </>
  );
}

/** The documents table's parts and the indexing runs panel. Moved out of
 *  `KnowledgeDetailPage`. */

import { useState } from 'react';
import { Link } from 'react-router';
import { Table, TagInput, Td, Th, Timestamp, Tr } from '../../components/ui';
import {
  documentStatusLabel,
  type IndexingRun,
  ingestStageLabel,
  type KbDocument,
} from '../../lib/api/knowledge';
import { formatDuration } from '../../lib/ui/format';
import { cn } from '../../lib/ui/utils';

/**
 * Crawled pages under the crawl that found them, everything else in the
 * order the server sent.
 *
 * A crawl turns one row into up to a hundred, and flat they read as unrelated
 * documents that happen to share a domain. Nesting is done here rather than by
 * asking the server for a tree because the list is already bounded and one
 * pass over it is cheaper than a second endpoint.
 *
 * An orphan — a child whose parent is not in this page of results — stays at
 * the top level rather than being hidden. A document nobody can see is a
 * document nobody can delete.
 */
export function orderDocuments(docs: KbDocument[]): { doc: KbDocument; isChild: boolean }[] {
  const present = new Set(docs.map((doc) => doc.id));
  const children = new Map<string, KbDocument[]>();
  const roots: KbDocument[] = [];
  for (const doc of docs) {
    const parent = doc.parent_document_id;
    if (parent && present.has(parent)) {
      children.set(parent, [...(children.get(parent) ?? []), doc]);
    } else {
      roots.push(doc);
    }
  }
  return roots.flatMap((doc) => [
    { doc, isChild: false },
    ...(children.get(doc.id) ?? []).map((child) => ({ doc: child, isChild: true })),
  ]);
}

export function statusClass(status: string): string {
  if (status === 'ready') return 'text-good-ink';
  if (status === 'error') return 'text-danger-ink';
  if (status === 'ingesting') return 'text-running-ink';
  if (status === 'needs_reupload') return 'text-warn-ink';
  return 'text-ink-3';
}

/**
 * "Fed by workflow" — which pipelines write into this base, and what
 * their recent runs put in it.
 *
 * The chips and the list come from one request (`listIndexingRuns`), because
 * they are three readings of one join: the distinct flows are the chips, the
 * rows are the runs, and the newest finish is "last indexed". Asking three
 * times would let the three drift apart on a page that exists to explain where
 * documents came from.
 *
 * A run whose flow has since been deleted never appears — the join drops it —
 * but the document it wrote is still in the table below with its provenance,
 * which is where "this came from a pipeline" has to survive.
 */
export function IndexingRunsPanel({ runs, loading }: { runs: IndexingRun[]; loading: boolean }) {
  // First appearance, not alphabetical: the list is newest-first, so the flow
  // that indexed most recently is the one named first — which is the answer to
  // "what is filling this?" for anyone reading it while something is running.
  const flows = new Map(runs.map((run) => [run.flow_id, run.flow_name]));
  const lastIndexed = runs.find((run) => run.finished_at)?.finished_at ?? null;

  return (
    <section className="mt-5">
      <div className="flex items-baseline justify-between">
        <h2 className="text-sm font-semibold text-ink">Fed by workflow</h2>
        {lastIndexed && (
          <span className="text-xs text-ink-3">
            Last indexed <Timestamp iso={lastIndexed} />
          </span>
        )}
      </div>

      {loading && <p className="mt-2 text-sm text-ink-3">Loading indexing runs…</p>}

      {flows.size > 0 && (
        <div className="mt-2 flex flex-wrap gap-1.5">
          {[...flows].map(([flowId, name]) => (
            <Link
              key={flowId}
              to={`/flows/${flowId}`}
              className="rounded-full bg-brand-soft-2 px-2.5 py-0.5 text-xs font-semibold text-brand-ink hover:underline"
            >
              {name}
            </Link>
          ))}
        </div>
      )}

      {!loading && runs.length === 0 && (
        // The panel only renders when a workflow-written document exists, so an
        // empty list means the runs behind those documents are gone — aged out
        // of retention. Said plainly, because "no runs" under a heading that
        // claims a workflow feeds this would read as a bug.
        <p className="mt-2 text-sm text-ink-3">
          The runs that wrote these documents are no longer kept.
        </p>
      )}

      {runs.length > 0 && (
        <Table>
          <thead>
            <Tr>
              <Th className="py-1.5 pr-3">Run</Th>
              <Th fit className="py-1.5 pr-3">Status</Th>
              <Th fit className="py-1.5 pr-3">Took</Th>
              <Th fit className="py-1.5 pr-3">Docs</Th>
              <Th fit className="py-1.5">Chunks</Th>
            </Tr>
          </thead>
          <tbody>
            {runs.map((run) => (
              <Tr key={run.run_id}>
                <Td fit className="pr-3">
                  <Link to={`/runs/${run.run_id}`} className="text-brand-ink hover:underline">
                    {run.started_at ? <Timestamp iso={run.started_at} format="relative" /> : 'not started'}
                  </Link>
                </Td>
                <Td fit className={cn('py-2 pr-3 font-medium', statusClass(run.status))}>
                  {run.status}
                </Td>
                <Td fit className="pr-3 text-ink-2">
                  {formatDuration(
                    run.started_at && run.finished_at
                      ? new Date(run.finished_at).getTime() - new Date(run.started_at).getTime()
                      : null,
                  )}
                </Td>
                <Td fit className="pr-3 text-ink-2">{run.documents}</Td>
                <Td fit className="text-ink-2">{run.chunks}</Td>
              </Tr>
            ))}
          </tbody>
        </Table>
      )}
    </section>
  );
}

/** Where a workflow-written document came from, under its title.
 *
 *  Only for workflow documents, and only when its run is still in the list — a
 *  short id linking to a run that no longer exists is a dead end wearing the
 *  clothes of a link. The document is still listed either way; what it loses is
 *  the trail, which is the honest thing for it to lose. */
export function DocumentProvenance({ doc, run }: { doc: KbDocument; run: IndexingRun | undefined }) {
  if (doc.source_kind !== 'workflow' || !doc.run_id) return null;
  const shortId = doc.run_id.slice(0, 8);
  return (
    <span className="block truncate text-xs text-ink-3">
      via {run ? run.flow_name : 'a workflow'} ·{' '}
      <Link to={`/runs/${doc.run_id}`} className="text-brand-ink hover:underline">
        run {shortId}
      </Link>
    </span>
  );
}

/**
 * Tags cell, on the tag-input primitive.
 *
 * The comma-separated box this replaces worked right up until a tag contained a
 * comma, and it never showed what the parser had made of what was typed. What
 * carries over is the commit boundary — tags are saved on blur or on Enter,
 * never per keystroke, so typing a three-letter tag is one PATCH not three —
 * and the rule that a list which normalises to the same thing is not an edit.
 */
export function TagsCell({
  tags,
  disabled,
  onChange,
}: {
  tags: string[];
  disabled: boolean;
  onChange: (tags: string[]) => void;
}) {
  return (
    <TagInput
      aria-label="Tags"
      placeholder="Add tags…"
      disabled={disabled}
      value={tags}
      // The server normalises too (trim, drop blanks, dedupe), so comparing the
      // committed list against what came back is what tells us whether anything
      // changed — "billing," and "billing" must not count as an edit.
      onChange={(next) => {
        if (next.join("\u0000") !== tags.join("\u0000")) onChange(next);
      }}
    />
  );
}

/**
 * The status, plus the full story behind it on demand.
 *
 * Error and warning text was truncated into the cell with the rest in a
 * `title` attribute, which is invisible on touch and unreadable at length —
 * and an ingest failure is exactly the message someone needs in full, because
 * it usually names the fix. A disclosure rather than a floating popover: it
 * needs no positioning, it works on a phone, and it survives the 2s poll
 * re-rendering the row underneath it.
 *
 * Both can be present at once — a document that failed *this* run can still
 * carry a warning from the last one — so neither hides the other.
 */
export function DocumentStatusCell({ doc }: { doc: KbDocument }) {
  const [open, setOpen] = useState(false);
  const failure = doc.status === 'error' ? doc.error : '';
  const detail = [failure, doc.warning].filter(Boolean).join('\n\n');
  // The stage refines the status rather than replacing it: it is best-effort by
  // contract, so a document with no stage recorded still reads as "Processing".
  const label = ingestStageLabel(doc) || documentStatusLabel(doc.status);

  if (!detail) return <>{label}</>;

  return (
    <div className="flex flex-col items-start gap-0.5">
      <button
        type="button"
        className="text-left underline decoration-dotted underline-offset-2"
        aria-expanded={open}
        aria-label={`${label} — why?`}
        onClick={() => setOpen(!open)}
      >
        {label}
      </button>
      {!open && (
        <span
          className={cn(
            'block max-w-[14rem] truncate text-xs font-normal',
            failure ? 'text-ink-3' : 'text-warn-ink',
          )}
        >
          {failure || doc.warning}
        </span>
      )}
      {open && (
        <div className="mt-1 w-full rounded border border-line-2 bg-surface p-2">
          {failure && (
            <p className="whitespace-pre-wrap text-xs font-normal text-danger-ink">{failure}</p>
          )}
          {/* Not an error — the document is ready and searchable, it just
              is not scoped the way it was set up. */}
          {doc.warning && (
            <p
              className={cn(
                'whitespace-pre-wrap text-xs font-normal text-warn-ink',
                failure && 'mt-1.5',
              )}
            >
              {doc.warning}
            </p>
          )}
        </div>
      )}
    </div>
  );
}

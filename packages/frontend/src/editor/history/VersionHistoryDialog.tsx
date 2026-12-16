/**
 * VersionHistoryDialog — flow version history, diff and rollback, and
 * (draft history) a second tab listing the draft's saved checkpoints with
 * Restore — see `DraftHistory`.
 *
 * Lists every published/gating version newest-first; selecting one shows a
 * plain-language structural diff (via `diffDefinitions`) against the currently
 * active version by default, with a compare-base picker (other versions or the
 * unsaved draft). The list rows only name a version; its actions sit once, as
 * icon buttons, in the panel for the selected one:
 *
 * - **Restore to draft** copies it into the draft and publishes nothing. Any
 *   version, gate-failed ones included — restoring a blocked version to fix it
 *   is the point — but disabled when the draft already matches it. The page does the write (`onRestoreVersion`), because it owns
 *   the unsaved edits that have to be flushed first and the ⌘Z entry after.
 * - **Run tests on vN** runs the flow's own test cases on that version
 *   and says how they did, right on the row — before you restore or republish it.
 * - **View** opens it on the canvas, read-only, leaving the draft alone.
 * - **Republish vN** (was "Roll back") republishes an older *published* version
 *   through the promotion gate — so on success the caller refetches the flow and
 *   resumes `publish-status` polling exactly as after a Publish click.
 *
 * The buttons hold their places from version to version: one that doesn't
 * apply to the selected version is disabled, with the reason as its title,
 * rather than dropped — dropping it moved everything after it. Deleting
 * is the trash menu's: this version, or every version before it.
 */

import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Eye, FlaskConical, Radio, RotateCcw, Trash2, Upload } from 'lucide-react';
import { useMemo, useState } from 'react';
import { Link } from 'react-router';

import {
  Button,
  ConfirmDialog,
  Label,
  Menu,
  MenuContent,
  MenuItem,
  MenuTrigger,
  Modal,
  SegmentedTabs,
  fieldClass,
  Timestamp,
} from '../../components/ui';
import { ApiError } from '../../lib/api/api';
import { TERMINAL_EVAL_RUN } from '../../lib/evals/eval-card';
import { flowSuitesKey, getEvalRun, getFlowSuites, triggerEvalRunOn } from '../../lib/api/evals';
import {
  deleteFlowVersions,
  getFlowVersion,
  listFlowVersionPage,
  rollbackFlowVersion,
  type FlowVersion,
  type VersionFilter,
} from '../../lib/api/flows';
import { formatDayMonth } from '../../lib/ui/format';
import { cn } from '../../lib/ui/utils';
import { diffDefinitions, isEmptyDiff } from './diff';
import { DiffList } from './DiffList';
import { DraftHistory } from './DraftHistory';
import type { FlowDefinition } from '../types';

export interface VersionHistoryDialogProps {
  flowId: string;
  /** The unsaved canvas definition, offered as a compare base. */
  currentDraft: FlowDefinition | null;
  onClose: () => void;
  /** Fired after a successful rollback (a new candidate is now gating). */
  onRolledBack: () => void;
  /** Which tab opens first. The save receipt opens Draft history. */
  initialTab?: HistoryTab;
  /** Restore a draft checkpoint (Draft history). Absent: no Draft history tab. */
  onRestoreDraft?: (revisionId: string) => Promise<void>;
  /** A code-managed flow: the restore confirm says the next push overwrites it. */
  managedByCode?: boolean;
  /** Put version N into the draft without publishing. Absent: no Restore. */
  onRestoreVersion?: (version: number) => Promise<void>;
  /** The draft has changes the live version doesn't — the restore confirm
   *  says they are kept in Draft history. */
  draftHasChanges?: boolean;
  /** The flow runs child flows; a restore leaves their drafts alone. */
  hasChildren?: boolean;
  /** Open version N on the canvas, read-only. Absent: no View. */
  onViewVersion?: (version: number) => void;
  /** The caller may delete versions (with their runs). */
  canDelete?: boolean;
}

export type HistoryTab = 'published' | 'drafts';

type CompareBase = number | 'draft';

/** "v1, v2 and v4" — or a count, past a handful. */
function versionsPhrase(numbers: number[]): string {
  const names = [...numbers].sort((a, b) => a - b).map((n) => `v${n}`);
  if (names.length > 5) return `${names.length} versions`;
  return names.length < 2 ? (names[0] ?? '') : `${names.slice(0, -1).join(', ')} and ${names.at(-1)}`;
}

/** "3 Oct – 20 Oct", or one date when the runs share a day. */
function datesPhrase(first: string | null, last: string | null): string {
  const day = (iso: string) =>
    formatDayMonth(iso);
  if (!first || !last) return '';
  return day(first) === day(last) ? day(first) : `${day(first)} – ${day(last)}`;
}

/** The filter's words, and what an empty list says under each. */
const FILTERS: { value: VersionFilter; label: string; none: string }[] = [
  { value: 'published', label: 'Published', none: 'No other published versions.' },
  { value: 'gate_failed', label: 'Gate failed', none: 'No other versions failed their gate.' },
  { value: 'all', label: 'All', none: 'No other versions.' },
];

/** The row's chip — only when it says something. A plain published version
 *  is most of the list, so it carries no chip. */
function statusChip(
  version: FlowVersion,
): { text: string; className: string; live?: boolean } | null {
  if (version.status === 'pending_gate')
    return { text: 'Gate running…', className: 'bg-warn-soft text-warn-ink' };
  if (version.status === 'blocked')
    return { text: 'Gate blocked', className: 'bg-danger-soft text-danger-ink' };
  if (version.status === 'archived')
    return { text: 'Archived', className: 'bg-surface-2 text-ink-3' };
  // published
  return version.active ? { text: 'Live', className: 'bg-good-soft text-good-ink', live: true } : null;
}

function StatusChip({ chip }: { chip: NonNullable<ReturnType<typeof statusChip>> }) {
  return (
    <span
      className={cn(
        'inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-xs font-semibold',
        chip.className,
      )}
    >
      {chip.live && <Radio size={12} aria-hidden="true" />}
      {chip.text}
    </span>
  );
}

/** Why Republish is off for this version, or null when it isn't. */
function republishBlocked(version: FlowVersion): string | null {
  if (version.active) return 'This version is already live.';
  if (version.status !== 'published') return 'Only a version that passed its gate can be republished.';
  return null;
}

/** A version the server will run tests on: one that passed its gate. */
const canTest = (version: FlowVersion) =>
  version.status === 'published' || version.status === 'archived';

/** How the row's test run is going, then how it did — and where the cases
 *  live. The run pins this version for the parent only; children run live. */
function TestRunLine({
  version,
  suiteId,
  detail,
}: {
  version: number;
  suiteId: string;
  detail: { status: string; results: { passed: boolean }[] } | null;
}) {
  if (!detail || !TERMINAL_EVAL_RUN.has(detail.status)) {
    return <p className="text-sm text-ink-3">Running tests on v{version}…</p>;
  }
  const passed = detail.results.filter((outcome) => outcome.passed).length;
  return (
    <p className="text-sm text-ink-2" data-testid="version-test-result">
      {detail.status === 'failed'
        ? `The test run on v${version} failed. `
        : `${passed} of ${detail.results.length} passed on v${version}. `}
      <Link to={`/evals/${suiteId}`} className="font-medium text-brand-ink hover:underline">
        View results
      </Link>
    </p>
  );
}

function DiffView({
  flowId,
  targetVersion,
  base,
  currentDraft,
}: {
  flowId: string;
  targetVersion: number;
  base: CompareBase;
  currentDraft: FlowDefinition | null;
}) {
  const target = useQuery({
    queryKey: ['flow-version', flowId, targetVersion],
    queryFn: () => getFlowVersion(flowId, targetVersion),
  });
  const baseVersion = useQuery({
    queryKey: ['flow-version', flowId, base],
    queryFn: () => getFlowVersion(flowId, base as number),
    enabled: base !== 'draft',
  });

  const baseDefinition: FlowDefinition | null =
    base === 'draft' ? currentDraft : (baseVersion.data?.definition ?? null);

  const diff = useMemo(() => {
    if (!target.data || !baseDefinition) return null;
    return diffDefinitions(baseDefinition, target.data.definition);
  }, [target.data, baseDefinition]);

  if (target.isLoading || (base !== 'draft' && baseVersion.isLoading)) {
    return <p className="text-sm text-ink-3">Loading…</p>;
  }
  if (base === 'draft' && !currentDraft) {
    return <p className="text-sm text-ink-3">This workflow has no draft to compare against.</p>;
  }
  if (!diff) {
    return <p className="text-sm text-danger-ink">Couldn’t load this version.</p>;
  }
  if (isEmptyDiff(diff)) {
    return <p className="text-sm text-ink-3">No changes — these versions are identical.</p>;
  }

  return <DiffList diff={diff} />;
}

export function VersionHistoryDialog({
  flowId,
  currentDraft,
  onClose,
  onRolledBack,
  initialTab = 'published',
  onRestoreDraft,
  managedByCode,
  onRestoreVersion,
  draftHasChanges = false,
  hasChildren = false,
  onViewVersion,
  canDelete = false,
}: VersionHistoryDialogProps) {
  const [tab, setTab] = useState<HistoryTab>(onRestoreDraft ? initialTab : 'published');
  /* Paged and filtered, with the live and the newest version pinned on
     top by the server whatever the filter. The key extends `['flow-versions',
     flowId]`, so a publish's invalidation refreshes this list too. */
  const [filter, setFilter] = useState<VersionFilter>('published');
  const versionsQuery = useInfiniteQuery({
    queryKey: ['flow-versions', flowId, 'page', filter],
    queryFn: ({ pageParam }) => listFlowVersionPage(flowId, { status: filter, before: pageParam }),
    initialPageParam: null as number | null,
    getNextPageParam: (last) => last.next_before ?? undefined,
  });
  const pinned = versionsQuery.data?.pages[0]?.pinned ?? [];
  const listed = versionsQuery.data?.pages.flatMap((page) => page.items) ?? [];
  const versions = [...pinned, ...listed];
  const newest = pinned.reduce((max, v) => Math.max(max, v.version), 0);
  const active = versions.find((v) => v.active) ?? null;

  const [selected, setSelected] = useState<number | null>(null);
  const [base, setBase] = useState<CompareBase | null>(null);
  /* Which row is asking for a confirm, and for which of its two actions. */
  const [confirming, setConfirming] = useState<{
    version: number;
    action: 'restore' | 'republish';
  } | null>(null);

  // Default: newest version selected, diffed against the live version — or,
  // when the selected one is live, against the draft.
  const selectedVersion = selected ?? versions[0]?.version ?? null;
  const compareBase: CompareBase =
    base ?? (active && active.version !== selectedVersion ? active.version : 'draft');

  const rollback = useMutation({
    mutationFn: (version: number) => rollbackFlowVersion(flowId, version),
    onSuccess: () => {
      onRolledBack();
      onClose();
    },
  });

  /* The flow's own test cases, run on one version from its row. */
  const suites = useQuery({ queryKey: flowSuitesKey(flowId), queryFn: () => getFlowSuites(flowId) });
  const ownSuite = suites.data?.own && suites.data.own.cases.length > 0 ? suites.data.own.suite : null;
  const [testing, setTesting] = useState<{ version: number; evalRunId: string } | null>(null);
  const runTests = useMutation({
    mutationFn: (version: number) => triggerEvalRunOn(ownSuite!.id, flowId, version),
    onSuccess: (run, version) => setTesting({ version, evalRunId: run.id }),
  });
  const testRun = useQuery({
    queryKey: ['eval-run', ownSuite?.id, testing?.evalRunId],
    queryFn: () => getEvalRun(ownSuite!.id, testing!.evalRunId),
    enabled: Boolean(ownSuite && testing),
    refetchInterval: (query) =>
      query.state.data && TERMINAL_EVAL_RUN.has(query.state.data.status) ? false : 1500,
  });
  const testsRunning =
    runTests.isPending ||
    (testing !== null && !(testRun.data && TERMINAL_EVAL_RUN.has(testRun.data.status)));

  const restore = useMutation({
    mutationFn: (version: number) => (onRestoreVersion as (v: number) => Promise<void>)(version),
    onSuccess: () => onClose(),
  });

  const rollbackError = rollback.error;
  const friendlyRollbackError =
    rollbackError instanceof ApiError && rollbackError.status === 409
      ? 'That version can’t be republished — it is already live, or it never passed its gate. Pick another published version, or restore it to the draft instead.'
      : rollbackError
        ? 'Couldn’t republish — try again.'
        : restore.error
          ? 'Couldn’t restore that version into the draft — try again.'
          : null;
  const busy = rollback.isPending || restore.isPending;

  /* Delete versions with their runs. This version, or "everything before
     vN"; either way the server judges each version and the confirm
     shows its preview — the runs that go, and what is kept and why. */
  const queryClient = useQueryClient();
  const [deleteAsk, setDeleteAsk] = useState<number[] | null>(null);
  const [deletedNote, setDeletedNote] = useState<string | null>(null);
  const deletePreview = useQuery({
    queryKey: ['version-delete-preview', flowId, deleteAsk],
    queryFn: () => deleteFlowVersions(flowId, deleteAsk as number[], true),
    enabled: deleteAsk !== null,
    staleTime: 0,
  });
  const removeVersions = useMutation({
    mutationFn: (numbers: number[]) => deleteFlowVersions(flowId, numbers),
    onSuccess: (result) => {
      setDeleteAsk(null);
      if (selected !== null && result.deleted.includes(selected)) setSelected(null);
      setDeletedNote(
        `Deleted ${versionsPhrase(result.deleted)}${
          result.runs ? ` and ${result.runs === 1 ? '1 run' : `${result.runs} runs`}` : ''
        }.`,
      );
      void queryClient.invalidateQueries({ queryKey: ['flow-versions', flowId] });
    },
  });
  const preview = deletePreview.data;
  /* A number that was never there (a "before vN" range over deleted ones) is
     not news; only real refusals are listed as kept. */
  const kept = preview?.refused.filter((row) => !row.reason.startsWith('there is no')) ?? [];

  /* The list stays a list: each row says which version, when and by whom.
     Everything you can do to a version lives in the panel beside it, once,
     for the selected one — not repeated as links under every row. */
  const renderRow = (version: FlowVersion) => {
    const chip = statusChip(version);
    const isSelected = version.version === selectedVersion;
    return (
      <div
        key={version.version}
        className={cn('flex items-center border-b border-line last:border-b-0', isSelected && 'bg-surface-2')}
      >
        <button
          type="button"
          aria-current={isSelected ? 'true' : undefined}
          className="flex w-full items-center gap-2 px-4 py-2.5 text-left hover:bg-surface-2"
          onClick={() => {
            setSelected(version.version);
            setConfirming(null);
          }}
        >
          <span className="min-w-0 grow">
            <span className="flex items-center gap-2">
              <span className="text-sm font-semibold text-ink">v{version.version}</span>
              {chip && <StatusChip chip={chip} />}
              {version.version === newest && !version.active && (
                <span className="text-xs font-semibold text-ink-3">Latest</span>
              )}
            </span>
            <span className="mt-0.5 block truncate text-xs text-ink-3">
              <Timestamp iso={version.published_at} />
              {version.published_by_name && <> · {version.published_by_name}</>}
            </span>
            {/* Why this version exists, in the publisher's words. */}
            {version.note && (
              <span className="mt-0.5 block truncate text-xs text-ink-2" data-testid="version-note">
                {version.note}
              </span>
            )}
          </span>
          {version.eval_score != null && (
            <span className="shrink-0 tabular-nums text-sm font-semibold text-ink-2">
              {Math.round(version.eval_score * 100)}%
            </span>
          )}
        </button>
      </div>
    );
  };

  const current = versions.find((v) => v.version === selectedVersion) ?? null;
  const currentChip = current ? statusChip(current) : null;
  const asking = current && confirming?.version === current.version ? confirming.action : null;
  const republishOff = current ? republishBlocked(current) : null;
  /* Restoring a version the draft already matches writes nothing new, so it is
     disabled with the reason, like Republish. Same query key as `DiffView`'s
     target, so this is the fetch the diff below makes anyway. */
  const selectedDefinition = useQuery({
    queryKey: ['flow-version', flowId, current?.version],
    queryFn: () => getFlowVersion(flowId, current!.version),
    enabled: current !== null,
  });
  const restoreOff = useMemo(() => {
    const definition = selectedDefinition.data?.definition;
    if (!current || !currentDraft || !definition) return null;
    return isEmptyDiff(diffDefinitions(currentDraft, definition))
      ? `The draft already matches v${current.version}.`
      : null;
  }, [current, currentDraft, selectedDefinition.data]);

  return (
    <Modal isOpen onClose={onClose} title="Version history" maxWidth={800} bodyClassName="p-0">
      {onRestoreDraft && (
        <div className="px-5 pb-3">
          <SegmentedTabs
            aria-label="History"
            value={tab}
            onChange={setTab}
            options={[
              { value: 'published', label: 'Published' },
              { value: 'drafts', label: 'Draft history' },
            ]}
          />
        </div>
      )}
      {tab === 'drafts' && onRestoreDraft ? (
        <DraftHistory
          flowId={flowId}
          currentDraft={currentDraft}
          managedByCode={managedByCode}
          onRestore={onRestoreDraft}
        />
      ) : (
        <div className="grid max-h-[70vh] grid-cols-[0.34fr_0.66fr] border-t border-line">
          {/* Version list */}
          <div className="max-h-[70vh] overflow-y-auto border-r border-line">
            {!versionsQuery.isLoading && versions.length > 0 && (
              <div className="flex items-center gap-2 border-b border-line px-4 py-2">
                <Label htmlFor="version-filter" className="grow text-xs text-ink-3">
                  Show
                </Label>
                <select
                  id="version-filter"
                  className={cn(fieldClass, 'h-7 w-32 text-xs')}
                  value={filter}
                  onChange={(event) => setFilter(event.target.value as VersionFilter)}
                >
                  {FILTERS.map(({ value, label }) => (
                    <option key={value} value={value}>
                      {label}
                    </option>
                  ))}
                </select>
              </div>
            )}
            {versionsQuery.isLoading && (
              <p className="px-4 py-6 text-sm text-ink-3">Loading…</p>
            )}
            {!versionsQuery.isLoading && versions.length === 0 && filter === 'published' && (
              <p className="px-4 py-6 text-sm text-ink-3">
                No published versions yet. Publish this workflow to start its history.
              </p>
            )}
            {pinned.map((version) => renderRow(version))}
            {listed.map((version) => renderRow(version))}
            {!versionsQuery.isLoading && versions.length > 0 && listed.length === 0 && (
              <p className="px-4 py-4 text-sm text-ink-3">
                {FILTERS.find((option) => option.value === filter)?.none}
              </p>
            )}
            {deletedNote && (
              <p className="px-4 py-3 text-sm text-good-ink" role="status">
                {deletedNote}
              </p>
            )}
            {versionsQuery.hasNextPage && (
              <div className="px-4 py-3">
                <Button
                  variant="ghost"
                  size="sm"
                  onClick={() => void versionsQuery.fetchNextPage()}
                  disabled={versionsQuery.isFetchingNextPage}
                >
                  {versionsQuery.isFetchingNextPage ? 'Loading…' : 'Load older'}
                </Button>
              </div>
            )}
          </div>

          {/* The selected version: what it is, what you can do, what changed */}
          <div className="flex max-h-[70vh] flex-col gap-4 overflow-y-auto px-5 py-4" data-testid="version-detail">
            {friendlyRollbackError && (
              <p className="rounded border border-danger-soft bg-danger-soft px-3 py-2 text-sm text-danger-ink">
                {friendlyRollbackError}
              </p>
            )}
            {current == null ? (
              <p className="text-sm text-ink-3">
                {versionsQuery.isLoading ? 'Loading…' : 'Select a version to see what changed.'}
              </p>
            ) : (
              <>
                <div>
                  <div className="flex items-center gap-2">
                    <span className="text-lg font-semibold text-ink">v{current.version}</span>
                    {currentChip && <StatusChip chip={currentChip} />}
                  </div>
                  <p className="mt-0.5 text-sm text-ink-3">
                    <Timestamp iso={current.published_at} />
                    {current.published_by_name && <> · by {current.published_by_name}</>}
                  </p>
                </div>

                {asking ? (
                  <div className="flex flex-col gap-2 rounded border border-line bg-surface-2 px-3 py-3">
                    <p className="text-sm text-ink-2">
                      {asking === 'restore' ? (
                        <>
                          Replace the draft with v{current.version}? Nothing is published.
                          {draftHasChanges && ' Your current draft is kept in Draft history.'}
                          {hasChildren && ' Child workflows keep their own drafts.'}
                        </>
                      ) : (
                        <>Republish v{current.version} through its gate?</>
                      )}
                    </p>
                    <div className="flex items-center justify-end gap-2">
                      <Button variant="ghost" size="sm" onClick={() => setConfirming(null)} disabled={busy}>
                        Cancel
                      </Button>
                      <Button
                        variant="primary"
                        size="sm"
                        onClick={() =>
                          asking === 'restore'
                            ? restore.mutate(current.version)
                            : rollback.mutate(current.version)
                        }
                        disabled={busy}
                      >
                        {asking === 'restore'
                          ? restore.isPending
                            ? 'Restoring…'
                            : 'Restore to draft'
                          : rollback.isPending
                            ? 'Republishing…'
                            : `Republish v${current.version}`}
                      </Button>
                    </div>
                  </div>
                ) : (
                  <div className="flex flex-wrap items-center gap-2" data-testid="version-actions">
                    {onViewVersion && (
                      <Button variant="secondary" size="sm" onClick={() => onViewVersion(current.version)}>
                        <Eye size={15} aria-hidden="true" />
                        View
                      </Button>
                    )}
                    {ownSuite && (
                      <Button
                        variant="secondary"
                        size="sm"
                        aria-label={`Run tests on v${current.version}`}
                        title={canTest(current) ? undefined : 'Tests run on a version that passed its gate.'}
                        disabled={testsRunning || !canTest(current)}
                        onClick={() => runTests.mutate(current.version)}
                      >
                        <FlaskConical size={15} aria-hidden="true" />
                        Run tests
                      </Button>
                    )}
                    <Button
                      variant="secondary"
                      size="sm"
                      aria-label={`Republish v${current.version}`}
                      title={republishOff ?? undefined}
                      disabled={republishOff !== null}
                      onClick={() => setConfirming({ version: current.version, action: 'republish' })}
                    >
                      <Upload size={15} aria-hidden="true" />
                      Republish
                    </Button>
                    {onRestoreVersion && (
                      <Button
                        variant="primary"
                        size="sm"
                        title={restoreOff ?? undefined}
                        disabled={restoreOff !== null}
                        onClick={() => setConfirming({ version: current.version, action: 'restore' })}
                      >
                        <RotateCcw size={15} aria-hidden="true" />
                        Restore to draft
                      </Button>
                    )}
                    {canDelete && (
                      <Menu>
                        <MenuTrigger asChild>
                          <Button
                            variant="icon"
                            size="sm"
                            className="ml-auto shrink-0 text-danger-ink hover:bg-danger-soft hover:text-danger-ink"
                            aria-label="Delete versions"
                            title="Delete versions"
                          >
                            <Trash2 size={15} aria-hidden="true" />
                          </Button>
                        </MenuTrigger>
                        <MenuContent align="end">
                          {/* The live version is never deleted; the server's
                              preview says why for anything else it keeps. */}
                          <MenuItem
                            danger
                            disabled={current.active}
                            onSelect={() => setDeleteAsk([current.version])}
                          >
                            Delete v{current.version}
                          </MenuItem>
                          <MenuItem
                            danger
                            disabled={current.version === 1}
                            onSelect={() =>
                              setDeleteAsk(Array.from({ length: current.version - 1 }, (_, i) => i + 1))
                            }
                          >
                            Delete versions before v{current.version}
                          </MenuItem>
                        </MenuContent>
                      </Menu>
                    )}
                  </div>
                )}

                {testing?.version === current.version && ownSuite && (
                  <TestRunLine
                    version={current.version}
                    suiteId={ownSuite.id}
                    detail={testRun.data ?? null}
                  />
                )}

                <div className="flex flex-col gap-3 border-t border-line pt-4">
                  <div className="flex items-center gap-2">
                    <Label htmlFor="compare-base">Changes vs</Label>
                    <select
                      id="compare-base"
                      className={cn(fieldClass, 'w-40')}
                      value={String(compareBase)}
                      onChange={(event) => {
                        const value = event.target.value;
                        setBase(value === 'draft' ? 'draft' : Number(value));
                      }}
                    >
                      <option value="draft">Current draft</option>
                      {versions
                        .filter((v) => v.version !== current.version)
                        .map((v) => (
                          <option key={v.version} value={v.version}>
                            v{v.version}
                            {v.active ? ' (Live)' : ''}
                          </option>
                        ))}
                    </select>
                  </div>
                  <DiffView
                    flowId={flowId}
                    targetVersion={current.version}
                    base={compareBase}
                    currentDraft={currentDraft}
                  />
                </div>
              </>
            )}
          </div>
        </div>
      )}
      <ConfirmDialog
        isOpen={deleteAsk !== null}
        onClose={() => {
          setDeleteAsk(null);
          removeVersions.reset();
        }}
        onConfirm={() =>
          preview && preview.deleted.length > 0
            ? removeVersions.mutate(preview.deleted)
            : setDeleteAsk(null)
        }
        danger={Boolean(preview && preview.deleted.length > 0)}
        title={
          !preview
            ? 'Delete versions?'
            : preview.deleted.length > 0
              ? `Delete ${versionsPhrase(preview.deleted)}?`
              : 'Nothing here can be deleted'
        }
        confirmLabel={preview && preview.deleted.length > 0 ? 'Delete' : 'OK'}
        isConfirming={removeVersions.isPending || deletePreview.isPending}
        error={
          removeVersions.error || deletePreview.error
            ? 'Couldn’t delete those versions — try again.'
            : null
        }
        description={
          !preview ? (
            'Checking what would go…'
          ) : (
            <span className="flex flex-col gap-2" data-testid="version-delete-summary">
              {preview.deleted.length > 0 && (
                <span>
                  {preview.runs > 0 ? (
                    <>
                      Their {preview.runs === 1 ? 'run' : `${preview.runs} runs`} (
                      {datesPhrase(preview.first_run_at, preview.last_run_at)}) go too
                      {preview.eval_runs > 0 &&
                        `, with ${preview.eval_runs === 1 ? '1 test run' : `${preview.eval_runs} test runs`}`}
                      .{' '}
                      <Link
                        to={`/runs?flow=${flowId}`}
                        className="font-medium text-brand-ink hover:underline"
                      >
                        View runs
                      </Link>
                    </>
                  ) : (
                    'They made no runs.'
                  )}{' '}
                  This can’t be undone, and their numbers are not used again.
                </span>
              )}
              {kept.length > 0 && (
                <span>
                  Kept:{' '}
                  {kept.map((row, index) => (
                    <span key={row.version}>
                      {index > 0 && '; '}v{row.version}, {row.reason}
                    </span>
                  ))}
                  .
                </span>
              )}
            </span>
          )
        }
      />
    </Modal>
  );
}

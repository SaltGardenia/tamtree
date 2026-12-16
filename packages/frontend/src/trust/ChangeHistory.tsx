/**
 * "Change history": collapsed by default, admin-only —
 * `GET /api/audit` is an `_ADMIN` route (`authz.py:302`), so a non-admin's
 * request would just 403; this doesn't ask on their behalf, and says why.
 *
 * States its own gap rather than implying completeness: `policies_api.py`
 * only writes an `audit_log` row for a change that touches a **mandatory**
 * policy (create/update/downgrade/delete) or a denied attempt to disable
 * the locked `policy_compliance` detector — an advisory policy's edits are
 * genuinely unaudited, by the server's own design, not a UI omission.
 *
 * Lazy (unchanged: `enabled` was already gated on `open`) + paged via
 * the shared `Pager` (decision 0c: cursor Prev/Next). `GET /api/audit` had
 * no filters when this was first written, so it read a flat 200 raw
 * rows and filtered to `target_type` policy/guardrail client-side — under
 * real pagination that would page through mostly-irrelevant rows and could
 * read as an empty page long before the relevant history actually ran out.
 * A `target_type` query param was added to `/api/audit` (additive) so this
 * filters server-side instead, then paginates the *relevant* rows 20 at a
 * time, capped at the same 200-entry depth this section always documented
 * as its ceiling — the "surface and link, don't rebuild" still applies
 * past that point, hence the unchanged link to the full log at Settings.
 */

import { useQuery } from '@tanstack/react-query';
import { ChevronDown } from 'lucide-react';
import { useState } from 'react';
import { Link } from 'react-router';

import { Badge, Card, Pager, Skeleton, type BadgeTone, Timestamp } from '../components/ui';
import { detectorCopy } from '../lib/api/guardrails';
import { useSession, useCan } from '../lib/session';
import { useCursorPager } from '../lib/ui/use-cursor-pager';
import { cn } from '../lib/ui/utils';
import { listAudit, type AuditEntry } from '../lib/api/workspace';

const PAGE_SIZE = 20;
const PREVIEW_TARGET_TYPES = ['policy', 'guardrail'];
// The preview's documented ceiling — beyond this, "surface and link" (the
// full log at Settings) takes over rather than this section becoming a
// second full implementation of the same paginated table.
const MAX_PREVIEW_ENTRIES = 200;
// Matches ActivityFeed's LogSkeleton widths/pattern.
const SKELETON_ROW_WIDTHS = ['w-[52%]', 'w-[68%]', 'w-[40%]'];

/** Past tense for a row that happened, infinitive for one that was blocked —
 * "tried to turned off" reads as broken English, not as a status. */
const ACTION_VERB: Record<string, { done: string; attempt: string }> = {
  'policy.create': { done: 'created', attempt: 'create' },
  'policy.update': { done: 'edited', attempt: 'edit' },
  'policy.downgrade': { done: 'downgraded to advisory', attempt: 'downgrade to advisory' },
  'policy.delete': { done: 'deleted', attempt: 'delete' },
  'guardrail.disable': { done: 'turned off', attempt: 'turn off' },
};

function verb(entry: AuditEntry): string {
  const copy = ACTION_VERB[entry.action] ?? { done: entry.action, attempt: entry.action };
  return entry.outcome === 'denied' ? `tried to ${copy.attempt} — blocked` : copy.done;
}

function tone(entry: AuditEntry): BadgeTone {
  if (entry.outcome === 'denied') return 'danger';
  if (entry.action === 'policy.create') return 'good';
  if (entry.action === 'policy.delete') return 'danger';
  if (entry.action === 'policy.downgrade' || entry.action === 'guardrail.disable') return 'warn';
  return 'neutral';
}

function targetName(entry: AuditEntry): string {
  const name = entry.metadata.name;
  if (typeof name === 'string') return name;
  if (entry.target_type === 'guardrail' && entry.target_id) return detectorCopy(entry.target_id).name;
  return entry.target_id ?? 'a rule';
}

export function ChangeHistory() {
  const session = useSession();
  const canGovern = useCan('read:audit');
  const [open, setOpen] = useState(false);
  const pager = useCursorPager();
  const [pageCount, setPageCount] = useState(1);

  const audit = useQuery({
    queryKey: ['audit', 'trust-preview', pager.cursor],
    queryFn: () => listAudit({ limit: PAGE_SIZE, before: pager.cursor, targetType: PREVIEW_TARGET_TYPES }),
    enabled: canGovern && open,
  });

  // Don't flash "admins only" at an admin while the role is still loading.
  if (session.isLoading) return null;

  if (!canGovern) {
    return (
      <Card as="section" className="p-4">
        <h2 className="text-base font-semibold text-ink">Change history</h2>
        <p className="mt-1 text-sm text-ink-3">Only workspace admins can see this.</p>
      </Card>
    );
  }

  const entries = audit.data?.items ?? [];
  const hasNext = Boolean(audit.data?.next_before) && pageCount * PAGE_SIZE < MAX_PREVIEW_ENTRIES;

  return (
    /* Not the `Disclosure` primitive, and this is the reason: `Disclosure` is
       native `<details>`, which never tells React whether it is open — and the
       whole point of collapsing this one is that `audit` stays unfetched until
       it is (`enabled: open`). What it does borrow is the heading treatment, so
       this reads at `Disclosure`'s size rather than at a fourth one of its own. */
    <Card as="section">
      <button
        type="button"
        aria-expanded={open}
        onClick={() => setOpen((was) => !was)}
        className="flex w-full items-center gap-3 p-4 text-left text-base font-semibold text-ink hover:bg-hover"
      >
        <span className="flex-1">Change history</span>
        <ChevronDown
          aria-hidden
          className={cn('size-4 shrink-0 text-ink-3 transition-transform', open && 'rotate-180')}
        />
      </button>
      {open && (
        <div className="border-t border-line p-4">
          <p className="text-sm text-ink-3">
            Only changes to a mandatory policy are recorded here — editing an advisory policy
            isn’t audited. The most recent 200 changes,{' '}
            <Link to="/settings" className="text-brand-ink hover:underline">
              full audit log in Settings
            </Link>
            .
          </p>

          {audit.isLoading && (
            <div className="mt-3">
              {SKELETON_ROW_WIDTHS.map((width, index) => (
                <Skeleton key={width} className={cn('h-3.5', width, index > 0 && 'mt-2.5')} />
              ))}
            </div>
          )}
          {audit.isError && (
            <p className="mt-3 text-sm text-danger-ink">
              Couldn’t load the change history — refresh to try again.
            </p>
          )}
          {audit.data && entries.length === 0 && (
            <p className="mt-3 text-sm text-ink-3">No changes in the selected range.</p>
          )}

          {entries.length > 0 && (
            <>
              <ul className="mt-3 divide-y divide-line">
                {entries.map((entry) => (
                  <li key={entry.id} className="flex flex-wrap items-center gap-2 py-2 text-sm">
                    <span className="text-ink-2">
                      {entry.actor_name || entry.actor_role || 'Someone'}
                    </span>
                    <Badge tone={tone(entry)}>
                      {verb(entry)}
                    </Badge>
                    <span className="text-ink">{targetName(entry)}</span>
                    <span className="ml-auto shrink-0 text-xs text-ink-3">
                      <Timestamp iso={entry.created_at} format="relative" />
                    </span>
                  </li>
                ))}
              </ul>
              {(pager.hasPrev || hasNext) && (
                <div className="-mx-4 mt-3">
                  <Pager
                    onPrev={() => {
                      pager.prev();
                      setPageCount((n) => Math.max(1, n - 1));
                    }}
                    onNext={() => {
                      pager.next(audit.data?.next_before);
                      setPageCount((n) => n + 1);
                    }}
                    hasPrev={pager.hasPrev}
                    hasNext={hasNext}
                    loading={audit.isFetching}
                  />
                </div>
              )}
            </>
          )}
        </div>
      )}
    </Card>
  );
}

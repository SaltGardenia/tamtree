/**
 * /proposals — "Suggested fixes" (trace-to-fix): instruction edits
 * raised from run steps. Applying writes the new wording into the workflow's
 * draft only; it goes live when the workflow is published, which runs its
 * eval gate. Fixes whose instructions live on a standalone agent are applied
 * by hand on the agent page (the API refuses to machine-apply those).
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';
import { Link } from 'react-router';

import { Button, LIST_PAGE_FRAME, PageHeader, TableSkeleton, Tabs, TabsList, TabsTrigger, Timestamp } from '../components/ui';
import { ApiError } from '../lib/api/api';
import {
  applyProposal,
  dismissProposal,
  listProposals,
  type ChangeProposal,
} from '../lib/api/proposals';
import { cn } from '../lib/ui/utils';

const TABS = [
  { key: 'open', label: 'Open' },
  { key: 'applied', label: 'Applied' },
  { key: 'dismissed', label: 'Dismissed' },
] as const;

type TabKey = (typeof TABS)[number]['key'];

function targetLabel(proposal: ChangeProposal): string {
  if (proposal.member_name) return `${proposal.member_name}’s instructions`;
  if (proposal.agent_id) return 'the agent’s instructions';
  if (proposal.param === 'instructions') return 'the crew’s instructions';
  return `the ${proposal.param.replaceAll('_', ' ')} of step “${proposal.node_id}”`;
}

function ValueBlock({ label, value, tone }: { label: string; value: string; tone: 'old' | 'new' }) {
  return (
    <div className="min-w-0">
      <p className="text-xs font-semibold uppercase tracking-wide text-ink-3">{label}</p>
      <p
        className={cn(
          'mt-1 whitespace-pre-wrap rounded border px-2.5 py-2 text-sm leading-relaxed',
          tone === 'new'
            ? 'border-brand/30 bg-brand-soft/30 text-ink'
            : 'border-line bg-surface-2 text-ink-2',
        )}
      >
        {value || <span className="text-ink-3">(empty)</span>}
      </p>
    </div>
  );
}

function ProposalCard({ proposal }: { proposal: ChangeProposal }) {
  const queryClient = useQueryClient();
  const [notice, setNotice] = useState<string | null>(null);
  const [needsForce, setNeedsForce] = useState(false);
  const refresh = () => queryClient.invalidateQueries({ queryKey: ['change-proposals'] });

  const apply = useMutation({
    mutationFn: (force: boolean) => applyProposal(proposal.id, force),
    onSuccess: () => {
      setNotice('Applied to the draft — publish the workflow to make it live.');
      setNeedsForce(false);
      void refresh();
    },
    onError: (error) => {
      if (error instanceof ApiError && error.code === 'draft_changed') {
        setNeedsForce(true);
        setNotice('The workflow draft changed since this was suggested.');
        return;
      }
      setNotice(error instanceof Error ? error.message : 'Couldn’t apply this fix.');
    },
  });
  const dismiss = useMutation({
    mutationFn: () => dismissProposal(proposal.id),
    onSuccess: () => void refresh(),
  });

  const open = proposal.status === 'open';

  return (
    <div className="rounded border border-line bg-surface p-4.5">
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <p className="text-sm font-semibold text-ink">Rewrite {targetLabel(proposal)}</p>
          <p className="mt-0.5 text-sm text-ink-3">
            Suggested <Timestamp iso={proposal.created_at} />
            {proposal.run_id && (
              <>
                {' · '}
                <Link to={`/runs/${proposal.run_id}`} className="hover:text-ink">
                  from this run
                </Link>
              </>
            )}
            {' · '}
            <Link to={`/flows/${proposal.flow_id}/edit`} className="hover:text-ink">
              open workflow
            </Link>
            {proposal.agent_id && (
              <>
                {' · '}
                <Link to={`/agents/${proposal.agent_id}`} className="hover:text-ink">
                  open agent
                </Link>
              </>
            )}
          </p>
        </div>
        <span
          className={cn(
            'shrink-0 rounded-full px-2.5 py-0.5 text-xs font-semibold',
            proposal.status === 'open' && 'bg-brand-soft text-brand-ink',
            proposal.status === 'applied' && 'bg-good-soft text-good-ink',
            proposal.status === 'dismissed' && 'bg-surface-2 text-ink-3',
          )}
        >
          {proposal.status === 'open'
            ? 'Waiting for review'
            : proposal.status === 'applied'
              ? 'Applied to draft'
              : 'Dismissed'}
        </span>
      </div>

      {proposal.rationale && (
        <p className="mt-2.5 text-sm italic text-ink-2">“{proposal.rationale}”</p>
      )}

      <div className="mt-3 grid gap-3 sm:grid-cols-2">
        <ValueBlock label="Now says" value={proposal.current_value} tone="old" />
        <ValueBlock label="Suggested" value={proposal.proposed_value} tone="new" />
      </div>

      {notice && <p className="mt-3 text-sm text-ink-2">{notice}</p>}

      {open && (
        <div className="mt-3 flex items-center gap-2 border-t border-line pt-3">
          {proposal.agent_id ? (
            <p className="text-sm text-ink-3">
              These instructions live on a standalone agent — apply the wording on its page, then
              dismiss this suggestion.
            </p>
          ) : needsForce ? (
            <Button size="sm" variant="danger" disabled={apply.isPending} onClick={() => apply.mutate(true)}>
              {apply.isPending ? 'Applying…' : 'Apply anyway'}
            </Button>
          ) : (
            <Button size="sm" disabled={apply.isPending} onClick={() => apply.mutate(false)}>
              {apply.isPending ? 'Applying…' : 'Apply to draft'}
            </Button>
          )}
          <span className="ml-auto" />
          <Button
            size="sm"
            variant="ghost"
            disabled={dismiss.isPending}
            onClick={() => dismiss.mutate()}
          >
            Dismiss
          </Button>
        </div>
      )}
    </div>
  );
}

export function ProposalsPage() {
  const [tab, setTab] = useState<TabKey>('open');
  const proposals = useQuery({
    queryKey: ['change-proposals', tab],
    queryFn: () => listProposals({ status: tab }),
  });
  const items = proposals.data?.items ?? [];

  return (
    <div className={LIST_PAGE_FRAME}>
      <PageHeader
        sticky
        title="Suggested fixes"
        lede="Instruction changes suggested from real runs, applied to a draft."
        docs="user-guide/runs/feedback-and-proposals"
      />

      {/* Radix `Tabs`, not hand-rolled pills: these switch between three views
          of one list, which is what the underline tabs mean everywhere else in
          the product. The pills also had no roving focus, no arrow-key
          movement and no `aria-selected` — a tablist that a keyboard cannot
          drive is a row of buttons pretending. */}
      <Tabs className="mt-5" value={tab} onValueChange={(value) => setTab(value as TabKey)}>
        <TabsList aria-label="Suggestion status" variant="underline">
          {TABS.map((entry) => (
            <TabsTrigger key={entry.key} value={entry.key}>
              {entry.label}
            </TabsTrigger>
          ))}
        </TabsList>
      </Tabs>

      <div className="mt-4 space-y-3">
        {proposals.isLoading && <TableSkeleton rows={3} columns={3} />}
        {proposals.isError && (
          <p className="text-sm text-danger-ink">Couldn’t load the suggestions.</p>
        )}
        {!proposals.isLoading && !proposals.isError && items.length === 0 && (
          <div className="rounded border border-dashed border-line-2 bg-surface p-8 text-center">
            <p className="text-sm font-medium text-ink-2">
              {tab === 'open' ? 'Nothing waiting for review.' : `No ${tab} suggestions.`}
            </p>
            <p className="mt-1 text-sm text-ink-3">
              Open any run, pick a step, and choose “Suggest a fix” to start one.
            </p>
          </div>
        )}
        {items.map((proposal) => (
          <ProposalCard key={proposal.id} proposal={proposal} />
        ))}
      </div>
    </div>
  );
}

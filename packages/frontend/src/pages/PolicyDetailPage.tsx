/**
 * /policies/:id — one governance document.
 *
 * A policy is not pasted text that hopefully influences a model: Tamtree
 * enforces it three ways, and the point of this page is to *show* which of
 * those are actually in force right now rather than print a static "On".
 * Each row of "How it's enforced" is read from a real source — the effective
 * guardrail view, the workspace's policy suites, the policy's own
 * enforcement level — and says the lesser truth when that is the truth.
 *
 * Editing is append-only: saving writes a new version, so history is a
 * record rather than a rumour, and "restore" carries an old body forward as
 * the next version instead of rewinding to it.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { FileText, History, MoreHorizontal, ShieldCheck, Trash2, Users } from 'lucide-react';
import { useEffect, useState } from 'react';
import { Link, useNavigate, useParams } from 'react-router';

import { TemplateOriginChip } from '../components/TemplateOriginChip';
import { Badge, Button, ConfirmDialog, DETAIL_COLUMN, DETAIL_GRID, DETAIL_PAGE_FRAME, DETAIL_PAGE_FRAME_STICKY, DETAIL_PAGE_WRAPPER, DETAIL_RAIL_SCROLLING, IdentityTile, Menu, MenuContent, MenuItem, MenuTrigger, MetaBar, PageHeader, RailWidget, Section, Skeleton, StickyActionBar, TableSkeleton, Textarea, Tooltip, Timestamp } from '../components/ui';
import { useLeaveGuard, usePageHeader } from '../layouts/AppShell';
import { listEvalSuites } from '../lib/api/evals';
import { getJudgeProfile, listGuardrails, actionOutcome } from '../lib/api/guardrails';
import {
  getPolicyVersion,
  listPolicies,
  listPolicyVersions,
  updatePolicy,
  deletePolicy,
  type Policy,
  type PolicyVersion,
} from '../lib/api/policies';
import { useCan } from '../lib/session';

function enforcementBadge(policy: Policy) {
  const mandatory = policy.enforcement === 'mandatory';
  return (
    <Badge tone={mandatory ? 'danger' : 'neutral'}>
      {mandatory ? 'Mandatory' : 'Advisory'} · v{policy.version}
    </Badge>
  );
}

export function PolicyDetailPage() {
  const { id } = useParams<{ id: string }>();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const canGovern = useCan('enforce:policies'); // mandatory policies

  const policies = useQuery({ queryKey: ['policies'], queryFn: listPolicies });
  const policy = policies.data?.items.find((entry) => entry.id === id) ?? null;

  /* The shell owns the header, and `back` is what makes its bar a breadcrumb —
     which is why the page renders no in-page one. The icon is the same lucide
     glyph as /trust's sidebar entry, so a policy reads as having come from
     there, and the last crumb is the policy's own name. It sits below the
     query for that name; both are unconditional, so the hook order holds. */
  usePageHeader({ title: policy?.name || 'Policy Details', icon: ShieldCheck, back: '/trust' });

  const [draft, setDraft] = useState<string | null>(null);
  const [showHistory, setShowHistory] = useState(false);

  // The saved body is the baseline; `draft` exists only while it differs.
  const body = draft ?? policy?.content_md ?? '';
  const dirty = draft !== null && policy !== null && draft !== policy.content_md;

  const save = useMutation({
    mutationFn: () => updatePolicy(id!, { content_md: body }),
    onSuccess: () => {
      setDraft(null);
      void queryClient.invalidateQueries({ queryKey: ['policies'] });
      void queryClient.invalidateQueries({ queryKey: ['policy-versions', id] });
    },
  });

  // A mandatory policy is owner/admin-only to edit (server-enforced + audited);
  // the control is disabled rather than hidden, so the rule is visible.
  const locked = policy?.enforcement === 'mandatory' && !canGovern;

  useEffect(() => {
    if (!dirty) return;
    const warn = (event: BeforeUnloadEvent) => event.preventDefault();
    window.addEventListener('beforeunload', warn);
    return () => window.removeEventListener('beforeunload', warn);
  }, [dirty]);

  /* `beforeunload` covers leaving the tab; this covers the shell header's back
     link, which is a client-side navigation the browser never sees. Both, or
     the guard only works when you close the window. */
  // Named rather than inline: the hero's own back control is a plain
  // `<Link>`, which the leave-guard context never sees, so it takes the
  // same function through `PageHeader`'s `back.onClick`.
  const guardLeave = dirty
    ? (event: React.MouseEvent) => {
        if (!window.confirm('Discard unsaved changes?')) event.preventDefault();
      }
    : null;

  useLeaveGuard(guardLeave);

  const [confirmingDelete, setConfirmingDelete] = useState(false);
  const remove = useMutation({
    mutationFn: () => deletePolicy(id!),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ['policies'] });
      navigate('/trust');
    },
  });

  if (policies.isLoading) {
    /* The same frame, wrapper and grid constants the loaded page uses — which
       is what makes the loading→loaded swap unable to reflow. A centred
       "Loading…" cannot promise that, and it also tells you nothing about what
       is arriving. */
    return (
      <div className={DETAIL_PAGE_FRAME}>
        <div className={DETAIL_PAGE_WRAPPER}>
          <div className="flex flex-col gap-3">
            <Skeleton className="h-4 w-56" />
            <Skeleton className="h-8 w-80" />
            <Skeleton className="h-5 w-96" />
          </div>
          <div className={DETAIL_GRID}>
            <div className={DETAIL_COLUMN}>
              <Skeleton className="h-6 w-40" />
              <Skeleton className="h-[420px] w-full rounded" />
            </div>
            <div className={DETAIL_RAIL_SCROLLING}>
              <Skeleton className="h-40 w-full rounded" />
              <Skeleton className="h-24 w-full rounded" />
            </div>
          </div>
        </div>
      </div>
    );
  }

  if (!policy) {
    return (
      <div className={DETAIL_PAGE_FRAME}>
        <p className="text-sm text-ink-3">This policy doesn’t exist, or it was removed.</p>
      </div>
    );
  }

  return (
    <div className={DETAIL_PAGE_FRAME_STICKY}>
      <div className={DETAIL_PAGE_WRAPPER}>
        <PageHeader
          back={{ to: '/trust', label: 'Trust', onClick: guardLeave ?? undefined }}
          sticky
          eyebrow={
            <div className="flex flex-wrap items-center gap-2">
              <MetaBar
                items={[
                  enforcementBadge(policy),
                  <span key="updated">
                    Updated <Timestamp iso={policy.updated_at} />
                  </span>,
                ]}
              />
              <TemplateOriginChip kind="Policy" resourceId={policy.id} />
            </div>
          }
          title={
            <span className="flex items-center gap-3">
              <IdentityTile id={policy.id} label={policy.name} />
              {policy.name}
            </span>
          }
          lede="Every agent reads this before every reply."
          docs="user-guide/agents-and-ai/personas-and-policies"
          actions={
            /* Cluster order: secondaries, the overflow menu, then the one
               primary. Save is `disabled` while the form is clean rather than
               absent — a button that appears when you touch a field is a button
               you cannot find before you touch one. */
            <>
              <Button
                variant="ghost"
                icon={<History className="h-4 w-4" aria-hidden />}
                onClick={() => setShowHistory((open) => !open)}
              >
                {showHistory ? 'Hide history' : 'History'}
              </Button>
              {canGovern && (
                <Menu>
                  <Tooltip content={`More actions for ${policy.name}`}>
                    <MenuTrigger asChild>
                      <button
                        type="button"
                        aria-label={`More actions for ${policy.name}`}
                        className="rounded-btn p-1.5 text-ink-3 hover:bg-hover hover:text-ink"
                      >
                        <MoreHorizontal size={15} aria-hidden />
                      </button>
                    </MenuTrigger>
                  </Tooltip>
                  <MenuContent align="end">
                    <MenuItem danger icon={<Trash2 className="h-4 w-4" aria-hidden />} onSelect={() => setConfirmingDelete(true)}>
                      Delete policy
                    </MenuItem>
                  </MenuContent>
                </Menu>
              )}
              <Button
                disabled={!dirty || locked || save.isPending}
                onClick={() => save.mutate()}
              >
                {save.isPending ? 'Saving…' : `Save as v${policy.version + 1}`}
              </Button>
            </>
          }
        />

        {locked && (
          <p className="text-sm text-ink-3">
            Only owners and admins can edit a mandatory policy. Every change is recorded in the
            audit log.
          </p>
        )}

      <div className={DETAIL_GRID}>
        <div className={DETAIL_COLUMN}>
          <Section
            density="page"
            icon={FileText}
            title="The document"
            description="Every agent reads this before every reply. Write the rules in markdown, in the words you would use with a new colleague."
          >
            <div className="p-5">
              {/* `Section` names itself via aria-labelledby, so the heading
                  above and this control must not share a name — two elements
                  answering to "Policy text" is ambiguous to a screen reader
                  and to `getByLabelText` alike. The heading names the section,
                  this names the field. */}
              <Textarea
                id="policy-body"
                aria-label="Policy text"
                rows={22}
                value={body}
                disabled={locked}
                onChange={(event) => setDraft(event.target.value)}
                className="font-mono leading-[1.55]"
                placeholder="Write your rules in markdown…"
              />
            </div>
          </Section>

          {showHistory && (
            <VersionHistory
              policyId={policy.id}
              disabled={locked}
              onRestore={(content) => {
                setDraft(content);
                setShowHistory(false);
              }}
            />
          )}
        </div>

        <div className={DETAIL_RAIL_SCROLLING}>
          <EnforcementPanel policy={policy} />
          <AppliesTo policy={policy} />
          {canGovern && (
            <button
              type="button"
              className="self-start text-sm text-ink-3 hover:text-ink"
              onClick={() => navigate('/trust')}
            >
              Manage all policies →
            </button>
          )}
        </div>
      </div>
      </div>

      {/* Saving is append-only, so the hero's primary names the version it will
          write — this is the one place the plain-save rule bends, because
          "Save" would hide that the old version survives. */}
      <StickyActionBar
        visible={dirty && !locked}
        label="Unsaved policy changes"
        left={
          save.isError ? (
            <span className="text-danger-ink">
              {save.error instanceof Error ? save.error.message : 'Something went wrong.'}
            </span>
          ) : (
            <span>You have unsaved changes.</span>
          )
        }
        actions={
          <Button variant="ghost" disabled={save.isPending} onClick={() => setDraft(null)}>
            Discard
          </Button>
        }
      />

      <ConfirmDialog
        isOpen={confirmingDelete}
        title={`Delete “${policy.name}”?`}
        description="Agents stop reading it on their next turn. Its version history goes with it."
        confirmLabel="Delete policy"
        danger
        isConfirming={remove.isPending}
        error={remove.isError ? 'Could not delete this policy.' : null}
        onClose={() => setConfirmingDelete(false)}
        onConfirm={() => remove.mutate()}
      />
    </div>
  );
}

function VersionHistory({
  policyId,
  disabled,
  onRestore,
}: {
  policyId: string;
  disabled: boolean;
  onRestore: (content: string) => void;
}) {
  const versions = useQuery({
    queryKey: ['policy-versions', policyId],
    queryFn: () => listPolicyVersions(policyId),
  });
  const [busy, setBusy] = useState<number | null>(null);

  const restore = async (version: number) => {
    setBusy(version);
    try {
      const full = await getPolicyVersion(policyId, version);
      onRestore(full.content_md ?? '');
    } finally {
      setBusy(null);
    }
  };

  return (
    <div className="mt-5 rounded border border-line bg-surface p-4">
      <h2 className="text-base font-semibold text-ink">History</h2>
      <p className="mt-0.5 text-sm text-ink-3">
        Every edit is kept. Restoring loads an old version into the editor — saving it creates
        the next version, so nothing is overwritten.
      </p>

      {versions.isLoading && <TableSkeleton className="mt-3" rows={3} columns={3} />}
      {versions.isError && (
        <p className="mt-3 text-sm text-danger-ink">Couldn’t load this policy’s history.</p>
      )}

      {versions.data && (
        <ul className="mt-3 divide-y divide-line">
          {versions.data.items.map((entry: PolicyVersion) => (
            <li key={entry.id} className="flex items-center justify-between gap-3 py-2">
              <span className="text-sm text-ink-2">
                v{entry.version}
                {entry.is_active && <span className="ml-2 text-xs text-ink-3">current</span>}
              </span>
              <span className="flex items-center gap-3">
                <span className="text-xs text-ink-3">
                  <Timestamp iso={entry.created_at} />
                </span>
                {!entry.is_active && (
                  <button
                    type="button"
                    className="text-sm text-brand-ink hover:underline disabled:opacity-50"
                    disabled={disabled || busy !== null}
                    onClick={() => void restore(entry.version)}
                  >
                    {busy === entry.version ? 'Loading…' : 'Restore'}
                  </button>
                )}
              </span>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

function EnforcementRow({
  title,
  state,
  tone,
  children,
}: {
  title: string;
  state: string;
  tone: 'on' | 'off';
  children: React.ReactNode;
}) {
  return (
    <li className="border-b border-line py-3 last:border-b-0 last:pb-0">
      <div className="flex items-center justify-between gap-3">
        <span className="text-sm font-medium text-ink">{title}</span>
        <Badge tone={tone === 'on' ? 'good' : 'neutral'} className="shrink-0">
          {state}
        </Badge>
      </div>
      <p className="mt-0.5 text-sm text-ink-3">{children}</p>
    </li>
  );
}

/**
 * The three real hooks, each read from its real source. None of them is a
 * decoration: a mandatory policy with no policy test cases genuinely does not
 * gate a publish, and this panel says so.
 */
function EnforcementPanel({ policy }: { policy: Policy }) {
  const mandatory = policy.enforcement === 'mandatory';
  const guardrails = useQuery({ queryKey: ['guardrails'], queryFn: listGuardrails });
  const suites = useQuery({ queryKey: ['eval-suites'], queryFn: listEvalSuites });

  const compliance = (guardrails.data?.items ?? []).find(
    (rule) => rule.detector === 'policy_compliance',
  );
  // The policy check is judge-model work: with no judge profile it raises
  // "no guardrail judge model configured" and fails open, so an enabled
  // switch alone does not mean replies are being checked.
  const judge = useQuery({ queryKey: ['guardrail-judge-profile'], queryFn: getJudgeProfile });
  const hasJudge = Boolean(judge.data?.profile_name);
  const enabled = compliance?.enabled ?? false;
  const watching = enabled && hasJudge;

  // `gate_suites` skips empty suites, so a policy suite with no cases gates
  // nothing — however mandatory the policy is.
  const policySuites = (suites.data?.items ?? []).filter(
    (suite) => suite.kind === 'policy_compliance' && suite.case_count > 0,
  );
  const gated = mandatory && policySuites.length > 0;

  return (
    <RailWidget icon={ShieldCheck} label="How it’s enforced">
      <ul>
        <EnforcementRow title="Read by every agent, every turn" state="Always on" tone="on">
          Compiled into the very top of each agent’s instructions, before anything else it is
          told.
        </EnforcementRow>

        <EnforcementRow
          title="Checked at publish time"
          state={gated ? 'Active' : 'Not gating'}
          tone={gated ? 'on' : 'off'}
        >
          {!mandatory ? (
            <>
              Advisory policies don’t gate publishing. Only a mandatory policy attaches a policy
              test suite to every workflow’s publishing gate.
            </>
          ) : gated ? (
            <>
              {policySuites.length === 1 ? 'A policy test suite' : `${policySuites.length} policy test suites`}{' '}
              must score 90% before any workflow publishes —{' '}
              <Link to="/evals" className="text-brand-ink hover:underline">
                see them
              </Link>
              .
            </>
          ) : (
            <>
              Nothing is gated yet: a publish gate needs a policy test suite with at least one
              case.{' '}
              <Link to="/evals" className="text-brand-ink hover:underline">
                Add cases
              </Link>{' '}
              to start checking this at publish time.
            </>
          )}
        </EnforcementRow>

        <EnforcementRow
          title="Watched in production"
          state={watching ? 'Active' : enabled ? 'Needs a judge model' : 'Off'}
          tone={watching ? 'on' : 'off'}
        >
          {guardrails.isLoading ? (
            'Checking…'
          ) : watching ? (
            <>
              Every reply is checked against your policies
              {compliance?.action
                ? ` — ${actionOutcome(compliance.action).toLowerCase()} when one is broken`
                : ''}
              .{' '}
              <Link to="/trust" className="text-brand-ink hover:underline">
                Trust
              </Link>
            </>
          ) : enabled ? (
            <>
              The policy check is on, but it needs a judge model to run — without one it records a
              check error and lets the reply through.{' '}
              <Link to="/trust" className="text-brand-ink hover:underline">
                Choose a judge model
              </Link>
            </>
          ) : (
            <>
              The policy check is turned off, so replies aren’t being checked against this in
              production.{' '}
              <Link to="/trust" className="text-brand-ink hover:underline">
                Turn it on
              </Link>
            </>
          )}
        </EnforcementRow>
      </ul>
    </RailWidget>
  );
}

function AppliesTo({ policy }: { policy: Policy }) {
  const mandatory = policy.enforcement === 'mandatory';
  return (
    <RailWidget icon={Users} label="Applies to">
      <p className="text-sm text-ink-2">
        {mandatory ? (
          <>
            <span className="font-medium text-ink">All agents</span> · no opt-out. Imported
            templates inherit it automatically.
          </>
        ) : (
          <>
            Agents that opt in, from the agent editor. Teams can detach an advisory policy from a
            single agent.
          </>
        )}
      </p>
    </RailWidget>
  );
}

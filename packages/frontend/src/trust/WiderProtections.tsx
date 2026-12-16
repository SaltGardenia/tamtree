/**
 * "Wider protections": the two safeguards that aren't
 * guardrails or policies but still answer "is my AI safe" — the eval-suite
 * publish gate and the Code node internet-egress allowlist. Both already
 * have a real editor elsewhere (`/evals`, Settings › Code security);
 * says surface and link, don't rebuild, so this is two honest summary rows,
 * not a second copy of either surface.
 *
 * "Quality gates" deliberately doesn't claim a suite gates any particular
 * flow's publish — `gate_suites` (server) resolves that per-flow from
 * `promotion_gates` plus the mandatory-policy auto-attach, and there's no
 * workspace-wide endpoint for it (the backend was frozen for this work).
 * Claiming a number here would be a guess dressed as a fact.
 */

import { useQuery } from '@tanstack/react-query';
import type { LucideIcon } from 'lucide-react';
import type { ReactNode } from 'react';
import { Link } from 'react-router';

import { IconChip, Section } from '../components/ui';
import { getCodeEgressPolicy } from '../lib/api/code-egress';
import { listEvalSuites } from '../lib/api/evals';
import { CODE_EGRESS_ICON, QUALITY_GATES_ICON } from '../lib/ui/icons';
import { useCan } from '../lib/session';

export function WiderProtections() {
  const canGovern = useCan('write:settings'); // the egress policy route

  const suites = useQuery({ queryKey: ['eval-suites'], queryFn: listEvalSuites });
  // Admin-only route — asking as a non-admin just 403s, so don't ask.
  const egress = useQuery({
    queryKey: ['code-egress-policy'],
    queryFn: getCodeEgressPolicy,
    enabled: canGovern,
  });

  const suiteCount = (suites.data?.items ?? []).filter((suite) => suite.case_count > 0).length;

  return (
    <Section
      density="page"
      title="Wider protections"
      description="Safeguards that live outside guardrails and policies, but still shape what your AI can do."
    >
      <div className="overflow-hidden rounded">
        <ProtectionRow icon={QUALITY_GATES_ICON} title="Quality gates" href="/evals" linkLabel="Evals">
          {suites.isLoading
            ? 'Loading…'
            : suiteCount > 0
              ? `${suiteCount} test ${suiteCount === 1 ? 'suite has' : 'suites have'} cases and can gate a flow's publish.`
              : 'No test suites with cases yet — an empty suite gates nothing.'}
        </ProtectionRow>
        <ProtectionRow icon={CODE_EGRESS_ICON} title="Code internet access" href="/settings" linkLabel="Settings">
          {!canGovern
            ? 'Only workspace admins can see this.'
            : egress.isLoading
              ? 'Loading…'
              : !egress.data || !egress.data.restricted
                ? 'Not restricted — Code nodes can reach any website.'
                : `${egress.data.allowed_hosts.length} ${
                    egress.data.allowed_hosts.length === 1 ? 'website' : 'websites'
                  } allowed${egress.data.allow_full ? ' · full access available per node' : ''}.`}
        </ProtectionRow>
      </div>
    </Section>
  );
}

function ProtectionRow({
  icon,
  title,
  href,
  linkLabel,
  children,
}: {
  icon: LucideIcon;
  title: string;
  href: string;
  linkLabel: string;
  children: ReactNode;
}) {
  return (
    <div className="flex items-start gap-3 border-b border-line p-4 last:border-b-0">
      <IconChip icon={icon} />
      <div className="min-w-0 flex-1">
        <div className="text-sm font-medium text-ink">{title}</div>
        <p className="mt-1 text-sm text-ink-3">{children}</p>
      </div>
      <Link to={href} className="shrink-0 text-sm text-brand-ink hover:underline">
        {linkLabel} →
      </Link>
    </div>
  );
}

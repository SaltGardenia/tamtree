/**
 * TemplateDetailPage's rail (catalog spec): what installing
 * this package needs, what it puts in the workspace, and who published it —
 * the two things the plan named as the rail's job ("what it needs" + "who
 * signed it"), plus readiness and contents to round the four out. Read-only
 * by construction — a catalog entry owns nothing here until it is installed.
 */

import { BadgeCheck, Boxes, ExternalLink, KeyRound, ShieldCheck, ThumbsUp, User } from 'lucide-react';

import { Identifier, RailEmpty, RailStat, RailWidget, StatusDot } from '../components/ui';
import {
  coarseAge,
  downloadsLabel,
  readinessLabel,
  readinessLine,
  readinessTone,
  setupMinutesLabel,
  statsAgeLabel,
} from '../lib/templates/template-card';
import { safeHref } from '../lib/ui/safe-href';
import type { CatalogRequires, TemplateDetail } from '../lib/api/templates';

const REQUIRES_LABEL: Record<keyof CatalogRequires, string> = {
  credentials: 'Credentials',
  models: 'Models',
  plugins: 'Plugins',
  mcp: 'MCP servers',
  knowledge: 'Knowledge bases',
};

export function TemplateRail({ entry }: { entry: TemplateDetail }) {
  /* Community publishers write these URLs; only a scheme-checked one becomes a link. */
  const authorUrl = safeHref(entry.author.url);
  const homepage = safeHref(entry.homepage);
  const voteUrl = safeHref(entry.vote_url);
  const downloads = downloadsLabel(entry);
  const statsAge = statsAgeLabel(entry);
  const requiresRows = (Object.keys(REQUIRES_LABEL) as (keyof CatalogRequires)[])
    .map((key) => ({ key, label: REQUIRES_LABEL[key], count: entry.requires[key].length }))
    .filter((row) => row.count > 0);

  return (
    <div className="flex flex-col gap-4">
      <RailWidget icon={ShieldCheck} label="Readiness">
        <RailStat
          label="Status"
          value={<StatusDot tone={readinessTone(entry.readiness)} label={readinessLabel(entry.readiness)} />}
        />
        <RailStat label="Setup time" value={setupMinutesLabel(entry.setup_minutes)} />
        {entry.readiness !== 'ready' && <p className="mt-1 text-sm text-ink-2">{readinessLine(entry)}</p>}
      </RailWidget>

      <RailWidget icon={KeyRound} label="Requirements">
        {requiresRows.length === 0 ? (
          <RailEmpty>Nothing required — installs cleanly</RailEmpty>
        ) : (
          requiresRows.map((row) => <RailStat key={row.key} label={row.label} value={row.count} />)
        )}
      </RailWidget>

      <RailWidget
        icon={Boxes}
        label="Contents"
        right={`${entry.resources.length} resource${entry.resources.length === 1 ? '' : 's'}`}
      >
        {entry.resources.length === 0 ? (
          <RailEmpty>Nothing to install</RailEmpty>
        ) : (
          <div className="flex flex-col">
            {entry.resources.map((resource) => (
              <div
                key={`${resource.kind}/${resource.name}`}
                className="border-t border-line py-1.5 text-sm text-ink first:border-0"
              >
                {resource.test_cases != null ? (
                  /* 7.3: an evaluation suite reads as what it is — the package's tests. */
                  <>
                    <span className="text-ink-3">Tests:</span> {resource.display_name} ·{' '}
                    {resource.test_cases} case{resource.test_cases === 1 ? '' : 's'}
                  </>
                ) : (
                  <>
                    <span className="text-ink-3">{resource.kind}:</span> {resource.display_name}
                  </>
                )}
              </div>
            ))}
          </div>
        )}
      </RailWidget>

      <RailWidget icon={User} label="Publisher">
        <RailStat
          label="Author"
          value={
            authorUrl ? (
              <a href={authorUrl} target="_blank" rel="noreferrer" className="text-brand-ink hover:underline">
                {entry.author.name}
              </a>
            ) : (
              entry.author.name
            )
          }
        />
        {/* The hero line, "with the verification state spelled out". The
            domain is only ever set on a `vendor` entry whose signed index
            attested it — a community publisher can write any name it
            likes, and this row is the one place that distinction is visible. */}
        {entry.author.verified_domain && (
          <RailStat
            label="Verified"
            value={
              <span className="flex items-center gap-1 text-good-ink">
                <BadgeCheck className="h-3.5 w-3.5 shrink-0" aria-hidden />
                {entry.author.verified_domain}
              </span>
            }
          />
        )}
        {/* The label is "Downloads", never "installs" or "used by",
            the number is suppressed under ~50, and every stat carries the age
            of the data because the index is cached and staleness is honest.
            All three rules live in `downloadsLabel`/`statsAgeLabel`. */}
        {downloads && (
          <RailStat
            label="Downloads"
            value={
              <span className="flex flex-wrap items-baseline gap-1">
                {downloads}
                {statsAge && <span className="text-xs text-ink-3">({statsAge})</span>}
              </span>
            }
          />
        )}
        {entry.updated_at && <RailStat label="Updated" value={coarseAge(entry.updated_at)} />}
        <RailStat label="License" value={entry.license ?? 'Unspecified'} />
        {entry.homepage && (
          <RailStat
            label="Homepage"
            value={
              homepage ? (
                <a href={homepage} target="_blank" rel="noreferrer" className="text-brand-ink hover:underline">
                  {entry.homepage}
                </a>
              ) : (
                entry.homepage
              )
            }
          />
        )}
        <RailStat label="Version" value={<Identifier>v{entry.version}</Identifier>} />
        {/* Deep-link voting. Rendered only where the signed index
            published a URL — the registry service does not exist yet, and a
            derived route would be a link we cannot promise resolves. Votes are
            cast on the registry, never here: nothing about this workspace is
            sent by the act of following a link the user chose to click. */}
        {voteUrl && (
          <a
            href={voteUrl}
            target="_blank"
            rel="noreferrer"
            className="mt-2 flex items-center gap-1.5 text-sm text-brand-ink hover:underline"
          >
            <ThumbsUp className="h-3.5 w-3.5 shrink-0" aria-hidden />
            Vote on tamtree.dev
            <ExternalLink className="h-3 w-3 shrink-0" aria-hidden />
          </a>
        )}
      </RailWidget>
    </div>
  );
}

/**
 * "From template · support-crew v1.2.0" — the origin half of
 * provenance, on the resource it produced. Calls
 * (`GET /api/templates/origin/{kind}/{resource_id}`) itself, so a detail page
 * drops this in without writing its own query.
 *
 * Renders nothing while loading, on error, and on 404 (no recorded origin —
 * the common case for anything not imported from a package) — a chip that
 * flickers in and out, or shows an error for a decorative fact, would be
 * worse than one that is simply absent until it has something to say.
 */

import { useQuery } from '@tanstack/react-query';
import { Package } from 'lucide-react';
import { Link } from 'react-router';

import { getOrigin } from '../lib/api/templates';

export function TemplateOriginChip({ kind, resourceId }: { kind: string; resourceId: string }) {
  const { data } = useQuery({
    queryKey: ['templates', 'origin', kind, resourceId],
    queryFn: () => getOrigin(kind, resourceId),
    enabled: Boolean(resourceId),
    retry: false,
  });

  if (!data) return null;

  return (
    <Link
      to="/templates"
      title={`From template · ${data.package_name} v${data.package_version}`}
      className="inline-flex max-w-[220px] items-center gap-1 truncate text-sm text-ink-3 hover:text-brand-ink hover:underline"
    >
      <Package className="h-3.5 w-3.5 shrink-0" aria-hidden />
      <span className="truncate">
        From template · {data.package_name} v{data.package_version}
      </span>
    </Link>
  );
}

/**
 * The Installed tab's "Updates" panel: gallery templates installed here that
 * have a newer version. "Update all unedited" takes every update whose copy
 * nobody changed (a new draft each); an install with automatic updates on is
 * also published, through the workspace's normal publish checks. Edited copies
 * are left for their editor's Update available chip. Renders nothing when no
 * update waits.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { ArrowUpCircle } from 'lucide-react';
import { Link } from 'react-router';

import {
  applyTemplateUpdates,
  describeChanges,
  listTemplateUpdates,
  setTemplateAutoUpdate,
  type ApplyUpdatesResult,
} from '../../lib/api/template-updates';
import { Button } from '../ui';

const SKIP_REASONS: Record<ApplyUpdatesResult['skipped'][number]['reason'], string> = {
  edited: 'changed here, so review it in the editor',
  needs_consent: 'it can reach new endpoints or keys, so review it in the editor',
  failed: 'it could not be applied',
};

function summary(result: ApplyUpdatesResult): string {
  const parts = result.applied.map(
    (item) =>
      `${item.package} updated to v${item.version}` +
      (item.published.length ? ' and published' : '') +
      (Object.keys(item.publish_errors).length ? ' (publish held back)' : ''),
  );
  for (const item of result.skipped) parts.push(`${item.package} skipped: ${SKIP_REASONS[item.reason]}`);
  return parts.length ? `${parts.join('. ')}.` : 'Nothing to update.';
}

export function TemplateUpdatesPanel() {
  const queryClient = useQueryClient();
  const updates = useQuery({ queryKey: ['templates', 'updates'], queryFn: listTemplateUpdates });
  const refresh = () => queryClient.invalidateQueries({ queryKey: ['templates'] });
  const apply = useMutation({ mutationFn: applyTemplateUpdates, onSuccess: refresh });
  const auto = useMutation({
    mutationFn: ({ installId, enabled }: { installId: string; enabled: boolean }) =>
      setTemplateAutoUpdate(installId, enabled),
    onSuccess: refresh,
  });

  const items = (updates.data?.items ?? []).filter((item) => item.status === 'available');
  if (items.length === 0 && !apply.data) return null;

  return (
    <section aria-label="Template updates" className="mt-4 rounded border border-line bg-surface p-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="flex items-center gap-2 text-sm font-semibold text-ink">
          <ArrowUpCircle className="h-4 w-4 text-brand-ink" aria-hidden />
          Updates {items.length > 0 && `(${items.length})`}
        </h2>
        {items.length > 0 && (
          <Button size="sm" loading={apply.isPending} onClick={() => apply.mutate()}>
            Update all unedited
          </Button>
        )}
      </div>
      {apply.data && <p className="mt-2 text-sm text-ink-2">{summary(apply.data)}</p>}
      {apply.isError && (
        <p role="alert" className="mt-2 text-sm text-danger-ink">
          {apply.error instanceof Error ? apply.error.message : 'Updates could not be applied.'}
        </p>
      )}
      <ul className="mt-3 divide-y divide-line">
        {items.map((item) => (
          <li key={item.flow_id} className="flex flex-wrap items-center gap-x-4 gap-y-1 py-2 text-sm">
            <Link to={`/flows/${item.flow_id}/edit`} className="font-medium text-ink hover:underline">
              {item.package}
            </Link>
            <span className="text-ink-3">
              v{item.installed_version} → v{item.available_version}
            </span>
            {item.edited && (
              <span className="rounded-full bg-warn-soft px-2 py-0.5 text-xs text-warn-ink">
                Changed here
              </span>
            )}
            <span className="min-w-0 flex-1 truncate text-ink-3">{describeChanges(item.theirs)}</span>
            {item.install_id && (
              <label className="flex items-center gap-1.5 text-ink-2">
                <input
                  type="checkbox"
                  checked={item.auto_update}
                  disabled={auto.isPending}
                  onChange={(event) =>
                    auto.mutate({ installId: item.install_id!, enabled: event.target.checked })
                  }
                />
                Publish updates automatically
              </label>
            )}
          </li>
        ))}
      </ul>
    </section>
  );
}

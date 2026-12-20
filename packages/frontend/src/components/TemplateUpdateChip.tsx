/**
 * "Update available · v1.2.0" beside the template origin chip, on a flow
 * installed from the gallery when the gallery ships a newer version. Opens a
 * panel with what the update changes and what was changed here, and three
 * choices: take it (a new draft; the old one stays in draft history), keep
 * this copy (dismiss that version), or install it as a copy. Renders nothing
 * otherwise, like the origin chip.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { ArrowUpCircle } from 'lucide-react';
import { useState } from 'react';
import { useNavigate } from 'react-router';

import { ApiError } from '../lib/api/api';
import {
  actOnTemplateUpdate,
  describeChanges,
  getTemplateUpdate,
  type TemplateUpdateAction,
} from '../lib/api/template-updates';
import { Button } from './ui';

export function TemplateUpdateChip({ flowId }: { flowId: string }) {
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  const [open, setOpen] = useState(false);
  const [consent, setConsent] = useState<{ action: TemplateUpdateAction; message: string } | null>(
    null,
  );
  const { data } = useQuery({
    queryKey: ['templates', 'update', flowId],
    queryFn: () => getTemplateUpdate(flowId),
    enabled: Boolean(flowId),
    retry: false,
  });
  const act = useMutation({
    mutationFn: ({ action, acknowledged }: { action: TemplateUpdateAction; acknowledged: boolean }) =>
      actOnTemplateUpdate(flowId, {
        action,
        version: data?.available_version ?? '',
        acknowledged_grants: acknowledged,
      }),
    onSuccess: async (result, { action }) => {
      setOpen(false);
      setConsent(null);
      await queryClient.invalidateQueries({ queryKey: ['templates'] });
      if (action === 'take') await queryClient.invalidateQueries({ queryKey: ['flow', flowId] });
      if (action === 'copy') void navigate(`/flows/${result.flow_id}/edit`);
    },
    onError: (error, { action }) => {
      if (error instanceof ApiError && error.code === 'grants_not_acknowledged') {
        setConsent({ action, message: error.message });
      }
    },
  });

  if (!data || data.status !== 'available') return null;
  const theirs = describeChanges(data.theirs);
  const yours = describeChanges(data.yours);
  const run = (action: TemplateUpdateAction, acknowledged = false) =>
    act.mutate({ action, acknowledged });

  return (
    <span className="relative">
      <button
        type="button"
        onClick={() => setOpen((value) => !value)}
        aria-expanded={open}
        className="inline-flex items-center gap-1 rounded-full bg-brand-soft px-2 py-0.5 text-sm font-medium text-brand-ink hover:bg-brand-soft-2"
      >
        <ArrowUpCircle className="h-3.5 w-3.5" aria-hidden />
        Update available · v{data.available_version}
      </button>
      {open && (
        <div
          role="dialog"
          aria-label="Template update"
          className="absolute top-full left-0 z-20 mt-1 w-[min(380px,90vw)] rounded-xl border border-line bg-surface p-4 text-sm shadow-pop"
        >
          <p className="font-medium text-ink">
            {data.package} v{data.installed_version} → v{data.available_version}
          </p>
          <p className="mt-1.5 text-ink-2">
            <span className="font-medium text-ink">In the update:</span>{' '}
            {theirs || 'layout and settings only'}
          </p>
          {data.edited && (
            <p className="mt-1 text-ink-2">
              <span className="font-medium text-ink">You changed:</span>{' '}
              {yours || 'layout and settings only'}. Taking the update replaces your changes; your
              current draft stays in draft history.
            </p>
          )}
          <p className="mt-1 text-ink-3">The published version keeps running until you publish.</p>
          {consent && (
            <div className="mt-2 rounded-md bg-warn-soft p-2 text-warn-ink">
              <p>{consent.message}</p>
              <Button size="sm" className="mt-2" onClick={() => run(consent.action, true)}>
                I understand, continue
              </Button>
            </div>
          )}
          {act.isError && !consent && (
            <p role="alert" className="mt-2 text-danger-ink">
              {act.error instanceof Error ? act.error.message : 'The update could not be applied.'}
            </p>
          )}
          <div className="mt-3 flex flex-wrap gap-2">
            <Button size="sm" loading={act.isPending} onClick={() => run('take')}>
              Take update
            </Button>
            <Button size="sm" variant="secondary" disabled={act.isPending} onClick={() => run('keep')}>
              Keep mine
            </Button>
            <Button size="sm" variant="ghost" disabled={act.isPending} onClick={() => run('copy')}>
              Install as copy
            </Button>
          </div>
        </div>
      )}
    </span>
  );
}

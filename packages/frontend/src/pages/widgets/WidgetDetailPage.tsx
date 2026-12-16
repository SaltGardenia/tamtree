/**
 * /widgets/:id — a saved widget: its settings on the left, its preview and its
 * embed snippet on the right.
 *
 * This and `/widgets/new` replace the in-place editor `/widgets` used to swap
 * itself for. The record now has a URL, so a half-configured widget is
 * linkable, Back goes to the listing, and a reload lands where you were.
 *
 * The crew a widget runs on is **not** editable here, and that is the API's
 * shape rather than a caution: `WidgetUpdate` carries no `flow_id`, because
 * repointing a live widget at a different crew would silently change what every
 * visitor already talking to it is talking to. A new crew is a new widget.
 *
 * Config is stored server-side against the id, so everything on this page goes
 * live the moment it saves — on every site the snippet is already pasted into,
 * with nothing to re-paste.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { MessageCircle, MoreHorizontal, Trash2 } from 'lucide-react';
import { useEffect, useMemo, useState } from 'react';
import { useNavigate, useParams } from 'react-router';

import {
  Badge,
  Button,
  ConfirmDialog,
  DETAIL_COLUMN,
  DETAIL_GRID,
  DETAIL_PAGE_FRAME_STICKY,
  DETAIL_PAGE_WRAPPER,
  DETAIL_RAIL_SCROLLING,
  Identifier,
  IdentityTile,
  Menu,
  MenuContent,
  MenuItem,
  MenuTrigger,
  MetaBar,
  PageHeader,
  Skeleton,
  StatusDot,
  StickyActionBar,
  Timestamp,
  useToast,
  Tooltip,
} from '../../components/ui';
import { useLeaveGuard, usePageHeader } from '../../layouts/AppShell';
import { listFlows } from '../../lib/api/flows';
import { deleteWidget, getWidget, updateWidget, type Widget } from '../../lib/api/widgets';
import {
  WidgetConfigSections,
  toWidgetForm,
  widgetFormErrors,
  widgetFormToBody,
  type WidgetFormState,
} from './WidgetConfigSections';
import { WidgetRail } from './WidgetRail';

/* The action cluster. Order is fixed and `PageActions` cannot enforce it —
   children arrive as an opaque node — so: named secondaries, then the overflow,
   then the one primary, last, hard against the right edge. Delete is
   destructive and stays behind the menu. */
function WidgetHeaderActions({
  name,
  dirty,
  invalid,
  saving,
  onSave,
  onDelete,
}: {
  name: string;
  dirty: boolean;
  invalid: boolean;
  saving: boolean;
  onSave: () => void;
  onDelete: () => void;
}) {
  const [confirming, setConfirming] = useState(false);
  return (
    <>
      <Menu>
        <Tooltip content={`More actions for ${name || 'this widget'}`}>
          <MenuTrigger aria-label={`More actions for ${name || 'this widget'}`}>
            <MoreHorizontal size={15} aria-hidden />
          </MenuTrigger>
        </Tooltip>
        <MenuContent>
          <MenuItem
            danger
            icon={<Trash2 className="h-4 w-4" aria-hidden />}
            onSelect={() => setConfirming(true)}
          >
            Delete
          </MenuItem>
        </MenuContent>
      </Menu>

      {/* Disabled rather than hidden while there is nothing to save: a primary
          that comes and goes moves every button beside it. */}
      <Button disabled={!dirty || invalid || saving} onClick={onSave}>
        {saving ? 'Saving…' : 'Save changes'}
      </Button>

      <ConfirmDialog
        isOpen={confirming}
        onClose={() => setConfirming(false)}
        onConfirm={() => {
          setConfirming(false);
          onDelete();
        }}
        danger
        title="Delete this widget?"
        description="Every site with the snippet on it stops connecting immediately. This can’t be undone."
        confirmLabel="Delete"
      />
    </>
  );
}

/** The same constants as the loaded branch, so the swap cannot reflow. */
function WidgetDetailSkeleton() {
  return (
    <div className={DETAIL_PAGE_FRAME_STICKY}>
      <div className={DETAIL_PAGE_WRAPPER}>
        <Skeleton className="h-9 w-72" />
        <div className={DETAIL_GRID}>
          <div className={DETAIL_COLUMN}>
            {Array.from({ length: 3 }, (_, i) => (
              <Skeleton key={i} className="h-44 w-full" />
            ))}
          </div>
          <div className={DETAIL_RAIL_SCROLLING}>
            {Array.from({ length: 3 }, (_, i) => (
              <Skeleton key={i} className="h-32 w-full" />
            ))}
          </div>
        </div>
      </div>
    </div>
  );
}

export function WidgetDetailPage() {
  const { id = '' } = useParams<{ id: string }>();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const { toast } = useToast();

  const widgetQuery = useQuery({ queryKey: ['widget', id], queryFn: () => getWidget(id) });
  const flows = useQuery({ queryKey: ['flows'], queryFn: () => listFlows() });
  const crewFlows = useMemo(() => flows.data?.items ?? [], [flows.data?.items]);

  /* The form is seeded from the record and re-seeded whenever a *different*
     record arrives — keyed by id rather than by the object, so a refetch that
     returns the same widget cannot wipe edits in progress. */
  const [form, setForm] = useState<WidgetFormState | null>(null);
  const [baseline, setBaseline] = useState<Widget | null>(null);
  useEffect(() => {
    const widget = widgetQuery.data;
    if (!widget || baseline?.id === widget.id) return;
    setBaseline(widget);
    setForm(toWidgetForm(widget));
  }, [widgetQuery.data, baseline?.id]);

  const set = <K extends keyof WidgetFormState>(key: K, value: WidgetFormState[K]) =>
    setForm((prev) => (prev ? { ...prev, [key]: value } : prev));

  const errors = form
    ? widgetFormErrors(form)
    : { name: null as string | null, rate: null as string | null };
  const invalid = errors.name !== null || errors.rate !== null;
  const dirty =
    form !== null &&
    baseline !== null &&
    JSON.stringify(widgetFormToBody(form)) !== JSON.stringify(widgetFormToBody(toWidgetForm(baseline)));

  const save = useMutation({
    mutationFn: () => updateWidget(id, widgetFormToBody(form!)),
    onSuccess: (saved: Widget) => {
      void queryClient.invalidateQueries({ queryKey: ['widgets'] });
      queryClient.setQueryData(['widget', id], saved);
      setBaseline(saved);
      setForm(toWidgetForm(saved));
      toast('Saved.', 'success');
    },
    onError: () => toast('Could not save. Try again.', 'error'),
  });

  const remove = useMutation({
    mutationFn: () => deleteWidget(id),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ['widgets'] });
      toast('Widget deleted.', 'success');
      navigate('/widgets', { replace: true });
    },
    onError: () => toast('Could not delete this widget.', 'error'),
  });

  usePageHeader({ title: 'Widget Details', icon: MessageCircle, back: '/widgets' });

  const guardLeave = dirty
    ? (event: React.MouseEvent) => {
        if (!window.confirm('Discard unsaved changes?')) event.preventDefault();
      }
    : null;
  useLeaveGuard(guardLeave);

  useEffect(() => {
    if (!dirty) return;
    const warn = (event: BeforeUnloadEvent) => event.preventDefault();
    window.addEventListener('beforeunload', warn);
    return () => window.removeEventListener('beforeunload', warn);
  }, [dirty]);

  if (widgetQuery.isError) {
    return (
      <div className="p-8">
        <p className="text-sm text-danger-ink">Couldn&apos;t load this widget.</p>
        <Button variant="ghost" className="mt-3" onClick={() => void widgetQuery.refetch()}>
          Retry
        </Button>
      </div>
    );
  }
  if (widgetQuery.isLoading || !form || !widgetQuery.data) return <WidgetDetailSkeleton />;
  const widget = widgetQuery.data;

  return (
    <div className={DETAIL_PAGE_FRAME_STICKY}>
      <div className={DETAIL_PAGE_WRAPPER}>
        <PageHeader
          sticky
          back={{ to: '/widgets', label: 'Widgets', onClick: guardLeave ?? undefined }}
          eyebrow={
            <MetaBar
              items={[
                <StatusDot
                  key="status"
                  tone={widget.is_active ? 'good' : 'neutral'}
                  label={widget.is_active ? 'Active' : 'Paused'}
                />,
                form.config.mode ?? 'bubble',
                <Identifier key="id">{widget.id}</Identifier>,
                <span key="updated">
                  Updated <Timestamp iso={widget.updated_at} format="relative" />
                </span>,
              ]}
            />
          }
          title={
            <span className="flex items-center gap-3">
              <IdentityTile id={widget.id} label={form.name || widget.name} />
              {form.name || <span className="text-ink-3 italic">Untitled widget</span>}
              {!form.is_active && <Badge tone="neutral">Paused</Badge>}
            </span>
          }
          lede="A chat widget on your site. Changes go live wherever its snippet is pasted."
          actions={
            <WidgetHeaderActions
              name={form.name}
              dirty={dirty}
              invalid={invalid}
              saving={save.isPending}
              onSave={() => save.mutate()}
              onDelete={() => remove.mutate()}
            />
          }
        />

        <div className={DETAIL_GRID}>
          <div className={DETAIL_COLUMN}>
            <WidgetConfigSections
              form={form}
              set={set}
              crewFlows={crewFlows}
              widget={widget}
              errors={errors}
            />
          </div>

          <div className={DETAIL_RAIL_SCROLLING}>
            <WidgetRail form={form} widget={widget} />
          </div>
        </div>
      </div>

      <StickyActionBar
        visible={dirty}
        left={
          save.isError ? (
            <span className="text-danger-ink">
              {save.error instanceof Error ? save.error.message : 'Save failed.'}
            </span>
          ) : (
            <span>
              You have unsaved changes.
              {invalid && ' Fix the fields marked above before saving.'}
            </span>
          )
        }
        actions={
          <Button
            variant="ghost"
            disabled={save.isPending}
            onClick={() => setForm(toWidgetForm(baseline))}
          >
            Discard
          </Button>
        }
      />
    </div>
  );
}

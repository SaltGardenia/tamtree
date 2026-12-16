/**
 * /widgets/new — the widget form, before the widget exists.
 *
 * The listing's primary used to swap the table out for a form *in place*, at
 * `/widgets`, with no URL of its own. That form was the whole builder — modes,
 * accent, greeting, origins, rate limit — so the page was two pages wearing one
 * route: you could not link anyone to a widget you were configuring, Back went
 * to the dashboard rather than to the list, and a reload dropped everything you
 * had typed. The fix is the shape every other record in here already has: a
 * listing that lists, a create page, and a detail page.
 *
 * The form itself is `WidgetConfigSections`, shared verbatim with
 * `/widgets/:id` — see that file for why the crew picker is the one field that
 * differs.
 *
 * **Two columns, like the page it becomes.** The rail is the detail page's
 * rail carrying `WidgetRailEmpty`: same widgets, same order, same labels. The
 * preview is live from the first keystroke, because it renders the form rather
 * than measuring a record; the snippet and the history are empty states,
 * because those genuinely need an id the server has not issued yet.
 *
 * No `StickyActionBar`: the bar notices unsaved changes against a saved record,
 * and nothing here has been saved. The primary lives in the sticky hero, on
 * screen before you have typed anything, exactly as on the detail page.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { MessageCircle } from 'lucide-react';
import { useEffect, useMemo, useState } from 'react';
import { useNavigate } from 'react-router';

import {
  Button,
  DETAIL_COLUMN,
  DETAIL_GRID,
  DETAIL_PAGE_FRAME,
  DETAIL_PAGE_WRAPPER,
  DETAIL_RAIL_SCROLLING,
  EmptyState,
  Notice,
  PageHeader,
  useToast,
} from '../../components/ui';
import { useLeaveGuard, usePageHeader } from '../../layouts/AppShell';
import { listFlows } from '../../lib/api/flows';
import { createWidget, type Widget } from '../../lib/api/widgets';
import {
  WidgetConfigSections,
  toWidgetForm,
  widgetFormErrors,
  widgetFormToBody,
  type WidgetFormState,
} from './WidgetConfigSections';
import { WidgetRailEmpty } from './WidgetRail';

export function WidgetNewPage() {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const { toast } = useToast();

  const [form, setForm] = useState<WidgetFormState>(() => toWidgetForm(null));
  const set = <K extends keyof WidgetFormState>(key: K, value: WidgetFormState[K]) =>
    setForm((prev) => ({ ...prev, [key]: value }));

  const flows = useQuery({ queryKey: ['flows'], queryFn: () => listFlows() });
  const crewFlows = useMemo(
    () => (flows.data?.items ?? []).filter((flow) => flow.flow_type === 'crew'),
    [flows.data?.items],
  );

  const errors = widgetFormErrors(form);
  const invalid = errors.name !== null || errors.rate !== null || form.flow_id === '';

  const create = useMutation({
    mutationFn: () => createWidget({ flow_id: form.flow_id, ...widgetFormToBody(form) }),
    onSuccess: (widget: Widget) => {
      void queryClient.invalidateQueries({ queryKey: ['widgets'] });
      toast(`Created “${widget.name}”.`, 'success');
      /* `replace`, so Back from the detail page returns to the listing rather
         than to a create form for a widget that now exists. */
      navigate(`/widgets/${widget.id}`, { replace: true });
    },
    onError: () => toast('Could not create this widget.', 'error'),
  });

  /* Typed-but-unsaved work is still work. `isSuccess` gates both guards off
     once the POST lands, or navigating away on success would prompt about the
     very form we just saved. */
  const dirty = !create.isSuccess && (form.name.trim() !== '' || form.flow_id !== '');
  useEffect(() => {
    if (!dirty) return;
    const warn = (event: BeforeUnloadEvent) => event.preventDefault();
    window.addEventListener('beforeunload', warn);
    return () => window.removeEventListener('beforeunload', warn);
  }, [dirty]);

  usePageHeader({ title: 'New Widget', icon: MessageCircle, back: '/widgets' });

  /* Named rather than inline: the hero's back control is a plain `<Link>`,
     which the leave-guard context never sees, so it takes the same function
     through `PageHeader`'s `back.onClick`. */
  const guardLeave = dirty
    ? (event: React.MouseEvent) => {
        if (!window.confirm('Discard this widget?')) event.preventDefault();
      }
    : null;
  useLeaveGuard(guardLeave);

  const noCrewFlows = !flows.isLoading && !flows.isError && crewFlows.length === 0;

  return (
    <div className={DETAIL_PAGE_FRAME}>
      <div className={DETAIL_PAGE_WRAPPER}>
        <PageHeader
          sticky
          back={{ to: '/widgets', label: 'Widgets', onClick: guardLeave ?? undefined }}
          title="New widget"
          lede="A crew, a colour, and the sites allowed to embed it."
          docs="user-guide/workspace/widget"
          actions={
            /* Disabled while incomplete rather than absent, same as the detail
               page's Save: a primary that materialises once you type is a
               primary you cannot find before you type. */
            <Button disabled={invalid || create.isPending} onClick={() => create.mutate()}>
              {create.isPending ? 'Creating…' : 'Create widget'}
            </Button>
          }
        />

        <div className={DETAIL_GRID}>
          <div className={DETAIL_COLUMN}>
            {/* A partial failure names what broke, at the top of the column —
                never a silent degradation to an empty picker. */}
            {flows.isError && (
              <Notice tone="warn" title="Couldn't load your workflows">
                The crew picker below is empty because the workflow list didn&apos;t load, not
                because you have no crews.
              </Notice>
            )}

            {noCrewFlows ? (
              <EmptyState
                icon={MessageCircle}
                title="You need a crew workflow first"
                detail="A chat widget runs on a crew. Build one, then come back and embed it."
                action={
                  <Button variant="secondary" onClick={() => navigate('/flows')}>
                    Go to workflows
                  </Button>
                }
              />
            ) : (
              <WidgetConfigSections
                form={form}
                set={set}
                crewFlows={crewFlows}
                widget={null}
                errors={errors}
              />
            )}

            {create.isError && (
              <p className="text-sm text-danger-ink">
                {create.error instanceof Error ? create.error.message : 'Something went wrong.'}
              </p>
            )}
          </div>

          <div className={DETAIL_RAIL_SCROLLING}>
            <WidgetRailEmpty form={form} />
          </div>
        </div>
      </div>
    </div>
  );
}

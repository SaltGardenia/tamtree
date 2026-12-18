/**
 * /agents/new — the agent form, before the agent exists.
 *
 * The listing's primary used to toggle a two-field box under the header (name
 * and instructions) which created the record and bounced you to
 * `/agents/:id` to do the actual configuring. That is two forms for one job:
 * the fields you were given were never the fields you needed, and the ones you
 * needed only appeared after a record had already been written. This page is
 * the same form the detail page renders — `AgentConfigSections` — with nothing
 * saved yet.
 *
 * **It shares that component rather than resembling it.** `AgentConfigSections`
 * already takes `agent` optionally: the prop only supplies the summaries
 * that *name* attached rows, and a record with no attachments has none to name.
 * So the create page passes no `agent` and every section — tools, skills,
 * knowledge, voice and rules — works unchanged. A second "create" form would
 * have started identical and drifted by the first field either side added.
 *
 * **Two columns, like the page it becomes.** This used to render a single
 * `max-w-[760px]` column on the grounds that insights, usage and version
 * history are measurements of runs that have not happened. What that produced
 * was a 760px form sitting against ~520px of blank wrapper — a page that reads
 * as failed-to-load, and a layout that jumps the moment you press Create. So
 * the grid is the detail page's grid and the rail is the detail page's rail,
 * carrying `AgentInsightsRailEmpty`: same widgets, same order, same labels,
 * every body an empty state rather than a fabricated zero.
 *
 * There is no `StickyActionBar` either: the bar's job is to notice unsaved
 * changes against a saved record, and nothing here has been saved. The primary
 * lives in the sticky hero, where it is on screen before you have typed
 * anything, exactly as on the detail page.
 */

import { useMutation, useQueryClient } from '@tanstack/react-query';
import { Bot } from 'lucide-react';
import { useEffect, useState } from 'react';
import { useNavigate } from 'react-router';

import { AgentConfigSections } from '../../components/attachments/AgentConfigSections';
import { emptyAgentForm, formToCreate } from '../../components/attachments/agent-form';
import { useAgentFormState } from '../../components/attachments/useAgentEditor';
import { useAttachmentCatalogs } from '../../components/attachments/useAttachmentCatalogs';
import { AgentInsightsRailEmpty } from './AgentInsightsRail';
import { Button, DETAIL_COLUMN, DETAIL_GRID, DETAIL_PAGE_FRAME, DETAIL_PAGE_WRAPPER, DETAIL_RAIL_SCROLLING, PageHeader, useToast } from '../../components/ui';
import { useLeaveGuard, usePageHeader } from '../../layouts/AppShell';
import { type Agent, createAgent } from '../../lib/api/agents';

export function AgentNewPage() {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const { toast } = useToast();
  const [initialForm] = useState(emptyAgentForm);
  const { form, picked, set, toggle, attach } = useAgentFormState(initialForm);
  const catalogs = useAttachmentCatalogs();
  // `useAgentFormState` types `form` nullable for the detail page, which has no
  // form until its agent loads. Seeded from `emptyAgentForm`, this one never is.
  const draft = form ?? initialForm;
  const name = draft.name.trim();
  /* The rail's one knowable stat before the record exists: the profile the form
     has selected, resolved for the same `ModelChip` the detail page shows. */
  const modelProfile = catalogs.models.data?.items.find((p) => p.id === draft.model_profile_id);

  const create = useMutation({
    mutationFn: () => {
      const body = formToCreate(draft, name);
      /* Blank instructions are **omitted**, not sent as `''`. The server fills
         in `_DEFAULT_INSTRUCTIONS` only for an absent field, so posting the
         empty string writes an agent with no system prompt at all — which is
         what the old inline form's `|| undefined` was guarding against. */
      if (!body.instructions?.trim()) delete body.instructions;
      return createAgent(body);
    },
    onSuccess: (agent: Agent) => {
      void queryClient.invalidateQueries({ queryKey: ['agents'] });
      toast(`Created “${agent.name}”.`, 'success');
      // `replace`, so Back from the detail page returns to the listing rather
      // than to a create form for an agent that now exists.
      navigate(`/agents/${agent.id}`, { replace: true });
    },
    onError: () => toast('Could not create this agent.', 'error'),
  });

  /* Typed-but-unsaved work is still work. `created` gates both guards off once
     the POST lands, or navigating away on success would prompt about the very
     form we just saved. */
  const dirty = !create.isSuccess && (name !== '' || draft.instructions.trim() !== '');
  useEffect(() => {
    if (!dirty) return;
    const warn = (event: BeforeUnloadEvent) => event.preventDefault();
    window.addEventListener('beforeunload', warn);
    return () => window.removeEventListener('beforeunload', warn);
  }, [dirty]);

  usePageHeader({ title: 'New Agent', icon: Bot, back: '/agents' });
  // Named rather than inline: the hero's own back control is a plain
  // `<Link>`, which the leave-guard context never sees, so it takes the
  // same function through `PageHeader`'s `back.onClick`.
  const guardLeave = dirty
    ? (event: React.MouseEvent) => {
        if (!window.confirm('Discard this agent?')) event.preventDefault();
      }
    : null;

  useLeaveGuard(guardLeave);

  return (
    <div className={DETAIL_PAGE_FRAME}>
      <div className={DETAIL_PAGE_WRAPPER}>
        <PageHeader
          back={{ to: '/agents', label: 'Agents', onClick: guardLeave ?? undefined }}
          sticky
          title="New agent"
          lede="A job description, a model, and the tools it may use."
          docs="user-guide/agents-and-ai/agents"
          actions={
            /* `disabled` while nameless rather than absent, same as the detail
               page's Save: a primary that materialises once you type is a
               primary you cannot find before you type. */
            <Button
              disabled={name === '' || create.isPending}
              onClick={() => create.mutate()}
            >
              {create.isPending ? 'Creating…' : 'Create agent'}
            </Button>
          }
        />

        <div className={DETAIL_GRID}>
          <div className={DETAIL_COLUMN}>
            <AgentConfigSections
              form={draft}
              set={set}
              toggle={toggle}
              attach={attach}
              picked={picked}
              catalogs={catalogs}
              variant="page"
            />
            {create.isError && (
              <p className="text-sm text-danger-ink">
                {create.error instanceof Error ? create.error.message : 'Something went wrong.'}
              </p>
            )}
          </div>

          <div className={DETAIL_RAIL_SCROLLING}>
            <AgentInsightsRailEmpty modelName={modelProfile?.name} provider={modelProfile?.provider} />
          </div>
        </div>
      </div>
    </div>
  );
}

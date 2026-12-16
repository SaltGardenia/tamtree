/**
 * /personas/new — the persona form, before the persona exists.
 *
 * The listing's primary used to toggle a bordered box above the table, which
 * put an eight-row textarea and the table it was about on one scroll, and gave
 * a form whose only heading was the page's. It is the same form here —
 * `PersonaFields`, shared with `/personas/:id` and `NewPersonaDrawer` — with
 * nothing saved yet.
 *
 * Two columns, like the page it becomes: same `DETAIL_GRID`, same rail
 * component, both widgets in the empty state `/personas/:id` will fill in a
 * second later. A 760px form against ~520px of blank wrapper reads as a page
 * that failed to load, and the column count would otherwise change under you
 * the moment you press Create.
 *
 * No `StickyActionBar` — nothing is saved to be dirty against, so the primary
 * lives in the sticky hero where it is on screen before you have typed.
 */

import { useMutation, useQueryClient } from '@tanstack/react-query';
import { Theater } from 'lucide-react';
import { useEffect, useState } from 'react';
import { useNavigate } from 'react-router';

import {
  Button,
  DETAIL_COLUMN,
  DETAIL_GRID,
  DETAIL_PAGE_FRAME,
  DETAIL_PAGE_WRAPPER,
  DETAIL_RAIL_SCROLLING,
  PageHeader,
  Section,
  useToast,
} from '../../components/ui';
import {
  EMPTY_PERSONA_FORM,
  PersonaFields,
  personaFormCanSave,
} from '../../components/create/PersonaFields';
import { useLeaveGuard, usePageHeader } from '../../layouts/AppShell';
import { createPersona, type Persona } from '../../lib/api/personas';
import { PersonaRailEmpty } from './PersonaRail';

const FORM_ID = 'persona-new-form';

export function PersonaNewPage() {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const { toast } = useToast();
  const [form, setForm] = useState(EMPTY_PERSONA_FORM);

  const create = useMutation({
    mutationFn: () =>
      createPersona({ name: form.name.trim(), content_md: form.contentMd.trim() }),
    onSuccess: (persona: Persona) => {
      void queryClient.invalidateQueries({ queryKey: ['personas'] });
      toast(`Created “${persona.name}”.`, 'success');
      // `replace`, so Back from the detail page returns to the listing rather
      // than to a create form for a persona that now exists.
      navigate(`/personas/${persona.id}`, { replace: true });
    },
    onError: () => toast('Could not create this persona.', 'error'),
  });

  /* Typed-but-unsaved work is still work. `create.isSuccess` gates both guards
     off once the POST lands, or navigating away on success would prompt about
     the very form we just saved. */
  const dirty =
    !create.isSuccess && (form.name.trim() !== '' || form.contentMd.trim() !== '');
  useEffect(() => {
    if (!dirty) return;
    const warn = (event: BeforeUnloadEvent) => event.preventDefault();
    window.addEventListener('beforeunload', warn);
    return () => window.removeEventListener('beforeunload', warn);
  }, [dirty]);

  usePageHeader({ title: 'New Persona', icon: Theater, back: '/personas' });
  // Named rather than inline: the hero's own back control is a plain `<Link>`,
  // which the leave-guard context never sees, so it takes the same function
  // through `PageHeader`'s `back.onClick`.
  const guardLeave = dirty
    ? (event: React.MouseEvent) => {
        if (!window.confirm('Discard this persona?')) event.preventDefault();
      }
    : null;
  useLeaveGuard(guardLeave);

  return (
    <div className={DETAIL_PAGE_FRAME}>
      <div className={DETAIL_PAGE_WRAPPER}>
        <PageHeader
          sticky
          back={{ to: '/personas', label: 'Personas', onClick: guardLeave ?? undefined }}
          title="New persona"
          lede="A voice your agents can speak in — tone, style, and the words to avoid."
          docs="user-guide/agents-and-ai/personas-and-policies"
          actions={
            /* Disabled while incomplete rather than absent, same as the detail
               page's Save: a primary that materialises once you type is a
               primary you cannot find before you type. */
            <Button
              disabled={!personaFormCanSave(form) || create.isPending}
              onClick={() => create.mutate()}
            >
              {create.isPending ? 'Creating…' : 'Create persona'}
            </Button>
          }
        />

        <div className={DETAIL_GRID}>
          <div className={DETAIL_COLUMN}>
            <Section
              density="page"
              icon={Theater}
              title="The voice"
              description="Write it as if briefing a new colleague on how the company sounds. Agents are given this text verbatim."
            >
              <div className="p-5">
                <PersonaFields
                  formId={FORM_ID}
                  form={form}
                  onChange={setForm}
                  onSubmit={() => create.mutate()}
                  error={
                    create.isError
                      ? create.error instanceof Error
                        ? create.error.message
                        : 'Something went wrong.'
                      : null
                  }
                />
              </div>
            </Section>
          </div>

          <div className={DETAIL_RAIL_SCROLLING}>
            <PersonaRailEmpty />
          </div>
        </div>
      </div>
    </div>
  );
}

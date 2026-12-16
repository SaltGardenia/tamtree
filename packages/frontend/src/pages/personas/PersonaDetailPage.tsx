/**
 * /personas/:id — the persona, on its own page.
 *
 * There was no edit at all before this: the listing offered Add and Remove, so
 * fixing a typo in a voice profile meant deleting it and retyping the whole
 * thing — which also lost the version count that is the record's only history.
 * `PATCH /api/personas/{id}` has always existed; nothing in the UI called it.
 *
 * **The record is read out of the list query, not a route of its own.**
 * `/api/personas` has no GET-by-id, and adding one would be a schema change,
 * a snapshot regeneration and a client rebuild for a collection that is
 * workspace-scoped and small. Sharing the `['personas']` key with the listing
 * means arriving from it costs no request at all, and a deep link costs one.
 *
 * The form is `PersonaFields`, the same component `/personas/new` and
 * `NewPersonaDrawer` render — so the three cannot drift.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { MoreHorizontal, Theater, Trash2 } from 'lucide-react';
import { useEffect, useMemo, useState } from 'react';
import { useNavigate, useParams } from 'react-router';

import {
  Button,
  ConfirmDialog,
  DETAIL_COLUMN,
  DETAIL_GRID,
  DETAIL_PAGE_FRAME_STICKY,
  DETAIL_PAGE_WRAPPER,
  DETAIL_RAIL_SCROLLING,
  EmptyState,
  IdentityTile,
  Menu,
  MenuContent,
  MenuItem,
  MenuTrigger,
  MetaBar,
  PageHeader,
  Section,
  Skeleton,
  StickyActionBar,
  Timestamp,
  Tooltip,
  useToast,
} from '../../components/ui';
import {
  PersonaFields,
  personaFormCanSave,
  type PersonaFormState,
} from '../../components/create/PersonaFields';
import { useLeaveGuard, usePageHeader } from '../../layouts/AppShell';
import { listAgents } from '../../lib/api/agents';
import { deletePersona, listPersonas, updatePersona, type Persona } from '../../lib/api/personas';
import { PersonaRail } from './PersonaRail';

const FORM_ID = 'persona-detail-form';

const formOf = (persona: Persona): PersonaFormState => ({
  name: persona.name,
  contentMd: persona.content_md,
});

export function PersonaDetailPage() {
  const { id = '' } = useParams();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const { toast } = useToast();

  const personas = useQuery({ queryKey: ['personas'], queryFn: listPersonas });
  /* The rail's "Spoken by" widget. Enabled unconditionally rather than lazily:
     it is the one thing on this page you cannot work out from the form, and a
     widget that only fills in after you scroll to it is a widget people stop
     believing. */
  const agents = useQuery({ queryKey: ['agents'], queryFn: listAgents });

  const persona = useMemo(
    () => personas.data?.items.find((item) => item.id === id) ?? null,
    [personas.data, id],
  );

  const [form, setForm] = useState<PersonaFormState | null>(null);
  /* Seeded during render, not in an effect. An effect leaves one render where
     the record has arrived and the form has not, which the not-found branch
     below reads as "deleted" and paints for a frame. Re-seeding is keyed on the
     id so a background refetch cannot throw away what has been typed since. */
  const [seededId, setSeededId] = useState<string | null>(null);
  if (persona && seededId !== persona.id) {
    setSeededId(persona.id);
    setForm(formOf(persona));
  }

  const [confirmingDelete, setConfirmingDelete] = useState(false);

  const invalidate = () => void queryClient.invalidateQueries({ queryKey: ['personas'] });

  const save = useMutation({
    mutationFn: () => {
      if (!persona || !form) throw new Error('Nothing to save.');
      return updatePersona(persona.id, {
        name: form.name.trim(),
        content_md: form.contentMd.trim(),
      });
    },
    onSuccess: (updated) => {
      setForm(formOf(updated));
      invalidate();
      toast('Saved.', 'success');
    },
    onError: () => toast('Could not save this persona.', 'error'),
  });

  const remove = useMutation({
    mutationFn: () => deletePersona(id),
    onSuccess: () => {
      invalidate();
      toast('Persona deleted.', 'success');
      navigate('/personas', { replace: true });
    },
    onError: () => toast('Could not delete this persona.', 'error'),
  });

  /* Both sides are trimmed. The form's values are trimmed on save, so a stored
     record whose markdown ends in a newline — which every YAML-imported persona
     does, `content_md: |` keeps one — was "different from the form" the instant
     the page loaded, and leaving asked to discard changes nobody had made.
     Dirty means "saving would change something the user typed", not "the stored
     bytes and the textarea differ by whitespace". */
  const dirty =
    persona !== null &&
    form !== null &&
    (form.name.trim() !== persona.name.trim() ||
      form.contentMd.trim() !== persona.content_md.trim());

  useEffect(() => {
    if (!dirty) return;
    const warn = (event: BeforeUnloadEvent) => event.preventDefault();
    window.addEventListener('beforeunload', warn);
    return () => window.removeEventListener('beforeunload', warn);
  }, [dirty]);

  usePageHeader({ title: 'Persona', icon: Theater, back: '/personas' });
  const guardLeave = dirty
    ? (event: React.MouseEvent) => {
        if (!window.confirm('Discard your changes?')) event.preventDefault();
      }
    : null;
  useLeaveGuard(guardLeave);

  if (personas.isLoading) return <PersonaDetailSkeleton />;

  if (personas.isError) {
    return (
      <div className="p-8">
        <p className="text-sm text-danger-ink">Couldn’t load this persona.</p>
        <Button className="mt-3" variant="ghost" onClick={() => void personas.refetch()}>
          Retry
        </Button>
      </div>
    );
  }

  if (!persona || !form) {
    return (
      <div className={DETAIL_PAGE_FRAME_STICKY}>
        <div className={DETAIL_PAGE_WRAPPER}>
          <EmptyState
            title="This persona no longer exists."
            detail="It may have been deleted from another tab."
            action={
              <Button className="mt-4" variant="secondary" onClick={() => navigate('/personas')}>
                Back to personas
              </Button>
            }
          />
        </div>
      </div>
    );
  }

  return (
    <div className={DETAIL_PAGE_FRAME_STICKY}>
      <div className={DETAIL_PAGE_WRAPPER}>
        <PageHeader
          sticky
          back={{ to: '/personas', label: 'Personas', onClick: guardLeave ?? undefined }}
          eyebrow={
            <MetaBar
              items={[
                `v${persona.version}`,
                <span key="updated">
                  Updated <Timestamp iso={persona.updated_at} />
                </span>,
              ]}
            />
          }
          title={
            <span className="flex items-center gap-3">
              <IdentityTile id={persona.id} label={persona.name} />
              {persona.name}
            </span>
          }
          actions={
            <>
              <Menu>
                <Tooltip content={`More actions for ${persona.name}`}>
                  <MenuTrigger asChild>
                    <Button
                      variant="icon"
                      aria-label={`More actions for ${persona.name}`}
                      icon={<MoreHorizontal size={15} aria-hidden />}
                    />
                  </MenuTrigger>
                </Tooltip>
                <MenuContent align="end">
                  <MenuItem
                    danger
                    icon={<Trash2 className="h-4 w-4" aria-hidden />}
                    onSelect={() => setConfirmingDelete(true)}
                  >
                    Delete persona
                  </MenuItem>
                </MenuContent>
              </Menu>
              <Button
                disabled={!dirty || !personaFormCanSave(form) || save.isPending}
                onClick={() => save.mutate()}
              >
                {save.isPending ? 'Saving…' : 'Save changes'}
              </Button>
            </>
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
                  onSubmit={() => save.mutate()}
                  error={
                    save.isError
                      ? save.error instanceof Error
                        ? save.error.message
                        : 'Something went wrong.'
                      : null
                  }
                />
              </div>
            </Section>
          </div>

          <div className={DETAIL_RAIL_SCROLLING}>
            <PersonaRail
              persona={persona}
              agents={agents.data?.items}
              agentsLoaded={agents.isSuccess}
            />
          </div>
        </div>
      </div>

      <StickyActionBar
        visible={dirty}
        left={
          <span>
            You have unsaved changes.
            {!personaFormCanSave(form) && ' A persona needs both a name and some text.'}
          </span>
        }
        actions={
          <Button variant="ghost" onClick={() => setForm(formOf(persona))}>
            Discard
          </Button>
        }
      />

      <ConfirmDialog
        isOpen={confirmingDelete}
        onClose={() => setConfirmingDelete(false)}
        onConfirm={() => remove.mutate()}
        title={`Delete “${persona.name}”?`}
        description="Agents already speaking in this voice fall back to their own instructions. This cannot be undone."
        confirmLabel="Delete persona"
        danger
        isConfirming={remove.isPending}
      />
    </div>
  );
}

/** The loading state, shaped like the page — same imported constants in both
 *  branches, so the swap to real content cannot reflow. */
function PersonaDetailSkeleton() {
  return (
    <div className={DETAIL_PAGE_FRAME_STICKY}>
      <div className={DETAIL_PAGE_WRAPPER}>
        <Skeleton className="h-9 w-64" />
        <div className={DETAIL_GRID}>
          <div className={DETAIL_COLUMN}>
            <Skeleton className="h-[26rem] w-full" />
          </div>
          <div className={DETAIL_RAIL_SCROLLING}>
            <Skeleton className="h-32 w-full" />
            <Skeleton className="h-24 w-full" />
          </div>
        </div>
      </div>
    </div>
  );
}

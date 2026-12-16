/**
 * /skills/new — the skill form, before the skill exists.
 *
 * This replaces `NewSkillDialog`, a four-step modal: choose blank-or-describe,
 * then a two-field box or a prompt box, then a draft review. The fork came
 * first, which is the part worth losing — you had to declare how you were going
 * to write the thing before you were shown the thing. On a page there is no
 * reason to ask: you land on the form, and generating is an **assist that fills
 * it in**, offered above the fields it writes to. Choosing "blank page" is now
 * just typing.
 *
 * The form itself is `SkillDetailPage`'s "The skill" section — name, the
 * sentence saying when agents should use it, and the body in the shared
 * `InstructionsEditor`. Same three fields, same `ParsedSkill` shape,
 * same `skillContentToSave` on the way out.
 *
 * ** still holds: a draft does not exist.** `/api/skills/generate` writes
 * nothing, and neither does this page until Create — at which point the draft
 * takes the ordinary create path and is parsed, scanned and quarantined-if-need
 * -be exactly like something typed by hand. Generated content is not
 * privileged content.
 *
 * **The round-trip law holds too, and is why `generated` is kept beside the draft.** An
 * untouched generation is saved byte for byte; `skillContentToSave` only
 * composes once a field actually differs. That is the same rule
 * `useSkillEditor` applies to a stored document, reused for one that has no
 * stored version yet.
 *
 * **Two columns, like the page it becomes.** This used to render a single
 * `max-w-[760px]` column, on the grounds that provenance, "in use" and version
 * history are facts about a record that does not exist. What that produced was
 * a form sitting against ~520px of blank wrapper, and a layout that jumps on
 * Create. So the grid is `SkillDetailPage`'s grid and the rail is its rail —
 * same three widgets in the same order, each in the empty state that page will
 * itself show a second later. Provenance is the exception that is already
 * knowable: an untouched generation posts `origin: 'generated'`, which is the
 * "AI-generated" line the detail page reads back.
 *
 * No `StickyActionBar`: nothing is saved to be dirty against.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { FileText, Sparkles, Users } from 'lucide-react';
import { useEffect, useState } from 'react';
import { useNavigate } from 'react-router';

import { InstructionsEditor } from '../components/instructions/InstructionsEditor';
import { SkillRefinePanel } from '../components/skills/SkillRefinePanel';
import { Button, DETAIL_COLUMN, DETAIL_GRID, DETAIL_PAGE_FRAME, DETAIL_PAGE_WRAPPER, DETAIL_RAIL_SCROLLING, Field, Input, Notice, PageHeader, RailEmpty, RailStat, RailWidget, Section, Textarea, useToast } from '../components/ui';
import { useLeaveGuard, usePageHeader } from '../layouts/AppShell';
import { ProfileSelect } from '../components/models/ProfileSelect';
import { listModelProfilesByModality } from '../lib/api/models';
import {
  NAME_MAX_LENGTH,
  parseSkillMarkdown,
  skillContentToSave,
  type ParsedSkill,
} from '../lib/skillmd';
import { createSkill, generateSkill, type Skill } from '../lib/api/skills';

/** The Select value standing for "whatever the workspace already defaults to". */
const WORKSPACE_DEFAULT = '__default__';

const BODY_PLACEHOLDER =
  'Write the procedure the agent should follow — the steps, the rules, the examples.';

const EMPTY_DRAFT: ParsedSkill = { name: '', description: '', body: '' };

function errorMessage(cause: unknown): string {
  return cause instanceof Error ? cause.message : 'Something went wrong.';
}

/** The generated document, split for the form — falling back to "it is all
 *  body" if the strict parser refuses it, so the text is always reachable. */
function parseOrFallback(markdown: string): ParsedSkill {
  try {
    return parseSkillMarkdown(markdown);
  } catch {
    return { name: '', description: '', body: markdown };
  }
}

export function SkillNewPage() {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const { toast } = useToast();

  const [draft, setDraft] = useState<ParsedSkill>(EMPTY_DRAFT);
  const [prompt, setPrompt] = useState('');
  const [profile, setProfile] = useState(WORKSPACE_DEFAULT);
  const [refining, setRefining] = useState(false);
  /** What the generator returned, byte for byte — '' while hand-written. */
  const [generated, setGenerated] = useState('');
  /** Bumped per generation so `InstructionsEditor` re-makes its raw/WYSIWYG
   *  judgement on a genuinely new document rather than inheriting the last
   *  one's mode. Hand-wrapped prose must open as markdown, not be silently
   *  reformatted on first sight. */
  const [nonce, setNonce] = useState(0);

  const set = <K extends keyof ParsedSkill>(key: K, value: ParsedSkill[K]) =>
    setDraft((current) => ({ ...current, [key]: value }));

  const models = useQuery({
    queryKey: ['model-profiles', 'chat'],
    queryFn: () => listModelProfilesByModality('chat'),
  });

  const generate = useMutation({
    mutationFn: () =>
      generateSkill({
        prompt: prompt.trim(),
        ...(profile === WORKSPACE_DEFAULT ? {} : { model_profile: profile }),
      }),
    onSuccess: (result) => {
      setGenerated(result.skill_markdown);
      setDraft(parseOrFallback(result.skill_markdown));
      setNonce((value) => value + 1);
    },
  });

  /** What Create would send right now — the generator's bytes when nothing has
   *  been edited, the composed draft when something has. Also what a
   *  refine turn revises, so the model sees the user's unsaved words. */
  const content = skillContentToSave(generated, draft);

  const create = useMutation({
    mutationFn: () =>
      createSkill({ content_md: content, origin: generated === '' ? 'inline' : 'generated' }),
    onSuccess: (skill: Skill) => {
      void queryClient.invalidateQueries({ queryKey: ['skills'] });
      toast(`Created “${skill.name}” — it's being safety-checked now.`, 'success');
      // `replace`, so Back from the detail page returns to the listing rather
      // than to a create form for a skill that now exists.
      navigate(`/skills/${skill.id}`, { replace: true });
    },
  });

  const named = draft.name.trim() !== '';
  /* Typed-but-uncreated work is still work — including a generation the user
     has not saved. `create.isSuccess` gates both guards off once the POST
     lands, or navigating away on success would prompt about what we just made. */
  const dirty =
    !create.isSuccess && (named || draft.description.trim() !== '' || draft.body.trim() !== '');

  useEffect(() => {
    if (!dirty) return;
    const warn = (event: BeforeUnloadEvent) => event.preventDefault();
    window.addEventListener('beforeunload', warn);
    return () => window.removeEventListener('beforeunload', warn);
  }, [dirty]);

  usePageHeader({ title: 'New Skill', icon: Sparkles, back: '/skills' });
  // Named rather than inline: the hero's own back control is a plain `<Link>`,
  // which the leave-guard context never sees, so it takes the same function
  // through `PageHeader`'s `back.onClick`.
  const guardLeave = dirty
    ? (event: React.MouseEvent) => {
        if (!window.confirm('Discard this skill?')) event.preventDefault();
      }
    : null;

  useLeaveGuard(guardLeave);

  return (
    <div className={DETAIL_PAGE_FRAME}>
      <div className={DETAIL_PAGE_WRAPPER}>
        <PageHeader
          back={{ to: '/skills', label: 'Skills', onClick: guardLeave ?? undefined }}
          sticky
          title="New skill"
          lede="A reusable procedure your agents can attach — what, and when."
          docs="user-guide/agents-and-ai/skills"
          actions={
            <>
              {generated !== '' && (
                <Button
                  variant="ghost"
                  onClick={() => setRefining(true)}
                  icon={<Sparkles className="h-4 w-4" aria-hidden />}
                >
                  Refine with AI
                </Button>
              )}
              {/* `disabled` while nameless rather than absent — a primary that
                  materialises once you type is one you cannot find before you
                  type. */}
              <Button disabled={!named || create.isPending} onClick={() => create.mutate()}>
                {create.isPending ? 'Creating…' : 'Create skill'}
              </Button>
            </>
          }
        />

        <div className={DETAIL_GRID}>
          <div className={DETAIL_COLUMN}>
            {/* Above the fields because it writes to them — the reading order is
                the order you would act in, and skipping it is how you write one
                by hand. */}
            <Section
              density="page"
              icon={Sparkles}
              title="Start from a description"
              description="Optional. Say what the skill should teach and a model writes the first draft into the fields below — then edit it like anything else."
            >
              <div className="flex flex-col gap-4 p-5">
                <Field
                  htmlFor="skill-prompt"
                  label="What should this skill teach your agents?"
                >
                  {(field) => (
                    <Textarea
                      {...field}
                      rows={4}
                      value={prompt}
                      onChange={(event) => setPrompt(event.target.value)}
                      placeholder="A line or two — e.g. “How to answer a refund request for our EU store, including the 14-day window and what to do when it has passed.”"
                    />
                  )}
                </Field>
                <Field htmlFor="skill-model" label="Model">
                  {() => (
                    /* No collections: the name goes to the generator as
                       `resolve_route(profile_name=)`, which pins one profile and
                       never routes — a slug would resolve nothing and 422. */
                    <ProfileSelect
                      id="skill-model"
                      value={profile === WORKSPACE_DEFAULT ? '' : profile}
                      onChange={(value) => setProfile(value === '' ? WORKSPACE_DEFAULT : value)}
                      profiles={models.data?.items}
                      modality="chat"
                      empty={{ label: 'Workspace default', isWorkspaceDefault: true }}
                      ariaLabel="Model for the draft"
                    />
                  )}
                </Field>
                {generate.isError && (
                  <Notice
                    tone="error"
                    title="The draft didn’t come back"
                    actions={
                      <Button size="sm" variant="ghost" onClick={() => generate.mutate()}>
                        Retry
                      </Button>
                    }
                  >
                    {errorMessage(generate.error)}
                  </Notice>
                )}
                <div className="flex justify-end">
                  <Button
                    variant="secondary"
                    disabled={prompt.trim() === ''}
                    loading={generate.isPending}
                    onClick={() => generate.mutate()}
                  >
                    {generated === '' ? 'Generate draft' : 'Regenerate'}
                  </Button>
                </div>
              </div>
            </Section>

            {generated !== '' && (
              <Notice tone="warn" title="AI-generated draft — review it, then create">
                Nothing has been created yet. Read it, change anything you like, then “Create
                skill” to save it and run the safety check.
              </Notice>
            )}

            <Section
              density="page"
              icon={FileText}
              title="The skill"
              description="A name, a sentence telling agents when to use it, and the instructions themselves."
              footnote="Creating publishes version 1 and runs the safety check — every version is scanned for leaked passwords, hidden instructions and prompt tricks before any agent can attach it."
            >
              <div className="flex flex-col gap-4 p-5">
                <Field htmlFor="skill-name" label="Name">
                  {(field) => (
                    <Input
                      {...field}
                      maxLength={NAME_MAX_LENGTH}
                      placeholder="e.g. refund-policy"
                      value={draft.name}
                      onChange={(event) => set('name', event.target.value)}
                    />
                  )}
                </Field>
                <Field htmlFor="skill-description" label="When should agents use this?">
                  {(field) => (
                    <Input
                      {...field}
                      placeholder="e.g. When a customer asks for a refund or a return"
                      value={draft.description}
                      onChange={(event) => set('description', event.target.value)}
                    />
                  )}
                </Field>
                <InstructionsEditor
                  key={nonce}
                  label="Instructions"
                  placeholder={BODY_PLACEHOLDER}
                  minRows={14}
                  value={draft.body}
                  onChange={(markdown) => set('body', markdown)}
                />
              </div>
            </Section>

            {create.isError && (
              <p className="text-sm text-danger-ink">{errorMessage(create.error)}</p>
            )}
          </div>

          <div className={DETAIL_RAIL_SCROLLING}>
            {/* `SkillDetailPage`'s rail, in the state it will be in a second
                after Create: same three widgets, same order, same labels. */}
            <RailWidget icon={FileText} label="Where it came from">
              {generated === '' ? (
                <RailEmpty>Written here</RailEmpty>
              ) : (
                <RailStat label="Source" value="AI-generated" />
              )}
            </RailWidget>
            <RailWidget icon={Users} label="In use">
              <RailEmpty>No published agent has attached this skill yet</RailEmpty>
            </RailWidget>
            <RailWidget label="Version history">
              <RailEmpty>Creating this skill publishes version 1</RailEmpty>
            </RailWidget>
          </div>
        </div>
      </div>

      <SkillRefinePanel
        isOpen={refining}
        onClose={() => setRefining(false)}
        currentMarkdown={content}
        onApply={(markdown) => {
          setGenerated(markdown);
          setDraft(parseOrFallback(markdown));
          setNonce((value) => value + 1);
        }}
        resetKey={`new-${nonce}`}
        skillName={draft.name || undefined}
      />
    </div>
  );
}

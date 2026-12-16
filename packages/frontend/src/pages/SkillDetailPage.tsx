/**
 * /skills/:id — read, edit and re-check one SKILL.md.
 *
 * Replaces the read-only viewer this route used to be: skills had no edit
 * affordance at all, which is why `updateSkill` existed in `lib/api/skills.ts`
 * and was never called from anywhere. Laid out on the shared detail
 * primitives (the `detail-page` benchmark, which named this page in its
 * retrofit backlog): `PageHeader` hero, a two-column grid of editor sections
 * and a read-only rail, and a plain `StickyActionBar` that only appears when
 * there is something to save.
 *
 * The body is edited with the **shared** `InstructionsEditor` — TipTap plus a
 * raw-markdown escape hatch — rather than a second WYSIWYG of its own
 * (reuse whatever the agent-interface work landed). Its round-trip guard
 * is the same round-trip law as the body, and `useSkillEditor` carries the rest:
 * with nothing edited, Save sends the stored document back byte-identically,
 * frontmatter and all.
 *
 * Saving publishes a new version and re-runs the safety check. The button used
 * to say so — "Save & re-check" — which argues against: a save button
 * says "Save changes" and nothing else, because a name that describes the
 * machinery makes the user responsible for understanding it. The re-check is a
 * fact about what saving does, so it belongs where the facts are: the editor
 * section's footnote. Agents keep the version they pinned until someone
 * re-attaches, so editing here can never change a live agent's behaviour —
 * which that footnote already said in words, and still does.
 */

import { useMutation, useQueryClient } from '@tanstack/react-query';
import { FileText, GitBranch, MoreHorizontal, RefreshCw, ShieldCheck, Sparkles, Trash2, Users } from 'lucide-react';
import { useEffect, useState } from 'react';
import { Link, useNavigate, useParams } from 'react-router';

import { SkillRefinePanel } from '../components/skills/SkillRefinePanel';
import { SkillSafetyReport } from '../components/skills/SkillSafetyReport';
import { UpdateAvailableChip } from '../components/skills/SkillStatusBadge';
import { SkillUpdateReview } from '../components/skills/SkillUpdateReview';
import { SkillVersionHistoryWidget } from '../components/skills/SkillVersionHistory';
import { useSkillEditor } from '../components/skills/useSkillEditor';
import { InstructionsEditor } from '../components/instructions/InstructionsEditor';
import { Button, ConfirmDialog, DETAIL_COLUMN, DETAIL_GRID, DETAIL_PAGE_FRAME_STICKY, DETAIL_PAGE_WRAPPER, DETAIL_RAIL_SCROLLING, IdentityTile, Input, Label, Menu, MenuContent, MenuItem, MenuTrigger, MetaBar, Notice, PageHeader, RailEmpty, RailStat, RailWidget, Section, Skeleton, StatusDot, StickyActionBar, Tooltip, useToast, Timestamp } from '../components/ui';
import { useLeaveGuard, usePageHeader } from '../layouts/AppShell';
import { ApiError } from '../lib/api/api';
import { useRecordOpen } from '../lib/api/search';
import {
  attachmentLabel,
  hasUpdateAvailable,
  provenanceLabel,
  repoLabel,
  skillStatus,
} from '../lib/skills/skill-card';
import { checkSkillUpstream, deleteSkill, type Skill } from '../lib/api/skills';
import { NAME_MAX_LENGTH } from '../lib/skillmd';


const BODY_PLACEHOLDER =
  'Write the procedure the agent should follow — the steps, the rules, the examples. Plain words beat clever prompting.';

/** The hero's status dot tone. `pending` is not a problem, but it is not
 *  "fine" either — nothing can attach the skill yet. */
const DOT_TONE = { clean: 'good', pending: 'warn', quarantined: 'danger' } as const;

export function SkillDetailPage() {
  const { id = '' } = useParams<{ id: string }>();
  useRecordOpen('skill', id || undefined);
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const { toast } = useToast();
  const { skill, draft, content, set, replace, dirty, discard, save, restore, skillsQuery } =
    useSkillEditor(id);
  const [confirmingDelete, setConfirmingDelete] = useState(false);
  const [refining, setRefining] = useState(false);
  const [reviewingUpdate, setReviewingUpdate] = useState(false);

  usePageHeader({ title: skill?.name || 'Skill Details', icon: Sparkles, back: '/skills' });
  // Named rather than inline: the hero's own back control is a plain
  // `<Link>`, which the leave-guard context never sees, so it takes the
  // same function through `PageHeader`'s `back.onClick`.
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

  const remove = useMutation({
    mutationFn: () => deleteSkill(id),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ['skills'] });
      toast('Skill deleted.', 'success');
      navigate('/skills');
    },
  });

  /** The button, not the page load: `force` skips the 24h throttle because the
   *  user just asked. Still one `git ls-remote` and no clone. */
  const recheck = useMutation({
    mutationFn: () => checkSkillUpstream(id, true),
    onSuccess: (result) => {
      void queryClient.invalidateQueries({ queryKey: ['skills'] });
      toast(
        result.state === 'update_available'
          ? 'A newer version is available from the repository.'
          : result.state === 'current'
            ? 'Your copy matches the repository.'
            : 'Couldn’t compare — this copy has no recorded commit.',
        result.state === 'update_available' ? 'info' : 'success',
      );
    },
    onError: (cause: unknown) =>
      toast(cause instanceof Error ? cause.message : 'Could not check the repository.', 'error'),
  });

  if (skillsQuery.isError) {
    return (
      <div className="p-8">
        <p className="text-sm text-danger-ink">Couldn’t load this skill.</p>
        <Button variant="ghost" className="mt-3" onClick={() => void skillsQuery.refetch()}>
          Retry
        </Button>
      </div>
    );
  }
  if (skillsQuery.isLoading) return <SkillDetailPageSkeleton />;
  if (!skill) {
    return (
      <div className="p-8">
        <p className="text-sm text-ink-3">This skill doesn’t exist, or it was removed.</p>
        <Button variant="ghost" className="mt-3" onClick={() => navigate('/skills')}>
          Back to skills
        </Button>
      </div>
    );
  }

  const status = skillStatus(skill.scan_status);
  const provenance = provenanceLabel(skill.source);
  /** "Edit & re-check" on a blocked report: scroll the editor into view and put
   *  the caret in it. The way *through* a block, never around it. */
  const focusEditor = () => {
    document.getElementById('skill-content')?.scrollIntoView({ block: 'start' });
    document.getElementById('skill-name')?.focus();
  };
  const deleteError =
    remove.error instanceof ApiError && remove.error.code === 'skill_attached'
      ? `${remove.error.message}. Open each agent and remove this skill from its Skills section first.`
      : remove.isError
        ? 'Could not delete this skill. Try again.'
        : null;

  return (
    <div className={DETAIL_PAGE_FRAME_STICKY}>
      <div className={DETAIL_PAGE_WRAPPER}>
        <PageHeader
          back={{ to: '/skills', label: 'Skills', onClick: guardLeave ?? undefined }}
          sticky
          eyebrow={
            <MetaBar
              items={[
                <StatusDot key="status" tone={DOT_TONE[skill.scan_status]} label={status.label} />,
                `v${skill.version}`,
                attachmentLabel(skill.attached_agents),
                provenance,
                hasUpdateAvailable(skill) ? <UpdateAvailableChip key="update" /> : null,
              ]}
            />
          }
          title={
            <span className="flex items-center gap-3">
              <IdentityTile id={skill.id} label={draft.name || skill.name} />
              {draft.name || skill.name}
            </span>
          }
          lede={
            draft.description || (
              <span className="text-ink-3 italic">
                No description yet — say when agents should reach for this, below.
              </span>
            )
          }
          actions={
            /* `PageActions` cluster order: secondaries, then the overflow menu,
               then the one primary, last. Save is `disabled` rather than hidden
               while the form is clean — a button that appears when you touch a
               field is a button you cannot find before you touch one. */
            <>
              <Menu>
                <Tooltip content={`More actions for ${skill.name}`}>
                  <MenuTrigger asChild>
                    <button
                      type="button"
                      aria-label={`More actions for ${skill.name}`}
                      className="rounded-btn p-1.5 text-ink-3 hover:bg-hover hover:text-ink"
                    >
                      <MoreHorizontal size={15} aria-hidden />
                    </button>
                  </MenuTrigger>
                </Tooltip>
                <MenuContent align="end">
                  <MenuItem icon={<Sparkles className="h-4 w-4" aria-hidden />} onSelect={() => setRefining(true)}>
                    Refine with AI
                  </MenuItem>
                  {skill.source?.kind === 'git' && (
                    <MenuItem icon={<RefreshCw className="h-4 w-4" aria-hidden />} disabled={recheck.isPending} onSelect={() => recheck.mutate()}>
                      Check for updates
                    </MenuItem>
                  )}
                  <MenuItem danger icon={<Trash2 className="h-4 w-4" aria-hidden />} onSelect={() => setConfirmingDelete(true)}>
                    Delete skill
                  </MenuItem>
                </MenuContent>
              </Menu>
              <Button
                disabled={!dirty || save.isPending || draft.name.trim() === ''}
                onClick={() =>
                  save.mutate(undefined, {
                    onSuccess: (updated) =>
                      toast(`Saved as v${updated.version} — it's being checked now.`, 'success'),
                  })
                }
              >
                {save.isPending ? 'Saving…' : 'Save changes'}
              </Button>
            </>
          }
        />

        {hasUpdateAvailable(skill) && (
          <Notice
            tone="warn"
            icon={RefreshCw}
            title={`A newer version is available from ${repoLabel(skill.source?.repo_url)}`}
            actions={
              <Button size="sm" variant="secondary" onClick={() => setReviewingUpdate(true)}>
                Review update
              </Button>
            }
          >
            Nothing changes until you import it — and when you do, the new version is scanned
            before any agent can attach it.
          </Notice>
        )}

        <div className={DETAIL_GRID}>
          <div className={DETAIL_COLUMN}>
            <Section
              density="page"
              icon={ShieldCheck}
              title="Safety check"
              description="Every version is scanned before any agent can attach it — for leaked passwords, hidden instructions and prompt tricks."
              anchorId="skill-safety"
            >
              <SkillSafetyReport
                status={skill.scan_status}
                findings={skill.scan_findings}
                onEdit={focusEditor}
              />
            </Section>

            <Section
              density="page"
              icon={FileText}
              title="The skill"
              description="A name, a sentence telling agents when to use it, and the instructions themselves."
              anchorId="skill-content"
              footnote="Saving publishes a new version and re-runs the safety check. Attached agents pin a specific version, so editing here never changes what a live agent does until you attach the new version to it."
            >
              <div className="flex flex-col gap-4 p-5">
                <div className="flex flex-col gap-1.5">
                  <Label htmlFor="skill-name">Name</Label>
                  <Input
                    id="skill-name"
                    maxLength={NAME_MAX_LENGTH}
                    value={draft.name}
                    onChange={(event) => set('name', event.target.value)}
                  />
                </div>
                <div className="flex flex-col gap-1.5">
                  <Label htmlFor="skill-description">When should agents use this?</Label>
                  <Input
                    id="skill-description"
                    placeholder="e.g. When a customer asks for a refund or a return"
                    value={draft.description}
                    onChange={(event) => set('description', event.target.value)}
                  />
                </div>
                <InstructionsEditor
                  label="Instructions"
                  placeholder={BODY_PLACEHOLDER}
                  minRows={14}
                  value={draft.body}
                  onChange={(markdown) => set('body', markdown)}
                />
              </div>
            </Section>
          </div>

          <div className={DETAIL_RAIL_SCROLLING}>
            <SkillProvenanceWidget skill={skill} />
            <RailWidget icon={Users} label="In use">
              {skill.attached_agents === 0 ? (
                <RailEmpty>No published agent has attached this skill yet</RailEmpty>
              ) : (
                <>
                  <RailStat label="Published agents using it" value={skill.attached_agents} />
                  <p className="mt-2 text-sm text-ink-3">
                    Attachments are managed on each{' '}
                    <Link to="/agents" className="text-brand-ink hover:underline">
                      agent’s page
                    </Link>
                    . Crew members with an inline reference to this skill aren’t counted here.
                  </p>
                </>
              )}
            </RailWidget>
            <SkillVersionHistoryWidget
              skillId={id}
              currentVersion={skill.version}
              restore={restore}
            />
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
            <span>You have unsaved changes.</span>
          )
        }
        actions={
          /* No Save here. It lives in the sticky hero, where it is on screen
             before you have made a change rather than arriving with one. This
             bar is now what its name says: notice that you have unsaved work,
             and the way back out of it. */
          <Button variant="ghost" onClick={discard} disabled={save.isPending}>
            Discard
          </Button>
        }
      />

      {skill.source?.kind === 'git' && (
        <SkillUpdateReview
          skillId={id}
          skillName={skill.name}
          repo={repoLabel(skill.source.repo_url) || 'the repository'}
          isOpen={reviewingUpdate}
          onClose={() => setReviewingUpdate(false)}
        />
      )}

      <SkillRefinePanel
        isOpen={refining}
        onClose={() => setRefining(false)}
        currentMarkdown={content}
        onApply={replace}
        resetKey={id}
        skillName={skill.name}
      />

      <ConfirmDialog
        isOpen={confirmingDelete}
        onClose={() => {
          setConfirmingDelete(false);
          remove.reset();
        }}
        onConfirm={() => remove.mutate()}
        title={`Delete “${skill.name}”?`}
        description="Its whole version history goes with it. This can’t be undone."
        confirmLabel="Delete"
        danger
        isConfirming={remove.isPending}
        error={deleteError}
      />
    </div>
  );
}

/** Where the content came from, and — for a git import — enough of the origin
 *  to go and look at it. Read-only by construction, like every rail widget. */
function SkillProvenanceWidget({ skill }: { skill: Skill }) {
  const source = skill.source;
  const label = provenanceLabel(source);

  if (!source || !label) {
    return (
      <RailWidget icon={FileText} label="Where it came from">
        <RailEmpty>Written here</RailEmpty>
      </RailWidget>
    );
  }

  if (source.kind !== 'git') {
    return (
      <RailWidget icon={FileText} label="Where it came from">
        <RailStat label="Source" value={label} />
      </RailWidget>
    );
  }

  return (
    <RailWidget icon={GitBranch} label="Where it came from">
      <RailStat label="Repository" value={repoLabel(source.repo_url)} />
      {source.repo_ref && <RailStat label="Branch or tag" value={source.repo_ref} />}
      {source.repo_path && <RailStat label="Folder" value={source.repo_path} />}
      {/* A private repository's binding, by name only — never a secret, and
          never a masked one either, which reads like something to reveal. */}
      {source.credential_bound && source.credential_name && (
        <RailStat label="Credential" value={source.credential_name} />
      )}
      {source.last_checked_at && (
        <RailStat label="Last checked" value={<Timestamp iso={source.last_checked_at} />} />
      )}
      {source.credential_bound && !source.credential_name && (
        <p className="mt-2 text-sm text-danger-ink">
          The credential this was imported with has been deleted, so update checks can no longer
          reach the repository. Import the skill again with a current one.
        </p>
      )}
      {source.upstream_state === 'unknown' && (
        <p className="mt-2 text-sm text-ink-3 italic">
          Imported before update tracking — re-import once to enable update alerts.
        </p>
      )}
      {hasUpdateAvailable(skill) && (
        <p className="mt-2 text-sm text-ink-2">A newer version is available upstream.</p>
      )}
    </RailWidget>
  );
}

function SkillDetailPageSkeleton() {
  return (
    <div className={DETAIL_PAGE_FRAME_STICKY}>
      <div className={DETAIL_PAGE_WRAPPER}>
        <div className="flex flex-col gap-3">
          <Skeleton className="h-4 w-40" />
          <Skeleton className="h-8 w-64" />
        </div>
        <div className={DETAIL_GRID}>
          <div className={DETAIL_COLUMN}>
            <Skeleton className="h-32 rounded" />
            <Skeleton className="h-96 rounded" />
          </div>
          <div className="flex flex-col gap-4">
            <Skeleton className="h-28 rounded" />
            <Skeleton className="h-24 rounded" />
            <Skeleton className="h-32 rounded" />
          </div>
        </div>
      </div>
    </div>
  );
}

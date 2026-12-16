/**
 * The skills detail page's state, in one hook (the `useAgentEditor` shape).
 *
 * Two things are load-bearing here.
 *
 * **The list is the read model.** There is no `GET /api/skills/{id}` — the
 * list endpoint already returns the full active document, and every write path
 * hands back a `SkillOut` — so the detail page reads the same `['skills']`
 * query the listing does, with the same poll while a scan is outstanding. One
 * key, one cache entry, and an edit made here shows up on the list without a
 * second round trip.
 *
 * ** lives in `skillContentToSave`.** The draft is the three parsed fields;
 * the stored string is kept beside it untouched. Nothing is composed until
 * `skillDraftDirty` says a field actually changed, so opening a skill, looking
 * at it and saving cannot rewrite frontmatter the user never touched. Save is
 * disabled while clean, which makes that the *unreachable* path rather than
 * the common one — but it is still the rule, because "the button was
 * disabled" is not an invariant.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useEffect, useMemo, useState } from 'react';

import { anyScanPending } from '../../lib/skills/skill-card';
import {
  listSkills,
  restoreSkillVersion,
  updateSkill,
  type Skill,
} from '../../lib/api/skills';
import {
  parseSkillMarkdown,
  skillContentToSave,
  skillDraftDirty,
  type ParsedSkill,
} from '../../lib/skillmd';

const SCAN_POLL_MS = 5000;

/** A document the parser rejects still has to render *something* editable —
 *  imported content is untrusted and the strict parser is allowed to refuse
 *  it. Falling back to "it's all body" keeps the raw markdown reachable
 *  instead of showing a dead page. */
function parseOrFallback(contentMd: string, name: string): ParsedSkill {
  try {
    return parseSkillMarkdown(contentMd);
  } catch {
    return { name, description: '', body: contentMd };
  }
}

export interface SkillEditor {
  skill: Skill | null;
  /** The document as stored, byte for byte. */
  stored: string;
  draft: ParsedSkill;
  /** What Save would send right now — the stored string when nothing has been
   *  edited, the composed draft when something has. Also what a refine
   *  turn is asked to revise, so the model sees the user's unsaved words. */
  content: string;
  set: <K extends keyof ParsedSkill>(key: K, value: ParsedSkill[K]) => void;
  /** Swap the whole draft — a refine suggestion the user accepted. Marks dirty
   *  like any other edit; it is applied to the *draft*, never saved. */
  replace: (markdown: string) => void;
  dirty: boolean;
  discard: () => void;
  save: ReturnType<typeof useMutation<Skill, Error, void>>;
  restore: ReturnType<typeof useMutation<Skill, Error, number>>;
  skillsQuery: ReturnType<typeof useQuery<{ items: Skill[] }>>;
}

export function useSkillEditor(id: string): SkillEditor {
  const queryClient = useQueryClient();

  const skillsQuery = useQuery({
    queryKey: ['skills'],
    queryFn: listSkills,
    refetchInterval: (query) =>
      anyScanPending(query.state.data?.items ?? []) ? SCAN_POLL_MS : false,
  });

  const skill = useMemo(
    () => skillsQuery.data?.items.find((entry) => entry.id === id) ?? null,
    [skillsQuery.data, id],
  );

  const stored = skill?.content_md ?? '';
  const [draft, setDraft] = useState<ParsedSkill | null>(null);

  /* Seed the draft from the server copy, and re-seed whenever the stored
     string changes underneath an *unedited* page — a scan settling, or this
     page's own save landing. A dirty draft is never overwritten: the user's
     unsaved words outrank a poll. */
  useEffect(() => {
    if (!skill) return;
    setDraft((current) => {
      if (current !== null && skillDraftDirty(stored, current)) return current;
      return parseOrFallback(stored, skill.name);
    });
  }, [skill, stored]);

  const effectiveDraft = draft ?? parseOrFallback(stored, skill?.name ?? '');
  const dirty = skill !== null && skillDraftDirty(stored, effectiveDraft);

  const invalidate = () => {
    void queryClient.invalidateQueries({ queryKey: ['skills'] });
    void queryClient.invalidateQueries({ queryKey: ['skills', id, 'versions'] });
  };

  const save = useMutation<Skill, Error, void>({
    mutationFn: () => updateSkill(id, { content_md: skillContentToSave(stored, effectiveDraft) }),
    onSuccess: (updated) => {
      // Re-seed from what the server actually stored, not from the draft: the
      // new version is what the editor is now a view over.
      setDraft(parseOrFallback(updated.content_md, updated.name));
      invalidate();
    },
  });

  const restore = useMutation<Skill, Error, number>({
    mutationFn: (version: number) => restoreSkillVersion(id, version),
    onSuccess: (updated) => {
      setDraft(parseOrFallback(updated.content_md, updated.name));
      invalidate();
    },
  });

  return {
    skill,
    stored,
    draft: effectiveDraft,
    content: skillContentToSave(stored, effectiveDraft),
    set: (key, value) => setDraft((current) => ({ ...(current ?? effectiveDraft), [key]: value })),
    replace: (markdown) => setDraft(parseOrFallback(markdown, skill?.name ?? '')),
    dirty,
    discard: () => setDraft(skill ? parseOrFallback(stored, skill.name) : null),
    save,
    restore,
    skillsQuery,
  };
}
